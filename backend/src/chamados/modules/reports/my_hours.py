"""Minhas horas (a aba de Relatórios `/relatorios/minhas-horas`): o tempo que a própria pessoa
lançou nas tarefas, dia a dia numa semana, contra o expediente dela, para achar os dias com horas
faltando antes do fechamento do mês (docs/14 §14.10).

As tarefas contam como nos relatórios: as da pessoa, não removidas, com tempo, pelo dia de
`done_at` no fuso da máquina, nos chamados que ela vê (`ticket_visibility_filter`). A meta do dia
é o expediente dela (`work_hours.Calendar`: o próprio, o do grupo ou o da instalação, sem o
intervalo; zero na folga e no feriado). Falta hora num dia de trabalho já passado (hoje ainda não
conta) com menos tempo lançado que o expediente.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import Date, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from chamados.core.timezone import LOCAL_TZ
from chamados.modules.clients.models import Client
from chamados.modules.identity.deps import Auth
from chamados.modules.system.work_hours import Calendar, load_calendar
from chamados.modules.tickets.models import Ticket, TicketComment
from chamados.modules.tickets.visibility import ticket_visibility_filter

TZ = LOCAL_TZ


@dataclass
class Task:
    done_at: datetime
    ticket_number: int
    ticket_title: str
    client: str | None
    minutes: int


@dataclass
class Day:
    day: date
    expected: int  # minutos do expediente; 0 na folga e no feriado
    tasks: list[Task] = field(default_factory=list)

    @property
    def logged(self) -> int:
        return sum(t.minutes for t in self.tasks)

    def missing(self, today: date) -> int:
        """Os minutos que faltam num dia de trabalho já passado; 0 nos outros."""
        if self.day >= today or not self.expected:
            return 0
        return max(0, self.expected - self.logged)


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def expected_minutes(cal: Calendar, user_id: int, day: date) -> int:
    window = cal.window(user_id, day)
    return sum(int((b - a).total_seconds()) // 60 for a, b in window or ())


async def _tasks(db: AsyncSession, auth: Auth, first: date, last: date) -> list[tuple[date, Task]]:
    local_day = cast(func.timezone(TZ.key, TicketComment.done_at), Date)
    rows = await db.execute(
        select(
            local_day,
            TicketComment.done_at,
            Ticket.number,
            Ticket.title,
            func.coalesce(Client.trade_name, Client.name),
            TicketComment.time_spent_minutes,
        )
        .join(Ticket, Ticket.id == TicketComment.ticket_id)
        .outerjoin(Client, Client.id == Ticket.client_id)
        .where(
            TicketComment.author_id == auth.user.id,
            TicketComment.deleted_at.is_(None),
            TicketComment.time_spent_minutes.is_not(None),
            local_day >= first,
            local_day <= last,
            ticket_visibility_filter(auth.actor),
        )
        .order_by(TicketComment.done_at, TicketComment.id)
    )
    return [
        (day, Task(done, number, title, client, minutes or 0))  # o filtro já tira o sem tempo
        for day, done, number, title, client, minutes in rows
    ]


async def days(db: AsyncSession, auth: Auth, first: date, last: date) -> list[Day]:
    """Cada dia de `first` a `last`, com a meta e as tarefas da pessoa."""
    cal = await load_calendar(db)
    result = {
        first + timedelta(days=i): Day(
            first + timedelta(days=i),
            expected_minutes(cal, auth.user.id, first + timedelta(days=i)),
        )
        for i in range((last - first).days + 1)
    }
    for day, task in await _tasks(db, auth, first, last):
        result[day].tasks.append(task)
    return list(result.values())


async def week(db: AsyncSession, auth: Auth, any_day: date) -> list[Day]:
    monday = monday_of(any_day)
    return await days(db, auth, monday, monday + timedelta(days=6))


def month_of_week(monday: date) -> date:
    """O mês de uma semana: o da quinta-feira dela (a semana que vira o mês fica com o que tem
    mais dias), como o primeiro dia dele."""
    return (monday + timedelta(days=3)).replace(day=1)


async def month_gaps(db: AsyncSession, auth: Auth, month: date, today: date) -> list[Day]:
    """Os dias do mês, até ontem, com horas faltando."""
    last = (month + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    last = min(last, today - timedelta(days=1))
    if last < month:
        return []
    return [d for d in await days(db, auth, month, last) if d.missing(today)]
