"""Listas de implantação (`implementation_lists`), os status de cada lista, as colunas, as linhas
(clientes ou nomes livres) e as células da grade. A lista é de uma pessoa ou de um grupo, nunca
dos dois, como os projetos.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLORS = (
    "'red', 'orange', 'amber', 'yellow', 'lime', 'green', 'teal', 'cyan', 'blue', 'indigo',"
    " 'violet', 'fuchsia', 'pink', 'gray'"
)


def _list_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["list_id"],
        ["implementation_lists.id"],
        name=op.f(f"{table}_list_id_fkey"),
        ondelete="CASCADE",
    )


def upgrade() -> None:
    op.create_table(
        "implementation_lists",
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
        sa.CheckConstraint(
            "length(name) BETWEEN 1 AND 120", name=op.f("implementation_lists_name_check")
        ),
        sa.CheckConstraint(
            "(owner_id IS NULL) <> (team_id IS NULL)",
            name=op.f("implementation_lists_owner_check"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("implementation_lists_created_by_fkey")
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["users.id"], name=op.f("implementation_lists_owner_id_fkey")
        ),
        sa.ForeignKeyConstraint(
            ["team_id"], ["teams.id"], name=op.f("implementation_lists_team_id_fkey")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("implementation_lists_pkey")),
        sa.UniqueConstraint("public_id", name=op.f("implementation_lists_public_id_key")),
    )
    op.create_index(op.f("implementation_lists_owner_id_idx"), "implementation_lists", ["owner_id"])
    op.create_index(op.f("implementation_lists_team_id_idx"), "implementation_lists", ["team_id"])

    op.create_table(
        "implementation_statuses",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("list_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("color", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "length(name) BETWEEN 1 AND 40", name=op.f("implementation_statuses_name_check")
        ),
        sa.CheckConstraint(
            f"color IN ({COLORS}) OR color ~ '^#[0-9a-f]{{6}}$'",
            name=op.f("implementation_statuses_color_check"),
        ),
        _list_fk("implementation_statuses"),
        sa.PrimaryKeyConstraint("id", name=op.f("implementation_statuses_pkey")),
    )
    op.create_index(
        op.f("implementation_statuses_list_id_idx"), "implementation_statuses", ["list_id"]
    )

    op.create_table(
        "implementation_columns",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("list_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "length(name) BETWEEN 1 AND 60", name=op.f("implementation_columns_name_check")
        ),
        sa.CheckConstraint(
            "width BETWEEN 48 AND 800", name=op.f("implementation_columns_width_check")
        ),
        sa.CheckConstraint(
            "kind IN ('status', 'text')", name=op.f("implementation_columns_kind_check")
        ),
        _list_fk("implementation_columns"),
        sa.PrimaryKeyConstraint("id", name=op.f("implementation_columns_pkey")),
    )
    op.create_index(
        op.f("implementation_columns_list_id_idx"), "implementation_columns", ["list_id"]
    )

    op.create_table(
        "implementation_rows",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("list_id", sa.BigInteger(), nullable=False),
        sa.Column("client_id", sa.BigInteger(), nullable=True),
        sa.Column("label", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "(client_id IS NULL) <> (label IS NULL)", name=op.f("implementation_rows_target_check")
        ),
        sa.CheckConstraint(
            "length(label) BETWEEN 1 AND 120", name=op.f("implementation_rows_label_check")
        ),
        sa.ForeignKeyConstraint(
            ["client_id"], ["clients.id"], name=op.f("implementation_rows_client_id_fkey")
        ),
        _list_fk("implementation_rows"),
        sa.PrimaryKeyConstraint("id", name=op.f("implementation_rows_pkey")),
        sa.UniqueConstraint(
            "list_id", "client_id", name=op.f("implementation_rows_list_id_client_id_key")
        ),
    )
    op.create_index(op.f("implementation_rows_client_id_idx"), "implementation_rows", ["client_id"])

    op.create_table(
        "implementation_cells",
        sa.Column("row_id", sa.BigInteger(), nullable=False),
        sa.Column("column_id", sa.BigInteger(), nullable=False),
        sa.Column("status_id", sa.BigInteger(), nullable=True),
        sa.Column("value", sa.Text(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "(status_id IS NULL) <> (value IS NULL)", name=op.f("implementation_cells_value_check")
        ),
        sa.CheckConstraint(
            "length(value) BETWEEN 1 AND 200", name=op.f("implementation_cells_value_length_check")
        ),
        sa.ForeignKeyConstraint(
            ["row_id"],
            ["implementation_rows.id"],
            name=op.f("implementation_cells_row_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["column_id"],
            ["implementation_columns.id"],
            name=op.f("implementation_cells_column_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["status_id"],
            ["implementation_statuses.id"],
            name=op.f("implementation_cells_status_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"], ["users.id"], name=op.f("implementation_cells_updated_by_fkey")
        ),
        sa.PrimaryKeyConstraint("row_id", "column_id", name=op.f("implementation_cells_pkey")),
    )
    op.create_index(
        op.f("implementation_cells_column_id_idx"), "implementation_cells", ["column_id"]
    )
    op.create_index(
        op.f("implementation_cells_status_id_idx"), "implementation_cells", ["status_id"]
    )


def downgrade() -> None:
    op.drop_table("implementation_cells")
    op.drop_table("implementation_rows")
    op.drop_table("implementation_columns")
    op.drop_table("implementation_statuses")
    op.drop_table("implementation_lists")
