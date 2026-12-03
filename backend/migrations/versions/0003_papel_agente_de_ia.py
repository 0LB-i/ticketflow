"""O papel Agente de IA (`ai_agent`): o do Agente e mais o token de API (`api_token.own`).

A conta de um assistente de IA cria, ajusta e revoga os próprios tokens na tela. O Administrador
também ganha a permissão (ele tem todas). Os tokens dos outros papéis deixam de valer (hoje só o
Administrador os criava, e o `chamados token create` saiu).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PERMISSION = "api_token.own"
# O teste test_papeis_da_migracao_batem_com_o_catalogo soma este papel e a permissão do admin aos
# da 0001 e compara com `ROLES` (core/permissions.py).
AI_AGENT = (
    "ai_agent",
    "Agente de IA",
    [
        "api_token.own",
        "kb.read",
        "kb.write",
        "ticket.assign_self",
        "ticket.comment",
        "ticket.create",
        "ticket.edit",
        "ticket.merge",
        "ticket.transfer",
        "ticket.transition",
        "ticket.view_team",
        "ticket.assign_others",
    ],
)


def upgrade() -> None:
    code, name, permissions = AI_AGENT
    op.execute(
        sa.text(
            "INSERT INTO roles (code, name, permissions, is_system) "
            "VALUES (:code, :name, :permissions, true)"
        ).bindparams(
            sa.bindparam("code", code),
            sa.bindparam("name", name),
            sa.bindparam("permissions", permissions, type_=sa.ARRAY(sa.Text)),
        )
    )
    op.execute(
        sa.text(
            "UPDATE roles SET permissions = array_append(permissions, :p) WHERE code = 'admin'"
        ).bindparams(p=PERMISSION)
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE roles SET permissions = array_remove(permissions, :p) WHERE code = 'admin'"
        ).bindparams(p=PERMISSION)
    )
    op.execute(sa.text("DELETE FROM roles WHERE code = 'ai_agent'"))
