"""O que chega da ponte do WhatsApp (`ingest`, chamado pelo consumer dentro do worker): as
mensagens, os ticks, os arquivos, as edições, as reações, as fixadas, os nomes, as fotos e os LIDs.
"""

import hashlib
import mimetypes
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

from fastapi import HTTPException
from sqlalchemy import (
    Text,
    column,
    delete,
    func,
    literal,
    select,
    update,
    values,
)
from sqlalchemy.dialects.postgresql import distinct_on, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from chamados.modules.jobs import service as jobs
from chamados.modules.system.work_hours import in_team_hours, load_calendar
from chamados.modules.whatsapp.messages import (
    OWN,
    Upload,
    _copy,
    _erase,
    _queue_send,
    disk_ok,
    inside_media,
    kind_for,
    new_wa_id,
    outgoing,
    set_pin,
    set_reaction,
    signed,
)
from chamados.modules.whatsapp.models import (
    STATES,
    WhatsAppChannel,
    WhatsAppChat,
    WhatsAppChatTag,
    WhatsAppMessage,
    WhatsAppPin,
    WhatsAppUnread,
)
from chamados.modules.whatsapp.service import (
    DISK_FULL,
    PIN_DEFAULT,
    PIN_SECONDS,
    RANK,
    _count_unread,
)

NOT_MEDIA = "Escolha uma foto, um vídeo ou um áudio."


# O que chega da ponte -------------------------------------------------------------------------


def _timestamp(value: Any) -> datetime:
    try:
        return datetime.fromtimestamp(int(value), UTC)
    except (TypeError, ValueError, OverflowError):
        return datetime.now(UTC)


# As conversas já lidas no lote, por (número, jid): o histórico traz milhares de mensagens das
# mesmas conversas. O lote de LIDs junta e apaga conversas, e esvazia isto.
Chats = dict[tuple[int, str], WhatsAppChat]


async def _chat(
    db: AsyncSession, channel: WhatsAppChannel, jid: str, name: str | None, chats: Chats
) -> WhatsAppChat:
    if (chat := chats.get((channel.id, jid))) is not None:
        return chat
    # populate_existing: a conversa já carregada na sessão (pela junção dos LIDs, por exemplo) vem
    # com o que o banco tem agora (o nome do UPDATE em bloco).
    find = (
        select(WhatsAppChat)
        .where(WhatsAppChat.channel_id == channel.id, WhatsAppChat.jid == jid)
        .execution_options(populate_existing=True)
    )
    chat = await db.scalar(find)
    if chat is None:
        # Só a conversa nova passa pelo INSERT (ele gasta um número da sequência mesmo sem gravar).
        await db.execute(
            insert(WhatsAppChat)
            .values(channel_id=channel.id, jid=jid, is_group=jid.endswith("@g.us"), name=name)
            .on_conflict_do_nothing(index_elements=["channel_id", "jid"])
        )
        chat = (await db.scalars(find)).one()
    chats[(channel.id, jid)] = chat
    return chat


async def _mentions(
    db: AsyncSession, channel: WhatsAppChannel, mentions: Any
) -> dict[str, dict[str, str | None]] | None:
    """Quem a mensagem marca (o que aparece depois do @ → o jid) com o nome que o TicketFlow
    conhece agora: o nosso número, o da conversa individual com a pessoa (o de exibição ou o do
    WhatsApp) ou o último com que ela escreveu num grupo do número. Sem nome, a tela mostra o
    número."""
    if not isinstance(mentions, dict):
        return None
    jids = {str(k): str(v) for k, v in mentions.items() if isinstance(v, str) and "@" in v}
    if not jids:
        return None
    names: dict[str, str] = {}
    chats = await db.execute(
        select(WhatsAppChat.jid, func.coalesce(WhatsAppChat.display_name, WhatsAppChat.name)).where(
            WhatsAppChat.channel_id == channel.id, WhatsAppChat.jid.in_(jids.values())
        )
    )
    names.update({jid: name for jid, name in chats if name})
    missing = [jid for jid in jids.values() if jid not in names]
    if missing:
        senders = await db.execute(
            select(WhatsAppMessage.sender_jid, WhatsAppMessage.sender_name)
            .join(WhatsAppChat, WhatsAppChat.id == WhatsAppMessage.chat_id)
            .where(
                WhatsAppChat.channel_id == channel.id,
                WhatsAppMessage.sender_jid.in_(missing),
                WhatsAppMessage.sender_name.is_not(None),
            )
            .ext(distinct_on(WhatsAppMessage.sender_jid))
            .order_by(WhatsAppMessage.sender_jid, WhatsAppMessage.sent_at.desc())
        )
        names.update({jid: name for jid, name in senders if jid and name})
    if channel.phone:
        names[f"{channel.phone}@s.whatsapp.net"] = channel.name
    return {text: {"jid": jid, "name": names.get(jid)} for text, jid in jids.items()}


