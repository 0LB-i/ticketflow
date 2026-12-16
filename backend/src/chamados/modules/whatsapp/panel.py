"""O painel lateral de uma conversa do WhatsApp (os dados, o nome de exibição e a administração do
grupo) e o + da lista (nova conversa e novo grupo).
"""

import mimetypes
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

from fastapi import HTTPException, Request
from sqlalchemy import (
    Select,
    Text,
    column,
    func,
    select,
    true,
    values,
)
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from chamados.core.permissions import Actor
from chamados.modules.audit.service import record
from chamados.modules.identity.deps import Auth
from chamados.modules.whatsapp.bridge import Bridge, BridgeError
from chamados.modules.whatsapp.ingest import (
    _chat,
    _timestamp,
)
from chamados.modules.whatsapp.messages import (
    Upload,
    _copy,
    disk_ok,
)
from chamados.modules.whatsapp.models import (
    WhatsAppChannel,
    WhatsAppChat,
    WhatsAppMessage,
)
from chamados.modules.whatsapp.service import (
    CHANNEL_NOT_FOUND,
    DISK_FULL,
    NAME_MAX,
    NAME_TOO_LONG,
    _channel_of,
    is_manager,
    visible,
)

NOT_A_GROUP = "Esta conversa não é um grupo."
GROUP_NAME_REQUIRED = "Informe o nome do grupo."
GROUP_NAME_TOO_LONG = "O nome do grupo passou do limite de 100 caracteres."
NO_PHONES = "Informe os números com o código do país e o DDD."
NOT_AN_IMAGE = "Escolha uma foto (JPG, PNG ou WebP)."
DESCRIPTION_TOO_LONG = "A descrição passou do limite de 2048 caracteres."
PARTICIPANT_INVALID = "Participante ou ação inválidos."
PARTICIPANT_REFUSED = "O WhatsApp não fez a mudança: confira se a pessoa ainda está no grupo."
INVITE_INVALID = "Convite inválido."
PHONE_INVALID = "Informe o telefone com o código do país e o DDD."
NOT_ON_WHATSAPP = "Este número não tem WhatsApp."
NONE_ON_WHATSAPP = "Nenhum dos números tem WhatsApp."
CHAT_BLOCKED = "A conversa com este número foi bloqueada por um responsável pelo número."
NOT_LEAVE_MANAGER = "Só os responsáveis pelo número tiram o número de um grupo."
GROUP_PHOTOS = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}


# Painel lateral: dados, nome de exibição e o grupo ----------------------------------------------


@dataclass
class Participant:
    jid: str
    phone: str | None  # o jid do número (pode faltar, quando o WhatsApp só deu o LID)
    name: str | None  # o nome conhecido no TicketFlow (de exibição, do contato ou o pushName)
    admin: str | None  # admin, superadmin
    me: bool  # o próprio número
    chat: WhatsAppChat | None = None  # a conversa com ele aqui (a foto, no painel)


class Contact(NamedTuple):
    """Um contato do número que pode entrar no grupo (a lista do painel)."""

    jid: str
    display_name: str | None
    name: str | None


@dataclass
class ChatInfo:
    """O que o painel lateral mostra além da conversa. `live`: o que veio do WhatsApp agora (falta
    com a ponte fora, e o painel mostra o resto)."""

    messages: int
    first_at: datetime | None
    about: str | None = None
    description: str | None = None
    created: datetime | None = None
    participants: list[Participant] | None = None
    # No grupo: os contatos do número (com conversa aqui) que ainda não estão nele, para adicionar.
    contacts: list["Contact"] | None = None
    # Dos contatos sem nome guardado: o último nome com que mandaram mensagem (num grupo, talvez).
    contact_names: dict[str, str] = field(default_factory=dict)
    admin: bool = False  # o nosso número é admin do grupo
    # O que o nosso número pode no grupo, como no WhatsApp: trocar o nome, a descrição e a foto
    # (os admins ou, se o grupo deixa, todos) e adicionar participantes (idem).
    can_edit: bool = False
    can_add: bool = False
    left: bool = False  # o número não está mais no grupo (saiu ou foi tirado)
    live: bool = False
    error: str | None = None


