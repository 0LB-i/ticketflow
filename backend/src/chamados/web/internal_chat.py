"""Chat interno (/whatsapp/interno): as conversas entre as pessoas do TicketFlow, na tela do
WhatsApp (a aba Interno, ao lado da WhatsApp), com a mesma aparência: todas as pessoas (sem o
papel Cliente) e os canais dos grupos da pessoa na lista (o endereço da conversa leva o id da
pessoa ou do grupo), as abas Todas e Não lidas com a ordem, as fixadas, a busca, os
arquivos, os contatos, a localização, os ticks, responder, encaminhar, fixar as mensagens e
apagar para todos. A conversa aberta e a lista se atualizam pelos avisos do banco (o SSE da tela
do WhatsApp, `GET /whatsapp/eventos`), com uma reserva a cada 60 s (204 sem mudança), como no
WhatsApp. As regras ficam em `modules/internal_chat/service`.
"""

import hashlib
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from chamados.core.timezone import LOCAL_TZ
from chamados.db.session import DB
from chamados.modules.identity import profile
from chamados.modules.internal_chat import service
from chamados.modules.internal_chat.models import InternalChatMember, InternalMessage
from chamados.modules.organization.models import Team
from chamados.modules.quick_replies import service as quick_replies
from chamados.modules.whatsapp import messages as whatsapp_messages
from chamados.modules.whatsapp import service as whatsapp_service
from chamados.web.page import LoggedPage, LoggedPageDep, check_csrf
from chamados.web.whatsapp import (
    CONVERSATION_TARGETS,
    Labels,
    NewLine,
    PinnedView,
    SearchHit,
    _count,
    _filter,
    _order,
    _since,
    _uuid,
    chosen_mentions,
    search_snippet,
)

router = APIRouter()

Field = Annotated[str, Form()]
URL = "/whatsapp/interno"
# A lista se atualiza na hora (o #conversas escuta este evento, além dos avisos do SSE).
LIST_CHANGED = {"HX-Trigger": "whatsapp-lista"}


def _files(request: Request) -> Path:
    return service.files_root(request.app.state.settings.files_dir)


@dataclass
class Bubble:
    message: InternalMessage
    day: str | None  # o separador do dia, na primeira mensagem de cada dia
    time: str
    mine: bool
    status: str | None  # o tick das da própria pessoa
    # A primeira de uma sequência da mesma pessoa (ou do dia): leva a pontinha e o espaço maior
    # em cima; as seguintes ficam juntas, como no WhatsApp.
    first: bool = True
    who: str | None = None  # no canal, quem mandou (as das outras pessoas)


def _bubbles(
    page: LoggedPage,
    messages: list[InternalMessage],
    other: InternalChatMember | service.Side | None,
    new_id: int | None = None,
    channel: bool = False,
) -> list[Bubble]:
    """Os balões da conversa. `new_id`: a primeira não lida (a linha das não lidas fica antes
    dela, e ela começa uma sequência). No canal (`channel`), as das outras pessoas levam o nome de
    quem mandou."""
    labels = Labels(page)
    me = page.auth.actor.user_id
    bubbles = []
    previous: date | None = None
    author: int | None = None
    for m in messages:
        local = m.sent_at.astimezone(LOCAL_TZ).date()
        mine = m.author_id == me
        day = labels.day(local) if local != previous else None
        bubbles.append(
            Bubble(
                m,
                day,
                labels.time(m.sent_at),
                mine,
                service.status_of(m, other) if mine and m.deleted_at is None else None,
                first=day is not None or m.author_id != author or m.id == new_id,
                who=m.author.display_name if channel and not mine else None,
            )
        )
        previous = local
        author = m.author_id
    return bubbles


def list_version(
    state: service.ListState, found: list[tuple[InternalMessage, service.Peer]], today: date
) -> str:
    """O que a lista mostra: as pessoas (a impressão delas, service.list_state: nome, foto, a
    última mensagem, o tick, as não lidas, as fixadas), o dia (a hora vira "Ontem"), as mensagens
    achadas pela busca e as abas (o WhatsApp e as não lidas). Sem mudança, a atualização volta
    204."""
    parts = [
        today,
        state.rows,
        state.has_whatsapp,
        state.whatsapp_unread,
        state.internal_unread,
        *(m.id for m, _ in found),
    ]
    return hashlib.sha1(repr(parts).encode(), usedforsecurity=False).hexdigest()[:16]


