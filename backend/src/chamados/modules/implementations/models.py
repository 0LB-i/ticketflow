"""Listas de implantação: os status de cada lista, as colunas, as linhas e as células da grade."""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from chamados.db.base import Base

# As cores dos status (as do badge(), _ui.html), na ordem do arco-íris.
COLORS = (
    "red",
    "orange",
    "amber",
    "yellow",
    "lime",
    "green",
    "teal",
    "cyan",
    "blue",
    "indigo",
    "violet",
    "fuchsia",
    "pink",
    "gray",
)

# Ou uma cor livre, escolhida na tela de cor: "#rrggbb", em minúsculas.
FREE_COLOR = r"#[0-9a-f]{6}"

# Coluna de status (a célula é um dos status da lista) ou de texto (um IP, a versão, uma nota).
KINDS = ("status", "text")


class ImplementationList(Base):
    """Uma lista é de uma pessoa (`owner_id`: só ela vê) ou de um grupo (`team_id`: os membros
    veem e mexem), nunca dos dois, como os projetos. `created_by` decide quem muda o dono e
    apaga."""

    __tablename__ = "implementation_lists"
    __table_args__ = (
        CheckConstraint("length(name) BETWEEN 1 AND 120", name="name"),
        CheckConstraint("(owner_id IS NULL) <> (team_id IS NULL)", name="owner"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID, unique=True, server_default=text("gen_random_uuid()")
    )
    name: Mapped[str] = mapped_column(Text)
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    team_id: Mapped[int | None] = mapped_column(ForeignKey("teams.id"), index=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Qualquer mudança na grade também o atualiza: a lista mostra as mexidas por último primeiro.
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ImplementationStatus(Base):
    """Um status que as colunas de status da lista usam (OK, Pendente…), com uma das cores
    (`COLORS`) ou uma livre (`FREE_COLOR`)."""

    __tablename__ = "implementation_statuses"
    __table_args__ = (
        CheckConstraint("length(name) BETWEEN 1 AND 40", name="name"),
        CheckConstraint(f"color IN {COLORS} OR color ~ '^{FREE_COLOR}$'", name="color"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    list_id: Mapped[int] = mapped_column(
        ForeignKey("implementation_lists.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(Text)
    color: Mapped[str] = mapped_column(Text)
    position: Mapped[int] = mapped_column(Integer)


class ImplementationColumn(Base):
    """Uma coluna da grade. `width`: a largura em pixels que alguém deu arrastando a borda do
    cabeçalho; vazia, a coluna acompanha o conteúdo."""

    __tablename__ = "implementation_columns"
    __table_args__ = (
        CheckConstraint("length(name) BETWEEN 1 AND 60", name="name"),
        CheckConstraint(f"kind IN {KINDS}", name="kind"),
        CheckConstraint("width BETWEEN 48 AND 800", name="width"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    list_id: Mapped[int] = mapped_column(
        ForeignKey("implementation_lists.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    position: Mapped[int] = mapped_column(Integer)
    width: Mapped[int | None] = mapped_column(Integer)


class ImplementationRow(Base):
    """Uma linha: um cliente do cadastro (uma vez só por lista) ou um nome livre (`label`), para
    as listas internas. A grade as mostra pelo nome, em ordem alfabética."""

    __tablename__ = "implementation_rows"
    __table_args__ = (
        CheckConstraint("(client_id IS NULL) <> (label IS NULL)", name="target"),
        CheckConstraint("length(label) BETWEEN 1 AND 120", name="label"),
        UniqueConstraint("list_id", "client_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    # O índice da lista é o da unicidade (list_id, client_id).
    list_id: Mapped[int] = mapped_column(ForeignKey("implementation_lists.id", ondelete="CASCADE"))
    client_id: Mapped[int | None] = mapped_column(ForeignKey("clients.id"), index=True)
    label: Mapped[str | None] = mapped_column(Text)


class ImplementationCell(Base):
    """O valor de uma linha numa coluna: o status (coluna de status) ou o texto (de texto). A
    célula vazia não tem registro. Quem mudou por último e quando aparecem ao parar o mouse."""

    __tablename__ = "implementation_cells"
    __table_args__ = (
        CheckConstraint("(status_id IS NULL) <> (value IS NULL)", name="value"),
        CheckConstraint("length(value) BETWEEN 1 AND 200", name="value_length"),
    )

    row_id: Mapped[int] = mapped_column(
        ForeignKey("implementation_rows.id", ondelete="CASCADE"), primary_key=True
    )
    column_id: Mapped[int] = mapped_column(
        ForeignKey("implementation_columns.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    # Apagar o status esvazia as células que o usavam.
    status_id: Mapped[int | None] = mapped_column(
        ForeignKey("implementation_statuses.id", ondelete="CASCADE"), index=True
    )
    value: Mapped[str | None] = mapped_column(Text)
    updated_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
