"""Projetos, as etapas (caixas no quadro) e as ligações entre elas (setas)."""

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
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from chamados.db.base import Base

SHAPES = ("rect", "square", "circle")
# Os lados da etapa de onde a seta sai e onde ela chega.
SIDES = ("top", "right", "bottom", "left")
# As mesmas cores das etiquetas do WhatsApp (os tokens *-bg e *-fg do input.css).
COLORS = (
    "red", "orange", "amber", "yellow", "lime", "green", "teal",
    "cyan", "blue", "indigo", "violet", "fuchsia", "pink", "gray",
)  # fmt: skip


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


class Project(Base):
    """Um projeto é de uma pessoa (`owner_id`: só ela vê) ou de um grupo (`team_id`: os membros
    veem), nunca dos dois. `created_by` fica para decidir quem muda o dono e apaga."""

    __tablename__ = "projects"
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
    # Qualquer mudança no quadro também o atualiza: a lista mostra os mexidos por último primeiro.
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProjectStep(Base):
    """Uma etapa: o título, a posição do canto de cima à esquerda no quadro, em pixels, a forma
    (retângulo, quadrado ou círculo) e a cor (nula: a da superfície, sem cor)."""

    __tablename__ = "project_steps"
    __table_args__ = (
        CheckConstraint("length(title) BETWEEN 1 AND 200", name="title"),
        CheckConstraint(f"shape IN ({_in(SHAPES)})", name="shape"),
        CheckConstraint(f"color IN ({_in(COLORS)})", name="color"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(Text)
    x: Mapped[int] = mapped_column(Integer)
    y: Mapped[int] = mapped_column(Integer)
    shape: Mapped[str] = mapped_column(Text, server_default=text("'rect'"))
    color: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProjectLink(Base):
    """Seta de uma etapa para outra do mesmo projeto: `target` vem depois de `source`. Sai do lado
    `source_side` de uma e chega no `target_side` da outra (nulos: os lados de frente uma para a
    outra, escolhidos ao desenhar)."""

    __tablename__ = "project_links"
    __table_args__ = (
        CheckConstraint("source_id <> target_id", name="distinct"),
        CheckConstraint(f"source_side IN ({_in(SIDES)})", name="source_side"),
        CheckConstraint(f"target_side IN ({_in(SIDES)})", name="target_side"),
    )

    source_id: Mapped[int] = mapped_column(
        ForeignKey("project_steps.id", ondelete="CASCADE"), primary_key=True
    )
    target_id: Mapped[int] = mapped_column(
        ForeignKey("project_steps.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    source_side: Mapped[str | None] = mapped_column(Text)
    target_side: Mapped[str | None] = mapped_column(Text)
