"""As ferramentas do MCP equivalentes às outras rotas da API (mcp_server/api_tools.py): as mesmas
regras dos handlers, com a permissão do token e a do dono."""

from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from chamados.modules.audit.models import AuditLog
from chamados.modules.identity.token_access import PERMISSIONS
from tests.api.test_mcp import erro, ferramenta
from tests.apoio import EMPRESA, PESSOA, criar_token, registrar
from tests.conftest import criar_usuario

TODAS = sorted(PERMISSIONS)


def _robo(db: Session, papel: str = "admin", permissoes: list[str] | None = None) -> str:
    criar_usuario(db, "robo@x.com", papel, nome="Robô", grupos={"TI": "member"})
    return criar_token(db, "robo@x.com", TODAS if permissoes is None else permissoes)


def test_clientes_cadastrar_alterar_e_consultar(client: TestClient, db: Session) -> None:
    robo = _robo(db)
    assert ferramenta(client, robo, "get_me")["role"] == "admin"
    dados = {"data": PESSOA, "request_id": "cliente-1"}
    criado = ferramenta(client, robo, "create_client", **dados)
    assert criado["name"] == "João da Silva" and criado["document"] == "52998224725"
    # Repetir com o mesmo request_id devolve o mesmo, sem cadastrar de novo
    assert ferramenta(client, robo, "create_client", **dados)["id"] == criado["id"]
    assert ferramenta(client, robo, "list_clients")["total"] == 1

    alterado = ferramenta(
        client, robo, "update_client", client_id=criado["id"], data={**PESSOA, "city": "Santos"}
    )
    assert alterado["city"] == "Santos"
    assert ferramenta(client, robo, "get_client", client_id=criado["id"])["city"] == "Santos"
    # A validação da API: o CPF inválido volta com o motivo
    invalido = erro(client, robo, "create_client", data={**PESSOA, "document": "111.111.111-11"})
    assert "CPF" in invalido
    # Na auditoria, como pela API, com o navegador de quem chamou
    log = db.scalar(select(AuditLog).where(AuditLog.action == "client.created"))
    assert log is not None and log.user_agent


def test_clientes_pedem_a_permissao_do_token_e_a_do_dono(client: TestClient, db: Session) -> None:
    so_ver = _robo(db, permissoes=["clients.view"])
    recusa = erro(client, so_ver, "create_client", data=EMPRESA)
    assert recusa == "Este token de API não tem permissão para esta ação."
    # Colaborador fora do grupo que cadastra clientes: o token não passa do dono
    criar_usuario(db, "colab@x.com", nome="Colab", grupos={"TI": "member"})
    colab = criar_token(db, "colab@x.com", ["clients.view", "clients.create"])
    assert erro(client, colab, "list_clients") == "Você não tem permissão para esta ação."


def test_usuarios_grupos_e_link(client: TestClient, db: Session) -> None:
    robo = _robo(db)
    ti = next(t for t in ferramenta(client, robo, "list_teams")["items"] if t["name"] == "TI")
    nova = ferramenta(
        client,
        robo,
        "create_user",
        data={
            "email": "nova@x.com",
            "username": "nova",
            "full_name": "Nova Pessoa",
            "display_name": "Nova",
            "password": "senha-provisoria-1",
            "team_ids": [ti["id"]],
        },
    )
    assert [u["email"] for u in ferramenta(client, robo, "list_users")["items"]] == ["nova@x.com"]
    mudanca = {"display_name": "Nô"}
    alterada = ferramenta(client, robo, "update_user", user_id=nova["id"], data=mudanca)
    assert alterada["display_name"] == "Nô" and alterada["email"] == "nova@x.com"
    assert ferramenta(client, robo, "send_access_link", user_id=nova["id"])["purpose"]

    infra = ferramenta(client, robo, "create_team", data={"name": "Infra"})
    com = ferramenta(
        client, robo, "set_team_member", team_id=infra["id"], user_id=nova["id"], role="supervisor"
    )
    assert [m["role"] for m in com["members"]] == ["supervisor"]
    sem = ferramenta(client, robo, "remove_team_member", team_id=infra["id"], user_id=nova["id"])
    assert sem["members"] == []
    assert (
        ferramenta(client, robo, "update_team", team_id=infra["id"], data={"name": "Redes"})["name"]
        == "Redes"
    )
    assert ferramenta(client, robo, "delete_user", user_id=nova["id"])["deleted"]
    assert ferramenta(client, robo, "list_users")["items"] == []


