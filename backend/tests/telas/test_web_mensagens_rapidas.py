"""Mensagens rápidas (/whatsapp/rapidas): cada pessoa cria, edita e apaga as suas, que aparecem na
janela do menu Anexar (de onde o // do campo de escrever lê as opções), nas abas WhatsApp e
Interno."""

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from chamados.modules.quick_replies.models import QuickReply
from tests.conftest import criar_usuario, entrar, outra_sessao, token_csrf

URL = "/whatsapp/rapidas"


def _rapidas(db: Session) -> list[tuple[str, str]]:
    db.expire_all()
    return [(r.shortcut, r.body) for r in db.scalars(select(QuickReply).order_by(QuickReply.id))]


def test_cada_pessoa_cria_edita_e_apaga_as_suas(client: TestClient, db: Session) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana")
    bia = criar_usuario(db, "bia@x.com", nome="Bia")
    entrar(client, "ana@x.com")
    token = token_csrf(client)

    # O // do começo é opcional e o atalho fica em minúsculas.
    r = client.post(URL, data={"csrf_token": token, "atalho": "//BomDia", "texto": " Bom dia! "})
    assert r.status_code == 200 and "Mensagem rápida salva." in r.text
    assert 'data-atalho="bomdia" data-texto="Bom dia!"' in r.text
    client.post(URL, data={"csrf_token": token, "atalho": "prazo", "texto": "Até amanhã."})
    assert _rapidas(db) == [("bomdia", "Bom dia!"), ("prazo", "Até amanhã.")]

    # Repetido, com espaço ou vazio: o erro aparece na janela, com o que foi digitado.
    r = client.post(URL, data={"csrf_token": token, "atalho": "BOMDIA", "texto": "Oi"})
    assert r.status_code == 422 and "Você já tem uma mensagem rápida com este atalho." in r.text
    assert 'value="BOMDIA"' in r.text
    r = client.post(URL, data={"csrf_token": token, "atalho": "bom dia", "texto": "Oi"})
    assert r.status_code == 422 and "sem espaços" in r.text
    r = client.post(URL, data={"csrf_token": token, "atalho": "oi", "texto": "  "})
    assert r.status_code == 422 and "Escreva a mensagem." in r.text

    # Editar (com o mesmo atalho, ou trocando) e apagar.
    bomdia, prazo = db.scalars(select(QuickReply).order_by(QuickReply.id)).all()
    dados = {
        "csrf_token": token,
        "id": str(bomdia.id),
        "atalho": "bomdia",
        "texto": "Bom dia, tudo bem?",
    }
    assert client.post(URL, data=dados).status_code == 200
    r = client.post(URL, data={**dados, "atalho": "prazo"})
    assert r.status_code == 422
    r = client.post(f"{URL}/{prazo.id}/apagar", data={"csrf_token": token})
    assert r.status_code == 200 and "Mensagem rápida apagada." in r.text
    assert _rapidas(db) == [("bomdia", "Bom dia, tudo bem?")]

    # As de outra pessoa: não aparecem, não editam, não apagam; o mesmo atalho é livre para ela.
    bia_nav = outra_sessao(client)
    entrar(bia_nav, "bia@x.com")
    tb = token_csrf(bia_nav)
    r = bia_nav.post(f"{URL}/{bomdia.id}/apagar", data={"csrf_token": tb})
    assert r.status_code == 404 and "Mensagem rápida não encontrada." in r.text
    r = bia_nav.post(
        URL, data={"csrf_token": tb, "id": str(bomdia.id), "atalho": "x", "texto": "x"}
    )
    assert r.status_code == 404
    r = bia_nav.post(URL, data={"csrf_token": tb, "atalho": "bomdia", "texto": "Olá!"})
    assert r.status_code == 200 and "Bom dia, tudo bem?" not in r.text
    assert len(_rapidas(db)) == 2

    # Na conversa do chat interno, a janela e as opções da pessoa (o menu Anexar abre).
    html = client.get(f"/whatsapp/interno/{bia.public_id}").text
    assert 'data-abre-dialogo="rapidas"' in html and 'id="sugestoes-rapidas"' in html
    assert 'data-atalho="bomdia" data-texto="Bom dia, tudo bem?"' in html and "Olá!" not in html


def test_o_papel_cliente_nao_usa(client: TestClient, db: Session) -> None:
    criar_usuario(db, "cli@x.com", "client", nome="Cliente Externo")
    entrar(client, "cli@x.com")
    r = client.post(
        URL,
        data={"csrf_token": token_csrf(client), "atalho": "a", "texto": "b"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303) and r.headers["location"].startswith("/painel")
    assert _rapidas(db) == []
