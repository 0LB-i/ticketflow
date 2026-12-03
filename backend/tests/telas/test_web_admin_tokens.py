"""Tokens de API: a tela /admin/tokens e as rotas /admin/api-tokens, para o Agente de IA (os
próprios) e o Administrador (os de todos)."""

import re
from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from chamados.modules.audit.models import AuditLog
from chamados.modules.identity.models import ApiToken, User
from chamados.modules.whatsapp.models import WhatsAppChannel, WhatsAppChat
from tests.apoio import com_token, criar_token
from tests.conftest import criar_usuario, entrar, grupo, outra_sessao, token_csrf

TOKEN = re.compile(r'id="token-valor"[^>]*value="(tf_[^"]+)"')


def _token_de(db: Session, email: str) -> ApiToken:
    token = db.scalar(select(ApiToken).join(ApiToken.user).where(User.email == email))
    assert token is not None
    return token


def _criar(
    client: TestClient, permissoes: list[str] | None = None, **dados: str
) -> tuple[int, str]:
    r = client.post(
        "/admin/tokens",
        data={
            "csrf_token": token_csrf(client),
            "permissoes": ["tickets.view"] if permissoes is None else permissoes,
            "dias": "90",
            **dados,
        },
    )
    return r.status_code, r.text


def test_admin_cria_no_proprio_nome_e_o_valor_aparece_uma_vez(
    client: TestClient, db: Session
) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    entrar(client, "adm@x.com")
    html = client.get("/chamados").text
    assert 'href="/admin/tokens"' in html and "/meus-tokens" not in html
    r = client.get("/admin/tokens")
    assert "Nenhum token ativo." in r.text
    assert "claude mcp add --transport http ticketflow http://teste/mcp" in r.text

    assert 'name="permissoes" value="users.delete"' in r.text  # a tabela de permissões
    permissoes = ["tickets.view", "tickets.create", "users.view"]
    status, texto = _criar(client, permissoes, nome="Claude Code", dias="30")
    assert status == 201
    valor = TOKEN.search(texto)
    assert valor is not None
    assert "Copie o valor agora" in texto
    assert 'data-copia="token-valor"' in texto  # o botão Copiar
    assert "Chamados:</span> ver, criar" in texto and "Usuários:</span> ver" in texto

    # Na próxima visita, o valor não aparece mais; o token, sim
    r = client.get("/admin/tokens")
    assert valor.group(1) not in r.text
    assert "Claude Code" in r.text and "Nunca usado" in r.text and "adm@x.com" in r.text

    pela_api = outra_sessao(client)
    me = pela_api.get("/api/v1/me", headers={"Authorization": f"Bearer {valor.group(1)}"})
    assert me.status_code == 200 and me.json()["email"] == "adm@x.com"
    token = _token_de(db, "adm@x.com")
    assert token.permissions == permissoes and token.expires_at is not None
    log = db.scalar(select(AuditLog).where(AuditLog.action == "api_token.created"))
    assert log is not None and log.actor_user_id == token.user_id


def test_criar_sem_nome_volta_com_o_erro(client: TestClient, db: Session) -> None:
    criar_usuario(db, "adm@x.com", "admin")
    entrar(client, "adm@x.com")
    status, texto = _criar(client, nome="   ")
    assert status == 422
    assert "Dê um nome ao token." in texto
    status, texto = _criar(client, [], nome="Sem nada")
    assert status == 422
    assert "Marque ao menos uma permissão." in texto
    assert db.scalar(select(ApiToken)) is None


def test_criar_sem_validade(client: TestClient, db: Session) -> None:
    criar_usuario(db, "adm@x.com", "admin")
    entrar(client, "adm@x.com")
    assert '<option value="sem">Sem validade</option>' in client.get("/admin/tokens").text
    status, texto = _criar(client, nome="Integração", dias="sem")
    assert status == 201 and TOKEN.search(texto) is not None
    token = _token_de(db, "adm@x.com")
    assert token.expires_at is None


