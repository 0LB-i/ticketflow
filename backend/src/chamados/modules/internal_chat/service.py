"""Regras do chat interno: quem aparece (as pessoas ativas, sem o papel Cliente), as conversas de
duas pessoas e os canais dos grupos da organização, o envio de texto, de arquivos, de contatos e
da localização, a resposta, o encaminhamento, o apagar para todos, as mensagens fixadas, os ticks
(✓ enviada, ✓✓ chegou à tela da outra pessoa, ✓✓ azul lida; no canal, de todas as pessoas dele) e
as conversas fixadas.

Só as duas pessoas da conversa (ou as do grupo, no canal) veem as mensagens e os arquivos: cada
leitura passa por `get_peer` (a outra pessoa ou o canal) ou `message_for` (a mensagem de uma
conversa da pessoa).
"""

import hashlib
import mimetypes
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import (
    Integer,
    Select,
    Text,
    case,
    cast,
    column,
    func,
    literal,
    select,
    true,
    union_all,
    update,
    values,
)
from sqlalchemy.dialects.postgresql import UUID, aggregate_order_by, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from starlette.concurrency import run_in_threadpool

from chamados.core.permissions import CLIENT_ROLE, Actor
from chamados.core.text import LIKE_ESCAPE, contains_pattern
from chamados.modules.connections.service import agent_for
from chamados.modules.identity.models import User
from chamados.modules.internal_chat.models import InternalChat, InternalChatMember, InternalMessage
from chamados.modules.jobs import service as jobs
from chamados.modules.organization.models import Role, Team, TeamMember
from chamados.modules.whatsapp import service as whatsapp
from chamados.modules.whatsapp.messages import Upload, _copy, disk_ok, kind_for
from chamados.modules.whatsapp.service import (
    EPOCH,
    MAX_PINS,
    MAX_TEXT,
    NEW_MAX,
    Mention,
    Mentions,
    coordinates,
    pinned_query,
    pins_mark,
    pins_mark_columns,
    typed_contact,
)

# A conversa aberta: abre com as últimas FIRST; depois, PAGE a cada subida até o topo.
FIRST = 50
PAGE = 100
FOUND = 50  # mensagens achadas pela busca

PERSON_NOT_FOUND = "Pessoa não encontrada."
EMPTY = "Escreva a mensagem."
TOO_LONG = "A mensagem passou do limite de 4096 caracteres."
DISK_FULL = "Espaço em disco insuficiente para guardar o arquivo. Avise quem administra o servidor."
NO_FILE = "Arquivo não encontrado."
MESSAGE_NOT_FOUND = "Mensagem não encontrada."
ONLY_AUTHOR = "Só quem mandou a mensagem pode apagá-la."
NOT_EDITABLE = "Só dá para editar o texto de uma mensagem que você mandou."
EDIT_TOO_OLD = "Só dá para editar até 24 horas depois do envio."

# Editar: o texto, até 24 horas depois do envio (o WhatsApp deixa só 15 minutos).
EDIT_WINDOW = timedelta(hours=24)
NO_TARGET = "Escolha para quem encaminhar."
NO_PHONE = "Esta pessoa não tem telefone no cadastro."


def files_root(files_dir: Path) -> Path:
    """Os arquivos do chat interno: `FILES_DIR/chat/<conversa>/…`."""
    return files_dir / "chat"


# Pessoas e conversas ----------------------------------------------------------------------------


def _staff() -> Select[User]:
    """As pessoas que usam o chat: ativas, não excluídas e sem o papel Cliente."""
    return (
        select(User)
        .join(Role, Role.id == User.role_id)
        .where(User.is_active.is_(True), User.deleted_at.is_(None), Role.code != CLIENT_ROLE)
    )


# A outra ponta de uma conversa: a outra pessoa ou o canal de um grupo.
Peer = User | Team


async def get_person(db: AsyncSession, me: int, public_id: uuid.UUID | None) -> User:
    """A outra pessoa da conversa (nunca a própria)."""
    if public_id is None:
        raise HTTPException(404, PERSON_NOT_FOUND)
    user = await db.scalar(_staff().where(User.public_id == public_id, User.id != me))
    if user is None:
        raise HTTPException(404, PERSON_NOT_FOUND)
    return user


def _my_teams(me: int) -> Select[int]:
    """Os grupos ativos da pessoa: os canais dela."""
    return (
        select(TeamMember.team_id)
        .join(Team, Team.id == TeamMember.team_id)
        .where(TeamMember.user_id == me, Team.is_active.is_(True))
    )


async def get_peer(db: AsyncSession, me: int, public_id: uuid.UUID | None) -> Peer:
    """A outra ponta da conversa aberta: a outra pessoa ou o canal de um grupo da pessoa (o de um
    grupo em que ela não está é como se não existisse)."""
    if public_id is not None:
        user = await db.scalar(_staff().where(User.public_id == public_id, User.id != me))
        if user is not None:
            return user
        team = await db.scalar(
            select(Team).where(Team.public_id == public_id, Team.id.in_(_my_teams(me)))
        )
        if team is not None:
            return team
    raise HTTPException(404, PERSON_NOT_FOUND)


def peer_name(peer: Peer) -> str:
    return peer.name if isinstance(peer, Team) else peer.display_name


def _in_channel(team_id: Any) -> Select[User]:
    """Quem está no canal: as pessoas do chat (`_staff`) que estão no grupo, sem as integrações (o
    assistente de IA não lê o canal: com ele, as mensagens nunca ficariam azuis)."""
    return (
        _staff()
        .join(TeamMember, TeamMember.user_id == User.id)
        .where(TeamMember.team_id == team_id, User.is_integration.is_(False))
    )


async def channel_members(db: AsyncSession, team: Team) -> Sequence[User]:
    """As pessoas do canal, pelo nome (o topo da conversa)."""
    return (await db.scalars(_in_channel(team.id).order_by(User.display_name))).all()


