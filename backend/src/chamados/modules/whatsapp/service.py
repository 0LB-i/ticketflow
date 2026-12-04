"""Regras do chat do WhatsApp: quem vê cada número, o envio (com o nome de quem respondeu), o que
chega da ponte (ingest) e a administração dos números.

Acesso: os membros do grupo do número veem e respondem todas as conversas dele. Os responsáveis
(`whatsapp_channel_managers`) vão decidir o acesso a cada conversa (fase 2).
"""

import asyncio
import hashlib
import mimetypes
import re
import secrets
import shutil
import uuid
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple

import structlog
from fastapi import HTTPException, Request
from sqlalchemy import (
    Integer,
    Select,
    Text,
    any_,
    case,
    cast,
    column,
    delete,
    false,
    func,
    literal,
    null,
    or_,
    select,
    true,
    update,
    values,
)
from sqlalchemy.dialects.postgresql import UUID, aggregate_order_by, insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload
from sqlalchemy.orm.attributes import set_committed_value
from starlette.concurrency import run_in_threadpool

from chamados.core.permissions import Actor, P
from chamados.core.text import LIKE_ESCAPE, contains_pattern
from chamados.core.timezone import LOCAL_TZ
from chamados.modules.audit.service import record
from chamados.modules.clients import documents as doc
from chamados.modules.clients.models import Client
from chamados.modules.identity.deps import Auth
from chamados.modules.identity.models import ApiToken, User
from chamados.modules.jobs import service as jobs
from chamados.modules.organization.models import Team, TeamMember
from chamados.modules.system.work_hours import in_team_hours, load_calendar
from chamados.modules.whatsapp.bridge import Bridge, BridgeError
from chamados.modules.whatsapp.models import (
    STATES,
    TAG_COLORS,
    WhatsAppBroadcast,
    WhatsAppChannel,
    WhatsAppChannelManager,
    WhatsAppChat,
    WhatsAppChatTag,
    WhatsAppMessage,
    WhatsAppPin,
    WhatsAppTag,
    WhatsAppUnread,
)

log = structlog.get_logger(__name__)

MAX_TEXT = 4096
PAGE = 60  # mensagens por vez na conversa aberta
CHATS = 300  # conversas na lista

NOT_FOUND = "Conversa não encontrada."
NO_ACCESS = "Você não tem acesso a este número do WhatsApp."
EMPTY = "Escreva a mensagem."
TOO_LONG = "A mensagem passou do limite de 4096 caracteres."
CHANNEL_NOT_FOUND = "Número do WhatsApp não encontrado."
NAME_REQUIRED = "Informe o nome do número."
TEAM_NOT_FOUND = "Grupo não encontrado."
MANAGER_NOT_MEMBER = "Os responsáveis precisam ser membros do grupo."
DISK_FULL = "Espaço em disco insuficiente para guardar o arquivo. Avise quem administra o servidor."
NO_FILE = "Arquivo não encontrado."
NAME_TOO_LONG = "O nome passou do limite de 100 caracteres."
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
NOT_MANAGER = "Só os responsáveis pelo número bloqueiam conversas."
NOT_CLIENT_MANAGER = "Só os responsáveis pelo número escolhem o cliente da conversa."
CLIENT_NOT_FOUND = "Cliente não encontrado."
NOT_CLIENT_EDITOR = "Sem permissão para editar clientes."
PHONE_NOT_ADDABLE = "Só o telefone do Brasil, com o DDD, entra no cadastro do cliente."
TOO_MANY_PHONES = "O cliente já tem 20 telefones."
NOT_TAG_MANAGER = "Só os responsáveis pelo número criam, editam e apagam etiquetas."
TAG_NAME_REQUIRED = "Informe o nome da etiqueta."
TAG_NAME_TOO_LONG = "O nome da etiqueta passou do limite de 40 caracteres."
TAG_NAME_TAKEN = "Já existe uma etiqueta com este nome."
TAG_COLOR_INVALID = "Escolha uma das cores."
TAG_NOT_FOUND = "Etiqueta não encontrada."
PHONES_MAX = 20  # como no cadastro (clients.router.ClientIn.phones)
MESSAGE_NOT_FOUND = "Mensagem não encontrada."
NO_TARGET = "Escolha para quem encaminhar."
NOT_FORWARDABLE = "O arquivo desta mensagem ainda não foi baixado; ela não pode ser encaminhada."
LOCATION_INVALID = "Não foi possível obter a localização."
CONTACT_REQUIRED = "Escolha um contato ou informe o nome e o telefone."
CONTACT_PHONE_INVALID = "Informe o telefone do contato com o código do país e o DDD."
NOT_AUTHOR = "Só quem mandou a mensagem pode apagá-la."
NOT_SENT = "A mensagem ainda não foi enviada ao WhatsApp."
TOO_OLD = "O WhatsApp só deixa apagar para todos até 2 dias depois do envio."
NOT_EDITABLE = "Só dá para editar o texto de uma mensagem que você mandou."
EDIT_TOO_OLD = "O WhatsApp só deixa editar até 15 minutos depois do envio."
AUTO_REPLY_REQUIRED = "Escreva a resposta automática para ligá-la."
AUTO_PAUSE_INVALID = "A pausa precisa ser de 1 a 1440 minutos."
INTERVAL_INVALID = "O intervalo máximo entre os grupos precisa ser de 5 a 600 segundos."
WHEN_INVALID = "Escolha uma data e hora no futuro para o envio."
NO_GROUPS = "Este número ainda não tem grupos para receber a mensagem."
BROADCAST_NOT_FOUND = "Envio não encontrado."
BROADCAST_DONE = "Este envio já saiu ou foi cancelado."
NOT_MEDIA = "Escolha uma foto, um vídeo ou um áudio."
VOICE_FAILED = "Não foi possível preparar o áudio gravado."

