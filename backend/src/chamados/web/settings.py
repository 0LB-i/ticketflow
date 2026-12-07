"""Configurações da instalação (docs/13: /admin/configuracoes): idioma, cores, status dos chamados,
expediente, o tamanho da página da lista de chamados, os filtros da tela de Relatórios e por
quanto tempo a auditoria fica guardada; os
logotipos ficam na tela Empresa (web/company.py).
Exige admin.settings (conferido aqui por `requires`: na API fica numa dependência que não roda na
chamada direta).
Cada seção grava pela rota da API dela.
"""

from collections.abc import Awaitable, Callable
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError

from chamados.core.i18n import LOCALES
from chamados.core.permissions import P
from chamados.db.session import DB
from chamados.modules.catalog import router as catalog_api
from chamados.modules.catalog.router import StatusCreate, StatusOrder, StatusOut, StatusUpdate
from chamados.modules.system import router as system_api
from chamados.modules.system.router import (
    AuditRetention,
    ReportFilters,
    SettingsUpdate,
    TicketList,
    get_audit_retention,
    get_report_filters,
    get_ticket_list,
)
from chamados.modules.system.work_hours import Schedule, WorkHoursIn, get_work_hours
from chamados.web import work_hours
from chamados.web.page import LoggedPage, check_csrf, requires
from chamados.web.palette import (
    COLOR_FIELDS,
    DEFAULT_COLORS,
    PRESETS,
    Colors,
    preview_styles,
    typed_colors,
)

router = APIRouter()

SettingsAdmin = Annotated[LoggedPage, requires(P.ADMIN_SETTINGS)]
Field = Annotated[str, Form()]
KINDS = ("open", "waiting", "delivered", "closed", "canceled")
PAGE_SIZES = (25, 50, 75, 100)  # as opções de TicketList.page_size; "todos" é o nulo
ALL_TICKETS = "todos"
RETENTION_MONTHS = (3, 6, 12, 24, 60)  # as opções de AuditRetention.months; "sempre" é o nulo
FOREVER = "sempre"
HOME = "/admin/configuracoes"
# Os filtros da tela de Relatórios que se desligam (ReportFilters), com o rótulo de lá.
REPORT_FILTERS = {
    "period": "relatorios.periodo",
    "team": "relatorios.grupo",
    "person": "relatorios.pessoa",
    "status": "relatorios.status",
    "compare": "relatorios.comparacao.campo",
}


def format_date(locale: str, value: date) -> str:
    """Data curta como o Intl do navegador: "25/12/2026" ou "12/25/2026"."""
    if locale == "en":
        return f"{value.month}/{value.day}/{value.year}"
    return value.strftime("%d/%m/%Y")


def _removal_notice(page: LoggedPage, status: StatusOut, statuses: list[StatusOut]) -> str:
    """Para onde vão os chamados: o padrão do comportamento, ou o próximo, se o removido é o
    padrão."""
    others = [s for s in statuses if s.kind == status.kind and s.id != status.id]
    target = next((s for s in others if s.is_default), others[0] if others else None)
    n = status.ticket_count
    if n == 0:
        return page.t("statusConfig.removerSemChamados")
    name = target.name if target else ""
    if n == 1:
        return page.t("statusConfig.removerComUm", destino=name)
    return page.t("statusConfig.removerComVarios", n=n, destino=name)


def _count(page: LoggedPage, n: int) -> str:
    if n == 0:
        return page.t("statusConfig.chamados0")
    return page.t("statusConfig.chamados1") if n == 1 else page.t("statusConfig.chamadosN", n=n)


