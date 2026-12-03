"""Contas de integração (`users.is_integration`) no lugar do papel Agente de IA (0003).

Cada token de API é uma integração (ex.: um assistente de IA): o administrador a cria na tela
Tokens de API, com nome, papel (Colaborador ou Administrador), grupos e permissões, e por trás fica
um usuário sem e-mail, sem nome de usuário e sem senha, que não entra pela web nem aparece na tela
Usuários. Só o token de uma integração vale.

Aqui: a coluna nova; o papel `ai_agent` sai (quem o tinha é desativado e vira Colaborador), e a
permissão `api_token.own` sai do Administrador; os tokens de pessoas são revogados (não valem
mais).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("is_integration", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    # A integração não tem login (nem e-mail nem usuário).
    op.drop_constraint(op.f("users_login_check"), "users", type_="check")
    op.create_check_constraint(
        op.f("users_login_check"),
        "users",
        "deleted_at IS NOT NULL OR email IS NOT NULL OR username IS NOT NULL OR is_integration",
    )
    op.execute(
        """
        UPDATE users SET is_active = false,
            role_id = (SELECT id FROM roles WHERE code = 'agent')
        WHERE role_id = (SELECT id FROM roles WHERE code = 'ai_agent')
        """
    )
    op.execute("UPDATE api_tokens SET revoked_at = now() WHERE revoked_at IS NULL")
    op.execute("DELETE FROM roles WHERE code = 'ai_agent'")
    op.execute(
        "UPDATE roles SET permissions = array_remove(permissions, 'api_token.own') "
        "WHERE code = 'admin'"
    )


def downgrade() -> None:
    # Volta o papel e a permissão; quem foi desativado e os tokens revogados continuam assim.
    op.execute(
        "UPDATE roles SET permissions = array_append(permissions, 'api_token.own') "
        "WHERE code = 'admin'"
    )
    op.execute(
        """
        INSERT INTO roles (code, name, permissions, is_system)
        SELECT 'ai_agent', 'Agente de IA', array_append(permissions, 'api_token.own'), true
        FROM roles WHERE code = 'agent'
        """
    )
    # As integrações ficam no histórico, sem os tokens.
    op.execute(
        "UPDATE api_tokens SET revoked_at = now() WHERE revoked_at IS NULL "
        "AND user_id IN (SELECT id FROM users WHERE is_integration)"
    )
    # Sem login, a integração fica como excluída (o nome continua no histórico).
    op.execute(
        "UPDATE users SET is_active = false, deleted_at = coalesce(deleted_at, now()) "
        "WHERE is_integration AND email IS NULL AND username IS NULL"
    )
    op.drop_constraint(op.f("users_login_check"), "users", type_="check")
    op.create_check_constraint(
        op.f("users_login_check"),
        "users",
        "deleted_at IS NOT NULL OR email IS NOT NULL OR username IS NOT NULL",
    )
    op.drop_column("users", "is_integration")
