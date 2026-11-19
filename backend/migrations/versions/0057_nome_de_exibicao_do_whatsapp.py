"""Chat do WhatsApp: o nome de exibição de cada contato e grupo, só no TicketFlow
(`whatsapp_chats.display_name`).

Revision ID: 0057
Revises: 0056
Create Date: 2026-11-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0057"
down_revision: str | None = "0056"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("whatsapp_chats", sa.Column("display_name", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("whatsapp_chats", "display_name")