def test_api_cria(client: TestClient, db: Session) -> None:
    criar_usuario(db, "adm@x.com", "admin")
    entrar(client, "adm@x.com")
    dados = {"name": " Script ", "days": 365, "permissions": ["reports.view", "tickets.view"]}
    r = client.post("/api/v1/admin/api-tokens", json=dados)
    assert r.status_code == 201, r.text
    criado = r.json()
    assert criado["name"] == "Script"
    assert criado["permissions"] == ["tickets.view", "reports.view"]  # na ordem da tela
    assert criado["token"].startswith("tf_")
    itens = client.get("/api/v1/admin/api-tokens").json()["items"]
    assert [i["id"] for i in itens] == [criado["id"]]
    assert "token" not in itens[0]
    invalidos: list[dict[str, Any]] = [
        {"days": 400},
        {"permissions": []},
        {"permissions": ["tickets.fly"]},
        {"permissions": ["reports.edit"]},  # Relatórios só tem ver
    ]
    for invalido in invalidos:
        dados = {"name": "x", "permissions": ["tickets.view"], **invalido}
        r = client.post("/api/v1/admin/api-tokens", json=dados)
        assert r.status_code == 422, invalido
    sempre = {"name": "Sempre", "days": None, "permissions": ["tickets.view"]}
    r = client.post("/api/v1/admin/api-tokens", json=sempre)
    assert r.status_code == 201 and r.json()["expires_at"] is None
    # As rotas da própria pessoa não existem mais
    assert client.get("/api/v1/me/tokens").status_code == 404


def test_admin_ve_os_tokens_de_todos_e_filtra(client: TestClient, db: Session) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    criar_usuario(db, "ana@x.com", nome="Ana")
    criar_usuario(db, "bia@x.com", nome="Bia", ativo=False)
    criar_token(db, "ana@x.com")
    criar_token(db, "bia@x.com", "read")
    entrar(client, "adm@x.com")

    r = client.get("/admin/tokens")
    assert r.status_code == 200
    assert 'href="/admin/tokens"' in r.text  # no menu da administração
    assert "ana@x.com" in r.text and "bia@x.com" in r.text
    assert "Chamados:</span> ver, criar, editar, excluir" in r.text
    assert "Chamados:</span> ver</li>" in r.text and "Relatórios:</span> ver" in r.text

    ana = str(_token_de(db, "ana@x.com").user.public_id)
    r = client.get(f"/admin/tokens?pessoa={ana}")
    assert "ana@x.com" in r.text and "bia@x.com" not in r.text
    # Um filtro inválido mostra todos
    assert "bia@x.com" in client.get("/admin/tokens?pessoa=x").text

    itens = client.get("/api/v1/admin/api-tokens").json()["items"]
    assert [(i["user"]["display_name"], i["user"]["is_active"]) for i in itens] == [
        ("Ana", True),
        ("Bia", False),
    ]


