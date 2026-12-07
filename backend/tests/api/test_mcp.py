"""Servidor MCP em /mcp (modules/mcp_server): ferramentas sobre os mesmos services da API, com o
token de API da pessoa."""

import json
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from chamados.modules.identity.idempotency import digest
from chamados.modules.identity.models import IdempotencyKey
from chamados.modules.tickets.models import Ticket, TicketRead
from chamados.modules.tickets.schemas import CommentIn
from tests.apoio import criar_token, eventos, registrar
from tests.conftest import criar_usuario

ACCEPT = "application/json, text/event-stream"
_ids = count(1)


def _rpc(client: TestClient, raw: str, method: str, params: dict[str, Any] | None = None) -> Any:
    r = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": next(_ids), "method": method, "params": params or {}},
        headers={"Authorization": f"Bearer {raw}", "Accept": ACCEPT},
    )
    assert r.status_code == 200, r.text
    return r.json()["result"]


def ferramenta(client: TestClient, raw: str, nome: str, **args: Any) -> dict[str, Any]:
    result = _rpc(client, raw, "tools/call", {"name": nome, "arguments": args})
    assert not result["isError"], result["content"][0]["text"]
    structured: dict[str, Any] = result["structuredContent"]
    return structured


def erro(client: TestClient, raw: str, nome: str, **args: Any) -> str:
    result = _rpc(client, raw, "tools/call", {"name": nome, "arguments": args})
    assert result["isError"]
    text: str = result["content"][0]["text"]
    # O SDK põe o nome da ferramenta na frente da mensagem.
    return text.removeprefix(f"Error executing tool {nome}: ")


def test_sem_token_valido_a_rota_recusa(client: TestClient) -> None:
    for header in ({}, {"Authorization": "Bearer tf_errado"}):
        r = client.post("/mcp", json={}, headers={"Accept": ACCEPT, **header})
        assert r.status_code == 401
        assert r.headers["www-authenticate"] == "Bearer"


def test_ferramentas_anunciadas(
    client: TestClient,
    cenario: dict[str, Any],
    db: Session,
) -> None:
    raw = criar_token(db, "ana@x.com", "read")
    assert (
        "Você age em nome da pessoa"
        in _rpc(
            client,
            raw,
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "teste", "version": "1"},
            },
        )["instructions"]
    )
    tools = {t["name"]: t for t in _rpc(client, raw, "tools/list")["tools"]}
    leitura = {"list_tickets", "get_ticket", "get_ticket_history", "list_options", "search_clients"}
    escrita = {"create_ticket", "add_task", "change_status", "assign_ticket", "transfer_ticket"}
    escrita |= {"cancel_ticket", "update_ticket"}
    leitura |= {"list_whatsapp_chats", "get_whatsapp_chat", "search_whatsapp_messages"}
    leitura |= {"list_internal_chats", "get_internal_chat", "search_internal_messages"}
    whatsapp = {"send_whatsapp_message", "edit_whatsapp_message", "delete_whatsapp_message"}
    escrita |= whatsapp | {"mark_whatsapp_chat_read"}
    escrita |= {"send_internal_message", "edit_internal_message", "mark_internal_chat_read"}
    escrita |= {"delete_internal_message"}
    # As equivalentes às outras rotas da API (api_tools.py)
    leitura |= {"get_me", "count_tickets", "list_clients", "get_client", "list_users", "get_user"}
    leitura |= {"list_teams", "list_categories", "list_statuses", "list_resolution_codes"}
    leitura |= {"report_options", "get_report", "get_company", "get_report_filters"}
    leitura |= {"get_ticket_list_settings", "get_work_hours", "list_audit_log"}
    leitura |= {"get_audit_retention"}
    apagar = {"delete_task", "delete_user", "remove_team_member", "delete_status", "remove_logo"}
    escrita |= apagar | {"bulk_change_status", "transition_ticket", "set_ticket_assignees"}
    escrita |= {"edit_task", "create_client", "update_client", "create_user", "update_user"}
    escrita |= {"send_access_link", "create_team", "update_team", "set_team_member"}
    escrita |= {"create_category", "update_category", "create_status", "rename_status"}
    escrita |= {"reorder_statuses", "update_settings", "set_logo", "set_company"}
    escrita |= {"set_report_filters", "set_ticket_list_settings", "set_work_hours"}
    assert set(tools) == leitura | escrita
    assert all(tools[n]["annotations"]["readOnlyHint"] for n in leitura)
    assert not any(tools[n]["annotations"]["readOnlyHint"] for n in escrita)
    destrutivas = {n for n in escrita if tools[n]["annotations"]["destructiveHint"]}
    assert destrutivas == {
        "cancel_ticket", "delete_whatsapp_message", "delete_internal_message", *apagar
    }  # fmt: skip
    # O que chega ao cliente, fora do TicketFlow
    assert {n for n in tools if tools[n]["annotations"]["openWorldHint"]} == whatsapp


