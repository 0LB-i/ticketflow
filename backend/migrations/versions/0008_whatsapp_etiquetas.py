"""As etiquetas das conversas do WhatsApp (só no TicketFlow): `whatsapp_tags`, as de cada número
(nome e cor), e `whatsapp_chat_tags`, as de cada conversa.

Pôr e tirar a etiqueta de uma conversa avisa as telas como a conversa que muda
(`whatsapp_notify_chat`); renomear ou trocar a cor da etiqueta avisa todas as conversas do número
(`whatsapp_notify_tag`, com a conversa "*"). Apagar a etiqueta a tira das conversas em cascata, e
cada uma avisa.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NOTIFY_TAG = """
CREATE FUNCTION whatsapp_notify_tag() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify(
        'whatsapp', json_build_object('canal', NEW.channel_id, 'conversa', '*')::text
    );
    RETURN NULL;
END
$$
"""


def upgrade() -> None:
    op.create_table(
        "whatsapp_tags",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column(
            "public_id",
            postgresql.UUID(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("channel_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("color", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 40", name=op.f("whatsapp_tags_name_check")),
        sa.CheckConstraint(
            "color IN ('green', 'teal', 'blue', 'violet', 'red', 'gray')",
            name=op.f("whatsapp_tags_color_check"),
        ),
        sa.ForeignKeyConstraint(
            ["channel_id"],
            ["whatsapp_channels.id"],
            name=op.f("whatsapp_tags_channel_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("whatsapp_tags_pkey")),
        sa.UniqueConstraint("public_id", name=op.f("whatsapp_tags_public_id_key")),
    )
    op.create_index(
        "whatsapp_tags_channel_name_key",
        "whatsapp_tags",
        ["channel_id", sa.text("lower(name)")],
        unique=True,
    )
    op.create_table(
        "whatsapp_chat_tags",
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("tag_id", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["chat_id"],
            ["whatsapp_chats.id"],
            name=op.f("whatsapp_chat_tags_chat_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tag_id"],
            ["whatsapp_tags.id"],
            name=op.f("whatsapp_chat_tags_tag_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("chat_id", "tag_id", name=op.f("whatsapp_chat_tags_pkey")),
    )
    op.create_index(op.f("whatsapp_chat_tags_tag_id_idx"), "whatsapp_chat_tags", ["tag_id"])
    op.execute(
        "CREATE TRIGGER whatsapp_chat_tags_notify AFTER INSERT OR DELETE ON whatsapp_chat_tags"
        " FOR EACH ROW EXECUTE FUNCTION whatsapp_notify_chat()"
    )
    op.execute(NOTIFY_TAG)
    op.execute(
        "CREATE TRIGGER whatsapp_tags_notify AFTER UPDATE OF name, color ON whatsapp_tags"
        " FOR EACH ROW EXECUTE FUNCTION whatsapp_notify_tag()"
    )


def downgrade() -> None:
    op.drop_table("whatsapp_chat_tags")
    op.drop_table("whatsapp_tags")
    op.execute("DROP FUNCTION whatsapp_notify_tag()")
