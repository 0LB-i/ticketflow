"""Chat do WhatsApp: responder e encaminhar. `reply_to_wa_id`: o id do WhatsApp da mensagem
respondida (a de lá pode chegar antes dela, no histórico); `forwarded`: encaminhada.

Revision ID: 0062
Revises: 0061
Create Date: 2026-11-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0062"
down_revision: str | None = "0061"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("whatsapp_messages", sa.Column("reply_to_wa_id", sa.Text(), nullable=True))
    op.add_column(
        "whatsapp_messages",
        sa.Column("forwarded", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("whatsapp_messages", "forwarded")
    op.drop_column("whatsapp_messages", "reply_to_wa_id")
