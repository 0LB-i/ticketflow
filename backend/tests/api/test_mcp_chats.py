"""Servidor MCP: as ferramentas do WhatsApp e do chat interno, com as permissões do token (áreas
whatsapp e chat) e o acesso da pessoa dona dele. A ponte do WhatsApp é falsa (PonteFalsa)."""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from chamados.config import Settings
from chamados.modules.audit.models import AuditLog
from chamados.modules.clients.models import Client
from chamados.modules.identity.models import ApiToken, IdempotencyKey, User
from chamados.modules.identity.tokens import sha256
from chamados.modules.internal_chat.models import InternalMessage
from chamados.modules.jobs.models import Job
from chamados.modules.mcp_server import server
from chamados.modules.whatsapp.models import (
    WhatsAppChannel,
    WhatsAppChannelManager,
    WhatsAppChat,
    WhatsAppMessage,
)
from tests.api.test_mcp import erro, ferramenta
from tests.apoio import criar_token, registrar
from tests.conftest import criar_cliente, criar_usuario, token_csrf
from tests.telas.test_web_whatsapp import (
    GRUPO_WA,
    PonteFalsa,
    _chega,
    _conversa,
    _msg,
    _nao_lidas,
    _numero,
)

WHATSAPP = ["whatsapp.view", "whatsapp.create", "whatsapp.edit"]
CHAT = ["chat.view", "chat.create", "chat.edit", "chat.delete"]
SEM_PERMISSAO = "Este token de API não tem permissão para esta ação."


def token_wa(
    db: Session,
    email: str,
    permissoes: list[str] = WHATSAPP,
    *,
    conversas: str = "all",
    grupos: list[uuid.UUID] | None = None,
    canais: list[uuid.UUID] | None = None,
) -> str:
    """Um token com as permissões e o alcance no WhatsApp (sem `canais`, todos os números)."""
    raw = criar_token(db, email, permissoes)
    if canais is None:
        canais = list(db.scalars(select(WhatsAppChannel.public_id)))
    db.execute(
        update(ApiToken)
        .where(ApiToken.token_hash == sha256(raw))
        .values(whatsapp_channels=canais, whatsapp_chats=conversas, whatsapp_groups=grupos or [])
    )
    db.commit()
    return raw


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
    ia = token_wa(db, "ia@x.com")

    lista = ferramenta(client, ia, "list_whatsapp_chats", unread_only=True)["items"]
    assert [(c["id"], c["phone"], c["unread"]) for c in lista] == [(conversa, "5511999990000", 1)]
    assert lista[0]["last_message"]["text"] == "Bom dia, a impressora parou"
    [recebida] = ferramenta(client, ia, "get_whatsapp_chat", chat_id=conversa)["messages"]
    assert (recebida["from_me"], recebida["sender_name"]) == (False, "Maria Cliente")
    # Ler não marca como lida
    assert _nao_lidas(db, _conversa(db)) == {"ia@x.com": 1}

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
    assert _nao_lidas(db, _conversa(db)) == {}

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
    apagar = token_wa(db, "ia@x.com", ["whatsapp.delete"])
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
    caio = token_wa(db, "caio@x.com")
    assert ferramenta(client, caio, "list_whatsapp_chats")["items"] == []
    acesso = "Você não tem acesso a este número do WhatsApp."
    assert erro(client, caio, "get_whatsapp_chat", chat_id=conversa) == acesso
    assert erro(client, caio, "send_whatsapp_message", chat_id=conversa, text="Oi") == acesso
    assert ponte.enviadas == []

    # A conversa bloqueada some também para a assistente
    db.execute(update(WhatsAppChat).values(blocked_at=datetime.now(UTC)))
    db.commit()
    ia = token_wa(db, "ia@x.com")
    assert ferramenta(client, ia, "list_whatsapp_chats")["items"] == []
    assert ferramenta(client, ia, "search_whatsapp_messages", query="impressora")["items"] == []
    nao_achou = "Conversa não encontrada."
    assert erro(client, ia, "get_whatsapp_chat", chat_id=conversa) == nao_achou
    assert erro(client, ia, "send_whatsapp_message", chat_id=conversa, text="Oi") == nao_achou


