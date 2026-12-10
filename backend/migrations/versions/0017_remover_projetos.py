"""Tira os projetos (o quadro de etapas e setas da 0015), que saíram do sistema: apaga
`project_links`, `project_steps` e `projects`. O que eles faziam está em
docs/20-quadro-de-projetos.md. O `downgrade` as recria vazias, com o desenho da 0015.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-10
"""

import runpy
from collections.abc import Sequence
from pathlib import Path

from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("project_links")
    op.drop_table("project_steps")
    op.drop_table("projects")


def downgrade() -> None:
    runpy.run_path(str(Path(__file__).with_name("0015_projetos.py")))["upgrade"]()