# Abaixo disto de espaço livre, nenhum arquivo entra (o mesmo limite da ponte, media.js): disco
# cheio derruba o PostgreSQL, e os chamados param junto.
MIN_FREE = 0.1
# A ordem dos ticks: um estado só avança (o "entregue" atrasado não apaga o "lida").
RANK = {"pending": 0, "sent": 1, "delivered": 2, "read": 3}
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


# Acesso -----------------------------------------------------------------------------------------


def visible(actor: Actor) -> Select[WhatsAppChannel]:
    """Os números dos grupos da pessoa (o chat interno também pergunta se ela tem algum)."""
    return select(WhatsAppChannel).where(WhatsAppChannel.team_id.in_(actor.teams))


async def visible_channels(db: AsyncSession, actor: Actor) -> Sequence[WhatsAppChannel]:
    return (await db.scalars(visible(actor).order_by(WhatsAppChannel.name))).all()


async def get_chat(db: AsyncSession, actor: Actor, chat_id: uuid.UUID) -> WhatsAppChat:
    """A conversa, com o acesso conferido. O número vem na mesma consulta e fica na sessão: o
    `db.get` dele depois não consulta de novo."""
    row = (
        await db.execute(
            select(WhatsAppChat, WhatsAppChannel)
            .join(WhatsAppChannel, WhatsAppChannel.id == WhatsAppChat.channel_id)
            .where(WhatsAppChat.public_id == chat_id)
        )
    ).first()
    if row is None:
        raise HTTPException(404, NOT_FOUND)
    chat, channel = row
    if channel.team_id not in actor.teams:
        raise HTTPException(403, NO_ACCESS)
    # A bloqueada pelo responsável não existe para quem atende (nem pelo endereço direto); só a
    # administração do número a vê, para desbloquear.
    if chat.blocked_at is not None:
        raise HTTPException(404, NOT_FOUND)
    return chat


# Leitura ----------------------------------------------------------------------------------------


def unread_count(actor: Actor) -> Select[int]:
    """Quantas conversas dos números da pessoa têm mensagem que ela não leu (o número na aba
    WhatsApp); as bloqueadas não contam. As telas a juntam à consulta da lista delas
    (`list_state`)."""
    return (
        select(func.count())
        .select_from(WhatsAppUnread)
        .join(WhatsAppChat, WhatsAppChat.id == WhatsAppUnread.chat_id)
        .join(WhatsAppChannel, WhatsAppChannel.id == WhatsAppChat.channel_id)
        .where(
            WhatsAppUnread.user_id == actor.user_id,
            WhatsAppChannel.team_id.in_(actor.teams),
            WhatsAppChat.blocked_at.is_(None),
        )
    )


class TagView(NamedTuple):
    """Uma etiqueta como a lista e o filtro das abas a mostram: vem junto na consulta deles
    (`_tags_json`), sem uma consulta a mais."""

    id: int
    public_id: uuid.UUID
    name: str
    color: str


@dataclass
class ChatRow:
    chat: WhatsAppChat
    last: WhatsAppMessage | None
    pinned: bool = False
    unread: int = 0  # as que a pessoa da lista não leu
    tags: list[TagView] = field(default_factory=list)


def _list_order(position: Any, last_at: Any, chat_id: Any, oldest_first: bool) -> tuple[Any, ...]:
    recent = (last_at.asc(), chat_id.asc()) if oldest_first else (last_at.desc(), chat_id.desc())
    return (position.asc().nulls_last(), *recent)


def _list_page(
    channel: WhatsAppChannel,
    user_id: int | None,
    unread: bool,
    oldest_first: bool,
    search: str | None,
    where: Any = None,
    tag: int | None = None,
    groups: bool = False,
) -> Any:
    """As `CHATS` conversas da página (só a tabela das conversas), com a posição das fixadas e as
    não lidas de `user_id`; com `tag`, só as que têm a etiqueta; com `groups`, só os grupos (a
    etiqueta Grupos, fixa)."""
    page = (
        select(
            WhatsAppChat.id,
            WhatsAppChat.last_message_at,
            WhatsAppPin.position,
            func.coalesce(WhatsAppUnread.count, 0).label("unread"),
        )
        .outerjoin(
            WhatsAppPin,
            (WhatsAppPin.chat_id == WhatsAppChat.id) & (WhatsAppPin.user_id == user_id),
        )
        .outerjoin(
            WhatsAppUnread,
            (WhatsAppUnread.chat_id == WhatsAppChat.id) & (WhatsAppUnread.user_id == user_id),
        )
        .where(
            WhatsAppChat.channel_id == channel.id,
            WhatsAppChat.last_message_at.is_not(None),
            WhatsAppChat.blocked_at.is_(None),
        )
        .order_by(
            *_list_order(
                WhatsAppPin.position, WhatsAppChat.last_message_at, WhatsAppChat.id, oldest_first
            )
        )
        .limit(CHATS)
    )
    if unread:
        page = page.where(WhatsAppUnread.count.is_not(None))
    if where is not None:
        page = page.where(where)
    if groups:
        page = page.where(WhatsAppChat.is_group)
    if tag is not None:
        page = page.where(
            select(WhatsAppChatTag.chat_id)
            .where(WhatsAppChatTag.chat_id == WhatsAppChat.id, WhatsAppChatTag.tag_id == tag)
            .exists()
        )
    if search:
        page = page.where(_chat_search(search))
    return page.subquery()


