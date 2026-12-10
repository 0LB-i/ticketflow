"""Quem a mensagem do WhatsApp marca com @ (`mentions`): o que aparece no texto depois do @ (o
número ou o LID) → o jid e o nome de quem foi marcado; nula na mensagem sem menção.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("whatsapp_messages", sa.Column("mentions", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("whatsapp_messages", "mentions")
