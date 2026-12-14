"""Quem a mensagem do chat interno marca com @ (`mentions`): o que aparece no texto depois do @ (o
id da pessoa) → o nome dela ao enviar; nula na mensagem sem menção.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("internal_messages", sa.Column("mentions", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("internal_messages", "mentions")
