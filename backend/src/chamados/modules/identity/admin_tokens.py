"""Tokens de API (docs/05), só para quem administra os usuários (`admin.users`). Cada token é uma
**integração** (ex.: um assistente de IA): criar o token cria, por trás, uma conta de integração
(`users.is_integration`) com o nome do token, o papel (Colaborador ou Administrador) e os grupos
escolhidos, sem e-mail, nome de usuário nem senha; ela age com as permissões e a visibilidade
desse papel e desses grupos, e o token só no que as permissões dele deixam, dentro das áreas que a
conta pode usar (`token_access.owner_areas`). Revogar o token desativa a integração. Nenhum token
entra aqui (`token_access.ROUTES`)."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from chamados.core.permissions import Actor, P
from chamados.db.session import DB
from chamados.modules.identity.deps import Auth, require
from chamados.modules.identity.models import ApiToken, User
from chamados.modules.identity.schemas import (
    ApiTokenCreated,
    ApiTokenIn,
    ApiTokenOut,
    ApiTokenPermissionsIn,
    WhatsAppReach,
)
from chamados.modules.identity.token_access import owner_areas
from chamados.modules.identity.tokens import (
    issue_api_token,
    revoke_api_token,
    set_api_token_permissions,
    whatsapp_reach,
)
from chamados.modules.organization.models import Role, Team, TeamMember
from chamados.modules.tickets import service as tickets
from chamados.modules.whatsapp.models import WhatsAppChannel, WhatsAppChat

router = APIRouter(prefix="/admin/api-tokens", tags=["usuários"])
Admin = Annotated[Auth, Depends(require(P.ADMIN_USERS))]

_WITH_TEAMS = (
    selectinload(ApiToken.user).selectinload(User.memberships).selectinload(TeamMember.team)
)
OUTSIDE = "Marque só as áreas que a integração pode usar: o papel e os grupos dela decidem."


class IntegrationTeam(BaseModel):
    id: uuid.UUID
    name: str


class Integration(BaseModel):
    """A conta de integração do token: quem aparece no histórico, no chat e no WhatsApp."""

    id: uuid.UUID
    role: Literal["agent", "admin"]
    teams: list[IntegrationTeam]
    is_active: bool


class AdminApiTokenOut(ApiTokenOut):
    integration: Integration


class AdminApiTokenList(BaseModel):
    items: list[AdminApiTokenOut]


def _integration(user: User) -> Integration:
    return Integration(
        id=user.public_id,
        role="admin" if user.role.code == "admin" else "agent",
        teams=[
            IntegrationTeam(id=m.team.public_id, name=m.team.name)
            for m in sorted(user.memberships, key=lambda m: m.team.name.casefold())
        ],
        is_active=user.is_active,
    )


def token_out(token: ApiToken) -> AdminApiTokenOut:
    return AdminApiTokenOut(
        id=token.public_id,
        name=token.name,
        permissions=token.permissions,
        whatsapp=whatsapp_reach(token),
        created_at=token.created_at,
        expires_at=token.expires_at,
        last_used_at=token.last_used_at,
        integration=_integration(token.user),
    )


async def _teams(db: DB, ids: list[uuid.UUID]) -> list[Team]:
    """Os grupos ativos escolhidos; ao menos um (como toda pessoa, docs/08)."""
    teams = list(await db.scalars(select(Team).where(Team.public_id.in_(set(ids)), Team.is_active)))
    if not teams or len(teams) != len(set(ids)):
        raise HTTPException(422, "Escolha ao menos um grupo ativo para a integração.")
    return teams


def _check_areas(role: str, teams: list[Team], permissions: list[str]) -> None:
    """O token não passa da conta: permissão fora das áreas que o papel e os grupos dela alcançam
    não fica (só daria 403). Antes de mudar qualquer coisa."""
    owner = Actor(user_id=0, role=role, manages_clients=any(t.manages_clients for t in teams))
    areas = owner_areas(owner)
    if any(p.split(".")[0] not in areas for p in permissions):
        raise HTTPException(422, OUTSIDE)


async def _checked_reach(db: DB, reach: WhatsAppReach) -> WhatsAppReach:
    """O alcance no WhatsApp com números que existem e, em `selected`, ao menos um grupo, de um
    dos números escolhidos (fora de `selected`, os grupos não ficam guardados)."""
    channels = list(dict.fromkeys(reach.channels))
    known = set(
        await db.scalars(
            select(WhatsAppChannel.public_id).where(WhatsAppChannel.public_id.in_(channels))
        )
    )
    if known != set(channels):
        raise HTTPException(422, "Número do WhatsApp não encontrado.")
    groups = list(dict.fromkeys(reach.groups)) if reach.chats == "selected" else []
    if reach.chats == "selected":
        if not groups:
            raise HTTPException(422, "Escolha ao menos um grupo do WhatsApp.")
        found = set(
            await db.scalars(
                select(WhatsAppChat.public_id)
                .join(WhatsAppChannel, WhatsAppChannel.id == WhatsAppChat.channel_id)
                .where(
                    WhatsAppChat.public_id.in_(groups),
                    WhatsAppChat.is_group,
                    WhatsAppChannel.public_id.in_(channels),
                )
            )
        )
        if found != set(groups):
            raise HTTPException(422, "O grupo escolhido não é de um dos números do token.")
    return WhatsAppReach(channels=channels, chats=reach.chats, groups=groups)


@router.get("", response_model=AdminApiTokenList)
async def list_api_tokens(_: Admin, db: DB) -> AdminApiTokenList:
    """Os tokens não revogados (os vencidos também), pelo nome e do mais novo ao mais antigo."""
    stmt = (
        select(ApiToken)
        .join(ApiToken.user)
        .where(ApiToken.revoked_at.is_(None), User.is_integration)
        .options(_WITH_TEAMS)
        .order_by(ApiToken.name, ApiToken.created_at.desc(), ApiToken.id.desc())
    )
    return AdminApiTokenList(items=[token_out(t) for t in await db.scalars(stmt)])


@router.post("", response_model=ApiTokenCreated, status_code=201)
async def create_api_token(
    data: ApiTokenIn, auth: Admin, db: DB, request: Request
) -> ApiTokenCreated:
    """A integração e o token dela; o valor vem só nesta resposta."""
    name = data.name.strip()
    if not name:
        raise HTTPException(422, "Dê um nome ao token.")
    if not data.permissions:
        raise HTTPException(422, "Marque ao menos uma permissão.")
    teams = await _teams(db, data.team_ids)
    _check_areas(data.role, teams, data.permissions)
    reach = await _checked_reach(db, data.whatsapp or WhatsAppReach())
    role = (await db.scalars(select(Role).where(Role.code == data.role))).one()
    user = User(
        public_id=uuid.uuid4(),  # a auditoria o grava antes do flush
        full_name=name,
        display_name=name,
        role=role,
        is_integration=True,
        memberships=[TeamMember(team=t, role="member") for t in teams],
    )
    db.add(user)
    raw, token = issue_api_token(
        db,
        user,
        name,
        data.permissions,
        data.days,
        actor_user_id=auth.user.id,
        request=request,
        whatsapp=reach,
        integration={"role": data.role, "teams": sorted(t.name for t in teams)},
    )
    await db.commit()
    await db.refresh(token)
    return ApiTokenCreated(
        id=token.public_id,
        name=token.name,
        permissions=token.permissions,
        whatsapp=whatsapp_reach(token),
        created_at=token.created_at,
        expires_at=token.expires_at,
        last_used_at=token.last_used_at,
        token=raw,
    )


async def active_token(db: DB, token_id: uuid.UUID) -> ApiToken:
    """O token ativo de uma integração, com a conta e os grupos dela (404 se não houver)."""
    token = await db.scalar(
        select(ApiToken)
        .join(ApiToken.user)
        .where(ApiToken.public_id == token_id, ApiToken.revoked_at.is_(None), User.is_integration)
        .options(_WITH_TEAMS)
    )
    if token is None:
        raise HTTPException(404, "Token não encontrado.")
    return token


@router.get("/{token_id}", response_model=AdminApiTokenOut)
async def get_api_token(token_id: uuid.UUID, _: Admin, db: DB) -> AdminApiTokenOut:
    return token_out(await active_token(db, token_id))


@router.patch("/{token_id}", status_code=204)
async def update_api_token(
    token_id: uuid.UUID, data: ApiTokenPermissionsIn, auth: Admin, db: DB, request: Request
) -> None:
    """Muda as permissões do token e, com `whatsapp`, `team_ids` e `role`, o alcance no WhatsApp,
    os grupos e o papel da integração; o valor continua o mesmo."""
    token = await active_token(db, token_id)
    user = token.user
    if not data.permissions:
        raise HTTPException(422, "Marque ao menos uma permissão.")
    teams = (
        await _teams(db, data.team_ids)
        if data.team_ids is not None
        else [m.team for m in user.memberships]
    )
    before_role = user.role.code
    role = data.role or before_role
    _check_areas(role, teams, data.permissions)
    current_reach = whatsapp_reach(token)
    reach = await _checked_reach(db, data.whatsapp) if data.whatsapp else current_reach
    before_teams = sorted(m.team.name for m in user.memberships)
    if data.team_ids is not None:
        wanted = {t.id for t in teams}
        for m in [m for m in user.memberships if m.team_id not in wanted]:
            await tickets.release(db, auth, user, m.team_id)  # os chamados do grupo passam adiante
            user.memberships.remove(m)
        current = {m.team_id for m in user.memberships}
        user.memberships += [
            TeamMember(team=t, role="member") for t in teams if t.id not in current
        ]
    after_teams = sorted(t.name for t in teams)
    if role != before_role:
        user.role = (await db.scalars(select(Role).where(Role.code == role))).one()
    changed = (data.permissions, reach, after_teams, role)
    if changed != (token.permissions, current_reach, before_teams, before_role):
        set_api_token_permissions(
            db,
            token,
            data.permissions,
            actor_user_id=auth.user.id,
            request=request,
            whatsapp=reach,
            teams=(before_teams, after_teams),
            role=(before_role, role),
        )
    await db.commit()


@router.delete("/{token_id}", status_code=204)
async def revoke_any_api_token(token_id: uuid.UUID, auth: Admin, db: DB, request: Request) -> None:
    """Revoga o token e desativa a integração (os chamados abertos dela passam adiante)."""
    token = await active_token(db, token_id)
    revoke_api_token(db, token, actor_user_id=auth.user.id, request=request)
    await tickets.release(db, auth, token.user)
    token.user.is_active = False
    await db.commit()
