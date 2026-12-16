"""As mensagens fixadas no topo da conversa, no WhatsApp e no chat interno: `pinned_at` (quando foi
fixada; no WhatsApp, também quando foi desafixada), `pinned_until` (até quando: 24 horas, 7 dias ou
30 dias depois) e quem fixou (`pinned_by` no WhatsApp: "me:<id>" pelo TicketFlow, "me" pelo
celular ou o jid do contato; `pinned_by_id` no chat interno). `pinned_until` é nula na mensagem
que não está fixada. O índice parcial acha as fixadas da conversa sem passar pelas outras
mensagens dela.

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for table in ("whatsapp_messages", "internal_messages"):
        op.add_column(table, sa.Column("pinned_at", sa.DateTime(timezone=True), nullable=True))
        op.add_column(table, sa.Column("pinned_until", sa.DateTime(timezone=True), nullable=True))
        op.create_index(
            f"{table}_pinned_idx",
            table,
            ["chat_id"],
            postgresql_where=sa.text("pinned_until IS NOT NULL"),
        )
    op.add_column("whatsapp_messages", sa.Column("pinned_by", sa.Text(), nullable=True))
    op.add_column(
        "internal_messages",
        sa.Column(
            "pinned_by_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "users.id", name=op.f("internal_messages_pinned_by_id_fkey"), ondelete="SET NULL"
            ),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("internal_messages", "pinned_by_id")
    op.drop_column("whatsapp_messages", "pinned_by")
    for table in ("whatsapp_messages", "internal_messages"):
        op.drop_index(f"{table}_pinned_idx", table_name=table)
        op.drop_column(table, "pinned_until")
        op.drop_column(table, "pinned_at")
