"""Registro na auditoria (docs/08 §8.8, docs/09 §9.8), as sessões de cada pessoa (quem entrou e
por quanto tempo), os bloqueios que acendem o aviso do menu e a limpeza pelo prazo das
Configurações."""

import ipaddress
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import Request
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from chamados.modules.audit.models import AuditLog
from chamados.modules.identity.models import User, UserSession

# O que acende o aviso do menu: os bloqueios de conta e de IP.
BLOCKS = ("auth.locked", "auth.ip_blocked")
ALERT_WINDOW = timedelta(hours=24)


def client_ip(request: Request | None) -> str | None:
    host = request.client.host if request and request.client else None
    try:
        return str(ipaddress.ip_address(host)) if host else None
    except ValueError:
        return None


def record(
    db: AsyncSession,
    action: str,
    *,
    request: Request | None = None,
    actor_user_id: int | None = None,
    target_type: str | None = None,
    target_id: object = None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> None:
    db.add(
        AuditLog(
            action=action,
            actor_user_id=actor_user_id,
            target_type=target_type,
            target_id=str(target_id) if target_id is not None else None,
            ip=client_ip(request),
            user_agent=request.headers.get("user-agent") if request else None,
            before=before,
            after=after,
        )
    )


# --- sessões ---------------------------------------------------------------------------------

SessionState = Literal["active", "ended", "expired"]


@dataclass(frozen=True)
class SessionRow:
    id: int
    user_name: str
    ip: str | None
    user_agent: str | None
    created_at: datetime
    last_seen_at: datetime
    state: SessionState

    @property
    def minutes(self) -> int:
        """Do login à última atividade (anotada a cada minuto)."""
        return int((self.last_seen_at - self.created_at).total_seconds() // 60)


@dataclass(frozen=True)
class SessionPage:
    items: list[SessionRow]
    next_cursor: int | None
    total: int
    total_minutes: int


def _state(s: UserSession, idle: timedelta, now: datetime) -> SessionState:
    """Encerrada: saiu, trocou a senha ou foi desativada antes de expirar. Revogar uma sessão
    que já tinha expirado (desativar a pessoa revoga todas) não a torna encerrada."""
    ends = min(s.expires_at, s.last_seen_at + idle)
    if s.revoked_at is not None and s.revoked_at < ends:
        return "ended"
    return "expired" if ends <= now or s.revoked_at is not None else "active"


async def list_sessions(
    db: AsyncSession,
    *,
    idle: timedelta,
    now: datetime,
    user_id: uuid.UUID | None = None,
    ip: ipaddress.IPv4Network | ipaddress.IPv6Network | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    cursor: int | None = None,
    limit: int = 50,
) -> SessionPage:
    """As sessões, da mais nova para trás, com o total delas e do tempo (dos filtros, sem a
    página)."""
    conditions = []
    if user_id:
        conditions.append(User.public_id == user_id)
    if ip:
        conditions.append(UserSession.ip.op("<<=")(str(ip)))
    if since:
        conditions.append(UserSession.created_at >= since)
    if until:
        conditions.append(UserSession.created_at < until)
    base = select(UserSession).join(User, User.id == UserSession.user_id).where(*conditions)
    total, seconds = (
        await db.execute(
            select(
                func.count(),
                func.coalesce(
                    func.sum(
                        func.extract("epoch", UserSession.last_seen_at - UserSession.created_at)
                    ),
                    0,
                ),
            )
            .select_from(UserSession)
            .join(User, User.id == UserSession.user_id)
            .where(*conditions)
        )
    ).one()
    stmt = base.order_by(UserSession.id.desc()).limit(limit + 1)
    if cursor:
        stmt = stmt.where(UserSession.id < cursor)
    rows = (await db.scalars(stmt)).unique().all()
    items = [
        SessionRow(
            id=s.id,
            user_name=s.user.full_name,
            ip=str(s.ip) if s.ip else None,
            user_agent=s.user_agent,
            created_at=s.created_at,
            last_seen_at=s.last_seen_at,
            state=_state(s, idle, now),
        )
        for s in rows[:limit]
    ]
    return SessionPage(
        items=items,
        next_cursor=items[-1].id if len(rows) > limit else None,
        total=total,
        total_minutes=int(seconds // 60),
    )


# --- aviso do menu ---------------------------------------------------------------------------


async def unseen_blocks(db: AsyncSession, user: User, now: datetime) -> int:
    """Bloqueios (de conta e de IP) das últimas 24 h que a pessoa ainda não viu na aba Acessos."""
    since = now - ALERT_WINDOW
    if user.audit_seen_at and user.audit_seen_at > since:
        since = user.audit_seen_at
    return (
        await db.scalar(
            select(func.count()).where(AuditLog.action.in_(BLOCKS), AuditLog.created_at > since)
        )
        or 0
    )


# --- limpeza ---------------------------------------------------------------------------------


async def purge(db: AsyncSession, months: int | None, now: datetime) -> tuple[int, int]:
    """Apaga a auditoria e as sessões (já terminadas) de antes do prazo; sem prazo, nada.
    Devolve quantas de cada."""
    if months is None:
        return 0, 0
    cutoff = now - timedelta(days=round(months * 30.44))
    logs = await db.execute(delete(AuditLog).where(AuditLog.created_at < cutoff))
    sessions = await db.execute(
        delete(UserSession).where(UserSession.last_seen_at < cutoff, UserSession.expires_at < now)
    )
    await db.commit()
    return logs.rowcount, sessions.rowcount  # type: ignore[attr-defined]
