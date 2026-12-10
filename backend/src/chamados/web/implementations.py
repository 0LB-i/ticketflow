"""Implantações (/implantacoes): as listas e a grade de cada uma, com as linhas (clientes ou nomes
livres) e as colunas (itens a implantar).

Na grade, cada célula salva na hora (HTMX, `/celula`), e a resposta é a célula redesenhada; um
erro vem em texto, que o `static/js/implantacao.js` mostra no aviso do canto. As janelas no meio
da tela abrem pelo endereço: nova (na lista, `?nova=1`), editar (`?editar=1`), colunas
(`?colunas=1`), status (`?status=1`), linhas (`?linhas=1`) e importar (`?importar=1`). As mudanças
nelas são formulários comuns que voltam à mesma janela.

Importar tem duas etapas (`modules/implementations/importing.py`): o envio do CSV (`/importar`)
responde a prévia, na mesma janela, com o texto do arquivo num campo escondido; a confirmação
(`/importar/confirmar`) lê o arquivo de novo, aplica o que a pessoa mudou na prévia e importa.
"""

import csv
import io
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response

from chamados.db.session import DB
from chamados.modules.implementations import importing, service
from chamados.modules.implementations.models import (
    COLORS,
    ImplementationColumn,
    ImplementationList,
    ImplementationStatus,
)
from chamados.web.page import LoggedPage, LoggedPageDep, check_csrf

router = APIRouter()