def test_leitura_com_a_visibilidade_da_pessoa(
    client: TestClient,
    cenario: dict[str, Any],
    db: Session,
) -> None:
    numero = registrar(client, cenario, description="Papel **atolado**")["number"]
    client.post(f"/api/v1/tickets/{numero}/comments", json={"body": "Troquei o rolo"})
    client.cookies.clear()
    ana = criar_token(db, "ana@x.com", "read")

    lista = ferramenta(client, ana, "list_tickets", query="impressora")
    assert [t["number"] for t in lista["items"]] == [numero]
    lido = ferramenta(client, ana, "get_ticket", number=numero)
    assert lido["ticket"]["description"] == "Papel **atolado**"
    assert [t["body"] for t in lido["tasks"]] == ["Troquei o rolo"]
    assert "comment" in lido["ticket"]["allowed_actions"]
    # O assistente lê sem contar como visita da pessoa (o aviso de novidade continua)
    assert db.scalar(select(func.count()).select_from(TicketRead)) == 0
    historico = ferramenta(client, ana, "get_ticket_history", number=numero)
    assert historico["items"][0]["type"] == "ticket.created"
    opcoes = ferramenta(client, ana, "list_options")
    assert {s["kind"] for s in opcoes["statuses"]} >= {"open", "closed"}
    assert [t["name"] for t in opcoes["teams"] if t["i_am_member"]] == ["TI"]
    clientes = ferramenta(client, ana, "search_clients", query="padrão")
    assert [c["id"] for c in clientes["items"]] == [cenario["cliente"]]

    # O Caio, da Infra, não vê o chamado do TI
    caio = criar_token(db, "caio@x.com", "read")
    assert erro(client, caio, "get_ticket", number=numero) == "Você não tem acesso a este chamado."
    assert ferramenta(client, caio, "list_tickets")["items"] == []


def test_escrita_registra_comenta_e_muda_o_status(
    client: TestClient,
    cenario: dict[str, Any],
    db: Session,
) -> None:
    client.cookies.clear()
    ana = criar_token(db, "ana@x.com")
    dados = {
        "title": "Sem rede no 2º andar",
        "client_id": cenario["cliente"],
        "team_id": cenario["ti"],
        "request_id": "pedido-1",
    }
    criado = ferramenta(client, ana, "create_ticket", **dados)
    assert criado["assignee"]["display_name"] == "Ana"
    # Repetir com o mesmo request_id devolve o mesmo chamado, sem registrar de novo
    assert ferramenta(client, ana, "create_ticket", **dados)["number"] == criado["number"]
    assert db.scalar(select(func.count()).select_from(Ticket)) == 1
    outro = erro(client, ana, "create_ticket", **{**dados, "title": "Outro título"})
    assert outro == "Este request_id já foi usado com outros dados."

    numero = criado["number"]
    tarefa = ferramenta(
        client, ana, "add_task", number=numero, body="Reiniciei o switch", time_spent_minutes=15
    )
    assert tarefa["time_spent_minutes"] == 15
    mudou = ferramenta(client, ana, "change_status", number=numero, status_id=2)
    assert mudou["status"]["kind"] == "waiting"

    client.headers["Authorization"] = f"Bearer {ana}"
    tipos = {e["type"]: e for e in eventos(client, numero)}
    assert tipos["ticket.created"]["payload"]["via"] == "mcp"
    assert tipos["ticket.status_changed"]["payload"]["via"] == "mcp"