async def display_names(db: AsyncSession, ids: set[int]) -> dict[int, str]:
    """O nome de cada pessoa (no canal: quem mandou e quem fixou as fixadas)."""
    rows = await db.execute(select(User.id, User.display_name).where(User.id.in_(ids)))
    return {user_id: name for user_id, name in rows}


def _pair(me: int, other: int) -> tuple[int, int]:
    return (me, other) if me < other else (other, me)


async def find_chat(db: AsyncSession, me: int, other: int) -> InternalChat | None:
    a, b = _pair(me, other)
    return await db.scalar(
        select(InternalChat).where(InternalChat.user_a_id == a, InternalChat.user_b_id == b)
    )


async def open_chat(db: AsyncSession, me: int, other: int) -> InternalChat:
    """A conversa das duas pessoas, criada na primeira vez (sem commit)."""
    a, b = _pair(me, other)
    await db.execute(insert(InternalChat).values(user_a_id=a, user_b_id=b).on_conflict_do_nothing())
    chat = await find_chat(db, me, other)
    if chat is None:  # impossível: acabou de ser inserida (ou já existia)
        raise HTTPException(500)
    await db.execute(
        insert(InternalChatMember)
        .values([{"chat_id": chat.id, "user_id": a}, {"chat_id": chat.id, "user_id": b}])
        .on_conflict_do_nothing()
    )
    return chat


async def find_channel(db: AsyncSession, team: Team) -> InternalChat | None:
    return await db.scalar(select(InternalChat).where(InternalChat.team_id == team.id))


async def open_channel(db: AsyncSession, team: Team) -> InternalChat:
    """O canal do grupo, criado na primeira vez (sem commit), com o lado de cada pessoa que está no
    grupo e ainda não tem o dela: quem entrou no grupo depois de mensagens já mandadas as vê (o
    histórico é de todos), mas só as de depois de entrar contam como não lidas. Roda a cada envio:
    o aviso do banco vai para todas as pessoas do canal."""
    await db.execute(insert(InternalChat).values(team_id=team.id).on_conflict_do_nothing())
    chat = await find_channel(db, team)
    if chat is None:  # impossível: acabou de ser inserida (ou já existia)
        raise HTTPException(500)
    before = func.coalesce(
        select(func.max(InternalMessage.id))
        .where(InternalMessage.chat_id == chat.id, InternalMessage.sent_at < TeamMember.added_at)
        .scalar_subquery(),
        0,
    )
    columns = ["chat_id", "user_id", "last_read_id", "last_delivered_id"]
    rows = _in_channel(team.id).with_only_columns(literal(chat.id), User.id, before, before)
    await db.execute(insert(InternalChatMember).from_select(columns, rows).on_conflict_do_nothing())
    return chat


async def chat_of(db: AsyncSession, me: int, peer: Peer) -> InternalChat | None:
    """A conversa com a pessoa ou o canal do grupo, se já existe."""
    if isinstance(peer, Team):
        return await find_channel(db, peer)
    return await find_chat(db, me, peer.id)


async def open_for(db: AsyncSession, me: int, peer: Peer) -> InternalChat:
    if isinstance(peer, Team):
        return await open_channel(db, peer)
    return await open_chat(db, me, peer.id)


def _sees(me: int) -> Any:
    """As conversas da pessoa: as de duas pessoas em que ela está e os canais dos grupos dela."""
    return (
        (InternalChat.user_a_id == me)
        | (InternalChat.user_b_id == me)
        | InternalChat.team_id.in_(_my_teams(me))
    )


async def member(db: AsyncSession, chat: InternalChat, user_id: int) -> InternalChatMember | None:
    return await db.scalar(
        select(InternalChatMember)
        .where(InternalChatMember.chat_id == chat.id, InternalChatMember.user_id == user_id)
        .execution_options(populate_existing=True)
    )


@dataclass
class Side:
    """O lado das outras pessoas no canal, para os ticks: o menor que elas leram e receberam (a
    mensagem fica azul quando todas leram). Sem `activity`: o assistente não está no canal."""

    last_read_id: int
    last_delivered_id: int
    activity: None = None


def _others_min(column: str, chat_id: Any, team_id: Any, me: int) -> Any:
    """No canal, o menor `last_read_id` (ou `last_delivered_id`) das outras pessoas dele
    (`_in_channel`). Com apelidos: dentro da consulta da lista, não se confunde com as tabelas
    dela."""
    side = aliased(InternalChatMember)
    user = aliased(User)
    role = aliased(Role)
    team_member = aliased(TeamMember)
    return (
        select(func.min(getattr(side, column)))
        .select_from(side)
        .join(user, user.id == side.user_id)
        .join(role, role.id == user.role_id)
        .join(team_member, (team_member.user_id == side.user_id) & (team_member.team_id == team_id))
        .where(
            side.chat_id == chat_id,
            side.user_id != me,
            user.is_active.is_(True),
            user.deleted_at.is_(None),
            role.code != CLIENT_ROLE,
            user.is_integration.is_(False),
        )
        .scalar_subquery()
    )


async def channel_side(db: AsyncSession, chat: InternalChat, me: int) -> Side | None:
    """O lado das outras pessoas no canal (Side); None sem mais ninguém nele."""
    read, delivered = (
        await db.execute(
            select(
                _others_min("last_read_id", chat.id, chat.team_id, me),
                _others_min("last_delivered_id", chat.id, chat.team_id, me),
            )
        )
    ).one()
    return None if read is None else Side(read, delivered)


@dataclass
class PersonRow:
    person: User
    chat: InternalChat | None
    last: InternalMessage | None
    unread: int
    pinned: bool
    status: str | None  # os ticks da última mensagem, quando é da própria pessoa
    position: int | None = None  # entre as fixadas (a ordem da lista com os canais, list_chats)