def test_categorias_e_status(client: TestClient, db: Session) -> None:
    robo = _robo(db)
    categoria = ferramenta(client, robo, "create_category", data={"name": "Rede"})
    alterada = ferramenta(
        client, robo, "update_category", category_id=categoria["id"], data={"name": "Redes"}
    )
    assert alterada["name"] == "Redes"
    assert "Redes" in [c["name"] for c in ferramenta(client, robo, "list_categories")["items"]]

    status = ferramenta(client, robo, "create_status", data={"name": "Em teste", "kind": "open"})
    novo = next(s for s in status["items"] if s["name"] == "Em teste")
    nome = {"name": "Testando"}
    status = ferramenta(client, robo, "rename_status", status_id=novo["id"], data=nome)
    ordem = [novo["id"], *(s["id"] for s in status["items"] if s["id"] != novo["id"])]
    reordenado = ferramenta(client, robo, "reorder_statuses", ids=ordem)
    assert reordenado["items"][0]["name"] == "Testando"
    restantes = ferramenta(client, robo, "delete_status", status_id=novo["id"])["items"]
    assert "Testando" not in [s["name"] for s in restantes]
    assert ferramenta(client, robo, "list_resolution_codes")["items"]


def test_chamados_fluxo_responsaveis_e_tarefas(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    numero = registrar(client, cenario)["number"]
    client.cookies.clear()
    bia = criar_token(db, "bia@x.com")  # supervisora do TI
    assert ferramenta(client, bia, "count_tickets")["all"] == 1

    pronto = ferramenta(
        client, bia, "set_ticket_assignees", number=numero, assignee_ids=[cenario["bia"]]
    )
    assert pronto["assignee"]["id"] == cenario["bia"] and pronto["co_assignees"] == []
    feito = ferramenta(
        client, bia, "transition_ticket", number=numero, action="wait", comment="Aguardando peça"
    )
    assert feito["status"]["kind"] == "waiting"
    assert (
        ferramenta(client, bia, "transition_ticket", number=numero, action="resume")["status"][
            "kind"
        ]
        == "open"
    )

    tarefa = ferramenta(client, bia, "add_task", number=numero, body="Troquei o cabo")
    editada = ferramenta(
        client, bia, "edit_task", number=numero, task_id=tarefa["id"], body="Troquei o cabo azul"
    )
    assert editada["body"] == "Troquei o cabo azul"
    ferramenta(client, bia, "delete_task", number=numero, task_id=tarefa["id"])
    tarefas = ferramenta(client, bia, "get_ticket", number=numero)["tasks"]
    assert tarefa["id"] not in [t["id"] for t in tarefas]

    opcoes = ferramenta(client, bia, "list_options")["statuses"]
    cancelado = next(s["id"] for s in opcoes if s["kind"] == "canceled")
    recusa = erro(client, bia, "bulk_change_status", numbers=[numero], status_id=cancelado)
    assert recusa == "Para cancelar o chamado, use cancel_ticket."
    aguardando = next(s["id"] for s in opcoes if s["kind"] == "waiting")
    em_massa = ferramenta(client, bia, "bulk_change_status", numbers=[numero], status_id=aguardando)
    assert em_massa == {"updated": [numero], "failed": []}


def test_configuracoes_relatorio_e_auditoria(client: TestClient, db: Session) -> None:
    robo = _robo(db)
    assert ferramenta(client, robo, "get_company")["company"] is None
    filtros = ferramenta(client, robo, "get_report_filters")
    assert ferramenta(client, robo, "set_report_filters", data=filtros) == filtros
    lista = ferramenta(client, robo, "get_ticket_list_settings")
    assert ferramenta(client, robo, "set_ticket_list_settings", data=lista) == lista
    assert ferramenta(client, robo, "get_work_hours")["weekdays"] == [0, 1, 2, 3, 4]
    assert ferramenta(client, robo, "report_options")["teams"]
    relatorio = ferramenta(client, robo, "get_report", start="2026-12-01", end="2026-12-07")
    assert relatorio["totals"]
    ferramenta(client, robo, "create_team", data={"name": "Infra"})
    acoes = [e["action"] for e in ferramenta(client, robo, "list_audit_log")["items"]]
    assert acoes[0] == "team.created"
