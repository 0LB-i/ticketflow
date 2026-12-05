"""Números do WhatsApp (admin.organization): cadastrar o número, escolher o grupo que o usa e os
responsáveis, ligar pelo QR code, desconectar, excluir, desbloquear as conversas que os responsáveis
bloquearam e, numa tela só delas, as mensagens automáticas (a resposta fora do expediente e a
mensagem para todos os grupos). O estado e o QR code vêm da ponte, ao vivo; sem
ela, a tela mostra o último estado guardado e avisa. As regras ficam em `modules/whatsapp/channels`.
"""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from chamados.core.i18n import translate
from chamados.core.permissions import P
from chamados.core.timezone import LOCAL_TZ
from chamados.db.session import DB
from chamados.modules.organization.models import Team
from chamados.modules.whatsapp import channels as whatsapp_channels
from chamados.modules.whatsapp import ingest as whatsapp_ingest
from chamados.modules.whatsapp import messages as whatsapp_messages
from chamados.modules.whatsapp import service
from chamados.modules.whatsapp.bridge import BridgeError, media_dir
from chamados.modules.whatsapp.models import WhatsAppChannel
from chamados.web.formatting import format_date, format_datetime
from chamados.web.page import LoggedPage, check_csrf, requires
from chamados.web.whatsapp import BridgeDep, chat_label, contact_label
from chamados.web.whatsapp_text import whatsapp_text

router = APIRouter()

Admin = Annotated[LoggedPage, requires(P.ADMIN_ORGANIZATION)]
Field = Annotated[str, Form()]
Checks = Annotated[list[str] | None, Form()]
URL = "/admin/whatsapp"


