"""Chat interno (/whatsapp/interno): a lista com todas as pessoas (sem o papel Cliente) e os canais
dos grupos, o envio de texto e de arquivos, os ticks, responder, marcar com @, apagar para todos,
encaminhar, fixar e a busca."""

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from chamados.config import Settings
from chamados.modules.connections.models import AgentConnection
from chamados.modules.identity.models import User
from chamados.modules.internal_chat.models import InternalChat, InternalChatMember, InternalMessage
from chamados.modules.internal_chat.service import AGENT_ATTEMPTS, AGENT_TASK
from chamados.modules.jobs.models import Job
from chamados.modules.organization.models import Role, Team, TeamMember
from chamados.modules.whatsapp.models import WhatsAppChannel, WhatsAppChat, WhatsAppUnread
from tests.conftest import consultas, criar_usuario, entrar, grupo, outra_sessao, token_csrf

URL = "/whatsapp/interno"


def _pessoas(db: Session) -> tuple[User, User, User]:
    ana = criar_usuario(db, "ana@x.com", nome="Ana Souza")
    bia = criar_usuario(db, "bia@x.com", nome="Bia Lima")
    caio = criar_usuario(db, "caio@x.com", nome="Caio Reis")
    return ana, bia, caio


def _enviar(c: TestClient, para: User | Team, texto: str = "", **extra: object) -> Any:
    data = {"csrf_token": token_csrf(c), "texto": texto, **extra}
    return c.post(f"{URL}/{para.public_id}/enviar", data=data)


def _mensagens(db: Session) -> list[InternalMessage]:
    db.expire_all()
    return list(db.scalars(select(InternalMessage).order_by(InternalMessage.id)))


def _navegador(client: TestClient, email: str) -> TestClient:
    outro = outra_sessao(client)
    entrar(outro, email)
    return outro


def test_a_lista_tem_todas_as_pessoas_menos_clientes_inativos_e_a_propria(
    client: TestClient, db: Session
) -> None:
    ana, _bia, _caio = _pessoas(db)
    criar_usuario(db, "zeca@x.com", nome="Zeca Inativo", ativo=False)
    criar_usuario(db, "cli@x.com", "client", nome="Cliente Externo")
    entrar(client, "ana@x.com")
    html = client.get(URL).text
    assert "Bia Lima" in html and "Caio Reis" in html
    assert "Zeca Inativo" not in html and "Cliente Externo" not in html
    assert f"{URL}/{ana.public_id}" not in html  # a própria pessoa não aparece
    # O "Novo chamado" do topo abre a janela por cima do chat.
    assert (
        'id="novo-chamado-janela"' in html
        and 'data-formulario="/chamados/novo?flutuante=1"' in html
        and "data-conversa-whatsapp" not in html
    )
    # Sem número do WhatsApp, a aba WhatsApp nem aparece.
    assert 'href="/whatsapp"' not in html.split('id="conversas"', 1)[1].split("</nav>", 1)[0]
    # Conversar com quem não está na lista: 404.
    cliente = db.scalar(select(User).where(User.email == "cli@x.com"))
    assert cliente is not None
    assert client.get(f"{URL}/{cliente.public_id}").status_code == 404
    assert client.get(f"{URL}/{ana.public_id}").status_code == 404


def test_o_papel_cliente_nao_entra_no_chat(client: TestClient, db: Session) -> None:
    criar_usuario(db, "cli@x.com", "client", nome="Cliente Externo")
    entrar(client, "cli@x.com")
    r = client.get(URL, follow_redirects=False)
    assert r.status_code in (302, 303) and r.headers["location"].startswith("/painel")


def test_envio_nao_lidas_e_os_ticks(client: TestClient, db: Session) -> None:
    ana, bia, _ = _pessoas(db)
    entrar(client, "ana@x.com")
    assert "Nenhuma mensagem com Bia Lima ainda." in client.get(f"{URL}/{bia.public_id}").text
    r = _enviar(client, bia, "  Oi, Bia!  ")
    assert r.status_code == 200 and "Oi, Bia!" in r.text
    (m,) = _mensagens(db)
    assert m.body == "Oi, Bia!" and m.author_id == ana.id
    html = client.get(f"{URL}/{bia.public_id}").text
    assert 'title="Enviada"' in html and 'data-msg-copiar="Oi, Bia!"' in html
    assert 'data-emoji="👍"' in html  # o seletor de emojis do campo de escrever

    # Bia abre o chat interno: chegou (✓✓) e aparece como não lida, com o número na lista.
    bia_nav = _navegador(client, "bia@x.com")
    lista = bia_nav.get(URL).text
    assert "Oi, Bia!" in lista and "1 mensagens não lidas" in lista
    assert 'title="Entregue"' in client.get(f"{URL}/{bia.public_id}").text

    # Bia abre a conversa: lida (✓✓ azul) e sai das não lidas.
    assert "Oi, Bia!" in bia_nav.get(f"{URL}/{ana.public_id}").text
    assert "mensagens não lidas" not in bia_nav.get(f"{URL}?filtro=nao_lidas").text
    assert 'title="Lida"' in client.get(f"{URL}/{bia.public_id}").text

    # Vazia não vai.
    assert _enviar(client, bia, "   ").status_code == 422
    assert len(_mensagens(db)) == 1


def test_a_conversa_e_a_lista_so_voltam_quando_mudam(client: TestClient, db: Session) -> None:
    _, bia, _ = _pessoas(db)
    entrar(client, "ana@x.com")
    _enviar(client, bia, "Primeira")
    html = client.get(f"{URL}/{bia.public_id}").text
    versao = html.split("?versao=", 1)[1].split("&", 1)[0]
    assert client.get(f"{URL}/{bia.public_id}?versao={versao}").status_code == 204
    lista = html.split("&lista=", 1)[1].split('"', 1)[0]
    assert client.get(f"{URL}/lista?lista={lista}").status_code == 204

    # A atualização da lista leva a pessoa aberta (do #conversa-aberta, por hx-include).
    assert 'hx-include="#conversa-aberta"' in html
    assert f'id="conversa-aberta" name="aberta" value="{bia.public_id}"' in html
    aberta = client.get(f"{URL}/lista?lista={lista}&aberta={bia.public_id}")
    assert aberta.status_code == 204

    _enviar(client, bia, "Segunda")
    assert client.get(f"{URL}/{bia.public_id}?versao={versao}").status_code == 200
    r = client.get(f"{URL}/lista?lista={lista}&aberta={bia.public_id}")
    assert r.status_code == 200 and 'aria-current="page"' in r.text  # a aberta, marcada


