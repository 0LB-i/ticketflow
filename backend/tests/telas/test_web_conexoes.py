"""Conexões externas (/admin/conexoes), só para quem administra os usuários: o assistente de IA que
responde no chat interno em nome de uma integração. Criar, testar a conexão (sem guardar),
editar, desligar e apagar; a chave nunca volta à tela nem à auditoria."""

import re
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from chamados.modules.audit.models import AuditLog
from chamados.modules.connections import client as agent_client
from chamados.modules.connections.models import AgentConnection
from chamados.modules.identity.models import User
from chamados.modules.organization.models import Role
from tests.conftest import criar_usuario, entrar, token_csrf

URL = "/admin/conexoes"


def _integracao(db: Session, nome: str = "Hermes") -> User:
    papel = db.scalar(select(Role).where(Role.code == "agent"))
    conta = User(full_name=nome, display_name=nome, role=papel, is_integration=True)
    db.add(conta)
    db.commit()
    return conta


def _assistente(monkeypatch: pytest.MonkeyPatch, status: int) -> list[httpx2.Request]:
    """O servidor de API do assistente, simulado: responde com `status` a qualquer pedido."""
    pedidos: list[httpx2.Request] = []

    def responde(request: httpx2.Request) -> httpx2.Response:
        pedidos.append(request)
        return httpx2.Response(status, json={"object": "list", "data": []})

    def cliente(key: str, seconds: float) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            transport=httpx2.MockTransport(responde), headers={"Authorization": f"Bearer {key}"}
        )

    monkeypatch.setattr(agent_client, "_client", cliente)
    return pedidos


def _conexao(db: Session) -> AgentConnection:
    db.expire_all()
    conexao: AgentConnection | None = db.scalar(select(AgentConnection))
    assert conexao is not None
    return conexao


