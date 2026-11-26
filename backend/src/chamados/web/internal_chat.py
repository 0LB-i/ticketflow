"""Chat interno (/whatsapp/interno): as conversas entre as pessoas do TicketFlow, na tela do
WhatsApp (a aba Interno, ao lado da WhatsApp), com a mesma aparência: todas as pessoas (sem o
papel Cliente) na lista, as abas Todas e Não lidas com a ordem, as fixadas, a busca, os
arquivos, os contatos, a localização, os ticks, responder, encaminhar e apagar para todos. A
conversa aberta pergunta a cada 3 s se mudou algo e a lista, a cada 5 s (204 sem mudança), como
no WhatsApp. As regras ficam em `modules/internal_chat/service`.
"""

import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response

from chamados.core.timezone import LOCAL_TZ
from chamados.db.session import DB
from chamados.modules.identity import profile
from chamados.modules.identity.models import User
from chamados.modules.internal_chat import service
from chamados.modules.internal_chat.models import InternalChatMember, InternalMessage
from chamados.modules.quick_replies import service as quick_replies
from chamados.modules.whatsapp import service as whatsapp
from chamados.web.page import LoggedPage, LoggedPageDep, check_csrf
from chamados.web.whatsapp import Labels, _filter, _order, _uuid

router = APIRouter()

Field = Annotated[str, Form()]
URL = "/whatsapp/interno"
# A lista se atualiza na hora (o #conversas escuta este evento, além dos 5 s).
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


def _bubbles(
    page: LoggedPage, messages: list[InternalMessage], other: InternalChatMember | None
) -> list[Bubble]:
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
                first=day is not None or m.author_id != author,
            )
        )
        previous = local
        author = m.author_id
    return bubbles


def version(messages: list[InternalMessage], other: InternalChatMember | None) -> str:
    """O que a conversa aberta mostra: muda com mensagem nova, com a apagada, com a editada e com
    os ticks."""
    last = messages[-1].id if messages else 0
    deleted = sum(1 for m in messages if m.deleted_at is not None)
    edited = max((m.edited_at.timestamp() for m in messages if m.edited_at), default=0)
    read = other.last_read_id if other else 0
    delivered = other.last_delivered_id if other else 0
    return f"{last}-{deleted}-{edited:.0f}-{read}-{delivered}"


def list_version(
    rows: list[service.PersonRow],
    found: list[tuple[InternalMessage, User]],
    today: date,
    whatsapp_unread: int = 0,
) -> str:
    """O que a lista mostra: as pessoas (nome e foto), a última mensagem, o tick, as não lidas, as
    fixadas, o dia (a hora vira "Ontem") e as conversas não lidas do WhatsApp (o número na aba).
    Sem mudança, a atualização a cada 5 s volta 204."""
    parts: list[object] = [today, whatsapp_unread]
    for row in rows:
        last = row.last
        parts.append(
            (
                row.person.id,
                row.person.display_name,
                row.person.avatar_hash,
                row.unread,
                row.pinned,
                row.status,
                last.id if last else None,
                last.deleted_at if last else None,
                last.edited_at if last else None,
            )
        )
    parts.extend(m.id for m, _ in found)
    return hashlib.sha1(repr(parts).encode(), usedforsecurity=False).hexdigest()[:16]


