"""Registro (docs/10 §10.4) e detalhe do chamado (docs/10 §10.6), com as ações da lateral e as
tarefas. O que aparece depende de `allowed_actions`; cada ação passa pela mesma função da API
(`tickets/router.py`) ou pelo service, que confere a permissão; as leituras vêm de
`tickets/queries.py`.
"""

import json
import re
import unicodedata
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select

from chamados.db.session import DB
from chamados.modules.attachments.models import Attachment
from chamados.modules.catalog import router as catalog_api
from chamados.modules.clients import router as clients_api
from chamados.modules.clients.models import Client
from chamados.modules.identity.deps import Auth
from chamados.modules.organization import router as organization_api
from chamados.modules.organization.router import TeamOut
from chamados.modules.tickets import presence as ticket_presence
from chamados.modules.tickets import queries, timers
from chamados.modules.tickets import router as tickets_api
from chamados.modules.tickets import service as tickets_service
from chamados.modules.tickets.models import Ticket
from chamados.modules.tickets.schemas import (
    AssigneesIn,
    AssignIn,
    CommentIn,
    TicketCreate,
    TicketOut,
    TicketUpdate,
    TransferIn,
    TransitionIn,
)
from chamados.modules.whatsapp import service as whatsapp_service
from chamados.web.formatting import (
    SUGGESTED_TIMES,
    local_parts,
    parse_duration,
    parse_local,
)
from chamados.web.page import (
    FlashKind,
    LoggedPage,
    LoggedPageDep,
    PageDep,
    check_csrf,
    get_logged_page,
    safe_next,
)

router = APIRouter()

Field = Annotated[str, Form()]
Ids = Annotated[list[str] | None, Form()]
# Imagens coladas no editor: o texto guarda o endereço do anexo (como o anexos.ts da SPA).
ATTACHMENT_IN_TEXT = re.compile(
    r"/api/v1/attachments/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
)


# Ids vindos de formulário: um valor inválido vira ValidationError, tratado como os demais.
UUID = TypeAdapter(uuid.UUID)


def attachments_in_text(text: str) -> list[str]:
    return list(dict.fromkeys(ATTACHMENT_IN_TEXT.findall(text)))


def _sort_key(name: str) -> str:
    """Ordem alfabética sem diferença de acentos e maiúsculas."""
    return "".join(c for c in unicodedata.normalize("NFD", name) if not unicodedata.combining(c))


def _people(teams: list[TeamOut]) -> list[tuple[str, str]]:
    """Colegas ativos de todos os grupos (participantes da agenda), em ordem alfabética."""
    seen: dict[str, str] = {}
    for team in teams:
        for m in team.members:
            if m.is_active:
                seen[str(m.user_id)] = m.display_name
    return sorted(seen.items(), key=lambda p: _sort_key(p[1]).casefold())


def _members(teams: list[TeamOut], team_id: str) -> list[tuple[str, str]]:
    team = next((t for t in teams if str(t.id) == team_id), None)
    return [(str(m.user_id), m.display_name) for m in team.members if m.is_active] if team else []


@dataclass
class DateTimeInput:
    """Campo de data e hora (`_ui.html`: datetime_field). Sem ajuste, acompanha a hora atual."""

    date: str
    time: str
    adjusted: bool = False

    @classmethod
    def now(cls) -> "DateTimeInput":
        return cls(*local_parts(datetime.now(UTC)))

    @classmethod
    def at(cls, value: datetime) -> "DateTimeInput":
        return cls(*local_parts(value), adjusted=True)

    @classmethod
    def from_form(cls, date: str, time: str, adjusted: str) -> "DateTimeInput":
        return cls(date, time, adjusted == "1") if adjusted == "1" else cls.now()

    @property
    def invalid(self) -> bool:
        """Ajustado à mão, mas com a data ou a hora apagada ou inválida."""
        return self.adjusted and parse_local(self.date, self.time) is None

    def value(self) -> datetime | None:
        """None: a hora atual (a API usa a do registro)."""
        return parse_local(self.date, self.time) if self.adjusted else None


async def _pending_attachments(page: LoggedPage, db: DB, ids: list[str]) -> list[Attachment]:
    """Envios ainda não vinculados de quem está na tela: voltam à lista se o formulário tiver
    erro (o arquivo já subiu na primeira etapa, docs/11 §11.4)."""
    valid = [i for i in ids if re.fullmatch(r"[0-9a-f-]{36}", i)]
    if not valid:
        return []
    rows = await db.scalars(
        select(Attachment).where(
            Attachment.public_id.in_(valid),
            Attachment.uploaded_by == page.auth.user.id,
            Attachment.ticket_id.is_(None),
        )
    )
    return list(rows)


