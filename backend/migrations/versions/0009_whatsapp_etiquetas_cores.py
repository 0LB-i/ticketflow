"""Mais cores para as etiquetas do WhatsApp: de 6 para 14 (`TAG_COLORS`).

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-04
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = ("green", "teal", "blue", "violet", "red", "gray")
NEW = (
    "red",
    "orange",
    "amber",
    "yellow",
    "lime",
    "green",
    "teal",
    "cyan",
    "blue",
    "indigo",
    "violet",
    "fuchsia",
    "pink",
    "gray",
)


def _colors(colors: tuple[str, ...]) -> None:
    op.drop_constraint(op.f("whatsapp_tags_color_check"), "whatsapp_tags", type_="check")
    op.create_check_constraint(
        op.f("whatsapp_tags_color_check"), "whatsapp_tags", f"color IN {colors}"
    )


def upgrade() -> None:
    _colors(NEW)


def downgrade() -> None:
    # As etiquetas das cores novas voltam ao cinza.
    op.execute(f"UPDATE whatsapp_tags SET color = 'gray' WHERE color NOT IN {OLD}")
    _colors(OLD)
