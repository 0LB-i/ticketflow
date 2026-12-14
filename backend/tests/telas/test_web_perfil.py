"""Meu perfil (/perfil): nome de exibição, cargo, telefone, a foto, a aparência do chat e a troca
da senha."""

import io
import re
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from chamados.modules.identity.models import User
from tests.api.test_papel_cliente import usuario_cliente
from tests.conftest import SENHA, criar_cliente, criar_usuario, entrar, outra_sessao, token_csrf

URL = "/perfil"


def _form(client: TestClient, **dados: Any) -> dict[str, Any]:
    return {"csrf_token": token_csrf(client), **dados}


def _aviso(html: str) -> str:
    achado = re.search(r'data-aviso="\w+".*?<p class="font-semibold">(.*?)</p>', html, re.S)
    return achado.group(1) if achado else ""


def _usuario(db: Session) -> User:
    db.expire_all()
    user = db.scalar(select(User).where(User.email == "ana@exemplo.com"))
    assert user is not None
    return user


def _imagem(formato: str, tamanho: tuple[int, int] = (600, 400)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", tamanho, "red").save(out, formato)
    return out.getvalue()


def test_menu_leva_ao_perfil(client: TestClient, db: Session) -> None:
    criar_usuario(db, grupos={"TI": "supervisor"})
    entrar(client)
    html = client.get("/chamados").text
    assert 'href="/perfil" role="menuitem"' in html
    html = client.get(URL).text
    assert "Meu perfil" in html and "Ana Souza" in html and "ana@exemplo.com" in html
    assert "TI" in html and "(supervisor)" in html and "Colaborador" in html


def test_salvar_os_dados(client: TestClient, db: Session) -> None:
    """Os erros aparecem todos de uma vez, com o que foi digitado; salvar grava o telefone só
    com os dígitos e o nome novo aparece no menu."""
    criar_usuario(db)
    entrar(client)
    r = client.post(URL, data=_form(client, display_name=" ", job_title="Analista", phone="123"))
    assert r.status_code == 422
    assert "Campo obrigatório." in r.text and "Informe o DDD e o número." in r.text
    assert 'value="Analista"' in r.text
    assert _usuario(db).job_title is None
    dados = {"display_name": " Aninha ", "job_title": "Analista de suporte"}
    dados["phone"] = "(11) 98765-4321"
    r = client.post(URL, data=_form(client, **dados), follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == URL
    r = client.get(URL)
    assert _aviso(r.text) == "Alterações salvas"
    assert 'value="(11) 98765-4321"' in r.text and "Aninha" in client.get("/chamados").text
    user = _usuario(db)
    assert (user.display_name, user.job_title, user.phone) == (
        "Aninha", "Analista de suporte", "11987654321"
    )  # fmt: skip
    client.post(URL, data=_form(client, display_name="Ana", job_title="", phone=""))
    user = _usuario(db)
    assert (user.display_name, user.job_title, user.phone) == ("Ana", None, None)


def test_patch_me_muda_so_o_que_vem(client: TestClient, db: Session) -> None:
    criar_usuario(db)
    entrar(client)
    client.patch("/api/v1/me", json={"locale": "en"})
    r = client.patch("/api/v1/me", json={"phone": "+55 (21) 3333-4444", "job_title": "Gerente"})
    assert r.status_code == 200
    assert (r.json()["locale"], r.json()["phone"], r.json()["job_title"]) == (
        "en", "2133334444", "Gerente"
    )  # fmt: skip
    assert client.patch("/api/v1/me", json={"phone": "123"}).status_code == 422
    assert client.patch("/api/v1/me", json={"display_name": None}).status_code == 422
    assert client.patch("/api/v1/me", json={"display_name": "A"}).status_code == 422


def test_foto(client: TestClient, db: Session) -> None:
    """A foto vira um WebP 256×256; o menu mostra a imagem no lugar da inicial."""
    criar_usuario(db)
    entrar(client)
    arquivo = {"foto": ("eu.jpg", _imagem("JPEG"), "image/jpeg")}
    r = client.post(f"{URL}/foto", data=_form(client), files=arquivo, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == URL
    assert _aviso(client.get(URL).text) == "Foto atualizada"
    user = _usuario(db)
    assert user.avatar_hash and user.avatar
    assert f'src="/perfil/foto?v={user.avatar_hash}"' in client.get("/chamados").text
    r = client.get(f"{URL}/foto?v={user.avatar_hash}")
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
    assert "immutable" in r.headers["cache-control"]
    with Image.open(io.BytesIO(r.content)) as foto:
        assert (foto.format, foto.size) == ("WEBP", (256, 256))
    # O /perfil/foto é a de quem pede; a de outra pessoa (o responsável no quadro) vai pelo
    # public_id, que o papel Cliente não abre.
    criar_usuario(db, "bia@exemplo.com", nome="Bia")
    bia = outra_sessao(client)
    entrar(bia, "bia@exemplo.com")
    assert bia.get(f"{URL}/foto").status_code == 404
    r = bia.get(f"{URL}/foto/{user.public_id}?v={user.avatar_hash}")
    assert r.status_code == 200 and r.content == user.avatar
    criar_usuario(db, "cli@exemplo.com", "client", nome="Cli")
    cli = outra_sessao(client)
    entrar(cli, "cli@exemplo.com")
    assert cli.get(f"{URL}/foto/{user.public_id}", follow_redirects=False).status_code == 303

    r = client.post(f"{URL}/foto/remover", data=_form(client), follow_redirects=False)
    assert r.status_code == 303
    assert _aviso(client.get(URL).text) == "Foto removida"
    assert _usuario(db).avatar_hash is None
    assert client.get(f"{URL}/foto").status_code == 404


def test_foto_invalida(client: TestClient, db: Session) -> None:
    criar_usuario(db)
    entrar(client)
    falsa = {"foto": ("eu.png", b"\x89PNG\r\n\x1a\n" + b"\0" * 32, "image/png")}
    r = client.post(f"{URL}/foto", data=_form(client), files=falsa)
    assert _aviso(r.text) == "Foto inválida: envie uma imagem PNG, JPEG ou WebP."
    gif = {"foto": ("eu.gif", _imagem("GIF"), "image/gif")}
    r = client.post(f"{URL}/foto", data=_form(client), files=gif)
    assert _aviso(r.text) == "Envie uma imagem PNG, JPEG ou WebP."
    assert _usuario(db).avatar_hash is None


def test_trocar_a_senha(client: TestClient, db: Session) -> None:
    criar_usuario(db)
    entrar(client)
    nova = "outra senha longa de teste"
    r = client.post(f"{URL}/senha", data=_form(client, atual="errada", senha=nova, confirmar=nova))
    assert r.status_code == 422 and "A senha atual não confere." in r.text
    r = client.post(f"{URL}/senha", data=_form(client, atual=SENHA, senha=nova, confirmar="x"))
    assert r.status_code == 422 and "As duas senhas não são iguais." in r.text
    r = client.post(
        f"{URL}/senha",
        data=_form(client, atual=SENHA, senha=nova, confirmar=nova),
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == URL
    assert _aviso(client.get(URL).text) == "Senha trocada"
    outro = outra_sessao(client)
    entrar(outro, senha=nova)


def test_aparencia_do_chat(client: TestClient, db: Session) -> None:
    """A cor do balão e o fundo vão para o <html> de todas as telas; o padrão (ou um valor que não
    existe) grava nulo, e o <html> fica sem o atributo: a cor da marca e o fundo do tema."""
    criar_usuario(db)
    entrar(client)
    html = client.get(URL).text
    assert 'action="/perfil/chat"' in html and "Aparência do chat" in html
    assert '<html lang="pt-BR">' in html
    assert re.search(r'name="balao" value=""[^>]*checked', html)
    r = client.post(
        f"{URL}/chat", data=_form(client, balao="roxo", fundo="verde"), follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"] == f"{URL}#chat"
    user = _usuario(db)
    assert (user.chat_bubble, user.chat_wallpaper) == ("roxo", "verde")
    html = client.get(URL).text
    assert _aviso(html) == "Alterações salvas"
    assert re.search(r'name="balao" value="roxo"[^>]*checked', html)
    assert re.search(r'name="fundo" value="verde"[^>]*checked', html)
    # As prévias dos dois temas, cada uma com a classe do tema e a escolha.
    previas = re.findall(r'<div data-previa([^>]*) class="(tema-claro|dark) ', html)
    escolha = ' data-balao="roxo" data-fundo-whatsapp="verde"'
    assert previas == [(escolha, "tema-claro"), (escolha, "dark")]
    html = client.get("/chamados").text
    assert '<html lang="pt-BR" data-balao="roxo" data-fundo-whatsapp="verde">' in html
    client.post(f"{URL}/chat", data=_form(client, balao="", fundo="<b>"))
    user = _usuario(db)
    assert (user.chat_bubble, user.chat_wallpaper) == (None, None)
    assert '<html lang="pt-BR">' in client.get("/chamados").text


def test_cor_personalizada_do_balao(client: TestClient, db: Session) -> None:
    """A cor do seletor (`balao=rgb`) é gravada em maiúsculas; as telas levam data-balao="rgb" e
    a folha da cor. Cor inválida grava o padrão. A prévia pede a folha de outra cor."""
    criar_usuario(db)
    entrar(client)
    html = client.get(URL).text
    assert 'name="cor" value="#ffe4a0"' in html  # sem escolha, a cor inicial do seletor
    assert "--tf-balao:#FFE4A0" in html  # já na prévia, para marcar Personalizada
    dados = {"balao": "rgb", "cor": "#1a2b3c", "fundo": ""}
    client.post(f"{URL}/chat", data=_form(client, **dados))
    assert _usuario(db).chat_bubble == "#1A2B3C"
    html = client.get("/chamados").text
    assert '<html lang="pt-BR" data-balao="rgb">' in html
    folha = '<style id="tf-balao">[data-balao=rgb] .bg-balao-enviado:not([data-balao])'
    assert folha + "{--tf-balao:#1A2B3C;" in html
    html = client.get(URL).text
    assert re.search(r'name="balao" value="rgb"[^>]*checked', html)
    assert html.count('<div data-previa data-balao="rgb" class=') == 2
    assert 'name="cor" value="#1a2b3c"' in html
    r = client.get(f"{URL}/balao", params={"cor": "#ffffff"})
    assert r.headers["content-type"].startswith("text/css") and "--tf-balao:#FFFFFF" in r.text
    assert client.get(f"{URL}/balao", params={"cor": "red"}).text == ""
    client.post(f"{URL}/chat", data=_form(client, **{**dados, "cor": "#12345"}))
    assert _usuario(db).chat_bubble is None
    # A cor do seletor só vale com a opção Personalizada marcada.
    client.post(f"{URL}/chat", data=_form(client, **{**dados, "balao": "azul"}))
    assert _usuario(db).chat_bubble == "azul"


AZUL = {"brand": "#2563EB", "neutral": "#64748B", "background": "#FFFFFF"}


def test_cores_das_telas(client: TestClient, db: Session) -> None:
    """As cores escolhidas valem só para a pessoa, em todas as telas (a folha tf-cores). Iguais às
    do sistema, grava nulo: volta a segui-las. Cor inválida não grava. A prévia vem das
    digitadas."""
    criar_usuario(db)
    entrar(client)
    html = client.get(URL).text
    assert 'action="/perfil/cores"' in html and "Cores das telas" in html
    # As cores e o chat vêm fechados (retráteis); depois de salvar, o #cores ou o #chat os abre.
    assert '<details id="cores" data-retratil class=' in html
    assert '<details id="chat" data-retratil class=' in html
    # Sem escolha, as do sistema: a primeira combinação, marcada; a Padrão (igual) não se repete.
    marcada = r'data-predefinida="[^"]*" aria-pressed="true"[^>]*>.*?Cores do sistema'
    assert re.search(marcada, html, re.S)
    assert "Padrão TicketFlow" not in html and 'id="tf-cores"' not in html
    r = client.post(f"{URL}/cores", data=_form(client, **AZUL), follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"{URL}#cores"
    assert _usuario(db).colors == AZUL
    html = client.get(URL).text
    assert _aviso(html) == "Alterações salvas" and 'name="brand" value="#2563EB"' in html
    html = client.get("/chamados").text
    assert '<style id="tf-cores">html:root,.tema-claro{--tf-brand:#2563EB;' in html
    # A prévia das digitadas, sem gravar.
    verde = {"brand": "#16a34a", "neutral": "#71717a", "background": "#ffffff"}
    previa = client.get(URL, params=verde)
    assert 'name="brand" value="#16A34A"' in previa.text and "--tf-brand:#16A34A" in previa.text
    assert _usuario(db).colors == AZUL
    r = client.post(f"{URL}/cores", data=_form(client, **{**AZUL, "brand": "azul"}))
    assert _aviso(r.text) == "Use o formato #RRGGBB." and _usuario(db).colors == AZUL
    # As do sistema (as padrão): grava nulo e a folha some.
    sistema = {"brand": "#f97316", "neutral": "#737373", "background": "#ffffff"}
    client.post(f"{URL}/cores", data=_form(client, **sistema))
    assert _usuario(db).colors is None
    assert 'id="tf-cores"' not in client.get("/chamados").text


def test_papel_cliente_abre_o_perfil(client: TestClient, db: Session) -> None:
    """Sem o chat, sem a aparência dele, e com as cores do sistema."""
    usuario_cliente(db, criar_cliente(db, "Padaria", "11222333000181"))
    entrar(client, "cli@x.com")
    r = client.get(URL, follow_redirects=False)
    assert r.status_code == 200 and "Meu perfil" in r.text
    assert 'action="/perfil/chat"' not in r.text and 'action="/perfil/cores"' not in r.text
    r = client.post(f"{URL}/cores", data=_form(client, **AZUL), follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/painel"
    cliente = db.scalar(select(User).where(User.email == "cli@x.com"))
    assert cliente is not None and cliente.colors is None
    cliente.colors = AZUL
    db.commit()
    assert 'id="tf-cores"' not in client.get("/painel").text