async def _uploads_in_text(page: LoggedPage, db: DB, text: str) -> list[str]:
    """Imagens do texto que ainda são envios da pessoa: só elas vão para `attachment_ids`. Uma
    imagem citada (copiada da descrição ou de outra tarefa) já está vinculada e só fica no texto;
    mandá-la de novo seria "anexo já usado"."""
    pending = await _pending_attachments(page, db, attachments_in_text(text))
    return [str(a.public_id) for a in pending]


# --- registro ------------------------------------------------------------------------------


# O cronômetro do formulário do chamado novo conta no navegador: no máximo um dia.
TIMER_MAX = 24 * 3600


@dataclass
class NewTicketForm:
    team: str = ""
    status: str = ""
    title: str = ""
    description: str = ""
    started: DateTimeInput = field(default_factory=DateTimeInput.now)
    client_id: str = ""
    client_name: str = ""
    contact: str = ""
    assignees: list[str] = field(default_factory=list)
    attachments: list[str] = field(default_factory=list)
    # A tarefa já feita, opcional, gravada logo depois do registro (quem pode adicionar tarefa).
    task: str = ""
    task_time: str = ""
    # Os segundos do cronômetro ligado no formulário (None: desligado): vão na tarefa, se houver;
    # sem ela, ele segue rodando no chamado.
    timer: int | None = None


async def _new_ticket_page(
    page: LoggedPage,
    db: DB,
    form: NewTicketForm,
    errors: dict[str, str] | None = None,
    error: str | None = None,
    status_code: int = 200,
    floating: bool = False,
) -> HTMLResponse:
    """A página do chamado novo ou, `floating`, só o formulário, para a janela do chat."""
    auth = page.auth
    teams = (await organization_api.list_teams(auth, db)).items
    team_options = [(str(t.id), t.name) for t in _registrable(page, teams)]
    statuses = await catalog_api.status_options(db)
    if not form.status:
        form.status = str(next((s.id for s in statuses if s.kind == "open"), ""))
    members = _members(teams, form.team)
    return page.render(
        "tickets/_novo_form.html" if floating else "tickets/new.html",
        status_code=status_code,
        flutuante=floating,
        form=form,
        errors=errors or {},
        error=error,
        team_options=team_options,
        members=members,
        names=dict(members),
        can_choose_status=page.can("ticket.transition"),
        can_add_task=page.can("ticket.comment"),
        # Os concluídos só para quem supervisiona algum grupo (ou o admin); o serviço confere o
        # grupo escolhido.
        status_options=[
            (str(s.id), s.name)
            for s in statuses
            if s.kind != "closed" or auth.actor.role == "admin" or auth.actor.supervises
        ],
        pending=await _pending_attachments(page, db, form.attachments),
        suggested_times=SUGGESTED_TIMES,
    )


def _my_team_ids(page: LoggedPage, teams: list[TeamOut]) -> set[Any]:
    me = page.auth.user.public_id
    return {t.id for t in teams if any(m.user_id == me for m in t.members)}


def _registrable(page: LoggedPage, teams: list[TeamOut]) -> list[TeamOut]:
    """Grupos ativos em que a pessoa registra: os próprios; com ticket.view_all (admin), qualquer
    um. O auditor também vê todos, mas não registra."""
    mine = _my_team_ids(page, teams)
    view_all = page.can("ticket.create") and page.can("ticket.view_all")
    return [t for t in teams if t.is_active and (view_all or t.id in mine)]


@router.get("/chamados/novo")
async def new_ticket_page(
    page: LoggedPageDep,
    db: DB,
    grupo: str = "",
    flutuante: str = "",
    conversa: str = "",
) -> HTMLResponse:
    """O formulário do chamado novo. Com `flutuante`, só o formulário, para a janela que o "Novo
    chamado" do topo abre por cima do chat (tickets/_novo_janela.html); `conversa` (o id da
    conversa do WhatsApp aberta atrás dela) já traz o cliente vinculado a ela."""
    teams = (await organization_api.list_teams(page.auth, db)).items
    available = [str(t.id) for t in _registrable(page, teams)]
    # Com um grupo só, ele já vem escolhido; trocar de grupo recomeça a lista de responsáveis.
    team = grupo if grupo in available else (available[0] if len(available) == 1 else "")
    # Quem registra começa como responsável, menos fora dos próprios grupos (só membros ativos
    # do grupo podem ser responsáveis).
    mine = {str(i) for i in _my_team_ids(page, teams)}
    me = str(page.auth.user.public_id)
    form = NewTicketForm(team=team, assignees=[me] if team in mine else [])
    client = await _chat_client(page, db, conversa) if conversa else None
    if client is not None:
        form.client_id, form.client_name = str(client.public_id), client.label
    return await _new_ticket_page(page, db, form, floating=bool(flutuante))