def test_whatsapp_repetir_sem_o_resultado_guardado_nao_manda_de_novo(
    client: TestClient, db: Session, ponte: PonteFalsa, conversa: str
) -> None:
    ia = token_wa(db, "ia@x.com")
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
    ia = token_wa(db, "ia@x.com")
    for i in range(server.WHATSAPP_PER_MINUTE):
        ferramenta(client, ia, "send_whatsapp_message", chat_id=conversa, text=f"Mensagem {i}")
    recusa = erro(client, ia, "send_whatsapp_message", chat_id=conversa, text="Mais uma")
    assert recusa == "Muitas mensagens nesta conversa em pouco tempo. Espere um minuto."
    assert len(ponte.enviadas) == server.WHATSAPP_PER_MINUTE
    saiu = select(func.count()).select_from(WhatsAppMessage).where(WhatsAppMessage.from_me)
    assert db.scalar(saiu) == server.WHATSAPP_PER_MINUTE


def test_whatsapp_limite_por_numero_so_conta_a_assistente(
    client: TestClient,
    db: Session,
    settings: Settings,
    ponte: PonteFalsa,
    conversa: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(server, "WHATSAPP_PER_NUMBER", 3)
    canal = db.scalar(select(WhatsAppChannel))
    assert canal is not None
    _grupos(settings, canal)
    acme = str(_conversa(db, GRUPO_WA).public_id)
    fornecedores = str(_conversa(db, OUTRO_GRUPO).public_id)
    # O que os atendentes mandaram pelo número não conta para a assistente
    bia = criar_usuario(db, "bia@x.com", nome="Bia", grupos={"Suporte": "member"})
    db.add_all(
        WhatsAppMessage(
            chat_id=_conversa(db).id,
            wa_id=f"BIA{i}",
            from_me=True,
            author_id=bia.id,
            body="Oi",
            status="sent",
            sent_at=datetime.now(UTC),
        )
        for i in range(5)
    )
    db.commit()
    ia = token_wa(db, "ia@x.com")
    for chat in (conversa, conversa, acme):
        ferramenta(client, ia, "send_whatsapp_message", chat_id=chat, text="Já vejo")
    recusa = erro(client, ia, "send_whatsapp_message", chat_id=fornecedores, text="Já vejo")
    assert (
        recusa == "Muitas mensagens por este número do WhatsApp em pouco tempo. Espere um minuto."
    )
    assert len(ponte.enviadas) == 3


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


# Alcance do token e filtro de saída ------------------------------------------------------------

BLOQUEADA = (
    "A mensagem não saiu: ela cita o que não é do cliente desta conversa. Tire e mande de novo:"
)
OUTRO_GRUPO = "120363000000000001@g.us"


def _grupos(settings: Settings, canal: WhatsAppChannel) -> None:
    _chega(
        settings,
        _msg(
            canal,
            "G1",
            "Oi, grupo",
            jid=GRUPO_WA,
            chat_name="Clientes ACME",
            sender="5511988880000@s.whatsapp.net",
            push_name="João ACME",
        ),
        _msg(canal, "G2", "Outro assunto", jid=OUTRO_GRUPO, chat_name="Fornecedores"),
    )


def test_alcance_do_token_no_whatsapp(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa, conversa: str
) -> None:
    canal = db.scalar(select(WhatsAppChannel))
    assert canal is not None
    _grupos(settings, canal)
    acme = str(_conversa(db, GRUPO_WA).public_id)
    fornecedores = str(_conversa(db, OUTRO_GRUPO).public_id)

    def nomes(raw: str) -> set[str]:
        return {c["name"] for c in ferramenta(client, raw, "list_whatsapp_chats")["items"]}

    # Sem número marcado, nada
    nenhum = token_wa(db, "ia@x.com", canais=[])
    assert nomes(nenhum) == set()
    assert erro(client, nenhum, "get_whatsapp_chat", chat_id=conversa) == "Conversa não encontrada."

    assert nomes(token_wa(db, "ia@x.com")) == {"Maria Cliente", "Clientes ACME", "Fornecedores"}

    # Só os grupos: a conversa individual não existe para a assistente
    grupos = token_wa(db, "ia@x.com", conversas="groups")
    assert nomes(grupos) == {"Clientes ACME", "Fornecedores"}
    assert erro(client, grupos, "get_whatsapp_chat", chat_id=conversa) == "Conversa não encontrada."
    assert ferramenta(client, grupos, "search_whatsapp_messages", query="impressora")["items"] == []

    # Só os grupos escolhidos
    escolhido = token_wa(db, "ia@x.com", conversas="selected", grupos=[uuid.UUID(acme)])
    assert nomes(escolhido) == {"Clientes ACME"}
    assert ferramenta(client, escolhido, "get_whatsapp_chat", chat_id=acme)["messages"]
    nao_achou = "Conversa não encontrada."
    assert erro(client, escolhido, "get_whatsapp_chat", chat_id=fornecedores) == nao_achou
    enviar = {"chat_id": fornecedores, "text": "Oi"}
    assert erro(client, escolhido, "send_whatsapp_message", **enviar) == nao_achou
    assert ponte.enviadas == []


def test_filtro_de_saida_so_deixa_o_que_e_do_cliente_da_conversa(
    client: TestClient,
    db: Session,
    settings: Settings,
    ponte: PonteFalsa,
    cenario: dict[str, Any],
) -> None:
    canal = _numero(db, "TI")
    _chega(settings, _msg(canal, "M1", "Bom dia"))
    _grupos(settings, canal)
    # O telefone da conversa (5511999990000) está no cadastro do Cliente Padrão
    padrao = db.scalar(select(Client).where(Client.public_id == uuid.UUID(cenario["cliente"])))
    assert padrao is not None
    padrao.phones = ["11999990000"]
    db.commit()
    outra = criar_cliente(db, "Outra Empresa", "11222333000181")
    meu = registrar(client, cenario)["number"]
    deles = registrar(client, cenario, client_id=outra)["number"]
    ana = token_wa(db, "ana@x.com")
    conversa = str(_conversa(db).public_id)
    grupo = str(_conversa(db, GRUPO_WA).public_id)

    lida = ferramenta(client, ana, "get_whatsapp_chat", chat_id=conversa)
    assert lida["clients"] == [{"id": cenario["cliente"], "name": "Cliente Padrão"}]

    def manda(chat: str, texto: str) -> dict[str, Any]:
        return ferramenta(client, ana, "send_whatsapp_message", chat_id=chat, text=texto)

    def recusa(chat: str, texto: str) -> str:
        return erro(client, ana, "send_whatsapp_message", chat_id=chat, text=texto)

    # O que é do cliente, da própria conversa, da equipe, e números que não são contato de ninguém
    primeira = manda(conversa, f"Seu chamado #{meu} está em andamento")
    manda(conversa, "Escreva para ana@x.com ou responda neste (11) 99999-0000")
    manda(conversa, "Protocolo 2026120214, retorno em 02/12/2026; o #99999 não existe")

    # O que é de outro cliente
    assert recusa(conversa, f"O chamado {deles} da Outra Empresa") == f"{BLOQUEADA} chamado {deles}"
    assert recusa(conversa, "Ligue para (21) 98888-7777") == f"{BLOQUEADA} (21) 98888-7777"
    assert recusa(conversa, "O CNPJ é 11.222.333/0001-81") == f"{BLOQUEADA} 11.222.333/0001-81"
    editar = {"chat_id": conversa, "message_id": primeira["id"], "text": f"Veja o #{deles}"}
    assert erro(client, ana, "edit_whatsapp_message", **editar) == f"{BLOQUEADA} #{deles}"
    assert len(ponte.enviadas) == 3 and ponte.editadas == []
    tentativas = db.scalars(
        select(AuditLog).where(AuditLog.action == "whatsapp.send_blocked").order_by(AuditLog.id)
    )
    assert [(a.after or {})["tickets"] for a in tentativas] == [
        [f"chamado {deles}"],
        [],
        [],
        [f"#{deles}"],
    ]

    # O grupo sem cliente não cita chamado nenhum; o telefone de quem está nele, sim
    assert recusa(grupo, f"Pessoal, o #{meu} foi resolvido") == f"{BLOQUEADA} #{meu}"
    manda(grupo, "João, te ligo no (11) 98888-0000")

    # Só os responsáveis pelo número escolhem o cliente do grupo, no painel
    url = f"/whatsapp/conversa/{grupo}/cliente"
    dados = {"csrf_token": token_csrf(client), "cliente": cenario["cliente"]}
    r = client.post(url, data=dados)
    assert r.status_code == 422
    assert "Só os responsáveis pelo número escolhem o cliente da conversa." in r.text
    pessoa = db.scalar(select(User).where(User.email == "ana@x.com"))
    assert pessoa is not None
    db.add(WhatsAppChannelManager(channel_id=canal.id, user_id=pessoa.id))
    db.commit()
    r = client.post(url, data=dados)
    assert r.status_code == 200 and "Cliente da conversa salvo." in r.text
    vinculo = db.scalar(select(AuditLog).where(AuditLog.action == "whatsapp_chat.client_linked"))
    assert vinculo is not None and vinculo.after == {"client": cenario["cliente"]}
    manda(grupo, f"Pessoal, o #{meu} foi resolvido")
    assert recusa(grupo, f"E o #{deles}?") == f"{BLOQUEADA} #{deles}"
