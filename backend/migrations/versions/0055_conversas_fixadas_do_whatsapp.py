"""Chat do WhatsApp: as conversas fixadas no topo da lista, de cada pessoa, na ordem que ela
arrasta (`whatsapp_pins`).

Revision ID: 0055
Revises: 0054
Create Date: 2026-11-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0055"
down_revision: str | None = "0054"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "whatsapp_pins",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["chat_id"],
            ["whatsapp_chats.id"],
            name=op.f("whatsapp_pins_chat_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("whatsapp_pins_user_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", "chat_id", name=op.f("whatsapp_pins_pkey")),
    )
    op.create_index(op.f("whatsapp_pins_chat_id_idx"), "whatsapp_pins", ["chat_id"])


def downgrade() -> None:
    op.drop_index(op.f("whatsapp_pins_chat_id_idx"), table_name="whatsapp_pins")
    op.drop_table("whatsapp_pins")