def test_abre_com_50_e_o_topo_carrega_mais_100(client: TestClient, db: Session) -> None:
    """Como no WhatsApp: abre com as últimas 50 (as anteriores só pela rolagem), o topo pede mais
    100 e a atualização com a mais antiga da tela (HX-Desde) não as tira."""
    ana, bia, _ = _pessoas(db)
    entrar(client, "ana@x.com")
    _enviar(client, bia, "Msg 000")
    (primeira,) = _mensagens(db)
    db.add_all(
        InternalMessage(chat_id=primeira.chat_id, author_id=ana.id, body=f"Msg {n:03}")
        for n in range(1, 250)
    )
    db.commit()
    ids = {m.body: str(m.id) for m in _mensagens(db)}
    url = f"{URL}/{bia.public_id}"
    so_mensagens = {"HX-Request": "true", "HX-Target": "mensagens"}

    def anteriores(html: str) -> tuple[str, str] | None:
        achou = re.search(
            r'data-anteriores hx-get="[^"?]+\?anteriores=(\d+)&amp;quantas=(\d+)&amp;', html
        )
        return (achou.group(1), achou.group(2)) if achou else None

    def desde(html: str) -> str | None:
        achou = re.search(r'id="mensagens"[^>]*data-desde="(\d+)"', html)
        return achou.group(1) if achou else None

    html = client.get(url).text
    assert "Msg 249<" in html and "Msg 200<" in html and "Msg 199<" not in html
    assert anteriores(html) == (ids["Msg 200"], "100") and desde(html) is None
    r = client.get(url, params={"anteriores": ids["Msg 200"], "quantas": 100}, headers=so_mensagens)
    assert "Msg 100<" in r.text and "Msg 099<" not in r.text and "Msg 249<" in r.text
    assert desde(r.text) == ids["Msg 100"]
    assert anteriores(r.text) == (ids["Msg 100"], "100")
    r = client.get(url, params={"anteriores": ids["Msg 100"], "quantas": 100}, headers=so_mensagens)
    assert "Msg 000<" in r.text and desde(r.text) == ids["Msg 000"] and anteriores(r.text) is None

    versao = r.text.split("?versao=", 1)[1].split("&", 1)[0]
    com_desde = {**so_mensagens, "HX-Desde": ids["Msg 000"]}
    assert client.get(url, params={"versao": versao}, headers=com_desde).status_code == 204
    data = {"csrf_token": token_csrf(client), "texto": "Msg 250"}
    r = client.post(f"{url}/enviar", data=data, headers=com_desde)
    assert "Msg 000<" in r.text and "Msg 250<" in r.text and desde(r.text) == ids["Msg 000"]
    r = client.get(url, params={"versao": versao}, headers=so_mensagens)
    assert "Msg 201<" in r.text and "Msg 200<" not in r.text and desde(r.text) is None


def test_a_tela_se_atualiza_pelos_avisos_e_so_com_a_aba_visivel(
    client: TestClient, db: Session
) -> None:
    """A conversa e a lista se atualizam pelos avisos do banco (o SSE da tela do WhatsApp, que no
    chat interno atualiza também a conversa aberta), com a reserva de 60 s, e só com a aba
    visível (data-so-visivel, static/js/whatsapp.js): a conversa aberta numa aba esquecida não
    marca como lido (✓✓ azul para quem mandou) o que ninguém leu."""
    _, bia, _ = _pessoas(db)
    entrar(client, "ana@x.com")
    html = client.get(f"{URL}/{bia.public_id}").text
    assert 'data-avisos="/whatsapp/eventos" data-avisos-interno' in html
    assert "every 3s" not in html and "every 5s" not in html
    gatilho_conversa = 'hx-trigger="whatsapp-mensagens from:body, every 60s"'
    conversa = html.split(gatilho_conversa, 1)[1].split(">", 1)[0]
    lista = html.split('hx-trigger="whatsapp-lista from:body, every 60s"', 1)[1].split(">", 1)[0]
    assert "data-so-visivel" in conversa and "data-so-visivel" in lista


def test_a_pessoa_que_sai_do_chat_leva_a_tela_de_volta_a_lista(
    client: TestClient, db: Session
) -> None:
    """Desativada com a conversa aberta: a atualização da conversa volta para a lista (em vez de
    dar 404 a cada 3 s) e a da lista continua, sem ela."""
    _, bia, _ = _pessoas(db)
    entrar(client, "ana@x.com")
    _enviar(client, bia, "Oi")
    html = client.get(f"{URL}/{bia.public_id}").text
    lista = html.split("&lista=", 1)[1].split('"', 1)[0]
    db.execute(update(User).where(User.id == bia.id).values(is_active=False))
    db.commit()
    hx = {"HX-Request": "true"}
    r = client.get(f"{URL}/{bia.public_id}", params={"versao": "x"}, headers=hx)
    assert r.status_code == 404 and r.headers["HX-Redirect"] == URL
    r = client.get(f"{URL}/lista?lista={lista}&aberta={bia.public_id}", headers=hx)
    assert r.status_code == 200 and "Bia Lima" not in r.text and "Caio Reis" in r.text


def test_abrir_pela_lista_troca_so_a_conversa(client: TestClient, db: Session) -> None:
    _, bia, caio = _pessoas(db)
    entrar(client, "ana@x.com")
    _enviar(client, bia, "Oi, Bia")
    html = client.get(f"{URL}/{bia.public_id}").text
    assert 'hx-boost="true" hx-target="#conversa"' in html
    hx = {"HX-Request": "true", "HX-Target": "conversa"}
    r = client.get(f"{URL}/{caio.public_id}?filtro=todas&ordem=recentes", headers=hx)
    trecho = r.text
    # Só a conversa (com a busca do topo, as abas e o título), sem a página e a lista.
    assert r.status_code == 200 and trecho.startswith("<title>Caio")
    assert "<html" not in trecho and 'id="conversas"' not in trecho
    assert f'data-conversa="{caio.public_id}"' in trecho and 'id="mensagens"' in trecho
    assert 'id="busca-whatsapp"' in trecho and 'id="filtros-whatsapp"' in trecho
    assert f'action="{URL}/{caio.public_id}"' in trecho  # a busca, nesta conversa
    # A atualização das mensagens também volta só com a conversa, e sem consultar o que fica fora
    # do #mensagens (as pessoas das janelas Contato e Encaminhar, as mensagens rápidas) nem as
    # não lidas da linha delas (que só vem ao abrir a conversa).
    with consultas(client) as sql:
        client.get(f"{URL}/{bia.public_id}", headers=hx)
    with consultas(client) as so_mensagens:
        r = client.get(f"{URL}/{bia.public_id}", headers={**hx, "HX-Target": "mensagens"})
    assert "Oi, Bia" in r.text and 'id="conversas"' not in r.text
    assert len(so_mensagens) == len(sql) - 3
    assert not any("FROM quick_replies" in s for s in so_mensagens)
    assert "/encaminhar" in r.text  # o menu de cada mensagem