async def _chat_client(page: LoggedPage, db: DB, chat_id: str) -> Client | None:
    """O cliente vinculado à conversa do WhatsApp (o escolhido no painel ou o único com o telefone
    dela), se ativo; sem ele, com mais de um ou sem acesso à conversa, nenhum."""
    try:
        chat = await whatsapp_service.get_chat(db, page.auth.actor, uuid.UUID(chat_id))
    except (ValueError, HTTPException):
        return None
    clients = await whatsapp_service.chat_clients(db, chat)
    return clients[0] if len(clients) == 1 and clients[0].is_active else None


@router.post("/chamados/novo")
async def create_ticket(
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    grupo: Field = "",
    status_id: Field = "",
    titulo: Field = "",
    descricao: Field = "",
    inicio_data: Field = "",
    inicio_hora: Field = "",
    inicio_ajustado: Field = "",
    client_id: Field = "",
    cliente_nome: Field = "",
    contato: Field = "",
    responsaveis: Ids = None,
    attachment_ids: Ids = None,
    tarefa: Field = "",
    tarefa_tempo: Field = "",
    cronometro: Field = "",
    flutuante: Field = "",
) -> Response:
    """Registra o chamado e abre a página dele; da janela do chat (`flutuante`), a tela fica onde
    está: o erro volta no formulário da janela, e o registrado vem no aviso (`HX-Trigger`)."""
    check_csrf(page, csrf_token)
    floating = bool(flutuante)
    form = NewTicketForm(
        team=grupo,
        status=status_id,
        title=titulo,
        description=descricao,
        started=DateTimeInput.from_form(inicio_data, inicio_hora, inicio_ajustado),
        client_id=client_id,
        client_name=cliente_nome,
        contact=contato,
        assignees=list(dict.fromkeys(responsaveis or [])),
        attachments=attachment_ids or [],
        task=tarefa if page.can("ticket.comment") else "",
        task_time=tarefa_tempo if page.can("ticket.comment") else "",
        timer=min(int(cronometro), TIMER_MAX)
        if cronometro.isascii() and cronometro.isdigit() and page.can("ticket.comment")
        else None,
    )
    started = form.started.value()
    try:
        task_minutes = parse_duration(form.task_time.strip())
    except ValueError:
        task_minutes, task_time_error = None, "chamado.tempoInvalido"
    else:
        task_time_error = "chamado.tempoSemTexto" if task_minutes and not form.task.strip() else ""
    errors = {
        k: v
        for k, v in {
            "team": "novoChamado.escolhaGrupo" if not form.team else "",
            "title": "novoChamado.tituloCurto" if len(titulo.strip()) < 3 else "",
            "assignees": "novoChamado.escolhaResponsavel" if not form.assignees else "",
            "client": "novoChamado.escolhaCliente" if not client_id else "",
            # A API aceita até 5 minutos adiantado (relógio do computador); aqui, qualquer futuro.
            "started": "dataHora.invalida"
            if form.started.invalid
            else "novoChamado.inicioNoFuturo"
            if started and started > datetime.now(UTC)
            else "",
            "task_time": task_time_error,
        }.items()
        if v
    }
    if errors:
        return await _new_ticket_page(
            page, db, form, errors=errors, status_code=422, floating=floating
        )

    # A API guarda um responsável principal (quem registra, se estiver na lista) e os demais.
    me = str(page.auth.user.public_id)
    main = me if me in form.assignees else form.assignees[0]
    try:
        data = TicketCreate.model_validate(
            {
                "title": titulo,
                "description": descricao,
                "team_id": form.team,
                "status_id": int(status_id)
                if page.can("ticket.transition") and status_id.isascii() and status_id.isdigit()
                else None,
                "started_at": started,
                "client_id": client_id,
                "beneficiary_name": contato.strip() or None,
                "assignee": "me" if main == me else main,
                "co_assignee_ids": [a for a in form.assignees if a != main],
                "attachment_ids": list(
                    dict.fromkeys([*form.attachments, *await _uploads_in_text(page, db, descricao)])
                ),
            }
        )
        # A tarefa confere antes do registro, para o erro voltar no formulário. Como no detalhe
        # (add_comment), o cronômetro ligado vai com ela: com o campo vazio, o tempo dele entra na
        # tarefa (arredondado para cima), e ele não segue no chamado.
        task = (
            CommentIn.model_validate(
                {
                    "body": form.task,
                    "time_spent_minutes": task_minutes
                    or (timers.minutes(form.timer) if form.timer is not None else None),
                    "attachment_ids": await _uploads_in_text(page, db, form.task),
                }
            )
            if form.task.strip()
            else None
        )
        ticket = await tickets_service.create(db, page.auth, data)
    except ValidationError:
        error = page.t("comum.erroInesperado")
    except HTTPException as exc:
        error = page.api_message(exc)
    else:
        registered = page.t("novoChamado.registrado", numero=ticket.number)
        kind: FlashKind = "success"
        if task:
            try:
                await tickets_api.add_comment(str(ticket.number), task, page.auth, db)
            except HTTPException as exc:
                # O chamado já existe: ele abre, e o aviso diz que a tarefa ficou de fora.
                kind = "error"
                registered = page.t(
                    "novoChamado.tarefaNaoSalva", numero=ticket.number, erro=page.api_message(exc)
                )
        if form.timer is not None and not task:
            try:
                loaded = await tickets_service.load(db, page.auth, str(ticket.number))
                await timers.start(db, page.auth, loaded, form.timer)
            except HTTPException as exc:
                kind = "error"
                registered = page.t(
                    "novoChamado.cronometroNaoIniciado",
                    numero=ticket.number,
                    erro=page.api_message(exc),
                )
        if floating:
            event = {
                "texto": registered,
                "endereco": f"/chamados/{ticket.number}",
                "erro": kind == "error",
            }
            return Response(
                status_code=204, headers={"HX-Trigger": json.dumps({"chamado-registrado": event})}
            )
        response = RedirectResponse(f"/chamados/{ticket.number}", status_code=303)
        page.flash(response, (kind, registered))
        return response
    return await _new_ticket_page(page, db, form, error=error, status_code=422, floating=floating)


