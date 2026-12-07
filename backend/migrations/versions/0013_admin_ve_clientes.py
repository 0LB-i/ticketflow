"""O papel Administrador passa a ver, cadastrar e alterar clientes (antes, só os membros do grupo
marcado, `teams.manages_clients`, que continua valendo para o Colaborador). As permissões valem
pelo código (`core/permissions.py`); aqui só a cópia em `roles.permissions` acompanha.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-07
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# O test_papeis_da_migracao_batem_com_o_catalogo soma estas às da migração base.
PERMISSIONS = ["client.manage", "client.view"]


def upgrade() -> None:
    op.execute(
        "UPDATE roles SET permissions = permissions || ARRAY['client.manage', 'client.view'] "
        "WHERE code = 'admin' AND NOT 'client.view' = ANY(permissions)"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE roles SET permissions = "
        "array_remove(array_remove(permissions, 'client.manage'), 'client.view') "
        "WHERE code = 'admin'"
    )
