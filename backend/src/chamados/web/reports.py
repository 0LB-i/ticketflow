"""Relatórios (docs/14 §14.7 e §14.8): a tela, com as abas prontas (Produtividade, Clientes,
Horas extras, Chamados), cada uma uma lista de blocos (`reports/builder.py`), os filtros e os
downloads. Cada um vê o próprio trabalho; o supervisor, o
dos grupos que supervisiona; admin e auditor, tudo. Quem decide é o service
(`reports/service.resolve`), como na API: a tela não precisa de requires().

As outras partes: o estado que vem da URL em reports_state.py, os blocos prontos para a tela e
o PDF em reports_blocks.py e os downloads (PDF, CSV de um bloco, lista de chamados) em
reports_downloads.py.
"""

import unicodedata
from datetime import date, datetime, timedelta
from typing import Any

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from chamados.db.session import DB
from chamados.modules.reports import history, service
from chamados.modules.reports.builder import CUSTOM
from chamados.modules.system.router import get_report_filters
from chamados.web.formatting import (
    TIMEZONE,
    format_date,
    format_datetime,
    format_day,
    format_duration,
)
from chamados.web.page import LoggedPage, LoggedPageDep
from chamados.web.reports_blocks import block_view, scope, wide
from chamados.web.reports_state import (
    NO_CLIENT,
    RELATIVE_KEYS,
    TABS,
    Params,
    ParamsDep,
    State,
    Values,
    closed_statuses,
    interval_text,
    last_months,
    load_state,
    origin_view,
    parse_int,
    parse_uuids,
    with_query,
)

router = APIRouter()


# A tabela de cada aba pronta de horas no CSV da API (`reports/csv_export.Table`).
CSV_TABLES = {"produtividade": "people", "clientes": "clients", "horas-extras": "overtime"}


