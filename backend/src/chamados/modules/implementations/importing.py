"""Importar uma planilha (CSV, como o Google Planilhas e o Excel exportam) para uma lista de
implantação, em duas etapas: `plan` lê o arquivo e adivinha o que fazer (o tipo de cada coluna e o
cliente de cada linha), a tela mostra a prévia para a pessoa conferir e mudar, e `run` aplica.

- A primeira linha é o cabeçalho: os nomes das colunas. A primeira coluna é o nome das linhas.
- **Colunas:** vira de status a coluna em que ao menos metade dos valores diferentes já são status
  da lista (sem diferença de maiúsculas e acentos; "-" é o Não se aplica); os valores que faltam
  viram status novos, cinza. As outras são de texto. A coluna da lista com o mesmo nome e o mesmo
  tipo é aproveitada; senão, uma nova entra no fim.
- **Linhas:** o nome que bate com o nome fantasia ou a razão social de um cliente ativo (sem
  diferença de maiúsculas, acentos e pontuação) vira esse cliente; os outros, nome livre, que a
  pessoa pode trocar por um cliente ou não importar. A linha que já está na lista é aproveitada.
- **Células:** o valor da planilha substitui o da lista; a célula vazia na planilha não apaga nada.
"""

import csv
import io
import unicodedata
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from chamados.modules.clients.models import Client
from chamados.modules.identity.deps import Auth
from chamados.modules.implementations import service
from chamados.modules.implementations.models import (
    KINDS,
    ImplementationCell,
    ImplementationColumn,
    ImplementationList,
    ImplementationRow,
    ImplementationStatus,
)

MAX_BYTES = 256 * 1024
# A confirmação relê o CSV da prévia, regravado em UTF-8 e com as linhas completadas até o tamanho
# do cabeçalho: uma planilha do Excel (Windows-1252) que passou no limite pode ficar até 3 vezes
# maior (o "€" vira 3 bytes), mais as vírgulas: 4 vezes, com folga.
CONFIRM_BYTES = 4 * MAX_BYTES
MAX_ROWS = 1000
MAX_COLUMNS = 100
# As células vão para o banco em partes: uma consulta do Postgres aceita até 65.535 parâmetros, e
# cada célula usa 5 (as 1000 linhas × 100 colunas passariam disso).
CELLS_PER_INSERT = 5000
# O formulário da prévia: um campo por linha, três por coluna, o CSV e o CSRF (mais que os 1000 do
# Starlette); o CSV vai codificado (%XX), até 3 vezes os bytes dele.
CONFIRM_FIELDS = MAX_ROWS + 3 * MAX_COLUMNS + 10
CONFIRM_FIELD_BYTES = 3 * CONFIRM_BYTES
# O que vale como "Não se aplica" na planilha, e os nomes que esse status pode ter na lista.
NOT_APPLICABLE = {"-", "–", "—", "n/a", "na"}
NOT_APPLICABLE_NAMES = {"nao se aplica", "not applicable", "n/a"}
FREE, SKIP = "livre", "pular"


def _fold(value: str) -> str:
    """Sem acentos, em minúsculas e com um espaço só entre as palavras."""
    text = unicodedata.normalize("NFKD", value)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(text.casefold().split())


def _client_key(value: str) -> str:
    """Para comparar o nome da planilha com o do cadastro: só letras e números."""
    return "".join(c for c in _fold(value) if c.isalnum())


def _letter(index: int) -> str:
    """A letra da coluna na planilha (0 → A, 26 → AA)."""
    letters = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


def read_csv(raw: bytes) -> list[list[str]]:
    """As linhas do arquivo enviado (até `MAX_BYTES`), como `_table`. Aceita UTF-8 (o do Google
    Planilhas) e o Windows-1252 (o do Excel), separado por vírgula, ponto e vírgula ou
    tabulação."""
    if len(raw) > MAX_BYTES:
        raise HTTPException(422, "A planilha pode ter até 256 KB.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    try:
        dialect: type[csv.Dialect] | csv.Dialect = csv.Sniffer().sniff(
            text[:4096], delimiters=",;\t"
        )
    except csv.Error:
        dialect = csv.excel
    return _table(text, dialect)


def read_preview(text: str) -> list[list[str]]:
    """As linhas do CSV da prévia, que a confirmação manda de volta (até `CONFIRM_BYTES`): o
    `csv.writer` o gravou, sempre com vírgula."""
    if len(text.encode()) > CONFIRM_BYTES:
        raise HTTPException(422, "A prévia veio grande demais. Envie a planilha de novo.")
    return _table(text, csv.excel)


def _table(text: str, dialect: type[csv.Dialect] | csv.Dialect) -> list[list[str]]:
    """As linhas do CSV, todas com o tamanho do cabeçalho e sem as vazias do fim."""
    try:
        rows = [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(text), dialect)]
    except csv.Error:
        raise HTTPException(422, "Não foi possível ler a planilha. Envie um arquivo CSV.") from None
    while rows and not any(rows[-1]):
        rows.pop()
    if len(rows) < 2:
        raise HTTPException(422, "A planilha precisa do cabeçalho e de pelo menos uma linha.")
    if len(rows) > MAX_ROWS + 1:
        raise HTTPException(422, "A planilha pode ter até 1000 linhas.")
    # As colunas vazias do fim (sem cabeçalho e sem valor) ficam de fora: tira as células vazias do
    # fim de cada linha antes de medir (procurar coluna por coluna em todas as linhas travava o
    # servidor com uma linha de milhares de vírgulas).
    for row in rows:
        while row and not row[-1]:
            row.pop()
    width = max(1, *(len(row) for row in rows))
    if width - 1 > MAX_COLUMNS:
        raise HTTPException(422, "A planilha pode ter até 100 colunas.")
    return [(row + [""] * width)[:width] for row in rows]


