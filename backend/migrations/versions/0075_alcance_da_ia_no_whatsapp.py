"""A assistente de IA no WhatsApp: o cliente de cada conversa e o alcance do token.

- `whatsapp_chats.client_id`: o cliente da conversa, escolhido no painel pelos responsáveis do
  número (o grupo não tem telefone; na individual, corrige o que o telefone acharia). O filtro de
  saída do MCP só deixa a assistente citar os chamados e os contatos desse cliente.
- `api_tokens.whatsapp_channels`, `whatsapp_chats` e `whatsapp_groups`: os números que o token
  alcança (vazio: nenhum) e, neles, as conversas: todas, só os grupos ou só os grupos escolhidos.

Revision ID: 0075
Revises: 0074
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0075"
down_revision: str | None = "0074"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "whatsapp_chats",
        sa.Column(
            "client_id",
            sa.BigInteger(),
            sa.ForeignKey("clients.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "api_tokens",
        sa.Column(
            "whatsapp_channels",
            postgresql.ARRAY(postgresql.UUID()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
    )
    op.add_column(
        "api_tokens",
        sa.Column("whatsapp_chats", sa.Text(), server_default=sa.text("'all'"), nullable=False),
    )
    op.add_column(
        "api_tokens",
        sa.Column(
            "whatsapp_groups",
            postgresql.ARRAY(postgresql.UUID()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        op.f("api_tokens_whatsapp_chats_check"),
        "api_tokens",
        "whatsapp_chats IN ('all', 'groups', 'selected')",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("api_tokens_whatsapp_chats_check"), "api_tokens", type_="check")
    op.drop_column("api_tokens", "whatsapp_groups")
    op.drop_column("api_tokens", "whatsapp_chats")
    op.drop_column("api_tokens", "whatsapp_channels")
    op.drop_column("whatsapp_chats", "client_id")