@router.get("/admin/configuracoes")
async def settings_page(
    page: SettingsAdmin,
    db: DB,
    brand: str = "",
    neutral: str = "",
    background: str = "",
    renomear: int | None = None,
) -> HTMLResponse:
    """brand/neutral/background: a prévia das cores digitadas (o HTMX troca só a prévia)."""
    branding = page.branding
    saved: Colors = branding.colors.model_dump() if branding.colors else dict(DEFAULT_COLORS)
    colors = typed_colors(brand, neutral, background) or {k: v.upper() for k, v in saved.items()}
    statuses = (await catalog_api.list_statuses(page.auth, db)).items
    hours = await get_work_hours(db)
    shown = (await get_report_filters(db)).model_dump()
    return page.render(
        "admin/settings.html",
        locale_options=[(loc, page.t(f"idioma.nomes.{loc}")) for loc in LOCALES],
        default_locale=branding.default_locale,
        colors=colors,
        color_fields=COLOR_FIELDS,
        presets=[(page.t(f"configuracoes.predefinida.{id}"), c) for id, c in PRESETS.items()],
        preview=preview_styles(colors),
        statuses=statuses,
        same_kind={s.id: sum(o.kind == s.kind for o in statuses) > 1 for s in statuses},
        counts={s.id: _count(page, s.ticket_count) for s in statuses},
        removal={s.id: _removal_notice(page, s, statuses) for s in statuses},
        renaming=renomear,
        kind_options=[(k, page.t(f"statusConfig.comportamentos.{k}")) for k in KINDS],
        installation_rows=await work_hours.installation(page, db),
        hours_form=work_hours.form_values(
            Schedule(
                tuple(hours.weekdays), hours.start, hours.end, hours.break_start, hours.break_end
            )
        ),
        holidays=[(h.isoformat(), format_date(page.locale, h)) for h in hours.holidays],
        report_filters=[(key, page.t(label), shown[key]) for key, label in REPORT_FILTERS.items()],
        page_size_options=[(str(n), str(n)) for n in PAGE_SIZES]
        + [(ALL_TICKETS, page.t("listaChamados.todos"))],
        page_size=str((await get_ticket_list(db)).page_size or ALL_TICKETS),
        retention_options=[(FOREVER, page.t("auditoriaPrazo.sempre"))]
        + [(str(n), page.t("auditoriaPrazo.meses", n=n)) for n in RETENTION_MONTHS],
        retention=str((await get_audit_retention(db)).months or FOREVER),
    )


async def run(
    page: LoggedPage,
    back: str,
    action: Callable[[], Awaitable[object]],
    done: str,
) -> RedirectResponse:
    response = RedirectResponse(back, status_code=303)
    try:
        await action()
    except ValidationError:
        page.flash(response, ("error", page.t("comum.erroInesperado")))
    except HTTPException as exc:
        page.flash(response, ("error", page.api_message(exc)))
    else:
        page.flash(response, ("success", done))
    return response


@router.post("/admin/configuracoes")
async def save_branding(
    page: SettingsAdmin,
    request: Request,
    db: DB,
    csrf_token: Field = "",
    default_locale: Field = "pt-BR",
    brand: Field = "",
    neutral: Field = "",
    background: Field = "",
) -> Response:
    """Idioma padrão e as três cores. As cores padrão gravam nulo (volta à paleta original)."""
    check_csrf(page, csrf_token)
    upper = typed_colors(brand, neutral, background)
    if upper is None:
        response = RedirectResponse(HOME, status_code=303)
        page.flash(response, ("error", page.t("configuracoes.hexInvalido")))
        return response
    colors: dict[str, Any] | None = None if upper == DEFAULT_COLORS else upper
    return await run(
        page,
        HOME,
        lambda: system_api.update_settings(
            SettingsUpdate.model_validate({"default_locale": default_locale, "colors": colors}),
            page.auth,
            request,
            db,
        ),
        page.t("comum.salvo"),
    )


# --- status dos chamados ---------------------------------------------------------------------


@router.post("/admin/configuracoes/status/novo")
async def create_status(
    page: SettingsAdmin,
    request: Request,
    db: DB,
    csrf_token: Field = "",
    name: Field = "",
    kind: Field = "open",
) -> Response:
    check_csrf(page, csrf_token)
    return await run(
        page,
        f"{HOME}#status",
        lambda: catalog_api.create_status(
            StatusCreate.model_validate({"name": name, "kind": kind}), page.auth, request, db
        ),
        page.t("statusConfig.criado"),
    )


@router.post("/admin/configuracoes/status/{status_id}")
async def rename_status(
    status_id: int,
    page: SettingsAdmin,
    request: Request,
    db: DB,
    csrf_token: Field = "",
    name: Field = "",
) -> Response:
    """Só o nome muda: o comportamento não muda depois de criado."""
    check_csrf(page, csrf_token)
    statuses = (await catalog_api.list_statuses(page.auth, db)).items
    if any(st.id == status_id and st.name == name.strip() for st in statuses):
        return RedirectResponse(f"{HOME}#status", status_code=303)  # nome igual: nada a gravar
    return await run(
        page,
        f"{HOME}#status",
        lambda: catalog_api.update_status(
            status_id, StatusUpdate.model_validate({"name": name}), page.auth, request, db
        ),
        page.t("comum.salvo"),
    )


@router.post("/admin/configuracoes/status/{status_id}/mover")
async def move_status(
    status_id: int,
    page: SettingsAdmin,
    request: Request,
    db: DB,
    csrf_token: Field = "",
    para: Field = "cima",
) -> Response:
    """Sobe ou desce um lugar na ordem das listas."""
    check_csrf(page, csrf_token)

    async def action() -> None:
        ids = [s.id for s in await catalog_api.status_options(db)]
        if status_id not in ids:
            raise HTTPException(404, "Status não encontrado.")
        i = ids.index(status_id)
        j = i - 1 if para == "cima" else i + 1
        if 0 <= j < len(ids):
            ids[i], ids[j] = ids[j], ids[i]
        await catalog_api.reorder_statuses(StatusOrder(ids=ids), page.auth, request, db)

    return await run(page, f"{HOME}#status", action, page.t("statusConfig.ordemSalva"))


