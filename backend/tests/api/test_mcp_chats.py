"""Servidor MCP: as ferramentas do WhatsApp e do chat interno, com as permissões do token (áreas
whatsapp e chat) e o acesso da pessoa dona dele. A ponte do WhatsApp é falsa (PonteFalsa)."""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from chamados.config import Settings
from chamados.modules.identity.models import IdempotencyKey
from chamados.modules.internal_chat.models import InternalMessage
from chamados.modules.jobs.models import Job
from chamados.modules.mcp_server import server
from chamados.modules.whatsapp.models import WhatsAppChat, WhatsAppMessage
from tests.api.test_mcp import erro, ferramenta
from tests.apoio import criar_token
from tests.conftest import criar_usuario
from tests.telas.test_web_whatsapp import PonteFalsa, _chega, _conversa, _msg, _numero

WHATSAPP = ["whatsapp.view", "whatsapp.create", "whatsapp.edit"]
CHAT = ["chat.view", "chat.create", "chat.edit", "chat.delete"]
SEM_PERMISSAO = "Este token de API não tem permissão para esta ação."


@pytest.fixture
def ponte(monkeypatch: pytest.MonkeyPatch) -> PonteFalsa:
    falsa = PonteFalsa()
    monkeypatch.setattr(server, "get_bridge", lambda _settings: falsa)
    return falsa