def test_tarefa_com_a_data_em_que_foi_feita(
    client: TestClient,
    cenario: dict[str, Any],
    db: Session,
) -> None:
    numero = registrar(client, cenario)["number"]
    client.cookies.clear()
    ana = criar_token(db, "ana@x.com")
    ontem = (datetime.now(UTC) - timedelta(days=1)).replace(microsecond=0)
    tarefa = ferramenta(
        client, ana, "add_task", number=numero, body="Ontem", done_at=ontem.isoformat()
    )
    assert datetime.fromisoformat(tarefa["done_at"]) == ontem
    # Sem fuso, a data é ambígua: recusada
    assert "done_at" in erro(
        client, ana, "add_task", number=numero, body="x", done_at="2026-11-15T14:00:00"
    )


def test_altera_os_campos_do_chamado(
    client: TestClient,
    cenario: dict[str, Any],
    db: Session,
) -> None:
    numero = registrar(client, cenario, beneficiary_name="João")["number"]
    client.cookies.clear()
    ana = criar_token(db, "ana@x.com")
    lido = ferramenta(client, ana, "get_ticket", number=numero)["ticket"]

    r = ferramenta(
        client,
        ana,
        "update_ticket",
        number=numero,
        title="Impressora do 3º andar",
        contact="",
        etag=lido["etag"],
    )
    assert r["title"] == "Impressora do 3º andar"
    assert r["beneficiary_name"] is None
    # Só os campos informados mudam
    assert r["description"] == lido["description"]
    assert r["client"] == lido["client"]
    # O etag da leitura antiga não vale mais: não sobrescreve
    texto = erro(client, ana, "update_ticket", number=numero, title="Outro", etag=lido["etag"])
    assert texto == "O chamado foi alterado por outra pessoa. Recarregue e tente de novo."

    client.headers["Authorization"] = f"Bearer {ana}"
    alterado = next(e for e in eventos(client, numero) if e["type"] == "ticket.updated")
    assert alterado["payload"]["via"] == "mcp"
    assert set(alterado["payload"]["changes"]) == {"title", "beneficiary_name"}

    leitura = criar_token(db, "ana@x.com", "read")
    texto = erro(client, leitura, "update_ticket", number=numero, title="Não pode")
    assert texto == "Este token de API não tem permissão para esta ação."


def test_token_de_leitura_nao_altera(
    client: TestClient,
    cenario: dict[str, Any],
    db: Session,
) -> None:
    numero = registrar(client, cenario)["number"]
    client.cookies.clear()
    ana = criar_token(db, "ana@x.com", "read")
    assert erro(client, ana, "add_task", number=numero, body="Não pode") == (
        "Este token de API não tem permissão para esta ação."
    )


def test_recusa_da_regra_vem_no_idioma_da_pessoa(
    client: TestClient,
    cenario: dict[str, Any],
    db: Session,
) -> None:
    numero = registrar(client, cenario)["number"]
    client.patch("/api/v1/me", json={"locale": "en"})
    client.cookies.clear()
    ana = criar_token(db, "ana@x.com")
    assert erro(client, ana, "change_status", number=numero, status_id=999) == "Status not found."


def test_atribuir_transferir_e_cancelar(
    client: TestClient,
    cenario: dict[str, Any],
    db: Session,
) -> None:
    numero = registrar(client, cenario)["number"]  # da Ana, no TI
    client.cookies.clear()
    ana = criar_token(db, "ana@x.com")

    # add: a Bia entra como mais uma responsável; repetir não muda nada
    for _ in range(2):
        r = ferramenta(
            client, ana, "assign_ticket", number=numero, assignee=cenario["bia"], mode="add"
        )
    assert r["assignee"]["display_name"] == "Ana"
    assert [c["display_name"] for c in r["co_assignees"]] == ["Bia"]
    # main: a Bia vira a principal, no lugar da Ana
    r = ferramenta(client, ana, "assign_ticket", number=numero, assignee=cenario["bia"])
    assert r["assignee"]["display_name"] == "Bia" and r["co_assignees"] == []
    # "me": a Ana assume de volta
    r = ferramenta(client, ana, "assign_ticket", number=numero, assignee="me")
    assert r["assignee"]["display_name"] == "Ana"
    texto = erro(client, ana, "assign_ticket", number=numero, assignee=cenario["caio"])
    assert texto == "O responsável precisa ser um membro ativo do grupo."

    # Transferir para a Infra, com o Caio; a Ana deixa de poder alterar
    r = ferramenta(
        client,
        ana,
        "transfer_ticket",
        number=numero,
        team_id=cenario["infra"],
        assignee_id=cenario["caio"],
        reason="É da rede",
    )
    assert r["team"]["name"] == "Infra" and r["assignee"]["display_name"] == "Caio"
    assert (
        erro(client, ana, "cancel_ticket", number=numero)
        == "Você não tem permissão para esta ação."
    )

    # O Caio cancela; repetir não dá erro
    caio = criar_token(db, "caio@x.com")
    for _ in range(2):
        r = ferramenta(client, caio, "cancel_ticket", number=numero, comment="Duplicado do #999")
        assert r["status"]["kind"] == "canceled"
    client.headers["Authorization"] = f"Bearer {caio}"
    tipos = [e["type"] for e in eventos(client, numero)]
    assert tipos.count("ticket.status_changed") == 1
    assert "ticket.transferred" in tipos


