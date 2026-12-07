"""Tokens de API: a tela /admin/tokens e as rotas /admin/api-tokens, só para quem administra os
usuários. Cada token é uma integração (uma conta sem e-mail, usuário nem senha, com o nome, o
papel e os grupos escolhidos)."""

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


def _token_de(db: Session, nome: str) -> ApiToken:
    """O token da integração (ou da conta, pelo e-mail, nos criados com `criar_token`)."""
    token = db.scalar(
        select(ApiToken)
        .join(ApiToken.user)
        .where((User.display_name == nome) | (User.email == nome))
    )
    assert token is not None
    return token


def _criar(
    client: TestClient, db: Session, permissoes: list[str] | None = None, **dados: Any
) -> tuple[int, str]:
    r = client.post(
        "/admin/tokens",
        data={
            "csrf_token": token_csrf(client),
            "nome": "Hermes",
            "role": "agent",
            "team_ids": [str(grupo(db, "TI").public_id)],
            "permissoes": ["tickets.view"] if permissoes is None else permissoes,
            "dias": "90",
            **dados,
        },
    )
    return r.status_code, r.text


def test_admin_cria_a_integracao_e_o_valor_aparece_uma_vez(client: TestClient, db: Session) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    entrar(client, "adm@x.com")
    assert 'href="/admin/tokens"' in client.get("/chamados").text
    r = client.get("/admin/tokens")
    assert "Nenhum token ativo." in r.text
    assert "claude mcp add --transport http ticketflow http://teste/mcp" in r.text

    permissoes = ["tickets.view", "tickets.create", "chat.view"]
    status, texto = _criar(client, db, permissoes, dias="30")
    assert status == 201
    valor = TOKEN.search(texto)
    assert valor is not None
    assert "Copie o valor agora" in texto
    assert 'data-copia="token-valor"' in texto  # o botão Copiar
    assert "Chamados:</span> ver, criar" in texto and "Chat interno:</span> ver" in texto

    # Na próxima visita, o valor não aparece mais; a integração, sim
    r = client.get("/admin/tokens")
    assert valor.group(1) not in r.text
    assert "Hermes" in r.text and "Colaborador" in r.text and "Nunca usado" in r.text

    # A conta por trás: o nome do token, sem e-mail, usuário nem senha, no grupo escolhido
    token = _token_de(db, "Hermes")
    conta = token.user
    assert conta.is_integration and conta.role.code == "agent"
    assert (conta.email, conta.username, conta.password_hash) == (None, None, None)
    assert [m.team.name for m in conta.memberships] == ["TI"]
    assert token.permissions == permissoes and token.expires_at is not None
    pela_api = outra_sessao(client)
    me = pela_api.get("/api/v1/me", headers={"Authorization": f"Bearer {valor.group(1)}"})
    assert me.status_code == 200 and me.json()["display_name"] == "Hermes"
    log = db.scalar(select(AuditLog).where(AuditLog.action == "api_token.created"))
    assert log is not None and log.after is not None
    assert (log.after["role"], log.after["teams"]) == ("agent", ["TI"])

    # Fora da tela Usuários (e da API dela)
    assert "Hermes" not in client.get("/admin/usuarios").text
    usuarios = client.get("/api/v1/users").json()["items"]
    assert "Hermes" not in [u["display_name"] for u in usuarios]
    assert client.get(f"/api/v1/users/{conta.public_id}").status_code == 404


def test_criar_sem_nome_grupo_ou_permissao_volta_com_o_erro(
    client: TestClient, db: Session
) -> None:
    criar_usuario(db, "adm@x.com", "admin")
    entrar(client, "adm@x.com")
    status, texto = _criar(client, db, nome="   ")
    assert status == 422 and "Dê um nome ao token." in texto
    status, texto = _criar(client, db, team_ids=[])
    assert status == 422 and "Escolha ao menos um grupo para a integração." in texto
    status, texto = _criar(client, db, [])
    assert status == 422 and "Marque ao menos uma permissão." in texto
    # Área de administrador num Colaborador
    status, texto = _criar(client, db, ["users.view"])
    assert status == 422 and "Marque só as áreas que a integração pode usar" in texto
    assert db.scalar(select(ApiToken)) is None
    assert db.scalar(select(User).where(User.is_integration)) is None


def test_criar_sem_validade(client: TestClient, db: Session) -> None:
    criar_usuario(db, "adm@x.com", "admin")
    entrar(client, "adm@x.com")
    assert '<option value="sem">Sem validade</option>' in client.get("/admin/tokens").text
    status, texto = _criar(client, db, dias="sem")
    assert status == 201 and TOKEN.search(texto) is not None
    assert _token_de(db, "Hermes").expires_at is None


