"""As etiquetas das conversas do WhatsApp (ARCHITECTURE.md 3.15): as do número, que só os
responsáveis criam, editam e apagam; qualquer pessoa que atende o número as põe nas conversas, e
a lista filtra por elas. A etiqueta Grupos é fixa: todo grupo a tem."""

import re
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from chamados.config import Settings
from chamados.modules.audit.models import AuditLog
from chamados.modules.whatsapp.models import WhatsAppChannelManager, WhatsAppChatTag, WhatsAppTag
from chamados.web.whatsapp import bridge_dep
from tests.conftest import criar_usuario, entrar, token_csrf
from tests.telas.test_web_whatsapp import (
    PonteFalsa,
    _avisos,
    _chega,
    _conversa,
    _escuta,
    _lista,
    _msg,
    _numero,
)

JOAO = "5511888880000@s.whatsapp.net"


@pytest.fixture
def ponte(client: TestClient) -> Iterator[PonteFalsa]:
    falsa = PonteFalsa()
    client.app.dependency_overrides[bridge_dep] = lambda: falsa  # type: ignore[attr-defined]
    yield falsa
    client.app.dependency_overrides.pop(bridge_dep)  # type: ignore[attr-defined]


def _etiqueta(db: Session, nome: str) -> WhatsAppTag:
    db.expire_all()
    tag = db.scalar(select(WhatsAppTag).where(WhatsAppTag.name == nome))
    assert tag is not None
    return tag


