"""A fila sem transação aberta durante a tarefa, e várias tarefas demoradas ao mesmo tempo.

- `jobs.status` ganha `running`: o worker marca a tarefa (e conta a tentativa) e faz o commit antes
  de rodá-la. Antes, a linha ficava travada (FOR UPDATE) até o fim, e o envio de um vídeo ao
  WhatsApp segurava uma transação por até 30 min: nesse tempo, o vacuum não limpava nenhuma tabela.
  Em execução, `run_after` é o prazo dela: passado, o worker caiu, e ela volta a ser pega.
- `jobs.group_key`: as tarefas do mesmo grupo (o `whatsapp.send` de uma conversa) rodam uma por
  vez, na ordem; as de grupos diferentes, ao mesmo tempo.

Revision ID: 0077
Revises: 0076
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0077"
down_revision: str | None = "0076"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(op.f("jobs_status_check"), "jobs", type_="check")
    op.create_check_constraint(
        op.f("jobs_status_check"), "jobs", "status IN ('queued', 'running', 'done', 'failed')"
    )
    op.add_column("jobs", sa.Column("group_key", sa.Text(), nullable=True))
    op.drop_index("jobs_ready_idx", table_name="jobs")
    op.create_index(
        "jobs_ready_idx",
        "jobs",
        ["run_after"],
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )
    op.create_index(
        "jobs_group_idx",
        "jobs",
        ["group_key", "id"],
        postgresql_where=sa.text("group_key IS NOT NULL AND status IN ('queued', 'running')"),
    )


def downgrade() -> None:
    # A que estava rodando volta para a fila (o código antigo a pega de novo).
    op.execute("UPDATE jobs SET status = 'queued', run_after = now() WHERE status = 'running'")
    op.drop_index("jobs_group_idx", table_name="jobs")
    op.drop_index("jobs_ready_idx", table_name="jobs")
    op.create_index(
        "jobs_ready_idx", "jobs", ["run_after"], postgresql_where=sa.text("status = 'queued'")
    )
    op.drop_column("jobs", "group_key")
    op.drop_constraint(op.f("jobs_status_check"), "jobs", type_="check")
    op.create_check_constraint(
        op.f("jobs_status_check"), "jobs", "status IN ('queued', 'done', 'failed')"
    )
