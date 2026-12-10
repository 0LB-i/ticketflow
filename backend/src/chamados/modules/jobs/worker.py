"""O processo `chamados worker` (ticketflow-worker.service): repassa o outbox, agenda as rotinas
e executa as tarefas da fila: uma por vez, e as demoradas (o envio ao WhatsApp) em `SLOW_LANES`
filas ao lado. SIGTERM ou SIGINT encerram depois das tarefas em curso.

Um erro de banco (PostgreSQL fora do ar) derruba o processo; o systemd o sobe de novo.
"""

import asyncio
import signal
from contextlib import suppress
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import psycopg
import structlog
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from chamados.config import Settings
from chamados.core.timezone import LOCAL_TZ
from chamados.db import revision
from chamados.db.engine import create_engine
from chamados.db.session import make_sessionmaker
from chamados.modules.attachments.service import purge
from chamados.modules.audit import service as audit
from chamados.modules.internal_chat import agent
from chamados.modules.internal_chat.service import AGENT_TASK
from chamados.modules.jobs import service
from chamados.modules.notifications import handlers
from chamados.modules.notifications.tasks import send_email
from chamados.modules.system.router import get_audit_retention
from chamados.modules.whatsapp import consumer as whatsapp_consumer
from chamados.modules.whatsapp.bridge import get_bridge
from chamados.modules.whatsapp.channels import run_broadcast
from chamados.modules.whatsapp.messages import give_up_send, request_avatars, retry_send

log = structlog.get_logger(__name__)

# Espera de reserva quando não há nada a fazer: o aviso do banco (`Waker`) acorda antes. Ela pega
# o que fica pronto sem INSERT (a próxima tentativa, o envio espaçado, as rotinas, pelo
# `run_after`) e cobre a escuta fora do ar.
IDLE_SECONDS = 2
CHANNEL = "jobs"  # os gatilhos jobs_notify da migração base, no INSERT em jobs e outbox
RETRY_SECONDS = 2.0  # escuta fora do ar: tenta de novo depois disto
MIGRATION_RETRY_SECONDS = 5  # banco atrás do código: confere de novo depois disto


class Waker:
    """Acorda as filas do worker quando entra uma tarefa ou um evento do outbox (LISTEN no canal
    `jobs`, numa conexão fora do pool, que volta sozinha). Quem vai procurar trabalho pega antes o
    `current()` e espera nele (`idle`): o aviso que chega no meio da procura não se perde."""

    def __init__(self, database_url: str) -> None:
        url = make_url(database_url).set(drivername="postgresql")
        self._url = url.render_as_string(hide_password=False)
        self._event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def current(self) -> asyncio.Event:
        return self._event

    def _wake(self) -> None:
        self._event.set()
        self._event = asyncio.Event()

    def start(self) -> None:
        self._task = asyncio.create_task(self._listen())

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task

    async def _listen(self) -> None:
        down = False
        while True:
            try:
                async with await psycopg.AsyncConnection.connect(
                    self._url, autocommit=True, keepalives_idle=30
                ) as conn:
                    await conn.execute(f"LISTEN {CHANNEL}")
                    if down:
                        log.info("fila_avisos_de_volta")
                        down = False
                    self._wake()  # o que entrou antes da escuta (ou enquanto ela estava fora)
                    async for _ in conn.notifies():
                        self._wake()
            except asyncio.CancelledError:
                raise
            except Exception:
                # Sem os avisos, a fila continua pela espera de reserva.
                if not down:
                    log.warning("fila_avisos_sem_conexao", exc_info=True)
                    down = True
                await asyncio.sleep(RETRY_SECONDS)


async def idle(wake: asyncio.Event, stop: asyncio.Event) -> None:
    """Espera o aviso, a parada ou a reserva (`IDLE_SECONDS`), o que vier primeiro."""
    waits = {asyncio.ensure_future(wake.wait()), asyncio.ensure_future(stop.wait())}
    try:
        await asyncio.wait(waits, timeout=IDLE_SECONDS, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for wait in waits:
            wait.cancel()


async def _purge_attachments(db: AsyncSession, settings: Settings, _args: dict[str, Any]) -> None:
    log.info("anexos_nao_vinculados_apagados", total=await purge(db, settings.files_dir))


async def _purge_audit(db: AsyncSession, _settings: Settings, _args: dict[str, Any]) -> None:
    """A auditoria e as sessões mais antigas que o prazo das Configurações (sem prazo, nada)."""
    months = (await get_audit_retention(db)).months
    logs, sessions = await audit.purge(db, months, datetime.now(UTC))
    log.info("auditoria_apagada", registros=logs, sessoes=sessions)


async def _send_whatsapp(db: AsyncSession, settings: Settings, args: dict[str, Any]) -> None:
    scheduled = bool(args.get("scheduled"))
    await retry_send(db, get_bridge(settings), int(args["message_id"]), scheduled=scheduled)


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
    "audit.purge": _purge_audit,
    AGENT_TASK: agent.reply,
    "jobs.cleanup": service.cleanup,
    "notifications.send_email": send_email,
    "whatsapp.avatars": _whatsapp_avatars,
    "whatsapp.broadcast": _whatsapp_broadcast,
    "whatsapp.send": _send_whatsapp,
}
# O que fazer quando a tarefa falha de vez (a 5ª tentativa).
GAVE_UP: dict[str, service.Task] = {
    AGENT_TASK: agent.gave_up,
    "whatsapp.send": _whatsapp_send_failed,
}
# Tarefas demoradas, em filas à parte: subir um vídeo grande ao WhatsApp leva até 30 min, e o
# assistente do chat interno pode pensar por minutos; os e-mails e as outras tarefas não esperam.
SLOW = frozenset({AGENT_TASK, "whatsapp.send"})
# Quantas rodam ao mesmo tempo: o vídeo de uma conversa não segura o áudio de outra. O worker só
# espera a ponte (que sobe os arquivos ao mesmo tempo); as da mesma conversa vão uma por vez, na
# ordem (o `group_key` do whatsapp.send).
SLOW_LANES = 8
# O prazo delas: a ponte desiste do envio em 30 min (whatsapp.bridge.send_media). Passado o prazo,
# o worker caiu no meio e a tarefa volta; antes disso, o arquivo que a ponte terminou de subir já
# virou "entregue" pelos ticks, e a tarefa não o manda de novo (só envia a `pending`).
SLOW_LEASE = timedelta(minutes=40)
# Rotinas diárias (docs/10 §10.11), no horário da máquina.
ROUTINES = {
    "attachments.purge": time(3, 0),
    "audit.purge": time(3, 15),
    "jobs.cleanup": time(3, 30),
}
# Eventos do outbox que viram tarefas: os e-mails dos chamados (docs/10 §10.10).
HANDLERS: dict[str, service.Handler] = handlers.HANDLERS