@router.get("/clientes/opcoes")
async def client_options(
    page: LoggedPageDep, db: DB, q: str = "", inativos: bool = False
) -> HTMLResponse:
    """Opções do campo de cliente (HTMX): busca por nome ou nome fantasia, só os ativos (com
    `inativos`, todos: a empresa de um usuário com o papel Cliente)."""
    options = (
        await clients_api.client_options(
            page.auth, db, q=q.strip()[:200] or None, inactive=inativos
        )
    ).items
    return page.render("tickets/_client_options.html", options=options)


# --- detalhe -------------------------------------------------------------------------------


@dataclass
class CommentForm:
    """A caixa de tarefa nova, ou a edição de uma tarefa (`comment_id`)."""

    body: str = ""
    time: str = ""
    done: DateTimeInput = field(default_factory=DateTimeInput.now)
    attachments: list[str] = field(default_factory=list)
    error: str | None = None
    comment_id: str | None = None


async def _ticket_page(
    page: LoggedPage,
    db: DB,
    request: Request,
    number: int,
    *,
    comment: CommentForm | None = None,
    editing: str | None = None,
    editing_title: bool = False,
    editing_description: bool = False,
    removing: str | None = None,
    destination: str = "",
    status_code: int = 200,
) -> HTMLResponse:
    auth = page.auth
    ref = str(number)
    try:
        # Carregado uma vez (visibilidade) e reaproveitado no detalhe e nas tarefas.
        loaded = await tickets_service.load(db, auth, ref)
    except HTTPException as exc:
        if exc.status_code not in (403, 404):
            raise
        return page.render(
            "tickets/unavailable.html",
            status_code=exc.status_code,
            forbidden=exc.status_code == 403,
        )
    # Os trechos pedidos pelo HTMX (editar, remover, grupo de destino) não contam como nova
    # visita nem vão de novo para a auditoria do confidencial.
    if request.headers.get("HX-Request"):
        ticket = await queries.detail(db, auth, loaded)
    else:
        ticket = await queries.open_ticket(db, auth, loaded, request)
    comments = (await queries.comments(db, loaded)).items
    # A última tarefa que a pessoa vê: o aviso de tarefa nova conta a partir dela.
    seen_until = max((c.created_at for c in comments), default=ticket.created_at).isoformat()
    teams = (await organization_api.list_teams(auth, db)).items
    statuses = await catalog_api.status_options(db)
    actions = set(ticket.allowed_actions)
    me = str(auth.user.public_id)
    assignees = [ticket.assignee, *ticket.co_assignees]
    assigned = {str(u.id) for u in assignees}
    outside = [m for m in _members(teams, str(ticket.team.id)) if m[0] not in assigned]
    me_id = auth.user.public_id
    if comment is None and editing:
        # A tarefa em edição (?editar=): só a da própria pessoa.
        found = next(
            (c for c in comments if str(c.id) == editing and c.author and c.author.id == me_id),
            None,
        )
        if found:
            comment = CommentForm(
                body=found.body,
                time=_hhmm(found.time_spent_minutes),
                done=DateTimeInput.at(found.done_at),
                comment_id=str(found.id),
            )
    fresh = comment is None
    comment = comment or CommentForm()
    if comment.comment_id is None:
        new_comment, edit_form = comment, None
    else:
        new_comment, edit_form = CommentForm(), comment
    timer = await timers.get(db, loaded, auth)
    timer_seconds = timers.elapsed(timer, timers.now()) if timer else 0
    if timer and timer.running_since is None and fresh:
        # Parado: o tempo já vai na tarefa nova (arredondado para cima).
        new_comment.time = _hhmm(timers.minutes(timer_seconds))
    finished_at = {"closed": ticket.closed_at, "canceled": ticket.canceled_at}.get(
        ticket.status.kind
    )
    return page.render(
        "tickets/detail.html",
        status_code=status_code,
        ticket=ticket,
        comments=comments,
        actions=actions,
        me=me,
        attachments=_attachments_by_place(ticket, comments),
        # Qualquer status (set_status); os concluídos só com set_status_closed (em revisão, só o
        # supervisor ou o admin).
        status_options=[
            (str(s.id), s.name)
            for s in statuses
            if s.kind != "closed" or s.id == ticket.status.id or "set_status_closed" in actions
        ],
        assignees=assignees,
        # "Atribuir a" acrescenta uma pessoa de fora da lista ou o grupo todo ("*").
        assign_options=[("*", page.t("novoChamado.todosDoGrupo")), *outside] if outside else [],
        transfer_teams=[
            (str(t.id), t.name) for t in teams if t.is_active and t.id != ticket.team.id
        ],
        destination=destination,
        destination_members=_members(teams, destination),
        # Concluído ou cancelado: a data gravada (a da mudança), para corrigir abaixo do status.
        finished=DateTimeInput.at(finished_at)
        if finished_at
        and "set_status" in actions
        and (ticket.status.kind != "closed" or "set_status_closed" in actions)
        else None,
        new_comment=new_comment,
        new_pending=await _pending_attachments(page, db, new_comment.attachments),
        edit_form=edit_form,
        removing=removing,
        editing_title=editing_title and "edit" in actions,
        editing_description=editing_description and "edit" in actions,
        suggested_times=SUGGESTED_TIMES,
        visto_ate=seen_until,
        timer=timer
        and {
            "running": timer.running_since is not None,
            "seconds": timer_seconds,
            "minutes": timers.minutes(timer_seconds),
        },
        viewers=await ticket_presence.touch(db, ticket.id, page.auth.user.id),
        new_comments=0,
    )