def test_admin_muda_as_permissoes_e_o_valor_continua(client: TestClient, db: Session) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    criar_usuario(db, "ana@x.com", nome="Ana")
    raw = criar_token(db, "ana@x.com", "read")
    token = _token_de(db, "ana@x.com")
    entrar(client, "adm@x.com")

    assert f'href="/admin/tokens/{token.public_id}"' in client.get("/admin/tokens").text
    r = client.get(f"/admin/tokens/{token.public_id}")
    assert r.status_code == 200
    assert "Ana" in r.text
    assert 'value="tickets.view" data-coluna="view" checked' in r.text
    assert 'value="tickets.edit" data-coluna="edit" aria' in r.text
    # "Todas as áreas" marca a coluna; vem marcada só com a coluna toda (aqui, nenhuma)
    assert 'data-marca-coluna="view" aria' in r.text

    url = f"/admin/tokens/{token.public_id}"
    r = client.post(url, data={"csrf_token": token_csrf(client)})
    assert r.status_code == 422 and "Marque ao menos uma permissão." in r.text
    r = client.post(
        url,
        data={"csrf_token": token_csrf(client), "permissoes": ["tickets.view", "tickets.edit"]},
        follow_redirects=False,
    )
    assert (r.status_code, r.headers["location"]) == (303, "/admin/tokens")
    db.refresh(token)
    assert token.permissions == ["tickets.view", "tickets.edit"]
    areas_de_ver = ("tickets", "clients", "users", "reports", "settings", "whatsapp", "chat")
    todas_de_ver = [f"{a}.view" for a in areas_de_ver]
    client.post(
        url, data={"csrf_token": token_csrf(client), "permissoes": [*todas_de_ver, "audit.view"]}
    )
    assert 'data-marca-coluna="view" checked' in client.get(url).text
    client.post(
        url, data={"csrf_token": token_csrf(client), "permissoes": ["tickets.view", "tickets.edit"]}
    )
    log = db.scalar(select(AuditLog).where(AuditLog.action == "api_token.updated"))
    assert log is not None and log.before is not None and log.after is not None
    assert log.before["permissions"] == ["tickets.view", "reports.view"]
    assert log.after["permissions"] == ["tickets.view", "tickets.edit"]

    # Pela API; o mesmo valor passa a valer com as permissões novas
    r = client.patch(
        f"/api/v1/admin/api-tokens/{token.public_id}", json={"permissions": ["reports.view"]}
    )
    assert r.status_code == 204
    pela_api = outra_sessao(client)
    pela_api.headers["Authorization"] = f"Bearer {raw}"
    assert pela_api.get("/api/v1/tickets").status_code == 403
    assert pela_api.get("/api/v1/reports/options").status_code == 200
    assert client.get("/admin/tokens/nao-existe").status_code == 404


