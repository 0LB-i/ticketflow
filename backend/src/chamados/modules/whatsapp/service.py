"""Regras do chat do WhatsApp: quem vê cada número, a lista e as mensagens das conversas, o cliente
da conversa, o bloqueio, as fixadas e as não lidas. O resto fica ao lado, em messages (o envio,
com o nome de quem respondeu), tags, panel, ingest (o que chega da ponte) e channels (a
administração dos números).

Acesso: os membros do grupo do número veem e respondem todas as conversas dele. Os responsáveis
(`whatsapp_channel_managers`) vão decidir o acesso a cada conversa (fase 2).
"""

import hashlib
import re
import uuid
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple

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
    tuple_,
    update,
    values,
)
from sqlalchemy.dialects.postgresql import UUID, aggregate_order_by, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from chamados.core.permissions import Actor, P
from chamados.core.text import LIKE_ESCAPE, contains_pattern
from chamados.modules.audit.service import record
from chamados.modules.clients import documents as doc
from chamados.modules.clients.models import Client
from chamados.modules.identity.deps import Auth
from chamados.modules.organization.models import TeamMember
from chamados.modules.whatsapp.models import (
    WhatsAppChannel,
    WhatsAppChannelManager,
    WhatsAppChat,
    WhatsAppChatTag,
    WhatsAppMessage,
    WhatsAppMute,
    WhatsAppPin,
    WhatsAppTag,
    WhatsAppUnread,
)

MAX_TEXT = 4096
# A conversa aberta: abre com as últimas FIRST; depois, PAGE a cada subida até o topo.
FIRST = 50
PAGE = 100
CHATS = 300  # conversas na lista

NOT_FOUND = "Conversa não encontrada."
NO_ACCESS = "Você não tem acesso a este número do WhatsApp."
EMPTY = "Escreva a mensagem."
TOO_LONG = "A mensagem passou do limite de 4096 caracteres."
CHANNEL_NOT_FOUND = "Número do WhatsApp não encontrado."
DISK_FULL = "Espaço em disco insuficiente para guardar o arquivo. Avise quem administra o servidor."
NAME_TOO_LONG = "O nome passou do limite de 100 caracteres."
NAME_MAX = 100
NOT_MANAGER = "Só os responsáveis pelo número bloqueiam conversas."
NOT_CLIENT_MANAGER = "Só os responsáveis pelo número escolhem o cliente da conversa."
CLIENT_NOT_FOUND = "Cliente não encontrado."
NOT_CLIENT_EDITOR = "Sem permissão para editar clientes."
PHONE_NOT_ADDABLE = "Só o telefone do Brasil, com o DDD, entra no cadastro do cliente."
TOO_MANY_PHONES = "O cliente já tem 20 telefones."
PHONES_MAX = 20  # como no cadastro (clients.router.ClientIn.phones)
LOCATION_INVALID = "Não foi possível obter a localização."
CONTACT_REQUIRED = "Escolha um contato ou informe o nome e o telefone."
CONTACT_PHONE_INVALID = "Informe o telefone do contato com o código do país e o DDD."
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


async def _channel_of(db: AsyncSession, chat: WhatsAppChat) -> WhatsAppChannel:
    """O número da conversa (a chave estrangeira garante que existe)."""
    channel = await db.get(WhatsAppChannel, chat.channel_id)
    if channel is None:
        raise HTTPException(404, CHANNEL_NOT_FOUND)
    return channel


# Leitura ----------------------------------------------------------------------------------------


def muted(user_id: Any, chat_id: Any) -> Any:
    """A conversa está silenciada por `user_id` agora (sem prazo, ou ainda no prazo)."""
    return (
        select(WhatsAppMute.chat_id)
        .where(
            WhatsAppMute.chat_id == chat_id,
            WhatsAppMute.user_id == user_id,
            WhatsAppMute.until.is_(None) | (WhatsAppMute.until > func.now()),
        )
        .exists()
    )


