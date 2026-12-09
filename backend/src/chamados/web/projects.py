"""Projetos (/projetos): a lista e o quadro de cada projeto, com as etapas e as setas entre elas.

Novo (na lista, `?novo=1`) e editar (no quadro, `?editar=1`) abrem numa janela no meio da tela.
O quadro (`static/js/projeto.js`) salva cada mudança na hora, pelas rotas de `/etapas` e
`/ligacoes`, que respondem em JSON: `{"id": …}` na etapa nova e `{"erro": "…"}` quando a mudança é
recusada.
"""

from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from chamados.db.session import DB
from chamados.modules.projects import service
from chamados.modules.projects.models import COLORS, Project
from chamados.web.page import LoggedPage, LoggedPageDep, check_csrf

router = APIRouter()

URL = "/projetos"

FormField = Annotated[str, Form()]
FormInt = Annotated[int, Form()]


def _url(project: Project, **query: str) -> str:
    url = f"{URL}/{project.public_id}"
    return url + "?" + "&".join(f"{k}={v}" for k, v in query.items()) if query else url


async def _owner_options(
    page: LoggedPage, db: DB, project: Project | None = None
) -> list[tuple[str, str]]:
    """ "Só eu" e os grupos da pessoa; o grupo atual do projeto também, mesmo se desativado."""
    teams = [(str(t.public_id), t.name) for t in await service.owner_teams(db, page.auth)]
    current = await service.team_public(db, project) if project else None
    if current and current[0] not in dict(teams):
        teams.append(current)
    return [("", page.t("projetos.soEu")), *teams]


