"""Projetos (`projects`), as etapas no quadro (`project_steps`) e as ligações entre elas
(`project_links`). O projeto é de uma pessoa ou de um grupo, nunca dos dois; a etapa tem a forma
(retângulo, quadrado ou círculo) e a cor; a seta, os lados de onde sai e onde chega.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SHAPES = "'rect', 'square', 'circle'"
SIDES = "'top', 'right', 'bottom', 'left'"
COLORS = (
    "'red', 'orange', 'amber', 'yellow', 'lime', 'green', 'teal', 'cyan', 'blue', 'indigo',"
    " 'violet', 'fuchsia', 'pink', 'gray'"
)


def upgrade() -> None:
    op.create_table(
        "projects",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column(
            "public_id",
            postgresql.UUID(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("owner_id", sa.BigInteger(), nullable=True),
        sa.Column("team_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 120", name=op.f("projects_name_check")),
        sa.CheckConstraint(
            "(owner_id IS NULL) <> (team_id IS NULL)", name=op.f("projects_owner_check")
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("projects_created_by_fkey")
        ),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], name=op.f("projects_owner_id_fkey")),
        sa.ForeignKeyConstraint(["team_id"], ["teams.id"], name=op.f("projects_team_id_fkey")),
        sa.PrimaryKeyConstraint("id", name=op.f("projects_pkey")),
        sa.UniqueConstraint("public_id", name=op.f("projects_public_id_key")),
    )
    op.create_index(op.f("projects_owner_id_idx"), "projects", ["owner_id"])
    op.create_index(op.f("projects_team_id_idx"), "projects", ["team_id"])

    op.create_table(
        "project_steps",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("x", sa.Integer(), nullable=False),
        sa.Column("y", sa.Integer(), nullable=False),
        sa.Column("shape", sa.Text(), server_default=sa.text("'rect'"), nullable=False),
        sa.Column("color", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "length(title) BETWEEN 1 AND 200", name=op.f("project_steps_title_check")
        ),
        sa.CheckConstraint(f"shape IN ({SHAPES})", name=op.f("project_steps_shape_check")),
        sa.CheckConstraint(f"color IN ({COLORS})", name=op.f("project_steps_color_check")),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("project_steps_project_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("project_steps_pkey")),
    )
    op.create_index(op.f("project_steps_project_id_idx"), "project_steps", ["project_id"])

    op.create_table(
        "project_links",
        sa.Column("source_id", sa.BigInteger(), nullable=False),
        sa.Column("target_id", sa.BigInteger(), nullable=False),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("source_side", sa.Text(), nullable=True),
        sa.Column("target_side", sa.Text(), nullable=True),
        sa.CheckConstraint("source_id <> target_id", name=op.f("project_links_distinct_check")),
        sa.CheckConstraint(
            f"source_side IN ({SIDES})", name=op.f("project_links_source_side_check")
        ),
        sa.CheckConstraint(
            f"target_side IN ({SIDES})", name=op.f("project_links_target_side_check")
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("project_links_project_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["project_steps.id"],
            name=op.f("project_links_source_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["target_id"],
            ["project_steps.id"],
            name=op.f("project_links_target_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("source_id", "target_id", name=op.f("project_links_pkey")),
    )
    op.create_index(op.f("project_links_project_id_idx"), "project_links", ["project_id"])
    op.create_index(op.f("project_links_target_id_idx"), "project_links", ["target_id"])


def downgrade() -> None:
    op.drop_table("project_links")
    op.drop_table("project_steps")
    op.drop_table("projects")