@dataclass
class ChannelRow:
    """O canal de um grupo da pessoa, na lista (como PersonRow)."""

    team: Team
    chat: InternalChat | None
    last: InternalMessage | None
    unread: int
    pinned: bool
    status: str | None
    position: int | None = None


@dataclass
class _People:
    """A consulta das pessoas da lista (sem a ordem) e as partes dela que a lista mostra."""

    query: Select[User]
    chat: Any
    message: Any
    mine: Any
    theirs: Any
    not_read: Any


def _last_and_unread(me: int) -> tuple[Any, Any, Any, Any]:
    """O que a lista mostra de cada conversa (InternalChat, na consulta da lista): o lado da
    pessoa, a última mensagem (por LATERAL, `last`, e a própria, `message`) e as não lidas."""
    mine = aliased(InternalChatMember)
    last = (
        select(InternalMessage.id)
        .where(InternalMessage.chat_id == InternalChat.id)
        .order_by(InternalMessage.id.desc())
        .limit(1)
        .lateral()
    )
    message = aliased(InternalMessage)
    not_read = (
        select(func.count())
        .select_from(InternalMessage)
        .where(
            InternalMessage.chat_id == InternalChat.id,
            InternalMessage.id > mine.last_read_id,
            InternalMessage.author_id != me,
            InternalMessage.deleted_at.is_(None),
        )
        .scalar_subquery()
    )
    return mine, last, message, not_read


def _people(me: int, unread: bool, search: str | None) -> _People:
    mine, last, message, not_read = _last_and_unread(me)
    theirs = aliased(InternalChatMember)
    query = (
        _staff()
        .outerjoin(
            InternalChat,
            (InternalChat.user_a_id == func.least(me, User.id))
            & (InternalChat.user_b_id == func.greatest(me, User.id)),
        )
        .outerjoin(mine, (mine.chat_id == InternalChat.id) & (mine.user_id == me))
        .outerjoin(theirs, (theirs.chat_id == InternalChat.id) & (theirs.user_id == User.id))
        .outerjoin(last, true())
        .outerjoin(message, message.id == last.c.id)
        .where(User.id != me)
    )
    if unread:
        query = query.where(not_read > 0)
    if search:
        term = func.unaccent(contains_pattern(search))
        query = query.where(
            func.unaccent(User.display_name).ilike(term, escape=LIKE_ESCAPE)
            | func.unaccent(User.full_name).ilike(term, escape=LIKE_ESCAPE)
        )
    return _People(query, InternalChat, message, mine, theirs, not_read)


async def list_people(
    db: AsyncSession,
    me: int,
    *,
    unread: bool = False,
    oldest_first: bool = False,
    search: str | None = None,
) -> list[PersonRow]:
    """Todas as pessoas do chat, menos a própria: as fixadas no topo (na ordem dela), depois as
    conversas da mais recente para trás (ou da mais antiga, `oldest_first`) e, por último, quem
    ainda não conversou, pelo nome. Cada uma com a última mensagem e as não lidas. `unread`: só
    as com mensagem não lida; `search`: pelo nome (sem diferença de acentos)."""
    p = _people(me, unread, search)
    recent = (
        InternalChat.last_message_at.asc() if oldest_first else InternalChat.last_message_at.desc()
    )
    query = p.query.add_columns(
        InternalChat, p.message, p.mine.pin_position, p.not_read, p.theirs
    ).order_by(p.mine.pin_position.asc().nulls_last(), recent.nulls_last(), User.display_name)
    rows = await db.execute(query)
    return [
        PersonRow(
            user,
            chat,
            last_message,
            count or 0,
            position is not None,
            status_of(last_message, other)
            if last_message is not None
            and last_message.author_id == me
            and last_message.deleted_at is None
            else None,
            position,
        )
        for user, chat, last_message, position, count, other in rows
    ]


@dataclass
class _Channels:
    """A consulta dos canais da lista (sem a ordem) e as partes dela que a lista mostra."""

    query: Select[Team]
    message: Any
    mine: Any
    not_read: Any
    read: Any
    delivered: Any


def _channels(me: int, unread: bool, search: str | None) -> _Channels:
    mine, last, message, not_read = _last_and_unread(me)
    query = (
        select(Team)
        .where(Team.id.in_(_my_teams(me)))
        .outerjoin(InternalChat, InternalChat.team_id == Team.id)
        .outerjoin(mine, (mine.chat_id == InternalChat.id) & (mine.user_id == me))
        .outerjoin(last, true())
        .outerjoin(message, message.id == last.c.id)
    )
    if unread:
        query = query.where(not_read > 0)
    if search:
        term = func.unaccent(contains_pattern(search))
        query = query.where(func.unaccent(Team.name).ilike(term, escape=LIKE_ESCAPE))
    read = _others_min("last_read_id", InternalChat.id, Team.id, me)
    delivered = _others_min("last_delivered_id", InternalChat.id, Team.id, me)
    return _Channels(query, message, mine, not_read, read, delivered)


async def list_channels(
    db: AsyncSession, me: int, *, unread: bool = False, search: str | None = None
) -> list[ChannelRow]:
    """Os canais dos grupos da pessoa, pelo nome, cada um com a última mensagem, as não lidas e os
    ticks dela (de todas as outras pessoas do canal)."""
    c = _channels(me, unread, search)
    query = c.query.add_columns(
        InternalChat, c.message, c.mine.pin_position, c.not_read, c.read, c.delivered
    ).order_by(Team.name)
    rows = await db.execute(query)
    return [
        ChannelRow(
            team,
            chat,
            last_message,
            count or 0,
            position is not None,
            status_of(last_message, Side(read, delivered) if read is not None else None)
            if last_message is not None
            and last_message.author_id == me
            and last_message.deleted_at is None
            else None,
            position,
        )
        for team, chat, last_message, position, count, read, delivered in rows
    ]


