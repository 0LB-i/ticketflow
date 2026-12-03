"""A fila avisa o worker (LISTEN/NOTIFY no canal `jobs`), no lugar de ele perguntar a cada 2 s.

Gatilhos por comando (FOR EACH STATEMENT) em `jobs` e `outbox` fazem `pg_notify('jobs', '')` a cada
INSERT: o aviso só sai no commit, e o PostgreSQL junta os iguais da mesma transação (um lote de
tarefas é um aviso só). O worker acorda na hora: o arquivo, o áudio e o e-mail começam sem esperar
a próxima volta. A volta de 2 s continua de reserva (as tarefas que ficam prontas sem INSERT, pelo
`run_after`, e a escuta fora do ar).

Revision ID: 0078
Revises: 0077
Create Date: 2026-12-03
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0078"
down_revision: str | None = "0077"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NOTIFY = """
CREATE FUNCTION jobs_notify() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify('jobs', '');
    RETURN NULL;
END
$$
"""

TABLES = ("jobs", "outbox")


def upgrade() -> None:
    op.execute(NOTIFY)
    for table in TABLES:
        op.execute(
            f"CREATE TRIGGER {table}_notify AFTER INSERT ON {table}"
            " FOR EACH STATEMENT EXECUTE FUNCTION jobs_notify()"
        )


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"DROP TRIGGER {table}_notify ON {table}")
    op.execute("DROP FUNCTION jobs_notify()")