async def _ingest_message(
    db: AsyncSession, channel: WhatsAppChannel, event: dict[str, Any], chats: Chats
) -> None:
    jid = str(event["jid"])
    group = jid.endswith("@g.us")
    push_name = event.get("push_name")
    # O nome da conversa: o assunto do grupo ou, na individual, o nome que o contato usa.
    name = event.get("chat_name") if group else (None if event.get("from_me") else push_name)
    chat = await _chat(db, channel, jid, name, chats)
    if name and (group or not chat.name):
        chat.name = name
    sent_at = _timestamp(event.get("ts"))
    inserted = await db.scalar(
        insert(WhatsAppMessage)
        .values(
            chat_id=chat.id,
            wa_id=str(event["id"]),
            from_me=bool(event.get("from_me")),
            sender_jid=event.get("sender"),
            sender_name=None if event.get("from_me") else push_name,
            kind=event.get("kind") or "other",
            body=event.get("text"),
            file_name=event.get("file_name"),
            mime_type=event.get("mime"),
            file_size=event.get("size"),
            reply_to_wa_id=event.get("reply_to"),
            latitude=event.get("latitude"),
            longitude=event.get("longitude"),
            contact_phone=event.get("phone"),
            forwarded=bool(event.get("forwarded")),
            mentions=await _mentions(db, channel, event.get("mentions")),
            status=(event.get("status") or "sent") if event.get("from_me") else "received",
            sent_at=sent_at,
        )
        .on_conflict_do_nothing(index_elements=["chat_id", "wa_id"])
        .returning(WhatsAppMessage.id)
    )
    if inserted is None:
        return  # já estava guardada (a cópia do que enviamos daqui, ou um evento repetido)
    if chat.last_message_at is None or sent_at > chat.last_message_at:
        chat.last_message_at = sent_at
    if event.get("history"):
        return
    # A do cliente e a mandada pelo celular do número: não lidas para todos do grupo (as enviadas
    # daqui contam no envio; a cópia que a ponte devolve parou acima).
    await _count_unread(db, chat)
    if not event.get("from_me") and not chat.blocked_at:
        await _auto_reply(db, channel, chat, sent_at)


class Media(NamedTuple):
    """O arquivo de uma mensagem automática, na pasta media (o caminho é relativo a ela)."""

    path: str | None
    mime: str | None
    name: str | None
    size: int | None


def _outgoing(
    chat: WhatsAppChat,
    text: str | None,
    media: Media | None,
    now: datetime,
    *,
    author_id: int | None = None,
    automatic: bool = False,
) -> list[WhatsAppMessage]:
    """As mensagens de uma mensagem automática: o texto, o arquivo com o texto de legenda ou, no
    áudio (que no WhatsApp não tem legenda), o texto e depois o áudio."""

    def message(body: str | None, file: Media | None) -> WhatsAppMessage:
        return WhatsAppMessage(
            chat_id=chat.id,
            wa_id=new_wa_id(),
            from_me=True,
            author_id=author_id,
            automatic=automatic,
            kind=kind_for(file.mime) if file else "text",
            body=body,
            file_name=file.name if file else None,
            media_path=file.path if file else None,
            mime_type=file.mime if file else None,
            file_size=file.size if file else None,
            status="pending",
            sent_at=now,
        )

    if media is None:
        return [message(text, None)]
    if kind_for(media.mime) == "audio" and text:
        return [message(text, None), message(None, media)]
    return [message(text, media)]