URL = "/implantacoes"
PANELS = ("editar", "colunas", "status", "linhas", "importar")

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
    plan: importing.Plan | None = None,
    csv_text: str = "",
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
        plan=plan,
        csv_text=csv_text,
        client_choices=await importing.client_choices(db) if plan else [],
        FREE=importing.FREE,
        SKIP=importing.SKIP,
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
    importar: str | None = None,
) -> HTMLResponse:
    lst = await service.get(db, page.auth, list_id)
    chosen = dict(zip(PANELS, (editar, colunas, status, linhas, importar), strict=True))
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
    panel: str | None,
    change: Callable[[ImplementationList], Awaitable[object]],
) -> Response:
    """Faz a mudança e volta à janela (`panel`) ou, sem ela, à grade (o título da coluna ou da
    linha na grade), com o erro num aviso; pelo HTMX, o erro da grade vem em texto, como o da
    célula (implantacao.js o mostra)."""
    check_csrf(page, csrf_token)
    lst = await service.get(db, page.auth, list_id)
    try:
        await change(lst)
    except HTTPException as exc:
        if panel is None:
            if page.request.headers.get("HX-Request"):
                return PlainTextResponse(page.api_message(exc), status_code=exc.status_code)
            response = RedirectResponse(_url(lst), status_code=303)
            page.flash(response, ("error", page.api_message(exc)))
            return response
        # Pelo HTMX (a janela aberta), o erro vem com 200, para ele trocar a janela e mostrá-lo.
        status = 200 if page.request.headers.get("HX-Request") else exc.status_code
        return await _grid_page(
            page, db, lst, panel=panel, error=page.api_message(exc), status_code=status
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
    volta: FormField = "",
) -> Response:
    """Da janela das colunas ou do título na grade (`volta=grade`)."""
    return await _panel_change(
        page,
        db,
        list_id,
        csrf_token,
        None if volta == "grade" else "colunas",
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
        width = None
        if largura.strip():
            try:
                width = int(largura)
            except ValueError:
                raise HTTPException(422, "Largura inválida.") from None
        await service.resize_column(db, lst, column_id, width)
    except HTTPException as exc:
        return PlainTextResponse(page.api_message(exc), status_code=exc.status_code)
    return Response(status_code=204)


@router.post(URL + "/{list_id}/ordem/colunas")
async def reorder_columns(
    list_id: str,
    page: LoggedPageDep,
    db: DB,
    csrf_token: FormField = "",
    ordem: Annotated[list[int] | None, Form()] = None,
    volta: FormField = "",
) -> Response:
    """A ordem nova das colunas, arrastadas na janela ou pelo título na grade (`volta=grade`,
    implantacao.js)."""
    return await _panel_change(
        page,
        db,
        list_id,
        csrf_token,
        None if volta == "grade" else "colunas",
        lambda lst: service.reorder(db, lst, ImplementationColumn, ordem or []),
    )


@router.post(URL + "/{list_id}/ordem/status")
async def reorder_statuses(
    list_id: str,
    page: LoggedPageDep,
    db: DB,
    csrf_token: FormField = "",
    ordem: Annotated[list[int] | None, Form()] = None,
) -> Response:
    """A ordem nova dos status, arrastados na janela (implantacao.js)."""
    return await _panel_change(
        page,
        db,
        list_id,
        csrf_token,
        "status",
        lambda lst: service.reorder(db, lst, ImplementationStatus, ordem or []),
    )


@router.post(URL + "/{list_id}/colunas/{column_id}/remover")
async def remove_column(
    list_id: str,
    column_id: int,
    page: LoggedPageDep,
    db: DB,
    csrf_token: FormField = "",
    volta: FormField = "",
) -> Response:
    """Da janela das colunas ou do título na grade (`volta=grade`)."""
    return await _panel_change(
        page,
        db,
        list_id,
        csrf_token,
        None if volta == "grade" else "colunas",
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
    volta: FormField = "",
) -> Response:
    """Da janela das linhas ou do título na grade (`volta=grade`)."""
    return await _panel_change(
        page,
        db,
        list_id,
        csrf_token,
        None if volta == "grade" else "linhas",
        lambda lst: service.rename_row(db, lst, row_id, nome),
    )


@router.post(URL + "/{list_id}/linhas/{row_id}/remover")
async def remove_row(
    list_id: str,
    row_id: int,
    page: LoggedPageDep,
    db: DB,
    csrf_token: FormField = "",
    volta: FormField = "",
) -> Response:
    """Da janela das linhas ou do título na grade (`volta=grade`)."""
    return await _panel_change(
        page,
        db,
        list_id,
        csrf_token,
        None if volta == "grade" else "linhas",
        lambda lst: service.remove_row(db, lst, row_id),
    )


# Importar uma planilha (CSV): o envio mostra a prévia; a confirmação importa ----------------------


@router.post(URL + "/{list_id}/importar")
async def import_preview(
    list_id: str,
    page: LoggedPageDep,
    db: DB,
    csrf_token: FormField = "",
    arquivo: Annotated[UploadFile | None, File()] = None,
) -> Response:
    check_csrf(page, csrf_token)
    lst = await service.get(db, page.auth, list_id)
    try:
        if arquivo is None or not arquivo.filename:
            raise HTTPException(422, "Escolha o arquivo da planilha.")
        raw = await arquivo.read(importing.MAX_BYTES + 1)
        table = importing.read_csv(raw)
        # O texto vai para a prévia já lido (UTF-8), para a confirmação não depender da codificação.
        csv_text = _to_csv(table)
        plan = await importing.plan(db, lst, table)
    except HTTPException as exc:
        return await _grid_page(
            page, db, lst, panel="importar", error=page.api_message(exc), status_code=422
        )
    return await _grid_page(page, db, lst, panel="importar", plan=plan, csv_text=csv_text)


def _to_csv(table: list[list[str]]) -> str:
    out = io.StringIO()
    csv.writer(out).writerows(table)
    return out.getvalue()


@router.post(URL + "/{list_id}/importar/confirmar")
async def import_confirm(list_id: str, page: LoggedPageDep, db: DB) -> Response:
    sent = await page.request.form(
        max_fields=importing.CONFIRM_FIELDS, max_part_size=importing.CONFIRM_FIELD_BYTES
    )
    form = {k: v for k, v in sent.items() if isinstance(v, str)}
    check_csrf(page, form.get("csrf_token", ""))
    lst = await service.get(db, page.auth, list_id)
    csv_text = form.get("csv", "")
    plan = None
    try:
        table = importing.read_preview(csv_text)
        plan = await importing.plan(db, lst, table)
        importing.choose(plan, form)
        result = await importing.run(db, page.auth, lst, table, plan)
    except HTTPException as exc:
        # O importing.run confere tudo antes de gravar: no erro, não há o que desfazer.
        return await _grid_page(
            page,
            db,
            lst,
            panel="importar",
            error=page.api_message(exc),
            status_code=422,
            plan=plan,
            csv_text=csv_text if plan else "",
        )
    response = RedirectResponse(_url(lst), status_code=303)
    message = page.t(
        "implantacoes.importar.feito",
        linhas=result.rows,
        colunas=result.columns,
        status=result.statuses,
        celulas=result.cells,
    )
    page.flash(response, ("success", message))
    return response