def test_cancelar_com_token_de_leitura(
    client: TestClient,
    cenario: dict[str, Any],
    db: Session,
) -> None:
    numero = registrar(client, cenario)["number"]
    client.cookies.clear()
    ana = criar_token(db, "ana@x.com", "read")
    assert (
        erro(client, ana, "cancel_ticket", number=numero)
        == "Este token de API não tem permissão para esta ação."
    )


def test_change_status_nao_cancela(
    client: TestClient,
    cenario: dict[str, Any],
    db: Session,
) -> None:
    numero = registrar(client, cenario)["number"]
    client.cookies.clear()
    ana = criar_token(db, "ana@x.com")
    opcoes = ferramenta(client, ana, "list_options")
    cancelado = next(s["id"] for s in opcoes["statuses"] if s["kind"] == "canceled")
    texto = erro(client, ana, "change_status", number=numero, status_id=cancelado)
    assert texto == "Para cancelar o chamado, use cancel_ticket."
    lido = ferramenta(client, ana, "get_ticket", number=numero)
    assert lido["ticket"]["status"]["kind"] == "open"


def test_request_id_parado_e_retomado(
    client: TestClient,
    cenario: dict[str, Any],
    db: Session,
) -> None:
    numero = registrar(client, cenario)["number"]
    client.cookies.clear()
    ana = criar_token(db, "ana@x.com")
    args = {"number": numero, **CommentIn(body="Feito").model_dump(mode="json")}
    parada = IdempotencyKey(
        owner_hash=digest(f"Bearer {ana}".encode()),
        key="mcp:r9",
        fingerprint=digest(json.dumps(args, sort_keys=True, default=str).encode()),
    )
    db.add(parada)
    db.commit()
    texto = erro(client, ana, "add_task", number=numero, body="Feito", request_id="r9")
    assert texto == "Uma chamada com este request_id ainda está em andamento."

    # Parada há mais de 5 minutos (o processo caiu): a nova assume
    parada.created_at = datetime.now(UTC) - timedelta(minutes=6)
    db.commit()
    assert ferramenta(client, ana, "add_task", number=numero, body="Feito", request_id="r9")


def test_dados_invalidos_sem_os_valores(
    client: TestClient,
    cenario: dict[str, Any],
    db: Session,
) -> None:
    client.cookies.clear()
    ana = criar_token(db, "ana@x.com")
    # Passa no schema da ferramenta (3 caracteres), mas o do chamado tira os espaços
    texto = erro(
        client,
        ana,
        "create_ticket",
        title="  ab  ",
        client_id=cenario["cliente"],
        team_id=cenario["ti"],
    )
    assert texto == "Dados inválidos: title."


def test_titulo_ate_300_caracteres_como_na_api(
    client: TestClient,
    cenario: dict[str, Any],
    db: Session,
) -> None:
    client.cookies.clear()
    ana = criar_token(db, "ana@x.com")
    dados = {"client_id": cenario["cliente"], "team_id": cenario["ti"]}
    criado = ferramenta(client, ana, "create_ticket", title="x" * 300, **dados)
    assert len(criado["title"]) == 300
    assert "title" in erro(client, ana, "create_ticket", title="x" * 301, **dados)


def test_senha_provisoria(client: TestClient, db: Session) -> None:
    criar_usuario(db, "ana@x.com", trocar_senha=True)
    ana = criar_token(db, "ana@x.com", "read")
    assert erro(client, ana, "list_tickets") == "Troque a senha provisória antes de continuar."
    r = client.get("/api/v1/me", headers={"Authorization": f"Bearer {ana}"})
    assert r.status_code == 403