def _since(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


@router.get("/chamados/{number:int}/presenca")
async def presence(number: int, page: PageDep, db: DB, desde: str = "") -> Response:
    """O trecho que a tela pergunta a cada 20 s: quem mais está vendo e as tarefas novas. Passa
    pela visibilidade, mas não conta como visita (novidades) nem vai para a auditoria.

    Sem sessão (ex.: expirou com a aba escondida), não leva ao login como as outras telas: a
    pessoa perderia o texto que deixou no editor. O 286 faz o HTMX parar de perguntar, sem
    trocar o trecho."""
    if page.auth is None or page.auth.user.must_change_password:
        return Response(status_code=286, headers={"HX-Reswap": "none"})
    page = await get_logged_page(page)
    ticket = await tickets_service.load(db, page.auth, str(number))
    since = _since(desde)
    return page.render(
        "tickets/_presence.html",
        base=f"/chamados/{number}",
        visto_ate=desde,
        viewers=await ticket_presence.touch(db, ticket.public_id, page.auth.user.id),
        new_comments=await tickets_service.comments_since(db, ticket, since, page.auth.user)
        if since
        else 0,
    )


def _attachments_by_place(ticket: TicketOut, comments: list[Any]) -> dict[str | None, list[Any]]:
    """Anexos do registro (chave None) e de cada tarefa, menos as imagens que já estão no texto."""

    def of(comment_id: str | None, text: str) -> list[Any]:
        in_text = set(attachments_in_text(text))
        return [
            a
            for a in ticket.attachments
            if (str(a.comment_id) if a.comment_id else None) == comment_id
            and str(a.id) not in in_text
        ]

    places: dict[str | None, list[Any]] = {None: of(None, ticket.description)}
    for c in comments:
        places[str(c.id)] = of(str(c.id), c.body)
    return places


@router.get("/chamados/{number:int}")
async def ticket_page(
    number: int,
    page: LoggedPageDep,
    db: DB,
    request: Request,
    editar: str | None = None,
    remover: str | None = None,
    team_id: str = "",
    titulo: str | None = None,
    descricao: str | None = None,
) -> HTMLResponse:
    # editar/remover/team_id/titulo/descricao: o HTMX pede a página com a tarefa em edição, a
    # confirmação da remoção, os membros do grupo de destino da transferência ou o título ou a
    # descrição em edição e troca só esse trecho (hx-select).
    return await _ticket_page(
        page,
        db,
        request,
        number,
        editing=editar,
        removing=remover,
        destination=team_id,
        editing_title=titulo == "editar",
        editing_description=descricao == "editar",
    )


def _hhmm(minutes: int | None) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}" if minutes else ""