async def chat_info(db: AsyncSession, bridge: Bridge, chat: WhatsAppChat) -> ChatInfo:
    channel = await _channel_of(db, chat)
    count, first_at = (
        await db.execute(
            select(func.count(), func.min(WhatsAppMessage.sent_at)).where(
                WhatsAppMessage.chat_id == chat.id
            )
        )
    ).one()
    info = ChatInfo(messages=count, first_at=first_at)
    try:
        data = await bridge.info(channel.public_id, chat.jid)
    except BridgeError as e:
        info.error = str(e)
        return info
    info.live = True
    if chat.is_group and data.get("left"):
        info.left = True
        return info
    info.about = data.get("about")
    info.description = data.get("description")
    if data.get("created"):
        info.created = _timestamp(data["created"])
    if chat.is_group:
        raw = [p for p in data.get("participants") or [] if isinstance(p, dict) and p.get("jid")]
        names, chats = await _known_names(db, chat, raw)
        info.participants = sorted(
            (
                Participant(
                    jid=str(p["jid"]),
                    phone=p.get("phone"),
                    name=names.get(str(p.get("phone") or p["jid"])),
                    admin=p.get("admin"),
                    me=bool(p.get("me")),
                    chat=chats.get(str(p.get("phone") or p["jid"])),
                )
                for p in raw
            ),
            # Como no WhatsApp: você, os admins e os outros pelo nome; sem nome, pelo número; por
            # último, os que só o LID identifica (o número escondido).
            key=lambda p: (
                not p.me,
                p.admin is None,
                p.name is None,
                p.phone is None,
                (p.name or p.phone or p.jid).lower(),
            ),
        )
        info.admin = any(p.me and p.admin for p in info.participants)
        member = any(p.me for p in info.participants)
        info.can_edit = member and (info.admin or not data.get("restrict"))
        info.can_add = member and (info.admin or bool(data.get("member_add")))
        if not info.can_add:
            return info
        inside = {p.phone for p in info.participants if p.phone}
        # Só as colunas que a lista usa: são todas as conversas individuais do número.
        candidates = await db.execute(
            select(WhatsAppChat.jid, WhatsAppChat.display_name, WhatsAppChat.name).where(
                WhatsAppChat.channel_id == chat.channel_id,
                WhatsAppChat.jid.endswith("@s.whatsapp.net"),
                WhatsAppChat.blocked_at.is_(None),
                WhatsAppChat.jid.not_in(inside) if inside else true(),
            )
        )
        contacts = [Contact(jid, display, name) for jid, display, name in candidates]
        info.contact_names = await _sender_names(
            db, chat.channel_id, [c.jid for c in contacts if not (c.display_name or c.name)]
        )

        def known(c: Contact) -> str | None:
            return c.display_name or c.name or info.contact_names.get(c.jid)

        info.contacts = sorted(
            contacts, key=lambda c: (known(c) is None, (known(c) or c.jid).lower())
        )
    return info


async def mentionable(db: AsyncSession, bridge: Bridge, chat: WhatsAppChat) -> list[Participant]:
    """Quem dá para marcar com @ no grupo (a lista do @ no campo de escrever): os participantes,
    menos o nosso número, pelo nome que o TicketFlow conhece; sem ele, pelo número e, por último,
    os que só o LID identifica. Fora de um grupo, sem a ponte ou fora do grupo, ninguém."""
    if not chat.is_group:
        return []
    channel = await _channel_of(db, chat)
    try:
        data = await bridge.info(channel.public_id, chat.jid)
    except BridgeError:
        return []
    raw = [
        p
        for p in data.get("participants") or []
        if isinstance(p, dict) and p.get("jid") and not p.get("me")
    ]
    names, _ = await _known_names(db, chat, raw)
    people = [
        Participant(
            jid=str(p["jid"]),
            phone=p.get("phone"),
            name=names.get(str(p.get("phone") or p["jid"])),
            admin=None,
            me=False,
        )
        for p in raw
    ]
    return sorted(
        people,
        key=lambda p: (p.name is None, p.phone is None, (p.name or p.phone or p.jid).lower()),
    )


async def _sender_names(db: AsyncSession, channel_id: int, jids: list[str]) -> dict[str, str]:
    """O último nome (pushName) com que cada um mandou mensagem a este número, em qualquer
    conversa: o nome de quem só falou num grupo, ou cuja conversa ficou sem nome."""
    if not jids:
        return {}
    rows = await db.execute(_last_names(jids, channel_id=channel_id))
    return {jid: name for jid, name in rows if jid and name}


