"""Regras das listas de implantação.

- **Quem vê:** a lista pessoal, só o dono; a de um grupo, os membros do grupo. Os outros recebem
  404, como se ela não existisse.
- **Quem mexe:** quem vê muda o nome, os status, as colunas, as linhas e as células.
- **Quem muda de quem é e apaga:** quem criou, o dono da pessoal e o supervisor do grupo.
- **Status:** cada lista tem os seus; a lista nova já vem com os padrão (`DEFAULT_STATUSES`).
  Apagar um status esvazia as células que o usavam.
- **Linhas:** um cliente ativo do cadastro (uma vez só por lista) ou um nome livre.

Não há API nem auditoria por enquanto, como na agenda. Cada mudança atualiza o `updated_at`
da lista; a célula guarda quem a mudou por último e quando.
"""

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from chamados.core.permissions import Actor
from chamados.modules.clients.models import Client, label_of
from chamados.modules.identity.deps import Auth
from chamados.modules.identity.models import User
from chamados.modules.implementations.models import (
    COLORS,
    FREE_COLOR,
    KINDS,
    ImplementationCell,
    ImplementationColumn,
    ImplementationList,
    ImplementationRow,
    ImplementationStatus,
)
from chamados.modules.organization.models import Team

NAME_MAX = 120
STATUS_MAX = 40
COLUMN_MAX = 60
LABEL_MAX = 120
VALUE_MAX = 200
# A largura que se dá a uma coluna arrastando a borda, em pixels.
WIDTH_MIN, WIDTH_MAX = 48, 800

# Os status com que a lista nova começa: a chave do texto (implantacoes.statusPadrao.*, no idioma
# de quem cria) e a cor.
DEFAULT_STATUSES = (
    ("pendente", "red"),
    ("andamento", "blue"),
    ("parcial", "amber"),
    ("ok", "green"),
    ("naoSeAplica", "gray"),
)


@dataclass
class Summary:
    """Uma lista na tela inicial: o grupo (vazio na pessoal), as linhas e as colunas."""

    list: ImplementationList
    team_name: str | None
    rows: int
    columns: int


def _visible(actor: Actor) -> ColumnElement[bool]:
    return or_(
        ImplementationList.owner_id == actor.user_id,
        ImplementationList.team_id.in_(actor.teams),
    )


def can_manage(actor: Actor, lst: ImplementationList) -> bool:
    """Muda de quem é a lista e a apaga."""
    return (
        lst.created_by == actor.user_id
        or lst.owner_id == actor.user_id
        or (lst.team_id is not None and lst.team_id in actor.supervises)
    )


async def owner_teams(db: AsyncSession, auth: Auth) -> list[Team]:
    """Os grupos ativos da pessoa, que podem ser donos de uma lista, pelo nome."""
    if not auth.actor.teams:
        return []
    rows = await db.scalars(
        select(Team).where(Team.id.in_(auth.actor.teams), Team.is_active).order_by(Team.name)
    )
    return list(rows)


async def list_lists(db: AsyncSession, auth: Auth) -> list[Summary]:
    """As listas que a pessoa vê, as mexidas por último primeiro."""
    row_count = (
        select(func.count())
        .where(ImplementationRow.list_id == ImplementationList.id)
        .correlate(ImplementationList)
        .scalar_subquery()
    )
    column_count = (
        select(func.count())
        .where(ImplementationColumn.list_id == ImplementationList.id)
        .correlate(ImplementationList)
        .scalar_subquery()
    )
    result = await db.execute(
        select(ImplementationList, Team.name, row_count, column_count)
        .outerjoin(Team, Team.id == ImplementationList.team_id)
        .where(_visible(auth.actor))
        .order_by(ImplementationList.updated_at.desc(), ImplementationList.id.desc())
    )
    return [Summary(lst, team, r, c) for lst, team, r, c in result]


async def get(db: AsyncSession, auth: Auth, public_id: str) -> ImplementationList:
    try:
        key = uuid.UUID(public_id)
    except ValueError:
        raise HTTPException(404, "Lista não encontrada.") from None
    found = await db.scalar(
        select(ImplementationList).where(ImplementationList.public_id == key, _visible(auth.actor))
    )
    if found is None:
        raise HTTPException(404, "Lista não encontrada.")
    return found


