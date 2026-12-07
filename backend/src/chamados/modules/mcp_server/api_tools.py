"""As ferramentas do MCP equivalentes às rotas da API que as de `server.py` não cobriam: a conta,
o resto dos chamados (contagem, status em massa, fluxo, responsáveis, editar e apagar tarefa),
clientes, usuários, grupos, categorias e status, relatórios, configurações e auditoria.

Cada uma chama o handler da rota da API (as mesmas regras, validações e auditoria), com a
permissão do token que a rota pede (`token_access.ROUTES`) e a do dono que a rota confere com
`require(P.X)` (`owner`), que fora do FastAPI não roda sozinha. O `Request` do MCP vai para a
auditoria (IP e navegador), com o app do FastAPI (o e-mail do link de acesso).

Ficam de fora o que só a interface faz (sair, trocar a senha, o perfil, os tokens) e os arquivos
(anexos, o PDF e o CSV dos relatórios).
"""

import uuid
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import BackgroundTasks, FastAPI
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import AwareDatetime, Field
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from chamados.core.i18n import Locale, translate
from chamados.core.permissions import P
from chamados.modules.audit import router as audit_api
from chamados.modules.catalog import router as catalog_api
from chamados.modules.catalog.models import TicketStatus
from chamados.modules.clients import router as clients_api
from chamados.modules.identity import admin_router as users_api
from chamados.modules.identity import router as identity_api
from chamados.modules.identity.deps import Auth
from chamados.modules.identity.token_access import ANY
from chamados.modules.organization import router as organization_api
from chamados.modules.reports import router as reports_api
from chamados.modules.reports import service as reports
from chamados.modules.system import router as system_api
from chamados.modules.system.company import CompanyIn
from chamados.modules.system.work_hours import WorkHoursIn
from chamados.modules.tickets import queries, service
from chamados.modules.tickets.schemas import AssigneesIn, BulkStatusIn, CommentIn, TransitionIn

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
DELETE = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=False)

Call = Callable[..., AbstractAsyncContextManager[tuple[AsyncSession, Auth, Locale]]]
Once = Callable[..., Awaitable[dict[str, Any]]]

RequestId = Annotated[
    str | None,
    Field(
        default=None,
        max_length=100,
        description="identificador único desta ação; repita o mesmo ao tentar de novo",
    ),
]
TaskBody = Annotated[str, Field(min_length=1, max_length=50_000, description="Markdown")]
Minutes = Annotated[int | None, Field(ge=1, le=60_000, description="tempo gasto, em minutos")]
Logo = Literal["app", "report"]


def _dump(model: Any) -> dict[str, Any]:
    out: dict[str, Any] = model.model_dump(mode="json")
    return out