def test_responsavel_cria_as_etiquetas_e_a_equipe_poe_nas_conversas(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    ana = criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    criar_usuario(db, "bia@x.com", nome="Bia", grupos={"Suporte": "member"})
    canal = _numero(db)
    db.add(WhatsAppChannelManager(channel_id=canal.id, user_id=ana.id))
    db.commit()
    _chega(
        settings,
        _msg(canal, "M1", "Quero um orçamento"),
        _msg(canal, "J1", "Oi", jid=JOAO, sender=JOAO, push_name="João"),
    )
    maria = _conversa(db)
    numero = str(canal.public_id)

    # Sem etiquetas, quem não é responsável não gerencia nem cria.
    entrar(client, "bia@x.com")
    html = client.get("/whatsapp").text
    assert "Filtrar por etiqueta" in html and "Gerenciar etiquetas" not in html
    r = client.post(
        "/whatsapp/etiquetas",
        data={"csrf_token": token_csrf(client), "numero": numero, "nome": "X", "cor": "red"},
    )
    assert r.status_code == 403
    client.post("/api/v1/auth/logout")

    # A responsável cria pelo filtro: o nome não se repete (sem diferença de maiúsculas) e a cor
    # é uma das da lista.
    entrar(client, "ana@x.com")
    html = client.get("/whatsapp").text
    assert "Filtrar por etiqueta" in html and 'id="etiquetas"' in html
    dados = {"csrf_token": token_csrf(client), "numero": numero}
    r = client.post("/whatsapp/etiquetas", data={**dados, "nome": " Orçamento ", "cor": "green"})
    assert (
        r.status_code == 200 and "Etiqueta salva." in r.text and "data-etiquetas-mudaram" in r.text
    )
    r = client.post("/whatsapp/etiquetas", data={**dados, "nome": "orçamento", "cor": "red"})
    assert r.status_code == 422 and "Já existe uma etiqueta com este nome." in r.text
    r = client.post("/whatsapp/etiquetas", data={**dados, "nome": "VIP", "cor": "rosa"})
    assert r.status_code == 422 and "Escolha uma das cores." in r.text
    client.post("/whatsapp/etiquetas", data={**dados, "nome": "Urgente", "cor": "blue"})
    orcamento = _etiqueta(db, "Orçamento")
    # Renomeia e troca a cor (a mesma etiqueta pode manter o próprio nome).
    r = client.post(
        "/whatsapp/etiquetas",
        data={**dados, "id": str(orcamento.public_id), "nome": "Urgente", "cor": "red"},
    )
    assert r.status_code == 422
    client.post(
        "/whatsapp/etiquetas",
        data={**dados, "id": str(orcamento.public_id), "nome": "Orçamento", "cor": "red"},
    )
    assert _etiqueta(db, "Orçamento").color == "red"
    acoes = db.scalars(
        select(AuditLog.action).where(AuditLog.action.like("whatsapp_tag.%")).order_by(AuditLog.id)
    ).all()
    assert acoes == ["whatsapp_tag.created", "whatsapp_tag.created", "whatsapp_tag.updated"]
    client.post("/api/v1/auth/logout")

    # Quem atende o número põe as etiquetas na conversa pelo painel; a lista as mostra.
    entrar(client, "bia@x.com")
    painel = client.get(f"/whatsapp/conversa/{maria.public_id}/dados").text
    assert "Orçamento" in painel and "Gerenciar etiquetas" not in painel
    urgente = _etiqueta(db, "Urgente")
    r = client.post(
        f"/whatsapp/conversa/{maria.public_id}/etiquetas",
        data={
            "csrf_token": token_csrf(client),
            "etiquetas": [str(orcamento.public_id), str(urgente.public_id)],
        },
    )
    assert r.status_code == 200 and r.headers["HX-Trigger"] == "whatsapp-lista"
    assert "Etiquetas da conversa salvas." in r.text
    html = client.get("/whatsapp").text
    linha_maria = html.split("Maria Cliente", 1)[1].split("</li>", 1)[0]
    assert "Orçamento" in linha_maria and "Urgente" in linha_maria
    assert "Orçamento" not in html.split("João", 1)[1].split("</li>", 1)[0]
    # A etiqueta é uma aba a mais: só as conversas com ela. A de outro número, ou inválida, vale
    # como Todas.
    assert _lista(client, filtro=str(orcamento.public_id)) == ["Maria Cliente"]
    assert _lista(client, filtro="00000000-0000-0000-0000-000000000000") == [
        "João",
        "Maria Cliente",
    ]
    # Desmarcar tira.
    client.post(
        f"/whatsapp/conversa/{maria.public_id}/etiquetas",
        data={"csrf_token": token_csrf(client), "etiquetas": [str(urgente.public_id)]},
    )
    assert _lista(client, filtro=str(orcamento.public_id)) == []
    assert _lista(client, filtro=str(urgente.public_id)) == ["Maria Cliente"]
    # Não apaga etiqueta.
    r = client.post(
        f"/whatsapp/etiquetas/{urgente.public_id}/apagar",
        data={"csrf_token": token_csrf(client), "numero": numero},
    )
    assert r.status_code == 403
    client.post("/api/v1/auth/logout")

    # A responsável apaga: a etiqueta sai das conversas.
    entrar(client, "ana@x.com")
    r = client.post(
        f"/whatsapp/etiquetas/{urgente.public_id}/apagar",
        data={"csrf_token": token_csrf(client), "numero": numero},
    )
    assert r.status_code == 200 and "Etiqueta apagada." in r.text
    assert db.scalars(select(WhatsAppChatTag)).all() == []
    assert db.scalar(select(AuditLog).where(AuditLog.action == "whatsapp_tag.deleted"))


def test_etiqueta_na_conversa_e_renomear_avisam_as_telas(
    client: TestClient, db: Session, settings: Settings, database_url: str, ponte: PonteFalsa
) -> None:
    ana = criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    db.add(WhatsAppChannelManager(channel_id=canal.id, user_id=ana.id))
    db.commit()
    _chega(settings, _msg(canal, "M1", "Oi"))
    maria = _conversa(db)
    entrar(client, "ana@x.com")
    dados = {"csrf_token": token_csrf(client), "numero": str(canal.public_id)}
    client.post("/whatsapp/etiquetas", data={**dados, "nome": "VIP", "cor": "violet"})
    vip = _etiqueta(db, "VIP")
    with _escuta(database_url) as escuta:
        # Pôr a etiqueta avisa como a conversa que muda.
        client.post(
            f"/whatsapp/conversa/{maria.public_id}/etiquetas",
            data={"csrf_token": token_csrf(client), "etiquetas": [str(vip.public_id)]},
        )
        assert _avisos(escuta) == [{"canal": canal.id, "conversa": str(maria.public_id)}]
        # Renomear muda todas as conversas do número que a têm ("*").
        client.post(
            "/whatsapp/etiquetas",
            data={
                **dados,
                "id": str(vip.public_id),
                "nome": "Cliente VIP",
                "cor": "violet",
                "conversas": [str(maria.public_id)],
            },
        )
        assert _avisos(escuta) == [{"canal": canal.id, "conversa": "*"}]
    assert "Cliente VIP" in client.get("/whatsapp").text


def test_todo_grupo_tem_a_etiqueta_fixa_grupos(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "bia@x.com", nome="Bia", grupos={"Suporte": "member"})
    canal = _numero(db)
    grupo = "120363000000000000@g.us"
    _chega(
        settings,
        _msg(canal, "M1", "Oi"),
        _msg(canal, "G1", "Oi", jid=grupo, sender=JOAO, push_name="João", chat_name="Equipe"),
    )
    entrar(client, "bia@x.com")
    # No filtro, sem ninguém criar: só os grupos.
    html = client.get("/whatsapp").text
    assert "?filtro=grupos&amp;" in html
    assert _lista(client, filtro="grupos") == ["Equipe"]
    # Na lista e no painel, o grupo mostra a etiqueta; a conversa com o contato, não.
    assert "Grupos" in html.split("Equipe", 1)[1].split("</li>", 1)[0]
    assert "Grupos" not in html.split("Maria Cliente", 1)[1].split("</li>", 1)[0]
    painel = client.get(f"/whatsapp/conversa/{_conversa(db, grupo).public_id}/dados").text
    assert "Grupos" in painel
    assert "Grupos" not in client.get(f"/whatsapp/conversa/{_conversa(db).public_id}/dados").text


def test_criar_ou_editar_a_etiqueta_escolhe_os_contatos_e_os_grupos(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    ana = criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    criar_usuario(db, "bia@x.com", nome="Bia", grupos={"Suporte": "member"})
    canal = _numero(db)
    db.add(WhatsAppChannelManager(channel_id=canal.id, user_id=ana.id))
    db.commit()
    grupo = "120363000000000000@g.us"
    _chega(
        settings,
        _msg(canal, "M1", "Oi"),
        _msg(canal, "J1", "Oi", jid=JOAO, sender=JOAO, push_name="João"),
        _msg(canal, "G1", "Oi", jid=grupo, sender=JOAO, push_name="João", chat_name="Equipe"),
    )
    maria, equipe = _conversa(db), _conversa(db, grupo)
    numero = str(canal.public_id)

    # Só o responsável abre a edição.
    entrar(client, "bia@x.com")
    assert client.get("/whatsapp/etiquetas/editar", params={"numero": numero}).status_code == 403
    client.post("/api/v1/auth/logout")

    entrar(client, "ana@x.com")
    # Criar: o nome, as cores (14) e as conversas do número, contatos e grupos.
    html = client.get("/whatsapp/etiquetas/editar", params={"numero": numero}).text
    assert "Nova etiqueta" in html and html.count('name="cor"') == 14
    assert html.count('name="conversas"') == 3 and "Equipe" in html and "João" in html
    dados = {"csrf_token": token_csrf(client), "numero": numero}
    escolhidas = [str(maria.public_id), str(equipe.public_id)]
    r = client.post(
        "/whatsapp/etiquetas",
        data={**dados, "nome": "Clientes", "cor": "pink", "conversas": escolhidas},
    )
    assert r.status_code == 200 and "Etiqueta salva." in r.text
    clientes = _etiqueta(db, "Clientes")
    assert clientes.color == "pink"
    assert _lista(client, filtro=str(clientes.public_id)) == ["Equipe", "Maria Cliente"]
    # Editar: as marcadas vêm primeiro e marcadas.
    html = client.get(
        "/whatsapp/etiquetas/editar", params={"numero": numero, "id": str(clientes.public_id)}
    ).text
    assert "Editar etiqueta" in html and 'value="Clientes"' in html
    marcadas = re.findall(r'name="conversas" value="([^"]+)" checked', html)
    assert sorted(marcadas) == sorted(escolhidas)
    assert html.index(str(equipe.public_id)) < html.index("João")
    # No erro, continua na edição com o que foi marcado.
    r = client.post(
        "/whatsapp/etiquetas",
        data={
            **dados,
            "id": str(clientes.public_id),
            "nome": " ",
            "cor": "pink",
            "conversas": [str(equipe.public_id)],
        },
    )
    assert r.status_code == 422 and "Editar etiqueta" in r.text
    assert re.findall(r'name="conversas" value="([^"]+)" checked', r.text) == [
        str(equipe.public_id)
    ]
    # Desmarcar tira; a conversa de outro número é ignorada.
    client.post(
        "/whatsapp/etiquetas",
        data={
            **dados,
            "id": str(clientes.public_id),
            "nome": "Clientes",
            "cor": "pink",
            "conversas": [str(equipe.public_id), "00000000-0000-0000-0000-000000000000"],
        },
    )
    assert _lista(client, filtro=str(clientes.public_id)) == ["Equipe"]
    # Só as conversas mudaram: sem auditoria de edição.
    acoes = db.scalars(select(AuditLog.action).where(AuditLog.action.like("whatsapp_tag.%"))).all()
    assert acoes == ["whatsapp_tag.created"]
    # A lista da janela volta (o Voltar).
    html = client.get("/whatsapp/etiquetas", params={"numero": numero}).text
    assert "Clientes" in html and 'name="conversas"' not in html