def test_arquivos_so_para_as_duas_pessoas(
    client: TestClient, db: Session, settings: Settings
) -> None:
    _ana, bia, _ = _pessoas(db)
    entrar(client, "ana@x.com")
    r = client.post(
        f"{URL}/{bia.public_id}/enviar",
        data={"csrf_token": token_csrf(client), "texto": "Veja"},
        files=[
            ("arquivos", ("foto.png", b"\x89PNG-de-mentira", "image/png")),
            ("arquivos", ("relatorio.pdf", b"%PDF-1.7", "application/pdf")),
        ],
    )
    assert r.status_code == 200
    foto, pdf = _mensagens(db)
    assert (foto.kind, foto.body, pdf.kind, pdf.body) == ("image", "Veja", "document", None)
    assert (Path(settings.files_dir) / "chat" / str(foto.media_path)).is_file()

    r = client.get(f"{URL}/mensagem/{foto.id}/arquivo")
    assert r.content == b"\x89PNG-de-mentira" and r.headers["content-type"] == "image/png"
    assert r.headers["content-disposition"].startswith("inline")
    r = client.get(f"{URL}/mensagem/{foto.id}/arquivo", params={"baixar": 1})
    assert r.headers["content-disposition"].startswith("attachment")  # o Baixar da mensagem
    tela = client.get(f"{URL}/{bia.public_id}")
    assert f'data-msg-baixar="{URL}/mensagem/{foto.id}/arquivo?baixar=1"' in tela.text
    r = _navegador(client, "bia@x.com").get(f"{URL}/mensagem/{pdf.id}/arquivo")
    assert r.content == b"%PDF-1.7"
    # O PDF abre no leitor do navegador (numa aba nova, pelo link da mensagem).
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"].startswith("inline")
    # Quem não está na conversa: como se não existisse.
    assert (
        _navegador(client, "caio@x.com").get(f"{URL}/mensagem/{foto.id}/arquivo").status_code == 404
    )


def test_audio_gravado_fica_como_veio(client: TestClient, db: Session) -> None:
    _ana, bia, _ = _pessoas(db)
    entrar(client, "ana@x.com")
    r = client.post(
        f"{URL}/{bia.public_id}/enviar",
        data={"csrf_token": token_csrf(client), "texto": ""},
        files={"gravacao": ("audio.webm", b"webm", "audio/webm;codecs=opus")},
    )
    assert r.status_code == 200
    (audio,) = _mensagens(db)
    assert (audio.kind, audio.file_name) == ("audio", "audio.webm")
    assert f"{URL}/mensagem/{audio.id}/arquivo" in r.text


def test_responder_mostra_a_mensagem_respondida(client: TestClient, db: Session) -> None:
    ana, bia, caio = _pessoas(db)
    entrar(client, "ana@x.com")
    _enviar(client, bia, "Pode revisar o chamado 1234?")
    _enviar(client, caio, "De outra conversa")
    pergunta, outra = _mensagens(db)

    bia_nav = _navegador(client, "bia@x.com")
    html = _enviar(bia_nav, ana, "Posso sim", responde=str(pergunta.id)).text
    assert f'href="#m-{pergunta.id}"' in html
    resposta = _mensagens(db)[-1]
    assert resposta.reply_to_id == pergunta.id

    # Responder a uma mensagem de outra conversa: vai sem a resposta.
    _enviar(bia_nav, ana, "Sem citação", responde=str(outra.id))
    assert _mensagens(db)[-1].reply_to_id is None


def test_marcar_com_arroba(client: TestClient, db: Session) -> None:
    ana, bia, caio = _pessoas(db)
    entrar(client, "ana@x.com")
    assert f'data-carregar="{URL}/mencoes"' in client.get(f"{URL}/{bia.public_id}").text
    # Todas as pessoas do chat, menos a própria.
    html = client.get(f"{URL}/mencoes").text
    assert f'data-mencao="{bia.public_id}" data-nome="Bia Lima"' in html
    assert f'data-mencao="{caio.public_id}" data-nome="Caio Reis"' in html
    assert str(ana.public_id) not in html

    # O @nome escolhido vira @ e o id da pessoa; o id que não é de uma pessoa não marca ninguém.
    mencoes = [{"nome": "Caio Reis", "id": str(caio.public_id)}, {"nome": "Zé", "id": "x"}]
    html = _enviar(client, bia, "Fala com o @Caio Reis e o @Zé", mencoes=json.dumps(mencoes)).text
    m = _mensagens(db)[-1]
    assert m.body == f"Fala com o @{caio.id} e o @Zé"
    assert m.mentions == {str(caio.id): {"jid": None, "name": "Caio Reis"}}
    assert '<span class="mencao">@Caio Reis</span>' in html
    # Malformado, ninguém.
    _enviar(client, bia, "@Caio Reis", mencoes="{")
    assert _mensagens(db)[-1].body == "@Caio Reis"


def test_apagar_para_todos_so_quem_mandou(
    client: TestClient, db: Session, settings: Settings
) -> None:
    ana, bia, _caio = _pessoas(db)
    entrar(client, "ana@x.com")
    client.post(
        f"{URL}/{bia.public_id}/enviar",
        data={"csrf_token": token_csrf(client), "texto": "segredo"},
        files=[("arquivos", ("a.txt", b"conteudo", "text/plain"))],
    )
    (m,) = _mensagens(db)
    arquivo = Path(settings.files_dir) / "chat" / str(m.media_path)

    # Bia não apaga a mensagem da Ana.
    bia_nav = _navegador(client, "bia@x.com")
    r = bia_nav.post(f"{URL}/mensagem/{m.id}/apagar", data={"csrf_token": token_csrf(bia_nav)})
    assert r.status_code == 403
    # Caio, de fora da conversa, nem a vê.
    caio_nav = _navegador(client, "caio@x.com")
    r = caio_nav.post(f"{URL}/mensagem/{m.id}/apagar", data={"csrf_token": token_csrf(caio_nav)})
    assert r.status_code == 404

    volta = f"{URL}/{bia.public_id}"
    r = client.post(
        f"{URL}/mensagem/{m.id}/apagar",
        data={"csrf_token": token_csrf(client), "volta": volta},
    )
    assert r.status_code == 200 and "Você apagou esta mensagem" in r.text
    (m,) = _mensagens(db)
    assert m.deleted_at is not None and m.body is None and m.media_path is None
    assert not arquivo.exists()
    html = bia_nav.get(f"{URL}/{ana.public_id}").text
    assert "Mensagem apagada" in html and "segredo" not in html
    # A volta só aceita endereços do chat interno.
    r = client.post(
        f"{URL}/mensagem/{m.id}/apagar",
        data={"csrf_token": token_csrf(client), "volta": "https://outro.site/"},
        follow_redirects=False,
    )
    assert r.headers["location"] == URL


