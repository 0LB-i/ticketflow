"""Telas das etiquetas do WhatsApp: a janela de criar, editar e apagar, e as da conversa (no
painel)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import (
    HTMLResponse,
)

from chamados.db.session import DB
from chamados.modules.whatsapp import service
from chamados.modules.whatsapp import tags as whatsapp_tags
from chamados.modules.whatsapp.models import WhatsAppChannel, WhatsAppChat
from chamados.web.page import LoggedPage, LoggedPageDep, check_csrf
from chamados.web.whatsapp import (
    URL,
    BridgeDep,
    Field,
    _chat,
    _error,
    _uuid,
    chat_label,
    contact_label,
)
from chamados.web.whatsapp_panel import (
    _panel,
)

router = APIRouter()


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
