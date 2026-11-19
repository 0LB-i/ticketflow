"""Chat do WhatsApp: a conversa bloqueada ou marcada como spam por um responsável do número
(`blocked`, `blocked_at`, `blocked_by_id`): some da lista e da busca no TicketFlow.

Revision ID: 0058
Revises: 0057
Create Date: 2026-11-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0058"
down_revision: str | None = "0057"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("whatsapp_chats", sa.Column("blocked", sa.Text(), nullable=True))
    op.add_column(
        "whatsapp_chats", sa.Column("blocked_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("whatsapp_chats", sa.Column("blocked_by_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        op.f("whatsapp_chats_blocked_by_id_fkey"),
        "whatsapp_chats",
        "users",
        ["blocked_by_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_check_constraint(
        op.f("whatsapp_chats_blocked_check"), "whatsapp_chats", "blocked IN ('block', 'spam')"
    )


def downgrade() -> None:
    op.drop_constraint(op.f("whatsapp_chats_blocked_check"), "whatsapp_chats", type_="check")
    op.drop_constraint(
        op.f("whatsapp_chats_blocked_by_id_fkey"), "whatsapp_chats", type_="foreignkey"
    )
    op.drop_column("whatsapp_chats", "blocked_by_id")
    op.drop_column("whatsapp_chats", "blocked_at")
    op.drop_column("whatsapp_chats", "blocked")
