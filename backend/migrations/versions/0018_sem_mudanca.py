"""Sem mudança no banco. O número era o das zonas do quadro de projetos, que saiu antes de ser
publicado (a 0017 tira os projetos); fica vazia porque a 0019 vem depois dela.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-10
"""

from collections.abc import Sequence

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
