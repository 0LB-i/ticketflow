"""As reações das mensagens do WhatsApp: `reactions` (quem reagiu → o emoji; nula sem nenhuma) e
`reacted_at` (a última mudança, para a conversa aberta se atualizar). As duas são nulas na mensagem
sem reação e não ocupam espaço nela.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("whatsapp_messages", sa.Column("reactions", postgresql.JSONB(), nullable=True))
    op.add_column(
        "whatsapp_messages",
        sa.Column("reacted_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("whatsapp_messages", "reacted_at")
    op.drop_column("whatsapp_messages", "reactions")