def test_admin_cria_testa_edita_e_apaga(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    hermes = _integracao(db)
    entrar(client, "adm@x.com")
    html = client.get(URL).text
    assert f'href="{URL}"' in html  # no menu
    assert "Nenhum assistente ainda." in html
    assert f'<option value="{hermes.public_id}">Hermes</option>' in html

    def enviar(url: str = URL, **dados: str) -> Any:
        dados = {"csrf_token": token_csrf(client), **dados}
        return client.post(url, data=dados, follow_redirects=False)

    certo = {"nome": "Hermes", "integracao": str(hermes.public_id), "chave": "segredo"}
    r = enviar(**{**certo, "endereco": "http://127.0.0.1:8642", "chave": ""})
    assert r.status_code == 422 and "Escreva a chave do assistente." in r.text
    assert 'value="http://127.0.0.1:8642"' in r.text  # o que foi escrito volta ao campo
    r = enviar(**{**certo, "endereco": "127.0.0.1:8642"})
    assert r.status_code == 422 and "com http:// ou https://" in r.text
    r = enviar(**{**certo, "endereco": "http://h:8642", "integracao": ""})
    assert r.status_code == 422 and "Escolha a integração" in r.text
    r = enviar(**{**certo, "endereco": "http://h:8642", "nome": " "})
    assert r.status_code == 422 and "Dê um nome à conexão." in r.text

    # Testar confere o que está no formulário, sem guardar
    pedidos = _assistente(monkeypatch, 401)
    r = enviar(endereco="http://127.0.0.1:8642/v1/", chave="errada", acao="testar")
    assert r.status_code == 422 and "O assistente recusou a chave." in r.text
    assert str(pedidos[0].url) == "http://127.0.0.1:8642/v1/models"
    assert pedidos[0].headers["Authorization"] == "Bearer errada"
    _assistente(monkeypatch, 200)
    r = enviar(endereco="http://127.0.0.1:8642", chave="segredo", acao="testar")
    assert r.status_code == 200 and "O assistente respondeu" in r.text
    assert db.scalar(select(AgentConnection)) is None

    # Criar: o endereço sem a barra e sem o /v1; a chave nunca volta à tela
    r = enviar(**{**certo, "endereco": "http://127.0.0.1:8642/v1/"})
    assert (r.status_code, r.headers["location"]) == (303, URL)
    conexao = _conexao(db)
    assert (conexao.name, conexao.url, conexao.key) == (
        "Hermes",
        "http://127.0.0.1:8642",
        "segredo",
    )
    assert conexao.user_id == hermes.id and conexao.is_active
    html = client.get(URL).text
    assert "http://127.0.0.1:8642" in html and "Ligado" in html and "segredo" not in html
    # A integração já tem assistente: sai da escolha do novo
    assert f'<option value="{hermes.public_id}"' not in html
    log = db.scalar(select(AuditLog).where(AuditLog.action == "agent_connection.created"))
    assert log is not None and log.after is not None and "segredo" not in str(log.after)
    assert log.after["integration"] == "Hermes"

    # Editar: a chave em branco continua (no teste também); desligar
    editar = f"{URL}/{conexao.public_id}"
    html = client.get(editar).text
    assert "Há uma chave guardada" in html and "segredo" not in html
    assert f'<option value="{hermes.public_id}" selected>Hermes</option>' in html
    pedidos = _assistente(monkeypatch, 200)
    enviar(editar, **{**certo, "endereco": "http://127.0.0.1:8642/", "chave": "", "acao": "testar"})
    assert pedidos[0].headers["Authorization"] == "Bearer segredo"
    # A guardada nunca vai para um endereço novo: nem no Testar, nem ao salvar
    for acao in ("testar", "salvar"):
        r = enviar(editar, **{**certo, "endereco": "http://outro:8642", "chave": "", "acao": acao})
        assert r.status_code == 422 and "Com o endereço novo, escreva a chave de novo." in r.text
    assert len(pedidos) == 1 and _conexao(db).url == "http://127.0.0.1:8642"
    r = enviar(editar, **{**certo, "endereco": "http://hermes:8642", "chave": "nova"})
    assert r.status_code == 303
    conexao = _conexao(db)
    assert (conexao.url, conexao.key, conexao.is_active) == ("http://hermes:8642", "nova", False)
    r = enviar(
        editar, **{**certo, "nome": "Hermes 2", "endereco": "http://hermes:8642", "chave": ""}
    )
    assert r.status_code == 303 and _conexao(db).key == "nova"  # o mesmo endereço: continua
    assert "Desligado" in client.get(URL).text
    logs = db.scalars(
        select(AuditLog).where(AuditLog.action == "agent_connection.updated").order_by(AuditLog.id)
    ).all()
    assert [log.after["key_changed"] for log in logs if log.after] == [True, False]

    r = enviar(f"{editar}/apagar")
    assert (r.status_code, r.headers["location"]) == (303, URL)
    assert db.scalar(select(AgentConnection)) is None
    assert db.scalar(select(AuditLog).where(AuditLog.action == "agent_connection.deleted"))
    assert client.get(editar).status_code == 404
    assert client.get(f"{URL}/nao-existe").status_code == 404


def test_so_quem_administra_os_usuarios(client: TestClient, db: Session) -> None:
    hermes = _integracao(db)
    conexao = AgentConnection(name="Hermes", url="http://h", key="k", user_id=hermes.id)
    db.add(conexao)
    db.commit()
    criar_usuario(db, "ana@x.com", nome="Ana")
    entrar(client, "ana@x.com")
    assert f'href="{URL}"' not in client.get("/chamados").text
    assert client.get(URL).status_code == 403
    assert client.get(f"{URL}/{conexao.public_id}").status_code == 403
    dados = {"csrf_token": token_csrf(client), "nome": "X", "endereco": "http://x", "chave": "k"}
    assert client.post(URL, data=dados).status_code == 403
    assert client.post(f"{URL}/{conexao.public_id}", data=dados).status_code == 403
    r = client.post(f"{URL}/{conexao.public_id}/apagar", data={"csrf_token": token_csrf(client)})
    assert r.status_code == 403
    db.expire_all()
    assert db.scalar(select(AgentConnection.name)) == "Hermes"


def test_integracoes_tem_um_item_no_menu_e_a_lista_ao_lado(client: TestClient, db: Session) -> None:
    """Os tokens de API, os números do WhatsApp e o assistente ficam numa tela só (Integrações),
    com as opções à esquerda, como em Ferramentas; no menu lateral, um item só, marcado em
    todas."""
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    entrar(client, "adm@x.com")
    menu = client.get("/chamados").text
    assert 'href="/admin/tokens"' in menu and "Integrações" in menu
    assert f'href="{URL}"' not in menu and 'href="/admin/whatsapp"' not in menu
    for tela in ("/admin/tokens", "/admin/whatsapp", URL):
        html = client.get(tela).text
        item = re.search(
            r'<a href="/admin/tokens" class="flex h-10[^\n]*?title="Integrações">', html
        )
        assert item is not None and 'aria-current="page"' in item.group(0)  # o item do menu
        assert "API e MCP" in html and "Conexões externas" in html  # a lista ao lado
        assert 'href="/admin/whatsapp"' in html and f'href="{URL}"' in html
        assert f'<a href="{tela}" data-pre-carrega aria-current="page"' in html