def _uuid(value: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(value) if value else None
    except ValueError:
        return None


async def _teams(db: DB) -> list[tuple[str, str]]:
    teams = await db.scalars(select(Team).where(Team.is_active.is_(True)).order_by(Team.name))
    return [(str(t.public_id), t.name) for t in teams]


async def _live(bridge: BridgeDep) -> tuple[dict[uuid.UUID, dict[str, Any]], bool]:
    """O estado de cada número na ponte; sem a ponte, um dicionário vazio e False."""
    try:
        return await bridge.channels(), True
    except BridgeError:
        return {}, False


def _state(channel: WhatsAppChannel, live: dict[uuid.UUID, dict[str, Any]], bridge_up: bool) -> str:
    """O estado na ponte. Sem a ponte, o último guardado; com ela, um número que não está rodando
    nela (pareamento abandonado, ponte reiniciada) volta a "não conectado"."""
    state = live.get(channel.public_id, {}).get("state")
    if state:
        return str(state)
    if bridge_up and channel.state != "logged_out":
        return "new"
    return channel.state


async def _list(
    page: LoggedPage,
    db: DB,
    bridge: BridgeDep,
    *,
    form: dict[str, str] | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    live, bridge_up = await _live(bridge)
    channels = await whatsapp_channels.all_channels(db)
    return page.render(
        "admin/whatsapp.html",
        status_code=status_code,
        channels=[(c, _state(c, live, bridge_up)) for c in channels],
        bridge_up=bridge_up,
        teams=await _teams(db),
        form=form or {"nome": "", "grupo": ""},
        error=error,
    )


@router.get(URL)
async def channels_page(page: Admin, db: DB, bridge: BridgeDep) -> HTMLResponse:
    return await _list(page, db, bridge)


@router.post(URL)
async def create_channel(
    page: Admin,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    nome: Field = "",
    grupo: Field = "",
) -> Response:
    check_csrf(page, csrf_token)
    try:
        channel = await whatsapp_channels.create_channel(
            db, page.auth, page.request, name=nome, team_id=_uuid(grupo)
        )
    except HTTPException as exc:
        form = {"nome": nome, "grupo": grupo}
        return await _list(
            page, db, bridge, form=form, error=page.api_message(exc), status_code=422
        )
    response = RedirectResponse(f"{URL}/{channel.public_id}", status_code=303)
    page.flash(response, ("success", page.t("whatsappAdmin.criado")))
    return response


async def _edit(
    page: LoggedPage,
    db: DB,
    bridge: BridgeDep,
    channel_id: str,
    *,
    form: dict[str, Any] | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    public_id = _uuid(channel_id)
    if public_id is None:
        raise HTTPException(404)
    channel = await whatsapp_channels.channel_by_id(db, public_id)
    live, bridge_up = await _live(bridge)
    members = await whatsapp_channels.team_members(db, channel.team_id)
    managers = {m.user_id for m in channel.managers}
    return page.render(
        "admin/whatsapp_edit.html",
        status_code=status_code,
        channel=channel,
        state=_state(channel, live, bridge_up),
        qr_svg=live.get(channel.public_id, {}).get("qr_svg"),
        bridge_up=bridge_up,
        teams=await _teams(db),
        members=members,
        blocked=await service.blocked_chats(db, channel),
        chat_label=chat_label,
        contact_label=contact_label,
        day=lambda value: format_date(page.locale, value.astimezone(LOCAL_TZ).date()),
        form=form
        or {
            "nome": channel.name,
            "grupo": str(channel.team.public_id),
            "responsaveis": [str(u.public_id) for u in members if u.id in managers],
            "assinar": channel.sign_messages,
        },
        error=error,
    )


@router.get(URL + "/{channel_id}")
async def edit_page(channel_id: str, page: Admin, db: DB, bridge: BridgeDep) -> HTMLResponse:
    return await _edit(page, db, bridge, channel_id)


@router.post(URL + "/{channel_id}")
async def save_channel(
    channel_id: str,
    page: Admin,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
    nome: Field = "",
    grupo: Field = "",
    responsaveis: Checks = None,
    assinar: Field = "",
) -> Response:
    check_csrf(page, csrf_token)
    channel = await whatsapp_channels.channel_by_id(db, _uuid(channel_id) or uuid.UUID(int=0))
    chosen = [u for u in (_uuid(r) for r in responsaveis or []) if u]
    try:
        await whatsapp_channels.update_channel(
            db,
            page.auth,
            page.request,
            channel,
            name=nome,
            team_id=_uuid(grupo),
            managers=chosen,
            sign_messages=bool(assinar),
        )
    except HTTPException as exc:
        # A validação vem antes de qualquer mudança: não há o que desfazer.
        form = {
            "nome": nome,
            "grupo": grupo,
            "responsaveis": [str(c) for c in chosen],
            "assinar": bool(assinar),
        }
        return await _edit(
            page, db, bridge, channel_id, form=form, error=page.api_message(exc), status_code=422
        )
    response = RedirectResponse(f"{URL}/{channel.public_id}", status_code=303)
    page.flash(response, ("success", page.t("whatsappAdmin.salvo")))
    return response


@router.post(URL + "/{channel_id}/conectar")
async def connect(
    channel_id: str, page: Admin, db: DB, bridge: BridgeDep, csrf_token: Field = ""
) -> Response:
    check_csrf(page, csrf_token)
    channel = await whatsapp_channels.channel_by_id(db, _uuid(channel_id) or uuid.UUID(int=0))
    response = RedirectResponse(f"{URL}/{channel.public_id}", status_code=303)
    try:
        await whatsapp_channels.connect(db, bridge, channel)
    except BridgeError as exc:
        page.flash(response, ("error", translate(str(exc), page.locale)))
    return response


@router.post(URL + "/{channel_id}/desbloquear/{chat_id}")
async def unblock(
    channel_id: str, chat_id: str, page: Admin, db: DB, csrf_token: Field = ""
) -> Response:
    check_csrf(page, csrf_token)
    channel = await whatsapp_channels.channel_by_id(db, _uuid(channel_id) or uuid.UUID(int=0))
    await service.unblock_chat(
        db, page.auth, page.request, channel, _uuid(chat_id) or uuid.UUID(int=0)
    )
    response = RedirectResponse(f"{URL}/{channel.public_id}#bloqueados", status_code=303)
    page.flash(response, ("success", page.t("whatsappAdmin.desbloqueado")))
    return response


# Mensagens automáticas (só o administrador), numa tela só delas: a resposta fora do expediente e a
# mensagem para todos os grupos do número, com a foto, o vídeo ou o áudio. Os formulários voltam
# para ela, com o aviso.
AUTOMATIC = "/automaticas"
Upload = Annotated[UploadFile | None, File()]


async def _automatic(
    page: LoggedPage,
    db: DB,
    channel_id: str,
    *,
    auto_form: dict[str, Any] | None = None,
    auto_error: str | None = None,
    broadcast_form: dict[str, Any] | None = None,
    broadcast_error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    channel = await whatsapp_channels.channel_by_id(db, _uuid(channel_id) or uuid.UUID(int=0))
    return page.render(
        "admin/whatsapp_automaticas.html",
        status_code=status_code,
        channel=channel,
        groups=await whatsapp_channels.count_groups(db, channel),
        broadcasts=await whatsapp_channels.broadcasts(db, channel),
        when=lambda value: format_datetime(page.locale, value),
        auto_form=auto_form
        or {
            "ativar": channel.auto_reply_enabled,
            "texto": channel.auto_reply_text or "",
            "pausa": str(channel.auto_reply_pause),
        },
        auto_error=auto_error,
        broadcast_form=broadcast_form
        or {
            "texto": "",
            "quando": "agora",
            "dia": "",
            "hora": "",
            "intervalo": str(whatsapp_channels.INTERVAL_DEFAULT),
        },
        broadcast_error=broadcast_error,
        interval_min=whatsapp_channels.INTERVAL_MIN,
        # A prévia: o tipo do arquivo já guardado da resposta e, com a assinatura ligada, o nome
        # que vai em cima da mensagem para os grupos (o de quem cria o envio).
        stored_kind=whatsapp_messages.kind_for(channel.auto_reply_media_mime)
        if channel.auto_reply_media_path
        else None,
        signer=page.auth.user.display_name if channel.sign_messages else None,
    )


@router.get(URL + "/{channel_id}" + AUTOMATIC)
async def automatic_page(channel_id: str, page: Admin, db: DB) -> HTMLResponse:
    return await _automatic(page, db, channel_id)


@router.post(URL + "/{channel_id}" + AUTOMATIC + "/previa")
async def preview_text(
    channel_id: str, page: Admin, csrf_token: Field = "", texto: Field = ""
) -> HTMLResponse:
    """O texto da prévia com a formatação do WhatsApp, a mesma do chat (só mostra; nada muda)."""
    check_csrf(page, csrf_token)
    return HTMLResponse(whatsapp_text(texto[: whatsapp_channels.AUTO_TEXT_MAX + 200]))


@router.get(URL + "/{channel_id}" + AUTOMATIC + "/arquivo")
async def stored_media(channel_id: str, request: Request, page: Admin, db: DB) -> FileResponse:
    """O arquivo guardado da resposta automática, para a prévia."""
    channel = await whatsapp_channels.channel_by_id(db, _uuid(channel_id) or uuid.UUID(int=0))
    path = whatsapp_messages.inside_media(
        media_dir(request.app.state.settings), channel.auto_reply_media_path
    )
    show = whatsapp_messages.inline_mime(channel.auto_reply_media_mime)
    return FileResponse(
        path,
        media_type=show or "application/octet-stream",
        content_disposition_type="inline" if show else "attachment",
        headers={"Cache-Control": "private, no-cache"},
    )


async def _media(
    request: Request, channel: WhatsAppChannel, arquivo: UploadFile | None
) -> whatsapp_ingest.Media | None:
    """O arquivo escolhido, guardado na pasta media do WhatsApp (sem arquivo, None)."""
    if arquivo is None or not arquivo.filename:
        return None
    upload = whatsapp_messages.Upload(arquivo.filename, arquivo.content_type, arquivo.file)
    media = media_dir(request.app.state.settings)
    return await run_in_threadpool(whatsapp_ingest.store_media, media, channel, upload)


@router.post(URL + "/{channel_id}/resposta-automatica")
async def auto_reply(
    channel_id: str,
    request: Request,
    page: Admin,
    db: DB,
    csrf_token: Field = "",
    ativar: Field = "",
    texto: Field = "",
    pausa: Field = "15",
    tirar_arquivo: Field = "",
    arquivo: Upload = None,
) -> Response:
    check_csrf(page, csrf_token)
    channel = await whatsapp_channels.channel_by_id(db, _uuid(channel_id) or uuid.UUID(int=0))
    try:
        await whatsapp_channels.set_auto_reply(
            db,
            page.auth,
            page.request,
            channel,
            enabled=bool(ativar),
            text=texto,
            pause=pausa,
            media=await _media(request, channel, arquivo),
            remove_media=bool(tirar_arquivo),
        )
    except HTTPException as exc:
        form = {"ativar": bool(ativar), "texto": texto, "pausa": pausa}
        return await _automatic(
            page,
            db,
            channel_id,
            auto_form=form,
            auto_error=page.api_message(exc),
            status_code=422,
        )
    response = RedirectResponse(f"{URL}/{channel.public_id}{AUTOMATIC}", status_code=303)
    page.flash(response, ("success", page.t("whatsappAdmin.automaticas.respostaSalva")))
    return response


@router.post(URL + "/{channel_id}/grupos")
async def broadcast(
    channel_id: str,
    request: Request,
    page: Admin,
    db: DB,
    csrf_token: Field = "",
    texto: Field = "",
    quando: Field = "agora",
    dia: Field = "",
    hora: Field = "",
    intervalo: Field = "10",
    arquivo: Upload = None,
) -> Response:
    """A mensagem para todos os grupos do número: agora ou na data e hora escolhidas."""
    check_csrf(page, csrf_token)
    channel = await whatsapp_channels.channel_by_id(db, _uuid(channel_id) or uuid.UUID(int=0))
    try:
        when = whatsapp_channels.local_datetime(f"{dia}T{hora}") if quando == "agendar" else None
        await whatsapp_channels.create_broadcast(
            db,
            page.auth,
            page.request,
            channel,
            text=texto,
            when=when,
            interval=intervalo,
            media=await _media(request, channel, arquivo),
        )
    except HTTPException as exc:
        form = {"texto": texto, "quando": quando, "dia": dia, "hora": hora, "intervalo": intervalo}
        return await _automatic(
            page,
            db,
            channel_id,
            broadcast_form=form,
            broadcast_error=page.api_message(exc),
            status_code=422,
        )
    response = RedirectResponse(f"{URL}/{channel.public_id}{AUTOMATIC}", status_code=303)
    key = "agendado" if when else "enviando"
    page.flash(response, ("success", page.t("whatsappAdmin.automaticas." + key)))
    return response


@router.post(URL + "/{channel_id}/grupos/{broadcast_id}/cancelar")
async def cancel_broadcast(
    channel_id: str, broadcast_id: str, page: Admin, db: DB, csrf_token: Field = ""
) -> Response:
    check_csrf(page, csrf_token)
    channel = await whatsapp_channels.channel_by_id(db, _uuid(channel_id) or uuid.UUID(int=0))
    response = RedirectResponse(f"{URL}/{channel.public_id}{AUTOMATIC}", status_code=303)
    try:
        await whatsapp_channels.cancel_broadcast(
            db, page.auth, page.request, channel, _uuid(broadcast_id) or uuid.UUID(int=0)
        )
    except HTTPException as exc:
        page.flash(response, ("error", page.api_message(exc)))
    else:
        page.flash(response, ("success", page.t("whatsappAdmin.automaticas.cancelado")))
    return response


@router.post(URL + "/{channel_id}/desconectar")
async def disconnect(
    channel_id: str, page: Admin, db: DB, bridge: BridgeDep, csrf_token: Field = ""
) -> Response:
    check_csrf(page, csrf_token)
    channel = await whatsapp_channels.channel_by_id(db, _uuid(channel_id) or uuid.UUID(int=0))
    response = RedirectResponse(f"{URL}/{channel.public_id}", status_code=303)
    try:
        await whatsapp_channels.disconnect(db, bridge, page.auth, page.request, channel)
    except BridgeError as exc:
        page.flash(response, ("error", translate(str(exc), page.locale)))
    else:
        page.flash(response, ("success", page.t("whatsappAdmin.desconectado")))
    return response


@router.post(URL + "/{channel_id}/excluir")
async def delete_channel(
    channel_id: str,
    request: Request,
    page: Admin,
    db: DB,
    bridge: BridgeDep,
    csrf_token: Field = "",
) -> Response:
    check_csrf(page, csrf_token)
    channel = await whatsapp_channels.channel_by_id(db, _uuid(channel_id) or uuid.UUID(int=0))
    response = RedirectResponse(URL, status_code=303)
    try:
        await whatsapp_channels.delete_channel(
            db, bridge, page.auth, page.request, channel, media_dir(request.app.state.settings)
        )
    except BridgeError as exc:
        page.flash(response, ("error", translate(str(exc), page.locale)))
    else:
        page.flash(response, ("success", page.t("whatsappAdmin.excluido")))
    return response
