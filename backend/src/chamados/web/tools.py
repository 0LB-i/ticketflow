"""Ferramentas (/ferramentas): uma tela com várias ferramentas do suporte, escolhidas pelo `?f=` e
listadas à esquerda por grupo. Os campos de cada uma vão na URL (dá para guardar e mandar o
link), e o resultado sai da mesma página (o HTMX troca só o `#resultado`). As regras ficam em
`modules/tools/`. Todos os usuários logados, menos o papel Cliente (page.py)."""

from collections.abc import Sequence
from itertools import groupby
from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from chamados.core.permissions import P
from chamados.db.session import DB
from chamados.modules.tools import links
from chamados.modules.tools.models import ToolLink
from chamados.web.page import LoggedPage, LoggedPageDep, check_csrf

router = APIRouter()

Field = Annotated[str, Form()]
URL = "/ferramentas"
LINKS = URL + "?f=links"

# Os grupos do menu da tela e as ferramentas de cada um, na ordem; o nome e a descrição vêm de
# ferramentas.<id>.nome e .descricao.
GROUPS: list[tuple[str, list[str]]] = [
    ("atendimento", ["links"]),
]
TOOLS = {tool for _, tools in GROUPS for tool in tools}
DEFAULT = "links"


async def _render(
    page: LoggedPage, db: DB, tool: str, status_code: int = 200, **context: Any
) -> HTMLResponse:
    if tool == "links":
        context = await _links_context(page, db, **context)
    return page.render(
        "tools/index.html",
        status_code=status_code,
        groups=GROUPS,
        tool=tool,
        **context,
    )


@router.get(URL)
async def tools_page(page: LoggedPageDep, db: DB, f: str = DEFAULT) -> HTMLResponse:
    params = dict(page.request.query_params)
    if f not in TOOLS:
        f = DEFAULT
    if f == "links":
        return await _render(
            page, db, f, creating=params.get("novo", ""), editing=params.get("editar", "")
        )
    return await _render(page, db, f, params=params)


# --- links -------------------------------------------------------------------------------------


def _by_category(items: Sequence[ToolLink]) -> list[tuple[str, list[ToolLink]]]:
    """Os links já vêm na ordem das categorias (sem categoria por último): só os agrupa."""
    return [
        (group[0].category or "", group)
        for _, it in groupby(items, key=lambda x: (x.category or "").lower())
        if (group := list(it))
    ]


async def _links_context(
    page: LoggedPage,
    db: DB,
    *,
    creating: str = "",
    editing: str = "",
    form: dict[str, str] | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    actor = page.auth.actor
    shared, mine = await links.list_for(db, actor.user_id)
    edited = None
    if editing.isdigit():
        try:
            edited = await links.load(db, actor, int(editing))
        except HTTPException:
            edited = None
    if creating not in ("empresa", "meu") or (
        creating == "empresa" and not page.can(P.ADMIN_SETTINGS)
    ):
        creating = ""
    if edited and form is None:
        form = {
            "title": edited.title,
            "url": edited.url,
            "category": edited.category or "",
            "description": edited.description or "",
        }
    return {
        "shared": _by_category(shared),
        "mine": _by_category(mine),
        "can_share": page.can(P.ADMIN_SETTINGS),
        "categories": await links.categories(db, actor.user_id),
        "edited": edited,
        "creating": creating,
        "form": form or {},
        "error": error,
        "back": LINKS,
    }


@router.post(URL + "/links")
async def save_link(
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    id: Field = "",
    tipo: Field = "meu",
    title: Field = "",
    url: Field = "",
    category: Field = "",
    description: Field = "",
) -> Response:
    """Cria (com `tipo`: empresa ou meu) ou, com `id`, edita um link."""
    check_csrf(page, csrf_token)
    data = links.LinkData(title=title, url=url, category=category, description=description)
    link_id = int(id) if id.isdigit() else None
    try:
        await links.save(db, page.auth.actor, data, shared=tipo == "empresa", link_id=link_id)
    except HTTPException as exc:
        form = {"title": title, "url": url, "category": category, "description": description}
        return await _render(
            page,
            db,
            "links",
            status_code=exc.status_code,
            creating="" if link_id else tipo,
            editing=id,
            form=form,
            error=page.api_message(exc),
        )
    response = RedirectResponse(LINKS, status_code=303)
    page.flash(response, ("success", page.t("ferramentas.links.salvo")))
    return response


@router.post(URL + "/links/{link_id}/apagar")
async def delete_link(
    link_id: int, page: LoggedPageDep, db: DB, csrf_token: Field = ""
) -> Response:
    check_csrf(page, csrf_token)
    response = RedirectResponse(LINKS, status_code=303)
    try:
        await links.delete(db, page.auth.actor, link_id)
    except HTTPException as exc:
        page.flash(response, ("error", page.api_message(exc)))
        return response
    page.flash(response, ("success", page.t("ferramentas.links.apagado")))
    return response