async def _render(
    page: LoggedPage,
    db: DB,
    *,
    person: service.Peer | None = None,
    filtro: str = "todas",
    ordem: str = "recentes",
    q: str = "",
    only_list: bool = False,
    known_list: str | None = None,
    anteriores: int | None = None,
    quantas: int = service.PAGE,
    draft: str = "",
    error: str | None = None,
    status_code: int = 200,
) -> Response:
    me = page.auth.actor.user_id
    # Abrir a tela do chat interno: o que chegou à pessoa vira ✓✓ para quem mandou.
    await service.mark_delivered(db, me)
    only_chat = (
        person is not None
        and not only_list
        and page.request.headers.get("HX-Target") in CONVERSATION_TARGETS
    )
    # Os endereços da tela: os links da lista e das abas levam o filtro, a ordem e a busca;
    # encaminhar e apagar voltam para `here` (onde a tela está).
    busca = f"&q={quote(q)}" if q else ""
    suffix = f"?filtro={filtro}&ordem={ordem}{busca}"
    here = f"{URL}/{person.public_id}{suffix}" if person else URL + suffix
    labels = Labels(page)
    screen = {
        # A conversa aberta: a outra pessoa ou o grupo do canal (`channel`).
        "person": person,
        "peer_name": service.peer_name(person) if person else None,
        "channel": isinstance(person, Team),
        "filtro": filtro,
        "ordem": ordem,
        "q": q,
        "busca": busca,
        "suffix": suffix,
        "here": here,
        "when": labels.when,
    }
    # Lida antes de montar a lista: a conversa aberta já sai da aba Não lidas.
    conversation = (
        await _conversation(
            page,
            db,
            person,
            draft,
            error,
            empty=only_list,
            anteriores=anteriores,
            quantas=quantas,
        )
        if person
        else {}
    )
    if only_chat:
        return page.render(
            "whatsapp/_interno_trecho.html", status_code=status_code, **screen, **conversation
        )
    # Primeiro a impressão da lista (uma consulta): sem mudança, 204 sem montá-la.
    state = await service.list_state(
        db, page.auth.actor, unread=filtro == "nao_lidas", search=q or None
    )
    found: list[tuple[InternalMessage, service.Peer]] = []
    if q:
        hits: list[tuple[InternalMessage, service.Peer]] = [
            *await service.search_messages(db, me, q),
            *await service.search_channel_messages(db, me, q),
        ]
        found = sorted(hits, key=lambda hit: -hit[0].id)[: service.FOUND]
    lista = list_version(state, found, labels.today)
    if known_list is not None and known_list == lista:
        return Response(status_code=204)  # a atualização da lista: nada mudou
    rows = await service.list_chats(
        db, me, unread=filtro == "nao_lidas", oldest_first=ordem == "antigas", search=q or None
    )
    return page.render(
        "whatsapp/interno.html",
        status_code=status_code,
        **screen,
        **conversation,
        rows=rows,
        found=found,
        lista=lista,
        has_whatsapp=state.has_whatsapp,
        interno_nao_lidas=state.internal_unread,
        # O número na aba WhatsApp: muda também enquanto a pessoa está no chat interno.
        whatsapp_nao_lidas=state.whatsapp_unread,
    )