async def _act(
    page: LoggedPage,
    number: int,
    csrf_token: str,
    action: Callable[[], Awaitable[object]],
    done: str | None,
    volta: str = "",
) -> RedirectResponse:
    """Ação da lateral: executa, volta ao chamado (ou à `volta`, ex.: o quadro) e mostra o
    resultado no canto."""
    check_csrf(page, csrf_token)
    response = RedirectResponse(
        safe_next(volta) if volta else f"/chamados/{number}", status_code=303
    )
    try:
        await action()
    except ValidationError:
        page.flash(response, ("error", page.t("comum.erroInesperado")))
    except HTTPException as exc:
        # 412: outra pessoa mudou os campos depois que a tela abriu (o ETag em `versao`).
        message = page.t("chamado.mudou") if exc.status_code == 412 else page.api_message(exc)
        page.flash(response, ("error", message))
    else:
        if done:
            page.flash(response, ("success", page.t(done)))
    return response


@router.post("/chamados/{number:int}/assumir")
async def take(number: int, page: LoggedPageDep, db: DB, csrf_token: Field = "") -> Response:
    return await _act(
        page,
        number,
        csrf_token,
        lambda: tickets_api.assign_ticket(str(number), AssignIn(assignee="me"), page.auth, db),
        "chamado.feito.assumido",
    )


@router.post("/chamados/{number:int}/responsaveis")
async def set_assignees(
    number: int, page: LoggedPageDep, db: DB, csrf_token: Field = "", responsaveis: Ids = None
) -> Response:
    """A lista inteira de responsáveis (`PUT /assignees`): acrescentar uma pessoa, o grupo todo
    ("*") ou tirar alguém. O principal continua se estiver na lista."""

    async def action() -> None:
        ids = responsaveis or []
        if "*" in ids:
            ticket = await queries.load_detail(db, page.auth, str(number))
            teams = (await organization_api.list_teams(page.auth, db)).items
            ids = [*ids, *(m[0] for m in _members(teams, str(ticket.team.id)))]
        data = AssigneesIn.model_validate(
            {"assignee_ids": list(dict.fromkeys(i for i in ids if i != "*"))}
        )
        await tickets_api.set_ticket_assignees(str(number), data, page.auth, db)

    return await _act(page, number, csrf_token, action, "chamado.feito.atribuido")


async def _update(page: LoggedPage, db: DB, number: int, data: TicketUpdate, versao: str) -> None:
    """PATCH com o ETag que a tela mostrou (`versao`): 412 se outra pessoa mudou os campos."""
    ticket = await tickets_service.load(db, page.auth, str(number))
    await tickets_service.update(db, page.auth, ticket, data, versao or None)


@router.post("/chamados/{number:int}/status")
async def change_status(
    number: int,
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    status_id: Field = "",
    versao: Field = "",
    volta: Field = "",
    conclusao_data: Field = "",
    conclusao_hora: Field = "",
) -> Response:
    """Também do quadro: no mês passado, com o dia da conclusão (ou do cancelamento), na hora em
    que o cartão foi solto."""
    data: dict[str, Any] = {"status_id": status_id}
    if conclusao_data:
        conclusao_hora = conclusao_hora or local_parts(datetime.now(UTC))[1]
        # Inválida, fica o texto: o TicketUpdate recusa, com o aviso de erro comum.
        data["finished_at"] = parse_local(conclusao_data, conclusao_hora) or conclusao_data
    return await _act(
        page,
        number,
        csrf_token,
        lambda: _update(page, db, number, TicketUpdate.model_validate(data), versao),
        "chamado.feito.status",
        volta,
    )


@router.post("/chamados/{number:int}/conclusao")
async def change_finished_at(
    number: int,
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    versao: Field = "",
    conclusao_data: Field = "",
    conclusao_hora: Field = "",
) -> Response:
    """Corrige a data da conclusão (ou do cancelamento) do chamado já concluído ou cancelado."""
    # Inválida, fica o texto: o TicketUpdate recusa, com o aviso de erro comum.
    data = {"finished_at": parse_local(conclusao_data, conclusao_hora) or conclusao_data}
    return await _act(
        page,
        number,
        csrf_token,
        lambda: _update(page, db, number, TicketUpdate.model_validate(data), versao),
        "chamado.feito.dataConclusao",
    )


@router.post("/chamados/{number:int}/titulo")
async def change_title(
    number: int,
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    titulo: Field = "",
    versao: Field = "",
) -> Response:
    return await _act(
        page,
        number,
        csrf_token,
        lambda: _update(page, db, number, TicketUpdate.model_validate({"title": titulo}), versao),
        "chamado.feito.titulo",
    )


@router.post("/chamados/{number:int}/descricao")
async def change_description(
    number: int,
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    descricao: Field = "",
    versao: Field = "",
) -> Response:
    """A descrição, com as imagens coladas nela."""

    async def action() -> None:
        uploads = await _uploads_in_text(page, db, descricao)
        data = TicketUpdate.model_validate({"description": descricao, "attachment_ids": uploads})
        await _update(page, db, number, data, versao)

    return await _act(page, number, csrf_token, action, "chamado.feito.descricao")


