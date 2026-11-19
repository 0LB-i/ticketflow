"""O estado `passkey_required` do número do WhatsApp: a ponte avisa que o WhatsApp exigiu a passkey
da conta no pareamento, e o número ficava guardado como `pairing`.

Revision ID: 0060
Revises: 0059
Create Date: 2026-11-19
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0060"
down_revision: str | None = "0059"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = "state IN ('new', 'pairing', 'connected', 'disconnected', 'logged_out')"
NEW = "state IN ('new', 'pairing', 'connected', 'disconnected', 'logged_out', 'passkey_required')"


def upgrade() -> None:
    op.drop_constraint(op.f("whatsapp_channels_state_check"), "whatsapp_channels", type_="check")
    op.create_check_constraint(op.f("whatsapp_channels_state_check"), "whatsapp_channels", NEW)


def downgrade() -> None:
    # A ponte apaga a sessão quando a passkey é exigida: o número volta a "não conectado".
    op.execute("UPDATE whatsapp_channels SET state = 'new' WHERE state = 'passkey_required'")
    op.drop_constraint(op.f("whatsapp_channels_state_check"), "whatsapp_channels", type_="check")
    op.create_check_constraint(op.f("whatsapp_channels_state_check"), "whatsapp_channels", OLD)