@dataclass
class PlanColumn:
    """Uma coluna da planilha (`index`, a partir da segunda) e o que fazer com ela."""

    index: int
    letter: str
    name: str
    kind: str
    include: bool
    samples: list[str]
    # Na coluna de status, os valores que ainda não são status da lista (viram status novos).
    new_statuses: list[str] = field(default_factory=list)


@dataclass
class PlanRow:
    """Uma linha da planilha (`index`, a partir da segunda) e para onde ela vai: um cliente (o id
    público), um nome livre (`FREE`) ou nenhum lugar (`SKIP`). `matched`: o cliente foi achado
    pelo nome."""

    index: int
    label: str
    target: str
    matched: bool


@dataclass
class Plan:
    columns: list[PlanColumn]
    rows: list[PlanRow]


def _status_map(statuses: list[ImplementationStatus]) -> dict[str, ImplementationStatus]:
    """Os status da lista pelo nome sem acentos; os sinais de "Não se aplica" levam a ele."""
    found = {_fold(s.name): s for s in statuses}
    not_applicable = next((found[n] for n in NOT_APPLICABLE_NAMES if n in found), None)
    if not_applicable is not None:
        for sign in NOT_APPLICABLE:
            found.setdefault(sign, not_applicable)
    return found


async def plan(db: AsyncSession, lst: ImplementationList, table: list[list[str]]) -> Plan:
    """O que a importação faria, para a prévia."""
    header, data = table[0], table[1:]
    statuses = _status_map(await service.statuses(db, lst))
    columns = []
    for index in range(1, len(header)):
        values = [row[index] for row in data if row[index]]
        name = header[index] or f"Coluna {_letter(index)}"
        if not values and not header[index]:
            continue
        distinct: dict[str, str] = {}
        for value in values:
            distinct.setdefault(_fold(value), value)
        known = [key for key in distinct if key in statuses]
        is_status = not distinct or len(known) * 2 >= len(distinct)
        columns.append(
            PlanColumn(
                index=index,
                letter=_letter(index),
                name=name[: service.COLUMN_MAX],
                kind="status" if is_status else "text",
                include=True,
                samples=list(distinct.values())[:5],
                new_statuses=[v for k, v in distinct.items() if k not in statuses],
            )
        )

    clients: dict[str, str] = {}
    for public_id, client_name, trade_name in await db.execute(
        select(Client.public_id, Client.name, Client.trade_name).where(Client.is_active)
    ):
        for label in (trade_name, client_name):
            if label:
                clients.setdefault(_client_key(label), str(public_id))
    rows = []
    for index, row in enumerate(table):
        if index == 0 or not row[0]:
            continue
        found = clients.get(_client_key(row[0]))
        rows.append(PlanRow(index, row[0][: service.LABEL_MAX], found or FREE, found is not None))
    return Plan(columns, rows)


async def client_choices(db: AsyncSession) -> list[tuple[str, str]]:
    """Os clientes ativos (id público e nome curto), para escolher o de cada linha na prévia."""
    found = await db.scalars(
        select(Client)
        .where(Client.is_active)
        .order_by(
            func.lower(func.unaccent(func.coalesce(Client.trade_name, Client.name, Client.city))),
            Client.id,
        )
    )
    return [(str(c.public_id), c.trade_name or c.label) for c in found]


def choose(plan_: Plan, form: Mapping[str, str]) -> None:
    """Aplica na prévia o que a pessoa escolheu (os campos `coluna_<i>_*` e `linha_<i>`)."""
    for column in plan_.columns:
        prefix = f"coluna_{column.index}_"
        column.include = bool(form.get(prefix + "incluir"))
        column.name = form.get(prefix + "nome", column.name)
        column.kind = form.get(prefix + "tipo", column.kind)
    for row in plan_.rows:
        row.target = form.get(f"linha_{row.index}", row.target)


@dataclass
class Result:
    rows: int
    columns: int
    statuses: int
    cells: int


