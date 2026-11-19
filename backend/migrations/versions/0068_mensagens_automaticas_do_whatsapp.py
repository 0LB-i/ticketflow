"""Chat do WhatsApp: mensagens automáticas de cada número (só o administrador configura).

- A resposta fora do expediente do grupo do número: `whatsapp_channels.auto_reply_enabled`,
  `auto_reply_text` e `auto_reply_pause` (minutos até responder de novo a mesma conversa;
  `whatsapp_chats.auto_replied_at`, a última), e `whatsapp_messages.automatic` (a resposta).
- A mensagem para todos os grupos do número, agora ou agendada, com um intervalo entre um grupo
  e outro: `whatsapp_broadcasts`.

Revision ID: 0068
Revises: 0067
Create Date: 2026-11-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0068"
down_revision: str | None = "0067"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "whatsapp_channels",
        sa.Column(
            "auto_reply_enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
    )
    op.add_column("whatsapp_channels", sa.Column("auto_reply_text", sa.Text(), nullable=True))
    op.add_column(
        "whatsapp_channels",
        sa.Column("auto_reply_pause", sa.Integer(), server_default=sa.text("15"), nullable=False),
    )
    op.create_check_constraint(
        op.f("whatsapp_channels_auto_reply_pause_check"),
        "whatsapp_channels",
        "auto_reply_pause BETWEEN 1 AND 1440",
    )
    op.add_column(
        "whatsapp_chats", sa.Column("auto_replied_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "whatsapp_messages",
        sa.Column("automatic", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.create_table(
        "whatsapp_broadcasts",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("public_id", UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("channel_id", sa.BigInteger(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("interval_seconds", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'scheduled'"), nullable=False),
        sa.Column("groups", sa.Integer(), nullable=True),
        sa.Column("created_by_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('scheduled', 'sent', 'canceled')",
            name=op.f("whatsapp_broadcasts_status_check"),
        ),
        sa.CheckConstraint(
            "interval_seconds BETWEEN 3 AND 600",
            name=op.f("whatsapp_broadcasts_interval_check"),
        ),
        sa.CheckConstraint(
            "length(body) BETWEEN 1 AND 4096", name=op.f("whatsapp_broadcasts_body_check")
        ),
        sa.ForeignKeyConstraint(
            ["channel_id"],
            ["whatsapp_channels.id"],
            name=op.f("whatsapp_broadcasts_channel_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"],
            ["users.id"],
            name=op.f("whatsapp_broadcasts_created_by_id_fkey"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("whatsapp_broadcasts_pkey")),
        sa.UniqueConstraint("public_id", name=op.f("whatsapp_broadcasts_public_id_key")),
    )
    op.create_index(
        op.f("whatsapp_broadcasts_channel_id_idx"), "whatsapp_broadcasts", ["channel_id"]
    )


def downgrade() -> None:
    op.drop_index(op.f("whatsapp_broadcasts_channel_id_idx"), table_name="whatsapp_broadcasts")
    op.drop_table("whatsapp_broadcasts")
    op.drop_column("whatsapp_messages", "automatic")
    op.drop_column("whatsapp_chats", "auto_replied_at")
    op.drop_constraint(
        op.f("whatsapp_channels_auto_reply_pause_check"), "whatsapp_channels", type_="check"
    )
    op.drop_column("whatsapp_channels", "auto_reply_pause")
    op.drop_column("whatsapp_channels", "auto_reply_text")
    op.drop_column("whatsapp_channels", "auto_reply_enabled")
