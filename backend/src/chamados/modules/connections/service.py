"""Regras das conexões externas (/admin/conexoes, `admin.users`): criar, mudar e apagar o
assistente que responde no chat interno, com a auditoria (a chave nunca vai para ela), e testar
a conexão. `agent_for` diz à tela do chat interno quem responde por uma integração."""

import uuid
from dataclasses import dataclass

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from chamados.modules.audit.service import record
from chamados.modules.connections import client
from chamados.modules.connections.models import AgentConnection
from chamados.modules.identity.models import User

NOT_FOUND = "Conexão não encontrada."
NO_NAME = "Dê um nome à conexão."
NO_URL = "Escreva o endereço do assistente, com http:// ou https://."
NO_KEY = "Escreva a chave do assistente."
NEW_URL_KEY = "Com o endereço novo, escreva a chave de novo."
NO_INTEGRATION = "Escolha a integração em nome de quem o assistente responde."


@dataclass
class AgentIn:
    """O formulário da conexão. `key` vazia: continua a guardada."""

    name: str
    url: str
    key: str
    integration: uuid.UUID | None
    active: bool = True


def normalize_url(url: str) -> str:
    """O endereço como o cliente o usa: sem a barra e sem o `/v1` do fim (422 se não é um
    endereço http ou https)."""
    url = url.strip().rstrip("/").removesuffix("/v1").rstrip("/")
    scheme, _, host = url.partition("://")
    if scheme.lower() not in ("http", "https") or not host or any(c.isspace() for c in url):
        raise HTTPException(422, NO_URL)
    return url


async def integrations(db: AsyncSession, current: AgentConnection | None = None) -> list[User]:
    """As integrações ativas (as contas dos tokens de API) que podem responder: as sem
    assistente, mais a da conexão aberta."""
    taken = select(AgentConnection.user_id)
    if current is not None:
        taken = taken.where(AgentConnection.id != current.id)
    return list(
        await db.scalars(
            select(User)
            .where(
                User.is_integration,
                User.is_active,
                User.deleted_at.is_(None),
                User.id.not_in(taken),
            )
            .order_by(User.display_name)
        )
    )


async def list_connections(db: AsyncSession) -> list[AgentConnection]:
    return list(
        await db.scalars(select(AgentConnection).order_by(AgentConnection.name, AgentConnection.id))
    )


async def get(db: AsyncSession, public_id: uuid.UUID) -> AgentConnection:
    conn = await db.scalar(select(AgentConnection).where(AgentConnection.public_id == public_id))
    if conn is None:
        raise HTTPException(404, NOT_FOUND)
    return conn


def _url_key(data: AgentIn, current: AgentConnection | None) -> tuple[str, str]:
    """O endereço e a chave. A chave em branco continua a guardada só no mesmo endereço: a
    guardada nunca vai para um endereço novo (quem o trocasse a receberia no servidor dele)."""
    url = normalize_url(data.url)
    key = data.key.strip()
    if not key and current is not None:
        if url != current.url:
            raise HTTPException(422, NEW_URL_KEY)
        key = current.key
    if not key:
        raise HTTPException(422, NO_KEY)
    return url, key


async def _checked(
    db: AsyncSession, data: AgentIn, current: AgentConnection | None
) -> tuple[str, str, str, User]:
    name = data.name.strip()
    if not name:
        raise HTTPException(422, NO_NAME)
    url, key = _url_key(data, current)
    user = next(
        (u for u in await integrations(db, current) if u.public_id == data.integration), None
    )
    if user is None:
        raise HTTPException(422, NO_INTEGRATION)
    return name, url, key, user


def _audited(conn: AgentConnection) -> dict[str, object]:
    return {
        "connection": str(conn.public_id),
        "name": conn.name,
        "url": conn.url,
        "integration": conn.user.display_name,
        "active": conn.is_active,
    }


async def create(
    db: AsyncSession, data: AgentIn, *, actor_user_id: int, request: Request | None = None
) -> AgentConnection:
    name, url, key, user = await _checked(db, data, None)
    conn = AgentConnection(
        public_id=uuid.uuid4(),  # a auditoria o grava antes do flush
        name=name,
        url=url,
        key=key,
        user=user,
        is_active=data.active,
    )
    db.add(conn)
    after = _audited(conn)
    record(
        db,
        "agent_connection.created",
        request=request,
        actor_user_id=actor_user_id,
        target_type="user",
        target_id=user.public_id,
        after=after,
    )
    await db.commit()
    return conn


async def update(
    db: AsyncSession,
    conn: AgentConnection,
    data: AgentIn,
    *,
    actor_user_id: int,
    request: Request | None = None,
) -> None:
    """Muda a conexão; a auditoria só diz se a chave mudou."""
    name, url, key, user = await _checked(db, data, conn)
    before = _audited(conn)
    key_changed = key != conn.key
    conn.name, conn.url, conn.key, conn.user, conn.is_active = name, url, key, user, data.active
    after = {**_audited(conn), "key_changed": key_changed}
    if after != {**before, "key_changed": False}:
        record(
            db,
            "agent_connection.updated",
            request=request,
            actor_user_id=actor_user_id,
            target_type="user",
            target_id=user.public_id,
            before=before,
            after=after,
        )
    await db.commit()


async def delete(
    db: AsyncSession, conn: AgentConnection, *, actor_user_id: int, request: Request | None = None
) -> None:
    record(
        db,
        "agent_connection.deleted",
        request=request,
        actor_user_id=actor_user_id,
        target_type="user",
        target_id=conn.user.public_id,
        before=_audited(conn),
    )
    await db.delete(conn)
    await db.commit()


async def test(data: AgentIn, current: AgentConnection | None = None) -> None:
    """Confere se o assistente responde com o endereço e a chave do formulário (a chave vazia,
    a guardada), sem guardar nada (502 com o motivo)."""
    url, key = _url_key(data, current)
    try:
        await client.check(url, key)
    except client.AgentError as e:
        message = str(e)  # as mensagens de `client` (DOWN, BAD_KEY, REFUSED), com a tradução
        raise HTTPException(502, message) from e


async def agent_for(db: AsyncSession, user_id: int) -> AgentConnection | None:
    """O assistente ligado que responde pela integração `user_id`, com a conta ainda ativa."""
    conn: AgentConnection | None = await db.scalar(
        select(AgentConnection)
        .join(User, User.id == AgentConnection.user_id)
        .where(
            AgentConnection.user_id == user_id,
            AgentConnection.is_active,
            User.is_active,
            User.is_integration,
        )
    )
    return conn
