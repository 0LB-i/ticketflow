"""Chat interno: as conversas de duas pessoas do TicketFlow (`internal_chats`), o lado de cada uma
(o que leu, o que chegou e a fixada, `internal_chat_members`) e as mensagens (`internal_messages`,
com a respondida, a encaminhada e a apagada para todos).

Revision ID: 0059
Revises: 0058
Create Date: 2026-11-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0059"
down_revision: str | None = "0058"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "internal_chats",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column(
            "public_id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("user_a_id", sa.BigInteger(), nullable=False),
        sa.Column("user_b_id", sa.BigInteger(), nullable=False),
        sa.Column("last_message_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("user_a_id < user_b_id", name=op.f("internal_chats_pair_check")),
        sa.ForeignKeyConstraint(
            ["user_a_id"], ["users.id"], name=op.f("internal_chats_user_a_id_fkey")
        ),
        sa.ForeignKeyConstraint(
            ["user_b_id"], ["users.id"], name=op.f("internal_chats_user_b_id_fkey")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("internal_chats_pkey")),
        sa.UniqueConstraint("public_id", name=op.f("internal_chats_public_id_key")),
        sa.UniqueConstraint(
            "user_a_id", "user_b_id", name=op.f("internal_chats_user_a_id_user_b_id_key")
        ),
    )
    op.create_index(
        op.f("internal_chats_user_b_id_idx"), "internal_chats", ["user_b_id"], unique=False
    )
    op.create_table(
        "internal_chat_members",
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("last_read_id", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "last_delivered_id", sa.BigInteger(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("pin_position", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["chat_id"],
            ["internal_chats.id"],
            name=op.f("internal_chat_members_chat_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("internal_chat_members_user_id_fkey")
        ),
        sa.PrimaryKeyConstraint("chat_id", "user_id", name=op.f("internal_chat_members_pkey")),
    )
    op.create_index(
        op.f("internal_chat_members_user_id_idx"),
        "internal_chat_members",
        ["user_id"],
        unique=False,
    )
    op.create_table(
        "internal_messages",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("author_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.Text(), server_default=sa.text("'text'"), nullable=False),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("file_name", sa.Text(), nullable=True),
        sa.Column("media_path", sa.Text(), nullable=True),
        sa.Column("mime_type", sa.Text(), nullable=True),
        sa.Column("file_size", sa.BigInteger(), nullable=True),
        sa.Column("reply_to_id", sa.BigInteger(), nullable=True),
        sa.Column("forwarded", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "sent_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint(
            "kind IN ('text', 'image', 'video', 'audio', 'document')",
            name=op.f("internal_messages_kind_check"),
        ),
        sa.ForeignKeyConstraint(
            ["author_id"], ["users.id"], name=op.f("internal_messages_author_id_fkey")
        ),
        sa.ForeignKeyConstraint(
            ["chat_id"],
            ["internal_chats.id"],
            name=op.f("internal_messages_chat_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["reply_to_id"],
            ["internal_messages.id"],
            name=op.f("internal_messages_reply_to_id_fkey"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("internal_messages_pkey")),
    )
    op.create_index(
        "internal_messages_chat_idx",
        "internal_messages",
        ["chat_id", sa.literal_column("id DESC")],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("internal_messages_chat_idx", table_name="internal_messages")
    op.drop_table("internal_messages")
    op.drop_index(op.f("internal_chat_members_user_id_idx"), table_name="internal_chat_members")
    op.drop_table("internal_chat_members")
    op.drop_index(op.f("internal_chats_user_b_id_idx"), table_name="internal_chats")
    op.drop_table("internal_chats")