def _last_names(
    jids: Iterable[str], *, channel_id: int | None = None, chat_id: int | None = None
) -> Select[str, str | None]:
    """O último nome (pushName) com que cada um mandou mensagem, no número ou na conversa: para
    cada pessoa, só a mensagem mais recente com nome (LATERAL … LIMIT 1, pelo índice
    whatsapp_messages_sender_idx), em vez de todas as mensagens dela."""
    people = values(column("jid", Text), name="people").data([(jid,) for jid in jids])
    last = select(WhatsAppMessage.sender_name).where(
        WhatsAppMessage.sender_jid == people.c.jid, WhatsAppMessage.sender_name.is_not(None)
    )
    if channel_id is not None:
        last = last.join(WhatsAppChat, WhatsAppChat.id == WhatsAppMessage.chat_id).where(
            WhatsAppChat.channel_id == channel_id
        )
    if chat_id is not None:
        last = last.where(WhatsAppMessage.chat_id == chat_id)
    lateral = last.order_by(WhatsAppMessage.sent_at.desc()).limit(1).lateral()
    return select(people.c.jid, lateral.c.sender_name).select_from(people).join(lateral, true())


async def _known_names(
    db: AsyncSession, chat: WhatsAppChat, participants: list[dict[str, Any]]
) -> tuple[dict[str, str], dict[str, WhatsAppChat]]:
    """Os nomes que o TicketFlow conhece dos participantes: o da conversa com cada um (de exibição
    ou do contato) e, sem ela, o último nome com que mandou mensagem no grupo. E a conversa com
    cada um, pela foto (a bloqueada, não: a foto dela não abre)."""
    jids = {str(p.get("phone") or p["jid"]) for p in participants}
    names: dict[str, str] = {}
    found: dict[str, WhatsAppChat] = {}
    if not jids:
        return names, found
    rows = await db.execute(_last_names(jids, chat_id=chat.id))
    for jid, name in rows:
        if jid and name:
            names[jid] = name
    chats = await db.scalars(
        select(WhatsAppChat).where(
            WhatsAppChat.channel_id == chat.channel_id, WhatsAppChat.jid.in_(jids)
        )
    )
    for c in chats:
        if known := c.display_name or c.name:
            names[c.jid] = known
        if c.blocked_at is None:
            found[c.jid] = c
    return names, found


async def set_display_name(db: AsyncSession, chat: WhatsAppChat, value: str) -> None:
    """O nome que só o pessoal do TicketFlow vê (vazio ou igual ao do WhatsApp volta a ele)."""
    name = value.strip() or None
    if name == chat.name:
        name = None
    if name and len(name) > NAME_MAX:
        raise HTTPException(422, NAME_TOO_LONG)
    chat.display_name = name
    await db.commit()


def _group_of(chat: WhatsAppChat) -> None:
    if not chat.is_group:
        raise HTTPException(422, NOT_A_GROUP)


async def rename_group(db: AsyncSession, bridge: Bridge, chat: WhatsAppChat, value: str) -> None:
    """Muda o nome do grupo no WhatsApp, para todos os participantes (BridgeError: a ponte não
    pôde, ou o WhatsApp não deixou)."""
    _group_of(chat)
    subject = value.strip()
    if not subject:
        raise HTTPException(422, GROUP_NAME_REQUIRED)
    if len(subject) > NAME_MAX:
        raise HTTPException(422, GROUP_NAME_TOO_LONG)
    channel = await _channel_of(db, chat)
    await bridge.group_subject(channel.public_id, chat.jid, subject)
    chat.name = subject
    # O grupo não tem mais nome de exibição (o do painel é o do WhatsApp): o antigo sai, para o
    # nome novo aparecer na lista e no topo.
    chat.display_name = None
    await db.commit()


def parse_phones(value: str) -> list[str]:
    """Os números digitados (separados por vírgula, ponto e vírgula ou linha), só os dígitos."""
    parts = (re.sub(r"\D", "", p) for p in re.split(r"[,;\n]+", value))
    return list(dict.fromkeys(p for p in parts if len(p) >= 8))


class Added(NamedTuple):
    """Um número que se tentou pôr no grupo, com o `status` do WhatsApp e, quando a privacidade
    só deixa entrar por convite (403), o convite para mandar (o código e quando vence)."""

    phone: str
    status: str
    invite: tuple[str, int] | None = None


async def add_to_group(
    db: AsyncSession, bridge: Bridge, chat: WhatsAppChat, value: str
) -> list[Added]:
    """Adiciona os números ao grupo. Devolve cada número com o `status` do WhatsApp: 200 entrou,
    403 a privacidade da pessoa só aceita convite, 408 saiu há pouco, 409 já estava."""
    _group_of(chat)
    phones = parse_phones(value)
    if not phones:
        raise HTTPException(422, NO_PHONES)
    channel = await _channel_of(db, chat)
    results = await bridge.group_add(channel.public_id, chat.jid, phones)
    by_phone = {str(r.get("jid") or "").split("@")[0]: r for r in results}
    return [_added(phone, by_phone.get(phone, {})) for phone in phones]