async def list_chats(
    db: AsyncSession,
    me: int,
    *,
    unread: bool = False,
    oldest_first: bool = False,
    search: str | None = None,
) -> list[PersonRow | ChannelRow]:
    """A lista da tela: as pessoas (list_people) e os canais (list_channels) juntos, na ordem de
    list_people: as fixadas no topo, depois as conversas da mais recente para trás (ou da mais
    antiga) e, por último, os canais e as pessoas sem mensagem, pelo nome."""
    rows: list[PersonRow | ChannelRow] = [
        *await list_channels(db, me, unread=unread, search=search),
        *await list_people(db, me, unread=unread, oldest_first=oldest_first, search=search),
    ]

    def order(row: PersonRow | ChannelRow) -> tuple[bool, int, bool, float]:
        at = row.chat.last_message_at if row.chat else None
        moment = at.timestamp() if at else 0.0
        return (
            row.position is None,
            row.position or 0,
            at is None,
            moment if oldest_first else -moment,
        )

    return sorted(rows, key=order)  # estável: sem mensagem, os canais e depois as pessoas


@dataclass
class ListState:
    """O que muda a lista: `rows`, a impressão das pessoas e dos canais (os de list_people e
    list_channels, com o que a lista mostra de cada um, da conversa e da última mensagem), e o
    resto do que ela mostra (a aba WhatsApp, com as não lidas dela, e as não lidas do chat
    interno)."""

    rows: str | None
    has_whatsapp: bool
    whatsapp_unread: int
    internal_unread: int


async def list_state(
    db: AsyncSession,
    actor: Actor,
    *,
    unread: bool = False,
    search: str | None = None,
) -> ListState:
    """Numa consulta só, sem montar a lista: a atualização dela (pelo aviso) compara a impressão e
    responde 204. A ordem não entra: ela vem do que entra (as fixadas e a última conversa)."""
    me = actor.user_id
    p = _people(me, unread, search)
    each = p.query.with_only_columns(
        User.id.label("id"),
        func.json_build_array(
            User.id,
            User.display_name,
            User.avatar_hash,
            User.job_title,
            p.chat.last_message_at,
            p.not_read,
            p.mine.pin_position,
            p.message.id,
            p.message.deleted_at,
            p.message.edited_at,
            p.theirs.last_read_id,
            p.theirs.last_delivered_id,
        ).label("row"),
    ).subquery()
    rows = select(
        func.md5(cast(func.json_agg(aggregate_order_by(each.c.row, each.c.id)), Text))
    ).scalar_subquery()
    c = _channels(me, unread, search)
    each_channel = c.query.with_only_columns(
        Team.id.label("id"),
        func.json_build_array(
            Team.id,
            Team.name,
            InternalChat.last_message_at,
            c.not_read,
            c.mine.pin_position,
            c.message.id,
            c.message.deleted_at,
            c.message.edited_at,
            c.message.author_id,
            c.read,
            c.delivered,
        ).label("row"),
    ).subquery()
    channels = select(
        func.md5(
            cast(func.json_agg(aggregate_order_by(each_channel.c.row, each_channel.c.id)), Text)
        )
    ).scalar_subquery()
    row = (
        await db.execute(
            select(
                rows,
                channels,
                whatsapp.visible(actor).exists(),
                whatsapp.unread_count(actor).scalar_subquery(),
                unread_count(me).scalar_subquery(),
            )
        )
    ).one()
    return ListState(f"{row[0]}-{row[1]}", bool(row[2]), row[3] or 0, row[4] or 0)


async def everyone(db: AsyncSession, me: int, *, but: int | None = None) -> Sequence[User]:
    """As pessoas para quem encaminhar: todas, menos a própria e `but` (a da conversa aberta)."""
    query = _staff().where(User.id != me).order_by(User.display_name)
    if but is not None:
        query = query.where(User.id != but)
    return (await db.scalars(query)).all()


async def mentions_of(db: AsyncSession, chosen: Sequence[tuple[str, str]]) -> list[Mention]:
    """Quem a pessoa marcou pela lista do @ (o nome como entrou no texto e o public_id): só as
    pessoas do chat. No texto fica o @ e o id da pessoa (`whatsapp.service.mark_mentions`)."""
    ids: dict[str, uuid.UUID] = {}
    for name, public_id in chosen:
        try:
            ids[name] = uuid.UUID(public_id)
        except ValueError:
            continue
    if not ids:
        return []
    users = {
        u.public_id: u.id
        for u in await db.scalars(_staff().where(User.public_id.in_(set(ids.values()))))
    }
    return [Mention(name, str(users[i])) for name, i in ids.items() if i in users]


async def search_messages(
    db: AsyncSession, me: int, search: str
) -> list[tuple[InternalMessage, User]]:
    """As mensagens das conversas da pessoa com o texto (sem diferença de acentos), das mais novas
    para trás, cada uma com a outra pessoa da conversa. Pelo índice trigram do texto sem acentos
    (internal_messages_body_trgm_idx, a mesma `immutable_unaccent` dos dois lados, migração 0006):
    com 300 mil mensagens, ~70 ms num texto comum e 0,4 ms num raro, contra ~350 ms lendo a
    tabela inteira."""
    other = case(
        (InternalChat.user_a_id == me, InternalChat.user_b_id), else_=InternalChat.user_a_id
    )
    term = func.immutable_unaccent(contains_pattern(search))
    rows = await db.execute(
        select(InternalMessage, User)
        .join(InternalChat, InternalChat.id == InternalMessage.chat_id)
        .join(User, User.id == other)
        .where(
            (InternalChat.user_a_id == me) | (InternalChat.user_b_id == me),
            InternalMessage.deleted_at.is_(None),
            func.immutable_unaccent(InternalMessage.body).ilike(term, escape=LIKE_ESCAPE),
        )
        .order_by(InternalMessage.id.desc())
        .limit(FOUND)
    )
    return [(message, user) for message, user in rows]