async def schedule_routines(
    sessionmaker: async_sessionmaker[AsyncSession], last: date | None
) -> date:
    """Agenda as rotinas do dia (`service.schedule`) só quando o dia (o da máquina) muda desde
    `last`, o último conferido; na partida (`None`), sempre. A resposta só muda na virada do dia:
    conferir a cada volta (a cada 2 s e a cada aviso do banco) eram ~43 mil consultas por dia.
    Devolve o dia conferido."""
    now = datetime.now(UTC)
    today = now.astimezone(LOCAL_TZ).date()
    if today != last:
        async with sessionmaker() as db:
            await service.schedule(db, ROUTINES, now)
    return today


async def tick(sessionmaker: async_sessionmaker[AsyncSession], settings: Settings) -> bool:
    """Uma volta do loop. Devolve False se não havia nada a fazer."""
    async with sessionmaker() as db:
        relayed = await service.relay(db, settings, HANDLERS)
    ran = await service.run_next(sessionmaker, settings, TASKS, GAVE_UP, skip=SLOW)
    return relayed > 0 or ran


async def slow_lane(
    sessionmaker: async_sessionmaker[AsyncSession],
    settings: Settings,
    stop: asyncio.Event,
    waker: Waker,
) -> None:
    """Uma fila das tarefas demoradas (`SLOW`), ao lado da principal (o worker roda `SLOW_LANES`
    delas). Um erro (ex.: banco fora do ar) vai para o log e ela continua, como o consumidor do
    WhatsApp."""
    while not stop.is_set():
        wake = waker.current()
        try:
            ran = await service.run_next(
                sessionmaker, settings, TASKS, GAVE_UP, only=SLOW, lease=SLOW_LEASE
            )
        except Exception:
            log.exception("fila_demorada_falhou")
            ran = False
        if not ran:
            await idle(wake, stop)


async def wait_for_migration(
    sessionmaker: async_sessionmaker[AsyncSession], stop: asyncio.Event
) -> None:
    """Com o banco numa migração anterior à do código (o código novo subiu antes do `chamados db
    upgrade`), espera, sem rodar nada: o loop cairia na primeira consulta a uma coluna nova, e o
    `--reload` do desenvolvimento só o subiria de novo com outro arquivo salvo. O banco só avança,
    então basta conferir na partida (o consumidor do WhatsApp também confere, a cada volta)."""
    known, head = revision.code_revisions()
    waiting = False
    while not stop.is_set() and await revision.pending(sessionmaker, known, head):
        if not waiting:
            log.warning("worker_aguardando_migracao", migracao=head)
            waiting = True
        with suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), MIGRATION_RETRY_SECONDS)
    if waiting and not stop.is_set():
        log.info("worker_migracao_aplicada", migracao=head)


async def run(settings: Settings, stop: asyncio.Event) -> None:
    engine = create_engine(settings.database_url)
    sessionmaker = make_sessionmaker(engine)
    log.info("worker_iniciado")
    await wait_for_migration(sessionmaker, stop)
    # O que chega do WhatsApp corre ao lado da fila: uma tarefa demorada não atrasa as mensagens.
    whatsapp = asyncio.create_task(whatsapp_consumer.run(sessionmaker, settings, stop))
    waker = Waker(settings.database_url)
    waker.start()
    slow = [
        asyncio.create_task(slow_lane(sessionmaker, settings, stop, waker))
        for _ in range(SLOW_LANES)
    ]
    scheduled: date | None = None
    try:
        while not stop.is_set():
            wake = waker.current()
            scheduled = await schedule_routines(sessionmaker, scheduled)
            if not await tick(sessionmaker, settings):
                await idle(wake, stop)
    finally:
        stop.set()
        await whatsapp
        await asyncio.gather(*slow)
        await waker.close()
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