def _chat_search(search: str) -> Any:
    """As conversas com o texto no nome (o de exibição também) ou no número, sem diferença de
    acentos: a busca da lista e a da janela das etiquetas."""
    term = contains_pattern(search)
    return (
        func.unaccent(WhatsAppChat.name).ilike(func.unaccent(term), escape=LIKE_ESCAPE)
        | func.unaccent(WhatsAppChat.display_name).ilike(func.unaccent(term), escape=LIKE_ESCAPE)
        | WhatsAppChat.jid.ilike(term, escape=LIKE_ESCAPE)
        | (
            WhatsAppChat.jid.ilike(contains_pattern(digits), escape=LIKE_ESCAPE)
            if (digits := phone_digits(search))
            else false()
        )
    )


def _last_message(chat_id: Any, *columns: Any) -> Any:
    """A última mensagem de cada conversa (LATERAL: uma leitura do índice por conversa)."""
    return (
        select(*columns)
        .where(WhatsAppMessage.chat_id == chat_id)
        .order_by(WhatsAppMessage.sent_at.desc(), WhatsAppMessage.id.desc())
        .limit(1)
        .lateral()
    )


async def list_chats(
    db: AsyncSession,
    channel: WhatsAppChannel,
    *,
    user_id: int | None = None,
    unread: bool = False,
    oldest_first: bool = False,
    search: str | None = None,
    only: Collection[int] | None = None,
    where: Any = None,
    tag: int | None = None,
    groups: bool = False,
) -> list[ChatRow]:
    """As conversas do número, da mais recente para trás (ou da mais antiga, `oldest_first`), com
    a última mensagem. As fixadas por `user_id` vêm antes, na ordem dela. `unread`: só as que
    `user_id` não leu (as fixadas também); `search`: só as que têm o texto no nome (o de exibição
    também) ou no número (sem diferença de acentos); `only`: dessas, só estas (as linhas que
    mudaram); `where`: uma condição a mais sobre as conversas (o alcance de um token do MCP);
    `tag`: só as que têm a etiqueta; `groups`: só os grupos. Cada linha vem com as etiquetas da
    conversa (`ChatRow.tags`, na mesma consulta).

    Primeiro as `CHATS` conversas da página (só a tabela das conversas), depois a última mensagem
    de cada uma (LATERAL: uma leitura do índice por conversa). Juntas, a última mensagem seria
    buscada para todas as conversas do número antes do LIMIT: a ordem começa pelas fixadas e não
    sai do índice."""
    top = _list_page(channel, user_id, unread, oldest_first, search, where, tag, groups)
    last = _last_message(top.c.id, WhatsAppMessage.id)
    message = aliased(WhatsAppMessage)
    query = (
        select(WhatsAppChat, message, top.c.position, top.c.unread, _tags_json(chat_id=top.c.id))
        .select_from(top)
        .join(WhatsAppChat, WhatsAppChat.id == top.c.id)
        .outerjoin(last, true())
        .outerjoin(message, message.id == last.c.id)
        .order_by(*_list_order(top.c.position, top.c.last_message_at, top.c.id, oldest_first))
    )
    if only is not None:
        query = query.where(top.c.id.in_(only))
    return [
        ChatRow(chat, msg, position is not None, unread, _tag_views(tags))
        for chat, msg, position, unread, tags in await db.execute(query)
    ]


@dataclass
class ListState:
    """O que muda a lista: `rows`, a impressão de cada conversa da página, na ordem da lista (as de
    list_chats: o id e um md5 do que a lista mostra dela e da última mensagem), e o resto do que
    ela mostra (se a pessoa é responsável pelo número e os números das abas)."""

    rows: list[tuple[int, str]]
    manager: bool
    whatsapp_unread: int
    internal_unread: int
    # As etiquetas do número (o filtro das abas e a versão dele, `tags_version`).
    tags: list[TagView] = field(default_factory=list)


async def list_state(
    db: AsyncSession,
    actor: Actor,
    channel: WhatsAppChannel | None,
    internal_unread: Select[int],
    *,
    unread: bool = False,
    oldest_first: bool = False,
    search: str | None = None,
    tag: int | None = None,
    groups: bool = False,
) -> ListState:
    """Numa consulta só, sem montar as conversas: a atualização da lista compara as impressões e
    responde 204, ou só as linhas que mudaram. `internal_unread`: as não lidas do chat interno (a
    aba Interno), que o módulo dele monta."""
    rows: Any = null()
    manager: Any = false()
    tags: Any = null()
    if channel is not None:
        tags = _tags_json(channel_id=channel.id)
        top = _list_page(
            channel, actor.user_id, unread, oldest_first, search, tag=tag, groups=groups
        )
        last = _last_message(
            top.c.id,
            WhatsAppMessage.id,
            WhatsAppMessage.status,
            WhatsAppMessage.deleted_at,
            WhatsAppMessage.edited_at,
        )
        shown = func.json_build_array(
            top.c.position,
            WhatsAppChat.last_message_at,
            top.c.unread,
            WhatsAppChat.display_name,
            WhatsAppChat.name,
            WhatsAppChat.jid,
            WhatsAppChat.is_group,
            WhatsAppChat.avatar_hash,
            WhatsAppChat.avatar_path,
            last.c.id,
            last.c.status,
            last.c.deleted_at,
            last.c.edited_at,
            _tags_shown(top.c.id),
        )
        each = func.json_build_array(top.c.id, func.md5(cast(shown, Text)))
        order = _list_order(top.c.position, top.c.last_message_at, top.c.id, oldest_first)
        rows = (
            select(func.json_agg(aggregate_order_by(each, *order)))
            .select_from(top)
            .join(WhatsAppChat, WhatsAppChat.id == top.c.id)
            .outerjoin(last, true())
            .scalar_subquery()
        )
        manager = (
            select(WhatsAppChannelManager.user_id)
            .where(
                WhatsAppChannelManager.channel_id == channel.id,
                WhatsAppChannelManager.user_id == actor.user_id,
            )
            .exists()
        )
    row = (
        await db.execute(
            select(
                rows,
                manager,
                unread_count(actor).scalar_subquery(),
                internal_unread.scalar_subquery(),
                tags,
            )
        )
    ).one()
    chats = [(int(chat_id), md5) for chat_id, md5 in row[0] or ()]
    return ListState(chats, bool(row[1]), row[2] or 0, row[3] or 0, _tag_views(row[4]))


