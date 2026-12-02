"""Leva o que chega da ponte do WhatsApp para o banco. Roda dentro do worker (`chamados worker`),
ao lado da fila de tarefas: pede os eventos à ponte (long-poll), grava numa transação e só então
confirma (`ack`), para a ponte apagar. Se o worker cair antes do commit, a ponte entrega de novo,
e o índice único das mensagens não deixa entrar duas vezes."""

import asyncio
from contextlib import suppress
from pathlib import Path
from typing import Any

import structlog
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from chamados.cli import MIGRATIONS
from chamados.config import Settings
from chamados.modules.whatsapp import service
from chamados.modules.whatsapp.bridge import Bridge, BridgeError, get_bridge, media_dir

log = structlog.get_logger(__name__)

WAIT_S = 25  # o long-poll: a ponte responde assim que chega um evento
RETRY_S = 5  # ponte fora do ar: tenta de novo depois disto
# A gravação que falha de novo espera o dobro da vez anterior, até isto: um erro que se repete
# (um bug no código) insere o lote e o desfaz a cada tentativa, e os índices das mensagens incham.
RETRY_MAX_S = 300
# Erro do próprio dado (SQLSTATE 22xxx: o NUL no texto, um número fora da faixa), que se repete a
# cada tentativa. Só ele é descartado: um bug no código (KeyError, TypeError), a migração faltando
# (a CHECK recusa) ou uma corrida passageira (IntegrityError) seguram o lote, sem perder nada.
INVALID = (DataError,)


def _backoff(failures: int) -> float:
    """A espera depois da falha número `failures` (1, 2…) seguida: 5 s, 10 s, 20 s… até 5 min."""
    return float(min(RETRY_S * 2 ** (failures - 1), RETRY_MAX_S))


def _revisions() -> tuple[set[str], str | None]:
    """As migrações que o código conhece e a mais nova delas."""
    script = ScriptDirectory(str(MIGRATIONS))
    return {r.revision for r in script.walk_revisions()}, script.get_current_head()


async def _migration_pending(
    sessionmaker: async_sessionmaker[AsyncSession], known: set[str], head: str | None
) -> bool:
    """O banco está numa migração anterior à do código (o código novo subiu antes do `chamados db
    upgrade`). Gravar falharia e a ponte entregaria o lote de novo a cada RETRY_S: cada tentativa
    insere o lote e desfaz, e os índices das mensagens incham (o vacuum não os encolhe). Um banco
    numa migração que o código não conhece (mais nova) não segura nada."""
    async with sessionmaker() as db:
        current = await db.scalar(text("SELECT version_num FROM alembic_version"))
    return current in known and current != head


async def drain(
    sessionmaker: async_sessionmaker[AsyncSession], bridge: Bridge, media: Path, wait: int
) -> int:
    """Um lote: grava os eventos pendentes e confirma. Devolve quantos foram gravados."""
    events = await bridge.events(wait)
    if not events:
        return 0
    try:
        async with sessionmaker() as db:
            await service.ingest(db, events, media)
    except INVALID:
        # Um evento que o banco nunca aceita (ex.: texto com o caractere NUL) travaria o lote para
        # sempre, e nada mais entraria: grava um por um e descarta só o que falhar. Banco fora do
        # ar ou migração faltando não caem aqui: o lote volta sem a confirmação.
        log.exception("whatsapp_lote_com_evento_invalido")
        for event in events:
            try:
                async with sessionmaker() as db:
                    await service.ingest(db, [event], media)
            except INVALID:
                log.exception(
                    "whatsapp_evento_descartado", seq=event.get("seq"), tipo=event.get("type")
                )
    await bridge.ack(max(int(e["seq"]) for e in events))
    return len(events)


async def run(
    sessionmaker: async_sessionmaker[AsyncSession], settings: Settings, stop: asyncio.Event
) -> None:
    bridge = get_bridge(settings)
    known, head = _revisions()
    down = False
    waiting = False
    failures = 0
    while not stop.is_set():
        try:
            if await _migration_pending(sessionmaker, known, head):
                # Os eventos ficam na ponte até a migração ser aplicada.
                if not waiting:
                    log.warning("whatsapp_aguardando_migracao", migracao=head)
                    waiting = True
                with suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), RETRY_S)
                continue
            waiting = False
            total = await _until_stop(
                drain(sessionmaker, bridge, media_dir(settings), WAIT_S), stop
            )
        except BridgeError:
            # Sem a ponte instalada ou fora do ar: avisa uma vez e continua tentando.
            if not down:
                log.warning("whatsapp_ponte_fora_do_ar")
                down = True
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), RETRY_S)
            continue
        except Exception:
            # A gravação falhou (ex.: banco fora do ar, um bug no código): os eventos continuam na
            # ponte, sem a confirmação. Sem isto, a tarefa morreria em silêncio e as mensagens
            # parariam de entrar até o worker reiniciar. A espera cresce a cada falha seguida.
            failures += 1
            log.exception("whatsapp_falha_ao_gravar", falhas_seguidas=failures)
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), _backoff(failures))
            continue
        failures = 0
        if down:
            log.info("whatsapp_ponte_de_volta")
            down = False
        if total:
            log.info("whatsapp_eventos_gravados", total=total)


async def _until_stop(work: Any, stop: asyncio.Event) -> int:
    """O long-poll segura até 25 s: o SIGTERM não espera por ele."""
    task = asyncio.ensure_future(work)
    stopper = asyncio.ensure_future(stop.wait())
    done, _ = await asyncio.wait({task, stopper}, return_when=asyncio.FIRST_COMPLETED)
    if task in done:
        stopper.cancel()
        return int(task.result())
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task
    return 0
