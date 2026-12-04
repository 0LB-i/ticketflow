"""Chat do WhatsApp (/whatsapp): as conversas dos números dos grupos da pessoa, no jeito do WhatsApp
Web, com as abas Todas e Não lidas e o filtro por etiqueta (clicar de novo na aba aberta inverte a
ordem), as etiquetas de cada número (só no TicketFlow), as conversas fixadas de cada pessoa (no
topo, na ordem que ela arrasta), a busca (a do topo da tela, aqui só no WhatsApp: conversas pelo
nome ou número e mensagens pelo texto), as fotos dos contatos e dos grupos, o envio de texto, de
arquivos (respondendo a uma mensagem), de contatos e da localização, encaminhar para outras
conversas do número, apagar para todos, editar e os ticks. A conversa aberta e a lista se atualizam
pelos avisos do banco (SSE, `GET /whatsapp/eventos`, `modules/whatsapp/push`), com uma reserva a
cada 60 s: a conversa pela `versao` e a lista pela impressão (`lista`), 204 sem mudança. As regras
ficam em `modules/whatsapp/service`.
"""

import hashlib
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)

from chamados.core.i18n import translate
from chamados.core.timezone import LOCAL_TZ
from chamados.db.session import DB
from chamados.modules.clients.models import Client
from chamados.modules.identity.sessions import cookie_names
from chamados.modules.internal_chat import service as internal_chat
from chamados.modules.quick_replies import service as quick_replies
from chamados.modules.tickets import queries as ticket_queries
from chamados.modules.tickets.schemas import TicketListItem
from chamados.modules.whatsapp import messages as whatsapp_messages
from chamados.modules.whatsapp import panel as whatsapp_panel
from chamados.modules.whatsapp import push, service
from chamados.modules.whatsapp import tags as whatsapp_tags
from chamados.modules.whatsapp.bridge import Bridge, BridgeError, get_bridge, media_dir
from chamados.modules.whatsapp.models import WhatsAppChannel, WhatsAppChat, WhatsAppMessage
from chamados.web.formatting import format_date, format_international_phone
from chamados.web.page import LoggedPage, LoggedPageDep, PageDep, check_csrf
from chamados.web.tickets import ACTIVE_KINDS
from chamados.web.whatsapp_text import links

router = APIRouter()

Field = Annotated[str, Form()]
URL = "/whatsapp"


def bridge_dep(request: Request) -> Bridge:
    return get_bridge(request.app.state.settings)


BridgeDep = Annotated[Bridge, Depends(bridge_dep)]


def contact_label(jid: str) -> str:
    """O número do contato (+55 (11) 99999-0000), quando a conversa ainda não tem nome."""
    user = jid.split("@", 1)[0]
    if jid.endswith("@s.whatsapp.net") and user.isdigit():
        return format_international_phone(user)
    return user


def chat_label(chat: WhatsAppChat) -> str:
    """O nome da conversa na tela: o de exibição (só do TicketFlow), o do WhatsApp ou o número."""
    return chat.display_name or chat.name or contact_label(chat.jid)