def tags_version(tags: Iterable[WhatsAppTag | TagView]) -> str:
    """A versão das etiquetas do número (o filtro das abas mostra): muda ao criar, renomear, trocar
    a cor ou apagar uma. A atualização da lista compara a da tela com a de agora e, se mudou, volta
    inteira, com o filtro."""
    text = "|".join(f"{t.public_id}:{t.name}:{t.color}" for t in sorted(tags, key=lambda t: t.id))
    return hashlib.md5(text.encode(), usedforsecurity=False).hexdigest() if text else ""


def _tags_json(*, chat_id: Any = None, channel_id: Any = None) -> Any:
    """As etiquetas da conversa (`chat_id`) ou do número (`channel_id`), pelo nome, como JSON numa
    subconsulta (`_tag_views` as lê): vêm na consulta da lista, sem outra."""
    each = func.json_build_array(
        WhatsAppTag.id, WhatsAppTag.public_id, WhatsAppTag.name, WhatsAppTag.color
    )
    query = select(
        func.json_agg(aggregate_order_by(each, func.lower(WhatsAppTag.name), WhatsAppTag.id))
    )
    if chat_id is not None:
        query = query.select_from(WhatsAppChatTag).join(
            WhatsAppTag, WhatsAppTag.id == WhatsAppChatTag.tag_id
        )
        query = query.where(WhatsAppChatTag.chat_id == chat_id)
    else:
        query = query.where(WhatsAppTag.channel_id == channel_id)
    return query.scalar_subquery()


def _tag_views(data: Any) -> list[TagView]:
    return [TagView(int(i), uuid.UUID(p), name, color) for i, p, name, color in data or ()]


async def screen_tags(
    db: AsyncSession, user_id: int, channel_id: int
) -> tuple[bool, list[TagView]]:
    """Ao abrir uma conversa (o _trecho.html): se a pessoa é responsável pelo número e as
    etiquetas dele (o filtro das abas), numa consulta só."""
    manager = (
        select(WhatsAppChannelManager.user_id)
        .where(
            WhatsAppChannelManager.channel_id == channel_id,
            WhatsAppChannelManager.user_id == user_id,
        )
        .exists()
    )
    row = (await db.execute(select(manager, _tags_json(channel_id=channel_id)))).one()
    return bool(row[0]), _tag_views(row[1])


def _tags_shown(chat_id: Any) -> Any:
    """As etiquetas da conversa como a lista as mostra (o id, o nome e a cor), para a impressão da
    linha (`list_state`)."""
    shown = func.json_build_array(WhatsAppTag.id, WhatsAppTag.name, WhatsAppTag.color)
    return (
        select(func.json_agg(aggregate_order_by(shown, WhatsAppTag.id)))
        .select_from(WhatsAppChatTag)
        .join(WhatsAppTag, WhatsAppTag.id == WhatsAppChatTag.tag_id)
        .where(WhatsAppChatTag.chat_id == chat_id)
        .scalar_subquery()
    )


async def unread_total(db: AsyncSession, actor: Actor, internal_unread: Select[int]) -> int:
    """As conversas com mensagem não lida, do WhatsApp e do chat interno (os números das abas,
    somados: o aviso do menu), numa consulta só."""
    row = (
        await db.execute(
            select(unread_count(actor).scalar_subquery(), internal_unread.scalar_subquery())
        )
    ).one()
    return (row[0] or 0) + (row[1] or 0)


FOUND = 50  # mensagens achadas pela busca


async def search_messages(
    db: AsyncSession, channel: WhatsAppChannel, search: str, where: Any = None
) -> list[tuple[WhatsAppMessage, WhatsAppChat]]:
    """As mensagens do número com o texto (sem diferença de acentos), das mais novas para trás,
    cada uma com a conversa. Pelo índice trigram do texto sem acentos (da migração base; a mesma
    `immutable_unaccent` dos dois lados), numa passada só: as que têm o texto primeiro (CTE
    MATERIALIZED), depois as do número. Junto com o filtro do número, o PostgreSQL usava o índice
    uma vez por conversa: com 300 conversas e 90 mil mensagens, 1,4 s num texto raro e 8 s num
    comum, contra 6 ms e 0,6 s assim (sem o índice, 0,5 s em qualquer um)."""
    term = contains_pattern(search)
    found = (
        select(WhatsAppMessage.id, WhatsAppMessage.chat_id, WhatsAppMessage.sent_at)
        .where(
            func.immutable_unaccent(WhatsAppMessage.body).ilike(
                func.immutable_unaccent(term), escape=LIKE_ESCAPE
            )
        )
        .cte("found")
        .prefix_with("MATERIALIZED")
    )
    top = (
        select(found.c.id)
        .join(WhatsAppChat, WhatsAppChat.id == found.c.chat_id)
        .where(
            WhatsAppChat.channel_id == channel.id,
            WhatsAppChat.blocked_at.is_(None),
            true() if where is None else where,
        )
        .order_by(found.c.sent_at.desc(), found.c.id.desc())
        .limit(FOUND)
        .subquery()
    )
    rows = await db.execute(
        select(WhatsAppMessage, WhatsAppChat)
        .join(top, top.c.id == WhatsAppMessage.id)
        .join(WhatsAppChat, WhatsAppChat.id == WhatsAppMessage.chat_id)
        .order_by(WhatsAppMessage.sent_at.desc(), WhatsAppMessage.id.desc())
    )
    return [(message, chat) for message, chat in rows]


