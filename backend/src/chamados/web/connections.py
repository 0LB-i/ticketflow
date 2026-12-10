"""Conexões externas (`/admin/conexoes`, só para quem administra os usuários): os serviços aonde o
TicketFlow vai, ao contrário dos tokens de API (quem entra nele). Hoje, o assistente de IA que
responde no chat interno em nome de uma integração: criar, editar, ligar e desligar, testar a
conexão (com o que está no formulário, sem guardar) e apagar. A chave nunca volta à tela. As
regras ficam em `connections/service.py`."""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from chamados.core.permissions import P
from chamados.db.session import DB
from chamados.modules.connections import service
from chamados.modules.connections.models import AgentConnection
from chamados.web.page import LoggedPage, check_csrf, requires

router = APIRouter()

ConnectionsAdmin = Annotated[LoggedPage, requires(P.ADMIN_USERS)]
Field = Annotated[str, Form()]
URL = "/admin/conexoes"
EMPTY = {"nome": "", "endereco": "", "integracao": "", "ligada": True}


def _form(conn: AgentConnection | None) -> dict[str, Any]:
    if conn is None:
        return EMPTY
    return {
        "nome": conn.name,
        "endereco": conn.url,
        "integracao": str(conn.user.public_id),
        "ligada": conn.is_active,
    }


def _data(nome: str, endereco: str, chave: str, integracao: str, ligada: bool) -> service.AgentIn:
    try:
        integration = uuid.UUID(integracao) if integracao else None
    except ValueError:
        integration = None
    return service.AgentIn(nome, endereco, chave, integration, ligada)


async def _connection(db: DB, conn_id: str) -> AgentConnection:
    try:
        return await service.get(db, uuid.UUID(conn_id))
    except ValueError:
        raise HTTPException(404) from None


async def _page(
    page: LoggedPage,
    db: DB,
    conn: AgentConnection | None = None,
    *,
    form: dict[str, Any] | None = None,
    message: tuple[str, str] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    """A lista com o formulário de um novo assistente, ou (`conn`) a edição de um."""
    integrations = await service.integrations(db, conn)
    return page.render(
        "admin/conexoes.html" if conn is None else "admin/conexao_editar.html",
        status_code=status_code,
        conn=conn,
        connections=await service.list_connections(db) if conn is None else [],
        form=form or _form(conn),
        integration_options=[(str(u.public_id), u.display_name) for u in integrations],
        message=message,
    )


async def _act(
    page: LoggedPage,
    db: DB,
    request: Request,
    conn: AgentConnection | None,
    acao: str,
    form: dict[str, Any],
    data: service.AgentIn,
) -> Response:
    """Testar (sem guardar) ou salvar; um erro volta ao formulário, com o que foi escrito."""
    try:
        if acao == "testar":
            await service.test(data, conn)
        elif conn is None:
            await service.create(db, data, actor_user_id=page.auth.user.id, request=request)
        else:
            await service.update(db, conn, data, actor_user_id=page.auth.user.id, request=request)
    except HTTPException as exc:
        error = ("error", page.api_message(exc))
        return await _page(page, db, conn, form=form, message=error, status_code=422)
    if acao == "testar":
        ok = ("success", page.t("conexoes.respondeu"))
        return await _page(page, db, conn, form=form, message=ok)
    response = RedirectResponse(URL, status_code=303)
    page.flash(
        response, ("success", page.t("conexoes.criada" if conn is None else "conexoes.salva"))
    )
    return response


@router.get(URL)
async def connections_page(page: ConnectionsAdmin, db: DB) -> HTMLResponse:
    return await _page(page, db)


@router.post(URL)
async def create_connection(
    page: ConnectionsAdmin,
    db: DB,
    request: Request,
    csrf_token: Field = "",
    nome: Field = "",
    endereco: Field = "",
    chave: Field = "",
    integracao: Field = "",
    acao: Field = "criar",
) -> Response:
    check_csrf(page, csrf_token)
    form = {"nome": nome, "endereco": endereco, "integracao": integracao, "ligada": True}
    data = _data(nome, endereco, chave, integracao, True)
    return await _act(page, db, request, None, acao, form, data)


@router.get(URL + "/{conn_id}")
async def edit_page(conn_id: str, page: ConnectionsAdmin, db: DB) -> HTMLResponse:
    return await _page(page, db, await _connection(db, conn_id))


@router.post(URL + "/{conn_id}")
async def save_connection(
    conn_id: str,
    page: ConnectionsAdmin,
    db: DB,
    request: Request,
    csrf_token: Field = "",
    nome: Field = "",
    endereco: Field = "",
    chave: Field = "",
    integracao: Field = "",
    ligada: Field = "",
    acao: Field = "salvar",
) -> Response:
    check_csrf(page, csrf_token)
    conn = await _connection(db, conn_id)
    form = {"nome": nome, "endereco": endereco, "integracao": integracao, "ligada": bool(ligada)}
    data = _data(nome, endereco, chave, integracao, bool(ligada))
    return await _act(page, db, request, conn, acao, form, data)


@router.post(URL + "/{conn_id}/apagar")
async def delete_connection(
    conn_id: str, page: ConnectionsAdmin, db: DB, request: Request, csrf_token: Field = ""
) -> Response:
    check_csrf(page, csrf_token)
    conn = await _connection(db, conn_id)
    await service.delete(db, conn, actor_user_id=page.auth.user.id, request=request)
    response = RedirectResponse(URL, status_code=303)
    page.flash(response, ("success", page.t("conexoes.apagada")))
    return response
