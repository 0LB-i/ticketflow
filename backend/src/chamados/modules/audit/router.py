"""Consulta do log de auditoria (docs/13: /admin/auditoria). Exige audit.view."""

import ipaddress
import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import String, cast, or_, select
from sqlalchemy.orm import aliased

from chamados.core.permissions import P
from chamados.db.session import DB
from chamados.modules.audit.models import AuditLog
from chamados.modules.identity.deps import Auth, require
from chamados.modules.identity.models import User
from chamados.modules.organization.models import Team

router = APIRouter(prefix="/admin/audit-log", tags=["auditoria"])

INVALID_IP = "IP ou faixa inválida."


class AuditEntry(BaseModel):
    id: int
    action: str
    actor_id: uuid.UUID | None
    actor_name: str | None
    target_type: str | None
    target_id: str | None
    target_name: str | None = None
    ip: str | None
    user_agent: str | None = None
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    created_at: datetime


class AuditPage(BaseModel):
    items: list[AuditEntry]
    next_cursor: int | None


def ip_network(value: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network:
    """Um IP (`45.186.88.7`) ou uma faixa (`45.186.88.0/24`)."""
    try:
        return ipaddress.ip_network(value.strip(), strict=False)
    except ValueError:
        raise HTTPException(422, INVALID_IP) from None


@router.get("", response_model=AuditPage)
async def list_audit(
    _: Annotated[Auth, Depends(require(P.AUDIT_VIEW))],
    db: DB,
    action: Annotated[
        list[str] | None, Query(description="prefixo, ex.: auth. ou user. (pode repetir)")
    ] = None,
    actor_id: Annotated[uuid.UUID | None, Query(description="quem fez")] = None,
    ip: Annotated[str | None, Query(description="IP ou faixa, ex.: 45.186.88.0/24")] = None,
    since: Annotated[datetime | None, Query(description="a partir de")] = None,
    until: Annotated[datetime | None, Query(description="antes de")] = None,
    cursor: int | None = None,
    limit: int = Query(default=50, ge=1, le=200),
) -> AuditPage:
    # O nome do alvo, quando é uma pessoa ou um grupo (os outros já trazem o nome em `after`).
    target_user = aliased(User)
    stmt = (
        select(AuditLog, User, target_user.full_name, Team.name)
        .outerjoin(User, User.id == AuditLog.actor_user_id)
        .outerjoin(
            target_user,
            (AuditLog.target_type == "user")
            & (AuditLog.target_id == cast(target_user.public_id, String)),
        )
        .outerjoin(
            Team,
            (AuditLog.target_type == "team") & (AuditLog.target_id == cast(Team.public_id, String)),
        )
        .order_by(AuditLog.id.desc())
        .limit(limit + 1)
    )
    if action:
        stmt = stmt.where(or_(*(AuditLog.action.startswith(a) for a in action)))
    if actor_id:
        stmt = stmt.where(User.public_id == actor_id)
    if ip:
        stmt = stmt.where(AuditLog.ip.op("<<=")(str(ip_network(ip))))
    if since:
        stmt = stmt.where(AuditLog.created_at >= since)
    if until:
        stmt = stmt.where(AuditLog.created_at < until)
    if cursor:
        stmt = stmt.where(AuditLog.id < cursor)
    rows = (await db.execute(stmt)).all()
    items = [
        AuditEntry(
            id=log.id,
            action=log.action,
            actor_id=user.public_id if user else None,
            actor_name=user.full_name if user else None,
            target_type=log.target_type,
            target_id=log.target_id,
            target_name=user_name or team_name,
            ip=str(log.ip) if log.ip else None,
            user_agent=log.user_agent,
            before=log.before,
            after=log.after,
            created_at=log.created_at,
        )
        for log, user, user_name, team_name in rows[:limit]
    ]
    return AuditPage(items=items, next_cursor=items[-1].id if len(rows) > limit else None)
