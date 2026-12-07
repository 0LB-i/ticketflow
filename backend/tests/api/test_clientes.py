"""Cadastro de clientes: pessoa física e jurídica, validações e permissões."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from chamados.modules.audit.models import AuditLog
from chamados.modules.clients.documents import valid_cnpj, valid_cpf
from chamados.modules.clients.models import Client
from chamados.modules.organization.models import Team
from tests.apoio import EMPRESA, PESSOA
from tests.conftest import criar_usuario, entrar, grupo

API = "/api/v1/clients"


@pytest.fixture
def agente(client: TestClient, db: Session) -> None:
    grupo(db, "Administradores", manages_clients=True)
    criar_usuario(db, "ana@x.com", grupos={"Administradores": "member"})
    entrar(client, "ana@x.com")


@pytest.mark.parametrize(
    ("cpf", "valido"), [("52998224725", True), ("52998224724", False), ("11111111111", False)]
)
def test_cpf(cpf: str, valido: bool) -> None:
    assert valid_cpf(cpf) is valido


@pytest.mark.parametrize(
    ("cnpj", "valido"),
    [("11222333000181", True), ("12ABC34501DE35", True), ("12ABC34501DE36", False)],
)
def test_cnpj_numerico_e_alfanumerico(cnpj: str, valido: bool) -> None:
    assert valid_cnpj(cnpj) is valido


def test_cadastra_pessoa_fisica_normalizado(client: TestClient, db: Session, agente: None) -> None:
    r = client.post(API, json={**PESSOA, "trade_name": "não se aplica"})
    assert r.status_code == 201, r.text
    c = r.json()
    assert c["document"] == "52998224725"
    assert c["emails"] == ["joao@exemplo.com", "joao.silva@exemplo.com"]  # sem repetidos
    assert c["phones"] == ["1133334444", "11987654321"]
    assert c["postal_code"] == "01310100" and c["state"] == "SP"
    assert c["trade_name"] is None  # campo de PJ fica vazio na PF
    assert client.get(f"{API}/{c['id']}").json()["birth_date"] == "1985-04-12"

    # A auditoria não guarda os dados pessoais
    log = db.scalars(select(AuditLog).where(AuditLog.target_type == "client")).one()
    assert log.action == "client.created" and log.after is None


def test_cadastra_pessoa_juridica(client: TestClient, agente: None) -> None:
    c = client.post(API, json=EMPRESA).json()
    assert c["document"] == "12ABC34501DE35"
    assert c["state_registration"] == "ISENTO"
    assert c["id_number"] is None and c["birth_date"] is None


@pytest.mark.parametrize(
    ("mudanca", "mensagem"),
    [
        ({"document": "529.982.247-24"}, "CPF inválido."),
        ({"document": "529.982.247-251"}, "CPF inválido."),
        ({"document": "529.982.247-2A"}, "CPF inválido."),
        ({"document": "529.982.247-2"}, "CPF inválido."),
        ({"id_number": "12.345.678-9"}, "RG inválido: só números, até 14."),
        ({"id_number": "12345678X"}, "RG inválido: só números, até 14."),
        ({"id_number": "123456789012345"}, "RG inválido: só números, até 14."),
        ({"kind": "company", "trade_name": "Loja"}, "CNPJ inválido."),
        ({"phones": ["3333-4444"]}, "Telefone inválido: informe o DDD e o número."),
        ({"phones": ["11987654321", "123"]}, "Telefone inválido: informe o DDD e o número."),
        ({"postal_code": "1310-100"}, "CEP inválido: são 8 números."),
        ({"state": "XX"}, "UF inválida."),
        ({"city": "  "}, "Informe a cidade."),
        ({"birth_date": "2999-01-01"}, "A data de nascimento não pode ficar no futuro."),
        ({"contract_type": "monthly"}, "Informe as horas do contrato."),
        ({"contract_type": "annual", "contract_hours": None}, "Informe as horas do contrato."),
    ],
)
def test_validacoes(
    client: TestClient, agente: None, mudanca: dict[str, Any], mensagem: str
) -> None:
    r = client.post(API, json={**PESSOA, **mudanca})
    assert r.status_code == 422
    assert r.json()["detail"] == mensagem


def test_contrato(client: TestClient, agente: None) -> None:
    """Mensal ou anual com as horas; no avulso (ou sem contrato), as horas ficam vazias."""
    c = client.post(API, json={**PESSOA, "contract_type": "monthly", "contract_hours": 20}).json()
    assert (c["contract_type"], c["contract_hours"]) == ("monthly", 20)
    avulso = {**PESSOA, "contract_type": "on_demand", "contract_hours": 20}
    c = client.put(f"{API}/{c['id']}", json=avulso).json()
    assert (c["contract_type"], c["contract_hours"]) == ("on_demand", None)
    c = client.post(API, json=EMPRESA).json()
    assert (c["contract_type"], c["contract_hours"]) == (None, None)
    for horas in (0, 10001):
        dados = {**PESSOA, "contract_type": "annual", "contract_hours": horas}
        assert client.post(API, json=dados).status_code == 422, horas


def test_email_valido(client: TestClient, agente: None) -> None:
    assert client.post(API, json={**PESSOA, "emails": ["joao"]}).status_code == 422


def test_campos_obrigatorios_por_tipo(client: TestClient, agente: None) -> None:
    endereco = {"postal_code": "01310100", "city": "São Paulo", "state": "SP"}
    pf = {"kind": "person", "name": "João da Silva", "document": "52998224725", **endereco}
    pj = {
        "kind": "company",
        "name": "Padaria Pão Quente Ltda",
        "trade_name": "Pão Quente",
        "document": "12ABC34501DE35",
        **endereco,
    }
    for base, obrigatorios in (
        (pf, ("name", "document")),
        (pj, ("name", "trade_name", "document")),
    ):
        for campo in (*obrigatorios, "postal_code", "city", "state"):
            sem = {k: v for k, v in base.items() if k != campo}
            assert client.post(API, json=sem).status_code == 422, (base["kind"], campo)
            branco = {**base, campo: "  "}
            assert client.post(API, json=branco).status_code == 422, (base["kind"], campo)
    r = client.post(API, json={k: v for k, v in pj.items() if k != "document"})
    assert r.json()["detail"] == "Informe o CNPJ."
    # O resto (endereço, contatos, RG, IE...) continua opcional
    for base in (pf, pj):
        r = client.post(API, json=base)
        assert r.status_code == 201, r.text
        assert r.json()["street"] is None and r.json()["emails"] == [] and r.json()["phones"] == []


def test_documento_e_nome_unicos_e_edicao(client: TestClient, db: Session, agente: None) -> None:
    c = client.post(API, json=PESSOA).json()
    outro = {**PESSOA, "name": "Maria Souza", "document": "11144477735"}
    r = client.post(API, json={**outro, "document": "52998224725"})
    assert r.status_code == 409 and r.json()["detail"] == "Já existe um cliente com este CPF/CNPJ."
    for nome in ("João da Silva", "JOAO  DA  SILVA", " joão da silva "):
        r = client.post(API, json={**outro, "name": nome})
        assert r.status_code == 409 and r.json()["detail"] == "Já existe um cliente com este nome."
    maria = client.post(API, json={**outro, "name": "  Maria   Souza "}).json()
    assert maria["name"] == "Maria Souza"
    # Na edição vale o mesmo, e o próprio cadastro não conta
    url = f"{API}/{maria['id']}"
    assert client.put(url, json={**outro, "document": "52998224725"}).status_code == 409
    assert client.put(url, json={**outro, "name": "joão da silva"}).status_code == 409
    assert client.put(url, json={**outro, "city": "Santos"}).status_code == 200

    r = client.put(f"{API}/{c['id']}", json={**PESSOA, "city": "Campinas", "is_active": False})
    assert r.status_code == 200
    assert r.json()["city"] == "Campinas" and r.json()["is_active"] is False
    log = db.scalars(
        select(AuditLog).where(AuditLog.action == "client.updated", AuditLog.target_id == c["id"])
    ).one()
    assert log.after == {"fields": ["city", "is_active"]}

    # Sem mudança, sem auditoria
    client.put(f"{API}/{c['id']}", json={**PESSOA, "city": "Campinas", "is_active": False})
    assert len(db.scalars(select(AuditLog).where(AuditLog.action == "client.updated")).all()) == 2


def test_busca_e_inativos(client: TestClient, agente: None) -> None:
    pessoa = client.post(API, json=PESSOA).json()
    client.post(API, json=EMPRESA)
    assert client.get(API).json()["total"] == 2
    assert [c["name"] for c in client.get(API, params={"q": "joao"}).json()["items"]] == [
        "João da Silva"
    ]
    assert client.get(API, params={"q": "pão quente"}).json()["total"] == 1
    assert client.get(API, params={"q": "529.982"}).json()["total"] == 1
    assert client.get(API, params={"q": "12.abc"}).json()["total"] == 1
    assert client.get(API, params={"q": "joao.silva@"}).json()["total"] == 1
    # % e _ são procurados como texto, não como curingas
    for curinga in ("%", "_", "jo_o", "\\"):
        assert client.get(API, params={"q": curinga}).json()["total"] == 0, curinga
        assert client.get(f"{API}/options", params={"q": curinga}).json()["items"] == [], curinga
    assert [c["kind"] for c in client.get(API, params={"kind": "company"}).json()["items"]] == [
        "company"
    ]
    assert client.get(API, params={"state": "sp"}).json()["total"] == 2
    assert client.get(API, params={"state": "RJ"}).json()["total"] == 0

    client.put(f"{API}/{pessoa['id']}", json={**PESSOA, "is_active": False})
    assert client.get(API).json()["total"] == 1
    assert client.get(API, params={"inactive": True}).json()["total"] == 2


def test_fora_do_grupo_so_escolhe_pelo_nome(client: TestClient, db: Session) -> None:
    grupo(db, "Administradores", manages_clients=True)
    criar_usuario(db, "adm@x.com", grupos={"Administradores": "member"})
    entrar(client, "adm@x.com")
    pessoa = client.post(API, json=PESSOA).json()
    empresa = client.post(API, json=EMPRESA).json()
    client.put(f"{API}/{empresa['id']}", json={**EMPRESA, "is_active": False})

    criar_usuario(db, "auditor@x.com", "auditor")
    entrar(client, "auditor@x.com")
    assert client.get(API).status_code == 403
    assert client.get(f"{API}/{pessoa['id']}").status_code == 403
    assert client.post(API, json=PESSOA).status_code == 403
    # O seletor do chamado: só os ativos, só o id e o nome, busca pelo nome (sem acento)
    r = client.get(f"{API}/options", params={"q": pessoa["label"][:4].upper()})
    assert r.status_code == 200
    assert r.json() == {"items": [{"id": pessoa["id"], "label": pessoa["label"]}]}
    assert client.get(f"{API}/options").json()["items"] == r.json()["items"]
    assert client.get(f"{API}/options", params={"q": PESSOA["document"]}).json()["items"] == []


@pytest.mark.parametrize(
    ("papel", "grupos", "pode"),
    [
        ("agent", {"SUPORTE": "supervisor"}, False),
        ("admin", {}, True),  # o papel Administrador basta
        ("agent", {"Administradores": "member"}, True),
        ("auditor", {"Administradores": "member"}, True),
    ],
)
def test_o_papel_admin_ou_o_grupo_marcado_gerencia(
    client: TestClient, db: Session, papel: str, grupos: dict[str, str], pode: bool
) -> None:
    grupo(db, "Administradores", manages_clients=True)
    criar_usuario(db, "bia@x.com", papel, grupos=grupos)
    entrar(client, "bia@x.com")
    assert (client.get(API).status_code == 200) is pode
    permissoes = client.get("/api/v1/me").json()["permissions"]
    assert ("client.view" in permissoes) is pode and ("client.manage" in permissoes) is pode
    assert (client.post(API, json=PESSOA).status_code == 201) is pode


def test_grupo_marcado_inativo_nao_vale(client: TestClient, db: Session) -> None:
    grupo(db, "Administradores", manages_clients=True)
    criar_usuario(db, "bia@x.com", grupos={"Administradores": "member"})
    db.execute(update(Team).values(is_active=False))
    db.commit()
    entrar(client, "bia@x.com")
    assert client.post(API, json=PESSOA).status_code == 403


def test_renomear_o_grupo_marcado_mantem_o_acesso(client: TestClient, db: Session) -> None:
    marcado = grupo(db, "Administradores", manages_clients=True)
    criar_usuario(db, "bia@x.com", grupos={"Administradores": "member"})
    criar_usuario(db, "chefe@x.com", "admin")
    entrar(client, "chefe@x.com")
    r = client.patch(f"/api/v1/teams/{marcado.public_id}", json={"name": "Diretoria"})
    assert r.status_code == 200, r.text
    entrar(client, "bia@x.com")
    assert client.get(API).status_code == 200
    assert client.post(API, json=PESSOA).status_code == 201


def test_grupo_chamado_administradores_sem_a_marca_nao_vale(
    client: TestClient, db: Session
) -> None:
    grupo(db, "Administradores")
    criar_usuario(db, "bia@x.com", grupos={"Administradores": "member"})
    entrar(client, "bia@x.com")
    assert client.get(API).status_code == 403
    assert "client.view" not in client.get("/api/v1/me").json()["permissions"]


def test_a_propria_empresa_e_um_cliente(client: TestClient, db: Session) -> None:
    """A empresa de Administração › Empresa é um cliente: aparece nas opções (os chamados
    internos), mas fica fora da lista e do cadastro de clientes. Já cadastrada como cliente (o
    mesmo CNPJ), esse cadastro vira o dela, sem o contrato. Nome e CNPJ não repetem."""
    grupo(db, "Administradores", manages_clients=True)
    criar_usuario(db, "adm@x.com", "admin", grupos={"Administradores": "member"})
    entrar(client, "adm@x.com")
    empresa = "/api/v1/admin/settings/company"
    cnpj = "11.222.333/0001-81"
    contrato = {"contract_type": "monthly", "contract_hours": 10}
    ja_cliente = client.post(API, json={**EMPRESA, "document": cnpj, **contrato}).json()
    r = client.put(empresa, json={"name": "TI Ltda", "document": cnpj, "phone": "1144445555"})
    assert r.status_code == 200, r.text
    propria = db.scalars(select(Client).where(Client.is_own)).one()
    assert str(propria.public_id) == ja_cliente["id"]
    assert (propria.name, propria.contract_type) == ("TI Ltda", None)
    # O que a tela Empresa deixou vazio continua; o telefone dela vem antes dos que já havia.
    assert propria.city == "São Paulo" and propria.phones == ["1144445555", "1133334444"]
    r = client.put(empresa, json={"name": "TI Ltda", "document": cnpj})
    db.expire_all()
    depois = db.scalars(select(Client).where(Client.is_own)).one()
    assert (depois.city, depois.phones) == (None, [])  # depois, vale o que a tela mostra
    assert client.get(API).json()["items"] == []
    assert client.get(f"{API}/{ja_cliente['id']}").status_code == 404
    assert client.put(f"{API}/{ja_cliente['id']}", json=EMPRESA).status_code == 404
    opcoes = client.get(f"{API}/options").json()["items"]
    assert opcoes == [{"id": ja_cliente["id"], "label": "TI Ltda"}]

    r = client.post(API, json={**EMPRESA, "name": "TI LTDA"})
    assert r.status_code == 409 and r.json()["detail"] == "Já existe um cliente com este nome."
    outro = client.post(API, json=EMPRESA).json()
    r = client.put(empresa, json={"name": "TI Ltda", "document": EMPRESA["document"]})
    assert r.json()["detail"] == "Já existe um cliente com este CPF/CNPJ."
    r = client.put(empresa, json={"name": outro["name"], "document": cnpj})
    assert r.json()["detail"] == "Já existe um cliente com este nome."
