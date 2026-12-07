"""Tokens de API (docs/05), só para quem administra os usuários. Cada token é uma integração (ex.:
um assistente de IA): criar com o nome, o papel (Colaborador ou Administrador), os grupos e as
permissões por área; ver os ativos; mudar o papel, os grupos, as permissões e o alcance no WhatsApp
(`/admin/tokens/{id}`); revogar (a integração é desativada). Na tabela de permissões, as áreas de
administrador aparecem só com o papel Administrador (`data-se-papel`, app.js), e Clientes com ele
ou com um grupo que cadastra clientes (`data-se-clientes`), na hora, na criação e na edição. O
valor do token aparece uma vez só, na própria resposta da criação (sem redirecionar: um aviso no
cookie o guardaria no navegador). Os dados vêm de `identity/admin_tokens.py`."""

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError
from sqlalchemy import select

from chamados.core.permissions import P
from chamados.db.session import DB
from chamados.modules.identity import admin_tokens as api
from chamados.modules.identity.schemas import (
    ApiTokenCreated,
    ApiTokenIn,
    ApiTokenPermissionsIn,
)
from chamados.modules.identity.token_access import ACTIONS, AREA_NEEDS, AREAS
from chamados.modules.organization.models import Team
from chamados.modules.whatsapp import channels as whatsapp_channels
from chamados.web.page import LoggedPage, check_csrf, requires, safe_next

router = APIRouter()

TokensAdmin = Annotated[LoggedPage, requires(P.ADMIN_USERS)]
Field = Annotated[str, Form()]
Checks = Annotated[list[str] | None, Form()]
URL = "/admin/tokens"
DAYS = (30, 90, 365)
NO_EXPIRY = "sem"  # a opção Sem validade do campo dias
NO_REACH = {"channels": [], "chats": "all", "groups": []}
ROLES = ("agent", "admin")
# As áreas que só o papel Administrador alcança (as do Colaborador aparecem sempre; Clientes
# aparece com o papel Administrador ou com o grupo que cadastra clientes, e o servidor confere).
ADMIN_AREAS = frozenset(
    a for a, need in AREA_NEEDS.items() if need is not None and need != P.CLIENT_VIEW
)


def _reach_form(
    numeros: list[str] | None, conversas: str, grupos: list[str] | None
) -> dict[str, Any]:
    """O alcance no WhatsApp como o formulário mandou (o que volta à tela num erro)."""
    return {"channels": numeros or [], "chats": conversas, "groups": grupos or []}


async def _whatsapp_options(db: DB) -> dict[str, Any]:
    """Os números e os grupos de cada um, para a escolha do alcance, e os nomes para o resumo."""
    channels = await whatsapp_channels.all_channels(db)
    groups = [(c, await whatsapp_channels.known_groups(db, c)) for c in channels]
    return {
        "channels": channels,
        "groups": [(c, chats) for c, chats in groups if chats],
        "channel_names": {str(c.public_id): c.name for c in channels},
    }


async def _team_options(db: DB) -> list[tuple[str, str, bool]]:
    """Os grupos ativos: o id, o nome e se cadastra clientes."""
    teams = await db.scalars(select(Team).where(Team.is_active).order_by(Team.name))
    return [(str(t.public_id), t.name, t.manages_clients) for t in teams]


def _clients_on(role: str, team_ids: list[str], team_options: list[tuple[str, str, bool]]) -> bool:
    """A linha Clientes da tabela aparece: papel Administrador ou um grupo que cadastra clientes."""
    return role == "admin" or any(
        manages and value in team_ids for value, _, manages in team_options
    )


