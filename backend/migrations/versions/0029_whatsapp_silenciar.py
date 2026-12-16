"""As conversas do WhatsApp silenciadas, de cada pessoa (só no TicketFlow): `until` é até quando
(8 horas ou 1 semana depois; nula: sempre). As não lidas da silenciada não contam no número da aba
WhatsApp nem no aviso do menu. O gatilho avisa as telas do número, como o das fixadas.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "whatsapp_mutes",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("until", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["chat_id"],
            ["whatsapp_chats.id"],
            name=op.f("whatsapp_mutes_chat_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("whatsapp_mutes_user_id_fkey"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "chat_id", name=op.f("whatsapp_mutes_pkey")),
    )
    op.create_index(op.f("whatsapp_mutes_chat_id_idx"), "whatsapp_mutes", ["chat_id"])
    op.execute(
        "CREATE TRIGGER whatsapp_mutes_notify AFTER INSERT OR UPDATE OR DELETE ON whatsapp_mutes"
        " FOR EACH ROW EXECUTE FUNCTION whatsapp_notify_chat()"
    )


def downgrade() -> None:
    op.drop_table("whatsapp_mutes")