async def _list_page(
    page: LoggedPage,
    db: DB,
    *,
    creating: bool = False,
    form: dict[str, str] | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    return page.render(
        "projects/index.html",
        status_code,
        projects=await service.list_projects(db, page.auth),
        creating=creating,
        owners=await _owner_options(page, db) if creating else [],
        form=form or {"nome": "", "grupo": ""},
        error=error,
    )


@router.get(URL)
async def projects(page: LoggedPageDep, db: DB, novo: str | None = None) -> HTMLResponse:
    return await _list_page(page, db, creating=bool(novo))


@router.post(URL + "/novo")
async def create_project(
    page: LoggedPageDep,
    db: DB,
    csrf_token: FormField = "",
    nome: FormField = "",
    grupo: FormField = "",
) -> Response:
    check_csrf(page, csrf_token)
    try:
        project = await service.create(db, page.auth, nome, grupo or None)
    except HTTPException as exc:
        return await _list_page(
            page,
            db,
            creating=True,
            form={"nome": nome, "grupo": grupo},
            error=page.api_message(exc),
            status_code=422,
        )
    return RedirectResponse(_url(project), status_code=303)


async def _project_page(
    page: LoggedPage,
    db: DB,
    project: Project,
    *,
    editing: bool = False,
    form: dict[str, str] | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    board = await service.board(db, project)
    team = await service.team_public(db, project)
    data: dict[str, Any] = {
        "etapas": [
            {"id": s.id, "titulo": s.title, "x": s.x, "y": s.y, "forma": s.shape, "cor": s.color}
            for s in board.steps
        ],
        "ligacoes": [
            {
                "de": link.source_id,
                "para": link.target_id,
                "ladoDe": link.source_side,
                "ladoPara": link.target_side,
            }
            for link in board.links
        ],
    }
    return page.render(
        "projects/project.html",
        status_code,
        project=project,
        url=_url(project),
        colors=COLORS,
        team_name=team[1] if team else None,
        data=data,
        editing=editing,
        manage=service.can_manage(page.auth.actor, project),
        owners=await _owner_options(page, db, project) if editing else [],
        form=form or {"nome": project.name, "grupo": team[0] if team else ""},
        error=error,
    )


@router.get(URL + "/{project_id}")
async def project_page(
    project_id: str, page: LoggedPageDep, db: DB, editar: str | None = None
) -> HTMLResponse:
    project = await service.get(db, page.auth, project_id)
    return await _project_page(page, db, project, editing=bool(editar))


@router.post(URL + "/{project_id}")
async def edit_project(
    project_id: str,
    page: LoggedPageDep,
    db: DB,
    csrf_token: FormField = "",
    nome: FormField = "",
    grupo: FormField = "",
) -> Response:
    check_csrf(page, csrf_token)
    project = await service.get(db, page.auth, project_id)
    try:
        await service.edit(db, page.auth, project, nome, grupo or None)
    except HTTPException as exc:
        return await _project_page(
            page,
            db,
            project,
            editing=True,
            form={"nome": nome, "grupo": grupo},
            error=page.api_message(exc),
            status_code=422,
        )
    response = RedirectResponse(_url(project), status_code=303)
    page.flash(response, ("success", page.t("projetos.salvo")))
    return response


@router.post(URL + "/{project_id}/remover")
async def remove_project(
    project_id: str, page: LoggedPageDep, db: DB, csrf_token: FormField = ""
) -> Response:
    check_csrf(page, csrf_token)
    project = await service.get(db, page.auth, project_id)
    try:
        await service.remove(db, page.auth, project)
    except HTTPException as exc:
        response = RedirectResponse(_url(project), status_code=303)
        page.flash(response, ("error", page.api_message(exc)))
        return response
    response = RedirectResponse(URL, status_code=303)
    page.flash(response, ("success", page.t("projetos.removido")))
    return response


# O quadro: cada mudança salva na hora, com a resposta em JSON (projeto.js) -----------------------


async def _board_change(
    page: LoggedPage,
    db: DB,
    project_id: str,
    csrf_token: str,
    change: Callable[[Project], Awaitable[dict[str, Any] | None]],
) -> JSONResponse:
    try:
        check_csrf(page, csrf_token)
        project = await service.get(db, page.auth, project_id)
        result = await change(project)
    except HTTPException as exc:
        return JSONResponse({"erro": page.api_message(exc)}, status_code=exc.status_code)
    return JSONResponse(result or {})


@router.post(URL + "/{project_id}/etapas")
async def add_step(
    project_id: str,
    page: LoggedPageDep,
    db: DB,
    x: FormInt,
    y: FormInt,
    csrf_token: FormField = "",
    titulo: FormField = "",
) -> JSONResponse:
    async def change(project: Project) -> dict[str, Any]:
        step = await service.add_step(db, project, titulo, x, y)
        return {"id": step.id}

    return await _board_change(page, db, project_id, csrf_token, change)


@router.post(URL + "/{project_id}/etapas/{step_id}")
async def rename_step(
    project_id: str,
    step_id: int,
    page: LoggedPageDep,
    db: DB,
    csrf_token: FormField = "",
    titulo: FormField = "",
) -> JSONResponse:
    async def change(project: Project) -> None:
        await service.rename_step(db, project, step_id, titulo)

    return await _board_change(page, db, project_id, csrf_token, change)


@router.post(URL + "/{project_id}/etapas/{step_id}/posicao")
async def move_step(
    project_id: str,
    step_id: int,
    page: LoggedPageDep,
    db: DB,
    x: FormInt,
    y: FormInt,
    csrf_token: FormField = "",
) -> JSONResponse:
    async def change(project: Project) -> None:
        await service.move_step(db, project, step_id, x, y)

    return await _board_change(page, db, project_id, csrf_token, change)


@router.post(URL + "/{project_id}/etapas/{step_id}/estilo")
async def style_step(
    project_id: str,
    step_id: int,
    page: LoggedPageDep,
    db: DB,
    csrf_token: FormField = "",
    forma: FormField = "",
    cor: FormField = "",
) -> JSONResponse:
    async def change(project: Project) -> None:
        await service.style_step(db, project, step_id, forma, cor or None)

    return await _board_change(page, db, project_id, csrf_token, change)


@router.post(URL + "/{project_id}/etapas/{step_id}/remover")
async def remove_step(
    project_id: str, step_id: int, page: LoggedPageDep, db: DB, csrf_token: FormField = ""
) -> JSONResponse:
    async def change(project: Project) -> None:
        await service.remove_step(db, project, step_id)

    return await _board_change(page, db, project_id, csrf_token, change)


@router.post(URL + "/{project_id}/ligacoes")
async def link_steps(
    project_id: str,
    page: LoggedPageDep,
    db: DB,
    de: FormInt,
    para: FormInt,
    csrf_token: FormField = "",
    lado_de: FormField = "",
    lado_para: FormField = "",
) -> JSONResponse:
    async def change(project: Project) -> None:
        await service.link(db, project, de, para, lado_de or None, lado_para or None)

    return await _board_change(page, db, project_id, csrf_token, change)


@router.post(URL + "/{project_id}/ligacoes/remover")
async def unlink_steps(
    project_id: str,
    page: LoggedPageDep,
    db: DB,
    de: FormInt,
    para: FormInt,
    csrf_token: FormField = "",
) -> JSONResponse:
    async def change(project: Project) -> None:
        await service.unlink(db, project, de, para)

    return await _board_change(page, db, project_id, csrf_token, change)
