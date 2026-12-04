"""As etiquetas das conversas do WhatsApp (ARCHITECTURE.md 3.15): as do número, que só os
responsáveis criam, editam e apagam; qualquer pessoa que atende o número as põe nas conversas, e
a lista filtra por elas. A etiqueta Grupos é fixa: filtra os grupos."""

import re
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from chamados.config import Settings
from chamados.modules.audit.models import AuditLog
from chamados.modules.whatsapp import service
from chamados.modules.whatsapp import tags as whatsapp_tags
from chamados.modules.whatsapp.models import (
    WhatsAppChannelManager,
    WhatsAppChat,
    WhatsAppChatTag,
    WhatsAppTag,
)
from chamados.web.whatsapp import bridge_dep
from tests.conftest import criar_usuario, entrar, token_csrf
from tests.telas.test_web_whatsapp import (
    PonteFalsa,
    _atualizar_lista,
    _avisos,
    _chega,
    _conversa,
    _escuta,
    _linhas,
    _lista,
    _msg,
    _numero,
)

JOAO = "5511888880000@s.whatsapp.net"
CLIENTE = "5511999990000@s.whatsapp.net"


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
            },
        )
        assert _avisos(escuta) == [{"canal": canal.id, "conversa": "*"}]
    assert "Cliente VIP" in client.get("/whatsapp").text


def test_a_etiqueta_fixa_grupos_filtra_os_grupos(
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
    # Na lista e no painel, não: o grupo já se vê pelo ícone.
    assert "Grupos" not in html.split("Equipe", 1)[1].split("</li>", 1)[0]
    painel = client.get(f"/whatsapp/conversa/{_conversa(db, grupo).public_id}/dados").text
    assert "Grupos" not in painel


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
    assert sorted(re.findall(r'name="antes" value="([^"]+)"', html)) == sorted(escolhidas)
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
            "antes": escolhidas,
        },
    )
    assert r.status_code == 422 and "Editar etiqueta" in r.text
    assert re.findall(r'name="conversas" value="([^"]+)" checked', r.text) == [
        str(equipe.public_id)
    ]
    assert sorted(re.findall(r'name="antes" value="([^"]+)"', r.text)) == sorted(escolhidas)
    # Desmarcar tira; a conversa de outro número é ignorada.
    client.post(
        "/whatsapp/etiquetas",
        data={
            **dados,
            "id": str(clientes.public_id),
            "nome": "Clientes",
            "cor": "pink",
            "conversas": [str(equipe.public_id), "00000000-0000-0000-0000-000000000000"],
            "antes": escolhidas,
        },
    )
    assert _lista(client, filtro=str(clientes.public_id)) == ["Equipe"]
    # Só as conversas mudaram: sem auditoria de edição.
    acoes = db.scalars(select(AuditLog.action).where(AuditLog.action.like("whatsapp_tag.%"))).all()
    assert acoes == ["whatsapp_tag.created"]
    # A lista da janela volta (o Voltar).
    html = client.get("/whatsapp/etiquetas", params={"numero": numero}).text
    assert "Clientes" in html and 'name="conversas"' not in html


def _responsavel_com_conversas(db: Session, settings: Settings) -> tuple[Any, WhatsAppChat, str]:
    """A Ana responsável pelo número, com a Maria e o João; e o `dados` dos formulários."""
    ana = criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    db.add(WhatsAppChannelManager(channel_id=canal.id, user_id=ana.id))
    db.commit()
    _chega(
        settings,
        _msg(canal, "M1", "Oi"),
        _msg(canal, "J1", "Oi", jid=JOAO, sender=JOAO, push_name="João"),
    )
    return canal, _conversa(db), str(canal.public_id)


def _tem(db: Session, tag: WhatsAppTag) -> set[str]:
    db.expire_all()
    return set(
        db.scalars(
            select(WhatsAppChat.jid)
            .join(WhatsAppChatTag, WhatsAppChatTag.chat_id == WhatsAppChat.id)
            .where(WhatsAppChatTag.tag_id == tag.id)
        )
    )