async def team_public(db: AsyncSession, lst: ImplementationList) -> tuple[str, str] | None:
    """O grupo dono da lista (id público e nome); nenhum na pessoal."""
    if lst.team_id is None:
        return None
    row = (await db.execute(select(Team.public_id, Team.name).where(Team.id == lst.team_id))).one()
    return str(row.public_id), row.name


def _text(value: str, maximum: int, empty: str, too_long: str) -> str:
    text = value.strip()
    if not text:
        raise HTTPException(422, empty)
    if len(text) > maximum:
        raise HTTPException(422, too_long)
    return text


def _name(value: str) -> str:
    return _text(
        value,
        NAME_MAX,
        "Informe o nome da lista.",
        "O nome da lista pode ter até 120 caracteres.",
    )


async def _team(
    db: AsyncSession, auth: Auth, public_id: str | None, keep: int | None = None
) -> int | None:
    """O grupo escolhido como dono (vazio: a lista é da pessoa); só um grupo ativo dela. O grupo
    atual da lista (`keep`) continua valendo, mesmo se foi desativado."""
    if not public_id:
        return None
    try:
        key = uuid.UUID(public_id)
    except ValueError:
        raise HTTPException(422, "Grupo inválido.") from None
    team_id, active = (
        await db.execute(select(Team.id, Team.is_active).where(Team.public_id == key))
    ).one_or_none() or (None, False)
    if team_id is not None and team_id == keep:
        return team_id
    if team_id is None or not active or team_id not in auth.actor.teams:
        raise HTTPException(422, "Grupo inválido.")
    return team_id


async def create(
    db: AsyncSession,
    auth: Auth,
    name: str,
    team: str | None,
    initial: Sequence[tuple[str, str]],
) -> ImplementationList:
    """A lista nova, com os status iniciais (`initial`: nome e cor, já no idioma da pessoa)."""
    team_id = await _team(db, auth, team)
    lst = ImplementationList(
        # Já com o id público: a tela vai para a lista nova logo depois.
        public_id=uuid.uuid4(),
        name=_name(name),
        team_id=team_id,
        owner_id=None if team_id else auth.user.id,
        created_by=auth.user.id,
    )
    db.add(lst)
    await db.flush()
    db.add_all(
        ImplementationStatus(list_id=lst.id, name=status, color=color, position=position)
        for position, (status, color) in enumerate(initial)
    )
    await db.commit()
    return lst


async def edit(
    db: AsyncSession, auth: Auth, lst: ImplementationList, name: str, team: str | None
) -> None:
    """Muda o nome e, se mudou, de quem é (só quem pode, `can_manage`). Confere tudo antes de
    mudar a lista: nada a desfazer."""
    name = _name(name)
    team_id = await _team(db, auth, team, keep=lst.team_id)
    owner_id = None if team_id else auth.user.id
    changes_owner = (team_id, owner_id) != (lst.team_id, lst.owner_id)
    if changes_owner and not can_manage(auth.actor, lst):
        raise HTTPException(403, "Só quem criou a lista ou o supervisor do grupo muda o dono.")
    lst.name, lst.team_id, lst.owner_id = name, team_id, owner_id
    lst.updated_at = func.now()
    await db.commit()


async def remove(db: AsyncSession, auth: Auth, lst: ImplementationList) -> None:
    if not can_manage(auth.actor, lst):
        raise HTTPException(403, "Só quem criou a lista ou o supervisor do grupo a apaga.")
    await db.delete(lst)
    await db.commit()


async def touch(db: AsyncSession, lst: ImplementationList) -> None:
    """Cada mudança na grade conta como mexer na lista (a ordem da tela inicial)."""
    await db.execute(
        update(ImplementationList)
        .where(ImplementationList.id == lst.id)
        .values(updated_at=func.now())
    )
    await db.commit()


# A grade -----------------------------------------------------------------------------------------


@dataclass
class Row:
    """Uma linha da grade: o nome curto (o nome fantasia do cliente, se houver) e o completo."""

    id: int
    label: str
    full_label: str
    is_client: bool
    inactive: bool


@dataclass
class Cell:
    status_id: int | None
    value: str | None
    updated_by: str
    updated_at: datetime


@dataclass
class Grid:
    statuses: list[ImplementationStatus]
    columns: list[ImplementationColumn]
    rows: list[Row]
    cells: dict[tuple[int, int], Cell]