def store_media(media: Path, channel: WhatsAppChannel, upload: Upload) -> Media:
    """Guarda na pasta media a foto, o vídeo ou o áudio de uma mensagem automática."""
    name = Path(upload.name or "arquivo").name[:200] or "arquivo"
    mime = upload.content_type or mimetypes.guess_type(name)[0] or ""
    if kind_for(mime) not in ("image", "video", "audio"):
        raise HTTPException(422, NOT_MEDIA)
    if not disk_ok(media):
        raise HTTPException(507, DISK_FULL)
    relative = Path("auto") / str(channel.public_id) / f"{uuid.uuid4().hex}-{name}"
    size = _copy(upload.file, media / relative)
    return Media(str(relative), mime, name, size)


# Só responde o que acabou de chegar: com a ponte parada, as mensagens acumuladas chegam juntas
# depois, e ninguém quer um aviso de "fora do expediente" de horas atrás.
AUTO_REPLY_FRESH = timedelta(minutes=10)


async def _auto_reply(
    db: AsyncSession, channel: WhatsAppChannel, chat: WhatsAppChat, sent_at: datetime
) -> None:
    """A resposta automática fora do expediente do grupo do número: só na conversa individual, e
    passada a pausa desde a última a esta conversa. Vai pela fila, sem assinatura."""
    now = datetime.now(UTC)
    if (
        chat.is_group
        or not channel.auto_reply_enabled
        or not (channel.auto_reply_text or channel.auto_reply_media_path)
        or now - sent_at > AUTO_REPLY_FRESH
    ):
        return
    pause = timedelta(minutes=channel.auto_reply_pause)
    if chat.auto_replied_at is not None and now - chat.auto_replied_at < pause:
        return
    if in_team_hours(await load_calendar(db), channel.team_id, now):
        return
    media = (
        Media(
            channel.auto_reply_media_path,
            channel.auto_reply_media_mime,
            channel.auto_reply_media_name,
            channel.auto_reply_media_size,
        )
        if channel.auto_reply_media_path
        else None
    )
    messages = _outgoing(chat, channel.auto_reply_text, media, now, automatic=True)
    db.add_all(messages)
    chat.auto_replied_at = chat.last_message_at = now
    await db.flush()
    for message in messages:
        _queue_send(db, message)


async def _message_of(
    db: AsyncSession, channel: WhatsAppChannel, event: dict[str, Any]
) -> WhatsAppMessage | None:
    """A mensagem pelo id do WhatsApp, no número. Sem a conversa: o aviso de entregue ou lida pode
    chegar pelo LID do contato, e a conversa estar guardada pelo número (ou o contrário)."""
    return await db.scalar(
        select(WhatsAppMessage)
        .join(WhatsAppChat, WhatsAppChat.id == WhatsAppMessage.chat_id)
        .where(
            WhatsAppChat.channel_id == channel.id,
            WhatsAppMessage.wa_id == str(event.get("id")),
        )
        .order_by(WhatsAppMessage.id.desc())
        .limit(1)
    )


async def _ingest_status(db: AsyncSession, channel: WhatsAppChannel, event: dict[str, Any]) -> None:
    """Os ticks, só das nossas mensagens: o estado só avança."""
    status = event.get("status")
    message = await _message_of(db, channel, event)
    if message is None or not message.from_me:
        return
    if status in RANK and RANK[status] > RANK.get(message.status, 0):
        message.status = status


async def _authored(
    db: AsyncSession, channel: WhatsAppChannel, event: dict[str, Any]
) -> WhatsAppMessage | None:
    """A mensagem de um aviso de apagar ou editar, ou do arquivo baixado: na conversa do aviso e
    só se quem o mandou escreveu a mensagem (nós, `from_me`; no grupo, o mesmo participante; na
    conversa individual, o contato é o único outro). O id vem de quem manda e não basta: qualquer
    um pode mandar um aviso com o id de uma mensagem alheia, de outra conversa ou do grupo."""
    jid = str(event.get("jid"))
    from_me = event.get("from_me") is True
    query = (
        select(WhatsAppMessage)
        .join(WhatsAppChat, WhatsAppChat.id == WhatsAppMessage.chat_id)
        .where(
            WhatsAppChat.channel_id == channel.id,
            WhatsAppChat.jid == jid,
            WhatsAppMessage.wa_id == str(event.get("id")),
            WhatsAppMessage.from_me.is_(from_me),
        )
    )
    if not from_me and jid.endswith("@g.us"):
        query = query.where(WhatsAppMessage.sender_jid == str(event.get("sender")))
    return await db.scalar(query)