def test_admin_revoga_o_token_de_outra_pessoa(client: TestClient, db: Session) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    criar_usuario(db, "ana@x.com", nome="Ana")
    raw = criar_token(db, "ana@x.com")
    token = _token_de(db, "ana@x.com")
    entrar(client, "adm@x.com")

    volta = f"/admin/tokens?pessoa={token.user.public_id}"
    r = client.post(
        f"/admin/tokens/{token.public_id}/revogar",
        data={"csrf_token": token_csrf(client), "volta": volta},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == volta
    assert "Nenhum token ativo." in client.get("/admin/tokens").text
    pela_api = outra_sessao(client)
    assert pela_api.get("/api/v1/me", headers={"Authorization": f"Bearer {raw}"}).status_code == 401
    log = db.scalar(select(AuditLog).where(AuditLog.action == "api_token.revoked"))
    assert log is not None
    adm = db.scalar(select(User.id).where(User.email == "adm@x.com"))
    assert log.actor_user_id == adm
    # De novo: o token já foi revogado
    assert client.delete(f"/api/v1/admin/api-tokens/{token.public_id}").status_code == 404


def test_agente_comum_nao_tem_token(client: TestClient, db: Session) -> None:
    criar_usuario(db, "ia@x.com", nome="IA")
    criar_token(db, "ia@x.com")
    token = _token_de(db, "ia@x.com")
    criar_usuario(db, "ana@x.com", nome="Ana")
    entrar(client, "ana@x.com")
    assert 'href="/admin/tokens"' not in client.get("/chamados").text
    assert client.get("/admin/tokens").status_code == 403
    assert client.get("/api/v1/admin/api-tokens").status_code == 403
    assert _criar(client, nome="Meu")[0] == 403
    dados = {"name": "Meu", "permissions": ["tickets.view"]}
    assert client.post("/api/v1/admin/api-tokens", json=dados).status_code == 403
    assert client.get(f"/admin/tokens/{token.public_id}").status_code == 403
    r = client.post(
        f"/admin/tokens/{token.public_id}",
        data={"csrf_token": token_csrf(client), "permissoes": ["users.view"]},
    )
    assert r.status_code == 403
    db.refresh(token)
    assert "users.view" not in token.permissions
    r = client.post(
        f"/admin/tokens/{token.public_id}/revogar",
        data={"csrf_token": token_csrf(client)},
        follow_redirects=False,
    )
    assert r.status_code == 403
    db.refresh(token)
    assert token.revoked_at is None


def test_agente_de_ia_cuida_so_dos_proprios_tokens(client: TestClient, db: Session) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    criar_token(db, "adm@x.com")
    do_admin = _token_de(db, "adm@x.com")
    criar_usuario(db, "ia@x.com", "ai_agent", nome="IA", grupos={"TI": "member"})
    entrar(client, "ia@x.com")

    r = client.get("/chamados")
    assert 'href="/admin/tokens"' in r.text  # no menu
    assert 'href="/admin/usuarios"' not in r.text
    # Na tabela, só as áreas que ele pode usar (o token não passa do dono)
    r = client.get("/admin/tokens")
    for permissao in ("tickets.delete", "reports.view", "whatsapp.view", "chat.view"):
        assert f'name="permissoes" value="{permissao}"' in r.text, permissao
    for permissao in ("users.view", "teams.create", "catalog.edit", "settings.view", "audit.view"):
        assert f'name="permissoes" value="{permissao}"' not in r.text, permissao
    assert 'name="permissoes" value="clients.view"' not in r.text
    status, html = _criar(client, nome="Hermes")
    assert status == 201
    assert TOKEN.search(html)
    meu = _token_de(db, "ia@x.com")
    assert meu.user.email == "ia@x.com"

    # Só os próprios, sem o filtro por pessoa
    r = client.get("/admin/tokens")
    assert "Hermes" in r.text and "adm@x.com" not in r.text
    assert 'name="pessoa"' not in r.text
    itens = client.get("/api/v1/admin/api-tokens").json()["items"]
    assert [i["name"] for i in itens] == ["Hermes"]

    # Ajusta e revoga o próprio
    r = client.post(
        f"/admin/tokens/{meu.public_id}",
        data={"csrf_token": token_csrf(client), "permissoes": ["tickets.view", "chat.view"]},
        follow_redirects=False,
    )
    assert r.status_code == 303
    db.refresh(meu)
    assert meu.permissions == ["tickets.view", "chat.view"]

    # O admin, ao editar o token dele, vê as áreas do dono (a IA), não as próprias
    admin = outra_sessao(client)
    entrar(admin, "adm@x.com")
    r = admin.get(f"/admin/tokens/{meu.public_id}")
    assert 'name="permissoes" value="chat.view"' in r.text
    assert 'name="permissoes" value="users.view"' not in r.text
    assert 'name="permissoes" value="users.view"' in admin.get("/admin/tokens").text

    # O do admin não existe para ele
    assert client.get(f"/admin/tokens/{do_admin.public_id}").status_code == 404
    dados = {"permissions": ["users.view"]}
    r = client.patch(f"/api/v1/admin/api-tokens/{do_admin.public_id}", json=dados)
    assert r.status_code == 404
    assert client.delete(f"/api/v1/admin/api-tokens/{do_admin.public_id}").status_code == 404
    db.refresh(do_admin)
    assert do_admin.revoked_at is None

    r = client.post(
        f"/admin/tokens/{meu.public_id}/revogar",
        data={"csrf_token": token_csrf(client)},
        follow_redirects=False,
    )
    assert r.status_code == 303
    db.refresh(meu)
    assert meu.revoked_at is not None


def test_token_de_admin_nao_administra_tokens(client: TestClient, db: Session) -> None:
    criar_usuario(db, "adm@x.com", "admin")
    com_token(client, criar_token(db, "adm@x.com"))
    r = client.get("/api/v1/admin/api-tokens")
    assert r.status_code == 403
    assert r.json()["detail"] == "Este token de API não tem permissão para esta ação."
    r = client.post(
        "/api/v1/admin/api-tokens", json={"name": "Outro", "permissions": ["users.view"]}
    )
    assert r.status_code == 403


def test_alcance_no_whatsapp_ao_criar_e_ao_editar(client: TestClient, db: Session) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    entrar(client, "adm@x.com")
    suporte = WhatsAppChannel(name="Suporte", team_id=grupo(db, "Suporte").id)
    vendas = WhatsAppChannel(name="Vendas", team_id=grupo(db, "Vendas").id)
    db.add_all([suporte, vendas])
    db.commit()
    agora = datetime.now(UTC)
    acme = WhatsAppChat(
        channel_id=suporte.id,
        jid="120363000000000000@g.us",
        is_group=True,
        name="Clientes ACME",
        last_message_at=agora,
    )
    time_de_vendas = WhatsAppChat(
        channel_id=vendas.id,
        jid="120363000000000001@g.us",
        is_group=True,
        name="Time de vendas",
        last_message_at=agora,
    )
    db.add_all([acme, time_de_vendas])
    db.commit()

    html = client.get("/admin/tokens").text
    assert f'name="whatsapp_numeros" value="{suporte.public_id}"' in html
    assert "Clientes ACME" in html and "data-filtra-lista" in html

    def criar(**alcance: Any) -> tuple[int, str]:
        dados = {"csrf_token": token_csrf(client), "nome": "IA", "dias": "90"}
        r = client.post("/admin/tokens", data={**dados, "permissoes": ["whatsapp.view"], **alcance})
        return r.status_code, r.text

    so_suporte = {"whatsapp_numeros": [str(suporte.public_id)], "whatsapp_conversas": "selected"}
    status, texto = criar(**so_suporte, whatsapp_grupos=[str(time_de_vendas.public_id)])
    assert status == 422 and "O grupo escolhido não é de um dos números do token." in texto
    status, texto = criar(**so_suporte)
    assert status == 422 and "Escolha ao menos um grupo do WhatsApp." in texto
    status, texto = criar(**so_suporte, whatsapp_grupos=[str(acme.public_id)])
    assert status == 201
    assert "WhatsApp:</span> Suporte · grupos escolhidos (1)" in texto
    token = _token_de(db, "adm@x.com")
    assert (token.whatsapp_channels, token.whatsapp_chats, token.whatsapp_groups) == (
        [suporte.public_id],
        "selected",
        [acme.public_id],
    )

    # Editar: só os grupos, nos dois números (os escolhidos não ficam guardados)
    url = f"/admin/tokens/{token.public_id}"
    assert f'value="{acme.public_id}" checked' in client.get(url).text
    numeros = [str(suporte.public_id), str(vendas.public_id)]
    dados = {"csrf_token": token_csrf(client), "permissoes": ["whatsapp.view"]}
    r = client.post(
        url,
        data={**dados, "whatsapp_numeros": numeros, "whatsapp_conversas": "selected"},
    )
    assert r.status_code == 422 and "Escolha ao menos um grupo do WhatsApp." in r.text
    r = client.post(
        url,
        data={
            **dados,
            "whatsapp_numeros": numeros,
            "whatsapp_conversas": "groups",
            "whatsapp_grupos": [str(acme.public_id)],
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    db.refresh(token)
    assert set(token.whatsapp_channels) == {suporte.public_id, vendas.public_id}
    assert (token.whatsapp_chats, token.whatsapp_groups) == ("groups", [])
    log = db.scalar(
        select(AuditLog)
        .where(AuditLog.action == "api_token.updated")
        .order_by(AuditLog.id.desc())
        .limit(1)
    )
    assert log is not None and log.before is not None and log.after is not None
    assert log.before["whatsapp"]["chats"] == "selected"
    assert log.after["whatsapp"]["chats"] == "groups"
    [item] = client.get("/api/v1/admin/api-tokens").json()["items"]
    assert item["whatsapp"]["chats"] == "groups"