def test_areas_de_administrador_so_com_o_papel(client: TestClient, db: Session) -> None:
    criar_usuario(db, "adm@x.com", "admin")
    entrar(client, "adm@x.com")
    html = client.get("/admin/tokens").text
    # Com Colaborador (o padrão), as linhas de administrador ficam escondidas e desligadas
    assert 'data-se-papel="admin" hidden>' in html
    assert 'value="users.view" data-coluna="view" data-se-papel="admin" hidden disabled' in html
    assert 'value="chat.view" data-coluna="view" aria' in html

    status, _ = _criar(client, db, ["users.view", "tickets.view"], nome="Script", role="admin")
    assert status == 201
    conta = _token_de(db, "Script").user
    assert conta.role.code == "admin"
    raw = TOKEN.search(_)
    assert raw is not None
    pela_api = outra_sessao(client)
    pela_api.headers["Authorization"] = f"Bearer {raw.group(1)}"
    assert pela_api.get("/api/v1/users").status_code == 200
    # Não conta como o administrador que o sistema precisa ter
    adm = client.get("/api/v1/me").json()["id"]
    r = client.patch(f"/api/v1/users/{adm}", json={"role": "agent"})
    assert r.status_code == 409


def test_linha_clientes_pelo_papel_ou_pelo_grupo_marcado(client: TestClient, db: Session) -> None:
    criar_usuario(db, "adm@x.com", "admin")
    entrar(client, "adm@x.com")
    grupo(db, "Administradores", manages_clients=True)
    html = client.get("/admin/tokens").text
    # Com Colaborador e nenhum grupo, escondida e desligada; o grupo marcado a mostra na hora
    assert 'value="clients.view" data-coluna="view" data-se-clientes hidden disabled' in html
    marcado = r'name="team_ids" value="[^"]+" data-cadastra-clientes="".*?Administradores'
    assert re.search(marcado, html, re.S)

    # Colaborador fora do grupo marcado: recusa; com o papel Administrador, basta
    status, _ = _criar(client, db, ["clients.view"])
    assert status == 422
    status, _ = _criar(client, db, ["clients.create"], nome="Cadastro", role="admin")
    assert status == 201
    r = client.get(f"/admin/tokens/{_token_de(db, 'Cadastro').public_id}")
    assert 'value="clients.create" data-coluna="create" data-se-clientes checked' in r.text


def test_api_cria(client: TestClient, db: Session) -> None:
    criar_usuario(db, "adm@x.com", "admin")
    entrar(client, "adm@x.com")
    ti = str(grupo(db, "TI").public_id)
    dados = {
        "name": " Script ",
        "days": 365,
        "team_ids": [ti],
        "permissions": ["reports.view", "tickets.view"],
    }
    r = client.post("/api/v1/admin/api-tokens", json=dados)
    assert r.status_code == 201, r.text
    criado = r.json()
    assert criado["name"] == "Script"
    assert criado["permissions"] == ["tickets.view", "reports.view"]  # na ordem da tela
    assert criado["token"].startswith("tf_")
    itens = client.get("/api/v1/admin/api-tokens").json()["items"]
    assert [i["id"] for i in itens] == [criado["id"]]
    assert "token" not in itens[0]
    assert itens[0]["integration"]["role"] == "agent"
    assert [t["name"] for t in itens[0]["integration"]["teams"]] == ["TI"]
    assert client.get(f"/api/v1/admin/api-tokens/{criado['id']}").json()["name"] == "Script"
    inativo = grupo(db, "Antigo")
    inativo.is_active = False
    db.commit()
    invalidos: list[dict[str, Any]] = [
        {"days": 400},
        {"permissions": []},
        {"permissions": ["tickets.fly"]},
        {"permissions": ["reports.edit"]},  # Relatórios só tem ver
        {"permissions": ["settings.view"]},  # Colaborador não alcança
        {"team_ids": []},
        {"team_ids": [str(inativo.public_id)]},
        {"role": "auditor"},
    ]
    for invalido in invalidos:
        dados = {"name": "x", "team_ids": [ti], "permissions": ["tickets.view"], **invalido}
        r = client.post("/api/v1/admin/api-tokens", json=dados)
        assert r.status_code == 422, invalido
    sempre = {"name": "Sempre", "days": None, "team_ids": [ti], "permissions": ["tickets.view"]}
    r = client.post("/api/v1/admin/api-tokens", json=sempre)
    assert r.status_code == 201 and r.json()["expires_at"] is None