async def search_channel_messages(
    db: AsyncSession, me: int, search: str
) -> list[tuple[InternalMessage, Team]]:
    """Como search_messages, nos canais dos grupos da pessoa, cada uma com o grupo."""
    term = func.immutable_unaccent(contains_pattern(search))
    rows = await db.execute(
        select(InternalMessage, Team)
        .join(InternalChat, InternalChat.id == InternalMessage.chat_id)
        .join(Team, Team.id == InternalChat.team_id)
        .where(
            InternalChat.team_id.in_(_my_teams(me)),
            InternalMessage.deleted_at.is_(None),
            func.immutable_unaccent(InternalMessage.body).ilike(term, escape=LIKE_ESCAPE),
        )
        .order_by(InternalMessage.id.desc())
        .limit(FOUND)
    )
    return [(message, team) for message, team in rows]


async def search_chat(
    db: AsyncSession, chat: InternalChat | None, search: str
) -> Sequence[InternalMessage]:
    """A busca na conversa aberta (a lupa do topo dela): as mensagens dela com o texto, sem
    diferença de acentos, das mais novas para trás, sem as apagadas. Sem conversa, nenhuma."""
    if chat is None:
        return []
    term = func.immutable_unaccent(contains_pattern(search))
    query = (
        select(InternalMessage)
        .where(
            InternalMessage.chat_id == chat.id,
            InternalMessage.deleted_at.is_(None),
            func.immutable_unaccent(InternalMessage.body).ilike(term, escape=LIKE_ESCAPE),
        )
        .order_by(InternalMessage.id.desc())
        .limit(FOUND)
    )
    return (await db.scalars(query)).all()


def _shown(chat_id: Any, since: int | None, limit: int) -> Select[InternalMessage]:
    """As mensagens que a conversa aberta mostra, da mais nova para a mais antiga: as últimas
    `limit` ou, quando a pessoa carregou as anteriores, todas desde a mais antiga da tela
    (`since`)."""
    query = (
        select(InternalMessage)
        .where(InternalMessage.chat_id == chat_id)
        .order_by(InternalMessage.id.desc())
    )
    return query.where(InternalMessage.id >= since) if since is not None else query.limit(limit)


async def list_messages(
    db: AsyncSession, chat: InternalChat, *, since: int | None = None, limit: int = FIRST
) -> list[InternalMessage]:
    """As últimas `limit` mensagens, da mais antiga para a mais nova; com `since` (a mais antiga
    da tela, depois de carregar as anteriores), todas desde ela."""
    rows = (await db.scalars(_shown(chat.id, since, limit))).all()
    return list(reversed(rows))


async def has_older(
    db: AsyncSession, chat: InternalChat, messages: Sequence[InternalMessage]
) -> bool:
    """Há mensagens antes da primeira da tela: chegando ao topo, a conversa carrega mais."""
    if not messages:
        return False
    older = select(InternalMessage.id).where(
        InternalMessage.chat_id == chat.id, InternalMessage.id < messages[0].id
    )
    return await db.scalar(older.limit(1)) is not None


async def older_start(db: AsyncSession, chat: InternalChat, before: int, count: int = PAGE) -> int:
    """Carregar as anteriores: a mais antiga das `count` mensagens antes de `before` (a mais antiga
    da tela), de onde a conversa passa a ser mostrada."""
    older = (
        select(InternalMessage.id)
        .where(InternalMessage.chat_id == chat.id, InternalMessage.id < before)
        .order_by(InternalMessage.id.desc())
        .limit(count)
        .subquery()
    )
    first = await db.scalar(select(func.min(older.c.id)))
    return before if first is None else first


