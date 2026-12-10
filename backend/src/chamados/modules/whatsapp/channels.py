"""A administração dos números do WhatsApp (cadastro, conexão, exclusão), as mensagens
automáticas e os envios em massa para os grupos.
"""

import secrets
import shutil
import uuid
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request
from sqlalchemy import (
    Select,
    any_,
    func,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from starlette.concurrency import run_in_threadpool

from chamados.core.timezone import LOCAL_TZ
from chamados.modules.audit.service import record
from chamados.modules.identity.deps import Auth
from chamados.modules.identity.models import ApiToken, User
from chamados.modules.jobs import service as jobs
from chamados.modules.organization.models import Team, TeamMember
from chamados.modules.whatsapp.bridge import Bridge
from chamados.modules.whatsapp.ingest import (
    Media,
    _outgoing,
)
from chamados.modules.whatsapp.messages import (
    _queue_send,
)
from chamados.modules.whatsapp.models import (
    STATES,
    WhatsAppBroadcast,
    WhatsAppChannel,
    WhatsAppChannelManager,
    WhatsAppChat,
)
from chamados.modules.whatsapp.service import (
    CHANNEL_NOT_FOUND,
    EMPTY,
    MAX_TEXT,
    TOO_LONG,
    _count_unread,
)

NAME_REQUIRED = "Informe o nome do número."
TEAM_NOT_FOUND = "Grupo não encontrado."
MANAGER_NOT_MEMBER = "Os responsáveis precisam ser membros do grupo."
AUTO_REPLY_REQUIRED = "Escreva a resposta automática para ligá-la."
AUTO_PAUSE_INVALID = "A pausa precisa ser de 1 a 1440 minutos."
INTERVAL_INVALID = "O intervalo máximo entre os grupos precisa ser de 5 a 600 segundos."
WHEN_INVALID = "Escolha uma data e hora no futuro para o envio."
NO_GROUPS = "Este número ainda não tem grupos para receber a mensagem."
BROADCAST_NOT_FOUND = "Envio não encontrado."
BROADCAST_DONE = "Este envio já saiu ou foi cancelado."


# Administração dos números ----------------------------------------------------------------------


async def all_channels(db: AsyncSession) -> Sequence[WhatsAppChannel]:
    return (
        await db.scalars(
            select(WhatsAppChannel)
            .options(selectinload(WhatsAppChannel.managers))
            .order_by(WhatsAppChannel.name)
        )
    ).all()


async def channel_by_id(db: AsyncSession, public_id: uuid.UUID) -> WhatsAppChannel:
    channel = await db.scalar(
        select(WhatsAppChannel)
        .options(selectinload(WhatsAppChannel.managers))
        .where(WhatsAppChannel.public_id == public_id)
    )
    if channel is None:
        raise HTTPException(404, CHANNEL_NOT_FOUND)
    return channel


async def team_members(db: AsyncSession, team_id: int) -> Sequence[User]:
    return (
        await db.scalars(
            select(User)
            .join(TeamMember, TeamMember.user_id == User.id)
            .where(
                TeamMember.team_id == team_id, User.is_active.is_(True), User.deleted_at.is_(None)
            )
            .order_by(User.display_name)
        )
    ).all()


def _snapshot(channel: WhatsAppChannel) -> dict[str, Any]:
    return {
        "name": channel.name,
        "team_id": channel.team_id,
        "sign_messages": channel.sign_messages,
        "managers": sorted(m.user_id for m in channel.managers),
    }


async def _check(
    db: AsyncSession, name: str, team_id: uuid.UUID | None, managers: Iterable[uuid.UUID]
) -> tuple[str, Team, list[int]]:
    name = name.strip()
    if not name:
        raise HTTPException(422, NAME_REQUIRED)
    team = await db.scalar(select(Team).where(Team.public_id == team_id)) if team_id else None
    if team is None:
        raise HTTPException(422, TEAM_NOT_FOUND)
    wanted = set(managers)
    members = {u.public_id: u.id for u in await team_members(db, team.id)}
    if not wanted <= members.keys():
        raise HTTPException(422, MANAGER_NOT_MEMBER)
    return name[:100], team, sorted(members[m] for m in wanted)


async def create_channel(
    db: AsyncSession,
    auth: Auth,
    request: Request | None,
    *,
    name: str,
    team_id: uuid.UUID | None,
) -> WhatsAppChannel:
    name, team, _ = await _check(db, name, team_id, [])
    channel = WhatsAppChannel(name=name, team_id=team.id, managers=[])
    db.add(channel)
    await db.flush()
    record(
        db,
        "whatsapp_channel.created",
        request=request,
        actor_user_id=auth.user.id,
        target_type="whatsapp_channel",
        target_id=channel.public_id,
        after=_snapshot(channel),
    )
    await db.commit()
    return channel


async def update_channel(
    db: AsyncSession,
    auth: Auth,
    request: Request | None,
    channel: WhatsAppChannel,
    *,
    name: str,
    team_id: uuid.UUID | None,
    managers: Iterable[uuid.UUID],
    sign_messages: bool,
) -> None:
    name, team, manager_ids = await _check(db, name, team_id, managers)
    before = _snapshot(channel)
    channel.name = name
    channel.team_id = team.id
    channel.sign_messages = sign_messages
    # Só a diferença: tirar e pôr de volta a mesma pessoa na mesma descarga violaria a chave.
    channel.managers = [m for m in channel.managers if m.user_id in manager_ids]
    current = {m.user_id for m in channel.managers}
    channel.managers.extend(
        WhatsAppChannelManager(user_id=i) for i in manager_ids if i not in current
    )
    await db.flush()
    record(
        db,
        "whatsapp_channel.updated",
        request=request,
        actor_user_id=auth.user.id,
        target_type="whatsapp_channel",
        target_id=channel.public_id,
        before=before,
        after=_snapshot(channel),
    )
    await db.commit()


async def connect(db: AsyncSession, bridge: Bridge, channel: WhatsAppChannel) -> None:
    """Liga o número na ponte: sem sessão salva, ela gera o QR code para ler no celular."""
    result = await bridge.start(channel.public_id)
    if result.get("state") in STATES:
        channel.state = result["state"]
        await db.commit()


async def disconnect(
    db: AsyncSession,
    bridge: Bridge,
    auth: Auth,
    request: Request | None,
    channel: WhatsAppChannel,
) -> None:
    """Tira o TicketFlow dos aparelhos conectados do número. As conversas guardadas ficam."""
    await bridge.logout(channel.public_id)
    channel.state = "logged_out"
    record(
        db,
        "whatsapp_channel.disconnected",
        request=request,
        actor_user_id=auth.user.id,
        target_type="whatsapp_channel",
        target_id=channel.public_id,
        before={"phone": channel.phone},
    )
    await db.commit()


async def delete_channel(
    db: AsyncSession,
    bridge: Bridge,
    auth: Auth,
    request: Request | None,
    channel: WhatsAppChannel,
    media: Path,
) -> None:
    """Exclui o número: sai da ponte (apaga a sessão; sem a ponte, `BridgeError` e nada muda) e
    leva junto as conversas, as mensagens, os envios e os arquivos dele na pasta media. Sai também
    do alcance dos tokens de API."""
    await bridge.logout(channel.public_id)
    chats = (
        await db.scalars(
            select(WhatsAppChat.public_id).where(WhatsAppChat.channel_id == channel.id)
        )
    ).all()
    tokens = await db.scalars(
        select(ApiToken).where(any_(ApiToken.whatsapp_channels) == channel.public_id)
    )
    for token in tokens:
        token.whatsapp_channels = [c for c in token.whatsapp_channels if c != channel.public_id]
        token.whatsapp_groups = [g for g in token.whatsapp_groups if g not in chats]
    record(
        db,
        "whatsapp_channel.deleted",
        request=request,
        actor_user_id=auth.user.id,
        target_type="whatsapp_channel",
        target_id=channel.public_id,
        before={**_snapshot(channel), "phone": channel.phone},
    )
    await db.delete(channel)  # o banco apaga o resto em cascata
    await db.commit()
    folders = [media / kind / str(channel.public_id) for kind in ("in", "avatars", "auto", "gifs")]
    folders += [media / "out" / str(c) for c in chats]
    for folder in folders:
        await run_in_threadpool(shutil.rmtree, folder, ignore_errors=True)


# Mensagens automáticas (só o administrador; a página do número) ----------------------------------

AUTO_TEXT_MAX = MAX_TEXT
BROADCASTS = 20  # os últimos envios na página do número
# Entre um grupo e outro, um tempo sorteado do mínimo (fixo) ao máximo escolhido no envio, para o
# WhatsApp não ver um ritmo de robô.
INTERVAL_MIN = 5  # segundos
INTERVAL_DEFAULT = 10  # o máximo sugerido, em segundos
INTERVAL_MAX = 600


async def set_auto_reply(
    db: AsyncSession,
    auth: Auth,
    request: Request | None,
    channel: WhatsAppChannel,
    *,
    enabled: bool,
    text: str,
    pause: str,
    media: Media | None = None,
    remove_media: bool = False,
) -> None:
    """Liga, desliga ou muda a resposta automática fora do expediente (com a auditoria). `media`:
    o arquivo novo (já guardado, `store_media`); `remove_media`: tira o que estava. O arquivo
    antigo fica na pasta media (uma mensagem já enviada aponta para ele)."""
    text = text.strip()
    try:
        minutes = int(pause)
    except ValueError:
        raise HTTPException(422, AUTO_PAUSE_INVALID) from None
    if not 1 <= minutes <= 1440:
        raise HTTPException(422, AUTO_PAUSE_INVALID)
    keeps_media = media is not None or (channel.auto_reply_media_path and not remove_media)
    if enabled and not text and not keeps_media:
        raise HTTPException(422, AUTO_REPLY_REQUIRED)
    if len(text) > AUTO_TEXT_MAX:
        raise HTTPException(422, TOO_LONG)
    before = _auto_snapshot(channel)
    channel.auto_reply_enabled = enabled
    channel.auto_reply_text = text or None
    channel.auto_reply_pause = minutes
    if media is not None or remove_media:
        new = media or Media(None, None, None, None)
        channel.auto_reply_media_path, channel.auto_reply_media_mime = new.path, new.mime
        channel.auto_reply_media_name, channel.auto_reply_media_size = new.name, new.size
    record(
        db,
        "whatsapp_channel.auto_reply",
        request=request,
        actor_user_id=auth.user.id,
        target_type="whatsapp_channel",
        target_id=channel.public_id,
        before=before,
        after=_auto_snapshot(channel),
    )
    await db.commit()


def _auto_snapshot(channel: WhatsAppChannel) -> dict[str, Any]:
    return {
        "enabled": channel.auto_reply_enabled,
        "text": channel.auto_reply_text,
        "pause": channel.auto_reply_pause,
        "file": channel.auto_reply_media_name,
    }


def _groups(channel: WhatsAppChannel) -> Select[WhatsAppChat]:
    """Os grupos do número que o TicketFlow conhece (os que já tiveram mensagem), sem os
    bloqueados."""
    return select(WhatsAppChat).where(
        WhatsAppChat.channel_id == channel.id,
        WhatsAppChat.is_group,
        WhatsAppChat.blocked_at.is_(None),
        WhatsAppChat.last_message_at.is_not(None),
    )


async def known_groups(db: AsyncSession, channel: WhatsAppChannel) -> Sequence[WhatsAppChat]:
    """Os grupos do número que o TicketFlow conhece, pelo nome (o alcance de um token)."""
    name = func.coalesce(WhatsAppChat.display_name, WhatsAppChat.name, WhatsAppChat.jid)
    return (await db.scalars(_groups(channel).order_by(name, WhatsAppChat.id))).all()


async def count_groups(db: AsyncSession, channel: WhatsAppChannel) -> int:
    return await db.scalar(select(func.count()).select_from(_groups(channel).subquery())) or 0


async def broadcasts(db: AsyncSession, channel: WhatsAppChannel) -> Sequence[WhatsAppBroadcast]:
    """Os últimos envios para os grupos: os agendados primeiro, depois os mais recentes."""
    return (
        await db.scalars(
            select(WhatsAppBroadcast)
            .where(WhatsAppBroadcast.channel_id == channel.id)
            .order_by(
                (WhatsAppBroadcast.status == "scheduled").desc(),
                WhatsAppBroadcast.scheduled_at.desc(),
            )
            .limit(BROADCASTS)
        )
    ).all()


def local_datetime(value: str) -> datetime:
    """A data e hora dos campos da tela ("2026-12-03T09:00"), no fuso da máquina."""
    try:
        return datetime.fromisoformat(value).replace(tzinfo=LOCAL_TZ)
    except ValueError:
        raise HTTPException(422, WHEN_INVALID) from None


async def create_broadcast(
    db: AsyncSession,
    auth: Auth,
    request: Request | None,
    channel: WhatsAppChannel,
    *,
    text: str,
    when: datetime | None,
    interval: str,
    media: Media | None = None,
) -> WhatsAppBroadcast:
    """Uma mensagem para todos os grupos do número, agora (`when` nulo) ou na data e hora, com a
    foto, o vídeo ou o áudio (`media`, já guardado). Na hora, a tarefa `whatsapp.broadcast` a põe
    na fila de cada grupo, espaçadas por um tempo sorteado de `INTERVAL_MIN` a `interval`."""
    text = text.strip()
    if not text and media is None:
        raise HTTPException(422, EMPTY)
    if len(text) > MAX_TEXT:
        raise HTTPException(422, TOO_LONG)
    try:
        seconds = int(interval)
    except ValueError:
        raise HTTPException(422, INTERVAL_INVALID) from None
    if not INTERVAL_MIN <= seconds <= INTERVAL_MAX:
        raise HTTPException(422, INTERVAL_INVALID)
    now = datetime.now(UTC)
    if when is not None and when <= now:
        raise HTTPException(422, WHEN_INVALID)
    if not await count_groups(db, channel):
        raise HTTPException(422, NO_GROUPS)
    broadcast = WhatsAppBroadcast(
        channel_id=channel.id,
        body=text or None,
        media_path=media.path if media else None,
        media_mime=media.mime if media else None,
        media_name=media.name if media else None,
        media_size=media.size if media else None,
        scheduled_at=when or now,
        interval_seconds=seconds,
        created_by_id=auth.user.id,
    )
    db.add(broadcast)
    await db.flush()
    jobs.enqueue_at(db, broadcast.scheduled_at, "whatsapp.broadcast", broadcast_id=broadcast.id)
    record(
        db,
        "whatsapp_broadcast.created",
        request=request,
        actor_user_id=auth.user.id,
        target_type="whatsapp_channel",
        target_id=channel.public_id,
        after={
            "broadcast": str(broadcast.public_id),
            "text": text,
            "file": media.name if media else None,
            "scheduled_at": broadcast.scheduled_at.isoformat(),
            "interval_seconds": seconds,
        },
    )
    await db.commit()
    return broadcast


async def cancel_broadcast(
    db: AsyncSession,
    auth: Auth,
    request: Request | None,
    channel: WhatsAppChannel,
    broadcast_id: uuid.UUID,
) -> None:
    """Cancela um envio que ainda não saiu (a tarefa, na hora, não faz nada)."""
    broadcast = await db.scalar(
        select(WhatsAppBroadcast).where(
            WhatsAppBroadcast.public_id == broadcast_id,
            WhatsAppBroadcast.channel_id == channel.id,
        )
    )
    if broadcast is None:
        raise HTTPException(404, BROADCAST_NOT_FOUND)
    if broadcast.status != "scheduled":
        raise HTTPException(422, BROADCAST_DONE)
    broadcast.status = "canceled"
    record(
        db,
        "whatsapp_broadcast.canceled",
        request=request,
        actor_user_id=auth.user.id,
        target_type="whatsapp_channel",
        target_id=channel.public_id,
        before={"broadcast": str(broadcast.public_id), "status": "scheduled"},
    )
    await db.commit()


async def run_broadcast(db: AsyncSession, broadcast_id: int) -> None:
    """Tarefa da fila (whatsapp.broadcast), na hora do envio: uma mensagem em cada grupo, com o
    nome de quem criou (a assinatura, como no envio comum) e, entre uma e outra, um tempo sorteado
    de `INTERVAL_MIN` ao máximo do envio (cada uma é uma tarefa whatsapp.send que só roda na sua
    vez). Cancelado ou já feito, nada."""
    broadcast = await db.scalar(
        select(WhatsAppBroadcast)
        .where(WhatsAppBroadcast.id == broadcast_id)
        .with_for_update(of=WhatsAppBroadcast)
    )
    if broadcast is None or broadcast.status != "scheduled":
        return
    channel = await db.get(WhatsAppChannel, broadcast.channel_id)
    groups = (await db.scalars(_groups(channel))).all() if channel else []
    now = datetime.now(UTC)
    media = (
        Media(
            broadcast.media_path, broadcast.media_mime, broadcast.media_name, broadcast.media_size
        )
        if broadcast.media_path
        else None
    )
    per_group = []
    for group in groups:
        messages = _outgoing(group, broadcast.body, media, now, author_id=broadcast.created_by_id)
        db.add_all(messages)
        per_group.append(messages)
        group.last_message_at = now
        await _count_unread(db, group, broadcast.created_by_id, len(messages))
    await db.flush()
    # Um grupo de cada vez, com o tempo sorteado antes do próximo; no mesmo grupo (o texto e o
    # áudio), um segundo entre as duas. Um envio antigo, de antes do mínimo, vale o mínimo.
    top = max(INTERVAL_MIN, broadcast.interval_seconds)
    offset = 0
    for i, messages in enumerate(per_group):
        if i:
            offset += INTERVAL_MIN + secrets.randbelow(top - INTERVAL_MIN + 1)
        for j, message in enumerate(messages):
            run_after = now + timedelta(seconds=offset + j)
            _queue_send(db, message, run_after)
    broadcast.status = "sent"
    broadcast.sent_at = now
    broadcast.groups = len(per_group)
    await db.commit()
