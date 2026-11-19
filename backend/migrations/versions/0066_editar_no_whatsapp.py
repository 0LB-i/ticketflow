"""Chat do WhatsApp: editar (`whatsapp_messages.edited_at`). A nossa, por quem mandou pelo
TicketFlow; a de fora, quando o cliente edita no WhatsApp dele. O `body` fica com o texto novo.

Revision ID: 0066
Revises: 0065
Create Date: 2026-11-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0066"
down_revision: str | None = "0065"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "whatsapp_messages", sa.Column("edited_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("whatsapp_messages", "edited_at")
