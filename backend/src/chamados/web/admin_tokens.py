"""Tokens de API (docs/05), para quem tem o token (`api_token.own`: o Agente de IA e o
Administrador): criar (no próprio nome, com as permissões por área), ver os tokens ativos, mudar
as permissões (`/admin/tokens/{id}`) e revogar. Quem administra os usuários vê os de todas as
pessoas, com o filtro por pessoa; os outros, só os próprios. O valor do token aparece uma
vez só, na própria resposta da criação (sem redirecionar: um aviso no cookie o guardaria no
navegador). Os dados vêm de `identity/admin_tokens.py`."""

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from chamados.core.permissions import P
from chamados.db.session import DB
from chamados.modules.identity import admin_tokens as api
from chamados.modules.identity.deps import actor_of
from chamados.modules.identity.models import User
from chamados.modules.identity.schemas import (
    ApiTokenCreated,
    ApiTokenIn,
    ApiTokenPermissionsIn,
)
from chamados.modules.identity.token_access import ACTIONS, AREAS, owner_areas
from chamados.modules.organization.models import TeamMember
from chamados.modules.whatsapp import service as whatsapp
from chamados.web.page import LoggedPage, check_csrf, requires, safe_next

router = APIRouter()

TokensAdmin = Annotated[LoggedPage, requires(P.API_TOKEN_OWN)]
Field = Annotated[str, Form()]
Checks = Annotated[list[str] | None, Form()]
URL = "/admin/tokens"
DAYS = (30, 90, 365)
NO_EXPIRY = "sem"  # a opção Sem validade do campo dias
NO_REACH = {"channels": [], "chats": "all", "groups": []}


def _reach_form(
    numeros: list[str] | None, conversas: str, grupos: list[str] | None
) -> dict[str, Any]:
    """O alcance no WhatsApp como o formulário mandou (o que volta à tela num erro)."""
    return {"channels": numeros or [], "chats": conversas, "groups": grupos or []}


async def _whatsapp_options(db: DB) -> dict[str, Any]:
    """Os números e os grupos de cada um, para a escolha do alcance, e os nomes para o resumo."""
    channels = await whatsapp.all_channels(db)
    groups = [(c, await whatsapp.known_groups(db, c)) for c in channels]
    return {
        "channels": channels,
        "groups": [(c, chats) for c, chats in groups if chats],
        "channel_names": {str(c.public_id): c.name for c in channels},
    }