async def _conversation(
    page: LoggedPage,
    db: DB,
    person: service.Peer,
    draft: str,
    error: str | None,
    *,
    empty: bool = False,
    anteriores: int | None = None,
    quantas: int = service.PAGE,
) -> dict[str, object]:
    """O que a conversa aberta (whatsapp/_interno_conversa.html) mostra; abri-la a marca como
    lida. `empty`: na atualização da lista, que só usa o #conversas, sem as consultas. Trocando só
    o #mensagens (a atualização da conversa aberta, enviar, apagar, editar: `hx-select`), sem o que
    fica fora dele (as janelas Contato e Encaminhar, as mensagens rápidas). `anteriores`: subindo
    até o topo (ou logo depois de abrir), mais `quantas` mensagens antes desta (a mais antiga da
    tela)."""
    me = page.auth.actor.user_id
    outside = not empty and page.request.headers.get("HX-Target") != "mensagens"
    channel = isinstance(person, Team)
    chat = None if empty else await service.chat_of(db, me, person)
    messages: list[InternalMessage] = []
    since = None
    new: NewLine | None = None
    if chat is not None:
        # Ao abrir a conversa (não na troca só do #mensagens), a linha das não lidas fica onde a
        # pessoa parou de ler; a conversa carrega até ela, se preciso.
        if outside and anteriores is None and (found := await service.first_new(db, chat, me)):
            new = NewLine(*found)
        await service.mark_read(db, chat, me)
        # Depois de carregar as anteriores, a tela pede desde a mais antiga dela (_since).
        since = (
            await service.older_start(db, chat, anteriores, _count(quantas))
            if anteriores is not None
            else _since(page)
        )
        messages = await service.list_messages(db, chat, since=since)
        if new is not None and since is None and all(m.id != new.id for m in messages):
            since = await service.older_start(db, chat, new.id, whatsapp_service.NEW_CONTEXT)
            messages = await service.list_messages(db, chat, since=since)
    other: InternalChatMember | service.Side | None = None
    if chat is not None:
        other = (
            await service.channel_side(db, chat, me)
            if channel
            else await service.member(db, chat, person.id)
        )
    pins = await service.pinned_messages(db, chat) if chat else []
    # No canal, quem mandou e quem fixou cada fixada; na conversa de duas, é a outra pessoa.
    names: dict[int, str] = {}
    if channel and pins:
        ids = {m.author_id for m in pins} | {m.pinned_by_id for m in pins if m.pinned_by_id}
        names = await service.display_names(db, ids)

    def name(user_id: int | None) -> str:
        if user_id == me:
            return page.t("whatsapp.voce")
        return names.get(user_id or 0, "") if channel else service.peer_name(person)

    return {
        "chat": chat,
        "bubbles": _bubbles(page, messages, other, new.id if new else None, channel),
        "novas": new,
        # A faixa das fixadas, no topo da conversa (as duas pessoas veem as mesmas).
        "pins": [PinnedView(m, name(m.author_id), name(m.pinned_by_id)) for m in pins],
        "pinned": whatsapp_service.pinned,
        "older": chat is not None and await service.has_older(db, chat, messages),
        "since": messages[0].id if since is not None and messages else None,
        "more": service.PAGE,
        "version": service.version(messages, other, pins),
        # O que o assistente de IA (a integração do outro lado) está fazendo; None parado.
        "activity": other.activity if other else None,
        # Para quem encaminhar: todas as pessoas, menos quem está na conversa aberta.
        "everyone": await service.everyone(db, me, but=None if channel else person.id)
        if outside
        else [],
        # O topo do canal: as pessoas dele.
        "members": await service.channel_members(db, person)
        if outside and isinstance(person, Team)
        else [],
        # As mensagens rápidas da pessoa (a janela do menu Anexar e as opções do //).
        "quick_replies": await quick_replies.list_for(db, me) if outside else [],
        # Editar: só o texto que a pessoa mandou, até 24 horas depois do envio.
        "can_edit": lambda m: service.can_edit(m, me),
        "inline": whatsapp_messages.inline_mime,
        "draft": draft,
        "error": error,
    }


async def _person(page: LoggedPage, db: DB, person_id: str) -> service.Peer:
    """A outra pessoa ou o canal do grupo. A que saiu do chat com a tela aberta (desativada,
    excluída, virou Cliente), ou o grupo de que a pessoa saiu, leva a tela de volta à lista, em vez
    de deixá-la perguntando para sempre."""
    try:
        return await service.get_peer(db, page.auth.actor.user_id, _uuid(person_id))
    except HTTPException as exc:
        if exc.status_code == 404 and page.request.headers.get("HX-Request"):
            exc.headers = {**(exc.headers or {}), "HX-Redirect": URL}
        raise


