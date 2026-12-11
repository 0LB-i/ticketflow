"""O cronômetro das tarefas (ARCHITECTURE 3.5: Cronômetro): `ticket_timers`, um por pessoa e
chamado, rodando (`running_since`) ou parado (`stopped_at`), com os segundos das voltas
anteriores (`seconds`).

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ticket_timers",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("ticket_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("seconds", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("running_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["ticket_id"],
            ["tickets.id"],
            name=op.f("ticket_timers_ticket_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("ticket_timers_user_id_fkey"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("ticket_timers_pkey")),
        sa.UniqueConstraint(
            "ticket_id", "user_id", name=op.f("ticket_timers_ticket_id_user_id_key")
        ),
    )
    op.create_index(op.f("ticket_timers_user_id_idx"), "ticket_timers", ["user_id"])


def downgrade() -> None:
    op.drop_table("ticket_timers")
