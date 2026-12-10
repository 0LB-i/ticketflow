"""Outbox e fila de tarefas no PostgreSQL (ADR 0003): sem broker, transacional com os dados."""

from collections.abc import Awaitable, Callable, Collection, Mapping
from datetime import datetime, time, timedelta
from typing import Any

import structlog
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from chamados.config import Settings
from chamados.core.timezone import LOCAL_TZ as TZ  # o horário das rotinas
from chamados.modules.identity import idempotency
from chamados.modules.identity.models import IdempotencyKey
from chamados.modules.jobs.models import Job, OutboxEvent

log = structlog.get_logger(__name__)

KEEP_DONE = timedelta(days=7)  # tarefas concluídas e eventos processados
KEEP_FAILED = timedelta(days=30)  # tarefas que falharam de vez, para investigar
# Prazo de uma tarefa em execução: passado, o worker caiu nela, e ela volta a ser pega.
LEASE = timedelta(minutes=10)

# Uma tarefa recebe a própria sessão (faz commit do seu trabalho), as configurações e os args.
Task = Callable[[AsyncSession, Settings, dict[str, Any]], Awaitable[None]]
# Um handler transforma um evento do outbox em tarefas (enqueue), na sessão do repasse.
Handler = Callable[[AsyncSession, Settings, OutboxEvent], Awaitable[None]]


def publish(db: AsyncSession, event_type: str, **payload: Any) -> None:
    """Grava o evento no outbox, na transação de quem chama: um rollback o desfaz junto."""
    db.add(OutboxEvent(event_type=event_type, payload=payload))


def enqueue(
    db: AsyncSession,
    task: str,
    *,
    group_key: str | None = None,
    max_attempts: int | None = None,
    **args: Any,
) -> None:
    """`group_key`: as tarefas do mesmo grupo rodam uma por vez, na ordem em que entraram.
    `max_attempts`: menos tentativas que as 5 de sempre (ex.: quem espera a resposta no chat)."""
    job = Job(task=task, args=args, group_key=group_key)
    if max_attempts is not None:
        job.max_attempts = max_attempts
    db.add(job)


def enqueue_at(
    db: AsyncSession, run_after: datetime, task: str, *, group_key: str | None = None, **args: Any
) -> None:
    """A tarefa só roda a partir de `run_after` (um envio agendado, ou espaçado)."""
    db.add(Job(task=task, args=args, run_after=run_after, group_key=group_key))