async def statuses(db: AsyncSession, lst: ImplementationList) -> list[ImplementationStatus]:
    rows = await db.scalars(
        select(ImplementationStatus)
        .where(ImplementationStatus.list_id == lst.id)
        .order_by(ImplementationStatus.position, ImplementationStatus.id)
    )
    return list(rows)


async def columns(db: AsyncSession, lst: ImplementationList) -> list[ImplementationColumn]:
    rows = await db.scalars(
        select(ImplementationColumn)
        .where(ImplementationColumn.list_id == lst.id)
        .order_by(ImplementationColumn.position, ImplementationColumn.id)
    )
    return list(rows)


async def rows(db: AsyncSession, lst: ImplementationList) -> list[Row]:
    """As linhas em ordem alfabética, sem diferença de acentos e maiúsculas."""
    short = func.coalesce(Client.trade_name, Client.name, ImplementationRow.label, Client.city)
    result = await db.execute(
        select(
            ImplementationRow.id,
            ImplementationRow.label,
            Client.id.label("client"),
            Client.name,
            Client.trade_name,
            Client.city,
            Client.state,
            Client.is_active,
        )
        .outerjoin(Client, Client.id == ImplementationRow.client_id)
        .where(ImplementationRow.list_id == lst.id)
        .order_by(func.lower(func.unaccent(short)), ImplementationRow.id)
    )
    found = []
    for r in result:
        if r.client is None:
            found.append(Row(r.id, r.label, r.label, is_client=False, inactive=False))
        else:
            full = label_of(r.name, r.trade_name, r.city, r.state)
            found.append(Row(r.id, r.trade_name or full, full, True, not r.is_active))
    return found


def _cell_query() -> Any:
    return select(ImplementationCell, User.display_name).join(
        User, User.id == ImplementationCell.updated_by
    )


async def grid(db: AsyncSession, lst: ImplementationList) -> Grid:
    result = await db.execute(
        _cell_query()
        .join(ImplementationRow, ImplementationRow.id == ImplementationCell.row_id)
        .where(ImplementationRow.list_id == lst.id)
    )
    cells = {
        (c.row_id, c.column_id): Cell(c.status_id, c.value, name, c.updated_at)
        for c, name in result
    }
    return Grid(await statuses(db, lst), await columns(db, lst), await rows(db, lst), cells)


async def _row(db: AsyncSession, lst: ImplementationList, row_id: int) -> ImplementationRow:
    row = await db.scalar(
        select(ImplementationRow).where(
            ImplementationRow.id == row_id, ImplementationRow.list_id == lst.id
        )
    )
    if row is None:
        raise HTTPException(404, "Linha não encontrada.")
    return row


async def _column(
    db: AsyncSession, lst: ImplementationList, column_id: int
) -> ImplementationColumn:
    column = await db.scalar(
        select(ImplementationColumn).where(
            ImplementationColumn.id == column_id, ImplementationColumn.list_id == lst.id
        )
    )
    if column is None:
        raise HTTPException(404, "Coluna não encontrada.")
    return column


async def _status(
    db: AsyncSession, lst: ImplementationList, status_id: int
) -> ImplementationStatus:
    status = await db.scalar(
        select(ImplementationStatus).where(
            ImplementationStatus.id == status_id, ImplementationStatus.list_id == lst.id
        )
    )
    if status is None:
        raise HTTPException(404, "Status não encontrado.")
    return status