async def run(
    db: AsyncSession, auth: Auth, lst: ImplementationList, table: list[list[str]], plan_: Plan
) -> Result:
    """Importa, numa transação só: confere tudo antes de gravar."""
    columns = [c for c in plan_.columns if c.include]
    rows = [r for r in plan_.rows if r.target != SKIP]
    if not columns and not rows:
        raise HTTPException(422, "Escolha ao menos uma coluna ou uma linha para importar.")
    for column in columns:
        column.name = service.column_name(column.name)
        if column.kind not in KINDS:
            raise HTTPException(422, "Tipo de coluna inválido.")
    for row in rows:
        if row.target == FREE:
            row.label = service.row_label(row.label)
        else:
            try:
                row.target = str(uuid.UUID(row.target))
            except ValueError:
                raise HTTPException(422, "Cliente inválido.") from None
    chosen = [r.target for r in rows if r.target != FREE]
    if len(chosen) != len(set(chosen)):
        raise HTTPException(422, "O mesmo cliente foi escolhido em duas linhas.")
    client_ids = dict(
        (str(public_id), client_id)
        for public_id, client_id in await db.execute(
            select(Client.public_id, Client.id).where(
                Client.public_id.in_([uuid.UUID(c) for c in chosen]), Client.is_active
            )
        )
    )
    if len(client_ids) != len(chosen):
        raise HTTPException(422, "Cliente inválido.")
    for column in columns:
        if column.kind == "text":
            for row in rows:
                if len(table[row.index][column.index]) > service.VALUE_MAX:
                    raise HTTPException(422, "Uma célula da planilha passa de 200 caracteres.")

    # As colunas: a da lista com o mesmo nome e tipo, ou uma nova no fim.
    existing = {(_fold(c.name), c.kind): c.id for c in await service.columns(db, lst)}
    next_column = await service.next_position(db, lst, ImplementationColumn)
    column_ids, new_columns = {}, 0
    for column in columns:
        key = (_fold(column.name), column.kind)
        if key not in existing:
            created = ImplementationColumn(
                list_id=lst.id, name=column.name, kind=column.kind, position=next_column
            )
            db.add(created)
            await db.flush()
            existing[key] = created.id
            next_column += 1
            new_columns += 1
        column_ids[column.index] = existing[key]

    # Os status que faltam, cinza, no fim.
    statuses = _status_map(await service.statuses(db, lst))
    next_status = await service.next_position(db, lst, ImplementationStatus)
    new_statuses = 0
    for column in columns:
        if column.kind != "status":
            continue
        for row in rows:
            value = table[row.index][column.index]
            if value and _fold(value) not in statuses:
                created_status = ImplementationStatus(
                    list_id=lst.id,
                    name=value[: service.STATUS_MAX],
                    color="gray",
                    position=next_status,
                )
                db.add(created_status)
                await db.flush()
                statuses[_fold(value)] = created_status
                next_status += 1
                new_statuses += 1

    # As linhas: a do cliente (ou o nome livre) que já está na lista, ou uma nova.
    by_client, by_label = {}, {}
    for row_id, client_id, label in await db.execute(
        select(ImplementationRow.id, ImplementationRow.client_id, ImplementationRow.label).where(
            ImplementationRow.list_id == lst.id
        )
    ):
        if client_id is not None:
            by_client[client_id] = row_id
        else:
            by_label[_fold(label or "")] = row_id
    row_ids, new_rows = {}, 0
    for row in rows:
        client_id = client_ids.get(row.target)
        found = by_client.get(client_id) if client_id else by_label.get(_fold(row.label))
        if found is None:
            created_row = ImplementationRow(
                list_id=lst.id,
                client_id=client_id,
                label=None if client_id else row.label,
            )
            db.add(created_row)
            await db.flush()
            found = created_row.id
            if client_id:
                by_client[client_id] = found
            else:
                by_label[_fold(row.label)] = found
            new_rows += 1
        row_ids[row.index] = found

    # As células com valor (a última da planilha vale, se duas linhas forem a mesma).
    cells: dict[tuple[int, int], dict[str, object]] = {}
    for row in rows:
        for column in columns:
            value = table[row.index][column.index]
            if not value:
                continue
            cell = (row_ids[row.index], column_ids[column.index])
            status = statuses[_fold(value)].id if column.kind == "status" else None
            cells[cell] = {
                "row_id": cell[0],
                "column_id": cell[1],
                "status_id": status,
                "value": None if status else value,
                "updated_by": auth.user.id,
            }
    values = list(cells.values())
    for start in range(0, len(values), CELLS_PER_INSERT):
        stmt = insert(ImplementationCell).values(values[start : start + CELLS_PER_INSERT])
        await db.execute(
            stmt.on_conflict_do_update(
                index_elements=["row_id", "column_id"],
                set_={
                    "status_id": stmt.excluded.status_id,
                    "value": stmt.excluded.value,
                    "updated_by": stmt.excluded.updated_by,
                    "updated_at": func.now(),
                },
            )
        )
    await service.touch(db, lst)
    return Result(new_rows, new_columns, new_statuses, len(cells))
