"""As não lidas do WhatsApp de cada pessoa: `whatsapp_unread` no lugar de `whatsapp_chats.unread`.

Antes, abrir a conversa zerava as não lidas para todos que atendem o número. Agora a mensagem que
chega conta para cada membro do grupo do número, e cada um a lê por si. As não lidas de hoje passam
para cada membro do grupo de cada número (fora das conversas bloqueadas, que não contam).

O `unread` sai das colunas que a tela mostra (o gatilho `whatsapp_chats_notify_update`); ler a
conversa avisa as telas pelo gatilho novo, no DELETE de `whatsapp_unread` (a mensagem que chega já
avisa pelo INSERT em `whatsapp_messages`).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# As colunas de whatsapp_chats que a tela mostra (o SHOWN da 0001), sem o `unread`.
SHOWN = (
    "jid",
    "is_group",
    "name",
    "display_name",
    "last_message_at",
    "avatar_path",
    "avatar_hash",
    "blocked_at",
)


def _notify_update(columns: Sequence[str]) -> None:
    changed = " OR ".join(f"OLD.{c} IS DISTINCT FROM NEW.{c}" for c in columns)
    op.execute(
        "CREATE TRIGGER whatsapp_chats_notify_update AFTER UPDATE ON whatsapp_chats"
        f" FOR EACH ROW WHEN ({changed}) EXECUTE FUNCTION whatsapp_notify_chat()"
    )


def upgrade() -> None:
    op.create_table(
        "whatsapp_unread",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["chat_id"],
            ["whatsapp_chats.id"],
            name=op.f("whatsapp_unread_chat_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("whatsapp_unread_user_id_fkey"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "chat_id", name=op.f("whatsapp_unread_pkey")),
    )
    op.create_index(op.f("whatsapp_unread_chat_id_idx"), "whatsapp_unread", ["chat_id"])
    op.execute(
        """
        INSERT INTO whatsapp_unread (user_id, chat_id, count)
        SELECT tm.user_id, ch.id, ch.unread
        FROM whatsapp_chats ch
        JOIN whatsapp_channels c ON c.id = ch.channel_id
        JOIN team_members tm ON tm.team_id = c.team_id
        WHERE ch.unread > 0 AND ch.blocked_at IS NULL
        """
    )
    op.execute(
        "CREATE TRIGGER whatsapp_unread_notify AFTER DELETE ON whatsapp_unread"
        " FOR EACH ROW EXECUTE FUNCTION whatsapp_notify_chat()"
    )
    op.execute("DROP TRIGGER whatsapp_chats_notify_update ON whatsapp_chats")
    op.drop_column("whatsapp_chats", "unread")
    _notify_update(SHOWN)


def downgrade() -> None:
    # Volta a um número só por conversa: o maior entre as pessoas.
    op.execute("DROP TRIGGER whatsapp_chats_notify_update ON whatsapp_chats")
    op.add_column(
        "whatsapp_chats",
        sa.Column("unread", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.execute(
        """
        UPDATE whatsapp_chats ch SET unread = u.count
        FROM (SELECT chat_id, max(count) AS count FROM whatsapp_unread GROUP BY chat_id) u
        WHERE u.chat_id = ch.id
        """
    )
    _notify_update((*SHOWN[:4], "unread", *SHOWN[4:]))
    op.drop_table("whatsapp_unread")
