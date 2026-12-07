"""Auditoria (/admin/auditoria, audit.view: administrador e auditor), em três abas:

- Acessos: entradas, saídas, tentativas que falharam, bloqueios (de conta e de IP) e as trocas
  de senha, com o filtro "só falhas e bloqueios". Abrir esta aba apaga o aviso do menu.
- Sessões: cada login com o início, a última atividade, quanto durou, o IP e o navegador, e o
  total de sessões e de tempo dos filtros.
- Tudo: o log inteiro (administração, confidencial, exportações…), com o filtro por tipo.

Os filtros comuns: pessoa, IP (ou faixa, ex.: 45.186.88.0/24) e período. A lista vem da rota da
API (`audit.router.list_audit`) e as sessões, do `audit.service`. O aviso do menu
(`/auditoria/aviso`, fora de /admin: sem sessão, não leva ao login) conta os bloqueios das
últimas 24 h que a pessoa ainda não viu."""

import json
import re
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import select, update

from chamados.core.permissions import P
from chamados.core.timezone import LOCAL_TZ
from chamados.db.session import DB
from chamados.modules.audit import router as audit_api
from chamados.modules.audit import service
from chamados.modules.audit.router import AuditEntry
from chamados.modules.identity.models import User
from chamados.web.page import LoggedPage, PageDep, requires
from chamados.web.tickets import period_text

router = APIRouter()

AuditAdmin = Annotated[LoggedPage, requires(P.AUDIT_VIEW)]
URL = "/admin/auditoria"
TABS = ("acessos", "sessoes", "tudo")
LIMIT = 50
FAILURES = ["auth.login_failed", "auth.locked", "auth.ip_blocked"]
# O filtro Tipo da aba Tudo → os prefixos das ações.
TYPES: dict[str, list[str]] = {
    "acessos": ["auth."],
    "usuarios": ["user.", "api_token."],
    "grupos": ["team."],
    "configuracoes": ["settings.", "ticket_status.", "category."],
    "clientes": ["client."],
    "confidencial": ["ticket.", "attachment."],
    "relatorios": ["report."],
    "whatsapp": ["whatsapp"],
}
# A cor de cada ação de acesso; as outras, cinza.
COLORS = {
    "auth.login": "green",
    "auth.login_failed": "red",
    "auth.locked": "red",
    "auth.ip_blocked": "red",
    "auth.logout": "gray",
}
STATE_COLORS = {"active": "green", "ended": "gray", "expired": "amber"}
DETAIL_LINES = 6
DETAIL_WIDTH = 80


