"""Chat interno: editar (`internal_messages.edited_at`): o texto que a pessoa mandou, até 15
minutos depois do envio (como no WhatsApp). O `body` fica com o texto novo.

Revision ID: 0067
Revises: 0066
Create Date: 2026-11-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0067"
down_revision: str | None = "0066"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "internal_messages", sa.Column("edited_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("internal_messages", "edited_at")
