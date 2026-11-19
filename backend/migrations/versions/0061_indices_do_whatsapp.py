"""Índices do WhatsApp: a mensagem pelo id do WhatsApp (os ticks e os arquivos baixados chegam sem
a conversa, e o único índice com o `wa_id` começava pela conversa) e o último nome de cada um que
mandou mensagem (o painel lateral).

Revision ID: 0061
Revises: 0060
Create Date: 2026-11-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0061"
down_revision: str | None = "0060"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("whatsapp_messages_wa_id_idx", "whatsapp_messages", ["wa_id"])
    op.create_index(
        "whatsapp_messages_sender_idx",
        "whatsapp_messages",
        ["sender_jid", sa.text("sent_at DESC")],
        postgresql_where=sa.text("sender_name IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("whatsapp_messages_sender_idx", table_name="whatsapp_messages")
    op.drop_index("whatsapp_messages_wa_id_idx", table_name="whatsapp_messages")
