"""A migração do banco comparada com a do código. O código novo pode subir antes do `chamados db
upgrade` (o `--reload` do desenvolvimento, que reinicia o worker a cada arquivo salvo, ou um
deploy fora de ordem): o worker espera a migração em vez de consultar colunas que ainda não
existem."""

from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from chamados.cli import MIGRATIONS


def code_revisions() -> tuple[set[str], str | None]:
    """As migrações que o código conhece e a mais nova delas."""
    script = ScriptDirectory(str(MIGRATIONS))
    return {r.revision for r in script.walk_revisions()}, script.get_current_head()


async def pending(
    sessionmaker: async_sessionmaker[AsyncSession], known: set[str], head: str | None
) -> bool:
    """O banco está numa migração anterior à do código. Um banco numa migração que o código não
    conhece (mais nova) não segura nada."""
    async with sessionmaker() as db:
        current = await db.scalar(text("SELECT version_num FROM alembic_version"))
    return current in known and current != head