@router.get(URL)
async def internal_page(
    page: LoggedPageDep,
    db: DB,
    filtro: str | None = None,
    ordem: str | None = None,
    q: str = "",
) -> Response:
    return await _render(page, db, filtro=_filter(filtro), ordem=_order(ordem), q=q.strip())


@router.post(URL + "/fixadas/ordem")
async def reorder_pins(
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    conversas: Annotated[list[str] | None, Form()] = None,
) -> Response:
    """A nova ordem das fixadas, depois de arrastar (static/js/whatsapp.js), pelas pessoas."""
    check_csrf(page, csrf_token)
    ids = [i for i in (_uuid(c) for c in conversas or []) if i is not None]
    await service.reorder_pins(db, page.auth.actor.user_id, ids)
    return Response(status_code=204, headers=LIST_CHANGED)


@router.get(URL + "/foto/{person_id}")
async def avatar(person_id: str, page: LoggedPageDep, db: DB) -> Response:
    """A foto de perfil de uma pessoa do chat (o endereço leva o hash: fica no cache)."""
    person = await service.get_person(db, page.auth.actor.user_id, _uuid(person_id))
    data = await profile.avatar(db, person)
    if data is None:
        raise HTTPException(404, "Nenhuma foto cadastrada.")
    return Response(
        data,
        media_type="image/webp",
        headers={"Cache-Control": "private, max-age=31536000, immutable"},
    )


@router.get(URL + "/mensagem/{message_id}/arquivo")
async def media(
    message_id: int, request: Request, page: LoggedPageDep, db: DB, baixar: bool = False
) -> FileResponse:
    """O arquivo de uma mensagem, só de uma conversa da pessoa. Foto, vídeo, áudio e PDF dos tipos
    que o navegador mostra abrem na tela; o resto só baixa. Com `baixar` (o Baixar da mensagem),
    até a foto baixa."""
    message, _ = await service.message_for(db, page.auth.actor.user_id, message_id)
    path = service.message_file(_files(request), message)
    show = whatsapp_messages.inline_mime(message.mime_type)
    return FileResponse(
        path,
        media_type=show or "application/octet-stream",
        filename=whatsapp_messages.download_name(message.file_name, path, message.mime_type),
        content_disposition_type="inline" if show and not baixar else "attachment",
        headers={"Cache-Control": "private, max-age=86400"},
    )


def _back(volta: str) -> str:
    """Só endereços do chat interno (nada de redirecionar para outro site)."""
    return volta if volta.startswith(URL) and "//" not in volta else URL


@router.post(URL + "/mensagem/{message_id}/apagar")
async def delete(
    message_id: int,
    request: Request,
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    volta: Field = "",
) -> Response:
    """Apaga para todos (só quem mandou). Volta para a conversa, que mostra o aviso no lugar."""
    check_csrf(page, csrf_token)
    await service.delete_message(db, _files(request), page.auth.actor.user_id, message_id)
    return RedirectResponse(_back(volta), status_code=303)


@router.post(URL + "/mensagem/{message_id}/fixar")
async def pin(
    message_id: int,
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    volta: Field = "",
    duracao: Field = "",
) -> Response:
    """Fixa a mensagem no topo da conversa, para as duas pessoas, pela `duracao` escolhida em
    segundos (24 horas, 7 dias ou 30 dias; "0" desafixa). Volta para a conversa."""
    check_csrf(page, csrf_token)
    seconds = whatsapp_service.pin_seconds(duracao)
    await service.pin_message(db, page.auth.actor.user_id, message_id, seconds)
    return RedirectResponse(_back(volta), status_code=303)


@router.post(URL + "/mensagem/{message_id}/encaminhar")
async def forward(
    message_id: int,
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    volta: Field = "",
    para: Annotated[list[str] | None, Form()] = None,
) -> Response:
    """Encaminha para as pessoas escolhidas na janela e volta para a conversa, com o aviso."""
    check_csrf(page, csrf_token)
    ids = [i for i in (_uuid(p) for p in para or []) if i is not None]
    response = RedirectResponse(_back(volta), status_code=303)
    try:
        n = await service.forward(db, page.auth.actor.user_id, message_id, ids)
    except HTTPException as exc:
        page.flash(response, ("error", page.api_message(exc)))
    else:
        page.flash(response, ("success", page.t("interno.encaminhada", n=n)))
    return response


