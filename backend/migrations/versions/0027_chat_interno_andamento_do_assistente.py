"""O andamento do assistente de IA no chat interno (3.15.1: Assistente de IA):
`internal_chat_members.activity`, o que a integração está fazendo na conversa enquanto o
assistente trabalha ("" trabalhando; o nome da ferramenta que ele está usando); nula parado. O
gatilho dos avisos passa a disparar também nela: a conversa aberta mostra o andamento na hora.

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _members_trigger(columns: str) -> None:
    op.execute("DROP TRIGGER internal_chat_members_notify ON internal_chat_members")
    op.execute(
        f"CREATE TRIGGER internal_chat_members_notify AFTER UPDATE OF {columns}"
        " ON internal_chat_members FOR EACH ROW EXECUTE FUNCTION whatsapp_notify_internal()"
    )


def upgrade() -> None:
    op.add_column("internal_chat_members", sa.Column("activity", sa.Text(), nullable=True))
    _members_trigger("last_read_id, last_delivered_id, pin_position, activity")


def downgrade() -> None:
    _members_trigger("last_read_id, last_delivered_id, pin_position")
    op.drop_column("internal_chat_members", "activity")
