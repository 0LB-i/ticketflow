"""O processo `chamados worker` (ticketflow-worker.service): repassa o outbox, agenda as rotinas
e executa as tarefas da fila: uma por vez, e as demoradas (o envio ao WhatsApp) em `SLOW_LANES`
filas ao lado. SIGTERM ou SIGINT encerram depois das tarefas em curso.

Um erro de banco (PostgreSQL fora do ar) derruba o processo; o systemd o sobe de novo.
"""

import asyncio
import signal
from contextlib import suppress
from datetime import UTC, datetime, time, timedelta
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from chamados.config import Settings
from chamados.db.engine import create_engine
from chamados.db.session import make_sessionmaker
from chamados.modules.attachments.service import purge
from chamados.modules.jobs import service
from chamados.modules.notifications import handlers
from chamados.modules.notifications.tasks import send_email
from chamados.modules.whatsapp import consumer as whatsapp_consumer
from chamados.modules.whatsapp.bridge import get_bridge
from chamados.modules.whatsapp.service import (
    give_up_send,
    request_avatars,
    retry_send,
    run_broadcast,
)

log = structlog.get_logger(__name__)

IDLE_SECONDS = 2  # espera quando não há nada a fazer


async def _purge_attachments(db: AsyncSession, settings: Settings, _args: dict[str, Any]) -> None:
    log.info("anexos_nao_vinculados_apagados", total=await purge(db, settings.files_dir))


async def _send_whatsapp(db: AsyncSession, settings: Settings, args: dict[str, Any]) -> None:
    await retry_send(db, get_bridge(settings), int(args["message_id"]))


async def _whatsapp_send_failed(
    db: AsyncSession, _settings: Settings, args: dict[str, Any]
) -> None:
    await give_up_send(db, int(args["message_id"]))


async def _whatsapp_broadcast(db: AsyncSession, _settings: Settings, args: dict[str, Any]) -> None:
    await run_broadcast(db, int(args["broadcast_id"]))


async def _whatsapp_avatars(db: AsyncSession, settings: Settings, args: dict[str, Any]) -> None:
    await request_avatars(db, get_bridge(settings), int(args["channel_id"]))


TASKS: dict[str, service.Task] = {
    "attachments.purge": _purge_attachments,
    "jobs.cleanup": service.cleanup,
    "notifications.send_email": send_email,
    "whatsapp.avatars": _whatsapp_avatars,
    "whatsapp.broadcast": _whatsapp_broadcast,
    "whatsapp.send": _send_whatsapp,
}
# O que fazer quando a tarefa falha de vez (a 5ª tentativa).
GAVE_UP: dict[str, service.Task] = {"whatsapp.send": _whatsapp_send_failed}
# Tarefas demoradas, em filas à parte: subir um vídeo grande ao WhatsApp leva até 30 min, e os
# e-mails e as outras tarefas não esperam por ele.
SLOW = frozenset({"whatsapp.send"})
# Quantas rodam ao mesmo tempo: o vídeo de uma conversa não segura o áudio de outra. O worker só
# espera a ponte (que sobe os arquivos ao mesmo tempo); as da mesma conversa vão uma por vez, na
# ordem (o `group_key` do whatsapp.send).
SLOW_LANES = 8
# O prazo delas: a ponte desiste do envio em 30 min (whatsapp.bridge.send_media). Passado o prazo,
# o worker caiu no meio e a tarefa volta; antes disso, o arquivo que a ponte terminou de subir já
# virou "entregue" pelos ticks, e a tarefa não o manda de novo (só envia a `pending`).
SLOW_LEASE = timedelta(minutes=40)
# Rotinas diárias (docs/10 §10.11), no horário da máquina.
ROUTINES = {"attachments.purge": time(3, 0), "jobs.cleanup": time(3, 30)}
# Eventos do outbox que viram tarefas: os e-mails dos chamados (docs/10 §10.10).
HANDLERS: dict[str, service.Handler] = handlers.HANDLERS


async def tick(sessionmaker: async_sessionmaker[AsyncSession], settings: Settings) -> bool:
    """Uma volta do loop. Devolve False se não havia nada a fazer."""
    async with sessionmaker() as db:
        relayed = await service.relay(db, settings, HANDLERS)
    async with sessionmaker() as db:
        await service.schedule(db, ROUTINES, datetime.now(UTC))
    ran = await service.run_next(sessionmaker, settings, TASKS, GAVE_UP, skip=SLOW)
    return relayed > 0 or ran


async def slow_lane(
    sessionmaker: async_sessionmaker[AsyncSession], settings: Settings, stop: asyncio.Event
) -> None:
    """Uma fila das tarefas demoradas (`SLOW`), ao lado da principal (o worker roda `SLOW_LANES`
    delas). Um erro (ex.: banco fora do ar) vai para o log e ela continua, como o consumidor do
    WhatsApp."""
    while not stop.is_set():
        try:
            ran = await service.run_next(
                sessionmaker, settings, TASKS, GAVE_UP, only=SLOW, lease=SLOW_LEASE
            )
        except Exception:
            log.exception("fila_demorada_falhou")
            ran = False
        if not ran:
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), IDLE_SECONDS)


async def run(settings: Settings, stop: asyncio.Event) -> None:
    engine = create_engine(settings.database_url)
    sessionmaker = make_sessionmaker(engine)
    log.info("worker_iniciado")
    # O que chega do WhatsApp corre ao lado da fila: uma tarefa demorada não atrasa as mensagens.
    whatsapp = asyncio.create_task(whatsapp_consumer.run(sessionmaker, settings, stop))
    slow = [asyncio.create_task(slow_lane(sessionmaker, settings, stop)) for _ in range(SLOW_LANES)]
    try:
        while not stop.is_set():
            if not await tick(sessionmaker, settings):
                with suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), IDLE_SECONDS)
    finally:
        stop.set()
        await whatsapp
        await asyncio.gather(*slow)
        await engine.dispose()
        log.info("worker_encerrado")


def main(settings: Settings) -> None:
    async def start() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        await run(settings, stop)

    asyncio.run(start())