def _uuid(value: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(value) if value else None
    except ValueError:
        return None


@dataclass
class Bubble:
    message: WhatsAppMessage
    day: str | None  # o separador do dia, na primeira mensagem de cada dia
    time: str
    # O nome em cima do balão: quem do TicketFlow respondeu, ou quem mandou no grupo.
    who: str | None
    # A mensagem respondida (quando está guardada) e de quem ela é.
    reply: WhatsAppMessage | None = None
    reply_who: str | None = None
    # A primeira de uma sequência da mesma pessoa (ou do dia): leva a pontinha e o nome, e o
    # espaço maior em cima; as seguintes ficam juntas, como no WhatsApp.
    first: bool = True
    # À direita: as que a pessoa da tela mandou e as do número sem autor (pelo celular, a resposta
    # automática). As de outra pessoa do TicketFlow vão à esquerda, como num grupo, num tom mais
    # fraco do balão enviado (bg-balao-colega).
    mine: bool = True


class Labels:
    """Hora e dia no fuso da máquina e no idioma da tela."""

    def __init__(self, page: LoggedPage) -> None:
        self.page = page
        self.today = datetime.now(UTC).astimezone(LOCAL_TZ).date()

    def time(self, value: datetime) -> str:
        t = value.astimezone(LOCAL_TZ)
        if self.page.locale == "en":
            return f"{t.hour % 12 or 12}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"
        return t.strftime("%H:%M")

    def day(self, value: date) -> str:
        if value == self.today:
            return self.page.t("whatsapp.hoje")
        if value == self.today - timedelta(days=1):
            return self.page.t("whatsapp.ontem")
        return format_date(self.page.locale, value)

    def when(self, value: datetime | None) -> str:
        """Na lista: a hora, se foi hoje; senão o dia."""
        if value is None:
            return ""
        local = value.astimezone(LOCAL_TZ).date()
        return self.time(value) if local == self.today else self.day(local)


def _who(page: LoggedPage, chat: WhatsAppChat, m: WhatsAppMessage) -> str | None:
    """Quem mandou: quem do TicketFlow respondeu (ou o celular), ou quem mandou no grupo."""
    if m.automatic:
        return page.t("whatsapp.respostaAutomatica")
    if m.from_me:
        return m.author.display_name if m.author else page.t("whatsapp.peloCelular")
    if chat.is_group:
        return m.sender_name or (contact_label(m.sender_jid) if m.sender_jid else None)
    return None


@dataclass
class _Sender:
    from_me: bool
    who: str | None
    jid: str | None  # só no grupo, de quem escreveu

    def same(self, other: "_Sender") -> bool:
        """A mesma pessoa. No grupo, o mesmo participante pode vir pelo LID numa mensagem e pelo
        número na outra (antes e depois de a ponte conhecer o par): aí vale o nome."""
        if (self.from_me, self.who) != (other.from_me, other.who):
            return False
        if self.jid == other.jid or not (self.jid and other.jid):
            return True
        return self.jid.endswith("@lid") != other.jid.endswith("@lid")


def _bubbles(
    page: LoggedPage,
    chat: WhatsAppChat,
    messages: list[WhatsAppMessage],
    replies: dict[str, WhatsAppMessage],
) -> list[Bubble]:
    labels = Labels(page)
    bubbles = []
    previous: date | None = None
    sender: _Sender | None = None
    for m in messages:
        local = m.sent_at.astimezone(LOCAL_TZ).date()
        day = labels.day(local) if local != previous else None
        who = _who(page, chat, m)
        # Quem mandou: o lado, quem respondeu (ou o celular, a resposta automática) e, no grupo,
        # o número de quem escreveu (dois com o mesmo nome não se juntam).
        this = _Sender(m.from_me, who, m.sender_jid if chat.is_group and not m.from_me else None)
        first = day is not None or sender is None or not sender.same(this)
        mine = m.from_me and m.author_id in (None, page.auth.actor.user_id)
        bubble = Bubble(m, day, labels.time(m.sent_at), who, first=first, mine=mine)
        sender = this
        if m.reply_to_wa_id and (r := replies.get(m.reply_to_wa_id)) is not None:
            bubble.reply = r
            bubble.reply_who = _who(page, chat, r) or chat_label(chat)
        bubbles.append(bubble)
        previous = local
    return bubbles


FILTERS = ("todas", "nao_lidas", "grupos")  # grupos: a etiqueta fixa, de todo número
ORDERS = ("recentes", "antigas")


def _filter(value: str | None) -> str:
    """A aba da lista: Todas, Não lidas, a etiqueta fixa Grupos ou uma das do número (o id dela;
    `_render` confere que é do número)."""
    if value in FILTERS:
        return value
    tag = _uuid(value)
    return str(tag) if tag else "todas"


def _order(value: str | None) -> str:
    return value if value in ORDERS else "recentes"


def row_keys(rows: list[tuple[int, str]], context: str) -> dict[int, str]:
    """A chave de cada linha da lista (o `data-v` do <li>), na ordem: a impressão da conversa
    (service.list_state: mensagem nova, os ticks, as não lidas, a fixada, os nomes, a foto) e o
    que muda todas as linhas (`context`: o dia, que vira a hora em "Ontem"; se a pessoa é
    responsável, o menu; os filtros nos links; o token dos formulários)."""
    return {
        chat_id: hashlib.sha1(f"{md5}|{context}".encode(), usedforsecurity=False).hexdigest()[:10]
        for chat_id, md5 in rows
    }


def list_version(
    state: service.ListState,
    keys: dict[int, str],
    found: list[tuple[WhatsAppMessage, WhatsAppChat]],
    today: date,
) -> str:
    """O que a lista mostra: as linhas (`keys`, na ordem), o dia, as mensagens achadas pela busca e
    os números nas abas (as conversas não lidas do WhatsApp e do chat interno). A atualização da
    lista só volta quando muda (204 sem mudança): menos dados pela rede e a tela não se redesenha
    à toa."""
    parts = [
        today,
        list(keys.values()),
        state.manager,
        state.internal_unread,
        state.whatsapp_unread,
        *(m.id for m, _ in found),
    ]
    return hashlib.sha1(repr(parts).encode(), usedforsecurity=False).hexdigest()[:16]


# Os alvos que só precisam da conversa (o #conversa, com a busca do topo, as abas e o painel por
# fora): abrir uma conversa pela lista e o que troca as mensagens (a atualização da conversa aberta,
# enviar, apagar, editar). A lista fica na tela, sem ser montada de novo no servidor nem no
# navegador.
CONVERSATION_TARGETS = {"conversa", "mensagens"}
# A conversa pedida antes do clique (whatsapp.js, ao parar o mouse sobre ela na lista).
PRELOADED = "HX-Preloaded"


async def _render(
    page: LoggedPage,
    db: DB,
    *,
    channel_id: uuid.UUID | None = None,
    chat: WhatsAppChat | None = None,
    filtro: str = "todas",
    ordem: str = "recentes",
    q: str = "",
    only_list: bool = False,
    known_list: str | None = None,
    known_rows: str | None = None,
    known_tags: str | None = None,
    messages: list[WhatsAppMessage] | None = None,
    draft: str = "",
    error: str | None = None,
    status_code: int = 200,
) -> Response:
    only_chat = not only_list and page.request.headers.get("HX-Target") in CONVERSATION_TARGETS
    channels: list[WhatsAppChannel] = []
    channel: WhatsAppChannel | None = None
    if chat is not None and only_chat:
        # Só a conversa: o número veio com ela (get_chat), na sessão; em geral, sem consulta.
        channel = await db.get(WhatsAppChannel, chat.channel_id)
    else:
        # A página inteira: os números (o seletor) e o da tela.
        channels = list(await service.visible_channels(db, page.auth.actor))
        if chat is not None:
            channel = next((c for c in channels if c.id == chat.channel_id), None)
        elif channels:
            channel = next((c for c in channels if c.public_id == channel_id), channels[0])
    # A etiqueta do filtro (a aba). A de outro número, ou apagada, vale como Todas.
    tag = None
    if channel and filtro not in FILTERS:
        tag = await whatsapp_tags.find_tag(db, channel.id, uuid.UUID(filtro))
    if filtro not in FILTERS and tag is None:
        filtro = "todas"
    # Lida antes de montar a lista: a conversa aberta já sai da aba Não lidas. Sem a lista na
    # resposta, ela se atualiza na hora (o número de não lidas dela e o da aba WhatsApp). A
    # pré-carga (o mouse parado sobre a conversa na lista, PRELOADED) não marca: quem a usa, ao
    # clicar, marca por POST …/lida.
    list_changed = False
    if chat is not None and not only_list:
        if messages is None:
            messages = await service.list_messages(db, chat)
        if page.request.headers.get(PRELOADED) != "true":
            read = await service.mark_read(db, chat, page.auth.actor.user_id)
            list_changed = only_chat and read
    messages = messages or []
    # Os endereços da tela: os links da lista e das abas levam o filtro, a ordem e a busca; as
    # ações voltam para `here` (onde a tela está).
    busca = f"&q={quote(q)}" if q else ""
    suffix = f"?filtro={filtro}&ordem={ordem}{busca}"
    if chat is not None:
        here = f"{URL}/conversa/{chat.public_id}{suffix}"
    else:
        here = URL + suffix + (f"&numero={channel.public_id}" if channel else "")
    labels = Labels(page)
    screen = {
        "channel": channel,
        "chat": chat,
        "filtro": filtro,
        "ordem": ordem,
        "q": q,
        "busca": busca,
        "suffix": suffix,
        "here": here,
        "when": labels.when,
        "contact_label": contact_label,
        "chat_label": chat_label,
        "etiqueta": tag,
    }

    def with_tags(tags: list[service.TagView]) -> dict[str, object]:
        """As etiquetas do número e a versão delas, onde o filtro das abas aparece (a página, o
        _trecho.html e a lista inteira). Vêm na consulta da lista (`list_state`) ou, ao abrir uma
        conversa, com o responsável (`screen_tags`)."""
        return {**screen, "etiquetas": tags, "etiquetas_v": service.tags_version(tags)}

    if chat is not None and only_chat:
        # O "Gerenciar etiquetas" do filtro (whatsapp/_filtros.html), só dos responsáveis.
        manager, tags = await service.screen_tags(db, page.auth.actor.user_id, chat.channel_id)
        response = page.render(
            "whatsapp/_trecho.html",
            status_code=status_code,
            **with_tags(tags),
            manager=manager,
            **await _conversation(page, db, chat, messages, draft, error),
        )
        if list_changed:
            response.headers.update(LIST_CHANGED)
        return response
    # Primeiro a impressão da lista (uma consulta): sem mudança, 204 sem montá-la.
    unread, oldest_first, search = filtro == "nao_lidas", ordem == "antigas", q or None
    state = await service.list_state(
        db,
        page.auth.actor,
        channel,
        internal_chat.unread_count(page.auth.actor.user_id),
        unread=unread,
        oldest_first=oldest_first,
        search=search,
        tag=tag.id if tag else None,
        groups=filtro == "grupos",
    )
    found = await service.search_messages(db, channel, q) if channel and q else []
    csrf = page.request.cookies.get(cookie_names(page.request.app.state.settings).csrf, "")
    keys = row_keys(state.rows, f"{labels.today}|{state.manager}|{suffix}|{csrf}")
    lista = list_version(state, keys, found, labels.today)
    # As etiquetas do número mudaram (criar, renomear, trocar a cor, apagar): a lista volta
    # inteira, com o filtro das abas de agora (a etiqueta escolhida pode ter sido apagada).
    tags_changed = known_tags is not None and known_tags != service.tags_version(state.tags)
    if known_list is not None and known_list == lista and not tags_changed:
        return Response(status_code=204)  # a atualização da lista: nada mudou
    # A atualização da lista, com as linhas que a tela tem (`known_rows`): só as que mudaram
    # (whatsapp/_linhas.html; o whatsapp.js as encaixa e põe todas na ordem). Na busca e sem
    # conversas, a lista inteira.
    partial = only_list and known_rows and keys and not q and not tags_changed
    known = set(known_rows.split(".")) if partial and known_rows else None
    changed = None if known is None else [i for i, key in keys.items() if key not in known]
    rows = (
        await service.list_chats(
            db,
            channel,
            user_id=page.auth.actor.user_id,
            unread=unread,
            oldest_first=oldest_first,
            search=search,
            only=changed,
            tag=tag.id if tag else None,
            groups=filtro == "grupos",
        )
        if channel and changed != []
        else []
    )
    if known is not None:
        response = page.render(
            "whatsapp/_linhas.html",
            status_code=status_code,
            **screen,
            rows=rows,
            keys=keys,
            lista=lista,
            manager=state.manager,
            interno_nao_lidas=state.internal_unread,
            whatsapp_nao_lidas=state.whatsapp_unread,
        )
        response.headers["HX-Lista"] = "linhas"
        return response
    return page.render(
        "whatsapp/index.html",
        status_code=status_code,
        **with_tags(state.tags),
        **(
            await _conversation(page, db, chat, messages, draft, error, empty=only_list)
            if chat
            else {}
        ),
        channels=channels,
        rows=rows,
        found=found,
        keys=keys,
        lista=lista,
        # As opções do menu de cada conversa (hoje, bloquear) dependem disto.
        manager=state.manager,
        interno_nao_lidas=state.internal_unread,
        whatsapp_nao_lidas=state.whatsapp_unread,
    )


async def _conversation(
    page: LoggedPage,
    db: DB,
    chat: WhatsAppChat,
    messages: list[WhatsAppMessage],
    draft: str,
    error: str | None,
    *,
    empty: bool = False,
) -> dict[str, object]:
    """O que a conversa aberta (whatsapp/_conversa.html) mostra. `empty`: na atualização da lista,
    que só usa o #conversas, sem as consultas. Trocando só o #mensagens (a atualização da conversa
    aberta, enviar, apagar, editar: `hx-select`), sem o que fica fora dele."""
    outside = not empty and page.request.headers.get("HX-Target") != "mensagens"
    replies = await service.replied(db, chat, messages)
    return {
        "bubbles": _bubbles(page, chat, messages, replies),
        # Encaminhar só aparece com outra conversa no número (a lista vem ao abrir a janela).
        "can_forward": not empty and await service.can_forward(db, chat),
        "forwardable": service.forwardable,
        # Apagar para todos: só as que a pessoa mandou, no prazo do WhatsApp.
        "can_delete": lambda m: whatsapp_messages.can_delete(m, page.auth.actor.user_id),
        # Editar: só o texto que a pessoa mandou, nos 15 minutos do WhatsApp.
        "can_edit": lambda m: whatsapp_messages.can_edit(m, page.auth.actor.user_id),
        # As mensagens rápidas da pessoa (a janela do menu Anexar e as opções do //).
        "quick_replies": (
            await quick_replies.list_for(db, page.auth.actor.user_id) if outside else []
        ),
        "version": service.version(messages),
        "inline": whatsapp_messages.inline_mime,
        "draft": draft,
        "error": error,
    }


@router.get(URL)
async def whatsapp_page(
    page: LoggedPageDep,
    db: DB,
    numero: str | None = None,
    filtro: str | None = None,
    ordem: str | None = None,
    q: str = "",
) -> Response:
    # Sem número do WhatsApp nos grupos da pessoa, a tela abre no chat interno.
    if not await service.visible_channels(db, page.auth.actor):
        return RedirectResponse(URL + "/interno", status_code=303)
    return await _render(
        page,
        db,
        channel_id=_uuid(numero),
        filtro=_filter(filtro),
        ordem=_order(ordem),
        q=q.strip(),
    )


@router.get(URL + "/conversa/{chat_id}")
async def chat_page(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    versao: str | None = None,
    filtro: str | None = None,
    ordem: str | None = None,
    q: str = "",
) -> Response:
    chat = await _chat(page, db, chat_id)
    # A atualização da conversa aberta (o aviso do SSE ou a reserva de 60 s): a versão numa
    # consulta, sem carregar as mensagens.
    if versao is not None and versao == await service.current_version(db, chat):
        return Response(status_code=204)  # nada mudou: o HTMX não troca nada
    return await _render(
        page, db, chat=chat, filtro=_filter(filtro), ordem=_order(ordem), q=q.strip()
    )


@router.get(URL + "/aviso")
async def unread_badge(page: PageDep, db: DB) -> Response:
    """A bolinha do WhatsApp no menu: as conversas com mensagem não lida, do WhatsApp e do chat
    interno, perguntada a cada minuto e, na tela do chat, junto com a lista (o evento
    whatsapp-lista, que ler uma conversa e os avisos do banco disparam). O app.js soma
    o número ao da agenda no título da aba. Sem sessão, como o aviso da agenda: o 286 faz o HTMX
    parar de perguntar."""
    if page.auth is None or page.auth.user.must_change_password or page.is_client:
        return Response(status_code=286, headers={"HX-Reswap": "none"})
    count = await service.unread_total(
        db, page.auth.actor, internal_chat.unread_count(page.auth.actor.user_id)
    )
    return page.render("whatsapp/_aviso.html", count=count)


@router.get(URL + "/eventos")
async def events(request: Request, page: LoggedPageDep, db: DB) -> Response:
    """Os avisos para a tela aberta (SSE, modules/whatsapp/push.py): as conversas que mudaram nos
    números da pessoa e o chat interno dela. O whatsapp.js atualiza a lista e a conversa aberta."""
    channels = {c.id for c in await service.visible_channels(db, page.auth.actor)}
    # O stream fica aberto: a conexão do banco volta ao pool antes.
    await db.close()
    return StreamingResponse(
        push.stream(request.app.state.whatsapp_push, channels, page.auth.actor.user_id),
        media_type="text/event-stream",
        # Sem o buffer do nginx: cada aviso sai na hora.
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.get(URL + "/lista")
async def chat_list(
    page: LoggedPageDep,
    db: DB,
    numero: str | None = None,
    aberta: str | None = None,
    filtro: str | None = None,
    ordem: str | None = None,
    q: str = "",
    lista: str | None = None,
    linhas: str | None = None,
    etiquetas: str | None = None,
) -> Response:
    """A atualização da lista de conversas: 204 quando nada mudou desde `lista`; com `linhas` (as
    chaves das linhas que a tela tem, separadas por ponto), só as que mudaram e a ordem. A conversa
    aberta vem marcada: `aberta` vem do #conversa (trocar de conversa não troca a lista, e o
    endereço dela não muda). `etiquetas`: a versão das etiquetas que o filtro das abas mostra."""
    chat = None
    if aberta:
        try:
            chat = await service.get_chat(db, page.auth.actor, _uuid(aberta) or uuid.UUID(int=0))
        except HTTPException as exc:
            # A aberta acabou de ser bloqueada: a lista vem sem ela (a conversa volta à lista).
            if exc.status_code != 404:
                raise
    return await _render(
        page,
        db,
        channel_id=_uuid(numero),
        chat=chat,
        filtro=_filter(filtro),
        ordem=_order(ordem),
        q=q.strip(),
        only_list=True,
        known_list=lista,
        known_rows=linhas,
        known_tags=etiquetas,
    )


# A lista se atualiza na hora (o #conversas escuta este evento, além dos avisos do SSE).
LIST_CHANGED = {"HX-Trigger": "whatsapp-lista"}


@router.post(URL + "/conversa/{chat_id}/lida")
async def read(chat_id: str, page: LoggedPageDep, db: DB, csrf_token: Field = "") -> Response:
    """Marca como lida a conversa aberta com a pré-carga (o GET dela não marca); havendo não
    lidas, a lista se atualiza."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    had_unread = await service.mark_read(db, chat, page.auth.actor.user_id)
    return Response(status_code=204, headers=LIST_CHANGED if had_unread else None)


@router.post(URL + "/conversa/{chat_id}/fixar")
async def toggle_pin(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    fixar: Field = "1",
    painel: Field = "",
) -> Response:
    """Fixa (ou, com `fixar=0`, desafixa) a conversa no topo da lista de quem clicou. Do painel
    (`painel`), volta o painel, com o botão trocado."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    if fixar == "0":
        await service.unpin(db, page.auth.actor.user_id, chat)
    else:
        await service.pin(db, page.auth.actor.user_id, chat)
    if painel:
        response = await _panel(page, db, bridge, chat)
        response.headers.update(LIST_CHANGED)
        return response
    if page.request.headers.get("HX-Request"):
        return Response(status_code=204, headers=LIST_CHANGED)
    return RedirectResponse(f"{URL}/conversa/{chat.public_id}", status_code=303)


@router.post(URL + "/fixadas/ordem")
async def reorder_pins(
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    conversas: Annotated[list[str] | None, Form()] = None,
) -> Response:
    """A nova ordem das fixadas, depois de arrastar (static/js/whatsapp.js)."""
    check_csrf(page, csrf_token)
    ids = [i for i in (_uuid(c) for c in conversas or []) if i is not None]
    await service.reorder_pins(db, page.auth.actor.user_id, ids)
    return Response(status_code=204, headers=LIST_CHANGED)


# Painel lateral (o nome da conversa no topo abre): os dados do contato ou do grupo, o nome de
# exibição e, no grupo, renomear, adicionar participantes e trocar a foto. As ações devolvem o
# painel de novo, com o aviso, e atualizam a lista e o nome no topo. Com erro, ou depois de
# adicionar, o campo da ação (`editing`) volta aberto.


async def _panel(
    page: LoggedPage,
    db: DB,
    bridge: Bridge,
    chat: WhatsAppChat,
    *,
    ok: str | None = None,
    error: str | None = None,
    added: list[whatsapp_panel.Added] | None = None,
    editing: str | None = None,
    changed: bool = False,
    status_code: int = 200,
) -> HTMLResponse:
    info = await whatsapp_panel.chat_info(db, bridge, chat)
    if info.error:
        info.error = translate(info.error, page.locale)
    clients = await service.chat_clients(db, chat)
    manager = await service.is_manager(db, page.auth.user.id, chat.channel_id)
    # O atalho "Adicionar este telefone a um cliente": a conversa individual com o telefone do
    # Brasil que não bate com nenhum cliente, para quem edita clientes.
    phone = service.phone_for_client(chat) if not clients and page.can("client.manage") else None
    active = list(await service.active_clients(db)) if manager or phone else []
    options = list(active) if manager else []
    # O escolhido que foi inativado continua na lista (senão, salvar o trocaria sem querer).
    options += [c for c in clients if chat.client_id == c.id and c not in options]
    response = page.render(
        "whatsapp/_painel.html",
        status_code=status_code,
        chat=chat,
        info=info,
        clients=clients,
        manager=manager,
        client_options=options,
        phone=phone,
        phone_clients=active if phone else [],
        tickets=await _client_tickets(page, db, clients),
        tickets_shown=TICKETS_SHOWN,
        etiquetas=await whatsapp_tags.tags(db, chat.channel_id),
        chat_etiquetas=(await whatsapp_tags.chat_tags(db, [chat.id])).get(chat.id, []),
        pinned=await service.is_pinned(db, page.auth.actor.user_id, chat),
        photos=await whatsapp_messages.media_messages(db, chat, ("image",), 4),
        ok=ok,
        error=error,
        added=added or [],
        editing=editing,
        changed=changed,
        contact_label=contact_label,
        chat_label=chat_label,
        # A data simples, sem o "Hoje" da conversa: "2 desde 04/12/2026".
        day=lambda value: format_date(page.locale, value.astimezone(LOCAL_TZ).date()),
    )
    if changed:
        response.headers.update(LIST_CHANGED)
    return response


TICKETS_SHOWN = 5


async def _client_tickets(page: LoggedPage, db: DB, clients: list[Client]) -> list[TicketListItem]:
    """Os chamados em andamento (aberto, aguardando, entregue) dos clientes da conversa que a
    pessoa vê, na ordem da fila Todos: um a mais que os do painel, para ele saber se há mais."""
    if not clients:
        return []
    found = await ticket_queries.list_page(
        db,
        page.auth,
        view="all",
        team=None,
        assignee=None,
        kinds=ACTIVE_KINDS,
        q=None,
        limit=TICKETS_SHOWN + 1,
        cursor=None,
        clients=[c.public_id for c in clients],
    )
    return found.items


def _error(page: LoggedPage, exc: HTTPException | BridgeError) -> str:
    """A mensagem do erro no idioma da tela: a regra recusou, ou a ponte (ou o WhatsApp)."""
    if isinstance(exc, HTTPException):
        return page.api_message(exc)
    return translate(str(exc), page.locale)


async def _chat(page: LoggedPage, db: DB, chat_id: str) -> WhatsAppChat:
    """A conversa, com o acesso. A que sumiu com a tela aberta (bloqueada pelo responsável, ou
    juntada à do número pelo LID) leva a tela de volta à lista, em vez de deixá-la parada."""
    try:
        return await service.get_chat(db, page.auth.actor, _uuid(chat_id) or uuid.UUID(int=0))
    except HTTPException as exc:
        if exc.status_code == 404 and page.request.headers.get("HX-Request"):
            exc.headers = {**(exc.headers or {}), "HX-Redirect": URL}
        raise


@router.get(URL + "/conversa/{chat_id}/dados")
async def panel(chat_id: str, page: LoggedPageDep, db: DB, bridge: BridgeDep) -> HTMLResponse:
    return await _panel(page, db, bridge, await _chat(page, db, chat_id))


GALLERY_TABS = ("midia", "documentos", "links")


@router.get(URL + "/conversa/{chat_id}/midia")
async def gallery(chat_id: str, page: LoggedPageDep, db: DB, aba: str = "") -> HTMLResponse:
    """Mídia, documentos e links da conversa (o painel troca para a galeria): as fotos e os
    vídeos, os documentos e os endereços das mensagens, os mais recentes primeiro."""
    chat = await _chat(page, db, chat_id)
    tab = aba if aba in GALLERY_TABS else "midia"
    messages: list[WhatsAppMessage] = []
    found: list[tuple[str, str, WhatsAppMessage]] = []
    if tab == "midia":
        messages = list(
            await whatsapp_messages.media_messages(db, chat, whatsapp_messages.MEDIA_KINDS)
        )
    elif tab == "documentos":
        messages = list(await whatsapp_messages.media_messages(db, chat, ("document",)))
    else:
        for m in await whatsapp_messages.messages_with_links(db, chat):
            found += [(url, href, m) for url, href in links(m.body or "")]
    labels = Labels(page)
    return page.render(
        "whatsapp/_galeria.html",
        chat=chat,
        tab=tab,
        messages=messages,
        links=found[: whatsapp_messages.GALLERY],
        day=lambda value: labels.day(value.astimezone(LOCAL_TZ).date()),
    )


@router.post(URL + "/conversa/{chat_id}/nao-lida")
async def unread(
    chat_id: str, page: LoggedPageDep, db: DB, csrf_token: Field = "", volta: Field = ""
) -> Response:
    """Marca como não lida para quem clicou (o painel) e sai da conversa, como o WhatsApp: aberta,
    ela seria lida de novo. A tela volta para onde estava, ou para a lista do número."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    await service.mark_unread(db, chat, page.auth.actor.user_id)
    return _leave(page, await _back(db, chat, volta))


@router.post(URL + "/conversa/{chat_id}/telefone-cliente")
async def phone_to_client(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    cliente: Field = "",
) -> HTMLResponse:
    """Põe o telefone da conversa no cadastro do cliente escolhido (o atalho do painel)."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    try:
        client = await service.add_phone_to_client(
            db, page.auth, page.request, chat, _uuid(cliente) or uuid.UUID(int=0)
        )
    except HTTPException as exc:
        return await _panel(
            page, db, bridge, chat, error=_error(page, exc), status_code=422, editing="telefone"
        )
    ok = page.t("whatsapp.painel.telefoneSalvo", cliente=client.trade_name or client.name)
    return await _panel(page, db, bridge, chat, ok=ok)


@router.get(URL + "/conversa/{chat_id}/contatos")
async def contact_choices(chat_id: str, page: LoggedPageDep, db: DB) -> HTMLResponse:
    """Os contatos da janela Contato (o menu Anexar), quando ela abre: não vêm com a conversa."""
    chat = await _chat(page, db, chat_id)
    return page.render(
        "whatsapp/_contatos.html",
        contacts=await service.contacts(db, chat.channel_id),
        phone_of=service.phone_of,
        chat_label=chat_label,
    )


@router.get(URL + "/conversa/{chat_id}/destinos")
async def forward_choices(chat_id: str, page: LoggedPageDep, db: DB) -> HTMLResponse:
    """As conversas da janela Encaminhar, quando ela abre: não vêm com a conversa."""
    chat = await _chat(page, db, chat_id)
    return page.render(
        "whatsapp/_destinos.html",
        targets=await service.forward_targets(db, chat),
        chat_label=chat_label,
        contact_label=contact_label,
    )


@router.get(URL + "/novo-grupo/contatos")
async def new_group_contacts(page: LoggedPageDep, db: DB, numero: str = "") -> HTMLResponse:
    """Os contatos do número na janela Novo grupo, quando ela abre."""
    channel = await whatsapp_panel.visible_channel(db, page.auth.actor, _uuid(numero))
    return page.render(
        "whatsapp/_novo.html",
        part="contatos",
        contacts=await service.contacts(db, channel.id),
        phone_of=service.phone_of,
        chat_label=chat_label,
    )


@router.post(URL + "/nova-conversa")
async def new_chat(
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    numero: Field = "",
    telefone: Field = "",
    nome: Field = "",
) -> Response:
    """Abre a conversa com um número (a nova entra na lista com a primeira mensagem)."""
    check_csrf(page, csrf_token)
    try:
        channel = await whatsapp_panel.visible_channel(db, page.auth.actor, _uuid(numero))
        chat = await whatsapp_panel.start_chat(db, bridge, channel, telefone, nome)
    except (HTTPException, BridgeError) as exc:
        return page.render("whatsapp/_novo.html", part="erro", error=_error(page, exc))
    return _leave(page, f"{URL}/conversa/{chat.public_id}")


@router.post(URL + "/novo-grupo")
async def new_group(
    request: Request,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    numero: Field = "",
    nome: Field = "",
    numeros: Field = "",
    foto: Annotated[UploadFile | None, File()] = None,
) -> Response:
    """Cria o grupo (com a foto, se veio) e abre a conversa dele. Se alguém não entrou, ou a foto
    não foi, a janela mostra (com Enviar convite, para quem a privacidade barrou) no lugar do
    formulário."""
    check_csrf(page, csrf_token)
    photo = (
        whatsapp_messages.Upload(foto.filename, foto.content_type, foto.file)
        if foto is not None and foto.filename
        else None
    )
    try:
        channel = await whatsapp_panel.visible_channel(db, page.auth.actor, _uuid(numero))
        media = media_dir(request.app.state.settings)
        new = await whatsapp_panel.create_group(db, bridge, media, channel, nome, numeros, photo)
    except (HTTPException, BridgeError) as exc:
        return page.render("whatsapp/_novo.html", part="erro", error=_error(page, exc))
    chat = new.chat
    url = f"{URL}/conversa/{chat.public_id}"
    if not new.photo_error and all(a.status == "200" for a in new.added):
        return _leave(page, url)
    response = page.render(
        "whatsapp/_novo.html",
        part="criado",
        chat=chat,
        added=new.added,
        photo_error=new.photo_error and translate(new.photo_error, page.locale),
        url=url,
        chat_label=chat_label,
    )
    response.headers.update(
        {"HX-Retarget": "#novo-grupo-conteudo", "HX-Reswap": "innerHTML", **LIST_CHANGED}
    )
    return response


@router.post(URL + "/conversa/{chat_id}/nome-exibicao")
async def display_name(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    nome: Field = "",
) -> HTMLResponse:
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    try:
        await whatsapp_panel.set_display_name(db, chat, nome)
    except (HTTPException, BridgeError) as exc:
        return await _panel(
            page, db, bridge, chat, error=_error(page, exc), status_code=422, editing="nome"
        )
    ok = page.t("whatsapp.painel.nomeSalvo")
    return await _panel(page, db, bridge, chat, ok=ok, changed=True)


@router.post(URL + "/conversa/{chat_id}/cliente")
async def chat_client(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    cliente: Field = "",
) -> HTMLResponse:
    """O cliente da conversa (só os responsáveis pelo número): o que a assistente de IA pode
    citar nela. Vazio volta ao do telefone."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    client = (_uuid(cliente) or uuid.UUID(int=0)) if cliente else None
    try:
        await service.set_chat_client(db, page.auth, page.request, chat, client)
    except HTTPException as exc:
        return await _panel(
            page, db, bridge, chat, error=_error(page, exc), status_code=422, editing="cliente"
        )
    return await _panel(page, db, bridge, chat, ok=page.t("whatsapp.painel.clienteSalvo"))


@router.post(URL + "/conversa/{chat_id}/etiquetas")
async def chat_tags(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    etiquetas: Annotated[list[str] | None, Form()] = None,
) -> HTMLResponse:
    """As etiquetas da conversa (qualquer pessoa que atende o número): as marcadas no painel."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    ids = [i for i in (_uuid(e) for e in etiquetas or []) if i is not None]
    changed = await whatsapp_tags.set_chat_tags(db, chat, ids)
    return await _panel(
        page, db, bridge, chat, ok=page.t("whatsapp.etiquetas.salvas"), changed=changed
    )


# As etiquetas do número (a janela "Gerenciar etiquetas", só dos responsáveis): cada ação devolve
# o conteúdo da janela de novo (whatsapp/_etiquetas.html), como as mensagens rápidas. A janela
# tem a lista das etiquetas e, ao criar ou editar uma, o nome, a cor e as conversas dela.


async def _tags_channel(page: LoggedPage, db: DB, numero: str) -> WhatsAppChannel | HTMLResponse:
    """O número das etiquetas, de quem é responsável; senão (deixou de ser, o número sumiu), a
    janela com o aviso no lugar do conteúdo."""
    try:
        return await whatsapp_tags.tag_channel(db, page.auth.actor, _uuid(numero))
    except HTTPException as exc:
        return page.render(
            "whatsapp/_etiquetas.html",
            status_code=exc.status_code,
            channel=None,
            tg_error=_error(page, exc),
        )


async def _tags_dialog(
    page: LoggedPage,
    db: DB,
    channel: WhatsAppChannel,
    *,
    ok: str | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    """A lista das etiquetas."""
    return page.render(
        "whatsapp/_etiquetas.html",
        status_code=status_code,
        channel=channel,
        etiquetas=await whatsapp_tags.tags(db, channel.id),
        tg_ok=ok,
        tg_error=error,
    )


async def _tag_editor(
    page: LoggedPage,
    db: DB,
    channel: WhatsAppChannel,
    tag_id: uuid.UUID | None,
    *,
    q: str = "",
    draft: dict[str, str] | None = None,
    marked: set[str] | None = None,
    before: set[str] | None = None,
    only_chats: bool = False,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    """Criar (sem `tag_id`) ou editar a etiqueta: o nome, a cor e as conversas do número (os
    contatos e os grupos) para marcar; `q` busca entre todas (`only_chats`: só a lista, a busca da
    janela). Cada conversa leva se já tinha a etiqueta (`antes`): salvar muda só as que a pessoa
    marcou ou desmarcou. O que a pessoa já tinha mudado (`marked`, `before`) continua: nas
    conversas da lista, marcado como ela deixou; nas que a busca não mostra, em campos
    escondidos."""
    try:
        tag = await whatsapp_tags.channel_tag(db, channel, tag_id) if tag_id else None
    except HTTPException as exc:
        return await _tags_dialog(
            page, db, channel, error=_error(page, exc), status_code=exc.status_code
        )
    chats, more = await whatsapp_tags.tag_chats(db, channel.id, tag.id if tag else None, q or None)
    marked, before = marked or set(), before or set()

    def state(chat: WhatsAppChat, tagged: bool) -> tuple[WhatsAppChat, bool, bool]:
        key = str(chat.public_id)
        if key in before:
            return chat, key in marked, True
        if key in marked:
            return chat, True, False
        return chat, tagged, tagged

    shown = [state(c, tagged) for c, tagged in chats]
    keys = {str(c.public_id) for c, _ in chats}
    return page.render(
        "whatsapp/_etiquetas.html",
        status_code=status_code,
        channel=channel,
        tg_tag=tag,
        tg_q=q,
        tg_conversas=shown,
        # As mudanças nas conversas que a busca não mostra (vão junto ao salvar).
        tg_poe=sorted(marked - before - keys),
        tg_tira=sorted(before - marked - keys),
        tg_mais=service.CHATS if more else 0,  # as que ficaram de fora: a busca as acha
        tg_so_conversas=only_chats,
        tg_draft=draft or {"nome": tag.name if tag else "", "cor": tag.color if tag else "green"},
        tg_error=error,
        chat_label=chat_label,
        contact_label=contact_label,
    )


@router.get(URL + "/etiquetas")
async def tags_list(page: LoggedPageDep, db: DB, numero: str = "") -> HTMLResponse:
    """A lista das etiquetas (o Voltar da edição)."""
    channel = await _tags_channel(page, db, numero)
    if isinstance(channel, HTMLResponse):
        return channel
    return await _tags_dialog(page, db, channel)


@router.get(URL + "/etiquetas/editar")
async def tag_edit(page: LoggedPageDep, db: DB, numero: str = "", id: str = "") -> HTMLResponse:
    """Criar (sem `id`) ou editar a etiqueta."""
    channel = await _tags_channel(page, db, numero)
    if isinstance(channel, HTMLResponse):
        return channel
    return await _tag_editor(page, db, channel, (_uuid(id) or uuid.UUID(int=0)) if id else None)


@router.post(URL + "/etiquetas/conversas")
async def tag_chats_search(
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    numero: Field = "",
    id: Field = "",
    q: Field = "",
    conversas: Annotated[list[str] | None, Form()] = None,
    antes: Annotated[list[str] | None, Form()] = None,
) -> HTMLResponse:
    """A busca da janela da etiqueta, entre todas as conversas do número: só a lista, com o que a
    pessoa já marcou ou desmarcou (o formulário vai junto)."""
    check_csrf(page, csrf_token)
    channel = await _tags_channel(page, db, numero)
    if isinstance(channel, HTMLResponse):
        return channel
    return await _tag_editor(
        page,
        db,
        channel,
        (_uuid(id) or uuid.UUID(int=0)) if id else None,
        q=q.strip(),
        marked=set(conversas or []),
        before=set(antes or []),
        only_chats=True,
    )


@router.post(URL + "/etiquetas")
async def save_tag(
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    numero: Field = "",
    id: Field = "",
    nome: Field = "",
    cor: Field = "",
    q: Field = "",
    conversas: Annotated[list[str] | None, Form()] = None,
    antes: Annotated[list[str] | None, Form()] = None,
) -> HTMLResponse:
    """Cria a etiqueta do número (ou, com `id`, renomeia e troca a cor). Nas conversas, só o que
    mudou: as marcadas (`conversas`) que não tinham a etiqueta (`antes`) a recebem, e as que
    tinham e foram desmarcadas a perdem."""
    check_csrf(page, csrf_token)
    channel = await _tags_channel(page, db, numero)
    if isinstance(channel, HTMLResponse):
        return channel
    tag_id = (_uuid(id) or uuid.UUID(int=0)) if id else None
    marked, before = set(conversas or []), set(antes or [])
    add = [i for i in map(_uuid, marked - before) if i is not None]
    remove = [i for i in map(_uuid, before - marked) if i is not None]
    try:
        await whatsapp_tags.save_tag(
            db, page.auth, page.request, channel, nome, cor, tag_id, add, remove
        )
    except HTTPException as exc:
        return await _tag_editor(
            page,
            db,
            channel,
            tag_id,
            q=q.strip(),
            draft={"nome": nome, "cor": cor},
            marked=marked,
            before=before,
            error=_error(page, exc),
            status_code=exc.status_code,
        )
    return await _tags_dialog(page, db, channel, ok=page.t("whatsapp.etiquetas.salva"))


@router.post(URL + "/etiquetas/{tag_id}/apagar")
async def delete_tag(
    tag_id: str, page: LoggedPageDep, db: DB, csrf_token: Field = "", numero: Field = ""
) -> HTMLResponse:
    """Apaga a etiqueta do número: sai de todas as conversas."""
    check_csrf(page, csrf_token)
    channel = await _tags_channel(page, db, numero)
    if isinstance(channel, HTMLResponse):
        return channel
    try:
        await whatsapp_tags.delete_tag(
            db, page.auth, page.request, channel, _uuid(tag_id) or uuid.UUID(int=0)
        )
    except HTTPException as exc:
        return await _tags_dialog(
            page, db, channel, error=_error(page, exc), status_code=exc.status_code
        )
    return await _tags_dialog(page, db, channel, ok=page.t("whatsapp.etiquetas.apagada"))


@router.post(URL + "/conversa/{chat_id}/grupo/nome")
async def group_name(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    nome: Field = "",
) -> HTMLResponse:
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    try:
        await whatsapp_panel.rename_group(db, bridge, chat, nome)
    except (HTTPException, BridgeError) as exc:
        return await _panel(
            page, db, bridge, chat, error=_error(page, exc), status_code=422, editing="grupo"
        )
    ok = page.t("whatsapp.painel.grupoRenomeado")
    return await _panel(page, db, bridge, chat, ok=ok, changed=True)


@router.post(URL + "/conversa/{chat_id}/grupo/participantes")
async def group_add(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    numeros: Field = "",
) -> HTMLResponse:
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    try:
        added = await whatsapp_panel.add_to_group(db, bridge, chat, numeros)
    except (HTTPException, BridgeError) as exc:
        return await _panel(
            page,
            db,
            bridge,
            chat,
            error=_error(page, exc),
            status_code=422,
            editing="participantes",
        )
    return await _panel(page, db, bridge, chat, added=added, editing="participantes")


@router.post(URL + "/conversa/{chat_id}/grupo/convidar")
async def group_invite_send(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    numero: Field = "",
    codigo: Field = "",
    vence: Field = "",
) -> HTMLResponse:
    """Manda o convite a quem a privacidade não deixou adicionar (o botão no resultado do
    Adicionar): só a linha dessa pessoa muda, e o resultado das outras continua na tela."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    try:
        await whatsapp_panel.send_group_invite(db, bridge, chat, numero, codigo, vence)
    except (HTTPException, BridgeError) as exc:
        return page.render("whatsapp/_convite_enviado.html", error=_error(page, exc))
    return page.render("whatsapp/_convite_enviado.html", error=None)


@router.get(URL + "/conversa/{chat_id}/grupo/convite")
async def group_invite_link(
    chat_id: str, page: LoggedPageDep, db: DB, bridge: BridgeDep
) -> HTMLResponse:
    """O link de convite do grupo (o painel pede quando a pessoa abre "Link de convite")."""
    chat = await _chat(page, db, chat_id)
    return await _invite(page, db, bridge, chat)


@router.post(URL + "/conversa/{chat_id}/grupo/convite/redefinir")
async def group_invite_reset(
    chat_id: str, page: LoggedPageDep, db: DB, bridge: BridgeDep, csrf_token: Field = ""
) -> HTMLResponse:
    """Um link de convite novo: o antigo para de funcionar."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    return await _invite(page, db, bridge, chat, reset=True)


async def _invite(
    page: LoggedPage, db: DB, bridge: Bridge, chat: WhatsAppChat, *, reset: bool = False
) -> HTMLResponse:
    link, error = None, None
    try:
        link = await whatsapp_panel.invite_link(db, bridge, chat, reset=reset)
    except (HTTPException, BridgeError) as exc:
        error = _error(page, exc)
    return page.render(
        "whatsapp/_convite_link.html", chat=chat, link=link, reset=reset, error=error
    )


@router.post(URL + "/conversa/{chat_id}/grupo/descricao")
async def group_description(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    descricao: Field = "",
) -> HTMLResponse:
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    try:
        await whatsapp_panel.set_group_description(db, bridge, chat, descricao)
    except (HTTPException, BridgeError) as exc:
        return await _panel(
            page, db, bridge, chat, error=_error(page, exc), status_code=422, editing="descricao"
        )
    ok = page.t("whatsapp.painel.descricaoSalva")
    return await _panel(page, db, bridge, chat, ok=ok)


@router.post(URL + "/conversa/{chat_id}/grupo/participante")
async def group_participant(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    participante: Field = "",
    acao: Field = "",
) -> HTMLResponse:
    """Tira do grupo, promove a admin ou tira de admin (o menu de cada participante)."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    try:
        await whatsapp_panel.change_participant(
            db, bridge, page.auth, page.request, chat, participante, acao
        )
    except (HTTPException, BridgeError) as exc:
        return await _panel(page, db, bridge, chat, error=_error(page, exc), status_code=422)
    ok = page.t(f"whatsapp.painel.participanteFeito.{acao}")
    return await _panel(page, db, bridge, chat, ok=ok)


@router.post(URL + "/conversa/{chat_id}/grupo/sair")
async def group_leave(
    chat_id: str, page: LoggedPageDep, db: DB, bridge: BridgeDep, csrf_token: Field = ""
) -> HTMLResponse:
    """O número sai do grupo (só os responsáveis): a conversa fica, com o aviso no painel."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    try:
        await whatsapp_panel.leave_group(db, bridge, page.auth, page.request, chat)
    except (HTTPException, BridgeError) as exc:
        return await _panel(page, db, bridge, chat, error=_error(page, exc), status_code=422)
    return await _panel(page, db, bridge, chat, ok=page.t("whatsapp.painel.saiuDoGrupo"))


@router.post(URL + "/conversa/{chat_id}/grupo/foto")
async def group_picture(
    chat_id: str,
    request: Request,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    foto: Annotated[UploadFile | None, File()] = None,
) -> HTMLResponse:
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    try:
        upload = (
            whatsapp_messages.Upload(foto.filename, foto.content_type, foto.file)
            if foto is not None and foto.filename
            else None
        )
        media = media_dir(request.app.state.settings)
        await whatsapp_panel.set_group_picture(db, bridge, media, chat, upload)
    except (HTTPException, BridgeError) as exc:
        return await _panel(page, db, bridge, chat, error=_error(page, exc), status_code=422)
    ok = page.t("whatsapp.painel.fotoTrocada")
    return await _panel(page, db, bridge, chat, ok=ok)


@router.post(URL + "/conversa/{chat_id}/bloquear")
async def block(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    volta: Field = "",
) -> Response:
    """Bloqueia a conversa (só os responsáveis pelo número; o menu da conversa na lista): ela some
    da lista e a tela volta para onde estava (`volta`), ou para a lista do número, se era a
    conversa aberta. O aviso aparece na volta."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    await service.block_chat(db, page.auth, page.request, chat)
    response = _leave(page, await _back(db, chat, volta))
    page.flash(response, ("success", page.t("whatsapp.bloqueada")))
    return response


async def _back(db: DB, chat: WhatsAppChat, volta: str) -> str:
    """Para onde a tela volta ao sair da conversa (bloquear, marcar como não lida): `volta`, onde
    ela estava, se não é a própria conversa; senão, a lista do número."""
    channel = await db.get(WhatsAppChannel, chat.channel_id)
    url = f"{URL}?numero={channel.public_id}" if channel else URL
    # Só endereços da própria tela (nada de redirecionar para outro site).
    if volta.startswith(URL) and "//" not in volta and str(chat.public_id) not in volta:
        url = volta
    return url


def _leave(page: LoggedPage, url: str) -> Response:
    if page.request.headers.get("HX-Request"):
        return Response(status_code=204, headers={"HX-Redirect": url})
    return RedirectResponse(url, status_code=303)


async def _send_other(
    page: LoggedPage,
    db: DB,
    chat_id: str,
    csrf_token: str,
    filtro: str,
    ordem: str,
    send: Callable[[WhatsAppChat], Awaitable[object]],
) -> Response:
    """O envio da localização ou de um contato: a conversa de novo, ou o erro nela (422)."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    try:
        await send(chat)
    except HTTPException as exc:
        return await _render(
            page,
            db,
            chat=chat,
            filtro=_filter(filtro),
            ordem=_order(ordem),
            error=page.api_message(exc),
            status_code=422,
        )
    return await _render(page, db, chat=chat, filtro=_filter(filtro), ordem=_order(ordem))


@router.post(URL + "/conversa/{chat_id}/localizacao")
async def send_location(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    latitude: Field = "",
    longitude: Field = "",
    filtro: Field = "todas",
    ordem: Field = "recentes",
) -> Response:
    """A localização atual (as coordenadas que o navegador deu, static/js/whatsapp.js)."""
    return await _send_other(
        page,
        db,
        chat_id,
        csrf_token,
        filtro,
        ordem,
        lambda chat: whatsapp_messages.send_location(
            db, bridge, page.auth, chat, latitude, longitude
        ),
    )


@router.post(URL + "/conversa/{chat_id}/contato")
async def send_contact(
    chat_id: str,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    contato: Field = "",
    nome: Field = "",
    telefone: Field = "",
    filtro: Field = "todas",
    ordem: Field = "recentes",
) -> Response:
    """Um contato: um dos do número (`contato`, a conversa) ou o digitado (`nome`, `telefone`)."""
    return await _send_other(
        page,
        db,
        chat_id,
        csrf_token,
        filtro,
        ordem,
        lambda chat: whatsapp_messages.send_contact(
            db,
            bridge,
            page.auth,
            chat,
            contact_id=_uuid(contato),
            name=nome,
            phone=telefone,
        ),
    )


@router.post(URL + "/conversa/{chat_id}/mensagem/{message_id}/apagar")
async def delete(
    chat_id: str,
    message_id: int,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    filtro: Field = "todas",
    ordem: Field = "recentes",
) -> Response:
    """Apaga para todos (some também do WhatsApp do cliente) uma mensagem que a pessoa mandou;
    devolve a conversa, com o aviso no lugar dela (ou o erro)."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    error = None
    try:
        await whatsapp_messages.delete_message(db, bridge, page.auth, chat, message_id)
    except (HTTPException, BridgeError) as exc:
        error = _error(page, exc)
    return await _render(
        page,
        db,
        chat=chat,
        filtro=_filter(filtro),
        ordem=_order(ordem),
        error=error,
        status_code=422 if error else 200,
    )


@router.post(URL + "/conversa/{chat_id}/mensagem/{message_id}/encaminhar")
async def forward(
    chat_id: str,
    message_id: int,
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    volta: Field = "",
    para: Annotated[list[str] | None, Form()] = None,
) -> Response:
    """Encaminha para as conversas escolhidas na janela (do mesmo número) e volta para a conversa
    (`volta`), com o aviso."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    ids = [i for i in (_uuid(c) for c in para or []) if i is not None]
    # Só endereços da própria tela (nada de redirecionar para outro site).
    url = volta if volta.startswith(URL) and "//" not in volta else f"{URL}/conversa/{chat_id}"
    response = RedirectResponse(url, status_code=303)
    try:
        n = await whatsapp_messages.forward(db, page.auth, chat, message_id, ids)
    except HTTPException as exc:
        page.flash(response, ("error", page.api_message(exc)))
    else:
        page.flash(response, ("success", page.t("whatsapp.encaminhada", n=n)))
    return response


@router.get(URL + "/conversa/{chat_id}/foto")
async def avatar(
    chat_id: str,
    request: Request,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    original: bool = False,
) -> FileResponse:
    """A foto do contato ou do grupo: a miniatura do WhatsApp (a lista, o painel) ou, com
    `original` (abrir a foto para ver, com zoom), em tamanho original, que a ponte baixa na
    primeira vez. A URL leva `?v=` com o hash da miniatura (`avatar_hash`): muda com a foto, então
    o navegador a guarda sem perguntar de novo, como a do perfil. Sem a original (a ponte fora do
    ar), a miniatura, sem guardar: da próxima vez tenta de novo."""
    chat = await _chat(page, db, chat_id)
    media = media_dir(request.app.state.settings)
    path = whatsapp_messages.inside_media(media, chat.avatar_path)
    cache = "private, max-age=31536000, immutable"
    if original:
        full = await whatsapp_messages.avatar_original(db, bridge, media, chat, path)
        if full is None:
            cache = "no-store"
        path = full or path
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": cache})


@router.get(URL + "/conversa/{chat_id}/arquivo/{message_id}")
async def media(
    chat_id: str,
    message_id: int,
    request: Request,
    page: LoggedPageDep,
    db: DB,
    baixar: bool = False,
) -> FileResponse:
    """O arquivo de uma mensagem, com o acesso da conversa. Foto, vídeo e áudio dos tipos que o
    navegador mostra abrem na tela; o resto (e todo o resto do cliente) só baixa. Com `baixar`
    (o Baixar da mensagem), até a foto baixa."""
    chat = await _chat(page, db, chat_id)
    media = media_dir(request.app.state.settings)
    message, path = await whatsapp_messages.chat_media(db, media, chat, message_id)
    show = whatsapp_messages.inline_mime(message.mime_type)
    return FileResponse(
        path,
        media_type=show or "application/octet-stream",
        filename=whatsapp_messages.download_name(message.file_name, path, message.mime_type),
        content_disposition_type="inline" if show and not baixar else "attachment",
        # O arquivo de uma mensagem nunca muda: rolar ou reabrir a conversa não baixa de novo.
        headers={"Cache-Control": "private, max-age=31536000, immutable"},
    )


@router.post(URL + "/conversa/{chat_id}/enviar")
async def send(
    chat_id: str,
    request: Request,
    page: LoggedPageDep,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    texto: Field = "",
    filtro: Field = "todas",
    ordem: Field = "recentes",
    responde: Field = "",
    edita: Field = "",
    arquivos: Annotated[list[UploadFile] | None, File()] = None,
    gravacao: Annotated[UploadFile | None, File()] = None,
) -> Response:
    """Envia o texto, os arquivos ou o áudio gravado (`gravacao`, como mensagem de voz); com
    `edita` (a mensagem escolhida no menu), edita o texto dela em vez de enviar outra."""
    check_csrf(page, csrf_token)
    chat = await _chat(page, db, chat_id)
    chosen = [f for f in arquivos or [] if f.filename]
    reply_to = int(responde) if responde.isdigit() else None
    try:
        if edita.isdigit():
            await whatsapp_messages.edit_message(db, bridge, page.auth, chat, int(edita), texto)
        elif gravacao is not None and gravacao.filename:
            recorded = whatsapp_messages.Upload(
                gravacao.filename, gravacao.content_type, gravacao.file
            )
            media = media_dir(request.app.state.settings)
            await whatsapp_messages.send_voice(db, media, page.auth, chat, recorded, reply_to)
        elif chosen:
            uploads = [
                whatsapp_messages.Upload(f.filename or "", f.content_type, f.file) for f in chosen
            ]
            media = media_dir(request.app.state.settings)
            await whatsapp_messages.send_files(db, media, page.auth, chat, uploads, texto, reply_to)
        else:
            await whatsapp_messages.send_text(db, bridge, page.auth, chat, texto, reply_to)
    except (HTTPException, BridgeError) as exc:
        error = _error(page, exc)
        return await _render(
            page,
            db,
            chat=chat,
            filtro=_filter(filtro),
            ordem=_order(ordem),
            draft=texto,
            error=error,
            status_code=422,
        )
    return await _render(page, db, chat=chat, filtro=_filter(filtro), ordem=_order(ordem))
