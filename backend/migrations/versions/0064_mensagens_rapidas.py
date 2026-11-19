"""Mensagens rápidas (`quick_replies`): os textos prontos de cada pessoa, chamados por //atalho no
campo de escrever do chat (WhatsApp e interno).

Revision ID: 0064
Revises: 0063
Create Date: 2026-11-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0064"
down_revision: str | None = "0063"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "quick_replies",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("shortcut", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "length(shortcut) BETWEEN 1 AND 30", name=op.f("quick_replies_shortcut_check")
        ),
        sa.CheckConstraint(
            "length(body) BETWEEN 1 AND 4096", name=op.f("quick_replies_body_check")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("quick_replies_user_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("quick_replies_pkey")),
        sa.UniqueConstraint("user_id", "shortcut", name=op.f("quick_replies_user_id_shortcut_key")),
    )


def downgrade() -> None:
    op.drop_table("quick_replies")
