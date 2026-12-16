"""O envio de mensagens do chat do WhatsApp (texto, arquivos, áudio, localização, contato, GIF,
encaminhar), apagar e editar para todos, as reações, fixar as mensagens, a biblioteca de GIFs do
número, os arquivos e as fotos das conversas e o reenvio pela fila de tarefas.
"""

import asyncio
import hashlib
import mimetypes
import re
import secrets
import shutil
import unicodedata
import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO

import structlog
from fastapi import HTTPException
from sqlalchemy import (
    func,
    or_,
    select,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement
from starlette.concurrency import run_in_threadpool

from chamados.modules.identity.deps import Auth
from chamados.modules.identity.models import User
from chamados.modules.jobs import service as jobs
from chamados.modules.whatsapp.bridge import Bridge, BridgeError
from chamados.modules.whatsapp.models import (
    WhatsAppChannel,
    WhatsAppChat,
    WhatsAppGif,
    WhatsAppMessage,
)
from chamados.modules.whatsapp.service import (
    CONTACT_REQUIRED,
    DISK_FULL,
    EMPTY,
    MAX_PINS,
    MAX_TEXT,
    TOO_LONG,
    Mentions,
    _channel_of,
    _count_unread,
    coordinates,
    forwardable,
    phone_of,
    pinned_query,
    poll_question,
    typed_contact,
)

log = structlog.get_logger(__name__)


NO_FILE = "Arquivo não encontrado."
MESSAGE_NOT_FOUND = "Mensagem não encontrada."
NO_TARGET = "Escolha para quem encaminhar."
NOT_FORWARDABLE = "O arquivo desta mensagem ainda não foi baixado; ela não pode ser encaminhada."
NOT_AUTHOR = "Só quem mandou a mensagem pode apagá-la."
NOT_RESENDER = "Só quem mandou a mensagem pode reenviá-la."
NOT_SENT = "A mensagem ainda não foi enviada ao WhatsApp."
TOO_OLD = "O WhatsApp só deixa apagar para todos até 2 dias depois do envio."
NOT_EDITABLE = "Só dá para editar o texto de uma mensagem que você mandou."
EDIT_TOO_OLD = "O WhatsApp só deixa editar até 15 minutos depois do envio."
INVALID_EMOJI = "Escolha um emoji para reagir."
GIF_NOT_FOUND = "GIF não encontrado."
VOICE_FAILED = "Não foi possível preparar o áudio gravado."

# Abaixo disto de espaço livre, nenhum arquivo entra (o mesmo limite da ponte, media.js): disco
# cheio derruba o PostgreSQL, e os chamados param junto.
MIN_FREE = 0.1


# Envio ------------------------------------------------------------------------------------------


def new_wa_id() -> str:
    """Id da mensagem no formato do WhatsApp Web, gerado antes do envio: a cópia que a ponte
    devolve tem o mesmo id e não entra duas vezes."""
    return "3EB0" + secrets.token_hex(10).upper()


def signed(text: str, name: str) -> str:
    """O nome de quem respondeu em negrito na primeira linha (o cliente vê um número só)."""
    return f"*{name}:*\n{text}"


# Começada com "\\", vai sem a assinatura e sem o "\\" (o `body` guarda como foi escrita): o robô
# de atendimento de outra empresa espera só o CPF, o e-mail ou o número da opção. Duas barras: com
# uma só começam comandos que vão como estão.
UNSIGNED = "\\\\"


def outgoing(text: str, name: str | None) -> str:
    """O texto como vai ao WhatsApp: com o nome de quem mandou em cima (`name`; sem ele, sem a
    assinatura) ou, começado com duas barras invertidas, só o que vem depois."""
    if text.startswith(UNSIGNED):
        return text.removeprefix(UNSIGNED).strip()
    return signed(text, name).rstrip() if name else text


# A prévia da mensagem respondida, para o cliente: o texto ou, sem ele, o tipo.
PREVIEW = {
    "image": "📷 Foto",
    "video": "🎥 Vídeo",
    "gif": "GIF",
    "audio": "🎵 Áudio",
    "voice": "🎤 Mensagem de voz",
    "document": "📄 Documento",
    "sticker": "Figurinha",
    "location": "📍 Localização",
    "contact": "👤 Contato",
    "poll": "📊 Enquete",
}


async def _quoted(db: AsyncSession, chat: WhatsAppChat, wa_id: str | None) -> dict[str, Any] | None:
    """A mensagem respondida como a ponte pede: a chave (no grupo, quem mandou) e a prévia."""
    if not wa_id:
        return None
    message = await db.scalar(
        select(WhatsAppMessage).where(
            WhatsAppMessage.chat_id == chat.id, WhatsAppMessage.wa_id == wa_id
        )
    )
    if message is None:
        return None
    return {
        "id": message.wa_id,
        "from_me": message.from_me,
        "participant": message.sender_jid if chat.is_group and not message.from_me else None,
        "text": poll_question(message.body)
        if message.kind == "poll"
        else message.body or message.file_name or PREVIEW.get(message.kind, ""),
    }


async def _reply_to(db: AsyncSession, chat: WhatsAppChat, message_id: int | None) -> str | None:
    """O id do WhatsApp da mensagem respondida, se for desta conversa (senão, vai sem a
    citação)."""
    replied = await db.get(WhatsAppMessage, message_id) if message_id else None
    return replied.wa_id if replied is not None and replied.chat_id == chat.id else None


async def _deliver(
    db: AsyncSession, bridge: Bridge, message: WhatsAppMessage, *, scheduled: bool = False
) -> None:
    """Manda à ponte; sem ela (ou com o número desconectado), a fila tenta de novo. `scheduled`:
    a mensagem foi criada bem antes de sair (o envio para todos os grupos, espaçado): a hora dela
    passa a ser a do envio (a ordem na conversa e os prazos de editar e de apagar contam dela)."""
    chat = await db.get(WhatsAppChat, message.chat_id)
    channel = await db.get(WhatsAppChannel, chat.channel_id) if chat else None
    if chat is None or channel is None:
        return
    text = message.body or ""
    # A encaminhada vai como estava, sem a assinatura.
    if not message.forwarded:
        author = message.author if channel.sign_messages else None
        text = outgoing(text, author.display_name if author is not None else None)
    quoted = await _quoted(db, chat, message.reply_to_wa_id)
    # Quem o texto marca com @ (a encaminhada vai sem as marcas).
    marked = (
        [str(m["jid"]) for m in (message.mentions or {}).values() if m.get("jid")]
        if not message.forwarded
        else []
    )
    # Sem transação aberta durante o envio: subir um arquivo grande leva mais que os 5 min de
    # transação parada que o PostgreSQL aceita, e a sessão cairia no meio.
    await db.commit()
    if message.kind == "location" and message.latitude is not None:
        await bridge.send_location(
            channel.public_id,
            chat.jid,
            message.wa_id,
            latitude=message.latitude,
            longitude=message.longitude or 0.0,
            name=message.body,
            quoted=quoted,
            forwarded=message.forwarded,
        )
    elif message.kind == "contact" and message.contact_phone:
        await bridge.send_contact(
            channel.public_id,
            chat.jid,
            message.wa_id,
            name=message.body or message.contact_phone,
            phone=message.contact_phone,
            quoted=quoted,
            forwarded=message.forwarded,
        )
    elif message.media_path:
        await bridge.send_media(
            channel.public_id,
            chat.jid,
            path=message.media_path,
            kind=message.kind,
            mime=message.mime_type,
            file_name=message.file_name,
            # O áudio não leva legenda: vai sem a assinatura.
            caption=None if message.kind in ("audio", "voice") else (text or None),
            wa_id=message.wa_id,
            quoted=quoted,
            forwarded=message.forwarded,
            mentions=marked or None,
        )
    else:
        await bridge.send_text(
            channel.public_id,
            chat.jid,
            text,
            message.wa_id,
            quoted=quoted,
            forwarded=message.forwarded,
            mentions=marked or None,
        )
    # Só a pendente: o "entregue" pode já ter chegado pelo worker enquanto a ponte respondia, e o
    # objeto na memória ainda diz "pending" (sobrescrever voltaria o tick).
    await db.execute(
        update(WhatsAppMessage)
        .where(WhatsAppMessage.id == message.id, WhatsAppMessage.status == "pending")
        .values(status="sent")
    )
    if scheduled:
        now = datetime.now(UTC)
        await db.execute(
            update(WhatsAppMessage).where(WhatsAppMessage.id == message.id).values(sent_at=now)
        )
        await db.execute(
            update(WhatsAppChat)
            .where(
                WhatsAppChat.id == chat.id,
                WhatsAppChat.last_message_at.is_(None) | (WhatsAppChat.last_message_at < now),
            )
            .values(last_message_at=now)
        )
    # O que o banco tem agora: "sent", ou o "entregue" que chegou durante o envio (a tela mostra).
    await db.refresh(message, ["status", "sent_at"])


async def send_text(
    db: AsyncSession,
    bridge: Bridge,
    auth: Auth,
    chat: WhatsAppChat,
    text: str,
    reply_to: int | None = None,
    wa_id: str | None = None,
    mentions: Mentions | None = None,
) -> WhatsAppMessage:
    """`reply_to`: a mensagem respondida (o id no TicketFlow), se for desta conversa. `mentions`:
    quem o texto marca com @ (`service.mark_mentions`). `wa_id`:
    o id já escolhido (o do `request_id` do MCP); se a mensagem já existe, volta ela, sem mandar
    de novo ao cliente (a que ficou `pending`, porque o processo caiu antes da ponte, vai para a
    fila; a tarefa não faz nada com a que já saiu)."""
    text = text.strip()
    if not outgoing(text, None):
        raise HTTPException(422, EMPTY)
    if len(text) > MAX_TEXT:
        raise HTTPException(422, TOO_LONG)
    if wa_id is not None:
        sent = await db.scalar(
            select(WhatsAppMessage).where(
                WhatsAppMessage.chat_id == chat.id, WhatsAppMessage.wa_id == wa_id
            )
        )
        if sent is not None:
            if sent.status == "pending":
                _queue_send(db, sent)
                await db.commit()
            return sent
    now = datetime.now(UTC)
    message = WhatsAppMessage(
        chat_id=chat.id,
        wa_id=wa_id or new_wa_id(),
        from_me=True,
        author_id=auth.user.id,
        kind="text",
        body=text,
        reply_to_wa_id=await _reply_to(db, chat, reply_to),
        mentions=mentions,
        status="pending",
        sent_at=now,
    )
    return await _send_now(db, bridge, chat, message)


def _queue_send(
    db: AsyncSession, message: WhatsAppMessage, run_after: datetime | None = None
) -> None:
    """Põe o envio na fila (whatsapp.send). Os da mesma conversa saem um por vez, na ordem em
    que entraram (`group_key`): as fotos em sequência chegam na ordem, com a legenda na primeira.
    `run_after`: só a partir daí (o envio para todos os grupos, espaçado); a hora da mensagem
    passa a ser a do envio (`scheduled`, _deliver)."""
    key = f"whatsapp.chat:{message.chat_id}"
    if run_after is None:
        jobs.enqueue(db, "whatsapp.send", group_key=key, message_id=message.id)
    else:
        jobs.enqueue_at(
            db, run_after, "whatsapp.send", group_key=key, message_id=message.id, scheduled=True
        )


async def _send_now(
    db: AsyncSession, bridge: Bridge, chat: WhatsAppChat, message: WhatsAppMessage
) -> WhatsAppMessage:
    """Grava e manda já; sem a ponte, a fila tenta de novo."""
    db.add(message)
    chat.last_message_at = message.sent_at
    await _count_unread(db, chat, message.author_id)
    await db.commit()
    await db.refresh(message, ["author"])
    try:
        await _deliver(db, bridge, message)
    except BridgeError as e:
        log.warning("whatsapp_envio_para_a_fila", message_id=message.id, erro=str(e))
        _queue_send(db, message)
    await db.commit()
    return message


async def send_location(
    db: AsyncSession,
    bridge: Bridge,
    auth: Auth,
    chat: WhatsAppChat,
    latitude: str,
    longitude: str,
) -> WhatsAppMessage:
    """A localização atual de quem envia (o navegador dá as coordenadas)."""
    lat, lng = coordinates(latitude, longitude)
    message = WhatsAppMessage(
        chat_id=chat.id,
        wa_id=new_wa_id(),
        from_me=True,
        author_id=auth.user.id,
        kind="location",
        latitude=lat,
        longitude=lng,
        status="pending",
        sent_at=datetime.now(UTC),
    )
    return await _send_now(db, bridge, chat, message)


async def send_contact(
    db: AsyncSession,
    bridge: Bridge,
    auth: Auth,
    chat: WhatsAppChat,
    *,
    contact_id: uuid.UUID | None = None,
    name: str = "",
    phone: str = "",
) -> WhatsAppMessage:
    """Um contato: um dos do número (`contact_id`, a conversa individual) ou o digitado (o nome e o
    telefone)."""
    if contact_id is not None:
        known = await db.scalar(
            select(WhatsAppChat).where(
                WhatsAppChat.public_id == contact_id,
                WhatsAppChat.channel_id == chat.channel_id,
                WhatsAppChat.blocked_at.is_(None),
            )
        )
        digits = phone_of(known) if known else None
        if known is None or digits is None:
            raise HTTPException(422, CONTACT_REQUIRED)
        name, phone = known.display_name or known.name or f"+{digits}", digits
    else:
        name, phone = typed_contact(name, phone)
    message = WhatsAppMessage(
        chat_id=chat.id,
        wa_id=new_wa_id(),
        from_me=True,
        author_id=auth.user.id,
        kind="contact",
        body=name,
        contact_phone=phone,
        status="pending",
        sent_at=datetime.now(UTC),
    )
    return await _send_now(db, bridge, chat, message)


def kind_for(mime: str | None) -> str:
    """O tipo da mensagem pelo tipo do arquivo; o resto vai como documento."""
    family = (mime or "").split("/", 1)[0]
    return {"image": "image", "video": "video", "audio": "audio"}.get(family, "document")


def disk_ok(path: Path) -> bool:
    path.mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(path)
    return usage.total > 0 and usage.free / usage.total >= MIN_FREE


@dataclass
class Upload:
    """Um arquivo escolhido na tela: o nome, o tipo que o navegador informou e o conteúdo."""

    name: str
    content_type: str | None
    file: BinaryIO


def _copy(source: BinaryIO, target: Path) -> int:
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as out:
        shutil.copyfileobj(source, out, 1024 * 1024)
    return target.stat().st_size


async def send_files(
    db: AsyncSession,
    media: Path,
    auth: Auth,
    chat: WhatsAppChat,
    uploads: Sequence[Upload],
    caption: str,
    reply_to: int | None = None,
    mentions: Mentions | None = None,
) -> list[WhatsAppMessage]:
    """Guarda os arquivos na pasta media e os põe na fila de envio, um por mensagem (a legenda,
    quem ela marca com @ e a resposta vão no primeiro). Sem limite de tamanho além do do
    WhatsApp: só a reserva de disco."""
    caption = caption.strip()
    if len(caption) > MAX_TEXT:
        raise HTTPException(422, TOO_LONG)
    if not disk_ok(media):
        raise HTTPException(507, DISK_FULL)
    reply_wa_id = await _reply_to(db, chat, reply_to)
    now = datetime.now(UTC)
    messages = []
    for i, upload in enumerate(uploads):
        name = Path(upload.name or "arquivo").name[:200] or "arquivo"
        mime = upload.content_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
        relative = Path("out") / str(chat.public_id) / f"{uuid.uuid4().hex}-{name}"
        size = await run_in_threadpool(_copy, upload.file, media / relative)
        message = WhatsAppMessage(
            chat_id=chat.id,
            wa_id=new_wa_id(),
            from_me=True,
            author_id=auth.user.id,
            kind=kind_for(mime),
            body=caption if i == 0 and caption else None,
            mentions=mentions if i == 0 and caption else None,
            reply_to_wa_id=reply_wa_id if i == 0 else None,
            file_name=name,
            media_path=str(relative),
            mime_type=mime,
            file_size=size,
            status="pending",
            sent_at=now,
        )
        db.add(message)
        messages.append(message)
    chat.last_message_at = now
    await _count_unread(db, chat, auth.user.id, len(messages))
    await db.flush()
    # Subir um arquivo grande ao WhatsApp leva minutos: vai sempre pela fila do worker.
    for message in messages:
        _queue_send(db, message)
    await db.commit()
    return messages


# A mensagem de voz do WhatsApp é OGG com Opus: outro formato (o WebM que o Chrome grava) pode não
# tocar no celular de quem recebe, no iPhone principalmente.
VOICE_MIME = "audio/ogg; codecs=opus"
VOICE_TIMEOUT = 120  # s


async def to_voice(source: Path, target: Path) -> bool:
    """Converte a gravação do navegador para OGG/Opus com o ffmpeg: mono, 32 kbit/s, como as
    mensagens de voz do celular."""
    try:
        process = await asyncio.create_subprocess_exec(
            *("ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(source), "-vn"),
            *("-map_metadata", "-1", "-ac", "1", "-c:a", "libopus", "-b:a", "32k"),
            *("-application", "voip", "-f", "ogg", str(target)),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:  # sem o ffmpeg instalado
        log.error("whatsapp.voice_failed", error=str(exc))
        return False
    try:
        _, stderr = await asyncio.wait_for(process.communicate(), VOICE_TIMEOUT)
    except TimeoutError:
        process.kill()
        await process.wait()
        log.error("whatsapp.voice_failed", error="timeout")
        return False
    if process.returncode:
        log.error("whatsapp.voice_failed", error=stderr.decode(errors="replace")[-500:])
        return False
    return True


async def send_voice(
    db: AsyncSession,
    media: Path,
    auth: Auth,
    chat: WhatsAppChat,
    upload: Upload,
    reply_to: int | None = None,
) -> WhatsAppMessage:
    """O áudio gravado na tela: vai como mensagem de voz (o microfone no WhatsApp), convertido para
    OGG/Opus, pela fila como os arquivos."""
    if not disk_ok(media):
        raise HTTPException(507, DISK_FULL)
    reply_wa_id = await _reply_to(db, chat, reply_to)
    relative = Path("out") / str(chat.public_id) / f"{uuid.uuid4().hex}.ogg"
    target = media / relative
    recorded = target.with_suffix(".part")
    await run_in_threadpool(_copy, upload.file, recorded)
    try:
        converted = await to_voice(recorded, target)
    finally:
        recorded.unlink(missing_ok=True)
    if not converted:
        target.unlink(missing_ok=True)
        raise HTTPException(422, VOICE_FAILED)
    now = datetime.now(UTC)
    message = WhatsAppMessage(
        chat_id=chat.id,
        wa_id=new_wa_id(),
        from_me=True,
        author_id=auth.user.id,
        kind="voice",
        reply_to_wa_id=reply_wa_id,
        media_path=str(relative),
        mime_type=VOICE_MIME,
        file_size=target.stat().st_size,
        status="pending",
        sent_at=now,
    )
    db.add(message)
    chat.last_message_at = now
    await _count_unread(db, chat, auth.user.id)
    await db.flush()
    _queue_send(db, message)
    await db.commit()
    return message


async def forward(
    db: AsyncSession,
    auth: Auth,
    chat: WhatsAppChat,
    message_id: int,
    targets: Sequence[uuid.UUID],
) -> int:
    """Encaminha a mensagem de `chat` (o texto ou o arquivo, com a legenda) para as conversas
    escolhidas do mesmo número, marcada como encaminhada e sem a assinatura. O arquivo não é
    copiado: a nova mensagem aponta para o mesmo (os da pasta media nunca saem). Vai pela fila,
    como os arquivos. Devolve para quantas conversas foi."""
    message = await db.get(WhatsAppMessage, message_id)
    if message is None or message.chat_id != chat.id:
        raise HTTPException(404, MESSAGE_NOT_FOUND)
    if not forwardable(message):
        raise HTTPException(422, NOT_FORWARDABLE)
    ids = list(dict.fromkeys(targets))
    chats = (
        await db.scalars(
            select(WhatsAppChat).where(
                WhatsAppChat.channel_id == chat.channel_id,
                WhatsAppChat.public_id.in_(ids),
                WhatsAppChat.blocked_at.is_(None),
            )
        )
    ).all()
    if not chats:
        raise HTTPException(422, NO_TARGET)
    now = datetime.now(UTC)
    copies = []
    for target in chats:
        copy = WhatsAppMessage(
            chat_id=target.id,
            wa_id=new_wa_id(),
            from_me=True,
            author_id=auth.user.id,
            # Pelo tipo do arquivo: a figurinha vai como foto e a mensagem de voz, como áudio; o
            # GIF continua GIF (o MP4 dele iria como vídeo).
            kind=(
                kind_for(message.mime_type)
                if message.media_path and message.kind != "gif"
                else message.kind
            ),
            body=message.body,
            file_name=message.file_name,
            media_path=message.media_path,
            mime_type=message.mime_type,
            file_size=message.file_size,
            latitude=message.latitude,
            longitude=message.longitude,
            contact_phone=message.contact_phone,
            forwarded=True,
            status="pending",
            sent_at=now,
        )
        db.add(copy)
        copies.append(copy)
        target.last_message_at = now
        await _count_unread(db, target, auth.user.id)
    await db.flush()
    for copy in copies:
        _queue_send(db, copy)
    await db.commit()
    return len(chats)


# Reenviar ---------------------------------------------------------------------------------------


def can_resend(message: WhatsAppMessage, user_id: int) -> bool:
    """A que a fila desistiu de enviar (`failed`, give_up_send), só para quem a mandou."""
    return (
        message.from_me
        and message.author_id == user_id
        and message.deleted_at is None
        and message.status == "failed"
    )


async def resend_message(
    db: AsyncSession, bridge: Bridge, auth: Auth, chat: WhatsAppChat, message_id: int
) -> None:
    """Manda de novo a mensagem que não foi enviada, com o mesmo id do WhatsApp (se a primeira
    tentativa chegou a sair, o cliente não a recebe duas vezes). Ela passa para o fim da conversa,
    com a hora de agora: é quando o cliente a recebe, e os prazos de editar e de apagar contam
    dela. Sem a ponte, vai para a fila, como um envio novo."""
    message = await db.get(WhatsAppMessage, message_id)
    if message is None or message.chat_id != chat.id or message.deleted_at is not None:
        raise HTTPException(404, MESSAGE_NOT_FOUND)
    if not message.from_me or message.author_id != auth.user.id:
        raise HTTPException(403, NOT_RESENDER)
    now = datetime.now(UTC)
    # Só a que continua `failed`: dois cliques (ou duas abas) não mandam duas vezes.
    result = await db.execute(
        update(WhatsAppMessage)
        .where(WhatsAppMessage.id == message.id, WhatsAppMessage.status == "failed")
        .values(status="pending", sent_at=now)
    )
    if not result.rowcount:  # type: ignore[attr-defined]
        return
    if chat.last_message_at is None or chat.last_message_at < now:
        chat.last_message_at = now
    await db.commit()
    await db.refresh(message, ["status", "sent_at", "author"])
    try:
        await _deliver(db, bridge, message)
    except BridgeError as e:
        log.warning("whatsapp_envio_para_a_fila", message_id=message.id, erro=str(e))
        _queue_send(db, message)
    await db.commit()


# Apagar para todos -------------------------------------------------------------------------------

# O WhatsApp aceita apagar para todos por uns 2 dias e meio depois do envio; com folga.
REVOKE_WINDOW = timedelta(days=2)
SENT = ("sent", "delivered", "read")


def can_delete(message: WhatsAppMessage, user_id: int, now: datetime | None = None) -> bool:
    """Só quem mandou pelo TicketFlow (a do celular e a de outra pessoa, não), já enviada e no
    prazo do WhatsApp."""
    return (
        message.from_me
        and message.author_id == user_id
        and message.deleted_at is None
        and message.status in SENT
        and (now or datetime.now(UTC)) - message.sent_at <= REVOKE_WINDOW
    )


def _erase(message: WhatsAppMessage) -> None:
    """O texto e o arquivo saem da mensagem; fica o aviso. O arquivo continua na pasta media (os
    de lá nunca saem: uma encaminhada pode apontar para ele), só sem a mensagem que o mostra."""
    message.deleted_at = datetime.now(UTC)
    message.kind = "text"
    message.body = message.file_name = message.media_path = message.mime_type = None
    message.file_size = message.latitude = message.longitude = message.contact_phone = None
    message.reactions = None
    _clear_pin(message)


async def delete_message(
    db: AsyncSession, bridge: Bridge, auth: Auth, chat: WhatsAppChat, message_id: int
) -> None:
    """Apaga para todos (some também do WhatsApp do cliente) uma mensagem que a pessoa mandou."""
    message = await db.get(WhatsAppMessage, message_id)
    if message is None or message.chat_id != chat.id:
        raise HTTPException(404, MESSAGE_NOT_FOUND)
    if message.deleted_at is not None:
        return
    if not message.from_me or message.author_id != auth.user.id:
        raise HTTPException(403, NOT_AUTHOR)
    if message.status not in SENT:
        raise HTTPException(422, NOT_SENT)
    if datetime.now(UTC) - message.sent_at > REVOKE_WINDOW:
        raise HTTPException(422, TOO_OLD)
    channel = await _channel_of(db, chat)
    await bridge.revoke(channel.public_id, chat.jid, message.wa_id)
    _erase(message)
    await db.commit()


# Editar ----------------------------------------------------------------------------------------

# O WhatsApp aceita editar até 15 minutos depois do envio, e só o texto.
EDIT_WINDOW = timedelta(minutes=15)


def can_edit(message: WhatsAppMessage, user_id: int, now: datetime | None = None) -> bool:
    """Só o texto que a pessoa mandou pelo TicketFlow, já enviado e no prazo do WhatsApp."""
    return (
        message.from_me
        and message.author_id == user_id
        and message.kind == "text"
        and message.deleted_at is None
        and message.status in SENT
        and (now or datetime.now(UTC)) - message.sent_at <= EDIT_WINDOW
    )


async def edit_message(
    db: AsyncSession,
    bridge: Bridge,
    auth: Auth,
    chat: WhatsAppChat,
    message_id: int,
    text: str,
) -> WhatsAppMessage:
    """Edita o texto de uma mensagem que a pessoa mandou (muda também no WhatsApp do cliente, com
    a assinatura de novo)."""
    message = await db.get(WhatsAppMessage, message_id)
    if message is None or message.chat_id != chat.id or message.deleted_at is not None:
        raise HTTPException(404, MESSAGE_NOT_FOUND)
    if not message.from_me or message.author_id != auth.user.id or message.kind != "text":
        raise HTTPException(403, NOT_EDITABLE)
    text = text.strip()
    if not outgoing(text, None):
        raise HTTPException(422, EMPTY)
    if len(text) > MAX_TEXT:
        raise HTTPException(422, TOO_LONG)
    if message.status not in SENT:
        raise HTTPException(422, NOT_SENT)
    if datetime.now(UTC) - message.sent_at > EDIT_WINDOW:
        raise HTTPException(422, EDIT_TOO_OLD)
    if text == message.body:
        return message
    channel = await _channel_of(db, chat)
    sent = outgoing(text, auth.user.display_name if channel.sign_messages else None)
    await bridge.edit(channel.public_id, chat.jid, message.wa_id, sent)
    message.body = text
    message.edited_at = datetime.now(UTC)
    await db.commit()
    return message


# Reações ----------------------------------------------------------------------------------------

# A reação do número (WhatsAppMessage.reactions): "me:<id>" de quem reagiu pelo TicketFlow, "me"
# pelo celular. O número tem uma só, como no WhatsApp: a de outra pessoa da equipe a substitui.
OWN = "me"


def is_own(reactor: str) -> bool:
    return reactor == OWN or reactor.startswith(OWN + ":")


def own_reaction(message: WhatsAppMessage) -> str | None:
    """O emoji com que o número reagiu à mensagem (para o menu marcar)."""
    return next((e for r, e in (message.reactions or {}).items() if is_own(r)), None)


async def reaction_authors(db: AsyncSession, messages: Sequence[WhatsAppMessage]) -> dict[int, str]:
    """Os nomes de quem reagiu ou fixou pelo TicketFlow (o "me:<id>") nas mensagens da tela."""
    ids = {
        int(r[len(OWN) + 1 :])
        for m in messages
        for r in [*(m.reactions or {}), *([m.pinned_by] if m.pinned_by else [])]
        if r.startswith(OWN + ":") and r[len(OWN) + 1 :].isdigit()
    }
    if not ids:
        return {}
    rows = await db.execute(select(User.id, User.display_name).where(User.id.in_(ids)))
    return {user_id: name for user_id, name in rows}


def can_react(message: WhatsAppMessage) -> bool:
    """A que já está no WhatsApp: não apagada e, a nossa, já enviada."""
    return message.deleted_at is None and (not message.from_me or message.status in SENT)


def set_reaction(message: WhatsAppMessage, reactor: str, emoji: str) -> None:
    """Grava a reação de `reactor` (o emoji vazio a tira). A do número substitui a dele que
    houver; a mesma de novo (a nossa, que volta pelo celular) fica com quem reagiu."""
    if is_own(reactor) and emoji and emoji == own_reaction(message):
        return
    same = is_own if is_own(reactor) else reactor.__eq__
    reactions = {r: e for r, e in (message.reactions or {}).items() if not same(r)}
    if emoji:
        reactions[reactor] = emoji
    if reactions != (message.reactions or {}):
        message.reactions = reactions or None
        message.reacted_at = datetime.now(UTC)


# As partes de um emoji além da base: o tom de pele (Sk), o FE0F e o 20E3 da tecla (Mn, Me) e o ZWJ
# que junta 👨‍💻 (Cf).
EMOJI_PARTS = {"Sk", "Mn", "Me", "Cf"}
EMOJI_STYLE = "\ufe0f"  # o FE0F: mostrar como emoji o caractere de antes


def _valid_emoji(emoji: str) -> bool:
    """Um emoji (com os modificadores, como 👍🏽, 👨‍💻 e 🇧🇷), não um texto qualquer. A base é um
    símbolo (So) ou vem com o FE0F, como ‼️, ℹ️ e o 1 da tecla 1️⃣ (o "1" sozinho não vale)."""
    if not 0 < len(emoji) <= 16:
        return False
    bases = 0
    for i, c in enumerate(emoji):
        if unicodedata.category(c) in EMOJI_PARTS:
            continue
        if unicodedata.category(c) != "So" and emoji[i + 1 : i + 2] != EMOJI_STYLE:
            return False
        bases += 1
    return bases > 0


async def react_message(
    db: AsyncSession, bridge: Bridge, auth: Auth, chat: WhatsAppChat, message_id: int, emoji: str
) -> None:
    """Reage à mensagem em nome do número (o cliente vê a reação do número); o mesmo emoji de novo
    tira a reação."""
    message = await db.get(WhatsAppMessage, message_id)
    if message is None or message.chat_id != chat.id or message.deleted_at is not None:
        raise HTTPException(404, MESSAGE_NOT_FOUND)
    emoji = emoji.strip()
    if not _valid_emoji(emoji):
        raise HTTPException(422, INVALID_EMOJI)
    if not can_react(message):
        raise HTTPException(422, NOT_SENT)
    if emoji == own_reaction(message):
        emoji = ""
    channel = await _channel_of(db, chat)
    await bridge.react(channel.public_id, chat.jid, _target(chat, message), emoji, new_wa_id())
    set_reaction(message, f"{OWN}:{auth.user.id}", emoji)
    await db.commit()


def _target(chat: WhatsAppChat, message: WhatsAppMessage) -> dict[str, Any]:
    """A mensagem para a ponte reagir ou fixar: o id, se é nossa e, no grupo, quem a escreveu."""
    return {
        "id": message.wa_id,
        "from_me": message.from_me,
        "participant": message.sender_jid if chat.is_group and not message.from_me else None,
    }


# Fixar ------------------------------------------------------------------------------------------


def can_pin(message: WhatsAppMessage) -> bool:
    """Como reagir: a que já está no WhatsApp (não apagada e, a nossa, já enviada)."""
    return can_react(message)


def pinned(message: WhatsAppMessage) -> bool:
    """Fixada agora (a do prazo vencido já não está)."""
    return message.pinned_until is not None and message.pinned_until > datetime.now(UTC)


def _clear_pin(message: WhatsAppMessage, at: datetime | None = None) -> None:
    """Desafixa. `at`: quando (fica em `pinned_at`: o aviso de antes, do histórico, não vale)."""
    message.pinned_at = at
    message.pinned_until = message.pinned_by = None


async def set_pin(
    db: AsyncSession, message: WhatsAppMessage, by: str, seconds: int, at: datetime
) -> None:
    """Fixa a mensagem por `seconds` desde `at` (0: desafixa), por `by` (como nas reações: o jid
    do contato, "me:<id>" pelo TicketFlow, "me" pelo celular). Com MAX_PINS fixadas na conversa,
    a fixada há mais tempo sai, como no WhatsApp."""
    if not seconds:
        _clear_pin(message, at)
        return
    message.pinned_at = at
    message.pinned_until = at + timedelta(seconds=seconds)
    message.pinned_by = by
    others = await db.scalars(
        pinned_query(WhatsAppMessage, message.chat_id).where(WhatsAppMessage.id != message.id)
    )
    for old in list(others)[MAX_PINS - 1 :]:
        _clear_pin(old, at)


async def pin_message(
    db: AsyncSession, bridge: Bridge, auth: Auth, chat: WhatsAppChat, message_id: int, seconds: int
) -> None:
    """Fixa a mensagem no topo da conversa por `seconds` (0: desafixa), em nome do número: o
    contato (e todos do grupo) também a veem fixada."""
    message = await db.get(WhatsAppMessage, message_id)
    if message is None or message.chat_id != chat.id or message.deleted_at is not None:
        raise HTTPException(404, MESSAGE_NOT_FOUND)
    if not can_pin(message):
        raise HTTPException(422, NOT_SENT)
    channel = await _channel_of(db, chat)
    await bridge.pin(channel.public_id, chat.jid, _target(chat, message), seconds, new_wa_id())
    await set_pin(db, message, f"{OWN}:{auth.user.id}", seconds, datetime.now(UTC))
    await db.commit()


# GIFs: a biblioteca do número ---------------------------------------------------------------------

GIF_MIME = "video/mp4"  # o WhatsApp manda o GIF como vídeo MP4 que toca em loop


def can_save_gif(message: WhatsAppMessage) -> bool:
    """O GIF com o arquivo baixado entra na biblioteca (o menu da mensagem)."""
    return message.kind == "gif" and bool(message.media_path) and message.deleted_at is None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


async def save_gif(
    db: AsyncSession, media: Path, auth: Auth, chat: WhatsAppChat, message_id: int
) -> WhatsAppGif:
    """Salva o GIF da mensagem na biblioteca do número: uma cópia do arquivo, que fica mesmo se a
    mensagem for apagada. O que já está lá só vai para o topo."""
    message = await db.get(WhatsAppMessage, message_id)
    if message is None or message.chat_id != chat.id or not can_save_gif(message):
        raise HTTPException(404, MESSAGE_NOT_FOUND)
    source = media_file(media, message)
    sha = await run_in_threadpool(_sha256, source)
    now = datetime.now(UTC)
    gif = await db.scalar(
        select(WhatsAppGif).where(
            WhatsAppGif.channel_id == chat.channel_id, WhatsAppGif.sha256 == sha
        )
    )
    if gif is None:
        if not disk_ok(media):
            raise HTTPException(507, DISK_FULL)
        channel = await _channel_of(db, chat)
        relative = Path("gifs") / str(channel.public_id) / f"{sha}.mp4"
        target = media / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        await run_in_threadpool(shutil.copyfile, source, target)
        gif = WhatsAppGif(
            channel_id=chat.channel_id,
            sha256=sha,
            media_path=str(relative),
            file_size=target.stat().st_size,
        )
        db.add(gif)
    gif.saved_by_id = auth.user.id
    gif.saved_at = now
    await db.commit()
    return gif


async def channel_gifs(db: AsyncSession, channel_id: int) -> Sequence[WhatsAppGif]:
    """A biblioteca do número, os salvos por último primeiro."""
    return (
        await db.scalars(
            select(WhatsAppGif)
            .where(WhatsAppGif.channel_id == channel_id)
            .order_by(WhatsAppGif.saved_at.desc(), WhatsAppGif.id.desc())
        )
    ).all()


async def _gif(db: AsyncSession, chat: WhatsAppChat, gif_id: int) -> WhatsAppGif:
    gif = await db.get(WhatsAppGif, gif_id)
    if gif is None or gif.channel_id != chat.channel_id:
        raise HTTPException(404, GIF_NOT_FOUND)
    return gif


async def gif_file(db: AsyncSession, media: Path, chat: WhatsAppChat, gif_id: int) -> Path:
    """O arquivo de um GIF da biblioteca do número da conversa."""
    return inside_media(media, (await _gif(db, chat, gif_id)).media_path)


async def remove_gif(db: AsyncSession, media: Path, chat: WhatsAppChat, gif_id: int) -> None:
    """Tira o GIF da biblioteca e apaga a cópia (as mensagens enviadas com ele têm a delas)."""
    gif = await _gif(db, chat, gif_id)
    path = gif.media_path
    await db.delete(gif)
    await db.commit()
    (media / path).unlink(missing_ok=True)


async def send_gif(
    db: AsyncSession,
    media: Path,
    auth: Auth,
    chat: WhatsAppChat,
    gif_id: int,
    reply_to: int | None = None,
) -> WhatsAppMessage:
    """Envia um GIF da biblioteca, como GIF (o vídeo que toca em loop), pela fila como os arquivos.
    A mensagem leva uma cópia do arquivo: tirar o GIF da biblioteca não a deixa sem ele."""
    source = await gif_file(db, media, chat, gif_id)
    if not disk_ok(media):
        raise HTTPException(507, DISK_FULL)
    reply_wa_id = await _reply_to(db, chat, reply_to)
    relative = Path("out") / str(chat.public_id) / f"{uuid.uuid4().hex}.mp4"
    target = media / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    await run_in_threadpool(shutil.copyfile, source, target)
    now = datetime.now(UTC)
    message = WhatsAppMessage(
        chat_id=chat.id,
        wa_id=new_wa_id(),
        from_me=True,
        author_id=auth.user.id,
        kind="gif",
        reply_to_wa_id=reply_wa_id,
        media_path=str(relative),
        mime_type=GIF_MIME,
        file_size=target.stat().st_size,
        status="pending",
        sent_at=now,
    )
    db.add(message)
    chat.last_message_at = now
    await _count_unread(db, chat, auth.user.id)
    await db.flush()
    _queue_send(db, message)
    await db.commit()
    return message


# Os tipos que o navegador mostra na própria tela (o PDF, no leitor dele, numa aba nova); o resto
# só baixa (um HTML ou SVG mandado pelo cliente nunca abre dentro do TicketFlow).
INLINE = {
    "application/pdf",
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/gif",
    "video/mp4",
    "video/webm",
    "audio/ogg",
    "audio/mpeg",
    "audio/mp4",
    "audio/aac",
    "audio/webm",
    "audio/wav",
}


def inline_mime(mime: str | None) -> str | None:
    base = (mime or "").split(";", 1)[0].strip().lower()
    return base if base in INLINE else None


def download_name(file_name: str | None, path: Path, mime: str | None) -> str:
    """O nome do arquivo ao baixar: o da mensagem (a foto não tem: o do arquivo salvo, sem
    extensão), com a extensão do tipo quando falta."""
    name = file_name or path.name
    base = (mime or "").split(";", 1)[0].strip().lower()
    # Nome com extensão (mesmo uma que o Python não conhece, como .ofx) e o tipo genérico (que
    # daria .bin) ficam como estão.
    if HAS_EXTENSION.search(name) or base in ("", "application/octet-stream"):
        return name
    # O áudio do WhatsApp (ogg) sairia .oga, que o computador não reconhece.
    return name + (".ogg" if base == "audio/ogg" else mimetypes.guess_extension(base) or "")


HAS_EXTENSION = re.compile(r"\.[A-Za-z0-9]{1,8}$")


# A galeria do painel: as fotos e os vídeos, os documentos e as mensagens com link da conversa,
# os mais recentes primeiro (só os arquivos baixados, sem as apagadas).
GALLERY = 120
MEDIA_KINDS = ("image", "video", "gif")


def _media(chat: WhatsAppChat, kinds: Collection[str]) -> list[ColumnElement[bool]]:
    return [
        WhatsAppMessage.chat_id == chat.id,
        WhatsAppMessage.kind.in_(kinds),
        WhatsAppMessage.media_path.is_not(None),
        WhatsAppMessage.deleted_at.is_(None),
    ]


async def media_messages(
    db: AsyncSession, chat: WhatsAppChat, kinds: Collection[str], limit: int = GALLERY
) -> Sequence[WhatsAppMessage]:
    return (
        await db.scalars(
            select(WhatsAppMessage)
            .where(*_media(chat, kinds))
            .order_by(WhatsAppMessage.sent_at.desc(), WhatsAppMessage.id.desc())
            .limit(limit)
        )
    ).all()


async def media_count(db: AsyncSession, chat: WhatsAppChat, kinds: Collection[str]) -> int:
    """Quantos arquivos destes tipos a galeria tem (o número do painel)."""
    return await db.scalar(select(func.count()).where(*_media(chat, kinds))) or 0


async def messages_with_links(
    db: AsyncSession, chat: WhatsAppChat, limit: int = GALLERY
) -> Sequence[WhatsAppMessage]:
    """As mensagens que parecem ter um endereço (http ou www.): quem tira os links do texto é a
    tela (web/whatsapp_text.links), com a mesma regra que os mostra como link."""
    return (
        await db.scalars(
            select(WhatsAppMessage)
            .where(
                WhatsAppMessage.chat_id == chat.id,
                WhatsAppMessage.deleted_at.is_(None),
                or_(WhatsAppMessage.body.ilike("%http%"), WhatsAppMessage.body.ilike("%www.%")),
            )
            .order_by(WhatsAppMessage.sent_at.desc(), WhatsAppMessage.id.desc())
            .limit(limit)
        )
    ).all()


async def chat_media(
    db: AsyncSession, media: Path, chat: WhatsAppChat, message_id: int
) -> tuple[WhatsAppMessage, Path]:
    """O arquivo de uma mensagem desta conversa (a conversa já passou pelo acesso)."""
    message = await db.get(WhatsAppMessage, message_id)
    if message is None or message.chat_id != chat.id:
        raise HTTPException(404, NO_FILE)
    return message, media_file(media, message)


def media_file(media: Path, message: WhatsAppMessage) -> Path:
    """O arquivo de uma mensagem, só dentro da pasta media."""
    return inside_media(media, message.media_path)


def inside_media(media: Path, relative: str | None) -> Path:
    """Um arquivo da pasta media (de uma mensagem ou a foto da conversa), só dentro dela."""
    if not relative:
        raise HTTPException(404, NO_FILE)
    root = media.resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(404, NO_FILE)
    return path


def _saved_original(media: Path, avatar_path: str, preview: Path) -> Path | None:
    """A original já baixada e mais nova que a miniatura, se houver (um stat de cada, no disco)."""
    try:
        full = inside_media(media, avatar_path.removesuffix(".jpg") + ".full.jpg")
    except HTTPException:
        return None
    return full if full.stat().st_mtime >= preview.stat().st_mtime else None


async def avatar_original(
    db: AsyncSession, bridge: Bridge, media: Path, chat: WhatsAppChat, preview: Path
) -> Path | None:
    """A foto do contato ou do grupo em tamanho original, para ver com zoom (a da lista, `preview`,
    é a miniatura do WhatsApp). A ponte a baixa na primeira vez e ela fica ao lado da miniatura
    (`….full.jpg`), valendo enquanto a miniatura não muda (a ponte a baixa de novo de tempos em
    tempos: se for depois da original, a original é buscada outra vez). None: a ponte não deu
    (fora do ar, sem foto): fica a miniatura."""
    full = _saved_original(media, chat.avatar_path or "", preview)
    if full is not None:
        return full
    channel = await db.get(WhatsAppChannel, chat.channel_id)
    if channel is None:
        return None
    try:
        found = await bridge.avatar_full(channel.public_id, chat.jid)
        return inside_media(media, found) if found else None
    except (BridgeError, HTTPException):
        return None


# A foto de cada conversa é olhada de novo depois disto (a ponte também olha quem manda mensagem).
AVATAR_EVERY = timedelta(days=3)
AVATARS = 500  # por vez


async def request_avatars(db: AsyncSession, bridge: Bridge, channel_id: int) -> None:
    """Tarefa da fila (whatsapp.avatars, quando o número conecta): pede à ponte as fotos das
    conversas que nunca foram olhadas ou faz tempo, das mais recentes para trás."""
    channel = await db.get(WhatsAppChannel, channel_id)
    if channel is None:
        return
    since = datetime.now(UTC) - AVATAR_EVERY
    jids = (
        await db.scalars(
            select(WhatsAppChat.jid)
            .where(
                WhatsAppChat.channel_id == channel.id,
                WhatsAppChat.last_message_at.is_not(None),
                WhatsAppChat.blocked_at.is_(None),
                ~WhatsAppChat.jid.endswith("@lid"),
                (WhatsAppChat.avatar_checked_at.is_(None))
                | (WhatsAppChat.avatar_checked_at < since),
            )
            .order_by(WhatsAppChat.last_message_at.desc())
            .limit(AVATARS)
        )
    ).all()
    if jids:
        await bridge.avatars(channel.public_id, list(jids))


async def retry_send(
    db: AsyncSession, bridge: Bridge, message_id: int, *, scheduled: bool = False
) -> None:
    """Tarefa da fila (whatsapp.send): a ponte estava fora quando a pessoa enviou, um arquivo, ou
    a vez de um grupo no envio para todos (`scheduled`, _queue_send)."""
    message = await db.get(WhatsAppMessage, message_id)
    if message is None or message.status != "pending":
        return
    await _deliver(db, bridge, message, scheduled=scheduled)
    await db.commit()


async def give_up_send(db: AsyncSession, message_id: int) -> None:
    """A fila desistiu (5 tentativas, ~42 min sem a ponte ou com o número desconectado): a
    mensagem aparece como não enviada, em vez de "enviando" para sempre."""
    await db.execute(
        update(WhatsAppMessage)
        .where(WhatsAppMessage.id == message_id, WhatsAppMessage.status == "pending")
        .values(status="failed")
    )
    await db.commit()