def test_admin_ve_as_integracoes(client: TestClient, db: Session) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"TI": "member"})
    criar_usuario(db, "bia@x.com", nome="Bia", grupos={"Infra": "member"})
    criar_token(db, "ana@x.com")
    criar_token(db, "bia@x.com", "read")
    entrar(client, "adm@x.com")

    r = client.get("/admin/tokens")
    assert r.status_code == 200
    assert "TI" in r.text and "Infra" in r.text  # os grupos de cada integração
    assert "Chamados:</span> ver, criar, editar, excluir" in r.text
    assert "Chamados:</span> ver</li>" in r.text and "Relatórios:</span> ver" in r.text
    itens = client.get("/api/v1/admin/api-tokens").json()["items"]
    assert [i["integration"]["teams"][0]["name"] for i in itens] == ["Infra", "TI"]  # pelo nome


def test_admin_muda_grupos_e_permissoes_e_o_valor_continua(client: TestClient, db: Session) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    entrar(client, "adm@x.com")
    infra = str(grupo(db, "Infra").public_id)
    status, texto = _criar(client, db, ["tickets.view", "reports.view"])
    assert status == 201
    valor = TOKEN.search(texto)
    assert valor is not None
    token = _token_de(db, "Hermes")
    url = f"/admin/tokens/{token.public_id}"

    assert f'href="{url}"' in client.get("/admin/tokens").text
    r = client.get(url)
    assert r.status_code == 200
    assert '<option value="agent" selected>Colaborador</option>' in r.text
    assert 'value="tickets.view" data-coluna="view" checked' in r.text
    assert 'value="tickets.edit" data-coluna="edit" aria' in r.text
    # Como na criação: as áreas de administrador ficam escondidas e desligadas com Colaborador
    assert 'name="permissoes" value="chat.view" data-coluna="view" aria' in r.text
    assert 'value="users.view" data-coluna="view" data-se-papel="admin" hidden disabled' in r.text
    # "Todas as áreas" marca a coluna; vem marcada só com a coluna toda (aqui, nenhuma)
    assert 'data-marca-coluna="view" aria' in r.text

    dados = {"csrf_token": token_csrf(client), "team_ids": [infra]}
    r = client.post(url, data=dados)
    assert r.status_code == 422 and "Marque ao menos uma permissão." in r.text
    r = client.post(url, data={"csrf_token": token_csrf(client), "permissoes": ["tickets.view"]})
    assert r.status_code == 422 and "Escolha ao menos um grupo para a integração." in r.text
    r = client.post(url, data={**dados, "permissoes": ["users.view"]})
    assert r.status_code == 422 and "Marque só as áreas" in r.text
    r = client.post(
        url,
        data={**dados, "permissoes": ["tickets.view", "tickets.edit"]},
        follow_redirects=False,
    )
    assert (r.status_code, r.headers["location"]) == (303, "/admin/tokens")
    db.expire_all()
    token = _token_de(db, "Hermes")
    assert token.permissions == ["tickets.view", "tickets.edit"]
    assert [m.team.name for m in token.user.memberships] == ["Infra"]
    todas_de_ver = [f"{a}.view" for a in ("tickets", "reports", "whatsapp", "chat")]
    client.post(url, data={**dados, "permissoes": todas_de_ver})
    assert 'data-marca-coluna="view" checked' in client.get(url).text
    log = db.scalar(
        select(AuditLog).where(AuditLog.action == "api_token.updated").order_by(AuditLog.id)
    )
    assert log is not None and log.before is not None and log.after is not None
    assert log.before["permissions"] == ["tickets.view", "reports.view"]
    assert log.after["permissions"] == ["tickets.view", "tickets.edit"]
    assert (log.before["teams"], log.after["teams"]) == (["TI"], ["Infra"])

    # Pela API; o mesmo valor passa a valer com as permissões novas
    r = client.patch(
        f"/api/v1/admin/api-tokens/{token.public_id}", json={"permissions": ["reports.view"]}
    )
    assert r.status_code == 204
    pela_api = outra_sessao(client)
    pela_api.headers["Authorization"] = f"Bearer {valor.group(1)}"
    assert pela_api.get("/api/v1/tickets").status_code == 403
    assert pela_api.get("/api/v1/reports/options").status_code == 200
    assert client.get("/admin/tokens/nao-existe").status_code == 404