def _added(phone: str, result: dict[str, Any]) -> Added:
    """O número com o resultado da ponte: o `status` e, se veio, o convite."""
    invite = result.get("invite") if isinstance(result.get("invite"), dict) else None
    code = invite and invite.get("code")
    return Added(
        phone,
        str(result.get("status", "500")),
        (str(code), int(invite.get("expiration") or 0)) if invite and code else None,
    )


async def send_group_invite(
    db: AsyncSession, bridge: Bridge, chat: WhatsAppChat, phone: str, code: str, expiration: str
) -> None:
    """Manda à pessoa, na conversa dela, o convite que o adicionar devolveu (a privacidade dela
    não deixou pôr direto no grupo)."""
    _group_of(chat)
    digits = re.sub(r"\D", "", phone)
    if len(digits) < 8 or not re.fullmatch(r"[\w-]{4,64}", code):
        raise HTTPException(422, INVITE_INVALID)
    channel = await _channel_of(db, chat)
    when = int(expiration) if expiration.isdigit() else 0
    await bridge.group_invite_send(channel.public_id, chat.jid, digits, code, when)


PARTICIPANT_ACTIONS = ("remove", "promote", "demote")
DESCRIPTION_MAX = 2048  # o do WhatsApp
INVITE_URL = "https://chat.whatsapp.com/"


async def change_participant(
    db: AsyncSession,
    bridge: Bridge,
    auth: Auth,
    request: Request | None,
    chat: WhatsAppChat,
    participant: str,
    action: str,
) -> None:
    """Tira do grupo (`remove`), promove a admin (`promote`) ou tira de admin (`demote`); o
    WhatsApp só deixa o admin. Tirar alguém fica na auditoria."""
    _group_of(chat)
    if action not in PARTICIPANT_ACTIONS or not re.fullmatch(
        r"\d+@(s\.whatsapp\.net|lid)", participant
    ):
        raise HTTPException(422, PARTICIPANT_INVALID)
    channel = await _channel_of(db, chat)
    results = await bridge.group_participants(channel.public_id, chat.jid, [participant], action)
    if not results or any(str(r.get("status")) != "200" for r in results):
        raise HTTPException(422, PARTICIPANT_REFUSED)
    if action == "remove":
        record(
            db,
            "whatsapp_chat.participant_removed",
            request=request,
            actor_user_id=auth.user.id,
            target_type="whatsapp_chat",
            target_id=chat.public_id,
            after={"participant": participant},
        )
        await db.commit()


async def set_group_description(
    db: AsyncSession, bridge: Bridge, chat: WhatsAppChat, value: str
) -> None:
    """Muda a descrição do grupo no WhatsApp, para todos (vazia: apaga)."""
    _group_of(chat)
    description = value.replace("\r\n", "\n").strip()
    if len(description) > DESCRIPTION_MAX:
        raise HTTPException(422, DESCRIPTION_TOO_LONG)
    channel = await _channel_of(db, chat)
    await bridge.group_description(channel.public_id, chat.jid, description)


async def invite_link(
    db: AsyncSession, bridge: Bridge, chat: WhatsAppChat, *, reset: bool = False
) -> str:
    """O link de convite do grupo (só o admin vê). `reset`: um link novo, e o antigo para de
    funcionar."""
    _group_of(chat)
    channel = await _channel_of(db, chat)
    return INVITE_URL + await bridge.group_invite(channel.public_id, chat.jid, reset=reset)


async def leave_group(
    db: AsyncSession, bridge: Bridge, auth: Auth, request: Request | None, chat: WhatsAppChat
) -> None:
    """O número sai do grupo (só os responsáveis pelo número). A conversa fica, com o que já
    chegou; o painel avisa que o número não está mais nele."""
    _group_of(chat)
    if not await is_manager(db, auth.user.id, chat.channel_id):
        raise HTTPException(403, NOT_LEAVE_MANAGER)
    channel = await _channel_of(db, chat)
    await bridge.group_leave(channel.public_id, chat.jid)
    record(
        db,
        "whatsapp_chat.left_group",
        request=request,
        actor_user_id=auth.user.id,
        target_type="whatsapp_chat",
        target_id=chat.public_id,
        after={"jid": chat.jid},
    )
    await db.commit()


def _photo_mime(upload: "Upload | None") -> str | None:
    if upload is None:
        return None
    return upload.content_type or mimetypes.guess_type(upload.name or "")[0]