@router.post("/admin/configuracoes/status/{status_id}/remover")
async def remove_status(
    status_id: int, page: SettingsAdmin, request: Request, db: DB, csrf_token: Field = ""
) -> Response:
    """Os chamados vão para o padrão do mesmo comportamento (a API decide e confere)."""
    check_csrf(page, csrf_token)
    statuses = (await catalog_api.list_statuses(page.auth, db)).items
    name = next((s.name for s in statuses if s.id == status_id), "")
    return await run(
        page,
        f"{HOME}#status",
        lambda: catalog_api.delete_status(status_id, page.auth, request, db),
        page.t("statusConfig.removido", nome=name),
    )


# --- lista de chamados ----------------------------------------------------------------------


@router.post("/admin/configuracoes/lista-chamados")
async def save_ticket_list(
    page: SettingsAdmin,
    request: Request,
    db: DB,
    csrf_token: Field = "",
    page_size: Field = "",
) -> Response:
    """Um dos números ou "todos" (nulo: uma página só)."""
    check_csrf(page, csrf_token)
    size: int | str | None = None if page_size == ALL_TICKETS else page_size
    if page_size.isdigit():
        size = int(page_size)
    return await run(
        page,
        f"{HOME}#lista-chamados",
        lambda: system_api.set_ticket_list(
            TicketList.model_validate({"page_size": size}), page.auth, request, db
        ),
        page.t("comum.salvo"),
    )


# --- prazo da auditoria ----------------------------------------------------------------------


@router.post("/admin/configuracoes/auditoria")
async def save_audit_retention(
    page: SettingsAdmin,
    request: Request,
    db: DB,
    csrf_token: Field = "",
    meses: Field = "",
) -> Response:
    """Um dos números de meses ou "sempre" (nulo: nada é apagado)."""
    check_csrf(page, csrf_token)
    months: int | str | None = None if meses == FOREVER else meses
    if meses.isdigit():
        months = int(meses)
    return await run(
        page,
        f"{HOME}#auditoria",
        lambda: system_api.set_audit_retention(
            AuditRetention.model_validate({"months": months}), page.auth, request, db
        ),
        page.t("comum.salvo"),
    )


# --- filtros dos relatórios -----------------------------------------------------------------


@router.post("/admin/configuracoes/filtros-relatorios")
async def save_report_filters(
    page: SettingsAdmin,
    request: Request,
    db: DB,
    csrf_token: Field = "",
    ligados: Annotated[list[str] | None, Form()] = None,
) -> Response:
    """Cada chave ligada vem em `ligados`; as que não vêm ficam desligadas."""
    check_csrf(page, csrf_token)
    on = set(ligados or [])
    return await run(
        page,
        f"{HOME}#filtros-relatorios",
        lambda: system_api.set_report_filters(
            ReportFilters.model_validate({key: key in on for key in REPORT_FILTERS}),
            page.auth,
            request,
            db,
        ),
        page.t("comum.salvo"),
    )


# --- expediente ------------------------------------------------------------------------------


@router.post("/admin/configuracoes/expediente")
async def save_work_hours(
    page: SettingsAdmin,
    request: Request,
    db: DB,
    csrf_token: Field = "",
    valid_from: Field = "",
    weekdays: Annotated[list[int] | None, Form()] = None,
    start: Field = "",
    end: Field = "",
    break_start: Field = "",
    break_end: Field = "",
    holidays: Annotated[list[str] | None, Form()] = None,
) -> Response:
    """Uma vigência da instalação (dias e horário a partir de uma data: os dias antes continuam
    com o de antes) e os feriados, que valem sempre: o tempo de tarefa fora deles é hora extra
    nos relatórios."""
    check_csrf(page, csrf_token)
    back = f"{HOME}#expediente"
    found = work_hours.read_form(
        page, work_hours.typed(valid_from, weekdays, start, end, break_start, break_end, none=False)
    )
    if isinstance(found, str):
        response = RedirectResponse(back, status_code=303)
        page.flash(response, ("error", found))
        return response
    day = found[0]
    return await run(
        page,
        back,
        lambda: system_api.set_work_hours(
            WorkHoursIn.model_validate(
                {
                    "weekdays": weekdays or [],
                    "start": start,
                    "end": end,
                    "break_start": break_start or None,
                    "break_end": break_end or None,
                    "holidays": [h for h in holidays or [] if h],
                    "valid_from": day,
                }
            ),
            page.auth,
            request,
            db,
        ),
        page.t("comum.salvo"),
    )