def _date(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def browser(user_agent: str | None) -> str:
    """O navegador e o sistema, de forma curta ("Chrome · Windows"); sem eles, vazio."""
    if not user_agent:
        return ""
    ua = user_agent
    name = next(
        (
            label
            for pattern, label in (
                (r"Edg/", "Edge"),
                (r"OPR/|Opera", "Opera"),
                (r"Firefox/", "Firefox"),
                (r"Chrome/", "Chrome"),
                (r"Safari/", "Safari"),
                (r"curl/", "curl"),
            )
            if re.search(pattern, ua)
        ),
        "",
    )
    system = next(
        (
            label
            for pattern, label in (
                (r"Windows", "Windows"),
                (r"Android", "Android"),
                (r"iPhone|iPad", "iOS"),
                (r"Mac OS X|Macintosh", "macOS"),
                (r"Linux", "Linux"),
            )
            if re.search(pattern, ua)
        ),
        "",
    )
    return " · ".join(filter(None, (name, system))) or ua[:40]


def _flatten(value: dict[str, Any] | None, prefix: str = "") -> dict[str, Any]:
    """{"a": {"b": 1}} → {"a.b": 1}: as mudanças das configurações aparecem campo a campo."""
    flat: dict[str, Any] = {}
    for key, item in (value or {}).items():
        if isinstance(item, dict) and item:
            flat.update(_flatten(item, f"{prefix}{key}."))
        else:
            flat[f"{prefix}{key}"] = item
    return flat


def _text(page: LoggedPage, value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return page.t("auditoria.sim") if value else page.t("auditoria.nao")
    if isinstance(value, list):
        return ", ".join(_text(page, v) for v in value) or "—"
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _short(text: str) -> str:
    return text if len(text) <= DETAIL_WIDTH else text[: DETAIL_WIDTH - 1] + "…"


def details(page: LoggedPage, entry: AuditEntry) -> list[str]:
    """O que mudou, em linhas curtas: "campo: antes → depois" (só os que mudaram), ou os campos
    do que foi criado ou apagado. Na falha de login, o motivo traduzido."""
    if entry.action == "auth.login_failed" and entry.after:
        reason = entry.after.get("motivo", "")
        key = f"auditoria.motivos.{reason}"
        return [page.t(key) if page.t(key) != key else reason]
    before, after = _flatten(entry.before), _flatten(entry.after)
    lines = []
    for key in dict.fromkeys([*before, *after]):
        if entry.before is not None and entry.after is not None:
            if before.get(key) == after.get(key):
                continue
            text = f"{key}: {_text(page, before.get(key))} → {_text(page, after.get(key))}"
        else:
            text = f"{key}: {_text(page, after.get(key, before.get(key)))}"
        lines.append(_short(text))
    if len(lines) > DETAIL_LINES:
        extra = page.t("auditoria.maisCampos", n=len(lines) + 1 - DETAIL_LINES)
        lines = [*lines[: DETAIL_LINES - 1], extra]
    return lines


def action_label(page: LoggedPage, action: str) -> str:
    key = f"auditoria.acoes.{action}"
    label = page.t(key)
    return action if label == key else label


async def _people(db: DB) -> list[tuple[str, str]]:
    """Todas as pessoas, inclusive as inativas e as excluídas (o rastro continua delas)."""
    rows = await db.execute(select(User.public_id, User.full_name).order_by(User.full_name))
    return [(str(public_id), name) for public_id, name in rows]


@router.get(URL)
async def audit_page(
    page: AuditAdmin,
    db: DB,
    aba: str = "acessos",
    pessoa: str = "",
    ip: str = "",
    de: str = "",
    ate: str = "",
    falhas: str = "",
    tipo: str = "",
    cursor: int | None = None,
) -> HTMLResponse:
    tab = aba if aba in TABS else "acessos"
    start, end = _date(de), _date(ate)
    period_error = bool(start and end and start > end)
    since = until = None
    if not period_error:
        since = datetime.combine(start, time(), LOCAL_TZ) if start else None
        until = datetime.combine(end + timedelta(days=1), time(), LOCAL_TZ) if end else None
    people = await _people(db)
    person = next((value for value, _ in people if value == pessoa), None)
    person_id = uuid.UUID(person) if person else None
    ip = ip.strip()
    ip_error = None
    network = None
    if ip:
        try:
            network = audit_api.ip_network(ip)
        except HTTPException as exc:
            ip_error = page.api_message(exc)
    type_ = tipo if tipo in TYPES else ""
    filters = {
        "aba": tab,
        "pessoa": person,
        "ip": ip or None,
        "de": start.isoformat() if start else None,
        "ate": end.isoformat() if end else None,
        "falhas": "1" if tab == "acessos" and falhas else None,
        "tipo": type_ if tab == "tudo" else None,
    }
    query = {k: v for k, v in filters.items() if v}

    def url(**changes: str | None) -> str:
        params = {k: v for k, v in {**query, **changes}.items() if v}
        return f"{URL}?{urlencode(params)}"

    now = datetime.now(UTC)
    context: dict[str, Any] = {}
    if tab == "sessoes":
        idle = timedelta(hours=page.request.app.state.settings.session_idle_hours)
        sessions = await service.list_sessions(
            db,
            idle=idle,
            now=now,
            user_id=person_id,
            ip=network,
            since=since,
            until=until,
            cursor=cursor,
            limit=LIMIT,
        )
        context = {"sessions": sessions, "next_cursor": sessions.next_cursor}
    else:
        actions = (FAILURES if filters["falhas"] else ["auth."]) if tab == "acessos" else None
        if tab == "tudo" and type_:
            actions = TYPES[type_]
        result = await audit_api.list_audit(
            page.auth,
            db,
            action=actions,
            actor_id=person_id,
            ip=str(network) if network else None,
            since=since,
            until=until,
            cursor=cursor,
            limit=LIMIT,
        )
        context = {
            "entries": [(e, action_label(page, e.action), details(page, e)) for e in result.items],
            "next_cursor": result.next_cursor,
        }
        # Abrir os acessos apaga o aviso do menu (não num pedido do HTMX nem na página seguinte).
        if tab == "acessos" and cursor is None and not page.request.headers.get("HX-Request"):
            await db.execute(
                update(User).where(User.id == page.auth.user.id).values(audit_seen_at=now)
            )
            await db.commit()
    return page.render(
        "admin/audit.html",
        tab=tab,
        tabs=[(slug, url(aba=slug, falhas=None, tipo=None)) for slug in TABS],
        filters=filters,
        filtered=any(filters[k] for k in ("pessoa", "ip", "de", "ate", "falhas", "tipo")),
        clear_url=url(pessoa=None, ip=None, de=None, ate=None, falhas=None, tipo=None),
        people=[("", page.t("auditoria.todasAsPessoas")), *people],
        type_options=[("", page.t("auditoria.todosOsTipos"))]
        + [(slug, page.t(f"auditoria.tipos.{slug}")) for slug in TYPES],
        ip_error=ip_error,
        period_error=period_error,
        period_text=period_text(page, start, end),
        colors=COLORS,
        state_colors=STATE_COLORS,
        browser=browser,
        ip_url=lambda value: url(ip=value),
        cursor=cursor,
        newer_url=url(),
        older_url=lambda c: url(cursor=str(c)),
        **context,
    )


@router.get("/auditoria/aviso")
async def alert_badge(page: PageDep, db: DB) -> Response:
    """A bolinha do menu, perguntada a cada minuto: os bloqueios das últimas 24 h ainda não
    vistos. Sem sessão ou sem a permissão, o 286 faz o HTMX parar de perguntar."""
    if page.auth is None or page.auth.user.must_change_password or not page.can(P.AUDIT_VIEW):
        return Response(status_code=286, headers={"HX-Reswap": "none"})
    count = await service.unseen_blocks(db, page.auth.user, datetime.now(UTC))
    return page.render("admin/_audit_alert.html", count=count)