async def list_messages(
    db: AsyncSession, chat: WhatsAppChat, *, after: int | None = None
) -> list[WhatsAppMessage]:
    """As últimas mensagens, da mais antiga para a mais nova; com `after`, só as que chegaram
    depois desse id (a atualização da conversa aberta)."""
    query = select(WhatsAppMessage).where(WhatsAppMessage.chat_id == chat.id)
    if after is not None:
        query = query.where(WhatsAppMessage.id > after)
    rows = (
        await db.scalars(
            query.order_by(WhatsAppMessage.sent_at.desc(), WhatsAppMessage.id.desc()).limit(PAGE)
        )
    ).all()
    return list(reversed(rows))


def version(messages: Sequence[WhatsAppMessage]) -> str:
    """O que a conversa aberta mostra: muda com mensagem nova, com os ticks, com o arquivo que
    terminou de baixar, com a apagada e com a editada. A atualização da conversa aberta só troca a
    tela quando muda (current_version, a mesma conta no banco)."""
    last = messages[-1].id if messages else 0
    ticks = sum(RANK.get(m.status, 0) for m in messages if m.from_me)
    files = sum(1 for m in messages if m.media_path)
    deleted = sum(1 for m in messages if m.deleted_at)
    # A última edição em microssegundos (inteiros, como o banco conta): duas no mesmo segundo
    # também mudam.
    edited = max(
        ((m.edited_at - EPOCH) // timedelta(microseconds=1) for m in messages if m.edited_at),
        default=0,
    )
    return f"{last}-{ticks}-{files}-{deleted}-{edited}"


async def current_version(db: AsyncSession, chat: WhatsAppChat) -> str:
    """A version() das mensagens que a conversa mostra (as últimas `PAGE`), numa consulta só, sem
    carregá-las."""
    shown = (
        select(WhatsAppMessage)
        .where(WhatsAppMessage.chat_id == chat.id)
        .order_by(WhatsAppMessage.sent_at.desc(), WhatsAppMessage.id.desc())
        .limit(PAGE)
        .subquery()
    )
    rank = case(*((shown.c.status == status, n) for status, n in RANK.items()), else_=0)
    newest = (
        select(shown.c.id)
        .order_by(shown.c.sent_at.desc(), shown.c.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    row = (
        await db.execute(
            select(
                newest,
                func.sum(case((shown.c.from_me, rank), else_=0)),
                func.count(shown.c.media_path),
                func.count(shown.c.deleted_at),
                func.floor(func.extract("epoch", func.max(shown.c.edited_at)) * 1_000_000),
            )
        )
    ).one()
    last, ticks, files, deleted, edited = row
    return f"{last or 0}-{int(ticks or 0)}-{files}-{deleted}-{int(edited or 0)}"


async def replied(
    db: AsyncSession, chat: WhatsAppChat, messages: Sequence[WhatsAppMessage]
) -> dict[str, WhatsAppMessage]:
    """As mensagens respondidas pelas da tela, pelo id do WhatsApp. As que estão na tela vêm
    dela; as mais antigas, numa consulta só. A que não está guardada fica de fora."""
    ids = {m.reply_to_wa_id for m in messages if m.reply_to_wa_id}
    shown = {m.wa_id: m for m in messages if m.wa_id in ids}
    if missing := ids - shown.keys():
        rows = await db.scalars(
            select(WhatsAppMessage).where(
                WhatsAppMessage.chat_id == chat.id, WhatsAppMessage.wa_id.in_(missing)
            )
        )
        shown.update((m.wa_id, m) for m in rows)
    return shown


def poll_question(body: str | None) -> str:
    """A pergunta da enquete (a 1ª linha do texto que a ponte monta, "*pergunta*" e as opções):
    na citação, como no WhatsApp."""
    return body.splitlines()[0].strip("*").strip() if body else ""


def forwardable(message: WhatsAppMessage) -> bool:
    """Dá para encaminhar o texto, o que tem o arquivo baixado, a localização com as coordenadas e
    o contato com o telefone (a enquete chega como texto, sem os dados para criar outra igual, e o
    resto só com o nome: não há o que reenviar)."""
    if message.media_path:
        return True
    if message.kind == "location":
        return message.latitude is not None and message.longitude is not None
    if message.kind == "contact":
        return bool(message.contact_phone and message.body)
    return message.kind == "text" and bool(message.body)


def phone_digits(search: str) -> str | None:
    """Os dígitos do telefone buscado como a tela o mostra ("+55 (11) 99999-0000"), que é como o
    número fica no jid; a busca que não é telefone não tem."""
    if not re.fullmatch(r"[\d\s()+.-]+", search):
        return None
    return re.sub(r"\D", "", search) or None


def phone_of(chat: WhatsAppChat) -> str | None:
    """O telefone da conversa individual (só os dígitos); a do LID (sem o número) não tem."""
    user, _, server = chat.jid.partition("@")
    return user if server == "s.whatsapp.net" and user.isdigit() else None


async def contacts(db: AsyncSession, channel_id: int) -> Sequence[WhatsAppChat]:
    """Os contatos do número (para mandar como contato, para um grupo novo): as conversas
    individuais com o telefone à vista (sem as bloqueadas), da mais recente para trás."""
    return (
        await db.scalars(
            select(WhatsAppChat)
            .where(
                WhatsAppChat.channel_id == channel_id,
                WhatsAppChat.jid.like("%@s.whatsapp.net"),
                WhatsAppChat.blocked_at.is_(None),
            )
            .order_by(WhatsAppChat.last_message_at.desc().nulls_last(), WhatsAppChat.id.desc())
            .limit(CHATS)
        )
    ).all()


def coordinates(latitude: str, longitude: str) -> tuple[float, float]:
    """As coordenadas que o navegador mandou (a localização atual), conferidas."""
    try:
        lat, lng = float(latitude), float(longitude)
    except ValueError:
        raise HTTPException(422, LOCATION_INVALID) from None
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise HTTPException(422, LOCATION_INVALID)
    return lat, lng


def typed_contact(name: str, phone: str) -> tuple[str, str]:
    """O contato digitado: o nome e o telefone (só os dígitos, com o código do país e o DDD)."""
    name, digits = " ".join(name.split()), re.sub(r"\D", "", phone)
    if not name or not digits:
        raise HTTPException(422, CONTACT_REQUIRED)
    if len(name) > NAME_MAX:
        raise HTTPException(422, NAME_TOO_LONG)
    if not 10 <= len(digits) <= 15:
        raise HTTPException(422, CONTACT_PHONE_INVALID)
    return name, digits


def _forward_query(chat: WhatsAppChat) -> Select[WhatsAppChat]:
    return select(WhatsAppChat).where(
        WhatsAppChat.channel_id == chat.channel_id,
        WhatsAppChat.id != chat.id,
        WhatsAppChat.last_message_at.is_not(None),
        WhatsAppChat.blocked_at.is_(None),
    )


async def forward_targets(db: AsyncSession, chat: WhatsAppChat) -> Sequence[WhatsAppChat]:
    """Para onde encaminhar: as outras conversas do número (sem as bloqueadas), da mais recente
    para trás."""
    return (
        await db.scalars(
            _forward_query(chat)
            .order_by(WhatsAppChat.last_message_at.desc(), WhatsAppChat.id.desc())
            .limit(CHATS)
        )
    ).all()


async def can_forward(db: AsyncSession, chat: WhatsAppChat) -> bool:
    """Há para onde encaminhar (o Encaminhar do menu da mensagem), sem carregar a lista."""
    return bool(await db.scalar(select(_forward_query(chat).exists())))


# Painel lateral: dados, nome de exibição e o grupo ----------------------------------------------

NAME_MAX = 100
GROUP_PHOTOS = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}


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


async def _channel_of(db: AsyncSession, chat: WhatsAppChat) -> WhatsAppChannel:
    """O número da conversa (a chave estrangeira garante que existe)."""
    channel = await db.get(WhatsAppChannel, chat.channel_id)
    if channel is None:
        raise HTTPException(404, CHANNEL_NOT_FOUND)
    return channel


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
    """O nome que só o pessoal do TicketFlow vê (vazio volta ao nome do WhatsApp)."""
    name = value.strip() or None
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


# Cliente da conversa ---------------------------------------------------------------------------


async def chat_clients(db: AsyncSession, chat: WhatsAppChat) -> list[Client]:
    """O cliente da conversa: o escolhido no painel ou, sem ele, os do cadastro com o telefone da
    conversa individual (com e sem o nono dígito; mais de um, se o telefone se repete). O grupo
    sem escolha não tem cliente."""
    if chat.client_id is not None:
        client = await db.get(Client, chat.client_id)
        return [client] if client is not None else []
    phone = phone_of(chat)
    if phone is None:
        return []
    variants = sorted(doc.phone_variants(doc.normalize_phone(phone)))
    query = select(Client).where(or_(*(literal(v) == any_(Client.phones) for v in variants)))
    query = query.order_by(Client.name, Client.id)
    return list((await db.scalars(query)).all())


async def active_clients(db: AsyncSession) -> Sequence[Client]:
    """Os clientes que o painel oferece (os ativos, pelo nome)."""
    return (
        await db.scalars(select(Client).where(Client.is_active).order_by(Client.name, Client.id))
    ).all()


async def set_chat_client(
    db: AsyncSession,
    auth: Auth,
    request: Request | None,
    chat: WhatsAppChat,
    client_id: uuid.UUID | None,
) -> None:
    """Escolhe o cliente da conversa (None: volta ao do telefone). Só os responsáveis pelo
    número: é o que a assistente de IA pode citar ali (os chamados e os contatos dele)."""
    if not await is_manager(db, auth.user.id, chat.channel_id):
        raise HTTPException(403, NOT_CLIENT_MANAGER)
    client = None
    if client_id is not None:
        client = await db.scalar(select(Client).where(Client.public_id == client_id))
        if client is None:
            raise HTTPException(404, CLIENT_NOT_FOUND)
    if chat.client_id == (client.id if client else None):
        return
    before = await db.get(Client, chat.client_id) if chat.client_id else None
    chat.client_id = client.id if client else None
    record(
        db,
        "whatsapp_chat.client_linked",
        request=request,
        actor_user_id=auth.user.id,
        target_type="whatsapp_chat",
        target_id=chat.public_id,
        before={"client": str(before.public_id) if before else None},
        after={"client": str(client.public_id) if client else None},
    )
    await db.commit()


def phone_for_client(chat: WhatsAppChat) -> str | None:
    """O telefone da conversa individual como o cadastro de clientes guarda (só os dígitos, com o
    DDD, sem o 55); o de fora do Brasil, ou a conversa sem número, não tem."""
    phone = phone_of(chat)
    if phone is None or not phone.startswith("55"):
        return None
    digits = doc.normalize_phone(phone)
    return digits if doc.valid_phone(digits) else None


async def add_phone_to_client(
    db: AsyncSession, auth: Auth, request: Request | None, chat: WhatsAppChat, client_id: uuid.UUID
) -> Client:
    """Põe o telefone da conversa no cadastro do cliente (o atalho do painel, quando o número não
    bate com nenhum): daí em diante, a conversa é desse cliente. Só quem edita clientes."""
    if P.CLIENT_MANAGE not in auth.actor.permissions:
        raise HTTPException(403, NOT_CLIENT_EDITOR)
    phone = phone_for_client(chat)
    if phone is None:
        raise HTTPException(422, PHONE_NOT_ADDABLE)
    client = await db.scalar(
        select(Client).where(Client.public_id == client_id, Client.is_active).with_for_update()
    )
    if client is None:
        raise HTTPException(404, CLIENT_NOT_FOUND)
    if phone in client.phones:
        return client
    if len(client.phones) >= PHONES_MAX:
        raise HTTPException(422, TOO_MANY_PHONES)
    client.phones = [*client.phones, phone]
    record(
        db,
        "client.updated",
        request=request,
        actor_user_id=auth.user.id,
        target_type="client",
        target_id=client.public_id,
        after={"fields": ["phones"]},
    )
    await db.commit()
    return client


# Bloqueio --------------------------------------------------------------------------------------


async def is_manager(db: AsyncSession, user_id: int, channel_id: int) -> bool:
    """Responsável pelo número: bloqueia conversas (e vai decidir o acesso a elas, na fase 2)."""
    found = await db.scalar(
        select(WhatsAppChannelManager.user_id).where(
            WhatsAppChannelManager.channel_id == channel_id,
            WhatsAppChannelManager.user_id == user_id,
        )
    )
    return found is not None


async def block_chat(
    db: AsyncSession, auth: Auth, request: Request | None, chat: WhatsAppChat
) -> None:
    """Bloqueia a conversa no TicketFlow: some da lista e da busca de todos que atendem o número.
    O WhatsApp não muda: as mensagens continuam chegando e ficam guardadas."""
    if not await is_manager(db, auth.user.id, chat.channel_id):
        raise HTTPException(403, NOT_MANAGER)
    chat.blocked_at = datetime.now(UTC)
    chat.blocked_by_id = auth.user.id
    await db.execute(delete(WhatsAppUnread).where(WhatsAppUnread.chat_id == chat.id))
    record(
        db,
        "whatsapp_chat.blocked",
        request=request,
        actor_user_id=auth.user.id,
        target_type="whatsapp_chat",
        target_id=chat.public_id,
        after={"jid": chat.jid},
    )
    await db.commit()


async def blocked_chats(db: AsyncSession, channel: WhatsAppChannel) -> Sequence[WhatsAppChat]:
    """As conversas bloqueadas do número, as mais recentes primeiro (a administração do número)."""
    return (
        await db.scalars(
            select(WhatsAppChat)
            .where(WhatsAppChat.channel_id == channel.id, WhatsAppChat.blocked_at.is_not(None))
            .order_by(WhatsAppChat.blocked_at.desc())
        )
    ).all()


async def unblock_chat(
    db: AsyncSession,
    auth: Auth,
    request: Request | None,
    channel: WhatsAppChannel,
    chat_id: uuid.UUID,
) -> WhatsAppChat:
    """Desbloqueia (administração do número): a conversa volta à lista, com o que chegou."""
    chat = await db.scalar(
        select(WhatsAppChat).where(
            WhatsAppChat.public_id == chat_id, WhatsAppChat.channel_id == channel.id
        )
    )
    if chat is None:
        raise HTTPException(404, NOT_FOUND)
    chat.blocked_at = chat.blocked_by_id = None
    record(
        db,
        "whatsapp_chat.unblocked",
        request=request,
        actor_user_id=auth.user.id,
        target_type="whatsapp_chat",
        target_id=chat.public_id,
        before={"jid": chat.jid},
    )
    await db.commit()
    return chat


# Fixadas ----------------------------------------------------------------------------------------


async def pin(db: AsyncSession, user_id: int, chat: WhatsAppChat) -> None:
    """Fixa a conversa no topo da lista da pessoa, acima das que ela já tinha fixado."""
    top = await db.scalar(
        select(func.min(WhatsAppPin.position))
        .join(WhatsAppChat, WhatsAppChat.id == WhatsAppPin.chat_id)
        .where(WhatsAppPin.user_id == user_id, WhatsAppChat.channel_id == chat.channel_id)
    )
    await db.execute(
        insert(WhatsAppPin)
        .values(user_id=user_id, chat_id=chat.id, position=(top or 0) - 1)
        .on_conflict_do_nothing()
    )
    await db.commit()


async def is_pinned(db: AsyncSession, user_id: int, chat: WhatsAppChat) -> bool:
    found = await db.scalar(
        select(WhatsAppPin.chat_id).where(
            WhatsAppPin.user_id == user_id, WhatsAppPin.chat_id == chat.id
        )
    )
    return found is not None


async def unpin(db: AsyncSession, user_id: int, chat: WhatsAppChat) -> None:
    await db.execute(
        delete(WhatsAppPin).where(WhatsAppPin.user_id == user_id, WhatsAppPin.chat_id == chat.id)
    )
    await db.commit()


async def reorder_pins(db: AsyncSession, user_id: int, chat_ids: Sequence[uuid.UUID]) -> None:
    """A nova ordem das fixadas da pessoa (arrastando): a primeira da lista fica em cima. Só muda
    as que ela fixou; as outras da lista são ignoradas. Um UPDATE só, com a ordem num VALUES."""
    ids = list(dict.fromkeys(chat_ids))
    if not ids:
        return
    order = values(column("public_id", UUID), column("position", Integer), name="ordem").data(
        [(public_id, position) for position, public_id in enumerate(ids)]
    )
    await db.execute(
        update(WhatsAppPin)
        .where(
            WhatsAppPin.user_id == user_id,
            WhatsAppPin.chat_id == WhatsAppChat.id,
            WhatsAppChat.public_id == order.c.public_id,
        )
        .values(position=order.c.position)
        .execution_options(synchronize_session=False)
    )
    await db.commit()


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
    limit = limit or CHATS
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


async def _count_unread(
    db: AsyncSession, chat: WhatsAppChat, author_id: int | None = None, n: int = 1
) -> None:
    """`n` mensagens novas na conversa, não lidas para cada membro do grupo do número, menos quem
    as mandou (`author_id`): a do cliente, a de outra pessoa do TicketFlow e a do celular contam
    para todos os outros, como se cada um tivesse o seu número. A bloqueada não conta."""
    if chat.blocked_at:
        return
    team = select(WhatsAppChannel.team_id).where(WhatsAppChannel.id == chat.channel_id)
    members = select(TeamMember.user_id, literal(chat.id), literal(n)).where(
        TeamMember.team_id == team.scalar_subquery()
    )
    if author_id is not None:
        members = members.where(TeamMember.user_id != author_id)
    await db.execute(
        insert(WhatsAppUnread)
        .from_select(["user_id", "chat_id", "count"], members)
        .on_conflict_do_update(
            index_elements=["user_id", "chat_id"],
            set_={"count": WhatsAppUnread.count + n},
        )
    )


async def mark_unread(db: AsyncSession, chat: WhatsAppChat, user_id: int) -> None:
    """Marca como não lida para `user_id` (o painel): a conversa volta com o aviso na lista, como
    se uma mensagem tivesse chegado; as que já estavam por ler continuam contadas."""
    await db.execute(
        insert(WhatsAppUnread)
        .values(user_id=user_id, chat_id=chat.id, count=1)
        .on_conflict_do_nothing()
    )
    await db.commit()


async def mark_read(db: AsyncSession, chat: WhatsAppChat, user_id: int) -> bool:
    """A conversa lida por `user_id` (só para ela: as não lidas dos outros ficam). Devolve se
    havia não lidas."""
    result = await db.execute(
        delete(WhatsAppUnread).where(
            WhatsAppUnread.chat_id == chat.id, WhatsAppUnread.user_id == user_id
        )
    )
    if not result.rowcount:  # type: ignore[attr-defined]
        return False
    await db.commit()
    return True


# Envio ------------------------------------------------------------------------------------------


def new_wa_id() -> str:
    """Id da mensagem no formato do WhatsApp Web, gerado antes do envio: a cópia que a ponte
    devolve tem o mesmo id e não entra duas vezes."""
    return "3EB0" + secrets.token_hex(10).upper()


def signed(text: str, name: str) -> str:
    """O nome de quem respondeu em negrito na primeira linha (o cliente vê um número só)."""
    return f"*{name}:*\n{text}"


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
    if channel.sign_messages and message.author is not None and not message.forwarded:
        text = signed(text, message.author.display_name).rstrip()
    quoted = await _quoted(db, chat, message.reply_to_wa_id)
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
        )
    else:
        await bridge.send_text(
            channel.public_id,
            chat.jid,
            text,
            message.wa_id,
            quoted=quoted,
            forwarded=message.forwarded,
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
) -> WhatsAppMessage:
    """`reply_to`: a mensagem respondida (o id no TicketFlow), se for desta conversa. `wa_id`:
    o id já escolhido (o do `request_id` do MCP); se a mensagem já existe, volta ela, sem mandar
    de novo ao cliente (a que ficou `pending`, porque o processo caiu antes da ponte, vai para a
    fila; a tarefa não faz nada com a que já saiu)."""
    text = text.strip()
    if not text:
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
) -> list[WhatsAppMessage]:
    """Guarda os arquivos na pasta media e os põe na fila de envio, um por mensagem (a legenda e
    a resposta vão no primeiro). Sem limite de tamanho além do do WhatsApp: só a reserva de
    disco."""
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
            # Pelo tipo do arquivo: a figurinha vai como foto e a mensagem de voz, como áudio.
            kind=kind_for(message.mime_type) if message.media_path else message.kind,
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
    if not text:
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
    sent = signed(text, auth.user.display_name).rstrip() if channel.sign_messages else text
    await bridge.edit(channel.public_id, chat.jid, message.wa_id, sent)
    message.body = text
    message.edited_at = datetime.now(UTC)
    await db.commit()
    return message