# Antes da /{person_id}: "lista" não é uma pessoa.
@router.get(URL + "/lista")
async def chat_list(
    page: LoggedPageDep,
    db: DB,
    aberta: str | None = None,
    filtro: str | None = None,
    ordem: str | None = None,
    q: str = "",
    lista: str | None = None,
) -> Response:
    """A lista de pessoas e canais (a atualização pelo aviso; 204 quando nada mudou desde
    `lista`), com a conversa aberta marcada: `aberta` vem do #conversa (trocar de conversa não
    troca a lista)."""
    person = None
    # A aberta acabou de sair do chat: a lista vem sem ela (a conversa volta à lista).
    if aberta:
        with suppress(HTTPException):
            person = await service.get_peer(db, page.auth.actor.user_id, _uuid(aberta))
    return await _render(
        page,
        db,
        person=person,
        filtro=_filter(filtro),
        ordem=_order(ordem),
        q=q.strip(),
        only_list=True,
        known_list=lista,
    )


# Antes da /{person_id}: "mencoes" não é uma pessoa.
@router.get(URL + "/mencoes")
async def mentionable(page: LoggedPageDep, db: DB) -> HTMLResponse:
    """Quem dá para marcar com @ (todas as pessoas do chat, menos a própria): o whatsapp.js pede
    ao digitar o primeiro @ da conversa."""
    people = [
        (str(u.public_id), u.display_name, "")
        for u in await service.everyone(db, page.auth.actor.user_id)
    ]
    return page.render("whatsapp/_mencoes.html", people=people)


@router.get(URL + "/{person_id}")
async def chat_page(
    person_id: str,
    page: LoggedPageDep,
    db: DB,
    versao: str | None = None,
    anteriores: int | None = None,
    quantas: int = service.PAGE,
    filtro: str | None = None,
    ordem: str | None = None,
    q: str = "",
) -> Response:
    person = await _person(page, db, person_id)
    # A atualização pelo aviso (ou a reserva de 60 s): a versão numa consulta, sem carregar as
    # mensagens; 204 quando nada mudou (o HTMX não troca nada).
    if versao is not None and versao == await service.current_version(
        db, page.auth.actor.user_id, person, _since(page)
    ):
        return Response(status_code=204)
    return await _render(
        page,
        db,
        person=person,
        anteriores=anteriores,
        quantas=quantas,
        filtro=_filter(filtro),
        ordem=_order(ordem),
        q=q.strip(),
    )


@router.get(URL + "/{person_id}/busca")
async def search_chat(
    person_id: str,
    page: LoggedPageDep,
    db: DB,
    q: str = "",
    filtro: str | None = None,
    ordem: str | None = None,
) -> HTMLResponse:
    """A busca na conversa aberta: as mensagens dela com o texto; clicar leva à mensagem."""
    person = await _person(page, db, person_id)
    q = q.strip()
    me = page.auth.actor.user_id
    labels = Labels(page)
    chat = await service.chat_of(db, me, person) if q else None
    hits = [
        SearchHit(
            m.id,
            page.t("whatsapp.voce") if m.author_id == me else m.author.display_name,
            labels.when(m.sent_at),
            search_snippet(page, m.kind, m.body, q),
        )
        for m in await service.search_chat(db, chat, q)
    ]
    return page.render(
        "whatsapp/_busca_conversa.html",
        q=q,
        hits=hits,
        goto=f"{URL}/{person.public_id}?filtro={_filter(filtro)}&ordem={_order(ordem)}",
    )


@router.post(URL + "/{person_id}/fixar")
async def toggle_pin(
    person_id: str, page: LoggedPageDep, db: DB, csrf_token: Field = "", fixar: Field = "1"
) -> Response:
    """Fixa (ou, com `fixar=0`, desafixa) a conversa no topo da lista de quem clicou."""
    check_csrf(page, csrf_token)
    person = await _person(page, db, person_id)
    if fixar == "0":
        await service.unpin(db, page.auth.actor.user_id, person)
    else:
        await service.pin(db, page.auth.actor.user_id, person)
    if page.request.headers.get("HX-Request"):
        return Response(status_code=204, headers=LIST_CHANGED)
    return RedirectResponse(f"{URL}/{person.public_id}", status_code=303)


