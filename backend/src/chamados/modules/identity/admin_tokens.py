"""Tokens de API (docs/05): quem tem o token (`api_token.own`: o Agente de IA e o Administrador)
cria no próprio nome, vê os próprios tokens ativos, muda as permissões deles e os revoga; quem
administra os usuários (`admin.users`) vê, muda e revoga os de todas as pessoas. Nenhum token
entra aqui (`token_access.ROUTES`)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import contains_eager

from chamados.core.permissions import P, can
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
from chamados.modules.identity.tokens import (
    issue_api_token,
    revoke_api_token,
    set_api_token_permissions,
    whatsapp_reach,
)
from chamados.modules.whatsapp.models import WhatsAppChannel, WhatsAppChat

router = APIRouter(prefix="/admin/api-tokens", tags=["usuários"])
Owner = Annotated[Auth, Depends(require(P.API_TOKEN_OWN))]


def _sees_all(auth: Auth) -> bool:
    """Quem administra os usuários cuida dos tokens de todas as pessoas; os outros, dos próprios."""
    return can(auth.actor, P.ADMIN_USERS)


class TokenOwner(BaseModel):
    id: uuid.UUID
    display_name: str
    email: str | None
    is_active: bool


class AdminApiTokenOut(ApiTokenOut):
    user: TokenOwner


class AdminApiTokenList(BaseModel):
    items: list[AdminApiTokenOut]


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
async def list_api_tokens(
    auth: Owner,
    db: DB,
    user: Annotated[uuid.UUID | None, Query(description="só os desta pessoa")] = None,
) -> AdminApiTokenList:
    """Os tokens não revogados (os vencidos também), pela pessoa e do mais novo ao mais antigo:
    os de todas as pessoas para quem administra os usuários; para os outros, os próprios."""
    stmt = (
        select(ApiToken)
        .join(ApiToken.user)
        .options(contains_eager(ApiToken.user))
        .where(ApiToken.revoked_at.is_(None))
        .order_by(User.display_name, ApiToken.created_at.desc(), ApiToken.id.desc())
    )
    if not _sees_all(auth):
        stmt = stmt.where(ApiToken.user_id == auth.user.id)
    if user is not None:
        stmt = stmt.where(User.public_id == user)
    return AdminApiTokenList(
        items=[
            AdminApiTokenOut(
                id=t.public_id,
                name=t.name,
                permissions=t.permissions,
                whatsapp=whatsapp_reach(t),
                created_at=t.created_at,
                expires_at=t.expires_at,
                last_used_at=t.last_used_at,
                user=TokenOwner(
                    id=t.user.public_id,
                    display_name=t.user.display_name,
                    email=t.user.email,
                    is_active=t.user.is_active,
                ),
            )
            for t in await db.scalars(stmt)
        ]
    )


@router.post("", response_model=ApiTokenCreated, status_code=201)
async def create_api_token(
    data: ApiTokenIn, auth: Owner, db: DB, request: Request
) -> ApiTokenCreated:
    """Um token no nome de quem cria; o valor vem só nesta resposta."""
    name = data.name.strip()
    if not name:
        raise HTTPException(422, "Dê um nome ao token.")
    if not data.permissions:
        raise HTTPException(422, "Marque ao menos uma permissão.")
    reach = await _checked_reach(db, data.whatsapp or WhatsAppReach())
    raw, token = issue_api_token(
        db,
        auth.user,
        name,
        data.permissions,
        data.days,
        actor_user_id=auth.user.id,
        request=request,
        whatsapp=reach,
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


async def _active(db: DB, auth: Auth, token_id: uuid.UUID) -> ApiToken:
    """O token não revogado; de outra pessoa, só para quem administra os usuários (404 para os
    outros, como um que não existe)."""
    token = await db.scalar(
        select(ApiToken).where(ApiToken.public_id == token_id, ApiToken.revoked_at.is_(None))
    )
    if token is None or (token.user_id != auth.user.id and not _sees_all(auth)):
        raise HTTPException(404, "Token não encontrado.")
    return token


@router.patch("/{token_id}", status_code=204)
async def update_api_token(
    token_id: uuid.UUID, data: ApiTokenPermissionsIn, auth: Owner, db: DB, request: Request
) -> None:
    """Muda as permissões do token e, com `whatsapp`, o alcance no WhatsApp; o valor continua o
    mesmo."""
    token = await _active(db, auth, token_id)
    if not data.permissions:
        raise HTTPException(422, "Marque ao menos uma permissão.")
    current = whatsapp_reach(token)
    reach = await _checked_reach(db, data.whatsapp) if data.whatsapp else current
    if data.permissions != token.permissions or reach != current:
        set_api_token_permissions(
            db,
            token,
            data.permissions,
            actor_user_id=auth.user.id,
            request=request,
            whatsapp=reach,
        )
        await db.commit()


@router.delete("/{token_id}", status_code=204)
async def revoke_any_api_token(token_id: uuid.UUID, auth: Owner, db: DB, request: Request) -> None:
    token = await _active(db, auth, token_id)
    revoke_api_token(db, token, actor_user_id=auth.user.id, request=request)
    await db.commit()