@router.post("/chamados/{number:int}/cliente")
async def change_client(
    number: int,
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    client_id: Field = "",
    versao: Field = "",
) -> Response:
    return await _act(
        page,
        number,
        csrf_token,
        lambda: _update(
            page, db, number, TicketUpdate.model_validate({"client_id": client_id}), versao
        ),
        "chamado.feito.cliente",
    )


@router.post("/chamados/{number:int}/transferir")
async def transfer(
    number: int,
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    team_id: Field = "",
    assignee_id: Field = "",
    motivo: Field = "",
) -> Response:
    if not motivo.strip():
        check_csrf(page, csrf_token)
        response = RedirectResponse(f"/chamados/{number}", status_code=303)
        page.flash(response, ("error", page.t("chamado.informeMotivo")))
        return response
    return await _act(
        page,
        number,
        csrf_token,
        lambda: tickets_api.transfer_ticket(
            str(number),
            TransferIn.model_validate(
                {"team_id": team_id, "assignee_id": assignee_id, "reason": motivo}
            ),
            page.auth,
            db,
        ),
        "chamado.feito.transferido",
    )


@router.post("/chamados/{number:int}/tarefas")
async def add_comment(
    number: int,
    page: LoggedPageDep,
    db: DB,
    request: Request,
    csrf_token: Field = "",
    texto: Field = "",
    tempo: Field = "",
    acao: Field = "",
    visto_ate: Field = "",
    attachment_ids: Ids = None,
) -> Response:
    """Tarefa nova (comentário na API) e, na mesma ação, retomar ou reabrir (docs/10 §10.6).

    Se chegou tarefa de outra pessoa depois da última que a tela mostrava (`visto_ate`), não
    grava: a página volta com ela à vista e o texto preservado, e o próximo envio passa."""
    check_csrf(page, csrf_token)
    form = CommentForm(body=texto, time=tempo, attachments=attachment_ids or [])

    async def fail(message: str) -> HTMLResponse:
        form.error = message
        return await _ticket_page(page, db, request, number, comment=form, status_code=422)

    try:
        minutes = parse_duration(tempo)
    except ValueError:
        return await fail(page.t("chamado.tempoInvalido"))
    has_text = bool(texto.strip())
    if acao not in ("", "resume", "reopen"):
        return await fail(page.t("comum.erroInesperado"))
    if acao == "reopen" and not has_text:
        return await fail(page.t("chamado.textoObrigatorio.reopen"))
    if minutes and not has_text:
        return await fail(page.t("chamado.tempoSemTexto"))
    if not acao and not has_text:  # nada a enviar
        return RedirectResponse(f"/chamados/{number}", status_code=303)

    attachments = list(dict.fromkeys([*form.attachments, *await _uploads_in_text(page, db, texto)]))
    ref = str(number)
    try:
        ticket = await tickets_service.load(db, page.auth, ref)
    except HTTPException as exc:
        return await fail(page.api_message(exc))
    if (since := _since(visto_ate)) and await tickets_service.comments_since(
        db, ticket, since, page.auth.user
    ):
        return await fail(page.t("chamado.tarefaNova"))
    # O cronômetro vai com a tarefa: rodando, ele para agora e, com o campo vazio, o tempo dele
    # entra na tarefa; parado, vai com a tarefa que tem tempo (o campo já veio com o dele). A
    # tarefa fica com a hora em que ele parou. Só sai depois de a tarefa ser gravada.
    timer = await timers.get(db, ticket, page.auth)
    stopped_at = None
    if timer and timer.running_since is not None and has_text:
        stopped_at = timers.now()
        minutes = minutes or timers.minutes(timers.elapsed(timer, stopped_at))
    elif timer and timer.running_since is None and minutes:
        stopped_at = timer.stopped_at
    try:
        if acao:
            transition = TransitionIn.model_validate(
                {
                    "action": acao,
                    "comment": texto,
                    "time_spent_minutes": minutes,
                    "attachment_ids": attachments,
                }
            )
            await tickets_api.transition_ticket(ref, transition, page.auth, db)
        else:
            comment = CommentIn.model_validate(
                {
                    "body": texto,
                    "time_spent_minutes": minutes,
                    "done_at": stopped_at,
                    "attachment_ids": attachments,
                }
            )
            await tickets_api.add_comment(ref, comment, page.auth, db)
    except ValidationError:
        return await fail(page.t("comum.erroInesperado"))
    except HTTPException as exc:
        return await fail(page.api_message(exc))
    if stopped_at:
        await timers.discard(db, page.auth, ticket)
    response = RedirectResponse(f"/chamados/{number}", status_code=303)
    page.flash(
        response, ("success", page.t(f"chamado.feito.{acao}" if acao else "chamado.comentado"))
    )
    return response


