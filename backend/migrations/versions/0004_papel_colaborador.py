"""O papel Agente (`agent`) passa a se chamar Colaborador: o nome diz que é a conta de uma
pessoa, ao lado do Agente de IA (0003). O código continua `agent`.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-03
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("UPDATE roles SET name = 'Colaborador' WHERE code = 'agent'")


def downgrade() -> None:
    op.execute("UPDATE roles SET name = 'Agente' WHERE code = 'agent'")
