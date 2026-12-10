"""Verificação em duas etapas (TOTP), opcional para todos (docs/09 §9.3.1): o segredo do
aplicativo autenticador (`totp_secret`, gravado ao começar a ligar), quando foi ligada
(`totp_enabled_at`; nula = desligada), o último intervalo de 30 s aceito (`totp_last_step`: o
mesmo código não vale duas vezes) e os códigos de recuperação (`recovery_codes`, só o SHA-256 de
cada um). O login com a verificação ligada guarda o passo do meio num token de uso único
(`auth_tokens.purpose = 'mfa'`).

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("totp_secret", sa.Text(), nullable=True))
    op.add_column("users", sa.Column("totp_enabled_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("totp_last_step", sa.BigInteger(), nullable=True))
    op.add_column(
        "users",
        sa.Column(
            "recovery_codes",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
    )
    op.drop_constraint(op.f("auth_tokens_purpose_check"), "auth_tokens", type_="check")
    op.create_check_constraint(
        op.f("auth_tokens_purpose_check"),
        "auth_tokens",
        "purpose IN ('invite', 'password_reset', 'mfa')",
    )


def downgrade() -> None:
    op.execute("DELETE FROM auth_tokens WHERE purpose = 'mfa'")
    op.drop_constraint(op.f("auth_tokens_purpose_check"), "auth_tokens", type_="check")
    op.create_check_constraint(
        op.f("auth_tokens_purpose_check"),
        "auth_tokens",
        "purpose IN ('invite', 'password_reset')",
    )
    op.drop_column("users", "recovery_codes")
    op.drop_column("users", "totp_last_step")
    op.drop_column("users", "totp_enabled_at")
    op.drop_column("users", "totp_secret")