async def set_cell(
    db: AsyncSession,
    auth: Auth,
    lst: ImplementationList,
    row_id: int,
    column_id: int,
    value: str,
) -> tuple[ImplementationColumn, Cell | None]:
    """Grava a célula: o id de um status da lista (coluna de status) ou o texto (de texto).
    Vazio apaga a célula. Devolve a coluna e a célula como ficou, para a tela redesenhá-la."""
    await _row(db, lst, row_id)
    column = await _column(db, lst, column_id)
    value = value.strip()
    values: dict[str, Any]
    if column.kind == "status":
        status_id = None
        if value:
            # Só 0-9 (o isdigit() aceita "²", que o int() recusa) e cabe no bigint.
            if not (value.isascii() and value.isdigit() and len(value) < 19):
                raise HTTPException(404, "Status não encontrado.")
            status_id = (await _status(db, lst, int(value))).id
        values = {"status_id": status_id, "value": None}
    else:
        if len(value) > VALUE_MAX:
            raise HTTPException(422, "O texto da célula pode ter até 200 caracteres.")
        values = {"status_id": None, "value": value or None}
    key = {"row_id": row_id, "column_id": column_id}
    if values["status_id"] is None and values["value"] is None:
        await db.execute(
            delete(ImplementationCell).where(
                ImplementationCell.row_id == row_id, ImplementationCell.column_id == column_id
            )
        )
    else:
        changes = {**values, "updated_by": auth.user.id, "updated_at": func.now()}
        await db.execute(
            insert(ImplementationCell)
            .values(**key, **changes)
            .on_conflict_do_update(index_elements=list(key), set_=changes)
        )
    await touch(db, lst)
    found = (
        await db.execute(
            _cell_query().where(
                ImplementationCell.row_id == row_id, ImplementationCell.column_id == column_id
            )
        )
    ).one_or_none()
    if found is None:
        return column, None
    cell, name = found
    return column, Cell(cell.status_id, cell.value, name, cell.updated_at)


Ordered = type[ImplementationColumn] | type[ImplementationStatus]


async def reorder(
    db: AsyncSession, lst: ImplementationList, model: Ordered, ids: Sequence[int]
) -> None:
    """A ordem nova das colunas ou dos status (arrastados na janela): `ids` são todos os da lista,
    na ordem. Se a lista mudou nesse meio tempo (outra pessoa acrescentou ou apagou), recusa."""
    items: list[Any] = list(await db.scalars(select(model).where(model.list_id == lst.id)))
    if sorted(ids) != sorted(item.id for item in items):
        raise HTTPException(422, "A lista mudou enquanto você arrastava. Tente de novo.")
    by_id = {item.id: item for item in items}
    for position, item_id in enumerate(ids):
        by_id[item_id].position = position
    await touch(db, lst)


async def next_position(db: AsyncSession, lst: ImplementationList, model: Ordered) -> int:
    last = await db.scalar(select(func.max(model.position)).where(model.list_id == lst.id))
    return 0 if last is None else last + 1


# As colunas --------------------------------------------------------------------------------------


def column_name(value: str) -> str:
    return _text(
        value,
        COLUMN_MAX,
        "Informe o nome da coluna.",
        "O nome da coluna pode ter até 60 caracteres.",
    )


async def add_column(db: AsyncSession, lst: ImplementationList, name: str, kind: str) -> None:
    if kind not in KINDS:
        raise HTTPException(422, "Tipo de coluna inválido.")
    position = await next_position(db, lst, ImplementationColumn)
    db.add(
        ImplementationColumn(list_id=lst.id, name=column_name(name), kind=kind, position=position)
    )
    await touch(db, lst)


async def rename_column(
    db: AsyncSession, lst: ImplementationList, column_id: int, name: str
) -> None:
    column = await _column(db, lst, column_id)
    column.name = column_name(name)
    await touch(db, lst)


async def resize_column(
    db: AsyncSession, lst: ImplementationList, column_id: int, width: int | None
) -> None:
    """A largura da coluna, dada arrastando a borda do cabeçalho; vazia, volta a acompanhar o
    conteúdo (o duplo clique na borda)."""
    column = await _column(db, lst, column_id)
    if width is not None and not WIDTH_MIN <= width <= WIDTH_MAX:
        raise HTTPException(422, "Largura inválida.")
    column.width = width
    await touch(db, lst)


async def remove_column(db: AsyncSession, lst: ImplementationList, column_id: int) -> None:
    """Apaga a coluna e as células dela (pelo ON DELETE CASCADE)."""
    await db.delete(await _column(db, lst, column_id))
    await touch(db, lst)


# Os status ---------------------------------------------------------------------------------------


def _status_values(name: str, color: str) -> tuple[str, str]:
    color = color.strip().lower()
    if color not in COLORS and not re.fullmatch(FREE_COLOR, color):
        raise HTTPException(422, "Cor inválida.")
    status = _text(
        name,
        STATUS_MAX,
        "Informe o nome do status.",
        "O nome do status pode ter até 40 caracteres.",
    )
    return status, color


