"""A engine do app (a mesma do worker e do CLI) conecta com os prazos do PostgreSQL."""

import asyncio
from contextlib import AsyncExitStack

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from chamados.config import Settings
from chamados.db.engine import POOL_SIZE, create_engine


def test_prazos_da_engine(_no_ar: TestClient) -> None:
    engine: AsyncEngine = _no_ar.app.state.engine  # type: ignore[attr-defined]

    async def ler() -> tuple[str, str]:
        async with engine.connect() as conn:
            stmt = await conn.scalar(text("SHOW statement_timeout"))
            idle = await conn.scalar(text("SHOW idle_in_transaction_session_timeout"))
            return str(stmt), str(idle)

    assert _no_ar.portal is not None
    assert _no_ar.portal.call(ler) == ("1min", "5min")


def test_conexoes_ficam_abertas_depois_do_pico(settings: Settings) -> None:
    """Num pico, as conexões abertas continuam no pool depois de devolvidas: o próximo pico não
    paga de novo os ~15 ms de abrir cada uma (com o padrão, só 5 ficavam)."""

    async def pico() -> int:
        engine = create_engine(settings.database_url)
        try:
            async with AsyncExitStack() as todas:
                await asyncio.gather(
                    *(todas.enter_async_context(engine.connect()) for _ in range(POOL_SIZE))
                )
            return engine.pool.checkedin()  # type: ignore[attr-defined, no-any-return]
        finally:
            await engine.dispose()

    assert asyncio.run(pico()) == POOL_SIZE
