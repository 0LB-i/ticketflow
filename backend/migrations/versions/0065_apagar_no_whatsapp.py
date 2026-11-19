"""Chat do WhatsApp: apagar para todos (`whatsapp_messages.deleted_at`). A nossa, por quem mandou
pelo TicketFlow; a de fora, quando o cliente apaga no WhatsApp dele. O texto e o arquivo saem da
mensagem; fica o aviso.

Revision ID: 0065
Revises: 0064
Create Date: 2026-11-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0065"
down_revision: str | None = "0064"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "whatsapp_messages", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("whatsapp_messages", "deleted_at")