def test_admin_muda_o_papel_da_integracao(client: TestClient, db: Session) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    entrar(client, "adm@x.com")
    ti = str(grupo(db, "TI").public_id)
    status, texto = _criar(client, db, ["tickets.view"])
    assert status == 201
    valor = TOKEN.search(texto)
    assert valor is not None
    url = f"/admin/tokens/{_token_de(db, 'Hermes').public_id}"
    dados = {"csrf_token": token_csrf(client), "team_ids": [ti]}

    # Colaborador para Administrador, com as áreas de administrador
    r = client.post(
        url,
        data={**dados, "role": "admin", "permissoes": ["tickets.view", "users.view"]},
        follow_redirects=False,
    )
    assert r.status_code == 303
    db.expire_all()
    token = _token_de(db, "Hermes")
    assert token.user.role.code == "admin"
    assert token.permissions == ["tickets.view", "users.view"]
    html = client.get(url).text
    assert '<option value="admin" selected>Administrador</option>' in html
    assert 'value="users.view" data-coluna="view" data-se-papel="admin" checked' in html
    pela_api = outra_sessao(client)
    pela_api.headers["Authorization"] = f"Bearer {valor.group(1)}"
    assert pela_api.get("/api/v1/users").status_code == 200
    log = db.scalar(
        select(AuditLog).where(AuditLog.action == "api_token.updated").order_by(AuditLog.id)
    )
    assert log is not None and log.before is not None and log.after is not None
    assert (log.before["role"], log.after["role"]) == ("agent", "admin")

    # De volta a Colaborador: a área de administrador não fica
    r = client.post(url, data={**dados, "role": "agent", "permissoes": ["users.view"]})
    assert r.status_code == 422 and "Marque só as áreas" in r.text
    assert '<option value="agent" selected>Colaborador</option>' in r.text
    r = client.post(url, data={**dados, "role": "agent", "permissoes": ["tickets.view"]})
    db.expire_all()
    assert _token_de(db, "Hermes").user.role.code == "agent"
    assert pela_api.get("/api/v1/users").status_code == 403

    # Pela API, sem `role` o papel continua
    r = client.patch(
        f"/api/v1/admin/api-tokens/{token.public_id}", json={"permissions": ["reports.view"]}
    )
    assert r.status_code == 204
    db.expire_all()
    assert _token_de(db, "Hermes").user.role.code == "agent"


def test_revogar_desativa_a_integracao(client: TestClient, db: Session) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    entrar(client, "adm@x.com")
    status, texto = _criar(client, db)
    valor = TOKEN.search(texto)
    assert status == 201 and valor is not None
    token = _token_de(db, "Hermes")

    r = client.post(
        f"/admin/tokens/{token.public_id}/revogar",
        data={"csrf_token": token_csrf(client)},
        follow_redirects=False,
    )
    assert (r.status_code, r.headers["location"]) == (303, "/admin/tokens")
    assert "Nenhum token ativo." in client.get("/admin/tokens").text
    pela_api = outra_sessao(client)
    r = pela_api.get("/api/v1/me", headers={"Authorization": f"Bearer {valor.group(1)}"})
    assert r.status_code == 401
    db.expire_all()
    assert not _token_de(db, "Hermes").user.is_active
    log = db.scalar(select(AuditLog).where(AuditLog.action == "api_token.revoked"))
    assert log is not None
    adm = db.scalar(select(User.id).where(User.email == "adm@x.com"))
    assert log.actor_user_id == adm
    # De novo: o token já foi revogado
    assert client.delete(f"/api/v1/admin/api-tokens/{token.public_id}").status_code == 404


def test_so_quem_administra_os_usuarios(client: TestClient, db: Session) -> None:
    criar_usuario(db, "ia@x.com", nome="IA")
    criar_token(db, "ia@x.com")
    token = _token_de(db, "ia@x.com")
    criar_usuario(db, "ana@x.com", nome="Ana")
    entrar(client, "ana@x.com")
    assert 'href="/admin/tokens"' not in client.get("/chamados").text
    assert client.get("/admin/tokens").status_code == 403
    assert client.get("/api/v1/admin/api-tokens").status_code == 403
    assert _criar(client, db)[0] == 403
    assert client.get(f"/admin/tokens/{token.public_id}").status_code == 403
    r = client.post(
        f"/admin/tokens/{token.public_id}",
        data={"csrf_token": token_csrf(client), "permissoes": ["users.view"]},
    )
    assert r.status_code == 403
    r = client.post(
        f"/admin/tokens/{token.public_id}/revogar",
        data={"csrf_token": token_csrf(client)},
        follow_redirects=False,
    )
    assert r.status_code == 403
    db.refresh(token)
    assert token.revoked_at is None and "users.view" not in token.permissions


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
    ti = str(grupo(db, "TI").public_id)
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
        dados = {"csrf_token": token_csrf(client), "nome": "IA", "dias": "90", "team_ids": [ti]}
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
    token = _token_de(db, "IA")
    assert (token.whatsapp_channels, token.whatsapp_chats, token.whatsapp_groups) == (
        [suporte.public_id],
        "selected",
        [acme.public_id],
    )

    # Editar: só os grupos, nos dois números (os escolhidos não ficam guardados)
    url = f"/admin/tokens/{token.public_id}"
    assert f'value="{acme.public_id}" checked' in client.get(url).text
    numeros = [str(suporte.public_id), str(vendas.public_id)]
    dados = {"csrf_token": token_csrf(client), "permissoes": ["whatsapp.view"], "team_ids": [ti]}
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
