"""As cores das telas de cada pessoa (Meu perfil): `users.colors`, as três cores (marca, neutra e
fundo) por cima das da instalação. Nulo: as da instalação (Configurações).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("colors", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "colors")
