"""Quando a pessoa abriu pela última vez a aba Acessos da auditoria (`users.audit_seen_at`): a
bolinha do menu conta só os bloqueios (de conta e de IP) de depois disso, nas últimas 24 horas.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("audit_seen_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "audit_seen_at")