async def add_status(db: AsyncSession, lst: ImplementationList, name: str, color: str) -> None:
    name, color = _status_values(name, color)
    position = await next_position(db, lst, ImplementationStatus)
    db.add(ImplementationStatus(list_id=lst.id, name=name, color=color, position=position))
    await touch(db, lst)


async def edit_status(
    db: AsyncSession, lst: ImplementationList, status_id: int, name: str, color: str
) -> None:
    status = await _status(db, lst, status_id)
    status.name, status.color = _status_values(name, color)
    await touch(db, lst)


async def remove_status(db: AsyncSession, lst: ImplementationList, status_id: int) -> None:
    """Apaga o status; as células com ele ficam vazias (pelo ON DELETE CASCADE)."""
    await db.delete(await _status(db, lst, status_id))
    await touch(db, lst)


# As linhas ---------------------------------------------------------------------------------------


async def clients_to_add(db: AsyncSession, lst: ImplementationList) -> list[tuple[str, str]]:
    """Os clientes ativos que ainda não são linhas da lista (id público e nome), pelo nome."""
    taken = select(ImplementationRow.client_id).where(
        ImplementationRow.list_id == lst.id, ImplementationRow.client_id.is_not(None)
    )
    found = await db.scalars(
        select(Client)
        .where(Client.is_active, Client.id.not_in(taken))
        .order_by(
            func.lower(func.unaccent(func.coalesce(Client.trade_name, Client.name, Client.city))),
            Client.id,
        )
    )
    return [(str(c.public_id), c.trade_name or c.label) for c in found]


def row_label(value: str) -> str:
    return _text(
        value,
        LABEL_MAX,
        "Informe o nome da linha.",
        "O nome da linha pode ter até 120 caracteres.",
    )


async def add_rows(
    db: AsyncSession, lst: ImplementationList, clients: Sequence[str], labels: str
) -> int:
    """Acrescenta os clientes escolhidos (ativos; os que já estão na lista ficam como estão) e um
    nome livre por linha de `labels` (os repetidos, uma vez só). Devolve quantas linhas entraram."""
    if not clients and not labels.strip():
        raise HTTPException(422, "Escolha um cliente ou escreva um nome.")
    keys = set()
    for public_id in clients:
        try:
            keys.add(uuid.UUID(public_id))
        except ValueError:
            raise HTTPException(422, "Cliente inválido.") from None
    client_ids = list(
        await db.scalars(select(Client.id).where(Client.public_id.in_(keys), Client.is_active))
    )
    if len(client_ids) != len(keys):
        raise HTTPException(422, "Cliente inválido.")
    existing = set(
        await db.scalars(
            select(ImplementationRow.label).where(
                ImplementationRow.list_id == lst.id, ImplementationRow.label.is_not(None)
            )
        )
    )
    names = []
    for line in labels.splitlines():
        if line.strip():
            name = row_label(line)
            if name not in existing:
                existing.add(name)
                names.append(name)
    added = 0
    if client_ids:
        result = await db.execute(
            insert(ImplementationRow)
            .values([{"list_id": lst.id, "client_id": c} for c in client_ids])
            .on_conflict_do_nothing()
            .returning(ImplementationRow.id)
        )
        added += len(result.all())
    db.add_all(ImplementationRow(list_id=lst.id, label=name) for name in names)
    added += len(names)
    await touch(db, lst)
    return added


async def rename_row(db: AsyncSession, lst: ImplementationList, row_id: int, label: str) -> None:
    row = await _row(db, lst, row_id)
    if row.client_id is not None:
        raise HTTPException(422, "A linha de um cliente leva o nome do cadastro.")
    name = row_label(label)
    # O mesmo nome livre uma vez só, como no add_rows.
    taken = await db.scalar(
        select(ImplementationRow.id).where(
            ImplementationRow.list_id == lst.id,
            ImplementationRow.label == name,
            ImplementationRow.id != row.id,
        )
    )
    if taken is not None:
        raise HTTPException(422, "Já há uma linha com esse nome.")
    row.label = name
    await touch(db, lst)


async def remove_row(db: AsyncSession, lst: ImplementationList, row_id: int) -> None:
    """Apaga a linha e as células dela (pelo ON DELETE CASCADE)."""
    await db.delete(await _row(db, lst, row_id))
    await touch(db, lst)