async def set_group_picture(
    db: AsyncSession, bridge: Bridge, media: Path, chat: WhatsAppChat, upload: "Upload | None"
) -> None:
    """Troca a foto do grupo no WhatsApp (a ponte busca a nova foto e manda o evento `avatar`)."""
    _group_of(chat)
    mime = _photo_mime(upload)
    if upload is None or mime not in GROUP_PHOTOS:
        raise HTTPException(422, NOT_AN_IMAGE)
    if not disk_ok(media):
        raise HTTPException(507, DISK_FULL)
    relative = Path("out") / str(chat.public_id) / f"foto-{uuid.uuid4().hex}{GROUP_PHOTOS[mime]}"
    await run_in_threadpool(_copy, upload.file, media / relative)
    channel = await _channel_of(db, chat)
    try:
        await bridge.group_picture(channel.public_id, chat.jid, str(relative))
    finally:
        (media / relative).unlink(missing_ok=True)


# Nova conversa e novo grupo (o + da lista) ------------------------------------------------------


async def visible_channel(
    db: AsyncSession, actor: Actor, public_id: uuid.UUID | None
) -> WhatsAppChannel:
    """O número, se é de um grupo da pessoa."""
    channel = None
    if public_id is not None:
        channel = await db.scalar(visible(actor).where(WhatsAppChannel.public_id == public_id))
    if channel is None:
        raise HTTPException(404, CHANNEL_NOT_FOUND)
    return channel


async def start_chat(
    db: AsyncSession, bridge: Bridge, channel: WhatsAppChannel, phone: str, name: str
) -> WhatsAppChat:
    """A conversa com um número (a que já existe, ou uma nova, sem mensagens: entra na lista com a
    primeira). O jid vem do WhatsApp, que sabe se o número tem conta (e, no Brasil, se o celular
    antigo ficou sem o 9). `name`, se veio, vira o nome de exibição."""
    digits, name = re.sub(r"\D", "", phone), " ".join(name.split())
    if not 10 <= len(digits) <= 15:
        raise HTTPException(422, PHONE_INVALID)
    if len(name) > NAME_MAX:
        raise HTTPException(422, NAME_TOO_LONG)
    jid = await bridge.lookup(channel.public_id, digits)
    if jid is None:
        raise HTTPException(422, NOT_ON_WHATSAPP)
    chat = await _chat(db, channel, jid, None, {})
    if chat.blocked_at is not None:
        raise HTTPException(422, CHAT_BLOCKED)
    if name:
        chat.display_name = name
    await db.commit()
    return chat


class NewGroup(NamedTuple):
    chat: WhatsAppChat
    added: list[Added]
    photo_error: str | None  # a foto que não deu para pôr (o grupo já foi criado)


async def create_group(
    db: AsyncSession,
    bridge: Bridge,
    media: Path,
    channel: WhatsAppChannel,
    subject: str,
    value: str,
    photo: "Upload | None" = None,
) -> NewGroup:
    """Cria o grupo no WhatsApp, com o nosso número de admin, e a conversa dele (já na lista, como
    no WhatsApp), com a foto, se veio. Devolve cada número com o `status`: 200 entrou, 404 sem
    WhatsApp, 403 a privacidade só aceita convite (com o convite para mandar)."""
    subject = subject.strip()
    if not subject:
        raise HTTPException(422, GROUP_NAME_REQUIRED)
    if len(subject) > NAME_MAX:
        raise HTTPException(422, GROUP_NAME_TOO_LONG)
    phones = parse_phones(value)
    if not phones:
        raise HTTPException(422, NO_PHONES)
    # A foto errada recusa antes de criar o grupo.
    if photo is not None and _photo_mime(photo) not in GROUP_PHOTOS:
        raise HTTPException(422, NOT_AN_IMAGE)
    result = await bridge.group_create(channel.public_id, subject, phones)
    jid = str(result.get("jid") or "")
    if not jid.endswith("@g.us"):
        raise HTTPException(422, NONE_ON_WHATSAPP)
    by_phone = {str(r.get("phone")): r for r in result.get("results") or []}
    chat = await _chat(db, channel, jid, subject, {})
    chat.name = str(result.get("subject") or subject)
    chat.last_message_at = datetime.now(UTC)
    await db.commit()
    photo_error = None
    if photo is not None:
        try:
            await set_group_picture(db, bridge, media, chat, photo)
        except (HTTPException, BridgeError) as exc:
            photo_error = str(exc.detail if isinstance(exc, HTTPException) else exc)
    return NewGroup(chat, [_added(phone, by_phone.get(phone, {})) for phone in phones], photo_error)