async def _send_other(
    page: LoggedPage,
    db: DB,
    person_id: str,
    csrf_token: str,
    filtro: str,
    ordem: str,
    send: Callable[[service.Peer], Awaitable[object]],
) -> Response:
    """O envio da localização ou de um contato: a conversa de novo, ou o erro nela (422)."""
    check_csrf(page, csrf_token)
    person = await _person(page, db, person_id)
    try:
        await send(person)
    except HTTPException as exc:
        return await _render(
            page,
            db,
            person=person,
            filtro=_filter(filtro),
            ordem=_order(ordem),
            error=page.api_message(exc),
            status_code=422,
        )
    return await _render(page, db, person=person, filtro=_filter(filtro), ordem=_order(ordem))


@router.post(URL + "/{person_id}/localizacao")
async def send_location(
    person_id: str,
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    latitude: Field = "",
    longitude: Field = "",
    filtro: Field = "todas",
    ordem: Field = "recentes",
) -> Response:
    """A localização atual (as coordenadas que o navegador deu, static/js/whatsapp.js)."""
    me = page.auth.actor.user_id
    return await _send_other(
        page,
        db,
        person_id,
        csrf_token,
        filtro,
        ordem,
        lambda person: service.send_location(db, me, person, latitude, longitude),
    )


@router.post(URL + "/{person_id}/contato")
async def send_contact(
    person_id: str,
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    contato: Field = "",
    nome: Field = "",
    telefone: Field = "",
    filtro: Field = "todas",
    ordem: Field = "recentes",
) -> Response:
    """Um contato: uma pessoa do TicketFlow (`contato`) ou o digitado (`nome`, `telefone`)."""
    me = page.auth.actor.user_id
    return await _send_other(
        page,
        db,
        person_id,
        csrf_token,
        filtro,
        ordem,
        lambda person: service.send_contact(
            db, me, person, person_id=_uuid(contato), name=nome, phone=telefone
        ),
    )


@router.post(URL + "/{person_id}/enviar")
async def send(
    person_id: str,
    request: Request,
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    texto: Field = "",
    responde: Field = "",
    edita: Field = "",
    mencoes: Field = "",
    filtro: Field = "todas",
    ordem: Field = "recentes",
    arquivos: Annotated[list[UploadFile] | None, File()] = None,
    gravacao: Annotated[UploadFile | None, File()] = None,
) -> Response:
    """Envia o texto, os arquivos ou o áudio gravado (`gravacao`, guardado como veio do navegador:
    a outra pessoa ouve no TicketFlow); com `edita` (a mensagem escolhida no menu), edita o texto
    dela em vez de enviar outra. `mencoes`: quem a pessoa marcou pela lista do @ (o @nome vira @
    e o id da pessoa)."""
    check_csrf(page, csrf_token)
    person = await _person(page, db, person_id)
    uploads = [
        whatsapp_messages.Upload(f.filename or "", f.content_type, f.file)
        for f in [*(arquivos or []), *([gravacao] if gravacao else [])]
        if f.filename
    ]
    try:
        if edita.isdigit():
            await service.edit_message(db, page.auth.actor.user_id, int(edita), texto)
        else:
            text, mentions = whatsapp_service.mark_mentions(
                texto, await service.mentions_of(db, chosen_mentions(mencoes))
            )
            await service.send(
                db,
                _files(request),
                page.auth.actor.user_id,
                person,
                text,
                uploads,
                reply_to=int(responde) if responde.isdigit() else None,
                mentions=mentions,
            )
    except HTTPException as exc:
        return await _render(
            page,
            db,
            person=person,
            filtro=_filter(filtro),
            ordem=_order(ordem),
            draft=texto,
            error=page.api_message(exc),
            status_code=422,
        )
    return await _render(page, db, person=person, filtro=_filter(filtro), ordem=_order(ordem))
