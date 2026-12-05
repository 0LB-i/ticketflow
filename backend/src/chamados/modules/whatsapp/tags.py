"""As etiquetas do chat do WhatsApp: as de cada número, quem as cria e as conversas de cada uma."""

import uuid
from collections.abc import Collection, Sequence
from typing import Any

from fastapi import HTTPException, Request
from sqlalchemy import (
    delete,
    false,
    func,
    literal,
    select,
    true,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from chamados.core.permissions import Actor
from chamados.modules.audit.service import record
from chamados.modules.identity.deps import Auth
from chamados.modules.whatsapp import service
from chamados.modules.whatsapp.models import (
    TAG_COLORS,
    WhatsAppChannel,
    WhatsAppChat,
    WhatsAppChatTag,
    WhatsAppTag,
)
from chamados.modules.whatsapp.service import (
    CHANNEL_NOT_FOUND,
    _chat_search,
    is_manager,
    visible,
)

NOT_TAG_MANAGER = "Só os responsáveis pelo número criam, editam e apagam etiquetas."
TAG_NAME_REQUIRED = "Informe o nome da etiqueta."
TAG_NAME_TOO_LONG = "O nome da etiqueta passou do limite de 40 caracteres."
TAG_NAME_TAKEN = "Já existe uma etiqueta com este nome."
TAG_COLOR_INVALID = "Escolha uma das cores."
TAG_NOT_FOUND = "Etiqueta não encontrada."


# Etiquetas --------------------------------------------------------------------------------------


async def tags(db: AsyncSession, channel_id: int) -> Sequence[WhatsAppTag]:
    """As etiquetas do número, pelo nome."""
    return (
        await db.scalars(
            select(WhatsAppTag)
            .where(WhatsAppTag.channel_id == channel_id)
            .order_by(func.lower(WhatsAppTag.name), WhatsAppTag.id)
        )
    ).all()


async def tag_chats(
    db: AsyncSession,
    channel_id: int,
    tag_id: int | None,
    search: str | None = None,
    limit: int | None = None,
) -> tuple[list[tuple[WhatsAppChat, bool]], bool]:
    """Para escolher as conversas da etiqueta (contatos e grupos): as da lista do número (com
    mensagem, sem as bloqueadas) que já têm a etiqueta e as mais recentes, até `limit`; e se têm a
    etiqueta. `search`: só as com o texto no nome ou no número (como a busca da lista), entre
    todas. Na tela, primeiro as que têm, depois pelo nome. Devolve também se ficaram conversas de
    fora (a busca as acha)."""
    limit = limit or service.CHATS
    has = (
        select(WhatsAppChatTag.chat_id)
        .where(WhatsAppChatTag.chat_id == WhatsAppChat.id, WhatsAppChatTag.tag_id == tag_id)
        .exists()
        if tag_id is not None
        else false()
    ).label("tem")
    rows = (
        await db.execute(
            select(WhatsAppChat, has)
            .where(
                WhatsAppChat.channel_id == channel_id,
                WhatsAppChat.last_message_at.is_not(None),
                WhatsAppChat.blocked_at.is_(None),
                _chat_search(search) if search else true(),
            )
            .order_by(has.desc(), WhatsAppChat.last_message_at.desc(), WhatsAppChat.id.desc())
            .limit(limit + 1)
        )
    ).all()
    chats = [(chat, bool(tagged)) for chat, tagged in rows[:limit]]
    chats.sort(
        key=lambda r: (not r[1], (r[0].display_name or r[0].name or r[0].jid).lower(), r[0].id)
    )
    return chats, len(rows) > limit


async def chat_tags(db: AsyncSession, chat_ids: Collection[int]) -> dict[int, list[WhatsAppTag]]:
    """As etiquetas de cada conversa (pelo nome), numa consulta só."""
    if not chat_ids:
        return {}
    rows = await db.execute(
        select(WhatsAppChatTag.chat_id, WhatsAppTag)
        .join(WhatsAppTag, WhatsAppTag.id == WhatsAppChatTag.tag_id)
        .where(WhatsAppChatTag.chat_id.in_(chat_ids))
        .order_by(func.lower(WhatsAppTag.name), WhatsAppTag.id)
    )
    found: dict[int, list[WhatsAppTag]] = {}
    for chat_id, tag in rows:
        found.setdefault(chat_id, []).append(tag)
    return found


async def tag_channel(
    db: AsyncSession, actor: Actor, public_id: uuid.UUID | None
) -> WhatsAppChannel:
    """O número cujas etiquetas a pessoa muda: um dos que ela atende, e só se for responsável."""
    channel = await db.scalar(
        visible(actor).where(WhatsAppChannel.public_id == (public_id or uuid.UUID(int=0)))
    )
    if channel is None:
        raise HTTPException(404, CHANNEL_NOT_FOUND)
    if not await is_manager(db, actor.user_id, channel.id):
        raise HTTPException(403, NOT_TAG_MANAGER)
    return channel


async def find_tag(db: AsyncSession, channel_id: int, tag_id: uuid.UUID) -> WhatsAppTag | None:
    """A etiqueta do número (a de outro número, ou apagada: None)."""
    return await db.scalar(
        select(WhatsAppTag).where(
            WhatsAppTag.public_id == tag_id, WhatsAppTag.channel_id == channel_id
        )
    )


async def channel_tag(db: AsyncSession, channel: WhatsAppChannel, tag_id: uuid.UUID) -> WhatsAppTag:
    tag = await find_tag(db, channel.id, tag_id)
    if tag is None:
        raise HTTPException(404, TAG_NOT_FOUND)
    return tag


async def _tag_named(db: AsyncSession, channel_id: int, name: str) -> uuid.UUID | None:
    """A etiqueta do número com este nome (sem diferença de maiúsculas), se houver."""
    return await db.scalar(
        select(WhatsAppTag.public_id).where(
            WhatsAppTag.channel_id == channel_id, func.lower(WhatsAppTag.name) == name.lower()
        )
    )


async def save_tag(
    db: AsyncSession,
    auth: Auth,
    request: Request | None,
    channel: WhatsAppChannel,
    name: str,
    color: str,
    tag_id: uuid.UUID | None = None,
    add: Collection[uuid.UUID] = (),
    remove: Collection[uuid.UUID] = (),
) -> WhatsAppTag:
    """Cria a etiqueta do número (ou, com `tag_id`, renomeia e troca a cor). O nome não se repete
    no número, sem diferença de maiúsculas. Põe a etiqueta nas conversas `add` e tira das `remove`
    (só o que a pessoa mudou na janela: as outras ficam como estão, mesmo as que alguém mudou
    pelo painel enquanto isso; as de outro número são ignoradas; sem auditoria, como no painel).
    Quem chama confere o responsável (`tag_channel`)."""
    name = " ".join(name.split())
    if not name:
        raise HTTPException(422, TAG_NAME_REQUIRED)
    if len(name) > 40:
        raise HTTPException(422, TAG_NAME_TOO_LONG)
    if color not in TAG_COLORS:
        raise HTTPException(422, TAG_COLOR_INVALID)
    taken = await _tag_named(db, channel.id, name)
    if taken is not None and taken != tag_id:
        raise HTTPException(422, TAG_NAME_TAKEN)
    after = {"name": name, "color": color}
    tag = await channel_tag(db, channel, tag_id) if tag_id else None
    before = {"name": tag.name, "color": tag.color} if tag else None
    # A mudança vai num SAVEPOINT (o begin_nested descarrega o que havia antes dele): se outra
    # pessoa salvou o mesmo nome entre a conferência acima e agora, o índice único recusa e só
    # o SAVEPOINT volta; o resto da sessão (o número) continua valendo para a resposta.
    try:
        async with db.begin_nested():
            if tag is None:
                tag = WhatsAppTag(channel_id=channel.id, name=name, color=color)
                db.add(tag)
            else:
                tag.name, tag.color = name, color
            await db.flush()
    except IntegrityError as exc:
        raise HTTPException(422, TAG_NAME_TAKEN) from exc
    action = "whatsapp_tag.updated" if before else "whatsapp_tag.created"
    if before != after:
        record(
            db,
            action,
            request=request,
            actor_user_id=auth.user.id,
            target_type="whatsapp_tag",
            target_id=tag.public_id,
            before=before,
            after={"channel": str(channel.public_id), **after},
        )
    await _set_tag_chats(db, channel, tag, add, remove)
    await db.commit()
    return tag


async def _set_tag_chats(
    db: AsyncSession,
    channel: WhatsAppChannel,
    tag: WhatsAppTag,
    add: Collection[uuid.UUID],
    remove: Collection[uuid.UUID],
) -> None:
    def ids(chats: Collection[uuid.UUID]) -> Any:
        return select(WhatsAppChat.id).where(
            WhatsAppChat.channel_id == channel.id, WhatsAppChat.public_id.in_(chats)
        )

    if remove:
        await db.execute(
            delete(WhatsAppChatTag).where(
                WhatsAppChatTag.tag_id == tag.id, WhatsAppChatTag.chat_id.in_(ids(remove))
            )
        )
    if add:
        await db.execute(
            insert(WhatsAppChatTag)
            .from_select(["chat_id", "tag_id"], select(ids(add).subquery().c.id, literal(tag.id)))
            .on_conflict_do_nothing()
        )


async def delete_tag(
    db: AsyncSession,
    auth: Auth,
    request: Request | None,
    channel: WhatsAppChannel,
    tag_id: uuid.UUID,
) -> None:
    """Apaga a etiqueta do número; ela sai de todas as conversas (em cascata, no banco)."""
    tag = await channel_tag(db, channel, tag_id)
    await db.delete(tag)
    record(
        db,
        "whatsapp_tag.deleted",
        request=request,
        actor_user_id=auth.user.id,
        target_type="whatsapp_tag",
        target_id=tag.public_id,
        before={"channel": str(channel.public_id), "name": tag.name, "color": tag.color},
    )
    await db.commit()


async def set_chat_tags(
    db: AsyncSession, chat: WhatsAppChat, tag_ids: Collection[uuid.UUID]
) -> bool:
    """As etiquetas da conversa passam a ser estas (as de outro número são ignoradas). Qualquer
    pessoa que atende o número. Devolve se mudou."""
    wanted = set(
        (
            await db.scalars(
                select(WhatsAppTag.id).where(
                    WhatsAppTag.channel_id == chat.channel_id, WhatsAppTag.public_id.in_(tag_ids)
                )
            )
        ).all()
        if tag_ids
        else ()
    )
    current = set(
        (
            await db.scalars(
                select(WhatsAppChatTag.tag_id).where(WhatsAppChatTag.chat_id == chat.id)
            )
        ).all()
    )
    if wanted == current:
        return False
    if current - wanted:
        await db.execute(
            delete(WhatsAppChatTag).where(
                WhatsAppChatTag.chat_id == chat.id, WhatsAppChatTag.tag_id.in_(current - wanted)
            )
        )
    if wanted - current:
        await db.execute(
            insert(WhatsAppChatTag)
            .values([{"chat_id": chat.id, "tag_id": t} for t in wanted - current])
            .on_conflict_do_nothing()
        )
    await db.commit()
    return True