def version(
    messages: Sequence[InternalMessage],
    other: InternalChatMember | Side | None,
    pins: Sequence[InternalMessage] = (),
) -> str:
    """O que a conversa aberta mostra: muda com mensagem nova, com a apagada, com a editada (em
    microssegundos, como o banco conta), com os ticks e com as fixadas (`pins`, de toda a
    conversa). A atualização pelo aviso só troca a tela quando muda (current_version, a mesma
    conta no banco)."""
    last = messages[-1].id if messages else 0
    deleted = sum(1 for m in messages if m.deleted_at is not None)
    edited = max(
        ((m.edited_at - EPOCH) // timedelta(microseconds=1) for m in messages if m.edited_at),
        default=0,
    )
    read = other.last_read_id if other else 0
    delivered = other.last_delivered_id if other else 0
    activity = _activity_mark(other.activity if other else None)
    return f"{last}-{deleted}-{edited}-{read}-{delivered}-{activity}-{pins_mark(pins)}"


def _activity_mark(activity: str | None) -> str:
    """O andamento do assistente na versão (vai no endereço): uma impressão curta do texto."""
    if activity is None:
        return ""
    return hashlib.sha1(activity.encode(), usedforsecurity=False).hexdigest()[:8]


async def current_version(db: AsyncSession, me: int, peer: Peer, since: int | None = None) -> str:
    """A version() da conversa com `peer` (as últimas `FIRST` mensagens ou, com `since`, desde
    ela: list_messages; o que a outra pessoa leu e recebeu, ou, no canal, o menor das outras
    pessoas dele; o andamento do assistente), numa consulta só, sem carregar as mensagens."""

    if isinstance(peer, Team):
        where = InternalChat.team_id == peer.id
    else:
        a, b = _pair(me, peer.id)
        where = (InternalChat.user_a_id == a) & (InternalChat.user_b_id == b)
    chat = select(InternalChat.id).where(where).scalar_subquery()
    shown = _shown(chat, since, FIRST).subquery()

    def theirs(column: Any) -> Any:
        if isinstance(peer, Team):
            if column is InternalChatMember.activity:
                return literal(None, Text)
            return _others_min(column.key, chat, peer.id, me)
        return (
            select(column)
            .where(InternalChatMember.chat_id == chat, InternalChatMember.user_id == peer.id)
            .scalar_subquery()
        )

    last, deleted, edited, read, delivered, activity, pins, pinned = (
        await db.execute(
            select(
                func.max(shown.c.id),
                func.count(shown.c.deleted_at),
                func.floor(func.extract("epoch", func.max(shown.c.edited_at)) * 1_000_000),
                theirs(InternalChatMember.last_read_id),
                theirs(InternalChatMember.last_delivered_id),
                theirs(InternalChatMember.activity),
                *pins_mark_columns(InternalMessage, chat),
            )
        )
    ).one()
    mark = _activity_mark(activity)
    return (
        f"{last or 0}-{deleted}-{int(edited or 0)}-{read or 0}-{delivered or 0}-{mark}"
        f"-{pins}-{int(pinned or 0)}"
    )


def unread_count(me: int) -> Select[int]:
    """Quantas conversas têm mensagem não lida (o número na aba Interno). As telas a juntam à
    consulta da lista delas (`list_state`). Do canal de um grupo de que a pessoa saiu, não."""
    return (
        select(func.count(func.distinct(InternalMessage.chat_id)))
        .join(
            InternalChatMember,
            (InternalChatMember.chat_id == InternalMessage.chat_id)
            & (InternalChatMember.user_id == me),
        )
        .join(InternalChat, InternalChat.id == InternalMessage.chat_id)
        .where(
            InternalMessage.id > InternalChatMember.last_read_id,
            InternalMessage.author_id != me,
            InternalMessage.deleted_at.is_(None),
            InternalChat.team_id.is_(None) | InternalChat.team_id.in_(_my_teams(me)),
        )
    )


def _newest(chat_id: object) -> object:
    return (
        select(func.max(InternalMessage.id))
        .where(InternalMessage.chat_id == chat_id)
        .scalar_subquery()
    )


async def mark_delivered(db: AsyncSession, me: int) -> None:
    """O chat interno aberto na tela da pessoa: tudo o que chegou para ela vira ✓✓."""
    newest = _newest(InternalChatMember.chat_id)
    result = await db.execute(
        update(InternalChatMember)
        .where(InternalChatMember.user_id == me, InternalChatMember.last_delivered_id < newest)
        .values(last_delivered_id=newest)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount:  # type: ignore[attr-defined]
        await db.commit()


async def mark_read(db: AsyncSession, chat: InternalChat, me: int) -> None:
    """A conversa aberta: tudo lido (os ticks azuis do outro lado)."""
    newest = _newest(chat.id)
    result = await db.execute(
        update(InternalChatMember)
        .where(
            InternalChatMember.chat_id == chat.id,
            InternalChatMember.user_id == me,
            InternalChatMember.last_read_id < newest,
        )
        .values(
            last_read_id=newest,
            last_delivered_id=func.greatest(InternalChatMember.last_delivered_id, newest),
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount:  # type: ignore[attr-defined]
        await db.commit()


async def first_new(db: AsyncSession, chat: InternalChat, me: int) -> tuple[int, int] | None:
    """Onde a pessoa parou de ler, antes de abrir a conversa (mark_read): a primeira mensagem da
    outra pessoa depois da última lida (até `NEW_MAX` acima do fim) e quantas são; as apagadas não
    contam, como em `unread_count`. None: nenhuma."""
    last_read = select(InternalChatMember.last_read_id).where(
        InternalChatMember.chat_id == chat.id, InternalChatMember.user_id == me
    )
    unread = select(InternalMessage.id).where(
        InternalMessage.chat_id == chat.id,
        InternalMessage.id > last_read.scalar_subquery(),
        InternalMessage.author_id != me,
        InternalMessage.deleted_at.is_(None),
    )
    count = await db.scalar(select(func.count()).select_from(unread.subquery()))
    if not count:
        return None
    first = await db.scalar(
        unread.order_by(InternalMessage.id.desc()).offset(min(count, NEW_MAX) - 1).limit(1)
    )
    return (first, count) if first is not None else None


def status_of(message: InternalMessage, other: InternalChatMember | Side | None) -> str:
    """Os ticks de uma mensagem da pessoa, pelo que a outra já leu ou recebeu (no canal, todas as
    outras: Side)."""
    if other is not None and other.last_read_id >= message.id:
        return "read"
    if other is not None and other.last_delivered_id >= message.id:
        return "delivered"
    return "sent"


# Envio, resposta, encaminhamento e apagar ------------------------------------------------------


async def send(
    db: AsyncSession,
    root: Path,
    me: int,
    other: Peer,
    text: str,
    uploads: Sequence[Upload] = (),
    reply_to: int | None = None,
    mentions: Mentions | None = None,
) -> list[InternalMessage]:
    """O texto, ou os arquivos (um por mensagem, a legenda no primeiro), para a outra pessoa ou no
    canal do grupo (`other`). `reply_to`: a mensagem
    respondida, se for desta conversa e não estiver apagada (senão, vai sem a resposta).
    `mentions`: quem o texto marca com @ (`mentions_of`)."""
    text = text.strip()
    if len(text) > MAX_TEXT:
        raise HTTPException(422, TOO_LONG)
    if not text and not uploads:
        raise HTTPException(422, EMPTY)
    if uploads and not disk_ok(root):
        raise HTTPException(507, DISK_FULL)
    chat = await open_for(db, me, other)
    replied = await db.get(InternalMessage, reply_to) if reply_to else None
    if replied is None or replied.chat_id != chat.id or replied.deleted_at is not None:
        replied = None
    now = datetime.now(UTC)
    messages = []
    if uploads:
        for i, upload in enumerate(uploads):
            name = Path(upload.name or "arquivo").name[:200] or "arquivo"
            mime = (
                upload.content_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
            )
            relative = Path(str(chat.public_id)) / f"{uuid.uuid4().hex}-{name}"
            size = await run_in_threadpool(_copy, upload.file, root / relative)
            messages.append(
                InternalMessage(
                    chat_id=chat.id,
                    author_id=me,
                    kind=kind_for(mime),
                    body=text if i == 0 and text else None,
                    mentions=mentions if i == 0 and text else None,
                    file_name=name,
                    media_path=str(relative),
                    mime_type=mime,
                    file_size=size,
                    reply_to_id=replied.id if i == 0 and replied else None,
                    sent_at=now,
                )
            )
    else:
        messages.append(
            InternalMessage(
                chat_id=chat.id,
                author_id=me,
                body=text,
                mentions=mentions,
                reply_to_id=replied.id if replied else None,
                sent_at=now,
            )
        )
    db.add_all(messages)
    chat.last_message_at = now
    await _ask_agent(db, me, other, chat, messages)
    await db.commit()
    return messages


# A tarefa que leva a mensagem ao assistente de IA e grava a resposta (`internal_chat.agent`).
AGENT_TASK = "internal_chat.agent_reply"
# 30 s e 2 min depois (`jobs.retry_delay`): quem pergunta não fica esperando meia hora.
AGENT_ATTEMPTS = 3


async def _ask_agent(
    db: AsyncSession, me: int, other: Peer, chat: InternalChat, messages: list[InternalMessage]
) -> None:
    """A mensagem para uma integração com o assistente ligado (tela Conexões externas) vira a
    tarefa que pede a resposta, na mesma transação. Só a de uma pessoa: duas integrações não
    ficam respondendo uma à outra. No canal, não: o assistente não está nele."""
    if isinstance(other, Team) or not other.is_integration:
        return
    if await agent_for(db, other.id) is None:
        return
    if await db.scalar(select(User.is_integration).where(User.id == me)):
        return
    await db.flush()
    jobs.enqueue(
        db,
        AGENT_TASK,
        group_key=f"internal_chat.agent:{chat.id}",
        max_attempts=AGENT_ATTEMPTS,
        message_ids=[m.id for m in messages],
    )


async def _send_one(db: AsyncSession, me: int, other: Peer, **fields: object) -> InternalMessage:
    chat = await open_for(db, me, other)
    message = InternalMessage(chat_id=chat.id, author_id=me, **fields)
    db.add(message)
    chat.last_message_at = datetime.now(UTC)
    await db.commit()
    return message


async def send_location(
    db: AsyncSession, me: int, other: Peer, latitude: str, longitude: str
) -> InternalMessage:
    """A localização atual de quem envia (o navegador dá as coordenadas)."""
    lat, lng = coordinates(latitude, longitude)
    return await _send_one(db, me, other, kind="location", latitude=lat, longitude=lng)


async def send_contact(
    db: AsyncSession,
    me: int,
    other: Peer,
    *,
    person_id: uuid.UUID | None = None,
    name: str = "",
    phone: str = "",
) -> InternalMessage:
    """Um contato: uma pessoa do TicketFlow com telefone no cadastro (`person_id`) ou o digitado
    (o nome e o telefone)."""
    if person_id is not None:
        person = await db.scalar(_staff().where(User.public_id == person_id))
        if person is None or not person.phone:
            raise HTTPException(422, NO_PHONE)
        name, phone = person.display_name, person.phone
    name, digits = typed_contact(name, phone)
    return await _send_one(db, me, other, kind="contact", body=name, contact_phone=digits)


async def message_for(
    db: AsyncSession, me: int, message_id: int
) -> tuple[InternalMessage, InternalChat]:
    """Uma mensagem de uma conversa da pessoa (a de outra conversa, ou do canal de um grupo em que
    ela não está, é como se não existisse)."""
    message = await db.get(InternalMessage, message_id)
    chat = (
        await db.scalar(select(InternalChat).where(InternalChat.id == message.chat_id, _sees(me)))
        if message
        else None
    )
    if message is None or chat is None:
        raise HTTPException(404, MESSAGE_NOT_FOUND)
    return message, chat


def can_edit(message: InternalMessage, me: int, now: datetime | None = None) -> bool:
    return (
        message.author_id == me
        and message.kind == "text"
        and message.deleted_at is None
        and (now or datetime.now(UTC)) - message.sent_at <= EDIT_WINDOW
    )


async def edit_message(db: AsyncSession, me: int, message_id: int, text: str) -> InternalMessage:
    """Edita o texto de uma mensagem que a pessoa mandou (até 24 horas depois do envio)."""
    message, _ = await message_for(db, me, message_id)
    if message.deleted_at is not None:
        raise HTTPException(404, MESSAGE_NOT_FOUND)
    if message.author_id != me or message.kind != "text":
        raise HTTPException(403, NOT_EDITABLE)
    text = text.strip()
    if not text:
        raise HTTPException(422, EMPTY)
    if len(text) > MAX_TEXT:
        raise HTTPException(422, TOO_LONG)
    if datetime.now(UTC) - message.sent_at > EDIT_WINDOW:
        raise HTTPException(422, EDIT_TOO_OLD)
    if text != message.body:
        message.body = text
        message.edited_at = datetime.now(UTC)
        await db.commit()
    return message


async def delete_message(db: AsyncSession, root: Path, me: int, message_id: int) -> InternalChat:
    """Apaga para todos (só quem mandou): o texto e o arquivo saem, fica o aviso. O arquivo só sai
    do disco quando nenhuma outra mensagem (encaminhada) aponta para ele."""
    message, chat = await message_for(db, me, message_id)
    if message.author_id != me:
        raise HTTPException(403, ONLY_AUTHOR)
    if message.deleted_at is not None:
        return chat
    path = message.media_path
    message.deleted_at = datetime.now(UTC)
    _clear_pin(message)
    message.kind = "text"
    message.body = message.file_name = message.media_path = message.mime_type = None
    message.file_size = message.latitude = message.longitude = message.contact_phone = None
    await db.flush()
    if path:
        others = await db.scalar(
            select(func.count())
            .select_from(InternalMessage)
            .where(InternalMessage.media_path == path)
        )
        if not others:
            (root / path).unlink(missing_ok=True)
    await db.commit()
    return chat


async def forward(db: AsyncSession, me: int, message_id: int, targets: Sequence[uuid.UUID]) -> int:
    """Encaminha a mensagem (o texto ou o arquivo, com a legenda) para cada pessoa escolhida;
    o arquivo não é copiado: a nova mensagem aponta para o mesmo. Devolve quantas foram."""
    message, _ = await message_for(db, me, message_id)
    if message.deleted_at is not None:
        raise HTTPException(404, MESSAGE_NOT_FOUND)
    ids = list(dict.fromkeys(targets))
    users = (await db.scalars(_staff().where(User.public_id.in_(ids), User.id != me))).all()
    if not users:
        raise HTTPException(422, NO_TARGET)
    now = datetime.now(UTC)
    for user in users:
        chat = await open_chat(db, me, user.id)
        db.add(
            InternalMessage(
                chat_id=chat.id,
                author_id=me,
                kind=message.kind,
                body=message.body,
                mentions=message.mentions,
                file_name=message.file_name,
                media_path=message.media_path,
                mime_type=message.mime_type,
                file_size=message.file_size,
                latitude=message.latitude,
                longitude=message.longitude,
                contact_phone=message.contact_phone,
                forwarded=True,
                sent_at=now,
            )
        )
        chat.last_message_at = now
    await db.commit()
    return len(users)


# Fixar mensagens --------------------------------------------------------------------------------


def _clear_pin(message: InternalMessage) -> None:
    message.pinned_at = message.pinned_until = message.pinned_by_id = None


def pinned(message: InternalMessage) -> bool:
    """Fixada agora (a do prazo vencido já não está)."""
    return message.pinned_until is not None and message.pinned_until > datetime.now(UTC)


async def pinned_messages(db: AsyncSession, chat: InternalChat) -> list[InternalMessage]:
    """As fixadas da conversa (a faixa no topo dela), da fixada por último para trás."""
    return list((await db.scalars(pinned_query(InternalMessage, chat.id).limit(MAX_PINS))).all())


async def pin_message(db: AsyncSession, me: int, message_id: int, seconds: int) -> InternalChat:
    """Fixa a mensagem no topo da conversa, para as duas pessoas, por `seconds` (0: desafixa).
    Com MAX_PINS fixadas, a fixada há mais tempo sai, como no WhatsApp."""
    message, chat = await message_for(db, me, message_id)
    if message.deleted_at is not None:
        raise HTTPException(404, MESSAGE_NOT_FOUND)
    if not seconds:
        _clear_pin(message)
    else:
        now = datetime.now(UTC)
        message.pinned_at = now
        message.pinned_until = now + timedelta(seconds=seconds)
        message.pinned_by_id = me
        others = await db.scalars(
            pinned_query(InternalMessage, chat.id).where(InternalMessage.id != message.id)
        )
        for old in list(others)[MAX_PINS - 1 :]:
            _clear_pin(old)
    await db.commit()
    return chat


def message_file(root: Path, message: InternalMessage) -> Path:
    """O arquivo de uma mensagem, só dentro da pasta do chat interno."""
    if not message.media_path:
        raise HTTPException(404, NO_FILE)
    base = root.resolve()
    path = (base / message.media_path).resolve()
    if not path.is_relative_to(base) or not path.is_file():
        raise HTTPException(404, NO_FILE)
    return path


# Fixadas ----------------------------------------------------------------------------------------


async def pin(db: AsyncSession, me: int, other: Peer) -> None:
    """Fixa a conversa com a pessoa (ou o canal) no topo da lista, acima das já fixadas."""
    chat = await open_for(db, me, other)
    top = await db.scalar(
        select(func.min(InternalChatMember.pin_position)).where(InternalChatMember.user_id == me)
    )
    await db.execute(
        update(InternalChatMember)
        .where(InternalChatMember.chat_id == chat.id, InternalChatMember.user_id == me)
        .values(pin_position=(top or 0) - 1)
        .execution_options(synchronize_session=False)
    )
    await db.commit()


async def unpin(db: AsyncSession, me: int, other: Peer) -> None:
    chat = await chat_of(db, me, other)
    if chat is None:
        return
    await db.execute(
        update(InternalChatMember)
        .where(InternalChatMember.chat_id == chat.id, InternalChatMember.user_id == me)
        .values(pin_position=None)
        .execution_options(synchronize_session=False)
    )
    await db.commit()


async def reorder_pins(db: AsyncSession, me: int, people_ids: Sequence[uuid.UUID]) -> None:
    """A nova ordem das fixadas (arrastando), pelas pessoas e pelos grupos dos canais: a primeira
    fica em cima. Só muda as conversas que a pessoa fixou. Um UPDATE só, com a ordem num VALUES
    (a conversa pelo par ou pelo grupo)."""
    ids = list(dict.fromkeys(people_ids))
    if not ids:
        return
    order = values(column("public_id", UUID), column("position", Integer), name="ordem").data(
        [(public_id, position) for position, public_id in enumerate(ids)]
    )
    people = select(User.public_id.label("public_id"), InternalChat.id.label("chat_id")).join(
        InternalChat,
        (InternalChat.user_a_id == func.least(me, User.id))
        & (InternalChat.user_b_id == func.greatest(me, User.id)),
    )
    channels = select(Team.public_id, InternalChat.id).join(
        InternalChat, InternalChat.team_id == Team.id
    )
    peers = union_all(people.where(User.id != me), channels).subquery("conversas")
    await db.execute(
        update(InternalChatMember)
        .where(
            InternalChatMember.user_id == me,
            InternalChatMember.pin_position.is_not(None),
            InternalChatMember.chat_id == peers.c.chat_id,
            peers.c.public_id == order.c.public_id,
        )
        .values(pin_position=order.c.position)
        .execution_options(synchronize_session=False)
    )
    await db.commit()