def _fold(text: str) -> str:
    """Sem acento nem maiúsculas, para achar "Sem cliente" digitando "sem cli"."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


@router.get("/relatorios/clientes")
async def client_choices(
    page: LoggedPageDep, db: DB, q: str = "", cliente: Values = None, cascata: bool = False
) -> HTMLResponse:
    """As opções do filtro de cliente (HTMX): "Sem cliente" e os clientes que batem com a busca,
    sem os já escolhidos (`cliente`, as etiquetas) e, na cascata da aba Clientes, sem os que já
    tiveram relatório da pessoa hoje."""
    text = q.strip()[:200]
    chosen = cliente or []
    none_label = page.t("relatorios.semCliente")
    options = []
    if NO_CLIENT not in chosen and _fold(text) in _fold(none_label):
        options.append((NO_CLIENT, none_label))
    done = await history.clients_today(db, page.auth.user.id) if cascata else []
    found = await service.client_choices(db, text, [*parse_uuids(chosen), *done])
    options += [(str(c.id), c.name) for c in found]
    return page.render("reports/_client_options.html", options=options)


def tab(page: LoggedPage, slug: str, url: str) -> tuple[str, str, str, str]:
    """Uma aba: o slug, o nome, o endereço e a dica (o que ela mostra)."""
    key = TABS[slug]
    return slug, page.t(f"relatorios.abas.{key}"), url, page.t(f"relatorios.descricoes.{key}")


PERIOD_KEYS = ("periodo", "de", "ate", "dias")


def tab_links(page: LoggedPage, state: State) -> list[tuple[str, str, str, str]]:
    """As abas (reports/_tabs.html), na ordem, cada uma com o período e os filtros da tela: as
    prontas e, logo depois da Clientes, a Clientes geral (só o período e o status) e o Histórico
    (que os guarda para a volta); por último, Minhas horas (que também os guarda). A Clientes e
    a Clientes geral, sem um status na tela, abrem com os concluídos (o filtro delas)."""
    query = state.query
    status = query["status"] or [str(s) for s in closed_statuses(state.lookups)]
    links = []
    for s in TABS:
        here = {**query, "aba": s}
        if s == "clientes":
            here["status"] = status
        links.append(tab(page, s, with_query("/relatorios", here)))
        if s == "clientes":
            general = {**{k: query[k] for k in PERIOD_KEYS}, "status": status}
            links.append(
                (
                    "clientes-geral",
                    page.t("relatorios.abas.clientesGeral"),
                    with_query("/relatorios/clientes-geral", general),
                    page.t("relatorios.descricoes.clientesGeral"),
                )
            )
            links.append(
                (
                    "historico",
                    page.t("relatorios.abas.historico"),
                    with_query("/relatorios/historico", query),
                    "",
                )
            )
    # Minhas horas (docs/14 §14.10): a semana da própria pessoa, por último.
    links.append(
        (
            "minhas-horas",
            page.t("relatorios.abas.minhasHoras"),
            with_query("/relatorios/minhas-horas", query),
            page.t("relatorios.descricoes.minhasHoras"),
        )
    )
    return links


def period_view(page: LoggedPage, state: State, path: str, here: dict[str, Any]) -> dict[str, Any]:
    """O campo de período (reports/_period.html): os relativos e os meses, as datas do
    personalizado, os atalhos (endereços em `path`, com a query `here`) e o intervalo de um
    período relativo ou de um mês (que não aparece nos campos de data) e o de comparação."""
    today = datetime.now(TIMEZONE).date()
    months = last_months(page.locale, today)
    start, end = state.start, state.end

    def period_url(first: date, last: date) -> str:
        """O endereço de um período: um mês da lista ou o personalizado."""
        month = next((m for m in months if (m.start, m.end) == (first, last)), None)
        period: dict[str, str | None]
        if month is None:
            period = {
                "periodo": CUSTOM,
                "de": first.isoformat(),
                "ate": last.isoformat(),
                "dias": None,
            }
        else:
            period = {"periodo": month.value, "de": None, "ate": None, "dias": None}
        return with_query(path, {**here, "origem": None, **period})

    # Atalhos do personalizado: as semanas (segunda a domingo) e os meses, inteiros.
    monday = today - timedelta(days=today.weekday())
    shortcuts = [
        (page.t(f"relatorios.atalhos.{key}"), period_url(first, last))
        for key, (first, last) in (
            ("estaSemana", (monday, monday + timedelta(days=6))),
            ("semanaPassada", (monday - timedelta(days=7), monday - timedelta(days=1))),
            ("esteMes", (months[0].start, months[0].end)),
            ("mesPassado", (months[1].start, months[1].end)),
        )
    ]
    return {
        "value": state.period,
        "groups": [
            (
                page.t("relatorios.periodosRelativos"),
                [(s, page.t(f"relatorios.periodos.{key}")) for s, key in RELATIVE_KEYS.items()],
            ),
            (page.t("relatorios.meses"), [(m.value, m.label) for m in months]),
        ],
        "start": state.start_text,
        "end": state.end_text,
        "days": state.days,
        "ok": bool(start and end and start <= end),
        "shortcuts": shortcuts,
        "interval": interval_text(page, state),
    }


@router.get("/relatorios/historico")
async def history_page(page: LoggedPageDep, db: DB, params: ParamsDep) -> HTMLResponse:
    """O Histórico (docs/14 §14.7): os PDFs da aba Clientes que a pessoa baixou com um cliente
    só, com o link que gera o mesmo de novo. Sem os filtros, mas as abas levam os da tela de onde
    se veio (o período e os filtros na URL), para a volta."""
    state = await load_state(page, db, params)
    found = await history.entries(db, page.auth.user.id)
    return page.render(
        "reports/history.html",
        tabs=tab_links(page, state),
        entries=[
            {
                "when": format_datetime(page.locale, e.created_at),
                "client": e.client,
                "period": page.t(
                    "relatorios.detalhe.intervalo",
                    de=format_date(page.locale, e.start),
                    ate=format_date(page.locale, e.end),
                ),
                "kind": page.t(f"relatorios.historico.tipos.{e.kind}"),
                "url": with_query("/relatorios/pdf", e.query),
            }
            for e in found
        ],
        listed=history.LISTED,
    )


@router.get("/relatorios")
async def reports_page(page: LoggedPageDep, db: DB, params: ParamsDep) -> HTMLResponse:
    """A página sem os números: o título, as abas, os filtros e os downloads saem na hora, e um
    esqueleto do tamanho dos blocos pede `/relatorios/blocos` (hx-trigger="load")."""
    return await _report(page, db, params, lazy=True)


@router.get("/relatorios/blocos")
async def report_blocks(page: LoggedPageDep, db: DB, params: ParamsDep) -> HTMLResponse:
    """A mesma página, com os blocos calculados: o HTMX tira dela o #blocos (e quem está sem
    JavaScript chega aqui pelo link do <noscript>)."""
    return await _report(page, db, params, lazy=False)


async def _report(page: LoggedPage, db: DB, params: Params, *, lazy: bool) -> HTMLResponse:
    state = await load_state(page, db, params)
    choice, query, options = state.choice, state.query, state.options
    slug = choice.slug
    tabs = tab_links(page, state)

    blocks: list[dict[str, Any]] = []
    downloads = None
    # Na página sem os números: os blocos que o esqueleto imita (o índice, que é o id para onde
    # a paginação da lista rola, o visual e se ocupa a linha inteira).
    skeleton: list[tuple[int, str, bool]] | None = None
    discount_note = None
    f, config = state.filters, choice.config
    if f is not None and lazy:
        visuals = [b.visual for b in config.blocks]
        skeleton = list(zip(range(len(visuals)), visuals, wide(visuals), strict=True))
    elif f is not None:
        # A página de cada lista de tarefas (`pagina<i>`); sem ela, a primeira.
        numbers = page.request.query_params
        found = await scope(page, db, state, config.blocks)
        blocks = [
            block_view(
                page,
                state,
                block,
                i,
                found,
                page_number=parse_int(numbers.get(f"pagina{i}"), 6) or 1,
            )
            for i, block in enumerate(config.blocks)
        ]
        for view, span in zip(blocks, wide([b.visual for b in config.blocks]), strict=True):
            view["wide"] = span
        # O desconto maior que as horas do período: só as horas abatem, e a tela avisa.
        used = found.data.sums.get("discounted")
        if state.discount and used is not None and used.total < state.discount:
            discount_note = page.t(
                "relatorios.desconto.maiorQueAsHoras",
                desconto=format_duration(state.discount),
                usadas=format_duration(used.total),
            )
    if f is not None:
        # Os CSV da API levam os mesmos filtros, com o idioma da pessoa (um link não escolhe o
        # Accept-Language). A tabela da aba, só nas abas de horas.
        api = {
            "start": f.start.isoformat(),
            "end": f.end.isoformat(),
            "team": query["grupo"],
            "person": query["pessoa"],
            "client": [str(c) for c in state.clients],
            "no_client": "true" if state.no_client else None,
            "status": query["status"],
            "locale": page.locale,
        }
        # O PDF tem os blocos da aba (§14.8.6). Na aba Clientes, ele é o simplificado, e o
        # detalhado traz antes as tarefas de cada cliente.
        pdf = with_query("/relatorios/pdf", {**query, "aba": slug})
        downloads = {"tarefas": with_query("/api/v1/reports/csv", {**api, "table": "tasks"})}
        if slug == "clientes":
            downloads["simplificado"] = pdf
            downloads["detalhado"] = with_query(
                "/relatorios/pdf", {**query, "aba": slug, "detalhado": "1"}
            )
        else:
            downloads["pdf"] = pdf
        if slug in CSV_TABLES:
            downloads["csv"] = with_query("/api/v1/reports/csv", {**api, "table": CSV_TABLES[slug]})

    # Os filtros de vários valores (etiquetas): nome, rótulo, opções, escolhidos, o texto de
    # "todos" e os nomes. Grupo só com o que escolher; pessoa, só para quem vê mais que o próprio
    # trabalho. O cliente não tem a lista (são milhares): busca pelo HTMX (`client_choices`), e
    # os nomes são só os dos escolhidos. Os desligados em Configurações não aparecem.
    shown = await get_report_filters(db)
    client_names = {
        NO_CLIENT: page.t("relatorios.semCliente"),
        **{str(c): name for c, name in state.client_names.items()},
    }
    team_options = [(str(t.id), t.name) for t in options.teams]
    person_options = [(str(p.id), p.name) for p in options.people]
    status_options = [(str(s.id), s.name) for s in options.statuses]
    filters: list[tuple[str, str, list[tuple[str, str]] | None, Any, str, dict[str, str]]] = []
    if options.teams and shown.team:
        filters.append(
            ("grupo", "grupo", team_options, query["grupo"], "todosOsGrupos", dict(team_options))
        )
    if len(options.people) > 1 and shown.person:
        filters.append(
            (
                "pessoa",
                "pessoa",
                person_options,
                query["pessoa"],
                "todasAsPessoas",
                dict(person_options),
            )
        )
    filters.append(("cliente", "cliente", None, query["cliente"], "todosOsClientes", client_names))
    if shown.status:
        filters.append(
            (
                "status",
                "status",
                status_options,
                query["status"],
                "todosOsStatus",
                dict(status_options),
            )
        )

    # "Filtrado por" (na impressão): os valores escolhidos; e "Limpar filtros", que tira todos e
    # mantém a aba e o período.
    here = {**query, "aba": slug}
    names = {
        "grupo": dict(team_options),
        "pessoa": dict(person_options),
        "cliente": client_names,
        "status": dict(status_options),
    }
    chosen: list[str] = []
    for name, known in names.items():
        values = query[name] or []
        chosen.extend(known.get(value, value) for value in values)
    clear_url = with_query("/relatorios", {k: v for k, v in here.items() if k not in names})

    # A trilha do detalhar: o período clicado e o link que volta ao de antes.
    drilled = None
    origin = origin_view(page, state)
    if origin is not None and state.start and state.end:
        label, back = origin
        drilled = (
            page.t(
                "relatorios.detalhe.periodo",
                de=format_day(page.locale, state.start),
                ate=format_day(page.locale, state.end),
            ),
            page.t("relatorios.detalhe.voltar", periodo=label),
            with_query(
                "/relatorios",
                {**here, "de": None, "ate": None, "dias": None, "origem": None, **back},
            ),
        )

    # Na impressão, no lugar das abas e dos filtros: o nome da aba e o período.
    printed = None
    start, end = state.start, state.end
    if start and end and start <= end:
        period_text = page.t(
            "relatorios.intervalo",
            de=format_day(page.locale, start),
            ate=format_day(page.locale, end),
        )
        printed = f"{choice.name} · {period_text}"

    return page.render(
        "reports/index.html",
        tabs=tabs,
        tab=slug,
        show_period=shown.period,
        show_compare=shown.compare,
        period=period_view(page, state, "/relatorios", here),
        printed=printed,
        query_compare=query["comparar"] or "",
        # Na aba Clientes, a escolha da hora extra ("" é sem separação).
        query_extras=(query["extras"] or "") if slug == "clientes" else None,
        # Com um cliente só, as horas descontadas.
        query_discount=(query["desconto"] or "") if state.discount_field else None,
        query_cascade=state.cascade if slug == "clientes" else None,
        clients_url="/relatorios/clientes?cascata=1" if state.cascade else "/relatorios/clientes",
        discount_invalid=state.discount_invalid,
        # Como o desconto foi entendido ("90" é 90 horas), embaixo do campo.
        discount_read=format_duration(state.discount) if state.discount else None,
        filters=filters,
        chosen=chosen,
        clear_url=clear_url,
        drilled=drilled,
        origin=state.origin,
        blocks=blocks,
        discount_note=discount_note,
        skeleton=skeleton,
        # A mesma consulta, inclusive a falta de filtros e as páginas.
        blocks_url=f"/relatorios/blocos?{page.request.url.query}".rstrip("?"),
        error=state.error,
        downloads=downloads,
    )
