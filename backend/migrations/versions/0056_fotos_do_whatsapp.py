"""Chat do WhatsApp: a foto de cada contato e grupo (`avatar_path`) e quando a ponte olhou pela
última vez (`avatar_checked_at`).

Revision ID: 0056
Revises: 0055
Create Date: 2026-11-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0056"
down_revision: str | None = "0055"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("whatsapp_chats", sa.Column("avatar_path", sa.Text(), nullable=True))
    op.add_column(
        "whatsapp_chats",
        sa.Column("avatar_checked_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("whatsapp_chats", "avatar_checked_at")
    op.drop_column("whatsapp_chats", "avatar_path")
