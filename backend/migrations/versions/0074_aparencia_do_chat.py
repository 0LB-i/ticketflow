"""Aparência do chat, escolhida em Meu perfil: a cor do balão das mensagens enviadas
(`users.chat_bubble`) e o fundo da conversa (`users.chat_wallpaper`), no WhatsApp e no chat
interno. Nulo é o padrão: o balão na cor da marca e o fundo que segue o tema.

Revision ID: 0074
Revises: 0073
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0074"
down_revision: str | None = "0073"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("chat_bubble", sa.Text(), nullable=True))
    op.add_column("users", sa.Column("chat_wallpaper", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "chat_wallpaper")
    op.drop_column("users", "chat_bubble")
