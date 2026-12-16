"""Os canais do chat interno: uma conversa para cada grupo da organização
(`internal_chats.team_id`), com as pessoas do grupo (3.15.1: Canais). A conversa é de duas pessoas
(`user_a_id` < `user_b_id`, sem grupo) ou de um grupo (só o `team_id`): por isso as duas colunas
das pessoas passam a aceitar nulo, e a regra `pair` passa a conferir os dois jeitos.

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PAIR_OR_TEAM = (
    "team_id IS NULL AND user_a_id < user_b_id"
    " OR team_id IS NOT NULL AND user_a_id IS NULL AND user_b_id IS NULL"
)


def upgrade() -> None:
    op.add_column("internal_chats", sa.Column("team_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        op.f("internal_chats_team_id_fkey"), "internal_chats", "teams", ["team_id"], ["id"]
    )
    op.create_unique_constraint(op.f("internal_chats_team_id_key"), "internal_chats", ["team_id"])
    op.alter_column("internal_chats", "user_a_id", nullable=True)
    op.alter_column("internal_chats", "user_b_id", nullable=True)
    op.drop_constraint(op.f("internal_chats_pair_check"), "internal_chats", type_="check")
    op.create_check_constraint("pair", "internal_chats", PAIR_OR_TEAM)


def downgrade() -> None:
    op.execute("DELETE FROM internal_chats WHERE team_id IS NOT NULL")
    op.drop_constraint(op.f("internal_chats_pair_check"), "internal_chats", type_="check")
    op.create_check_constraint("pair", "internal_chats", "user_a_id < user_b_id")
    op.alter_column("internal_chats", "user_b_id", nullable=False)
    op.alter_column("internal_chats", "user_a_id", nullable=False)
    op.drop_constraint(op.f("internal_chats_team_id_key"), "internal_chats", type_="unique")
    op.drop_constraint(op.f("internal_chats_team_id_fkey"), "internal_chats", type_="foreignkey")
    op.drop_column("internal_chats", "team_id")