def unread_count(actor: Actor) -> Select[int]:
    """Quantas conversas dos números da pessoa têm mensagem que ela não leu (o número na aba
    WhatsApp); as bloqueadas e as que ela silenciou não contam. As telas a juntam à consulta da
    lista delas (`list_state`)."""
    return (
        select(func.count())
        .select_from(WhatsAppUnread)
        .join(WhatsAppChat, WhatsAppChat.id == WhatsAppUnread.chat_id)
        .join(WhatsAppChannel, WhatsAppChannel.id == WhatsAppChat.channel_id)
        .where(
            WhatsAppUnread.user_id == actor.user_id,
            WhatsAppChannel.team_id.in_(actor.teams),
            WhatsAppChat.blocked_at.is_(None),
            ~muted(actor.user_id, WhatsAppChat.id),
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
    muted: bool = False  # silenciada pela pessoa da lista: as não lidas em cinza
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
    """As `CHATS` conversas da página (só a tabela das conversas), com a posição das fixadas, as
    não lidas de `user_id` e se ela a silenciou; com `tag`, só as que têm a etiqueta; com
    `groups`, só os grupos (a etiqueta Grupos, fixa)."""
    page = (
        select(
            WhatsAppChat.id,
            WhatsAppChat.last_message_at,
            WhatsAppPin.position,
            func.coalesce(WhatsAppUnread.count, 0).label("unread"),
            muted(user_id, WhatsAppChat.id).label("muted"),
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
        select(
            WhatsAppChat,
            message,
            top.c.position,
            top.c.unread,
            top.c.muted,
            _tags_json(chat_id=top.c.id),
        )
        .select_from(top)
        .join(WhatsAppChat, WhatsAppChat.id == top.c.id)
        .outerjoin(last, true())
        .outerjoin(message, message.id == last.c.id)
        .order_by(*_list_order(top.c.position, top.c.last_message_at, top.c.id, oldest_first))
    )
    if only is not None:
        query = query.where(top.c.id.in_(only))
    return [
        ChatRow(chat, msg, position is not None, unread, silenced, _tag_views(tags))
        for chat, msg, position, unread, silenced, tags in await db.execute(query)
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
            top.c.muted,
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


async def search_chat(
    db: AsyncSession, chat: WhatsAppChat, search: str
) -> Sequence[WhatsAppMessage]:
    """A busca na conversa aberta (a lupa do topo dela): as mensagens dela com o texto, sem
    diferença de acentos, das mais novas para trás, sem as apagadas."""
    term = func.immutable_unaccent(contains_pattern(search))
    query = (
        select(WhatsAppMessage)
        .where(
            WhatsAppMessage.chat_id == chat.id,
            WhatsAppMessage.deleted_at.is_(None),
            func.immutable_unaccent(WhatsAppMessage.body).ilike(term, escape=LIKE_ESCAPE),
        )
        .order_by(WhatsAppMessage.sent_at.desc(), WhatsAppMessage.id.desc())
        .limit(FOUND)
    )
    return (await db.scalars(query)).all()


def _position() -> Any:
    """A ordem da conversa: quando a mensagem foi mandada e, no mesmo instante, o id."""
    return tuple_(WhatsAppMessage.sent_at, WhatsAppMessage.id)


async def _key(
    db: AsyncSession, chat: WhatsAppChat, message_id: int
) -> tuple[datetime, int] | None:
    """Onde a mensagem fica na ordem da conversa. None: não é desta conversa (ou sumiu)."""
    row = (
        await db.execute(
            select(WhatsAppMessage.sent_at, WhatsAppMessage.id).where(
                WhatsAppMessage.chat_id == chat.id, WhatsAppMessage.id == message_id
            )
        )
    ).first()
    return (row.sent_at, row.id) if row else None


def _shown(
    chat: WhatsAppChat, since: tuple[datetime, int] | None, limit: int
) -> Select[WhatsAppMessage]:
    """As mensagens que a conversa aberta mostra, da mais nova para a mais antiga: as últimas
    `limit` ou, quando a pessoa carregou as anteriores, todas desde a mais antiga da tela
    (`since`, a ordem dela)."""
    query = (
        select(WhatsAppMessage)
        .where(WhatsAppMessage.chat_id == chat.id)
        .order_by(WhatsAppMessage.sent_at.desc(), WhatsAppMessage.id.desc())
    )
    return query.where(_position() >= since) if since else query.limit(limit)


async def list_messages(
    db: AsyncSession,
    chat: WhatsAppChat,
    *,
    after: int | None = None,
    since: int | None = None,
    limit: int = FIRST,
) -> list[WhatsAppMessage]:
    """As últimas `limit` mensagens, da mais antiga para a mais nova; com `after`, só as que
    chegaram depois desse id (a atualização da conversa aberta); com `since` (a mais antiga da
    tela, depois de carregar as anteriores), todas desde ela."""
    query = _shown(chat, await _key(db, chat, since) if since is not None else None, limit)
    if after is not None:
        query = query.where(WhatsAppMessage.id > after)
    rows = (await db.scalars(query)).all()
    return list(reversed(rows))


async def has_older(
    db: AsyncSession, chat: WhatsAppChat, messages: Sequence[WhatsAppMessage]
) -> bool:
    """Há mensagens antes da primeira da tela: chegando ao topo, a conversa carrega mais."""
    if not messages:
        return False
    first = messages[0]
    older = select(WhatsAppMessage.id).where(
        WhatsAppMessage.chat_id == chat.id, _position() < (first.sent_at, first.id)
    )
    return await db.scalar(older.limit(1)) is not None


async def older_start(
    db: AsyncSession, chat: WhatsAppChat, before: int, count: int = PAGE
) -> int | None:
    """Carregar as anteriores: a mais antiga das `count` mensagens antes de `before` (a mais antiga
    da tela), de onde a conversa passa a ser mostrada. None: `before` não é desta conversa."""
    key = await _key(db, chat, before)
    if key is None:
        return None
    older = (
        select(WhatsAppMessage.id, WhatsAppMessage.sent_at)
        .where(WhatsAppMessage.chat_id == chat.id, _position() < key)
        .order_by(WhatsAppMessage.sent_at.desc(), WhatsAppMessage.id.desc())
        .limit(count)
        .subquery()
    )
    first = await db.scalar(select(older.c.id).order_by(older.c.sent_at, older.c.id).limit(1))
    return before if first is None else first


def version(messages: Sequence[WhatsAppMessage], pins: Sequence[WhatsAppMessage] = ()) -> str:
    """O que a conversa aberta mostra: muda com mensagem nova, com os ticks, com o arquivo que
    terminou de baixar, com a apagada, com a editada, com as reações e com as fixadas (`pins`, de
    toda a conversa). A atualização da conversa aberta só troca a tela quando muda
    (current_version, a mesma conta no banco)."""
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
    reacted = max(
        ((m.reacted_at - EPOCH) // timedelta(microseconds=1) for m in messages if m.reacted_at),
        default=0,
    )
    return f"{last}-{ticks}-{files}-{deleted}-{edited}-{reacted}-{pins_mark(pins)}"


async def current_version(db: AsyncSession, chat: WhatsAppChat, since: int | None = None) -> str:
    """A version() das mensagens que a conversa mostra (as últimas `FIRST` ou, com `since`, desde
    ela: list_messages), sem carregá-las."""
    key = await _key(db, chat, since) if since is not None else None
    shown = _shown(chat, key, FIRST).subquery()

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
                func.floor(func.extract("epoch", func.max(shown.c.reacted_at)) * 1_000_000),
                *pins_mark_columns(WhatsAppMessage, chat.id),
            )
        )
    ).one()
    last, ticks, files, deleted, edited, reacted, pins, pinned = row
    return (
        f"{last or 0}-{int(ticks or 0)}-{files}-{deleted}-{int(edited or 0)}-{int(reacted or 0)}"
        f"-{pins}-{int(pinned or 0)}"
    )


# Mensagens fixadas (nas duas abas) ------------------------------------------------------------

# Por 24 horas, 7 dias ou 30 dias, como no WhatsApp (em segundos, como a ponte manda e recebe); até
# MAX_PINS por conversa: fixar mais uma tira a fixada há mais tempo.
PIN_SECONDS = (86400, 604800, 2592000)
PIN_DEFAULT = 604800
MAX_PINS = 3
PIN_DURATION = "Escolha por quanto tempo fixar."


def pin_seconds(value: str) -> int:
    """A duração escolhida na janela Fixar, em segundos ("0": desafixar); outra, 422."""
    if value == "0":
        return 0
    if not (value.isascii() and value.isdigit()) or int(value) not in PIN_SECONDS:
        raise HTTPException(422, PIN_DURATION)
    return int(value)


def pinned_query(model: Any, chat_id: Any) -> Select[Any]:
    """As fixadas que valem na conversa, da fixada por último para trás. Serve às duas tabelas
    (WhatsAppMessage e InternalMessage têm as mesmas colunas `pinned_*`)."""
    return (
        select(model)
        .where(model.chat_id == chat_id, model.pinned_until > func.now())
        .order_by(model.pinned_at.desc(), model.id.desc())
    )


def pins_mark(pins: Sequence[Any]) -> str:
    """As fixadas na versão da conversa aberta: quantas e a fixada por último (em microssegundos,
    como o banco conta). Desafixar e vencer o prazo tiram uma; fixar mais uma muda a última."""
    newest = max((m.pinned_at for m in pins), default=None)
    micros = (newest - EPOCH) // timedelta(microseconds=1) if newest else 0
    return f"{len(pins)}-{micros}"


def pins_mark_columns(model: Any, chat_id: Any) -> tuple[Any, Any]:
    """A pins_mark() no banco (current_version): quantas (até MAX_PINS, as que a conversa mostra)
    e a fixada por último."""
    active = (model.chat_id == chat_id, model.pinned_until > func.now())
    count = select(func.least(func.count(), MAX_PINS)).where(*active).scalar_subquery()
    newest = (
        select(func.floor(func.extract("epoch", func.max(model.pinned_at)) * 1_000_000))
        .where(*active)
        .scalar_subquery()
    )
    return count, newest


def pinned(message: Any) -> bool:
    """Fixada agora (a do prazo vencido já não está). Serve às duas tabelas, como pinned_query."""
    return message.pinned_until is not None and message.pinned_until > datetime.now(UTC)


async def unpin_oldest(db: AsyncSession, message: Any, clear: Callable[[Any], None]) -> None:
    """`message` acabou de ser fixada: com MAX_PINS fixadas na conversa, a fixada há mais tempo
    sai (`clear` a desafixa, do jeito de cada tabela), como no WhatsApp. Serve às duas tabelas."""
    model = type(message)
    others = await db.scalars(pinned_query(model, message.chat_id).where(model.id != message.id))
    for old in list(others)[MAX_PINS - 1 :]:
        clear(old)


async def pinned_messages(db: AsyncSession, chat: WhatsAppChat) -> list[WhatsAppMessage]:
    """As fixadas da conversa (a faixa no topo dela), da fixada por último para trás."""
    return list((await db.scalars(pinned_query(WhatsAppMessage, chat.id).limit(MAX_PINS))).all())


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


# Marcar com @ (a lista do @ no campo de escrever, nas duas abas): o que fica no texto depois do @
# (os dígitos do jid, como o WhatsApp manda; no chat interno, o id da pessoa) → o jid (no interno,
# nenhum) e o nome que a tela mostra no lugar (`whatsapp_text`).
Mentions = dict[str, dict[str, str | None]]
MENTION_JID = re.compile(r"\d+@(?:s\.whatsapp\.net|lid)")


class Mention(NamedTuple):
    name: str  # como entrou no texto, depois do @
    key: str  # o que fica no texto no lugar do nome
    jid: str | None = None


def mark_mentions(text: str, chosen: Iterable[Mention]) -> tuple[str, Mentions | None]:
    """Troca no texto o @Nome de cada um que a pessoa escolheu na lista do @ pelo @ com a chave e
    devolve quem ficou marcado. O nome apagado do texto não marca ninguém; os mais compridos
    primeiro (o @Ana Lima não vira a marca da Ana seguida de "Lima")."""
    mentions: Mentions = {}
    for m in sorted(chosen, key=lambda m: len(m.name), reverse=True):
        text, found = re.subn(re.escape("@" + m.name) + r"(?!\w)", "@" + m.key, text)
        if found:
            mentions[m.key] = {"jid": m.jid, "name": m.name}
    return text, mentions or None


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


async def contact_chats(
    db: AsyncSession, chat: WhatsAppChat, messages: Sequence[WhatsAppMessage]
) -> dict[str, WhatsAppChat]:
    """As conversas do número com os contatos mandados nas mensagens da tela (o telefone do
    contato, com e sem o nono dígito), pelo telefone; a bloqueada fica de fora. O botão
    Conversar do contato abre a conversa, ou a janela de nova conversa, sem ela."""
    jids: dict[str, str] = {}
    for m in messages:
        if m.kind == "contact" and m.contact_phone and not m.deleted_at:
            digits = m.contact_phone
            br = digits.startswith("55") and len(digits) in (12, 13)
            for v in {"55" + v for v in doc.phone_variants(digits[2:])} if br else {digits}:
                jids[f"{v}@s.whatsapp.net"] = m.contact_phone
    if not jids:
        return {}
    rows = await db.scalars(
        select(WhatsAppChat).where(
            WhatsAppChat.channel_id == chat.channel_id,
            WhatsAppChat.jid.in_(jids),
            WhatsAppChat.blocked_at.is_(None),
        )
    )
    return {jids[c.jid]: c for c in rows}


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


# Silenciadas ------------------------------------------------------------------------------------

# Por 8 horas, 1 semana ou sempre (0), como no WhatsApp (em segundos).
MUTE_SECONDS = (28800, 604800, 0)
MUTE_DURATION = "Escolha por quanto tempo silenciar."


def mute_seconds(value: str) -> int:
    """A duração escolhida na janela de silenciar (só as do WhatsApp)."""
    seconds = int(value) if value.isascii() and value.isdigit() else -1
    if seconds not in MUTE_SECONDS:
        raise HTTPException(422, MUTE_DURATION)
    return seconds


async def mute(db: AsyncSession, user_id: int, chat: WhatsAppChat, seconds: int) -> None:
    """Silencia a conversa para a pessoa por `seconds` (0: sempre); silenciar de novo troca o
    prazo."""
    until = datetime.now(UTC) + timedelta(seconds=seconds) if seconds else None
    await db.execute(
        insert(WhatsAppMute)
        .values(user_id=user_id, chat_id=chat.id, until=until)
        .on_conflict_do_update(index_elements=["user_id", "chat_id"], set_={"until": until})
    )
    await db.commit()


async def unmute(db: AsyncSession, user_id: int, chat: WhatsAppChat) -> None:
    await db.execute(
        delete(WhatsAppMute).where(WhatsAppMute.user_id == user_id, WhatsAppMute.chat_id == chat.id)
    )
    await db.commit()


# Não lidas --------------------------------------------------------------------------------------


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


async def mark_read(db: AsyncSession, chat: WhatsAppChat, user_id: int) -> int:
    """A conversa lida por `user_id` (só para ela: as não lidas dos outros ficam). Devolve
    quantas ela não tinha lido (0: nenhuma)."""
    count = await db.scalar(
        delete(WhatsAppUnread)
        .where(WhatsAppUnread.chat_id == chat.id, WhatsAppUnread.user_id == user_id)
        .returning(WhatsAppUnread.count)
    )
    if not count:
        return 0
    await db.commit()
    return int(count)


async def unread_of(db: AsyncSession, chat: WhatsAppChat, user_id: int) -> int:
    """Quantas mensagens da conversa `user_id` não leu, sem marcar como lidas (a pré-carga)."""
    count = await db.scalar(
        select(WhatsAppUnread.count).where(
            WhatsAppUnread.chat_id == chat.id, WhatsAppUnread.user_id == user_id
        )
    )
    return count or 0


# A linha das não lidas fica, no máximo, tantas mensagens acima do fim; e, quando a conversa abre
# carregando até ela, com tantas já lidas acima.
NEW_MAX = 200
NEW_CONTEXT = 3


async def first_new(db: AsyncSession, chat: WhatsAppChat, user_id: int, count: int) -> int | None:
    """Onde a pessoa parou de ler: a mais antiga das `count` últimas mensagens que não são dela
    (as dela não contam como não lidas, `_count_unread`), até `NEW_MAX`."""
    if count <= 0:
        return None
    return await db.scalar(
        select(WhatsAppMessage.id)
        .where(
            WhatsAppMessage.chat_id == chat.id,
            ~WhatsAppMessage.from_me | WhatsAppMessage.author_id.is_distinct_from(user_id),
        )
        .order_by(WhatsAppMessage.sent_at.desc(), WhatsAppMessage.id.desc())
        .offset(min(count, NEW_MAX) - 1)
        .limit(1)
    )
