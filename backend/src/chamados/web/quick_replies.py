"""Mensagens rápidas (/whatsapp/rapidas): a janela do menu Anexar do chat, nas abas WhatsApp e
Interno, onde a pessoa cria, edita e apaga as suas. Cada ação devolve o conteúdo da janela de novo
(`whatsapp/_rapidas.html`), que também é de onde o whatsapp.js lê as opções do //. As regras ficam
em `modules/quick_replies/service`."""

from typing import Annotated

from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import HTMLResponse

from chamados.db.session import DB
from chamados.modules.quick_replies import service
from chamados.web.page import LoggedPage, LoggedPageDep, check_csrf

router = APIRouter()

Field = Annotated[str, Form()]
URL = "/whatsapp/rapidas"


async def _render(
    page: LoggedPage,
    db: DB,
    *,
    ok: str | None = None,
    error: str | None = None,
    draft: dict[str, str] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    return page.render(
        "whatsapp/_rapidas.html",
        status_code=status_code,
        quick_replies=await service.list_for(db, page.auth.actor.user_id),
        qr_ok=ok,
        qr_error=error,
        qr_draft=draft or {},
    )


@router.post(URL)
async def save(
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    id: Field = "",
    atalho: Field = "",
    texto: Field = "",
) -> HTMLResponse:
    """Cria a mensagem rápida (ou, com `id`, edita)."""
    check_csrf(page, csrf_token)
    try:
        await service.save(
            db, page.auth.actor.user_id, atalho, texto, int(id) if id.isdigit() else None
        )
    except HTTPException as exc:
        draft = {"id": id, "atalho": atalho, "texto": texto}
        return await _render(
            page, db, error=page.api_message(exc), draft=draft, status_code=exc.status_code
        )
    return await _render(page, db, ok=page.t("whatsapp.rapidas.salva"))


@router.post(URL + "/{reply_id}/apagar")
async def delete(
    reply_id: int, page: LoggedPageDep, db: DB, csrf_token: Field = ""
) -> HTMLResponse:
    check_csrf(page, csrf_token)
    try:
        await service.delete(db, page.auth.actor.user_id, reply_id)
    except HTTPException as exc:
        return await _render(page, db, error=page.api_message(exc), status_code=exc.status_code)
    return await _render(page, db, ok=page.t("whatsapp.rapidas.apagada"))
