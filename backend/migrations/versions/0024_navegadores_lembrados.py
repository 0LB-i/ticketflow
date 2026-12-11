"""Os navegadores lembrados da verificação em duas etapas (docs/09 §9.3.1): "não pedir o código
neste navegador por 30 dias". O cookie leva o segredo; a tabela, o hash, de quem é, de onde veio
e até quando vale.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "mfa_trusted_browsers",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column("ip", postgresql.INET(), nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("mfa_trusted_browsers_user_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("mfa_trusted_browsers_pkey")),
        sa.UniqueConstraint("token_hash", name=op.f("mfa_trusted_browsers_token_hash_key")),
    )
    op.create_index(op.f("mfa_trusted_browsers_user_id_idx"), "mfa_trusted_browsers", ["user_id"])


def downgrade() -> None:
    op.drop_table("mfa_trusted_browsers")