async def _ingest_media(db: AsyncSession, channel: WhatsAppChannel, event: dict[str, Any]) -> None:
    """A ponte baixou o arquivo de uma mensagem que chegou. O primeiro fica: o mesmo id mandado de
    novo não troca o arquivo de uma mensagem já guardada."""
    message = await _authored(db, channel, event)
    if message is not None and message.media_path is None and event.get("path"):
        message.media_path = str(event["path"])
        message.mime_type = event.get("mime") or message.mime_type
        message.file_size = event.get("size") or message.file_size


async def _ingest_revoke(db: AsyncSession, channel: WhatsAppChannel, event: dict[str, Any]) -> None:
    """Apagada para todos no WhatsApp (pelo cliente, ou a nossa pelo celular ou por aqui)."""
    message = await _authored(db, channel, event)
    if message is not None and message.deleted_at is None:
        _erase(message)


async def _ingest_edit(db: AsyncSession, channel: WhatsAppChannel, event: dict[str, Any]) -> None:
    """Editada no WhatsApp (pelo cliente, ou a nossa pelo celular ou por aqui). A nossa, editada
    daqui, volta com a assinatura: o `body` fica sem ela, como no envio."""
    message = await _authored(db, channel, event)
    text = str(event.get("text") or "")
    if message is None or message.deleted_at is not None or not text:
        return
    if message.author is not None:
        text = text.removeprefix(signed("", message.author.display_name))
        # A mandada sem a assinatura volta também sem o "\\" do começo.
        if text == outgoing(message.body or "", None):
            return
    if text != message.body:
        message.body = text
        message.edited_at = datetime.now(UTC)


async def _ingest_reaction(
    db: AsyncSession, channel: WhatsAppChannel, event: dict[str, Any]
) -> None:
    """A reação de alguém (o emoji vazio: tirou), a uma mensagem da conversa do aviso. A do número
    pelo celular (`from_me`) substitui a que houver dele; a mandada daqui a ponte não repassa."""
    message = await _in_chat(db, channel, event)
    reactor = OWN if event.get("from_me") is True else event.get("sender")
    if message is None or message.deleted_at is not None or not reactor:
        return
    set_reaction(message, str(reactor), str(event.get("emoji") or "")[:16])


async def _in_chat(
    db: AsyncSession, channel: WhatsAppChannel, event: dict[str, Any]
) -> WhatsAppMessage | None:
    """A mensagem que a reação ou a fixada aponta, de qualquer um, na conversa do aviso."""
    return await db.scalar(
        select(WhatsAppMessage)
        .join(WhatsAppChat, WhatsAppChat.id == WhatsAppMessage.chat_id)
        .where(
            WhatsAppChat.channel_id == channel.id,
            WhatsAppChat.jid == str(event.get("jid")),
            WhatsAppMessage.wa_id == str(event.get("id")),
        )
    )


async def _ingest_pin(db: AsyncSession, channel: WhatsAppChannel, event: dict[str, Any]) -> None:
    """Alguém fixou (`pinned`, por `seconds`) ou desafixou uma mensagem da conversa do aviso: o
    contato, alguém do grupo ou o número pelo celular (`from_me`); a fixada daqui a ponte não
    repassa. O aviso de antes da última mudança (o histórico chega fora de ordem) e o de prazo já
    vencido não mudam nada."""
    message = await _in_chat(db, channel, event)
    by = OWN if event.get("from_me") is True else event.get("sender")
    if message is None or message.deleted_at is not None or not by:
        return
    at = _timestamp(event.get("ts"))
    if message.pinned_at is not None and at < message.pinned_at:
        return
    seconds = 0
    if event.get("pinned") is True:
        given = event.get("seconds")
        seconds = min(given, max(PIN_SECONDS)) if isinstance(given, int) else 0
        seconds = seconds if seconds > 0 else PIN_DEFAULT
        if at + timedelta(seconds=seconds) <= datetime.now(UTC):
            return
    await set_pin(db, message, str(by), seconds, at)