@pytest.fixture
def conversa(db: Session, settings: Settings) -> str:
    """A assistente no grupo do número, com uma mensagem de cliente que chegou; o id da conversa."""
    criar_usuario(db, "ia@x.com", nome="Assistente", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Bom dia, a impressora parou"))
    return str(_conversa(db).public_id)


def test_whatsapp_le_responde_e_marca_como_lida(
    client: TestClient, db: Session, ponte: PonteFalsa, conversa: str
) -> None:
    ia = criar_token(db, "ia@x.com", WHATSAPP)

    lista = ferramenta(client, ia, "list_whatsapp_chats", unread_only=True)["items"]
    assert [(c["id"], c["phone"], c["unread"]) for c in lista] == [(conversa, "5511999990000", 1)]
    assert lista[0]["last_message"]["text"] == "Bom dia, a impressora parou"
    [recebida] = ferramenta(client, ia, "get_whatsapp_chat", chat_id=conversa)["messages"]
    assert (recebida["from_me"], recebida["sender_name"]) == (False, "Maria Cliente")
    # Ler não marca como lida
    assert _conversa(db).unread == 1

    pedido = {
        "chat_id": conversa,
        "text": "Vou abrir um chamado",
        "reply_to_message_id": recebida["id"],
        "request_id": "r1",
    }
    enviada = ferramenta(client, ia, "send_whatsapp_message", **pedido)
    assert (enviada["author"], enviada["status"]) == ("Assistente", "sent")
    assert enviada["reply_to_message_id"] == recebida["id"]
    # O cliente recebe com o nome da dona do token, uma vez só, mesmo repetindo a chamada
    assert ferramenta(client, ia, "send_whatsapp_message", **pedido)["id"] == enviada["id"]
    assert [texto for _, _, texto, _ in ponte.enviadas] == ["*Assistente:*\nVou abrir um chamado"]

    novas = ferramenta(
        client, ia, "get_whatsapp_chat", chat_id=conversa, after_message_id=recebida["id"]
    )["messages"]
    assert [m["id"] for m in novas] == [enviada["id"]]

    assert ferramenta(client, ia, "mark_whatsapp_chat_read", chat_id=conversa)["unread"] == 0
    assert _conversa(db).unread == 0

    editada = ferramenta(
        client,
        ia,
        "edit_whatsapp_message",
        chat_id=conversa,
        message_id=enviada["id"],
        text="Vou abrir o chamado agora",
    )
    assert (editada["text"], editada["edited"]) == ("Vou abrir o chamado agora", True)
    assert ponte.editadas[0][1] == "*Assistente:*\nVou abrir o chamado agora"

    busca = ferramenta(client, ia, "search_whatsapp_messages", query="impressora")["items"]
    assert [(b["chat"]["id"], b["message"]["id"]) for b in busca] == [(conversa, recebida["id"])]

    # Apagar para todos pede a permissão de excluir
    args = {"chat_id": conversa, "message_id": enviada["id"]}
    assert erro(client, ia, "delete_whatsapp_message", **args) == SEM_PERMISSAO
    apagar = criar_token(db, "ia@x.com", ["whatsapp.delete"])
    assert ferramenta(client, apagar, "delete_whatsapp_message", **args)["deleted"]
    assert len(ponte.apagadas) == 1


def test_whatsapp_com_o_acesso_da_pessoa(
    client: TestClient, db: Session, ponte: PonteFalsa, conversa: str
) -> None:
    so_chamados = criar_token(db, "ia@x.com", ["tickets.view"])
    assert erro(client, so_chamados, "list_whatsapp_chats") == SEM_PERMISSAO
    assert erro(client, so_chamados, "get_whatsapp_chat", chat_id=conversa) == SEM_PERMISSAO

    # O Caio, da Infra, não atende o número
    criar_usuario(db, "caio@x.com", nome="Caio", grupos={"Infra": "member"})
    caio = criar_token(db, "caio@x.com", WHATSAPP)
    assert ferramenta(client, caio, "list_whatsapp_chats")["items"] == []
    acesso = "Você não tem acesso a este número do WhatsApp."
    assert erro(client, caio, "get_whatsapp_chat", chat_id=conversa) == acesso
    assert erro(client, caio, "send_whatsapp_message", chat_id=conversa, text="Oi") == acesso
    assert ponte.enviadas == []

    # A conversa bloqueada some também para a assistente
    db.execute(update(WhatsAppChat).values(blocked_at=datetime.now(UTC)))
    db.commit()
    ia = criar_token(db, "ia@x.com", WHATSAPP)
    assert ferramenta(client, ia, "list_whatsapp_chats")["items"] == []
    assert ferramenta(client, ia, "search_whatsapp_messages", query="impressora")["items"] == []
    nao_achou = "Conversa não encontrada."
    assert erro(client, ia, "get_whatsapp_chat", chat_id=conversa) == nao_achou
    assert erro(client, ia, "send_whatsapp_message", chat_id=conversa, text="Oi") == nao_achou


def test_whatsapp_repetir_sem_o_resultado_guardado_nao_manda_de_novo(
    client: TestClient, db: Session, ponte: PonteFalsa, conversa: str
) -> None:
    ia = criar_token(db, "ia@x.com", WHATSAPP)
    pedido = {"chat_id": conversa, "text": "Já vou ver", "request_id": "r1"}
    enviada = ferramenta(client, ia, "send_whatsapp_message", **pedido)
    # O processo caiu depois do envio e antes de guardar o resultado do request_id
    db.execute(delete(IdempotencyKey))
    db.commit()
    assert ferramenta(client, ia, "send_whatsapp_message", **pedido)["id"] == enviada["id"]
    assert len(ponte.enviadas) == 1
    assert db.scalar(select(func.count()).select_from(Job)) == 0

    # Caiu antes da ponte: a mensagem ficou pending, e a repetição a põe na fila
    db.execute(update(WhatsAppMessage).values(status="pending"))
    db.execute(delete(IdempotencyKey))
    db.commit()
    assert ferramenta(client, ia, "send_whatsapp_message", **pedido)["id"] == enviada["id"]
    assert len(ponte.enviadas) == 1
    assert [j.args for j in db.scalars(select(Job))] == [{"message_id": enviada["id"]}]

    # O mesmo request_id com outro texto (a chave já venceu) é outra mensagem, não a antiga
    db.execute(delete(IdempotencyKey))
    db.commit()
    outra = ferramenta(client, ia, "send_whatsapp_message", **{**pedido, "text": "Resolvido"})
    assert outra["id"] != enviada["id"]
    assert [texto for _, _, texto, _ in ponte.enviadas][-1] == "*Assistente:*\nResolvido"


def test_whatsapp_limite_de_mensagens_por_minuto(
    client: TestClient, db: Session, ponte: PonteFalsa, conversa: str
) -> None:
    ia = criar_token(db, "ia@x.com", WHATSAPP)
    for i in range(server.WHATSAPP_PER_MINUTE):
        ferramenta(client, ia, "send_whatsapp_message", chat_id=conversa, text=f"Mensagem {i}")
    recusa = erro(client, ia, "send_whatsapp_message", chat_id=conversa, text="Mais uma")
    assert recusa == "Muitas mensagens nesta conversa em pouco tempo. Espere um minuto."
    assert len(ponte.enviadas) == server.WHATSAPP_PER_MINUTE
    saiu = select(func.count()).select_from(WhatsAppMessage).where(WhatsAppMessage.from_me)
    assert db.scalar(saiu) == server.WHATSAPP_PER_MINUTE


def test_chat_interno_conversa_com_a_equipe(client: TestClient, db: Session) -> None:
    ana = criar_usuario(db, "ana@x.com", nome="Ana", grupos={"TI": "member"})
    assistente = criar_usuario(db, "ia@x.com", nome="Assistente", grupos={"TI": "member"})
    ia = criar_token(db, "ia@x.com", CHAT)
    token_ana = criar_token(db, "ana@x.com", CHAT)

    pessoas = ferramenta(client, ia, "list_internal_chats")["items"]
    assert "Ana" in [p["person"]["display_name"] for p in pessoas]
    pedido = {
        "person_id": str(ana.public_id),
        "text": "Abri o chamado 1000 para você",
        "request_id": "i1",
    }
    enviada = ferramenta(client, ia, "send_internal_message", **pedido)
    assert (enviada["from_me"], enviada["status"]) == (True, "sent")
    assert ferramenta(client, ia, "send_internal_message", **pedido)["id"] == enviada["id"]
    assert db.scalar(select(func.count()).select_from(InternalMessage)) == 1

    nao_lidas = ferramenta(client, token_ana, "list_internal_chats", unread_only=True)["items"]
    assert [(p["person"]["display_name"], p["unread"]) for p in nao_lidas] == [("Assistente", 1)]
    da_assistente = {"person_id": str(assistente.public_id)}
    [recebida] = ferramenta(client, token_ana, "get_internal_chat", **da_assistente)["messages"]
    assert (recebida["text"], recebida["from_me"]) == ("Abri o chamado 1000 para você", False)
    # Ler não marca como lida; marcar dá os ticks azuis do outro lado
    assert ferramenta(client, token_ana, "list_internal_chats", unread_only=True)["items"]
    ferramenta(client, token_ana, "mark_internal_chat_read", **da_assistente)
    assert ferramenta(client, token_ana, "list_internal_chats", unread_only=True)["items"] == []
    da_ana = {"person_id": str(ana.public_id)}
    [lida] = ferramenta(client, ia, "get_internal_chat", **da_ana)["messages"]
    assert lida["status"] == "read"

    busca = ferramenta(client, token_ana, "search_internal_messages", query="chamado")["items"]
    assert [(b["person"]["display_name"], b["message"]["id"]) for b in busca] == [
        ("Assistente", enviada["id"])
    ]

    # Só quem mandou edita e apaga
    mudar = {"message_id": enviada["id"], "text": "Abri o chamado 1001 para você"}
    nao_edita = "Só dá para editar o texto de uma mensagem que você mandou."
    assert erro(client, token_ana, "edit_internal_message", **mudar) == nao_edita
    assert ferramenta(client, ia, "edit_internal_message", **mudar)["edited"]
    assert erro(client, token_ana, "delete_internal_message", message_id=enviada["id"]) == (
        "Só quem mandou a mensagem pode apagá-la."
    )
    ferramenta(client, ia, "delete_internal_message", message_id=enviada["id"])
    [apagada] = ferramenta(client, token_ana, "get_internal_chat", **da_assistente)["messages"]
    assert (apagada["deleted"], apagada["text"]) == (True, None)

    # Sem a área no token, nada do chat interno
    so_chamados = criar_token(db, "ia@x.com", ["tickets.view"])
    assert erro(client, so_chamados, "list_internal_chats") == SEM_PERMISSAO
