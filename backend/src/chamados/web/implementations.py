"""Implantações (/implantacoes): as listas e a grade de cada uma, com as linhas (clientes ou nomes
livres) e as colunas (itens a implantar).

Na grade, cada célula salva na hora (HTMX, `/celula`), e a resposta é a célula redesenhada; um
erro vem em texto, que o `static/js/implantacao.js` mostra no aviso do canto. As janelas no meio
da tela abrem pelo endereço: nova (na lista, `?nova=1`), editar (`?editar=1`), colunas
(`?colunas=1`), status (`?status=1`) e linhas (`?linhas=1`). As mudanças nelas são formulários
comuns que voltam à mesma janela.
"""

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response

from chamados.db.session import DB
from chamados.modules.implementations import service
from chamados.modules.implementations.models import COLORS, ImplementationList
from chamados.web.page import LoggedPage, LoggedPageDep, check_csrf

router = APIRouter()

URL = "/implantacoes"
PANELS = ("editar", "colunas", "status", "linhas")

FormField = Annotated[str, Form()]
FormInt = Annotated[int, Form()]


def _url(lst: ImplementationList, panel: str | None = None) -> str:
    url = f"{URL}/{lst.public_id}"
    return f"{url}?{panel}=1" if panel else url


async def _owner_options(
    page: LoggedPage, db: DB, lst: ImplementationList | None = None
) -> list[tuple[str, str]]:
    """ "Só eu" e os grupos da pessoa; o grupo atual da lista também, mesmo se desativado."""
    teams = [(str(t.public_id), t.name) for t in await service.owner_teams(db, page.auth)]
    current = await service.team_public(db, lst) if lst else None
    if current and current[0] not in dict(teams):
        teams.append(current)
    return [("", page.t("implantacoes.soEu")), *teams]