def _avatar_hash(media: Path, relative: str | None) -> str | None:
    """Do conteúdo da foto (a ponte a regrava no mesmo caminho); nulo sem ela."""
    try:
        return hashlib.sha256(inside_media(media, relative).read_bytes()).hexdigest()[:16]
    except HTTPException:  # sem foto, ou o arquivo não está lá
        return None


async def _ingest_avatar(
    db: AsyncSession, channel: WhatsAppChannel, event: dict[str, Any], media: Path
) -> None:
    """A ponte olhou a foto da conversa: o caminho na pasta media, ou nulo sem foto. A mesma foto
    olhada de novo só muda `avatar_checked_at`, que não avisa a tela (o gatilho
    whatsapp_chats_notify_update)."""
    if event.get("jid"):
        path = str(event["path"]) if event.get("path") else None
        await db.execute(
            update(WhatsAppChat)
            .where(WhatsAppChat.channel_id == channel.id, WhatsAppChat.jid == str(event["jid"]))
            .values(
                avatar_path=path,
                avatar_hash=_avatar_hash(media, path),
                avatar_checked_at=func.now(),
            )
        )


NAMES_PER_UPDATE = 1000  # o histórico do pareamento traz milhares de nomes


async def _ingest_names(
    db: AsyncSession, channel: WhatsAppChannel, names: Iterable[Any], chats: Chats
) -> None:
    """Um UPDATE … FROM (VALUES …) por bloco. O mesmo jid duas vezes (o nome da conversa e o do
    contato): fica o último."""
    latest = {
        str(item["jid"]): str(item["name"])
        for item in names
        if isinstance(item, dict) and item.get("jid") and item.get("name")
    }
    pairs = list(latest.items())
    for start in range(0, len(pairs), NAMES_PER_UPDATE):
        new = values(column("jid", Text), column("name", Text), name="new").data(
            pairs[start : start + NAMES_PER_UPDATE]
        )
        await db.execute(
            update(WhatsAppChat)
            .where(WhatsAppChat.channel_id == channel.id, WhatsAppChat.jid == new.c.jid)
            .values(name=new.c.name)
            .execution_options(synchronize_session=False)
        )
    # As conversas já lidas no lote ficam com o nome novo (sem isso, o pushName da próxima
    # mensagem tomaria o lugar do nome do contato).
    for jid, name in latest.items():
        if (chat := chats.get((channel.id, jid))) is not None:
            set_committed_value(chat, "name", name)