async def relay(
    db: AsyncSession, settings: Settings, handlers: Mapping[str, Handler], limit: int = 100
) -> int:
    """Repassa um lote do outbox aos handlers e marca os eventos como processados, numa transação
    só: as tarefas e o `processed_at` entram juntos. Devolve quantos eventos foram repassados.

    Um handler que falha não trava os outros: o que ele fez é desfeito, o erro fica no evento e vai
    para o log. Evento sem handler só é marcado.
    """
    events = (
        await db.scalars(
            select(OutboxEvent)
            .where(OutboxEvent.processed_at.is_(None))
            .order_by(OutboxEvent.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    ).all()
    for event in events:
        handler = handlers.get(event.event_type)
        if handler is not None:
            try:
                async with db.begin_nested():
                    await handler(db, settings, event)
            except Exception as e:
                event.error = f"{type(e).__name__}: {e}"
                log.exception("evento_falhou", event_id=event.id, event_type=event.event_type)
        event.processed_at = func.now()
    await db.commit()
    return len(events)


def retry_delay(attempts: int) -> timedelta:
    """Espera antes da próxima tentativa: 30 s, 2 min, 8 min, 32 min."""
    return timedelta(seconds=30 * 4 ** (attempts - 1))


async def run_next(
    sessionmaker: async_sessionmaker[AsyncSession],
    settings: Settings,
    tasks: Mapping[str, Task],
    gave_up: Mapping[str, Task] | None = None,
    *,
    only: Collection[str] | None = None,
    skip: Collection[str] = (),
    lease: timedelta = LEASE,
) -> bool:
    """Pega a próxima tarefa pronta e a executa. Devolve False se não havia nenhuma.

    A tarefa é marcada `running`, com a tentativa contada e o prazo em `run_after` (`lease`), e o
    commit vem antes de rodá-la: nenhuma transação fica aberta durante ela (uma transação longa
    impede o vacuum de limpar o banco inteiro). Outro worker não a pega (FOR UPDATE SKIP LOCKED
    na marcação, depois o `running`); se este cair, passado o prazo ela volta a ser pega, e a
    tentativa já foi contada. A entrega é "pelo menos uma vez": a tarefa roda numa sessão
    própria, e se gravar o fim falhar, ela roda de novo. No mesmo `group_key`, uma por vez e na
    ordem: nenhuma roda enquanto outra do grupo roda, nem passa à frente de uma mais antiga na
    fila (já na hora, ou esperando a próxima tentativa); só a que espera um horário marcado sem
    ter sido tentada não segura as outras. `gave_up`: o que fazer quando a tarefa falha de vez
    (ex.: marcar a mensagem como não enviada), com os args. `only` e `skip`: as tarefas desta
    fila (o worker roda as demoradas em filas à parte).
    """
    other = aliased(Job)
    ahead = (
        select(other.id)
        .where(
            other.group_key == Job.group_key,
            or_(
                # Uma do grupo rodando segura todas as outras: uma por vez (a nova tentativa de
                # uma mais antiga também espera a mais nova que já começou).
                and_(other.status == "running", other.id != Job.id),
                # Uma mais antiga na fila segura as mais novas: já na hora, ou esperando a próxima
                # tentativa (senão a mais nova passaria à frente e a ordem quebraria). A que espera
                # um horário marcado sem ter sido tentada (o envio espaçado para os grupos) não
                # segura.
                and_(
                    other.status == "queued",
                    other.id < Job.id,
                    or_(other.run_after <= func.now(), other.attempts > 0),
                ),
            ),
        )
        .exists()
    )
    query = select(Job).where(
        Job.status.in_(("queued", "running")), Job.run_after <= func.now(), ~ahead
    )
    if only is not None:
        query = query.where(Job.task.in_(only))
    if skip:
        query = query.where(Job.task.not_in(skip))
    async with sessionmaker() as db:
        job = await db.scalar(
            query.order_by(Job.run_after, Job.id).limit(1).with_for_update(skip_locked=True, of=Job)
        )
        if job is None:
            return False
        job.status = "running"
        job.attempts += 1
        job.run_after = func.now() + lease
        await db.commit()
    error: str | None = None
    if job.attempts > job.max_attempts:
        # Pega de novo depois do prazo na última tentativa: o worker caiu nela (sem isso, uma
        # tarefa que derruba o worker voltaria para sempre).
        error = "O worker parou durante a tarefa."
        log.error("tarefa_falhou", job_id=job.id, task=job.task, attempts=job.attempts, error=error)
    else:
        try:
            async with sessionmaker() as session:
                await tasks[job.task](session, settings, job.args)
        except Exception as e:
            error = f"{type(e).__name__}: {e}"
            if job.attempts >= job.max_attempts:
                log.exception("tarefa_falhou", job_id=job.id, task=job.task, attempts=job.attempts)
            else:
                log.warning(
                    "tarefa_vai_tentar_de_novo",
                    job_id=job.id,
                    task=job.task,
                    attempts=job.attempts,
                    error=error,
                )
    if error is None:
        values: dict[str, Any] = {"status": "done", "finished_at": func.now()}
    elif job.attempts >= job.max_attempts:
        values = {"status": "failed", "finished_at": func.now(), "last_error": error}
    else:
        values = {
            "status": "queued",
            "run_after": func.now() + retry_delay(job.attempts),
            "last_error": error,
        }
    async with sessionmaker() as db:
        # Só a desta tentativa: passado o prazo, outra fila pode tê-la pego de novo, e o fim (e o
        # desfecho) é dela.
        result = await db.execute(
            update(Job).where(Job.id == job.id, Job.attempts == job.attempts).values(values)
        )
        if not result.rowcount:  # type: ignore[attr-defined]
            log.warning(
                "tarefa_retomada_por_outra_fila",
                job_id=job.id,
                task=job.task,
                attempts=job.attempts,
            )
            return True
        if values["status"] == "failed" and (give_up := (gave_up or {}).get(job.task)):
            # Antes do commit do `failed` (a linha segue travada por esta transação): se o processo
            # cair entre os dois, a tarefa volta passado o prazo e o desfecho roda de novo (ele só
            # muda o que ainda não mudou). Antes, a mensagem podia ficar "enviando" para sempre.
            try:
                async with sessionmaker() as session:
                    await give_up(session, settings, job.args)
            except Exception:
                log.exception("tarefa_falhou_sem_desfecho", job_id=job.id, task=job.task)
        await db.commit()
    if error is None:
        log.info("tarefa_concluida", job_id=job.id, task=job.task)
    return True


async def schedule(db: AsyncSession, routines: Mapping[str, time], now: datetime) -> None:
    """Agenda as rotinas do dia (fuso da máquina), no horário de cada uma. A `dedup_key` garante uma
    por dia, mesmo com dois workers; um worker que sobe depois do horário a roda na hora."""
    day = now.astimezone(TZ).date()
    keys = {f"{task}:{day.isoformat()}": task for task in routines}
    existing = set((await db.scalars(select(Job.dedup_key).where(Job.dedup_key.in_(keys)))).all())
    missing = [
        {"task": task, "dedup_key": key, "run_after": datetime.combine(day, routines[task], TZ)}
        for key, task in keys.items()
        if key not in existing
    ]
    if missing:
        await db.execute(
            insert(Job).values(missing).on_conflict_do_nothing(index_elements=["dedup_key"])
        )
    await db.commit()


async def cleanup(db: AsyncSession, _settings: Settings, _args: dict[str, Any]) -> None:
    """Rotina diária: sem ela, a fila, o outbox e as Idempotency-Key crescem para sempre."""
    await db.execute(delete(OutboxEvent).where(OutboxEvent.processed_at < func.now() - KEEP_DONE))
    await db.execute(
        delete(IdempotencyKey).where(IdempotencyKey.created_at < func.now() - idempotency.KEEP)
    )
    await db.execute(
        delete(Job).where(
            or_(
                and_(Job.status == "done", Job.finished_at < func.now() - KEEP_DONE),
                and_(Job.status == "failed", Job.finished_at < func.now() - KEEP_FAILED),
            )
        )
    )
    await db.commit()
