"""Chat do WhatsApp e chat interno: contato e localização. As coordenadas (`latitude`,
`longitude`) e o telefone do contato (`contact_phone`, só os dígitos) nas mensagens das duas
tabelas; o nome do contato e o da localização ficam no `body`. O chat interno passa a aceitar os
tipos `location` e `contact`.

Revision ID: 0063
Revises: 0062
Create Date: 2026-11-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0063"
down_revision: str | None = "0062"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("whatsapp_messages", "internal_messages")


def upgrade() -> None:
    for table in TABLES:
        op.add_column(table, sa.Column("latitude", sa.Float(), nullable=True))
        op.add_column(table, sa.Column("longitude", sa.Float(), nullable=True))
        op.add_column(table, sa.Column("contact_phone", sa.Text(), nullable=True))
    op.drop_constraint(op.f("internal_messages_kind_check"), "internal_messages", type_="check")
    op.create_check_constraint(
        op.f("internal_messages_kind_check"),
        "internal_messages",
        "kind IN ('text', 'image', 'video', 'audio', 'document', 'location', 'contact')",
    )


def downgrade() -> None:
    op.execute("DELETE FROM internal_messages WHERE kind IN ('location', 'contact')")
    op.drop_constraint(op.f("internal_messages_kind_check"), "internal_messages", type_="check")
    op.create_check_constraint(
        op.f("internal_messages_kind_check"),
        "internal_messages",
        "kind IN ('text', 'image', 'video', 'audio', 'document')",
    )
    for table in TABLES:
        op.drop_column(table, "contact_phone")
        op.drop_column(table, "longitude")
        op.drop_column(table, "latitude")