async def _ingest_lids(db: AsyncSession, channel: WhatsAppChannel, pairs: Iterable[Any]) -> None:
    """O LID (o contato sem o número à vista) de quem a Baileys passou a saber o número: a conversa
    guardada pelo LID vai para a do número (ou passa a ser ela), para o contato ter uma só."""
    phones = {
        str(item["lid"]): str(item["pn"])
        for item in pairs
        if isinstance(item, dict) and str(item.get("lid", "")).endswith("@lid") and item.get("pn")
    }
    if not phones:
        return
    lid_chats = await db.scalars(
        select(WhatsAppChat).where(
            WhatsAppChat.channel_id == channel.id, WhatsAppChat.jid.in_(phones)
        )
    )
    for old in lid_chats.all():
        jid = phones[old.jid]
        chat = await db.scalar(
            select(WhatsAppChat).where(
                WhatsAppChat.channel_id == channel.id, WhatsAppChat.jid == jid
            )
        )
        if chat is None:
            old.jid = jid
            continue
        # As mensagens que já estão nas duas (o mesmo id do WhatsApp) ficam só na do número.
        repeated = select(WhatsAppMessage.wa_id).where(WhatsAppMessage.chat_id == chat.id)
        await db.execute(
            delete(WhatsAppMessage).where(
                WhatsAppMessage.chat_id == old.id, WhatsAppMessage.wa_id.in_(repeated)
            )
        )
        await db.execute(
            update(WhatsAppMessage).where(WhatsAppMessage.chat_id == old.id).values(chat_id=chat.id)
        )
        # As fixadas pela conversa do LID passam para a do número (se a pessoa não tinha as duas).
        both = select(WhatsAppPin.user_id).where(WhatsAppPin.chat_id == chat.id)
        await db.execute(
            update(WhatsAppPin)
            .where(WhatsAppPin.chat_id == old.id, WhatsAppPin.user_id.not_in(both))
            .values(chat_id=chat.id)
        )
        # As etiquetas das duas ficam na do número (as do LID sairiam com ela, em cascata).
        await db.execute(
            insert(WhatsAppChatTag)
            .from_select(
                ["chat_id", "tag_id"],
                select(literal(chat.id), WhatsAppChatTag.tag_id).where(
                    WhatsAppChatTag.chat_id == old.id
                ),
            )
            .on_conflict_do_nothing()
        )
        chat.name = chat.name or old.name
        chat.display_name = chat.display_name or old.display_name
        # O cliente escolhido pelo responsável (o que a assistente de IA pode citar) e a pausa da
        # resposta automática (conta da última, de qualquer das duas).
        chat.client_id = chat.client_id or old.client_id
        if old.auto_replied_at and (
            chat.auto_replied_at is None or old.auto_replied_at > chat.auto_replied_at
        ):
            chat.auto_replied_at = old.auto_replied_at
        # Bloqueada em qualquer das duas, continua bloqueada (e sem não lidas, como no bloqueio).
        if old.blocked_at and not chat.blocked_at:
            chat.blocked_at, chat.blocked_by_id = old.blocked_at, old.blocked_by_id
        if chat.blocked_at:
            await db.execute(delete(WhatsAppUnread).where(WhatsAppUnread.chat_id == chat.id))
        else:
            # As não lidas de cada pessoa nas duas se somam (as do LID saem com ela).
            moved = insert(WhatsAppUnread).from_select(
                ["user_id", "chat_id", "count"],
                select(WhatsAppUnread.user_id, literal(chat.id), WhatsAppUnread.count).where(
                    WhatsAppUnread.chat_id == old.id
                ),
            )
            await db.execute(
                moved.on_conflict_do_update(
                    index_elements=["user_id", "chat_id"],
                    set_={"count": WhatsAppUnread.count + moved.excluded.count},
                )
            )
        if old.last_message_at and (
            chat.last_message_at is None or old.last_message_at > chat.last_message_at
        ):
            chat.last_message_at = old.last_message_at
        await db.delete(old)
    await db.flush()


async def ingest(db: AsyncSession, events: Iterable[dict[str, Any]], media: Path) -> None:
    """Grava um lote de eventos da ponte (numa transação: a ponte só apaga depois do commit).
    `media`: a pasta dividida com a ponte (a foto da conversa)."""
    channels: dict[str, WhatsAppChannel | None] = {}
    chats: Chats = {}
    for event in events:
        key = str(event.get("channel"))
        if key not in channels:
            try:
                public_id = uuid.UUID(key)
            except ValueError:
                channels[key] = None
            else:
                channels[key] = await db.scalar(
                    select(WhatsAppChannel).where(WhatsAppChannel.public_id == public_id)
                )
        channel = channels[key]
        if channel is None:
            continue  # número que não existe mais no TicketFlow
        kind = event.get("type")
        if kind == "message" and event.get("id") and event.get("jid"):
            await _ingest_message(db, channel, event, chats)
        elif kind == "names":
            await _ingest_names(db, channel, event.get("names") or [], chats)
        elif kind == "avatar":
            await _ingest_avatar(db, channel, event, media)
        elif kind == "lids":
            await _ingest_lids(db, channel, event.get("lids") or [])
            chats.clear()
        elif kind == "status":
            await _ingest_status(db, channel, event)
        elif kind == "media":
            await _ingest_media(db, channel, event)
        elif kind == "revoke" and event.get("id"):
            await _ingest_revoke(db, channel, event)
        elif kind == "edit" and event.get("id"):
            await _ingest_edit(db, channel, event)
        elif kind == "reaction" and event.get("id"):
            await _ingest_reaction(db, channel, event)
        elif kind == "pin" and event.get("id"):
            await _ingest_pin(db, channel, event)
        elif kind == "connection" and event.get("state") in STATES:
            channel.state = event["state"]
            if channel.state == "connected":
                jobs.enqueue(db, "whatsapp.avatars", channel_id=channel.id)
            if event.get("phone"):
                channel.phone = str(event["phone"])
    await db.commit()