def register(server: MCPServer, app: FastAPI, call: Call, once: Once) -> None:
    def request(ctx: Context) -> Request:
        """O pedido HTTP do MCP, com o app do FastAPI (o do MCP não tem o e-mail nem a
        configuração)."""
        http = ctx.request_context.request  # o /mcp só roda por HTTP
        return Request({**(http.scope if http else {"type": "http"}), "app": app})

    # --- a conta ------------------------------------------------------------------------------

    @server.tool(annotations=READ)
    async def get_me(ctx: Context) -> dict[str, Any]:
        """A conta dona do token: nome, papel, grupos e permissões."""
        async with call(ctx, ANY) as (db, auth, _):
            return _dump(await identity_api.me(auth, db))

    # --- chamados -----------------------------------------------------------------------------

    @server.tool(annotations=READ)
    async def count_tickets(ctx: Context) -> dict[str, Any]:
        """Quantos chamados em andamento a pessoa vê em cada fila (as abas da lista)."""
        async with call(ctx, "tickets.view") as (db, auth, _):
            return await service.counts(db, auth)

    @server.tool(annotations=WRITE)
    async def bulk_change_status(
        ctx: Context,
        numbers: Annotated[list[int], Field(min_length=1, description="os números dos chamados")],
        status_id: Annotated[int, Field(description="de list_options")],
    ) -> dict[str, Any]:
        """Muda o status de vários chamados (supervisor do grupo ou administrador), menos para um
        status cancelado. Cada chamado passa pelas próprias regras: os recusados voltam em
        `failed`, com o motivo."""
        async with call(ctx, "tickets.edit") as (db, auth, locale):
            data = BulkStatusIn.model_validate({"numbers": numbers, "status_id": status_id})
            status = await db.get(TicketStatus, status_id)
            if status is not None and status.kind == "canceled":
                raise ToolError(translate("Para cancelar o chamado, use cancel_ticket.", locale))
            updated, failed = await service.bulk_status(db, auth, data.numbers, data.status_id)
            return {
                "updated": updated,
                "failed": [{"number": n, "detail": translate(d, locale)} for n, d in failed],
            }

    @server.tool(annotations=WRITE)
    async def transition_ticket(
        ctx: Context,
        number: int,
        action: Annotated[
            Literal["wait", "resume", "close", "reopen"],
            Field(
                description="wait (aguardar), resume (retomar), close (concluir), reopen "
                "(reabrir); para cancelar, cancel_ticket"
            ),
        ],
        comment: Annotated[
            str | None, Field(max_length=50_000, description="vira uma tarefa (Markdown)")
        ] = None,
        time_spent_minutes: Minutes = None,
        resolution_code_id: Annotated[
            int | None, Field(description="ao concluir: de list_resolution_codes")
        ] = None,
    ) -> dict[str, Any]:
        """Move o chamado pelo fluxo: aguardar, retomar, concluir (com o código de resolução)
        ou reabrir."""
        async with call(ctx, "tickets.edit") as (db, auth, _):
            data = TransitionIn(
                action=action,
                comment=comment,
                time_spent_minutes=time_spent_minutes,
                resolution_code_id=resolution_code_id,
            )
            await service.transition(db, auth, await service.load(db, auth, str(number)), data)
            detail = await queries.load_detail(db, auth, str(number))
            return {"number": detail.number, "status": _dump(detail.status)}

    @server.tool(annotations=WRITE)
    async def set_ticket_assignees(
        ctx: Context,
        number: int,
        assignee_ids: Annotated[
            list[uuid.UUID],
            Field(
                min_length=1,
                description="a lista completa (o primeiro é o principal): membros do grupo, de "
                "list_options",
            ),
        ],
    ) -> dict[str, Any]:
        """Troca a lista inteira de responsáveis do chamado (para tirar alguém, mande a lista
        sem a pessoa)."""
        async with call(ctx, "tickets.edit") as (db, auth, _):
            data = AssigneesIn.model_validate({"assignee_ids": assignee_ids})
            ticket = await service.load(db, auth, str(number))
            await service.set_assignees(db, auth, ticket, data.assignee_ids)
            detail = await queries.load_detail(db, auth, str(number))
            return {
                "number": detail.number,
                "assignee": _dump(detail.assignee),
                "co_assignees": [_dump(c) for c in detail.co_assignees],
            }

    @server.tool(annotations=WRITE)
    async def edit_task(
        ctx: Context,
        number: int,
        task_id: Annotated[uuid.UUID, Field(description="o id da tarefa (get_ticket)")],
        body: TaskBody,
        time_spent_minutes: Minutes = None,
        done_at: Annotated[
            AwareDatetime | None,
            Field(description="quando a tarefa foi feita, com o fuso; sem valor, a de antes"),
        ] = None,
    ) -> dict[str, Any]:
        """Edita uma tarefa que a pessoa registrou (o texto, o tempo gasto e a data)."""
        async with call(ctx, "tickets.edit") as (db, auth, _):
            data = CommentIn(body=body, time_spent_minutes=time_spent_minutes, done_at=done_at)
            ticket = await service.load(db, auth, str(number))
            comment = await service.edit_comment(db, auth, ticket, task_id, data)
            return _dump(queries.comment_out(comment))

    @server.tool(annotations=DELETE)
    async def delete_task(
        ctx: Context,
        number: int,
        task_id: Annotated[uuid.UUID, Field(description="o id da tarefa (get_ticket)")],
    ) -> dict[str, Any]:
        """Apaga uma tarefa que a pessoa registrou: sai da tela e do tempo gasto (o texto fica
        no histórico)."""
        async with call(ctx, "tickets.delete") as (db, auth, _):
            ticket = await service.load(db, auth, str(number))
            await service.delete_comment(db, auth, ticket, task_id)
            return {"number": number, "task_id": str(task_id), "deleted": True}

    # --- clientes -----------------------------------------------------------------------------

    @server.tool(annotations=READ)
    async def list_clients(
        ctx: Context,
        query: Annotated[
            str | None, Field(max_length=200, description="nome, fantasia, CPF/CNPJ ou e-mail")
        ] = None,
        include_inactive: bool = False,
        kind: Annotated[Literal["person", "company"] | None, Field(description="PF ou PJ")] = None,
        state: Annotated[str | None, Field(min_length=2, max_length=2, description="UF")] = None,
        limit: Annotated[int, Field(ge=1, le=200)] = 50,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        """O cadastro de clientes, com busca e filtros."""
        async with call(ctx, "clients.view", P.CLIENT_VIEW) as (db, auth, _):
            page = await clients_api.list_clients(
                auth,
                db,
                q=query,
                inactive=include_inactive,
                kind=kind,
                state=state,
                limit=limit,
                offset=offset,
            )
            return _dump(page)

    @server.tool(annotations=READ)
    async def get_client(ctx: Context, client_id: uuid.UUID) -> dict[str, Any]:
        """Um cliente com todos os dados do cadastro."""
        async with call(ctx, "clients.view", P.CLIENT_VIEW) as (db, auth, _):
            return _dump(await clients_api.get_client(client_id, auth, db))

    @server.tool(annotations=WRITE)
    async def create_client(
        ctx: Context, data: clients_api.ClientIn, request_id: RequestId = None
    ) -> dict[str, Any]:
        """Cadastra um cliente, pessoa física (person) ou jurídica (company). Devolve o cadastro,
        com o id."""
        async with call(ctx, "clients.create", P.CLIENT_MANAGE) as (db, auth, locale):

            async def run() -> dict[str, Any]:
                return _dump(await clients_api.create_client(data, auth, request(ctx), db))

            return await once(ctx, db, locale, request_id, _dump(data), run)

    @server.tool(annotations=WRITE)
    async def update_client(
        ctx: Context, client_id: uuid.UUID, data: clients_api.ClientIn
    ) -> dict[str, Any]:
        """Altera um cliente: o cadastro inteiro (leia com get_client e mande tudo, com as
        mudanças; o que faltar fica vazio). Inativar: is_active false."""
        async with call(ctx, "clients.edit", P.CLIENT_MANAGE) as (db, auth, _):
            return _dump(await clients_api.update_client(client_id, data, auth, request(ctx), db))

    # --- usuários -----------------------------------------------------------------------------

    @server.tool(annotations=READ)
    async def list_users(ctx: Context) -> dict[str, Any]:
        """As pessoas cadastradas, com o papel e os grupos."""
        async with call(ctx, "users.view", P.ADMIN_USERS) as (db, auth, _):
            return _dump(await users_api.list_users(auth, db))

    @server.tool(annotations=READ)
    async def get_user(ctx: Context, user_id: uuid.UUID) -> dict[str, Any]:
        """Uma pessoa cadastrada."""
        async with call(ctx, "users.view", P.ADMIN_USERS) as (db, auth, _):
            return _dump(await users_api.get_user(user_id, auth, db))

    @server.tool(annotations=WRITE)
    async def create_user(
        ctx: Context, data: users_api.UserCreate, request_id: RequestId = None
    ) -> dict[str, Any]:
        """Cadastra uma pessoa, com a senha inicial (trocada no primeiro acesso)."""
        async with call(ctx, "users.create", P.ADMIN_USERS) as (db, auth, locale):

            async def run() -> dict[str, Any]:
                return _dump(await users_api.create_user(data, auth, request(ctx), db))

            # A senha não vai para a chave da repetição.
            args = data.model_dump(mode="json", exclude={"password"})
            return await once(ctx, db, locale, request_id, args, run)

    @server.tool(annotations=WRITE)
    async def update_user(
        ctx: Context, user_id: uuid.UUID, data: users_api.UserUpdate
    ) -> dict[str, Any]:
        """Altera uma pessoa: só os campos informados. Desativar: is_active false."""
        async with call(ctx, "users.edit", P.ADMIN_USERS) as (db, auth, _):
            return _dump(await users_api.update_user(user_id, data, auth, request(ctx), db))

    @server.tool(annotations=DELETE)
    async def delete_user(ctx: Context, user_id: uuid.UUID) -> dict[str, Any]:
        """Remove uma pessoa (os chamados abertos dela passam adiante)."""
        async with call(ctx, "users.delete", P.ADMIN_USERS) as (db, auth, _):
            await users_api.delete_user(user_id, auth, request(ctx), db)
            return {"user_id": str(user_id), "deleted": True}

    @server.tool(annotations=WRITE)
    async def send_access_link(ctx: Context, user_id: uuid.UUID) -> dict[str, Any]:
        """Manda à pessoa o link de acesso por e-mail: o convite (sem senha ainda) ou a
        redefinição da senha. Sem e-mail configurado no servidor, devolve o link."""
        async with call(ctx, "users.edit", P.ADMIN_USERS) as (db, auth, _):
            tasks = BackgroundTasks()
            out = await users_api.send_access_link(
                user_id, auth, request(ctx), db, app.state.settings, tasks
            )
            await tasks()
            return _dump(out)

    # --- grupos -------------------------------------------------------------------------------

    @server.tool(annotations=READ)
    async def list_teams(ctx: Context) -> dict[str, Any]:
        """Os grupos, com a descrição, o aviso de chamado novo e os membros (com o papel no
        grupo)."""
        async with call(ctx, ANY) as (db, auth, _):
            return _dump(await organization_api.list_teams(auth, db))

    @server.tool(annotations=WRITE)
    async def create_team(
        ctx: Context, data: organization_api.TeamCreate, request_id: RequestId = None
    ) -> dict[str, Any]:
        """Cria um grupo."""
        async with call(ctx, "teams.create", P.ADMIN_ORGANIZATION) as (db, auth, locale):

            async def run() -> dict[str, Any]:
                return _dump(await organization_api.create_team(data, auth, request(ctx), db))

            return await once(ctx, db, locale, request_id, _dump(data), run)

    @server.tool(annotations=WRITE)
    async def update_team(
        ctx: Context, team_id: uuid.UUID, data: organization_api.TeamUpdate
    ) -> dict[str, Any]:
        """Altera um grupo: só os campos informados. Desativar: is_active false."""
        async with call(ctx, "teams.edit", P.ADMIN_ORGANIZATION) as (db, auth, _):
            out = await organization_api.update_team(team_id, data, auth, request(ctx), db)
            return _dump(out)

    @server.tool(annotations=WRITE)
    async def set_team_member(
        ctx: Context,
        team_id: uuid.UUID,
        user_id: uuid.UUID,
        role: Annotated[
            Literal["member", "supervisor"], Field(description="o papel da pessoa no grupo")
        ] = "member",
    ) -> dict[str, Any]:
        """Põe a pessoa no grupo, ou muda o papel dela lá (membro ou supervisor)."""
        async with call(ctx, "teams.edit", P.ADMIN_ORGANIZATION) as (db, auth, _):
            data = organization_api.MemberIn(role=role)
            out = await organization_api.put_member(team_id, user_id, data, auth, request(ctx), db)
            return _dump(out)

    @server.tool(annotations=DELETE)
    async def remove_team_member(
        ctx: Context, team_id: uuid.UUID, user_id: uuid.UUID
    ) -> dict[str, Any]:
        """Tira a pessoa do grupo (os chamados dela no grupo passam adiante)."""
        async with call(ctx, "teams.delete", P.ADMIN_ORGANIZATION) as (db, auth, _):
            out = await organization_api.remove_member(team_id, user_id, auth, request(ctx), db)
            return _dump(out)

    # --- categorias, status e códigos de resolução --------------------------------------------

    @server.tool(annotations=READ)
    async def list_categories(ctx: Context) -> dict[str, Any]:
        """As categorias dos chamados, em árvore (o pai de cada uma), com o grupo e o tipo
        padrão."""
        async with call(ctx, ANY) as (db, auth, _):
            return _dump(await catalog_api.list_categories(auth, db))

    @server.tool(annotations=WRITE)
    async def create_category(
        ctx: Context, data: catalog_api.CategoryCreate, request_id: RequestId = None
    ) -> dict[str, Any]:
        """Cria uma categoria."""
        async with call(ctx, "catalog.create", P.ADMIN_CATALOG) as (db, auth, locale):

            async def run() -> dict[str, Any]:
                return _dump(await catalog_api.create_category(data, auth, request(ctx), db))

            return await once(ctx, db, locale, request_id, _dump(data), run)

    @server.tool(annotations=WRITE)
    async def update_category(
        ctx: Context, category_id: uuid.UUID, data: catalog_api.CategoryUpdate
    ) -> dict[str, Any]:
        """Altera uma categoria: só os campos informados."""
        async with call(ctx, "catalog.edit", P.ADMIN_CATALOG) as (db, auth, _):
            out = await catalog_api.update_category(category_id, data, auth, request(ctx), db)
            return _dump(out)

    @server.tool(annotations=READ)
    async def list_statuses(ctx: Context) -> dict[str, Any]:
        """Os status dos chamados, na ordem da tela, com o comportamento (kind) de cada um."""
        async with call(ctx, ANY) as (db, auth, _):
            return _dump(await catalog_api.list_statuses(auth, db))

    @server.tool(annotations=WRITE)
    async def create_status(
        ctx: Context, data: catalog_api.StatusCreate, request_id: RequestId = None
    ) -> dict[str, Any]:
        """Cria um status. Devolve todos, na ordem."""
        async with call(ctx, "catalog.create", P.ADMIN_SETTINGS) as (db, auth, locale):

            async def run() -> dict[str, Any]:
                return _dump(await catalog_api.create_status(data, auth, request(ctx), db))

            return await once(ctx, db, locale, request_id, _dump(data), run)

    @server.tool(annotations=WRITE)
    async def rename_status(
        ctx: Context, status_id: int, data: catalog_api.StatusUpdate
    ) -> dict[str, Any]:
        """Renomeia um status. Devolve todos, na ordem."""
        async with call(ctx, "catalog.edit", P.ADMIN_SETTINGS) as (db, auth, _):
            out = await catalog_api.update_status(status_id, data, auth, request(ctx), db)
            return _dump(out)

    @server.tool(annotations=WRITE)
    async def reorder_statuses(
        ctx: Context,
        ids: Annotated[list[int], Field(description="todos os status (ids), na nova ordem")],
    ) -> dict[str, Any]:
        """Muda a ordem dos status. Devolve todos, na ordem."""
        async with call(ctx, "catalog.edit", P.ADMIN_SETTINGS) as (db, auth, _):
            data = catalog_api.StatusOrder(ids=ids)
            return _dump(await catalog_api.reorder_statuses(data, auth, request(ctx), db))

    @server.tool(annotations=DELETE)
    async def delete_status(ctx: Context, status_id: int) -> dict[str, Any]:
        """Apaga um status que nenhum chamado usa. Devolve os que ficam, na ordem."""
        async with call(ctx, "catalog.delete", P.ADMIN_SETTINGS) as (db, auth, _):
            return _dump(await catalog_api.delete_status(status_id, auth, request(ctx), db))

    @server.tool(annotations=READ)
    async def list_resolution_codes(ctx: Context) -> dict[str, Any]:
        """Os códigos de resolução, que o transition_ticket pede ao concluir."""
        async with call(ctx, ANY) as (db, auth, _):
            return _dump(await catalog_api.list_resolution_codes(auth, db))

    # --- relatórios ---------------------------------------------------------------------------

    @server.tool(annotations=READ)
    async def report_options(ctx: Context) -> dict[str, Any]:
        """Os grupos, as pessoas, os clientes e os status que os filtros do relatório aceitam."""
        async with call(ctx, "reports.view") as (db, auth, _):
            return _dump(await reports_api.report_options(auth, db))

    @server.tool(annotations=READ)
    async def get_report(
        ctx: Context,
        start: Annotated[date, Field(description="primeiro dia do período")],
        end: Annotated[date, Field(description="último dia do período (incluído)")],
        team_ids: Annotated[
            list[uuid.UUID] | None, Field(description="grupo atual do chamado")
        ] = None,
        person_ids: Annotated[
            list[uuid.UUID] | None, Field(description="quem fez a tarefa ou é responsável")
        ] = None,
        client_ids: Annotated[
            list[uuid.UUID] | None, Field(description="cliente do chamado")
        ] = None,
        no_client: Annotated[
            bool, Field(description="inclui os chamados sem cliente (junto com client_ids)")
        ] = False,
        status_ids: Annotated[
            list[int] | None, Field(description="status atual do chamado")
        ] = None,
    ) -> dict[str, Any]:
        """O relatório do período (o da tela Relatórios): os totais, as pessoas, os clientes e
        as horas, com os chamados que a pessoa vê. Os ids vêm de report_options."""
        async with call(ctx, "reports.view") as (db, auth, _):
            filters = await reports.resolve(
                db,
                auth,
                start=start,
                end=end,
                teams=team_ids or [],
                people=person_ids or [],
                clients=client_ids or [],
                no_client=no_client,
                statuses=status_ids or [],
            )
            return _dump(await reports.build(db, auth, filters))

    # --- configurações ------------------------------------------------------------------------

    @server.tool(annotations=WRITE)
    async def update_settings(ctx: Context, data: system_api.SettingsUpdate) -> dict[str, Any]:
        """Altera as configurações gerais (o idioma padrão e as cores): só os campos
        informados."""
        async with call(ctx, "settings.edit", P.ADMIN_SETTINGS) as (db, auth, _):
            return _dump(await system_api.update_settings(data, auth, request(ctx), db))

    @server.tool(annotations=WRITE)
    async def set_logo(
        ctx: Context,
        target: Annotated[
            Logo, Field(description="app (o das telas) ou report (o dos relatórios)")
        ],
        data_url: Annotated[
            str,
            Field(max_length=400_000, description="data:image/png;base64,... (PNG, JPEG, WebP)"),
        ],
    ) -> dict[str, Any]:
        """Troca o logotipo das telas ou o dos relatórios."""
        async with call(ctx, "settings.edit", P.ADMIN_SETTINGS) as (db, auth, _):
            data = system_api.LogoIn(data_url=data_url)
            setter = system_api.set_logo if target == "app" else system_api.set_report_logo
            return _dump(await setter(data, auth, request(ctx), db))

    @server.tool(annotations=DELETE)
    async def remove_logo(
        ctx: Context,
        target: Annotated[
            Logo, Field(description="app (o das telas) ou report (o dos relatórios)")
        ],
    ) -> dict[str, Any]:
        """Tira o logotipo das telas ou o dos relatórios."""
        async with call(ctx, "settings.edit", P.ADMIN_SETTINGS) as (db, auth, _):
            remover = system_api.remove_logo if target == "app" else system_api.remove_report_logo
            return _dump(await remover(auth, request(ctx), db))

    @server.tool(annotations=READ)
    async def get_company(ctx: Context) -> dict[str, Any]:
        """Os dados da própria empresa (Administração › Empresa)."""
        async with call(ctx, "settings.view", P.ADMIN_SETTINGS) as (db, auth, _):
            company = await system_api.company(auth, db)
            return {"company": _dump(company) if company else None}

    @server.tool(annotations=WRITE)
    async def set_company(ctx: Context, data: CompanyIn) -> dict[str, Any]:
        """Altera os dados da própria empresa: o cadastro inteiro (leia com get_company e mande
        tudo, com as mudanças)."""
        async with call(ctx, "settings.edit", P.ADMIN_SETTINGS) as (db, auth, _):
            return _dump(await system_api.set_company(data, auth, request(ctx), db))

    @server.tool(annotations=READ)
    async def get_report_filters(ctx: Context) -> dict[str, Any]:
        """Os filtros que o relatório abre já escolhidos."""
        async with call(ctx, "settings.view", P.ADMIN_SETTINGS) as (db, auth, _):
            return _dump(await system_api.report_filters(auth, db))

    @server.tool(annotations=WRITE)
    async def set_report_filters(ctx: Context, data: system_api.ReportFilters) -> dict[str, Any]:
        """Altera os filtros que o relatório abre já escolhidos."""
        async with call(ctx, "settings.edit", P.ADMIN_SETTINGS) as (db, auth, _):
            return _dump(await system_api.set_report_filters(data, auth, request(ctx), db))

    @server.tool(annotations=READ)
    async def get_ticket_list_settings(ctx: Context) -> dict[str, Any]:
        """As colunas e a ordem da lista de chamados."""
        async with call(ctx, "settings.view", P.ADMIN_SETTINGS) as (db, auth, _):
            return _dump(await system_api.ticket_list(auth, db))

    @server.tool(annotations=WRITE)
    async def set_ticket_list_settings(ctx: Context, data: system_api.TicketList) -> dict[str, Any]:
        """Altera as colunas e a ordem da lista de chamados."""
        async with call(ctx, "settings.edit", P.ADMIN_SETTINGS) as (db, auth, _):
            return _dump(await system_api.set_ticket_list(data, auth, request(ctx), db))

    @server.tool(annotations=READ)
    async def get_audit_retention(ctx: Context) -> dict[str, Any]:
        """Por quantos meses a auditoria fica guardada (nulo: sempre). Só se muda pela tela."""
        async with call(ctx, "settings.view", P.ADMIN_SETTINGS) as (db, auth, _):
            return _dump(await system_api.audit_retention(auth, db))

    @server.tool(annotations=READ)
    async def get_work_hours(ctx: Context) -> dict[str, Any]:
        """O expediente da empresa e os feriados."""
        async with call(ctx, ANY) as (db, auth, _):
            return _dump(await system_api.work_hours(auth, db))

    @server.tool(annotations=WRITE)
    async def set_work_hours(ctx: Context, data: WorkHoursIn) -> dict[str, Any]:
        """Altera o expediente da empresa e os feriados."""
        async with call(ctx, "settings.edit", P.ADMIN_SETTINGS) as (db, auth, _):
            return _dump(await system_api.set_work_hours(data, auth, request(ctx), db))

    # --- auditoria ----------------------------------------------------------------------------

    @server.tool(annotations=READ)
    async def list_audit_log(
        ctx: Context,
        action: Annotated[
            str | None, Field(max_length=100, description="prefixo da ação, ex.: auth. ou user.")
        ] = None,
        actor_id: Annotated[uuid.UUID | None, Field(description="quem fez (id da pessoa)")] = None,
        ip: Annotated[
            str | None, Field(max_length=50, description="IP ou faixa, ex.: 45.186.88.0/24")
        ] = None,
        since: Annotated[AwareDatetime | None, Field(description="a partir de")] = None,
        until: Annotated[AwareDatetime | None, Field(description="antes de")] = None,
        cursor: Annotated[int | None, Field(description="o next_cursor da página anterior")] = None,
        limit: Annotated[int, Field(ge=1, le=200)] = 50,
    ) -> dict[str, Any]:
        """O log de auditoria, do mais novo para trás."""
        async with call(ctx, "audit.view", P.AUDIT_VIEW) as (db, auth, _):
            page = await audit_api.list_audit(
                auth,
                db,
                action=[action] if action else None,
                actor_id=actor_id,
                ip=ip,
                since=since,
                until=until,
                cursor=cursor,
                limit=limit,
            )
            return _dump(page)
