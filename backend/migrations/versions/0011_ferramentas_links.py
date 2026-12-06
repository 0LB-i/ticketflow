"""Os links da tela Ferramentas (`tool_links`): os da empresa (sem dono) e os de cada pessoa.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tool_links",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("owner_id", sa.BigInteger(), nullable=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("category", sa.Text(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("length(title) BETWEEN 1 AND 80", name=op.f("tool_links_title_check")),
        sa.CheckConstraint("length(url) BETWEEN 1 AND 2048", name=op.f("tool_links_url_check")),
        sa.CheckConstraint("length(category) <= 40", name=op.f("tool_links_category_check")),
        sa.CheckConstraint("length(description) <= 200", name=op.f("tool_links_description_check")),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["users.id"], name=op.f("tool_links_owner_id_fkey"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("tool_links_pkey")),
    )
    op.create_index(op.f("tool_links_owner_id_idx"), "tool_links", ["owner_id"])


def downgrade() -> None:
    op.drop_index(op.f("tool_links_owner_id_idx"), table_name="tool_links")
    op.drop_table("tool_links")
