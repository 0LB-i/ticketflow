"""Chat do WhatsApp: foto, vídeo ou áudio nas mensagens automáticas. O arquivo da resposta fora do
expediente fica no número (`whatsapp_channels.auto_reply_media_*`) e o de cada envio para os
grupos, no envio (`whatsapp_broadcasts.media_*`), na pasta media do WhatsApp; o texto do envio
passa a ser opcional (com o arquivo).

Revision ID: 0069
Revises: 0068
Create Date: 2026-11-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0069"
down_revision: str | None = "0068"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = (
    ("media_path", sa.Text()),
    ("media_mime", sa.Text()),
    ("media_name", sa.Text()),
    ("media_size", sa.BigInteger()),
)


def upgrade() -> None:
    for name, kind in COLUMNS:
        op.add_column("whatsapp_channels", sa.Column(f"auto_reply_{name}", kind, nullable=True))
        op.add_column("whatsapp_broadcasts", sa.Column(name, kind, nullable=True))
    op.alter_column("whatsapp_broadcasts", "body", nullable=True)
    op.create_check_constraint(
        op.f("whatsapp_broadcasts_content_check"),
        "whatsapp_broadcasts",
        "body IS NOT NULL OR media_path IS NOT NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("whatsapp_broadcasts_content_check"), "whatsapp_broadcasts", type_="check"
    )
    op.execute("DELETE FROM whatsapp_broadcasts WHERE body IS NULL")
    op.alter_column("whatsapp_broadcasts", "body", nullable=False)
    for name, _ in COLUMNS:
        op.drop_column("whatsapp_broadcasts", name)
        op.drop_column("whatsapp_channels", f"auto_reply_{name}")