def _uuid(value: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(value) if value else None
    except ValueError:
        return None


async def _page(
    page: LoggedPage,
    db: DB,
    *,
    pessoa: str | None = None,
    created: ApiTokenCreated | None = None,
    form: dict[str, Any] | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    everyone = (await api.list_api_tokens(page.auth, db)).items
    person = _uuid(pessoa)
    tokens = [t for t in everyone if t.user.id == person] if person else everyone
    people = {t.user.id: t.user.display_name for t in everyone}
    by_name = sorted(((str(i), n) for i, n in people.items()), key=lambda o: o[1].casefold())
    return page.render(
        "admin/tokens.html",
        status_code=status_code,
        tokens=tokens,
        person=str(person) if person in people else "",
        people_options=[("", page.t("tokensAdmin.todasAsPessoas")), *by_name],
        sees_all=page.can("admin.users"),
        created=created,
        form=form
        or {"nome": "", "permissoes": ["tickets.view"], "dias": "90", "whatsapp": NO_REACH},
        areas=AREAS,
        owner_areas=owner_areas(page.auth.actor),
        actions=ACTIONS,
        error=error,
        days_options=[
            *((str(d), page.t("tokens.dias", n=d)) for d in DAYS),
            (NO_EXPIRY, page.t("tokens.semValidade")),
        ],
        now=datetime.now(UTC),
        base_url=page.request.app.state.settings.app_base_url.rstrip("/"),
        **await _whatsapp_options(db),
    )


@router.get(URL)
async def tokens_page(page: TokensAdmin, db: DB, pessoa: str | None = None) -> HTMLResponse:
    return await _page(page, db, pessoa=pessoa)


@router.post(URL)
async def create_token(
    page: TokensAdmin,
    db: DB,
    request: Request,
    csrf_token: Field = "",
    nome: Field = "",
    permissoes: Checks = None,
    dias: Field = "90",
    whatsapp_numeros: Checks = None,
    whatsapp_conversas: Field = "all",
    whatsapp_grupos: Checks = None,
) -> Response:
    check_csrf(page, csrf_token)
    permissoes = permissoes or []
    reach = _reach_form(whatsapp_numeros, whatsapp_conversas, whatsapp_grupos)
    form = {"nome": nome, "permissoes": permissoes, "dias": dias, "whatsapp": reach}
    if not nome.strip():
        return await _page(page, db, form=form, error=page.t("tokens.semNome"), status_code=422)
    if not permissoes:
        error = page.t("tokens.semPermissao")
        return await _page(page, db, form=form, error=error, status_code=422)
    try:
        days = None if dias == NO_EXPIRY else dias
        data = ApiTokenIn.model_validate(
            {"name": nome, "permissions": permissoes, "days": days, "whatsapp": reach}
        )
        created = await api.create_api_token(data, page.auth, db, request)
    except ValidationError:
        error = page.t("comum.erroInesperado")
    except HTTPException as exc:
        error = page.api_message(exc)
    else:
        return await _page(page, db, created=created, status_code=201)
    return await _page(page, db, form=form, error=error, status_code=422)


async def _edit_page(
    page: LoggedPage,
    db: DB,
    token_id: str,
    *,
    selected: list[str] | None = None,
    reach: dict[str, Any] | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    wanted = _uuid(token_id)
    token = next(
        (t for t in (await api.list_api_tokens(page.auth, db)).items if t.id == wanted), None
    )
    if token is None:
        raise HTTPException(404)
    # A tabela mostra as áreas do dono (o admin pode estar editando o token de outra pessoa).
    owner = (
        await db.scalars(
            select(User)
            .where(User.public_id == token.user.id)
            .options(selectinload(User.memberships).joinedload(TeamMember.team))
        )
    ).one()
    return page.render(
        "admin/token_edit.html",
        status_code=status_code,
        token=token,
        selected=token.permissions if selected is None else selected,
        reach=token.whatsapp.model_dump(mode="json") if reach is None else reach,
        error=error,
        areas=owner_areas(actor_of(owner)),
        actions=ACTIONS,
        **await _whatsapp_options(db),
    )


@router.get(URL + "/{token_id}")
async def edit_page(token_id: str, page: TokensAdmin, db: DB) -> HTMLResponse:
    return await _edit_page(page, db, token_id)


@router.post(URL + "/{token_id}")
async def save_permissions(
    token_id: str,
    page: TokensAdmin,
    db: DB,
    request: Request,
    csrf_token: Field = "",
    permissoes: Checks = None,
    whatsapp_numeros: Checks = None,
    whatsapp_conversas: Field = "all",
    whatsapp_grupos: Checks = None,
) -> Response:
    check_csrf(page, csrf_token)
    permissoes = permissoes or []
    reach = _reach_form(whatsapp_numeros, whatsapp_conversas, whatsapp_grupos)
    if not permissoes:
        error = page.t("tokens.semPermissao")
        return await _edit_page(
            page, db, token_id, selected=[], reach=reach, error=error, status_code=422
        )
    try:
        data = ApiTokenPermissionsIn.model_validate({"permissions": permissoes, "whatsapp": reach})
        token = uuid.UUID(token_id)
    except (ValidationError, ValueError):
        error = page.t("comum.erroInesperado")
        return await _edit_page(
            page, db, token_id, selected=permissoes, reach=reach, error=error, status_code=422
        )
    response = RedirectResponse(URL, status_code=303)
    try:
        await api.update_api_token(token, data, page.auth, db, request)
    except HTTPException as exc:
        if exc.status_code == 422:  # o alcance no WhatsApp: volta ao formulário, com o erro
            return await _edit_page(
                page,
                db,
                token_id,
                selected=permissoes,
                reach=reach,
                error=page.api_message(exc),
                status_code=422,
            )
        page.flash(response, ("error", page.api_message(exc)))
    else:
        page.flash(response, ("success", page.t("tokens.salvo")))
    return response


@router.post(URL + "/{token_id}/revogar")
async def revoke_token(
    token_id: str,
    page: TokensAdmin,
    db: DB,
    request: Request,
    csrf_token: Field = "",
    volta: Field = URL,
) -> Response:
    check_csrf(page, csrf_token)
    back = safe_next(volta) if volta.startswith(URL) else URL
    response = RedirectResponse(back, status_code=303)
    try:
        await api.revoke_any_api_token(uuid.UUID(token_id), page.auth, db, request)
    except ValueError:
        page.flash(response, ("error", page.t("comum.erroInesperado")))
    except HTTPException as exc:
        page.flash(response, ("error", page.api_message(exc)))
    else:
        page.flash(response, ("success", page.t("tokens.revogado")))
    return response
