"""O cronômetro das tarefas (ARCHITECTURE 3.5: Cronômetro): um por pessoa e chamado, contado no
servidor (fechar a página não para), e a pessoa pode ter vários rodando em chamados diferentes.

- **Iniciar:** quem pode adicionar tarefa no chamado (a ação `comment`). Depois de Parar,
  Iniciar continua de onde parou (soma as voltas).
- **Parar e Descartar:** basta ver o chamado (um chamado concluído com o cronômetro ligado
  ainda o deixa parar).
- **O tempo:** arredondado para cima, em minutos (qualquer minuto começado conta inteiro), no
  mínimo 1. Parado, ele preenche o "Tempo gasto" da tarefa nova; a tarefa salva com tempo
  leva a hora em que ele parou (`done_at`: os relatórios contam o trabalho até ali) e o tira.

Só pela tela do chamado: não há rota na API nem auditoria, como na agenda (é o rascunho do tempo
de cada um; a tarefa salva é que vale).
"""

import math
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from chamados.modules.identity.deps import Auth
from chamados.modules.tickets import service
from chamados.modules.tickets.models import Ticket, TicketTimer
from chamados.modules.tickets.visibility import ticket_visibility_filter


def now() -> datetime:
    return datetime.now(UTC)


def elapsed(timer: TicketTimer, at: datetime) -> int:
    """Os segundos contados até `at`, com as voltas anteriores."""
    running = (at - timer.running_since).total_seconds() if timer.running_since else 0
    return timer.seconds + max(0, int(running))


def minutes(seconds: int) -> int:
    """Para cima: 12 min 05 s → 13 min; no mínimo 1."""
    return max(1, math.ceil(seconds / 60))


async def get(db: AsyncSession, ticket: Ticket, auth: Auth) -> TicketTimer | None:
    return await db.scalar(
        select(TicketTimer).where(
            TicketTimer.ticket_id == ticket.id, TicketTimer.user_id == auth.user.id
        )
    )


async def start(db: AsyncSession, auth: Auth, ticket: Ticket, counted: int = 0) -> None:
    """Liga o cronômetro. `counted`: os segundos que ele já contou antes de o chamado existir (o
    cronômetro do formulário do chamado novo)."""
    service.require(auth, ticket, "comment")
    timer = await get(db, ticket, auth)
    if timer is None:
        timer = TicketTimer(ticket_id=ticket.id, user_id=auth.user.id, seconds=counted)
        db.add(timer)
    if timer.running_since is None:
        timer.running_since = now()
    await db.commit()


async def stop(db: AsyncSession, auth: Auth, ticket: Ticket) -> None:
    timer = await get(db, ticket, auth)
    if timer is not None and timer.running_since is not None:
        t = now()
        timer.seconds = elapsed(timer, t)
        timer.running_since = None
        timer.stopped_at = t
        await db.commit()


async def discard(db: AsyncSession, auth: Auth, ticket: Ticket) -> None:
    await db.execute(
        delete(TicketTimer).where(
            TicketTimer.ticket_id == ticket.id, TicketTimer.user_id == auth.user.id
        )
    )
    await db.commit()


@dataclass
class Running:
    number: int
    title: str
    seconds: int


async def running(db: AsyncSession, auth: Auth) -> list[Running]:
    """Os cronômetros ligados da pessoa (o aviso do topo), só dos chamados que ela ainda vê, do
    que começou antes para o mais recente."""
    rows = await db.scalars(
        select(TicketTimer)
        .join(Ticket, Ticket.id == TicketTimer.ticket_id)
        .where(
            TicketTimer.user_id == auth.user.id,
            TicketTimer.running_since.is_not(None),
            ticket_visibility_filter(auth.actor),
        )
        .order_by(TicketTimer.running_since)
    )
    t = now()
    return [Running(r.ticket.number, r.ticket.title, elapsed(r, t)) for r in rows.unique()]
