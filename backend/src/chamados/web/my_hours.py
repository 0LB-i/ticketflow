"""Minhas horas (a aba de Relatórios `/relatorios/minhas-horas`, docs/14 §14.10): o tempo que a
pessoa lançou em cada dia da semana contra o expediente dela, e os dias do mês com horas
faltando. Só a própria pessoa, sem permissão especial; o papel Cliente não chega aqui
(page.ALLOWED_TO_CLIENTS). Os números vêm de `reports/my_hours.py`. Como o Histórico, sem os
filtros da tela, mas as abas levam os da tela de onde se veio."""

from datetime import date, datetime, timedelta

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from chamados.db.session import DB
from chamados.modules.reports import my_hours
from chamados.web.formatting import format_date, format_datetime, format_day, format_month
from chamados.web.page import LoggedPageDep
from chamados.web.reports import tab_links
from chamados.web.reports_state import ParamsDep, load_state

router = APIRouter()

URL = "/relatorios/minhas-horas"


def _parse(value: str | None, today: date) -> date:
    try:
        return date.fromisoformat(value) if value else today
    except ValueError:
        return today


@router.get(URL)
async def my_hours_page(
    page: LoggedPageDep, db: DB, params: ParamsDep, semana: str | None = None
) -> HTMLResponse:
    """`semana`: qualquer dia dela (AAAA-MM-DD); sem ela, a semana de hoje."""
    state = await load_state(page, db, params)
    today = datetime.now(my_hours.TZ).date()
    monday = my_hours.monday_of(_parse(semana, today))
    days = await my_hours.week(db, page.auth, monday)
    month = my_hours.month_of_week(monday)
    gaps = await my_hours.month_gaps(db, page.auth, month, today)
    names = page.t("minhasHoras.diasSemana").split("|")
    return page.render(
        "my_hours/index.html",
        tabs=tab_links(page, state),
        url=URL,
        days=days,
        today=today,
        monday=monday,
        current=monday == my_hours.monday_of(today),
        previous=(monday - timedelta(days=7)).isoformat(),
        next=(monday + timedelta(days=7)).isoformat(),
        range=f"{format_date(page.locale, monday)} – "
        f"{format_date(page.locale, monday + timedelta(days=6))}",
        weekday=lambda d: names[d.weekday()],
        short=lambda d: format_day(page.locale, d),
        # Só a hora ("14:05", "2:05 PM"): o dia já está no título.
        clock=lambda dt: format_datetime(page.locale, dt).split(", ")[1],
        expected=sum(d.expected for d in days),
        logged=sum(d.logged for d in days),
        missing=sum(d.missing(today) for d in days),
        month=format_month(page.locale, month),
        gaps=gaps,
        monday_of=my_hours.monday_of,
    )