async def _render(
    page: LoggedPage,
    db: DB,
    *,
    person: User | None = None,
    filtro: str = "todas",
    ordem: str = "recentes",
    q: str = "",
    only_list: bool = False,
    known_list: str | None = None,
    draft: str = "",
    error: str | None = None,
    status_code: int = 200,
) -> Response:
    me = page.auth.actor.user_id
    # Abrir a tela do chat interno: o que chegou à pessoa vira ✓✓ para quem mandou.
    await service.mark_delivered(db, me)
    chat = await service.find_chat(db, me, person.id) if person else None
    messages: list[InternalMessage] = []
    if chat is not None and not only_list:
        # Lida antes de montar a lista: a conversa aberta já sai da aba Não lidas.
        await service.mark_read(db, chat, me)
        messages = await service.list_messages(db, chat)
    other = await service.member(db, chat, person.id) if chat and person else None
    rows = await service.list_people(
        db, me, unread=filtro == "nao_lidas", oldest_first=ordem == "antigas", search=q or None
    )
    found = await service.search_messages(db, me, q) if q else []
    has_whatsapp = bool(await whatsapp.visible_channels(db, page.auth.actor))
    # O número na aba WhatsApp: muda também enquanto a pessoa está no chat interno.
    whatsapp_nao_lidas = await whatsapp.unread_chats(db, page.auth.actor) if has_whatsapp else 0
    labels = Labels(page)
    lista = list_version(rows, found, labels.today, whatsapp_nao_lidas)
    if known_list is not None and known_list == lista:
        return Response(status_code=204)  # a atualização da lista: nada mudou
    return page.render(
        "whatsapp/interno.html",
        status_code=status_code,
        person=person,
        chat=chat,
        rows=rows,
        filtro=filtro,
        ordem=ordem,
        q=q,
        found=found,
        bubbles=_bubbles(page, messages, other),
        version=version(messages, other),
        lista=lista,
        # Para quem encaminhar: todas as pessoas, menos quem está na conversa aberta.
        everyone=await service.everyone(db, me, but=person.id) if person else [],
        # As mensagens rápidas da pessoa (a janela do menu Anexar e as opções do //).
        quick_replies=await quick_replies.list_for(db, me) if person else [],
        # Editar: só o texto que a pessoa mandou, até 15 minutos depois do envio.
        can_edit=lambda m: service.can_edit(m, me),
        has_whatsapp=has_whatsapp,
        interno_nao_lidas=await service.unread_chats(db, me),
        whatsapp_nao_lidas=whatsapp_nao_lidas,
        when=labels.when,
        inline=whatsapp.inline_mime,
        draft=draft,
        error=error,
    )


async def _person(page: LoggedPage, db: DB, person_id: str) -> User:
    return await service.get_person(db, page.auth.actor.user_id, _uuid(person_id))


@router.get(URL)
async def internal_page(
    page: LoggedPageDep,
    db: DB,
    filtro: str | None = None,
    ordem: str | None = None,
    q: str = "",
    lista: str | None = None,
) -> Response:
    return await _render(
        page, db, filtro=_filter(filtro), ordem=_order(ordem), q=q.strip(), known_list=lista
    )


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
    person = await _person(page, db, person_id)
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
    """O arquivo de uma mensagem, só de uma conversa da pessoa. Foto, vídeo e áudio dos tipos que o
    navegador mostra abrem na tela; o resto só baixa. Com `baixar` (o Baixar da mensagem), até a
    foto baixa."""
    message, _ = await service.message_for(db, page.auth.actor.user_id, message_id)
    path = service.message_file(_files(request), message)
    show = whatsapp.inline_mime(message.mime_type)
    return FileResponse(
        path,
        media_type=show or "application/octet-stream",
        filename=whatsapp.download_name(message.file_name, path, message.mime_type),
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


@router.get(URL + "/{person_id}")
async def chat_page(
    person_id: str,
    page: LoggedPageDep,
    db: DB,
    versao: str | None = None,
    filtro: str | None = None,
    ordem: str | None = None,
    q: str = "",
) -> Response:
    person = await _person(page, db, person_id)
    if versao is not None:
        # A atualização a cada 3 s: 204 quando nada mudou (o HTMX não troca nada).
        chat = await service.find_chat(db, page.auth.actor.user_id, person.id)
        other = await service.member(db, chat, person.id) if chat else None
        messages = await service.list_messages(db, chat) if chat else []
        if versao == version(messages, other):
            return Response(status_code=204)
    return await _render(
        page, db, person=person, filtro=_filter(filtro), ordem=_order(ordem), q=q.strip()
    )


@router.get(URL + "/{person_id}/lista")
async def chat_list(
    person_id: str,
    page: LoggedPageDep,
    db: DB,
    filtro: str | None = None,
    ordem: str | None = None,
    q: str = "",
    lista: str | None = None,
) -> Response:
    """A lista de pessoas, com a conversa aberta marcada (a atualização a cada 5 s)."""
    person = await _person(page, db, person_id)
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
    send: Callable[[User], Awaitable[object]],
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
    filtro: Field = "todas",
    ordem: Field = "recentes",
    arquivos: Annotated[list[UploadFile] | None, File()] = None,
) -> Response:
    """Envia o texto ou os arquivos; com `edita` (a mensagem escolhida no menu), edita o texto
    dela em vez de enviar outra."""
    check_csrf(page, csrf_token)
    person = await _person(page, db, person_id)
    uploads = [
        whatsapp.Upload(f.filename or "", f.content_type, f.file)
        for f in arquivos or []
        if f.filename
    ]
    try:
        if edita.isdigit():
            await service.edit_message(db, page.auth.actor.user_id, int(edita), texto)
        else:
            await service.send(
                db,
                _files(request),
                page.auth.actor.user_id,
                person,
                texto,
                uploads,
                reply_to=int(responde) if responde.isdigit() else None,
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