# Os tipos que o navegador mostra na própria tela; o resto só baixa (um HTML ou SVG mandado pelo
# cliente nunca abre dentro do TicketFlow).
INLINE = {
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


async def media_messages(
    db: AsyncSession, chat: WhatsAppChat, kinds: Collection[str], limit: int = GALLERY
) -> Sequence[WhatsAppMessage]:
    return (
        await db.scalars(
            select(WhatsAppMessage)
            .where(
                WhatsAppMessage.chat_id == chat.id,
                WhatsAppMessage.kind.in_(kinds),
                WhatsAppMessage.media_path.is_not(None),
                WhatsAppMessage.deleted_at.is_(None),
            )
            .order_by(WhatsAppMessage.sent_at.desc(), WhatsAppMessage.id.desc())
            .limit(limit)
        )
    ).all()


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
    if text != message.body:
        message.body = text
        message.edited_at = datetime.now(UTC)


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
        elif kind == "connection" and event.get("state") in STATES:
            channel.state = event["state"]
            if channel.state == "connected":
                jobs.enqueue(db, "whatsapp.avatars", channel_id=channel.id)
            if event.get("phone"):
                channel.phone = str(event["phone"])
    await db.commit()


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
    folders = [media / kind / str(channel.public_id) for kind in ("in", "avatars", "auto")]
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