def test_encaminhar_para_varias_pessoas(
    client: TestClient, db: Session, settings: Settings
) -> None:
    ana, bia, caio = _pessoas(db)
    dani = criar_usuario(db, "dani@x.com", nome="Dani Rocha")
    entrar(client, "ana@x.com")
    client.post(
        f"{URL}/{bia.public_id}/enviar",
        data={"csrf_token": token_csrf(client), "texto": "planilha"},
        files=[("arquivos", ("p.csv", b"a;b", "text/csv"))],
    )
    (original,) = _mensagens(db)
    volta = f"{URL}/{bia.public_id}"
    r = client.post(
        f"{URL}/mensagem/{original.id}/encaminhar",
        data={
            "csrf_token": token_csrf(client),
            "volta": volta,
            "para": [str(caio.public_id), str(dani.public_id)],
        },
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == volta
    _, para_caio, para_dani = _mensagens(db)
    assert para_caio.forwarded and para_dani.forwarded
    assert para_caio.media_path == original.media_path and para_caio.body == "planilha"
    assert "Mensagem encaminhada (pessoas: 2)." in client.get(volta).text
    assert "Encaminhada" in _navegador(client, "caio@x.com").get(f"{URL}/{ana.public_id}").text

    # Apagar a original não apaga o arquivo das encaminhadas.
    client.post(f"{URL}/mensagem/{original.id}/apagar", data={"csrf_token": token_csrf(client)})
    assert (Path(settings.files_dir) / "chat" / str(para_caio.media_path)).is_file()

    # Sem ninguém marcado: o aviso e nada muda.
    r = client.post(
        f"{URL}/mensagem/{para_caio.id}/encaminhar",
        data={"csrf_token": token_csrf(client), "volta": volta},
    )
    assert "Escolha para quem encaminhar." in r.text
    assert len(_mensagens(db)) == 3
    # A mensagem de uma conversa de outras pessoas não se encaminha.
    bia_nav = _navegador(client, "bia@x.com")
    r = bia_nav.post(
        f"{URL}/mensagem/{para_caio.id}/encaminhar",
        data={"csrf_token": token_csrf(bia_nav), "para": [str(dani.public_id)]},
    )
    assert "Mensagem não encontrada." in r.text
    assert len(_mensagens(db)) == 3


def test_fixadas_no_topo_e_a_busca(client: TestClient, db: Session) -> None:
    ana, bia, caio = _pessoas(db)
    dani = criar_usuario(db, "dani@x.com", nome="Dani Rocha")
    entrar(client, "ana@x.com")
    _enviar(client, bia, "Reunião às três")
    _enviar(client, caio, "Café?")

    html = client.get(URL).text
    # As conversas, da mais recente; depois quem ainda não conversou.
    assert html.index("Caio Reis") < html.index("Bia Lima") < html.index("Dani Rocha")

    for pessoa in (dani, bia):
        client.post(f"{URL}/{pessoa.public_id}/fixar", data={"csrf_token": token_csrf(client)})
    html = client.get(URL).text
    assert html.index("Bia Lima") < html.index("Dani Rocha") < html.index("Caio Reis")
    # O título Fixadas e a linha que as separa (no CSS, pelo data-secoes da lista); na busca, não.
    assert "data-secoes style='--secao-fixadas: \"Fixadas\"'" in html
    with consultas(client) as sql:
        client.post(
            f"{URL}/fixadas/ordem",
            data={
                "csrf_token": token_csrf(client),
                "conversas": [str(dani.public_id), str(bia.public_id)],
            },
        )
    assert len([s for s in sql if s.startswith("UPDATE internal_chat_members")]) == 1
    html = client.get(URL).text
    assert html.index("Dani Rocha") < html.index("Bia Lima") < html.index("Caio Reis")
    client.post(
        f"{URL}/{dani.public_id}/fixar", data={"csrf_token": token_csrf(client), "fixar": "0"}
    )
    db.expire_all()
    fixadas = db.scalars(
        select(InternalChatMember).where(
            InternalChatMember.user_id == ana.id, InternalChatMember.pin_position.is_not(None)
        )
    ).all()
    assert len(fixadas) == 1

    # A busca: pessoas pelo nome (sem acento) e mensagens pelo texto.
    html = client.get(f"{URL}?q=reuniao").text
    assert "Reunião às três" in html and "Mensagens" in html
    html = client.get(f"{URL}?q=dani").text
    assert "Dani Rocha" in html and "Bia Lima" not in html
    assert "data-secoes" not in html


def _abas(html: str) -> dict[str, str]:
    """O texto de cada aba do topo da lista (WhatsApp e Interno), com o número de não lidas."""
    nav = html.split('aria-label="Origem das conversas"', 1)[1].split("</nav>", 1)[0]
    abas = nav.split("<a ")[1:]
    return {"whatsapp": abas[0], "interno": abas[1]}


def test_as_abas_mostram_as_conversas_nao_lidas_do_whatsapp_e_do_interno(
    client: TestClient, db: Session
) -> None:
    ana = criar_usuario(db, "ana@x.com", nome="Ana Souza", grupos={"Suporte": "member"})
    bia = criar_usuario(db, "bia@x.com", nome="Bia Lima")
    canal = WhatsAppChannel(name="Suporte", team_id=grupo(db, "Suporte").id)
    db.add(canal)
    db.flush()
    agora = datetime.now(UTC)
    for jid, unread, bloqueada in (
        ("5511900000001@s.whatsapp.net", 3, None),
        ("5511900000002@s.whatsapp.net", 1, None),
        ("5511900000003@s.whatsapp.net", 0, None),
        ("5511900000004@s.whatsapp.net", 5, agora),  # bloqueada: não conta
    ):
        chat = WhatsAppChat(
            channel_id=canal.id, jid=jid, last_message_at=agora, blocked_at=bloqueada
        )
        db.add(chat)
        db.flush()
        if unread:
            db.add(WhatsAppUnread(user_id=ana.id, chat_id=chat.id, count=unread))
    db.commit()
    bia_nav = _navegador(client, "bia@x.com")
    _enviar(bia_nav, ana, "Oi, Ana")

    entrar(client, "ana@x.com")
    for tela in ("/whatsapp", URL):
        abas = _abas(client.get(tela).text)
        assert "Conversas não lidas: 2" in abas["whatsapp"]
        assert "Conversas não lidas: 1" in abas["interno"]

    # A lista do chat interno se atualiza quando muda o número do WhatsApp.
    html = client.get(URL).text
    lista = html.split("&lista=", 1)[1].split('"', 1)[0]
    assert client.get(f"{URL}/lista?lista={lista}").status_code == 204
    db.execute(delete(WhatsAppUnread))
    db.commit()
    r = client.get(f"{URL}/lista?lista={lista}")
    assert r.status_code == 200 and "Conversas não lidas" not in _abas(r.text)["whatsapp"]

    # Lida a conversa do chat interno, o número some da aba.
    client.get(f"{URL}/{bia.public_id}")
    assert "Conversas não lidas" not in _abas(client.get(URL).text)["interno"]


def _aviso(client: TestClient) -> int:
    r = client.get("/whatsapp/aviso")
    assert r.status_code == 200
    achado = re.search(r'data-avisos="(\d+)"', r.text)
    assert achado
    return int(achado.group(1))


def test_o_aviso_do_menu_soma_as_nao_lidas_do_whatsapp_e_do_interno(
    client: TestClient, db: Session
) -> None:
    # Sem sessão, não leva ao login: para de perguntar, sem trocar nada.
    r = client.get("/whatsapp/aviso")
    assert r.status_code == 286 and r.headers["HX-Reswap"] == "none"

    ana = criar_usuario(db, "ana@x.com", nome="Ana Souza", grupos={"Suporte": "member"})
    bia = criar_usuario(db, "bia@x.com", nome="Bia Lima")
    canal = WhatsAppChannel(name="Suporte", team_id=grupo(db, "Suporte").id)
    db.add(canal)
    db.flush()
    agora = datetime.now(UTC)
    for jid, unread in (("5511900000001@s.whatsapp.net", 3), ("5511900000002@s.whatsapp.net", 1)):
        chat = WhatsAppChat(channel_id=canal.id, jid=jid, last_message_at=agora)
        db.add(chat)
        db.flush()
        db.add(WhatsAppUnread(user_id=ana.id, chat_id=chat.id, count=unread))
    db.commit()
    _enviar(_navegador(client, "bia@x.com"), ana, "Oi, Ana")

    entrar(client, "ana@x.com")
    html = client.get("/chamados").text
    assert html.count('id="aviso-chat"') == 1  # só no menu fixo, não na gaveta
    # Na tela do chat, ele se atualiza junto com a lista (ler, os avisos do banco), além do minuto.
    gatilho = 'hx-trigger="load, every 60s, whatsapp-lista from:body"'
    assert gatilho in html and 'whatsapp-lista from:body"' in client.get("/whatsapp/aviso").text
    assert _aviso(client) == 3  # duas conversas do WhatsApp e uma do interno

    client.get(f"{URL}/{bia.public_id}")  # lida a do interno
    db.execute(delete(WhatsAppUnread))
    db.commit()
    r = client.get("/whatsapp/aviso")
    assert _aviso(client) == 0 and "Conversas não lidas" not in r.text


def test_anexar_contato_e_localizacao(client: TestClient, db: Session) -> None:
    ana, bia, caio = _pessoas(db)
    caio.phone = "(11) 97777-6666"
    db.commit()
    entrar(client, "ana@x.com")
    base = f"{URL}/{bia.public_id}"
    html = client.get(base).text
    # Na janela do contato, as pessoas com telefone no cadastro.
    assert f'name="contato" value="{caio.public_id}"' in html and "Localização atual" in html

    token = token_csrf(client)
    r = client.post(f"{base}/contato", data={"csrf_token": token, "contato": str(caio.public_id)})
    assert r.status_code == 200 and "+11977776666" in r.text
    dados = {"csrf_token": token, "nome": "Carlos", "telefone": "+55 11 95555-4444"}
    assert client.post(f"{base}/contato", data=dados).status_code == 200
    r = client.post(
        f"{base}/localizacao", data={"csrf_token": token, "latitude": "-23.5", "longitude": "-46.6"}
    )
    assert r.status_code == 200 and "https://www.google.com/maps?q=-23.5,-46.6" in r.text
    assert client.post(f"{base}/localizacao", data={"csrf_token": token}).status_code == 422
    contato, digitado, lugar = _mensagens(db)
    assert (contato.kind, contato.body, contato.contact_phone) == (
        "contact",
        "Caio Reis",
        "11977776666",
    )
    assert (digitado.body, digitado.contact_phone) == ("Carlos", "5511955554444")
    assert (lugar.kind, lugar.latitude, lugar.longitude) == ("location", -23.5, -46.6)

    # Bia vê os dois; encaminhada, a localização vai com as coordenadas; apagada, elas saem.
    html = _navegador(client, "bia@x.com").get(f"{URL}/{ana.public_id}").text
    assert "Carlos" in html and "+55 (11) 95555-4444" in html
    client.post(
        f"{URL}/mensagem/{lugar.id}/encaminhar",
        data={"csrf_token": token, "volta": base, "para": [str(caio.public_id)]},
    )
    assert _mensagens(db)[-1].latitude == -23.5
    client.post(f"{URL}/mensagem/{lugar.id}/apagar", data={"csrf_token": token, "volta": base})
    assert _mensagens(db)[2].latitude is None


def test_editar_so_o_proprio_texto_e_no_prazo(client: TestClient, db: Session) -> None:
    ana, bia, _ = _pessoas(db)
    entrar(client, "ana@x.com")
    _enviar(client, bia, "Reuniao as 3")
    (minha,) = _mensagens(db)
    base = f"{URL}/{bia.public_id}"
    html = client.get(base).text
    assert html.count('data-msg-editar="Reuniao as 3"') == 1

    # Editar: o texto novo, com "Editada", sem mandar outra; a Bia vê o novo.
    r = _enviar(client, bia, " Reunião às 3 ", edita=str(minha.id))
    assert r.status_code == 200 and "Reunião às 3" in r.text and "Editada" in r.text
    (minha,) = _mensagens(db)
    assert minha.body == "Reunião às 3" and minha.edited_at is not None
    bia_nav = _navegador(client, "bia@x.com")
    html = bia_nav.get(f"{URL}/{ana.public_id}").text
    assert "Reunião às 3" in html and "data-msg-editar=" not in html

    # A Bia não edita a da Ana; vazio não vai.
    r = _enviar(bia_nav, ana, "x", edita=str(minha.id))
    assert r.status_code == 422 and "Só dá para editar o texto" in r.text
    assert _enviar(client, bia, "  ", edita=str(minha.id)).status_code == 422

    # Depois de 24 horas, não.
    db.execute(
        update(InternalMessage)
        .where(InternalMessage.id == minha.id)
        .values(sent_at=datetime.now(UTC) - timedelta(hours=25))
    )
    db.commit()
    assert "data-msg-editar=" not in client.get(base).text
    r = _enviar(client, bia, "Tarde", edita=str(minha.id))
    assert r.status_code == 422 and "até 24 horas depois do envio" in r.text
    assert [m.body for m in _mensagens(db)] == ["Reunião às 3"]


def _faixa(html: str) -> str:
    """A faixa das fixadas, no topo da conversa ("" sem ela)."""
    if "data-fixadas" not in html:
        return ""
    inicio = html.index("data-fixadas")
    return html[inicio : html.index("</nav>", inicio)]


def test_fixar_mensagens_para_as_duas_pessoas(client: TestClient, db: Session) -> None:
    """Fixar pelo menu (com o prazo escolhido) põe a mensagem na faixa do topo da conversa, para as
    duas pessoas, com quem fixou; até 3, a 4ª tira a mais antiga; desafixar e apagar tiram."""
    ana, bia, _caio = _pessoas(db)
    entrar(client, "ana@x.com")
    for texto in ("um", "dois", "tres", "quatro"):
        _enviar(client, bia, texto)
    um, dois, tres, quatro = _mensagens(db)
    base = f"{URL}/{bia.public_id}"
    html = client.get(base).text
    assert f'data-msg-fixar="{URL}/mensagem/{um.id}/fixar"' in html and not _faixa(html)
    versao = html.split("?versao=", 1)[1].split("&", 1)[0]

    # A Ana fixa por 30 dias: a faixa mostra a mensagem e o menu dela passa a Desafixar.
    r = client.post(
        f"{URL}/mensagem/{um.id}/fixar",
        data={"csrf_token": token_csrf(client), "volta": base, "duracao": "2592000"},
    )
    assert r.status_code == 200 and "um" in _faixa(r.text) and "Fixada por Você" in _faixa(r.text)
    assert f'data-msg-fixar="{URL}/mensagem/{um.id}/fixar" data-msg-fixada' in r.text
    (m, *_) = _mensagens(db)
    assert m.pinned_until and m.pinned_at and m.pinned_by_id == ana.id
    assert m.pinned_until - m.pinned_at == timedelta(days=30)
    # A conversa aberta se atualiza.
    assert client.get(f"{base}?versao={versao}").status_code == 200

    # A Bia vê a fixada pela Ana e fixa outra; outro prazo não vale.
    bia_nav = _navegador(client, "bia@x.com")
    assert "Fixada por Ana Souza" in _faixa(bia_nav.get(f"{URL}/{ana.public_id}").text)
    bia_csrf = token_csrf(bia_nav)
    r = bia_nav.post(
        f"{URL}/mensagem/{dois.id}/fixar", data={"csrf_token": bia_csrf, "duracao": "604800"}
    )
    assert r.status_code == 200
    r = bia_nav.post(
        f"{URL}/mensagem/{tres.id}/fixar", data={"csrf_token": bia_csrf, "duracao": "5"}
    )
    assert r.status_code == 422
    faixa = _faixa(client.get(base).text)
    assert faixa.index(">dois<") < faixa.index(">um<") and "Fixada por Bia Lima" in faixa

    # Caio, de fora da conversa, nem a vê.
    caio_nav = _navegador(client, "caio@x.com")
    r = caio_nav.post(
        f"{URL}/mensagem/{um.id}/fixar",
        data={"csrf_token": token_csrf(caio_nav), "duracao": "86400"},
    )
    assert r.status_code == 404

    # A 4ª tira a fixada há mais tempo.
    for m in (tres, quatro):
        client.post(
            f"{URL}/mensagem/{m.id}/fixar",
            data={"csrf_token": token_csrf(client), "duracao": "86400"},
        )
    assert [m.body for m in _mensagens(db) if m.pinned_until] == ["dois", "tres", "quatro"]

    # Desafixar ("0") e apagar tiram da faixa.
    client.post(
        f"{URL}/mensagem/{dois.id}/fixar", data={"csrf_token": token_csrf(client), "duracao": "0"}
    )
    client.post(f"{URL}/mensagem/{tres.id}/apagar", data={"csrf_token": token_csrf(client)})
    assert [m.body for m in _mensagens(db) if m.pinned_until] == ["quatro"]
    faixa = _faixa(client.get(base).text)
    assert faixa.count("data-fixada-item") == 1 and ">quatro<" in faixa


def test_mensagens_seguidas_da_mesma_pessoa_ficam_juntas(client: TestClient, db: Session) -> None:
    ana, bia, _ = _pessoas(db)
    entrar(client, "ana@x.com")
    _enviar(client, bia, "um")
    _enviar(client, bia, "dois")
    _enviar(_navegador(client, "bia@x.com"), ana, "três")
    um, dois, tres = _mensagens(db)
    html = client.get(f"{URL}/{bia.public_id}").text

    def classes(m: InternalMessage) -> str:
        achou = re.search(rf'<div id="m-{m.id}" class="([^"]*)"', html)
        assert achou
        return achou[1]

    assert "balao-meu" in classes(um) and "balao-seguinte" not in classes(um)
    assert "balao-meu" in classes(dois) and "balao-seguinte" in classes(dois)
    assert "balao-outro" in classes(tres) and "balao-seguinte" not in classes(tres)
    assert "mt-1.5" in classes(tres)


def test_mensagem_para_o_assistente_vai_para_a_fila(client: TestClient, db: Session) -> None:
    """Para a integração com o assistente ligado (Conexões externas), a mensagem vira a tarefa
    que pede a resposta (tests/worker/test_assistente.py); para as outras pessoas, não."""
    ana, bia, _caio = _pessoas(db)
    papel = db.scalar(select(Role).where(Role.code == "agent"))
    hermes = User(full_name="Hermes", display_name="Hermes", role=papel, is_integration=True)
    db.add(hermes)
    db.flush()
    conexao = AgentConnection(
        name="Hermes", url="http://hermes.teste", key="k", user_id=hermes.id, is_active=False
    )
    db.add(conexao)
    db.commit()
    entrar(client, "ana@x.com")

    _enviar(client, hermes, "Oi, Hermes")  # o assistente ainda desligado
    _enviar(client, bia, "Oi, Bia")
    assert db.scalars(select(Job)).all() == []

    conexao.is_active = True
    db.commit()
    assert _enviar(client, hermes, "Quantos chamados abertos?").status_code == 200
    [job] = db.scalars(select(Job)).all()
    pergunta = _mensagens(db)[-1]
    assert job.task == AGENT_TASK and job.args == {"message_ids": [pergunta.id]}
    assert job.max_attempts == AGENT_ATTEMPTS
    assert job.group_key == f"internal_chat.agent:{pergunta.chat_id}"
    assert pergunta.author_id == ana.id


def test_o_andamento_do_assistente_aparece_na_conversa(client: TestClient, db: Session) -> None:
    """Enquanto o assistente trabalha (o lado da integração, `activity`), a conversa mostra o que
    ele está fazendo; a versão muda a cada mudança, e a tela se atualiza."""
    papel = db.scalar(select(Role).where(Role.code == "agent"))
    criar_usuario(db, "ana@x.com", nome="Ana Souza")
    martina = User(full_name="Martina", display_name="Martina", role=papel, is_integration=True)
    db.add(martina)
    db.commit()
    entrar(client, "ana@x.com")
    _enviar(client, martina, "Cria os dashboards?")
    base = f"{URL}/{martina.public_id}"

    def versao() -> str:
        html = client.get(base).text
        return html.split("?versao=", 1)[1].split("&", 1)[0]

    def trabalhando(activity: str | None) -> None:
        db.execute(
            update(InternalChatMember)
            .where(InternalChatMember.user_id == martina.id)
            .values(activity=activity)
        )
        db.commit()

    parado = versao()
    assert "está trabalhando" not in client.get(base).text
    trabalhando("")
    assert "Martina está trabalhando…" in client.get(base).text
    assert client.get(f"{base}?versao={parado}").status_code == 200
    trabalhando("Zabbix")
    assert "Martina está trabalhando: consultando Zabbix…" in client.get(base).text
    zabbix = versao()
    assert client.get(f"{base}?versao={zabbix}").status_code == 204
    trabalhando(None)
    assert client.get(f"{base}?versao={zabbix}").status_code == 200
    assert versao() == parado


def test_busca_na_conversa_acha_so_as_mensagens_dela(client: TestClient, db: Session) -> None:
    """A lupa do topo da conversa: busca só na conversa com a pessoa aberta, sem as apagadas."""
    ana, bia, caio = _pessoas(db)
    entrar(client, "ana@x.com")
    _enviar(client, bia, "Relatório do mês")
    _enviar(client, bia, "Outro assunto")
    _enviar(client, caio, "Relatorio do Caio")
    _enviar(_navegador(client, "bia@x.com"), ana, "O relatório saiu")
    um, _, _, quatro = _mensagens(db)
    base = f"{URL}/{bia.public_id}"

    assert "data-abre-busca" in client.get(base).text
    r = client.get(f"{base}/busca", params={"q": "relatorio"})
    assert re.findall(r'data-ir-mensagem="m-(\d+)"', r.text) == [str(quatro.id), str(um.id)]
    assert "Bia Lima" in r.text and "Você" in r.text and "<mark>relatório</mark>" in r.text

    # Sem conversa com a pessoa ainda, nada.
    dani = criar_usuario(db, "dani@x.com", nome="Dani")
    assert "Nenhuma mensagem" in client.get(f"{URL}/{dani.public_id}/busca?q=relatorio").text


def _linha_nova(html: str) -> tuple[str, str] | None:
    """A linha das não lidas: o texto e a mensagem que vem logo depois dela."""
    achou = re.search(
        r'data-linha-novas role="separator" aria-label="([^"]+)".*?id="m-(\d+)"', html, re.S
    )
    return (achou.group(1), achou.group(2)) if achou else None


def test_a_linha_das_nao_lidas_ao_abrir_a_conversa(client: TestClient, db: Session) -> None:
    ana, bia, _ = _pessoas(db)
    bia_nav = _navegador(client, "bia@x.com")
    _enviar(bia_nav, ana, "Oi, Ana")
    entrar(client, "ana@x.com")
    url = f"{URL}/{bia.public_id}"
    (oi,) = _mensagens(db)
    assert _linha_nova(client.get(url).text) == ("1 mensagem não lida", str(oi.id))
    # Lida, sem a linha; as da própria pessoa e as apagadas não contam.
    assert _linha_nova(client.get(url).text) is None
    _enviar(client, bia, "Oi!")
    _enviar(bia_nav, ana, "Tudo bem?")
    _enviar(bia_nav, ana, "Errei")
    _enviar(bia_nav, ana, "Preciso de ajuda")
    tudo_bem, errei, *_ = _mensagens(db)[2:]
    bia_nav.post(f"{URL}/mensagem/{errei.id}/apagar", data={"csrf_token": token_csrf(bia_nav)})
    assert _linha_nova(client.get(url).text) == ("2 mensagens não lidas", str(tudo_bem.id))
    # Com a conversa aberta, o que chega não traz a linha (a troca só do #mensagens).
    _enviar(bia_nav, ana, "Alô?")
    so_mensagens = {"HX-Request": "true", "HX-Target": "mensagens"}
    assert _linha_nova(client.get(url, headers=so_mensagens).text) is None

    # Com mais não lidas que as 50 do começo, a conversa abre desde um pouco antes delas.
    db.add_all(
        InternalMessage(chat_id=oi.chat_id, author_id=bia.id, body=f"Nova {n:02}")
        for n in range(60)
    )
    db.commit()
    ids = {m.body: str(m.id) for m in _mensagens(db)}
    html = client.get(url).text
    assert _linha_nova(html) == ("60 mensagens não lidas", ids["Nova 00"])
    assert "Tudo bem?<" not in html and "Preciso de ajuda<" in html and "Nova 59<" in html
    assert re.search(rf'id="mensagens"[^>]*data-desde="{errei.id}"', html)


def test_o_canal_do_grupo_e_so_de_quem_esta_nele(client: TestClient, db: Session) -> None:
    """O canal de cada grupo da organização: quem está no grupo vê, manda e lê; quem entra depois
    vê o que já foi dito, sem contar como não lida; quem sai do grupo (ou com o grupo desativado)
    deixa de ver."""
    criar_usuario(db, "ana@x.com", nome="Ana Souza", grupos={"Suporte": "member"})
    bia = criar_usuario(db, "bia@x.com", nome="Bia Lima", grupos={"Suporte": "member"})
    caio = criar_usuario(db, "caio@x.com", nome="Caio Reis")
    suporte = grupo(db, "Suporte")
    canal = f"{URL}/{suporte.public_id}"
    entrar(client, "ana@x.com")
    html = client.get(URL).text
    assert f'href="{canal}?' in html and "Canal do grupo" in html
    html = client.get(canal).text
    assert "Nenhuma mensagem no canal Suporte ainda." in html
    assert 'title="Ana Souza, Bia Lima"' in html  # as pessoas do canal, no topo

    r = _enviar(client, suporte, "Bom dia, equipe")
    assert r.status_code == 200 and "Bom dia, equipe" in r.text
    (m,) = _mensagens(db)
    chat = db.get(InternalChat, m.chat_id)
    assert chat is not None and chat.team_id == suporte.id and chat.user_a_id is None
    assert 'title="Enviada"' in client.get(canal).text

    # Bia: não lida, com quem mandou na lista e no balão; lida, a mensagem fica azul.
    bia_nav = _navegador(client, "bia@x.com")
    lista = bia_nav.get(URL).text
    assert "Ana Souza: Bom dia, equipe" in lista and "1 mensagens não lidas" in lista
    html = bia_nav.get(canal).text
    assert '<p class="pr-6 text-sm font-semibold text-teal-fg">Ana Souza</p>' in html
    assert 'title="Lida"' in client.get(canal).text

    # Quem não está no grupo não vê o canal nem as mensagens dele.
    caio_nav = _navegador(client, "caio@x.com")
    assert str(suporte.public_id) not in caio_nav.get(URL).text
    assert caio_nav.get(canal).status_code == 404
    fixar = {"csrf_token": token_csrf(caio_nav), "duracao": "86400"}
    assert caio_nav.post(f"{URL}/mensagem/{m.id}/fixar", data=fixar).status_code == 404

    # Caio entra no grupo: vê o que já foi dito, sem contar como não lida; as novas contam.
    # (A hora de agora: o now() do banco, nos testes, é o do começo do teste.)
    db.add(TeamMember(team_id=suporte.id, user_id=caio.id, added_at=datetime.now(UTC)))
    db.commit()
    lista = caio_nav.get(URL).text
    assert canal in lista and "mensagens não lidas" not in lista
    assert "Bom dia, equipe" in caio_nav.get(canal).text
    _enviar(bia_nav, suporte, "Oi, Caio")
    assert "1 mensagens não lidas" in caio_nav.get(URL).text

    # Bia sai do grupo: o canal some da lista dela, e a conversa aberta volta à lista.
    db.execute(
        delete(TeamMember).where(TeamMember.team_id == suporte.id, TeamMember.user_id == bia.id)
    )
    db.commit()
    assert str(suporte.public_id) not in bia_nav.get(URL).text
    r = bia_nav.get(canal, headers={"HX-Request": "true"})
    assert r.status_code == 404 and r.headers["HX-Redirect"] == URL

    # O grupo desativado: o canal some.
    suporte.is_active = False
    db.commit()
    assert client.get(canal).status_code == 404


def test_quem_volta_ao_grupo_conta_como_quem_entra_agora(client: TestClient, db: Session) -> None:
    """Quem sai do grupo perde o lado no canal (o gatilho da migração 0031): na volta, as mensagens
    do tempo fora não contam como não lidas, só as de depois de voltar."""
    criar_usuario(db, "ana@x.com", nome="Ana Souza", grupos={"Suporte": "member"})
    bia = criar_usuario(db, "bia@x.com", nome="Bia Lima", grupos={"Suporte": "member"})
    suporte = grupo(db, "Suporte")
    entrar(client, "ana@x.com")
    _enviar(client, suporte, "Antes de sair")
    bia_nav = _navegador(client, "bia@x.com")
    bia_nav.get(f"{URL}/{suporte.public_id}")  # lida

    db.execute(
        delete(TeamMember).where(TeamMember.team_id == suporte.id, TeamMember.user_id == bia.id)
    )
    db.commit()
    lados = select(InternalChatMember.user_id).join(
        InternalChat, InternalChat.id == InternalChatMember.chat_id
    )
    assert bia.id not in db.scalars(lados.where(InternalChat.team_id == suporte.id)).all()
    _enviar(client, suporte, "Enquanto fora")

    # (A hora de agora: o now() do banco, nos testes, é o do começo do teste.)
    db.add(TeamMember(team_id=suporte.id, user_id=bia.id, added_at=datetime.now(UTC)))
    db.commit()
    assert "mensagens não lidas" not in bia_nav.get(URL).text
    _enviar(client, suporte, "Depois de voltar")
    assert "1 mensagens não lidas" in bia_nav.get(URL).text


def test_no_canal_fica_lida_quando_todos_leem(client: TestClient, db: Session) -> None:
    """Os ticks do canal contam todas as outras pessoas dele, menos a integração do assistente
    (que não lê o canal e nem recebe a pergunta). O canal conta nas não lidas do aviso do menu,
    entra nas fixadas (com as pessoas) e na busca."""
    for email, nome in (("ana@x.com", "Ana Souza"), ("bia@x.com", "Bia Lima")):
        criar_usuario(db, email, nome=nome, grupos={"Suporte": "member"})
    caio = criar_usuario(db, "caio@x.com", nome="Caio Reis", grupos={"Suporte": "member"})
    suporte = grupo(db, "Suporte")
    papel = db.scalar(select(Role).where(Role.code == "agent"))
    hermes = User(full_name="Hermes", display_name="Hermes", role=papel, is_integration=True)
    db.add(hermes)
    db.flush()
    db.add(TeamMember(team_id=suporte.id, user_id=hermes.id))
    db.add(AgentConnection(name="Hermes", url="http://h.teste", key="k", user_id=hermes.id))
    db.commit()
    canal = f"{URL}/{suporte.public_id}"
    entrar(client, "ana@x.com")
    _enviar(client, suporte, "Reunião às três")
    assert db.scalars(select(Job)).all() == []  # o assistente não responde no canal

    bia_nav = _navegador(client, "bia@x.com")
    assert _aviso(bia_nav) == 1  # o aviso do menu (as não lidas da aba Interno)
    bia_nav.get(canal)
    assert _aviso(bia_nav) == 0
    html = client.get(canal).text
    assert 'title="Lida"' not in html and 'title="Entregue"' not in html  # falta o Caio
    caio_nav = _navegador(client, "caio@x.com")
    caio_nav.get(URL)
    assert 'title="Entregue"' in client.get(canal).text
    caio_nav.get(canal)
    html = client.get(canal).text
    assert 'title="Lida"' in html
    # A versão da conversa (a atualização pelos avisos) conta o mesmo.
    versao = html.split("?versao=", 1)[1].split("&", 1)[0]
    assert client.get(f"{canal}?versao={versao}").status_code == 204

    # Fixar o canal e reordenar junto com as pessoas.
    token = {"csrf_token": token_csrf(client)}
    client.post(f"{canal}/fixar", data=token)
    client.post(f"{URL}/{caio.public_id}/fixar", data=token)
    html = client.get(URL).text
    assert html.index("Caio Reis") < html.index(">Suporte<")
    ordem = [str(suporte.public_id), str(caio.public_id)]
    client.post(f"{URL}/fixadas/ordem", data={**token, "conversas": ordem})
    html = client.get(URL).text
    assert html.index(">Suporte<") < html.index("Caio Reis")
    assert f'data-fixada="{suporte.public_id}"' in html

    # A busca acha o canal pelo nome e a mensagem dele pelo texto.
    html = client.get(f"{URL}?q=reuniao").text
    assert "Reunião às três" in html and "Pessoas e canais" not in html
    html = client.get(f"{URL}?q=suport").text
    assert "Pessoas e canais" in html and canal in html