async def _lists_page(
    page: LoggedPage,
    db: DB,
    *,
    creating: bool = False,
    form: dict[str, str] | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    return page.render(
        "implementations/index.html",
        status_code,
        lists=await service.list_lists(db, page.auth),
        creating=creating,
        owners=await _owner_options(page, db) if creating else [],
        form=form or {"nome": "", "grupo": ""},
        error=error,
    )


@router.get(URL)
async def lists(page: LoggedPageDep, db: DB, nova: str | None = None) -> HTMLResponse:
    return await _lists_page(page, db, creating=bool(nova))


@router.post(URL + "/nova")
async def create_list(
    page: LoggedPageDep,
    db: DB,
    csrf_token: FormField = "",
    nome: FormField = "",
    grupo: FormField = "",
) -> Response:
    check_csrf(page, csrf_token)
    initial = [
        (page.t(f"implantacoes.statusPadrao.{key}"), color)
        for key, color in service.DEFAULT_STATUSES
    ]
    try:
        lst = await service.create(db, page.auth, nome, grupo or None, initial)
    except HTTPException as exc:
        return await _lists_page(
            page,
            db,
            creating=True,
            form={"nome": nome, "grupo": grupo},
            error=page.api_message(exc),
            status_code=422,
        )
    # Lista nova não tem colunas: a janela delas já abre.
    return RedirectResponse(_url(lst, "colunas"), status_code=303)


async def _grid_page(
    page: LoggedPage,
    db: DB,
    lst: ImplementationList,
    *,
    panel: str | None = None,
    form: dict[str, str] | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    team = await service.team_public(db, lst)
    return page.render(
        "implementations/list.html",
        status_code,
        lst=lst,
        url=_url(lst),
        team_name=team[1] if team else None,
        grid=await service.grid(db, lst),
        panel=panel,
        manage=service.can_manage(page.auth.actor, lst),
        owners=await _owner_options(page, db, lst) if panel == "editar" else [],
        clients=await service.clients_to_add(db, lst) if panel == "linhas" else [],
        colors=COLORS,
        form=form or {"nome": lst.name, "grupo": team[0] if team else ""},
        error=error,
    )


@router.get(URL + "/{list_id}")
async def grid_page(
    list_id: str,
    page: LoggedPageDep,
    db: DB,
    editar: str | None = None,
    colunas: str | None = None,
    status: str | None = None,
    linhas: str | None = None,
) -> HTMLResponse:
    lst = await service.get(db, page.auth, list_id)
    chosen = dict(zip(PANELS, (editar, colunas, status, linhas), strict=True))
    panel = next((name for name, value in chosen.items() if value), None)
    return await _grid_page(page, db, lst, panel=panel)


@router.post(URL + "/{list_id}")
async def edit_list(
    list_id: str,
    page: LoggedPageDep,
    db: DB,
    csrf_token: FormField = "",
    nome: FormField = "",
    grupo: FormField = "",
) -> Response:
    check_csrf(page, csrf_token)
    lst = await service.get(db, page.auth, list_id)
    try:
        await service.edit(db, page.auth, lst, nome, grupo or None)
    except HTTPException as exc:
        return await _grid_page(
            page,
            db,
            lst,
            panel="editar",
            form={"nome": nome, "grupo": grupo},
            error=page.api_message(exc),
            status_code=422,
        )
    response = RedirectResponse(_url(lst), status_code=303)
    page.flash(response, ("success", page.t("implantacoes.salva")))
    return response


@router.post(URL + "/{list_id}/remover")
async def remove_list(
    list_id: str, page: LoggedPageDep, db: DB, csrf_token: FormField = ""
) -> Response:
    check_csrf(page, csrf_token)
    lst = await service.get(db, page.auth, list_id)
    try:
        await service.remove(db, page.auth, lst)
    except HTTPException as exc:
        response = RedirectResponse(_url(lst), status_code=303)
        page.flash(response, ("error", page.api_message(exc)))
        return response
    response = RedirectResponse(URL, status_code=303)
    page.flash(response, ("success", page.t("implantacoes.removida")))
    return response


# A célula: salva na hora e volta redesenhada (HTMX) ---------------------------------------------


@router.post(URL + "/{list_id}/celula")
async def set_cell(
    list_id: str,
    page: LoggedPageDep,
    db: DB,
    linha: FormInt,
    coluna: FormInt,
    csrf_token: FormField = "",
    valor: FormField = "",
) -> Response:
    try:
        check_csrf(page, csrf_token)
        lst = await service.get(db, page.auth, list_id)
        column, cell = await service.set_cell(db, page.auth, lst, linha, coluna, valor)
    except HTTPException as exc:
        return PlainTextResponse(page.api_message(exc), status_code=exc.status_code)
    return page.render(
        "implementations/_cell.html",
        url=_url(lst),
        row_id=linha,
        column=column,
        cell=cell,
        statuses=await service.statuses(db, lst),
    )


# As janelas de colunas, status e linhas: cada mudança volta à mesma janela ----------------------


async def _panel_change(
    page: LoggedPage,
    db: DB,
    list_id: str,
    csrf_token: str,
    panel: str,
    change: Callable[[ImplementationList], Awaitable[object]],
) -> Response:
    check_csrf(page, csrf_token)
    lst = await service.get(db, page.auth, list_id)
    try:
        await change(lst)
    except HTTPException as exc:
        return await _grid_page(
            page, db, lst, panel=panel, error=page.api_message(exc), status_code=exc.status_code
        )
    return RedirectResponse(_url(lst, panel), status_code=303)


@router.post(URL + "/{list_id}/colunas")
async def add_column(
    list_id: str,
    page: LoggedPageDep,
    db: DB,
    csrf_token: FormField = "",
    nome: FormField = "",
    tipo: FormField = "",
) -> Response:
    return await _panel_change(
        page,
        db,
        list_id,
        csrf_token,
        "colunas",
        lambda lst: service.add_column(db, lst, nome, tipo),
    )


@router.post(URL + "/{list_id}/colunas/{column_id}")
async def rename_column(
    list_id: str,
    column_id: int,
    page: LoggedPageDep,
    db: DB,
    csrf_token: FormField = "",
    nome: FormField = "",
) -> Response:
    return await _panel_change(
        page,
        db,
        list_id,
        csrf_token,
        "colunas",
        lambda lst: service.rename_column(db, lst, column_id, nome),
    )


@router.post(URL + "/{list_id}/colunas/{column_id}/largura")
async def resize_column(
    list_id: str,
    column_id: int,
    page: LoggedPageDep,
    db: DB,
    csrf_token: FormField = "",
    largura: FormField = "",
) -> Response:
    """A largura que a pessoa deu arrastando a borda do cabeçalho (implantacao.js); vazia, a
    coluna volta a acompanhar o conteúdo. O erro vem em texto, como o da célula."""
    try:
        check_csrf(page, csrf_token)
        lst = await service.get(db, page.auth, list_id)
        width = int(largura) if largura.strip().isdigit() else None
        if largura.strip() and width is None:
            raise HTTPException(422, "Largura inválida.")
        await service.resize_column(db, lst, column_id, width)
    except HTTPException as exc:
        return PlainTextResponse(page.api_message(exc), status_code=exc.status_code)
    return Response(status_code=204)


@router.post(URL + "/{list_id}/colunas/{column_id}/mover")
async def move_column(
    list_id: str,
    column_id: int,
    page: LoggedPageDep,
    db: DB,
    passo: FormInt,
    csrf_token: FormField = "",
) -> Response:
    return await _panel_change(
        page,
        db,
        list_id,
        csrf_token,
        "colunas",
        lambda lst: service.move_column(db, lst, column_id, passo),
    )


@router.post(URL + "/{list_id}/colunas/{column_id}/remover")
async def remove_column(
    list_id: str, column_id: int, page: LoggedPageDep, db: DB, csrf_token: FormField = ""
) -> Response:
    return await _panel_change(
        page,
        db,
        list_id,
        csrf_token,
        "colunas",
        lambda lst: service.remove_column(db, lst, column_id),
    )


@router.post(URL + "/{list_id}/status")
async def add_status(
    list_id: str,
    page: LoggedPageDep,
    db: DB,
    csrf_token: FormField = "",
    nome: FormField = "",
    cor: FormField = "",
) -> Response:
    return await _panel_change(
        page,
        db,
        list_id,
        csrf_token,
        "status",
        lambda lst: service.add_status(db, lst, nome, cor),
    )


@router.post(URL + "/{list_id}/status/{status_id}")
async def edit_status(
    list_id: str,
    status_id: int,
    page: LoggedPageDep,
    db: DB,
    csrf_token: FormField = "",
    nome: FormField = "",
    cor: FormField = "",
) -> Response:
    return await _panel_change(
        page,
        db,
        list_id,
        csrf_token,
        "status",
        lambda lst: service.edit_status(db, lst, status_id, nome, cor),
    )


@router.post(URL + "/{list_id}/status/{status_id}/mover")
async def move_status(
    list_id: str,
    status_id: int,
    page: LoggedPageDep,
    db: DB,
    passo: FormInt,
    csrf_token: FormField = "",
) -> Response:
    return await _panel_change(
        page,
        db,
        list_id,
        csrf_token,
        "status",
        lambda lst: service.move_status(db, lst, status_id, passo),
    )


@router.post(URL + "/{list_id}/status/{status_id}/remover")
async def remove_status(
    list_id: str, status_id: int, page: LoggedPageDep, db: DB, csrf_token: FormField = ""
) -> Response:
    return await _panel_change(
        page,
        db,
        list_id,
        csrf_token,
        "status",
        lambda lst: service.remove_status(db, lst, status_id),
    )


@router.post(URL + "/{list_id}/linhas")
async def add_rows(
    list_id: str,
    page: LoggedPageDep,
    db: DB,
    csrf_token: FormField = "",
    clientes: Annotated[list[str] | None, Form()] = None,
    nomes: FormField = "",
) -> Response:
    return await _panel_change(
        page,
        db,
        list_id,
        csrf_token,
        "linhas",
        lambda lst: service.add_rows(db, lst, clientes or [], nomes),
    )


@router.post(URL + "/{list_id}/linhas/{row_id}")
async def rename_row(
    list_id: str,
    row_id: int,
    page: LoggedPageDep,
    db: DB,
    csrf_token: FormField = "",
    nome: FormField = "",
) -> Response:
    return await _panel_change(
        page,
        db,
        list_id,
        csrf_token,
        "linhas",
        lambda lst: service.rename_row(db, lst, row_id, nome),
    )


@router.post(URL + "/{list_id}/linhas/{row_id}/remover")
async def remove_row(
    list_id: str, row_id: int, page: LoggedPageDep, db: DB, csrf_token: FormField = ""
) -> Response:
    return await _panel_change(
        page,
        db,
        list_id,
        csrf_token,
        "linhas",
        lambda lst: service.remove_row(db, lst, row_id),
    )