@router.post("/chamados/{number:int}/tarefas/{comment_id}")
async def edit_comment(
    number: int,
    comment_id: str,
    page: LoggedPageDep,
    db: DB,
    request: Request,
    csrf_token: Field = "",
    texto: Field = "",
    tempo: Field = "",
    feita_data: Field = "",
    feita_hora: Field = "",
    feita_ajustado: Field = "",
) -> Response:
    """O autor edita o texto, o tempo gasto e a data e hora da tarefa a qualquer momento."""
    check_csrf(page, csrf_token)
    form = CommentForm(
        body=texto,
        time=tempo,
        done=DateTimeInput.from_form(feita_data, feita_hora, feita_ajustado),
        comment_id=comment_id,
    )

    def back(message: str) -> RedirectResponse:
        """Tarefa que não existe ou não é de quem pediu: não há formulário onde mostrar."""
        response = RedirectResponse(f"/chamados/{number}", status_code=303)
        page.flash(response, ("error", message))
        return response

    try:
        comment_uuid = UUID.validate_python(comment_id)
        minutes = parse_duration(tempo)
    except ValidationError:
        return back(page.t("comum.erroInesperado"))
    except ValueError:
        form.error = page.t("chamado.tempoInvalido")
    else:
        if form.done.invalid:
            form.error = page.t("dataHora.invalida")
    if form.error is None:
        try:
            data = CommentIn.model_validate(
                {
                    "body": texto,
                    "time_spent_minutes": minutes,
                    "done_at": form.done.value() or datetime.now(UTC),
                    "attachment_ids": await _uploads_in_text(page, db, texto),
                }
            )
            await tickets_api.edit_comment(str(number), comment_uuid, data, page.auth, db)
        except ValidationError:
            form.error = page.t("comum.erroInesperado")
        except HTTPException as exc:
            if exc.status_code in (403, 404):
                return back(page.api_message(exc))
            form.error = page.api_message(exc)
        else:
            return RedirectResponse(f"/chamados/{number}#tarefa-{comment_id}", status_code=303)
    return await _ticket_page(page, db, request, number, comment=form, status_code=422)


@router.post("/chamados/{number:int}/tarefas/{comment_id}/remover")
async def remove_comment(
    number: int, comment_id: str, page: LoggedPageDep, db: DB, csrf_token: Field = ""
) -> Response:
    return await _act(
        page,
        number,
        csrf_token,
        lambda: tickets_api.delete_comment(
            str(number), UUID.validate_python(comment_id), page.auth, db
        ),
        None,
    )


async def _timer_action(
    number: int,
    page: LoggedPage,
    db: DB,
    csrf_token: str,
    action: Callable[[DB, Auth, Ticket], Awaitable[None]],
) -> RedirectResponse:
    """Iniciar, parar ou descartar o cronômetro: volta ao chamado. Pelo HTMX, a tela troca só o
    cronômetro (e, ao parar, o tempo da tarefa nova), sem perder o texto que está sendo escrito;
    o app.js avisa o topo (o evento `cronometro`)."""
    check_csrf(page, csrf_token)
    response = RedirectResponse(f"/chamados/{number}#cronometro", status_code=303)
    try:
        ticket = await tickets_service.load(db, page.auth, str(number))
        await action(db, page.auth, ticket)
    except HTTPException as exc:
        page.flash(response, ("error", page.api_message(exc)))
    return response


@router.post("/chamados/{number:int}/cronometro/iniciar")
async def start_timer(number: int, page: LoggedPageDep, db: DB, csrf_token: Field = "") -> Response:
    return await _timer_action(number, page, db, csrf_token, timers.start)


@router.post("/chamados/{number:int}/cronometro/parar")
async def stop_timer(number: int, page: LoggedPageDep, db: DB, csrf_token: Field = "") -> Response:
    return await _timer_action(number, page, db, csrf_token, timers.stop)


@router.post("/chamados/{number:int}/cronometro/descartar")
async def discard_timer(
    number: int, page: LoggedPageDep, db: DB, csrf_token: Field = ""
) -> Response:
    return await _timer_action(number, page, db, csrf_token, timers.discard)


@router.get("/chamados/cronometros")
async def running_timers(page: PageDep, db: DB) -> Response:
    """O aviso do topo, perguntado a cada minuto e a cada mudança: os cronômetros ligados. Sem
    sessão, não leva ao login: o 286 faz o HTMX parar de perguntar (como o da agenda)."""
    if page.auth is None or page.auth.user.must_change_password or page.is_client:
        return Response(status_code=286, headers={"HX-Reswap": "none"})
    return page.render("tickets/_cronometros.html", running=await timers.running(db, page.auth))