def test_salvar_na_janela_so_muda_as_conversas_mexidas(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    """A janela não tira a etiqueta das conversas que não mostra (a bloqueada) nem das que alguém
    marcou pelo painel enquanto ela estava aberta."""
    _, maria, numero = _responsavel_com_conversas(db, settings)
    entrar(client, "ana@x.com")
    dados = {"csrf_token": token_csrf(client), "numero": numero}
    client.post(
        "/whatsapp/etiquetas",
        data={**dados, "nome": "VIP", "cor": "blue", "conversas": [str(maria.public_id)]},
    )
    vip = _etiqueta(db, "VIP")
    joao = _conversa(db, JOAO)
    # A janela abre com a Maria marcada; o João ganha a etiqueta pelo painel nesse meio tempo.
    html = client.get(
        "/whatsapp/etiquetas/editar", params={"numero": numero, "id": str(vip.public_id)}
    ).text
    antes = re.findall(r'name="antes" value="([^"]+)"', html)
    assert antes == [str(maria.public_id)]
    client.post(
        f"/whatsapp/conversa/{joao.public_id}/etiquetas",
        data={"csrf_token": token_csrf(client), "etiquetas": [str(vip.public_id)]},
    )
    # E a Maria é bloqueada (sai da janela e da lista, com a etiqueta).
    db.get(WhatsAppChat, maria.id).blocked_at = datetime(2026, 11, 18, tzinfo=UTC)  # type: ignore[union-attr]
    db.commit()
    # Só renomear, com o que a janela tinha: as duas continuam com a etiqueta.
    r = client.post(
        "/whatsapp/etiquetas",
        data={
            **dados,
            "id": str(vip.public_id),
            "nome": "Cliente VIP",
            "cor": "blue",
            "conversas": antes,
            "antes": antes,
        },
    )
    assert r.status_code == 200
    assert _tem(db, vip) == {CLIENTE, JOAO}


def test_a_janela_mostra_as_mais_recentes_e_as_que_tem_a_etiqueta(
    client: TestClient,
    db: Session,
    settings: Settings,
    ponte: PonteFalsa,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, maria, numero = _responsavel_com_conversas(db, settings)
    entrar(client, "ana@x.com")
    dados = {"csrf_token": token_csrf(client), "numero": numero}
    client.post(
        "/whatsapp/etiquetas",
        data={**dados, "nome": "VIP", "cor": "blue", "conversas": [str(maria.public_id)]},
    )
    vip = _etiqueta(db, "VIP")
    # O limite da janela (tags) e o do aviso "Mostrando…" (a tela lê o da base).
    monkeypatch.setattr(whatsapp_tags, "CHATS", 1)
    monkeypatch.setattr(service, "CHATS", 1)
    # Criar: só a mais recente (o João), e o aviso de que há outras.
    html = client.get("/whatsapp/etiquetas/editar", params={"numero": numero}).text
    assert html.count('name="conversas"') == 1 and "João" in html
    assert "Mostrando 1 conversas" in html
    # Editar: a que tem a etiqueta vem antes, mesmo sendo mais antiga.
    html = client.get(
        "/whatsapp/etiquetas/editar", params={"numero": numero, "id": str(vip.public_id)}
    ).text
    assert re.findall(r'name="conversas" value="([^"]+)"', html) == [str(maria.public_id)]


def test_o_nome_repetido_ao_mesmo_tempo_e_recusado(
    client: TestClient,
    db: Session,
    settings: Settings,
    ponte: PonteFalsa,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Duas pessoas salvando o mesmo nome juntas: a conferência não vê a outra, e o índice único
    recusa a segunda (422, não 500)."""
    _, _, numero = _responsavel_com_conversas(db, settings)
    entrar(client, "ana@x.com")
    dados = {"csrf_token": token_csrf(client), "numero": numero}
    client.post("/whatsapp/etiquetas", data={**dados, "nome": "VIP", "cor": "blue"})

    async def ninguem(*_: object) -> None:
        return None

    monkeypatch.setattr(whatsapp_tags, "_tag_named", ninguem)
    r = client.post("/whatsapp/etiquetas", data={**dados, "nome": "vip", "cor": "red"})
    assert r.status_code == 422 and "Já existe uma etiqueta com este nome." in r.text
    assert 'name="numero"' in r.text  # a janela de criar, com o número
    assert len(db.scalars(select(WhatsAppTag)).all()) == 1


def test_a_janela_mostra_a_etiqueta_que_sumiu_e_quem_deixou_de_ser_responsavel(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    _, _, numero = _responsavel_com_conversas(db, settings)
    entrar(client, "ana@x.com")
    dados = {"csrf_token": token_csrf(client), "numero": numero}
    client.post("/whatsapp/etiquetas", data={**dados, "nome": "VIP", "cor": "blue"})
    vip = str(_etiqueta(db, "VIP").public_id)
    client.post(f"/whatsapp/etiquetas/{vip}/apagar", data=dados)
    # A etiqueta apagada por outra pessoa: o aviso na janela (o whatsapp.js troca no 404).
    r = client.get("/whatsapp/etiquetas/editar", params={"numero": numero, "id": vip})
    assert r.status_code == 404 and 'id="etiquetas-conteudo"' in r.text
    assert "Etiqueta não encontrada" in r.text or "data-etiqueta-aviso" in r.text
    # Quem deixou de ser responsável: o aviso, no lugar do conteúdo.
    db.execute(WhatsAppChannelManager.__table__.delete())
    db.commit()
    r = client.post("/whatsapp/etiquetas", data={**dados, "nome": "X", "cor": "red"})
    assert r.status_code == 403 and 'id="etiquetas-conteudo"' in r.text
    assert "data-etiqueta-aviso" in r.text and 'name="nome"' not in r.text


def test_mudar_as_etiquetas_atualiza_o_filtro_das_outras_telas(
    client: TestClient,
    db: Session,
    settings: Settings,
    database_url: str,
    ponte: PonteFalsa,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    canal, maria, numero = _responsavel_com_conversas(db, settings)
    entrar(client, "ana@x.com")
    dados = {"csrf_token": token_csrf(client), "numero": numero}
    client.post(
        "/whatsapp/etiquetas",
        data={**dados, "nome": "VIP", "cor": "blue", "conversas": [str(maria.public_id)]},
    )
    vip = _etiqueta(db, "VIP")
    # A tela filtrando por VIP: a atualização leva a versão das etiquetas (data-etiquetas).
    html = client.get("/whatsapp", params={"filtro": str(vip.public_id)}).text
    versao = re.search(r'data-etiquetas="(\w+)"', html)
    assert versao is not None
    url = _atualizar_lista(html) + f"&linhas={'.'.join(_linhas(html))}&etiquetas={versao.group(1)}"

    # Sem mudança, 204 sem buscar as etiquetas do número (só a do filtro).
    async def nao_busca(*_: object) -> None:
        raise AssertionError("a atualização das linhas não busca as etiquetas")

    with monkeypatch.context() as m:
        m.setattr(whatsapp_tags, "tags", nao_busca)
        assert client.get(url).status_code == 204
    # Criar e apagar avisam as telas do número, como renomear.
    with _escuta(database_url) as escuta:
        client.post("/whatsapp/etiquetas", data={**dados, "nome": "Novo", "cor": "red"})
        assert _avisos(escuta) == [{"canal": canal.id, "conversa": "*"}]
    # A versão mudou: a lista volta inteira, com o filtro de agora (a etiqueta nova no menu).
    r = client.get(url)
    assert r.status_code == 200 and r.headers.get("HX-Lista") != "linhas"
    assert 'id="filtros-whatsapp"' in r.text and "Novo" in r.text
    # Apagada a do filtro, a lista vale como Todas, e o filtro também.
    with _escuta(database_url) as escuta:
        client.post(f"/whatsapp/etiquetas/{vip.public_id}/apagar", data=dados)
        assert {"canal": canal.id, "conversa": "*"} in _avisos(escuta)
    r = client.get(url)
    assert r.status_code == 200 and "filtro=todas" in r.text and "VIP" not in r.text


def test_juntar_a_conversa_do_lid_mantem_as_etiquetas(db: Session, settings: Settings) -> None:
    canal = _numero(db)
    lid = "123@lid"
    _chega(settings, _msg(canal, "N1", "Pelo número"), _msg(canal, "L1", "Pelo LID", jid=lid))
    vip = WhatsAppTag(channel_id=canal.id, name="VIP", color="blue")
    urgente = WhatsAppTag(channel_id=canal.id, name="Urgente", color="red")
    db.add_all([vip, urgente])
    db.flush()
    db.add_all(
        [
            WhatsAppChatTag(chat_id=_conversa(db, lid).id, tag_id=vip.id),
            WhatsAppChatTag(chat_id=_conversa(db, lid).id, tag_id=urgente.id),
            WhatsAppChatTag(chat_id=_conversa(db).id, tag_id=vip.id),  # nas duas
        ]
    )
    db.commit()
    _chega(
        settings,
        {"type": "lids", "channel": str(canal.public_id), "lids": [{"lid": lid, "pn": CLIENTE}]},
    )
    assert _tem(db, vip) == {CLIENTE} and _tem(db, urgente) == {CLIENTE}


def test_a_busca_da_janela_acha_todas_e_guarda_o_que_foi_marcado(
    client: TestClient,
    db: Session,
    settings: Settings,
    ponte: PonteFalsa,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Com mais conversas que a janela mostra, a busca procura entre todas no servidor; o que a
    pessoa marcou ou desmarcou antes de buscar vai junto ao salvar."""
    _, maria, numero = _responsavel_com_conversas(db, settings)
    joao = _conversa(db, JOAO)
    entrar(client, "ana@x.com")
    dados = {"csrf_token": token_csrf(client), "numero": numero}
    client.post(
        "/whatsapp/etiquetas",
        data={**dados, "nome": "VIP", "cor": "blue", "conversas": [str(joao.public_id)]},
    )
    vip = str(_etiqueta(db, "VIP").public_id)
    monkeypatch.setattr(whatsapp_tags, "CHATS", 1)
    # A janela só mostra o João (a que tem a etiqueta); a Maria, pela busca (sem acento, parte do
    # nome ou do número).
    url = "/whatsapp/etiquetas/conversas"
    for q in ("maria", "99999"):
        r = client.post(url, data={**dados, "id": vip, "q": q})
        assert r.status_code == 200 and r.text.lstrip().startswith('<div id="etiqueta-conversas"')
        assert re.findall(r'name="conversas" value="([^"]+)"', r.text) == [str(maria.public_id)]
    assert "Nenhuma conversa encontrada." in client.post(url, data={**dados, "q": "zzz"}).text
    # Desmarcou o João e buscou a Maria: o João vai escondido, desmarcado.
    r = client.post(url, data={**dados, "id": vip, "q": "maria", "antes": [str(joao.public_id)]})
    assert re.findall(r'type="hidden" name="antes" value="([^"]+)"', r.text) == [
        str(joao.public_id)
    ]
    assert 'name="conversas" value="' + str(joao.public_id) not in r.text
    # Marcou a Maria (na busca) e buscou o João: a Maria vai escondida, marcada.
    r = client.post(
        url,
        data={**dados, "id": vip, "q": "joão", "conversas": [str(maria.public_id)]},
    )
    assert f'type="hidden" name="conversas" value="{maria.public_id}"' in r.text
    # Salvar com a lista da busca e o que ficou escondido: a Maria ganha, o João perde.
    client.post(
        "/whatsapp/etiquetas",
        data={
            **dados,
            "id": vip,
            "nome": "VIP",
            "cor": "blue",
            "q": "maria",
            "conversas": [str(maria.public_id)],
            "antes": [str(joao.public_id)],
        },
    )
    assert _tem(db, _etiqueta(db, "VIP")) == {CLIENTE}


def test_a_lista_e_a_conversa_nao_buscam_as_etiquetas_a_parte(
    client: TestClient,
    db: Session,
    settings: Settings,
    ponte: PonteFalsa,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """As etiquetas de cada linha e as do número (o filtro) vêm nas consultas da lista e da
    conversa aberta, sem outra."""
    _, maria, numero = _responsavel_com_conversas(db, settings)
    entrar(client, "ana@x.com")
    dados = {"csrf_token": token_csrf(client), "numero": numero}
    client.post(
        "/whatsapp/etiquetas",
        data={**dados, "nome": "VIP", "cor": "blue", "conversas": [str(maria.public_id)]},
    )

    async def nao_busca(*_: object) -> None:
        raise AssertionError("as etiquetas vêm na consulta da lista")

    monkeypatch.setattr(whatsapp_tags, "tags", nao_busca)
    monkeypatch.setattr(whatsapp_tags, "chat_tags", nao_busca)
    html = client.get("/whatsapp").text
    assert "Gerenciar etiquetas" in html
    assert "VIP" in html.split("Maria Cliente", 1)[1].split("</li>", 1)[0]
    trecho = client.get(
        f"/whatsapp/conversa/{maria.public_id}",
        headers={"HX-Request": "true", "HX-Target": "conversa"},
    ).text
    assert 'id="filtros-whatsapp"' in trecho and "Gerenciar etiquetas" in trecho
    assert re.search(r'data-etiquetas="\w+"', trecho)