async def _page(
    page: LoggedPage,
    db: DB,
    *,
    created: ApiTokenCreated | None = None,
    form: dict[str, Any] | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    form = form or {
        "nome": "",
        "role": "agent",
        "team_ids": [],
        "permissoes": ["tickets.view"],
        "dias": "90",
        "whatsapp": NO_REACH,
    }
    team_options = await _team_options(db)
    return page.render(
        "admin/tokens.html",
        status_code=status_code,
        tokens=(await api.list_api_tokens(page.auth, db)).items,
        created=created,
        form=form,
        role_options=[(r, page.t(f"usuarios.papeis.{r}")) for r in ROLES],
        team_options=team_options,
        areas=AREAS,
        admin_areas=ADMIN_AREAS,
        clients_on=_clients_on(form["role"], form["team_ids"], team_options),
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
async def tokens_page(page: TokensAdmin, db: DB) -> HTMLResponse:
    return await _page(page, db)


@router.post(URL)
async def create_token(
    page: TokensAdmin,
    db: DB,
    request: Request,
    csrf_token: Field = "",
    nome: Field = "",
    role: Field = "agent",
    team_ids: Checks = None,
    permissoes: Checks = None,
    dias: Field = "90",
    whatsapp_numeros: Checks = None,
    whatsapp_conversas: Field = "all",
    whatsapp_grupos: Checks = None,
) -> Response:
    check_csrf(page, csrf_token)
    permissoes, team_ids = permissoes or [], team_ids or []
    reach = _reach_form(whatsapp_numeros, whatsapp_conversas, whatsapp_grupos)
    form = {
        "nome": nome,
        "role": role,
        "team_ids": team_ids,
        "permissoes": permissoes,
        "dias": dias,
        "whatsapp": reach,
    }
    error = (
        page.t("tokens.semNome")
        if not nome.strip()
        else page.t("tokens.semGrupo")
        if not team_ids
        else page.t("tokens.semPermissao")
        if not permissoes
        else None
    )
    if error:
        return await _page(page, db, form=form, error=error, status_code=422)
    try:
        days = None if dias == NO_EXPIRY else dias
        data = ApiTokenIn.model_validate(
            {
                "name": nome,
                "role": role,
                "team_ids": team_ids,
                "permissions": permissoes,
                "days": days,
                "whatsapp": reach,
            }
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
    role: str | None = None,
    selected: list[str] | None = None,
    teams: list[str] | None = None,
    reach: dict[str, Any] | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    try:
        token = await api.active_token(db, uuid.UUID(token_id))
    except ValueError:
        raise HTTPException(404) from None
    out = api.token_out(token)
    role = out.integration.role if role is None else role
    teams = [str(t.id) for t in out.integration.teams] if teams is None else teams
    team_options = await _team_options(db)
    return page.render(
        "admin/token_edit.html",
        status_code=status_code,
        token=out,
        role=role,
        role_options=[(r, page.t(f"usuarios.papeis.{r}")) for r in ROLES],
        selected=token.permissions if selected is None else selected,
        teams=teams,
        team_options=team_options,
        reach=out.whatsapp.model_dump(mode="json") if reach is None else reach,
        error=error,
        areas=AREAS,
        admin_areas=ADMIN_AREAS,
        clients_on=_clients_on(role, teams, team_options),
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
    role: Field = "",
    team_ids: Checks = None,
    permissoes: Checks = None,
    whatsapp_numeros: Checks = None,
    whatsapp_conversas: Field = "all",
    whatsapp_grupos: Checks = None,
) -> Response:
    check_csrf(page, csrf_token)
    permissoes, team_ids = permissoes or [], team_ids or []
    reach = _reach_form(whatsapp_numeros, whatsapp_conversas, whatsapp_grupos)
    form: dict[str, Any] = {
        "role": role or None,
        "selected": permissoes,
        "teams": team_ids,
        "reach": reach,
    }
    error = (
        page.t("tokens.semGrupo")
        if not team_ids
        else page.t("tokens.semPermissao")
        if not permissoes
        else None
    )
    if error:
        return await _edit_page(page, db, token_id, **form, error=error, status_code=422)
    try:
        data = ApiTokenPermissionsIn.model_validate(
            {
                "permissions": permissoes,
                "whatsapp": reach,
                "team_ids": team_ids,
                "role": role or None,
            }
        )
        token = uuid.UUID(token_id)
    except (ValidationError, ValueError):
        error = page.t("comum.erroInesperado")
        return await _edit_page(page, db, token_id, **form, error=error, status_code=422)
    response = RedirectResponse(URL, status_code=303)
    try:
        await api.update_api_token(token, data, page.auth, db, request)
    except HTTPException as exc:
        if exc.status_code == 422:  # grupos, áreas ou alcance: volta ao formulário, com o erro
            return await _edit_page(
                page, db, token_id, **form, error=page.api_message(exc), status_code=422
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
