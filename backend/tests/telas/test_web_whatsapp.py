"""Chat do WhatsApp: os números na administração (/admin/whatsapp), as conversas (/whatsapp), o
envio com o nome de quem respondeu e o que chega da ponte. A ponte é falsa (PonteFalsa)."""

import json
import os
import re
import subprocess
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session

from chamados.config import Settings
from chamados.modules.audit.models import AuditLog
from chamados.modules.clients.models import Client
from chamados.modules.identity.models import ApiToken, User
from chamados.modules.jobs import worker
from chamados.modules.jobs.models import Job
from chamados.modules.organization.models import TeamMember
from chamados.modules.whatsapp import channels as whatsapp_channels
from chamados.modules.whatsapp import ingest as whatsapp_ingest
from chamados.modules.whatsapp import messages as whatsapp_messages
from chamados.modules.whatsapp import push
from chamados.modules.whatsapp.bridge import DOWN, REFUSED, Bridge, BridgeError, media_dir
from chamados.modules.whatsapp.models import (
    WhatsAppBroadcast,
    WhatsAppChannel,
    WhatsAppChannelManager,
    WhatsAppChat,
    WhatsAppGif,
    WhatsAppMessage,
    WhatsAppMute,
    WhatsAppPin,
    WhatsAppUnread,
)
from chamados.web.whatsapp import bridge_dep
from tests.apoio import registrar, rodar
from tests.conftest import (
    consultas,
    criar_cliente,
    criar_usuario,
    entrar,
    grupo,
    outra_sessao,
    token_csrf,
)

CLIENTE = "5511999990000@s.whatsapp.net"
GRUPO_WA = "120363000000000000@g.us"


class PonteFalsa(Bridge):
    def __init__(self) -> None:
        super().__init__(socket=None)  # type: ignore[arg-type]
        self.fora = False
        self.estado: dict[uuid.UUID, dict[str, Any]] = {}
        self.enviadas: list[tuple[uuid.UUID, str, str, str]] = []
        self.extras: list[dict[str, Any]] = []  # a respondida e se vai encaminhada
        self.outros: list[dict[str, Any]] = []  # localizações e contatos
        self.apagadas: list[tuple[str, str]] = []  # apagadas para todos (jid, id)
        self.editadas: list[tuple[str, str]] = []  # editadas (id, texto novo)
        self.reacoes: list[tuple[str, dict[str, Any], str]] = []  # (jid, a mensagem, o emoji)
        self.fixadas: list[tuple[str, dict[str, Any], int]] = []  # (jid, a mensagem, o prazo)
        self.midias: list[dict[str, Any]] = []
        self.iniciados: list[uuid.UUID] = []
        self.desconectados: list[uuid.UUID] = []
        self.fotos: list[tuple[uuid.UUID, list[str]]] = []
        self.dados: dict[str, Any] = {}
        self.renomeados: list[tuple[str, str]] = []
        self.adicionar: dict[str, str] = {}
        self.fotos_do_grupo: list[tuple[str, bytes]] = []
        self.media = Path()
        self.participantes: list[tuple[str, list[str], str]] = []  # (grupo, quem, ação)
        self.resposta_participantes = "200"
        self.descricoes: list[tuple[str, str]] = []
        self.convites: list[tuple[str, bool]] = []  # (grupo, redefinir)
        self.convites_enviados: list[tuple[str, str, str, int]] = []
        self.saidas: list[str] = []
        self.no_whatsapp: dict[str, str] = {}  # o número digitado → o jid no WhatsApp
        self.criados: list[tuple[str, list[str]]] = []  # (nome, números)
        self.criar: dict[str, str] = {}  # o status de cada número ao criar o grupo
        self.recusa_foto = False
        self.original: bytes | None = None  # a foto original que a ponte baixa (None: sem foto)
        self.originais: list[str] = []  # de quem a ponte baixou a original

    def _confere(self) -> None:
        if self.fora:
            raise BridgeError(DOWN)

    async def channels(self) -> dict[uuid.UUID, dict[str, Any]]:
        self._confere()
        return self.estado

    async def start(self, channel: uuid.UUID) -> dict[str, Any]:
        self._confere()
        self.iniciados.append(channel)
        return {"state": "pairing"}

    async def logout(self, channel: uuid.UUID) -> None:
        self._confere()
        self.desconectados.append(channel)

    async def send_text(
        self, channel: uuid.UUID, jid: str, text: str, wa_id: str, **extra: Any
    ) -> None:
        self._confere()
        self.enviadas.append((channel, jid, text, wa_id))
        self.extras.append(extra)

    async def send_location(self, channel: uuid.UUID, jid: str, wa_id: str, **dados: Any) -> None:
        self._confere()
        self.outros.append({"tipo": "location", "jid": jid, **dados})

    async def send_contact(self, channel: uuid.UUID, jid: str, wa_id: str, **dados: Any) -> None:
        self._confere()
        self.outros.append({"tipo": "contact", "jid": jid, **dados})

    async def edit(self, channel: uuid.UUID, jid: str, wa_id: str, text: str) -> None:
        self._confere()
        self.editadas.append((wa_id, text))

    async def revoke(self, channel: uuid.UUID, jid: str, wa_id: str) -> None:
        self._confere()
        self.apagadas.append((jid, wa_id))

    async def react(
        self, channel: uuid.UUID, jid: str, target: dict[str, Any], emoji: str, wa_id: str
    ) -> None:
        self._confere()
        self.reacoes.append((jid, target, emoji))

    async def pin(
        self, channel: uuid.UUID, jid: str, target: dict[str, Any], seconds: int, wa_id: str
    ) -> None:
        self._confere()
        self.fixadas.append((jid, target, seconds))

    async def send_media(self, channel: uuid.UUID, jid: str, **dados: Any) -> None:
        self._confere()
        self.midias.append({"channel": channel, "jid": jid, **dados})

    async def avatars(self, channel: uuid.UUID, jids: list[str]) -> None:
        self._confere()
        self.fotos.append((channel, jids))

    async def info(self, channel: uuid.UUID, jid: str) -> dict[str, Any]:
        self._confere()
        return self.dados

    async def group_subject(self, channel: uuid.UUID, jid: str, subject: str) -> None:
        self._confere()
        self.renomeados.append((jid, subject))

    async def group_add(
        self, channel: uuid.UUID, jid: str, phones: list[str]
    ) -> list[dict[str, Any]]:
        self._confere()
        return [
            {
                "jid": f"{p}@s.whatsapp.net",
                "status": self.adicionar.get(p, "200"),
                # A privacidade barrou: o convite para mandar.
                "invite": {"code": f"cod{p[-4:]}", "expiration": 1767225600}
                if self.adicionar.get(p) == "403"
                else None,
            }
            for p in phones
        ]

    async def group_participants(
        self, channel: uuid.UUID, jid: str, participants: list[str], action: str
    ) -> list[dict[str, Any]]:
        self._confere()
        self.participantes.append((jid, participants, action))
        return [{"jid": p, "status": self.resposta_participantes} for p in participants]

    async def group_description(self, channel: uuid.UUID, jid: str, description: str) -> None:
        self._confere()
        self.descricoes.append((jid, description))

    async def group_invite(self, channel: uuid.UUID, jid: str, *, reset: bool = False) -> str:
        self._confere()
        self.convites.append((jid, reset))
        return "NovoCodigo" if reset else "Codigo123"

    async def group_invite_send(
        self, channel: uuid.UUID, jid: str, phone: str, code: str, expiration: int
    ) -> None:
        self._confere()
        self.convites_enviados.append((jid, phone, code, expiration))

    async def group_leave(self, channel: uuid.UUID, jid: str) -> None:
        self._confere()
        self.saidas.append(jid)

    async def group_picture(self, channel: uuid.UUID, jid: str, path: str) -> None:
        self._confere()
        if self.recusa_foto:
            raise BridgeError(REFUSED)
        self.fotos_do_grupo.append((jid, (self.media / path).read_bytes()))

    async def avatar_full(self, channel: uuid.UUID, jid: str) -> str | None:
        self._confere()
        self.originais.append(jid)
        if self.original is None:
            return None
        relative = f"avatars/c/{jid.split('@')[0]}.full.jpg"
        (self.media / relative).parent.mkdir(parents=True, exist_ok=True)
        (self.media / relative).write_bytes(self.original)
        return relative

    async def lookup(self, channel: uuid.UUID, phone: str) -> str | None:
        self._confere()
        return self.no_whatsapp.get(phone)

    async def group_create(
        self, channel: uuid.UUID, subject: str, phones: list[str]
    ) -> dict[str, Any]:
        self._confere()
        self.criados.append((subject, phones))
        results = [
            {
                "phone": p,
                "status": self.criar.get(p, "200"),
                "invite": {"code": f"cod{p[-4:]}", "expiration": 1767225600}
                if self.criar.get(p) == "403"
                else None,
            }
            for p in phones
        ]
        tem = any(r["status"] != "404" for r in results)
        return {"jid": GRUPO_WA if tem else None, "subject": subject, "results": results}


@pytest.fixture
def ponte(client: TestClient) -> Iterator[PonteFalsa]:
    falsa = PonteFalsa()
    client.app.dependency_overrides[bridge_dep] = lambda: falsa  # type: ignore[attr-defined]
    yield falsa
    client.app.dependency_overrides.pop(bridge_dep)  # type: ignore[attr-defined]


def _numero(db: Session, nome_grupo: str = "Suporte", **extra: Any) -> WhatsAppChannel:
    canal = WhatsAppChannel(name="Suporte", team_id=grupo(db, nome_grupo).id, **extra)
    db.add(canal)
    db.commit()
    return canal


def _chega(settings: Settings, *eventos: dict[str, Any]) -> None:
    async def gravar(sm: async_sessionmaker[AsyncSession]) -> None:
        async with sm() as s:
            await whatsapp_ingest.ingest(s, list(eventos), media_dir(settings))

    rodar(settings, gravar)


def _msg(canal: WhatsAppChannel, wa_id: str, texto: str | None, **extra: Any) -> dict[str, Any]:
    return {
        "type": "message",
        "channel": str(canal.public_id),
        "id": wa_id,
        "jid": CLIENTE,
        "from_me": False,
        "sender": CLIENTE,
        "push_name": "Maria Cliente",
        "ts": int(datetime(2026, 11, 18, 13, 0, tzinfo=UTC).timestamp()),
        "kind": "text",
        "text": texto,
        **extra,
    }


def _conversa(db: Session, jid: str = CLIENTE) -> WhatsAppChat:
    db.expire_all()
    chat = db.scalar(select(WhatsAppChat).where(WhatsAppChat.jid == jid))
    assert chat is not None
    return chat


def _nao_lidas(db: Session, chat: WhatsAppChat) -> dict[str | None, int]:
    """As não lidas da conversa de cada pessoa, pelo e-mail."""
    db.expire_all()
    linhas = db.execute(
        select(User.email, WhatsAppUnread.count)
        .join(User, User.id == WhatsAppUnread.user_id)
        .where(WhatsAppUnread.chat_id == chat.id)
    )
    return {email: n for email, n in linhas}


def _le_tudo(db: Session, chat: WhatsAppChat) -> None:
    """A conversa lida por todos."""
    db.execute(delete(WhatsAppUnread).where(WhatsAppUnread.chat_id == chat.id))
    db.commit()


# Administração ---------------------------------------------------------------------------------


def test_admin_cadastra_o_numero_escolhe_os_responsaveis_e_conecta(
    client: TestClient, db: Session, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    ana = criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    caio = criar_usuario(db, "caio@x.com", nome="Caio", grupos={"Infra": "member"})
    suporte = str(grupo(db, "Suporte").public_id)
    entrar(client, "adm@x.com")

    assert 'href="/admin/whatsapp"' in client.get("/admin/tokens").text  # Integrações
    assert "Nenhum número cadastrado." in client.get("/admin/whatsapp").text

    r = client.post(
        "/admin/whatsapp",
        data={"csrf_token": token_csrf(client), "nome": "Suporte", "grupo": suporte},
    )
    assert r.status_code == 200, r.text  # o redirecionamento leva à tela do número
    canal = db.scalar(select(WhatsAppChannel))
    assert canal is not None and canal.state == "new"
    assert f"/admin/whatsapp/{canal.public_id}/conectar" in r.text

    url = f"/admin/whatsapp/{canal.public_id}"
    dados = {"csrf_token": token_csrf(client), "nome": "Suporte 2", "grupo": suporte}
    r = client.post(url, data={**dados, "responsaveis": [str(caio.public_id)]})
    assert r.status_code == 422
    assert "Os responsáveis precisam ser membros do grupo." in r.text

    r = client.post(url, data={**dados, "responsaveis": [str(ana.public_id)]})
    assert r.status_code == 200
    db.expire_all()
    assert canal.name == "Suporte 2" and canal.sign_messages is False  # sem o campo marcado
    responsaveis = select(WhatsAppChannelManager.user_id).where(
        WhatsAppChannelManager.channel_id == canal.id
    )
    assert db.scalars(responsaveis).all() == [ana.id]
    # Salvar de novo com a mesma pessoa não troca nada (nem viola a chave).
    client.post(url, data={**dados, "responsaveis": [str(ana.public_id)], "assinar": "1"})
    db.expire_all()
    assert canal.sign_messages is True
    assert db.scalars(select(WhatsAppChannelManager)).all()[0].user_id == ana.id

    # Conectar: a ponte gera o QR code, que a tela mostra enquanto o pareamento não termina.
    client.post(url + "/conectar", data={"csrf_token": token_csrf(client)})
    assert ponte.iniciados == [canal.public_id]
    ponte.estado = {canal.public_id: {"state": "pairing", "qr_svg": "<svg id='qr'></svg>"}}
    html = client.get(url).text
    assert "<svg id='qr'></svg>" in html and 'hx-trigger="every 2s"' in html

    ponte.estado = {canal.public_id: {"state": "connected", "qr_svg": None}}
    html = client.get(url).text
    assert "Conectado" in html and "every 2s" not in html
    client.post(url + "/desconectar", data={"csrf_token": token_csrf(client)})
    assert ponte.desconectados == [canal.public_id]
    db.expire_all()
    assert canal.state == "logged_out"

    acoes = db.scalars(
        select(AuditLog.action)
        .where(AuditLog.target_type == "whatsapp_channel")
        .order_by(AuditLog.id)
    )
    assert list(acoes) == [
        "whatsapp_channel.created",
        "whatsapp_channel.updated",
        "whatsapp_channel.updated",
        "whatsapp_channel.disconnected",
    ]


def test_passkey_exigida_e_numero_parado_na_ponte(
    client: TestClient, db: Session, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    canal = _numero(db, state="pairing")
    entrar(client, "adm@x.com")
    url = f"/admin/whatsapp/{canal.public_id}"
    # A ponte reiniciou e o pareamento ficou pela metade: a tela oferece o Conectar de novo.
    html = client.get(url).text
    assert "Não conectado" in html and "every 2s" not in html
    ponte.estado = {canal.public_id: {"state": "passkey_required", "qr_svg": None}}
    html = client.get(url).text
    assert "Exige passkey" in html and "Chaves de acesso" in html and "Tentar de novo" in html


def test_passkey_exigida_fica_guardada_para_quando_a_ponte_cair(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    canal = _numero(db, state="pairing")
    evento = {"type": "connection", "channel": str(canal.public_id), "state": "passkey_required"}
    _chega(settings, evento)
    db.expire_all()
    assert canal.state == "passkey_required"
    entrar(client, "adm@x.com")
    ponte.fora = True
    assert "Exige passkey" in client.get(f"/admin/whatsapp/{canal.public_id}").text


def test_sem_a_ponte_a_tela_avisa(client: TestClient, db: Session, ponte: PonteFalsa) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    canal = _numero(db)
    entrar(client, "adm@x.com")
    ponte.fora = True
    aviso = "A ponte do WhatsApp não está rodando"
    assert aviso in client.get("/admin/whatsapp").text
    assert aviso in client.get(f"/admin/whatsapp/{canal.public_id}").text
    r = client.post(
        f"/admin/whatsapp/{canal.public_id}/conectar", data={"csrf_token": token_csrf(client)}
    )
    assert aviso in r.text


def test_excluir_o_numero_leva_as_conversas_os_arquivos_e_o_alcance_dos_tokens(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    adm = criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    canal = _numero(db, phone="5511988887777")
    outro = _numero(db, "Vendas")
    _chega(
        settings,
        _msg(canal, "M1", "Oi"),
        _msg(canal, "G1", "Oi", jid=GRUPO_WA, chat_name="ACME"),
        _msg(outro, "M2", "Oi"),
    )
    grupo_wa = _conversa(db, GRUPO_WA)
    # O cliente fala com os dois números: a conversa deste (o `_conversa` pegaria qualquer uma).
    do_cliente = db.scalars(
        select(WhatsAppChat).where(WhatsAppChat.jid == CLIENTE, WhatsAppChat.channel_id == canal.id)
    ).one()
    token = ApiToken(
        user_id=adm.id,
        name="IA",
        token_hash="h",  # noqa: S106 (não é senha)
        whatsapp_channels=[canal.public_id, outro.public_id],
        whatsapp_chats="selected",
        whatsapp_groups=[grupo_wa.public_id],
    )
    db.add(token)
    db.commit()
    media = media_dir(settings)
    pastas = [
        media / "in" / str(canal.public_id),
        media / "gifs" / str(canal.public_id),
        media / "out" / str(grupo_wa.public_id),
        media / "out" / str(do_cliente.public_id),
    ]
    for pasta in pastas:
        pasta.mkdir(parents=True)
        (pasta / "arquivo").write_bytes(b"x")
    entrar(client, "adm@x.com")
    html = client.get("/admin/whatsapp").text
    assert f'action="/admin/whatsapp/{canal.public_id}/excluir"' in html
    url = f"/admin/whatsapp/{canal.public_id}/excluir"
    canal_id, canal_uuid = canal.id, canal.public_id

    # Sem a ponte, não exclui: ela religaria o número ao reiniciar.
    ponte.fora = True
    r = client.post(url, data={"csrf_token": token_csrf(client)})
    assert "A ponte do WhatsApp não está rodando" in r.text
    assert db.get(WhatsAppChannel, canal_id) is not None

    ponte.fora = False
    r = client.post(url, data={"csrf_token": token_csrf(client)})
    assert "Número excluído." in r.text
    assert ponte.desconectados == [canal_uuid]
    db.expire_all()
    assert db.get(WhatsAppChannel, canal_id) is None
    assert db.scalars(select(WhatsAppChat.jid)).all() == [CLIENTE]  # só a do outro número
    assert db.scalar(select(func.count()).select_from(WhatsAppMessage)) == 1
    assert token.whatsapp_channels == [outro.public_id] and token.whatsapp_groups == []
    assert not any(p.exists() for p in pastas)
    antes = db.scalar(select(AuditLog.before).where(AuditLog.action == "whatsapp_channel.deleted"))
    assert antes is not None and antes["phone"] == "5511988887777"


def test_agente_nao_administra_os_numeros(client: TestClient, db: Session) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    entrar(client, "ana@x.com")
    assert 'href="/admin/whatsapp"' not in client.get("/chamados").text
    assert client.get("/admin/whatsapp").status_code == 403
    assert client.get(f"/admin/whatsapp/{canal.public_id}").status_code == 403


# Conversas -------------------------------------------------------------------------------------


def test_mensagens_que_chegam_aparecem_para_o_grupo_do_numero(
    client: TestClient, db: Session, settings: Settings
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    criar_usuario(db, "caio@x.com", nome="Caio", grupos={"Infra": "member"})
    canal = _numero(db)
    _chega(
        settings,
        _msg(canal, "M1", "Bom dia, a impressora parou"),
        _msg(canal, "M1", "Bom dia, a impressora parou"),  # a ponte entregou de novo
        _msg(canal, "M2", "Alguém aí?"),
        _msg(canal, "H1", "Mensagem antiga", history=True, ts=1),
        {
            "type": "connection",
            "channel": str(canal.public_id),
            "state": "connected",
            "phone": "5511",
        },
        {"type": "message", "channel": str(uuid.uuid4()), "id": "X", "jid": CLIENTE},  # outro
    )
    chat = _conversa(db)
    assert chat.name == "Maria Cliente"
    assert _nao_lidas(db, chat) == {"ana@x.com": 2}  # o histórico não conta; o Caio não vê
    assert db.scalar(select(WhatsAppChannel.state)) == "connected"
    assert len(db.scalars(select(WhatsAppMessage)).all()) == 3

    entrar(client, "ana@x.com")
    html = client.get("/whatsapp").text
    assert "Maria Cliente" in html and "Alguém aí?" in html
    assert "2 mensagens não lidas" in html

    html = client.get(f"/whatsapp/conversa/{chat.public_id}").text
    assert html.index("Mensagem antiga") < html.index("Bom dia, a impressora parou")
    assert _nao_lidas(db, chat) == {}  # abrir a conversa lê as mensagens

    # De outro grupo: não vê o número nem a conversa.
    caio = TestClient(client.app)
    caio.portal = client.portal
    entrar(caio, "caio@x.com")
    # Sem número nos grupos dela, a tela abre no chat interno.
    r = caio.get("/whatsapp", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/whatsapp/interno"
    assert caio.get(f"/whatsapp/conversa/{chat.public_id}").status_code == 403


def _versao(html: str) -> str:
    # A do trecho que se atualiza (o menu do usuário repete o endereço pedido, com a antiga).
    achou = re.search(r'hx-get="/whatsapp/conversa/[^"?]+\?versao=([0-9-]+)&amp;', html)
    assert achou is not None
    return achou.group(1)


def test_a_conversa_aberta_so_atualiza_quando_algo_muda(
    client: TestClient, db: Session, settings: Settings
) -> None:
    """Mensagem nova, tick novo ou arquivo baixado: a tela troca; sem mudança, 204."""
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(
        settings,
        _msg(canal, "M1", "Primeira"),
        _msg(canal, "N1", "Nossa", from_me=True, sender=None),
        _msg(canal, "F1", None, kind="image", mime="image/jpeg"),
    )
    chat = _conversa(db)
    entrar(client, "ana@x.com")
    url = f"/whatsapp/conversa/{chat.public_id}"
    versao = _versao(client.get(url).text)
    assert client.get(url, params={"versao": versao}).status_code == 204

    _chega(settings, _msg(canal, "M2", "Segunda"))
    r = client.get(url, params={"versao": versao})
    assert r.status_code == 200 and "Segunda" in r.text
    versao = _versao(r.text)

    # O aviso vem pelo LID do contato, e a conversa está guardada pelo número: acha pelo id.
    status = {"type": "status", "channel": str(canal.public_id), "jid": "123@lid", "id": "N1"}
    _chega(settings, {**status, "status": "read"})
    r = client.get(url, params={"versao": versao})
    assert r.status_code == 200 and "Lida" in r.text
    versao = _versao(r.text)
    # O "entregue" atrasado não volta o tick.
    _chega(settings, {**status, "status": "delivered"})
    assert client.get(url, params={"versao": versao}).status_code == 204
    # A confirmação de uma mensagem do contato não vira tick.
    _chega(settings, {**status, "id": "M1", "status": "read"})
    assert (
        db.scalar(select(WhatsAppMessage.status).where(WhatsAppMessage.wa_id == "M1")) == "received"
    )

    media = settings.whatsapp_dir / "media"
    (media / "in" / "c").mkdir(parents=True)
    (media / "in" / "c" / "F1").write_bytes(b"\xff\xd8foto")
    _chega(
        settings,
        {
            "type": "media",
            "channel": str(canal.public_id),
            "jid": CLIENTE,
            "id": "F1",
            "path": "in/c/F1",
            "mime": "image/jpeg",
            "size": 6,
        },
    )
    r = client.get(url, params={"versao": versao})
    assert r.status_code == 200
    foto = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.wa_id == "F1"))
    assert foto is not None and f'<img src="{url}/arquivo/{foto.id}"' in r.text
    arquivo = client.get(f"{url}/arquivo/{foto.id}")
    assert arquivo.status_code == 200 and arquivo.content == b"\xff\xd8foto"
    assert arquivo.headers["content-type"] == "image/jpeg"
    assert arquivo.headers["content-disposition"].startswith("inline")
    # O Baixar (no menu da mensagem e sobre a foto) baixa até a foto.
    assert f'data-msg-baixar="{url}/arquivo/{foto.id}?baixar=1"' in r.text
    baixada = client.get(f"{url}/arquivo/{foto.id}", params={"baixar": 1})
    assert baixada.content == b"\xff\xd8foto"
    assert baixada.headers["content-disposition"].startswith("attachment")
    # A foto não tem nome: baixa com o do arquivo salvo e a extensão do tipo.
    assert 'filename="F1.jpg"' in baixada.headers["content-disposition"]
    assert 'id="ver-foto"' in r.text
    assert f'data-ver-foto="{url}/arquivo/{foto.id}?baixar=1"' in r.text


def _desde(html: str) -> str | None:
    achou = re.search(r'id="mensagens"[^>]*data-desde="(\d+)"', html)
    return achou.group(1) if achou else None


def _anteriores(html: str) -> tuple[str, str] | None:
    """O pedido das anteriores no topo: a mais antiga da tela e quantas."""
    achou = re.search(
        r'data-anteriores hx-get="[^"?]+\?anteriores=(\d+)&amp;quantas=(\d+)&amp;', html
    )
    return (achou.group(1), achou.group(2)) if achou else None


def test_abre_com_50_e_o_topo_carrega_mais_100(
    client: TestClient, db: Session, settings: Settings
) -> None:
    """A conversa abre com as últimas 50 (as anteriores só pela rolagem, sem pedir logo ao abrir);
    o topo pede mais 100 antes da mais antiga da tela, e a atualização, com a mais antiga da tela
    (HX-Desde), não as tira."""
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    inicio = int(datetime(2026, 11, 1, 12, 0, tzinfo=UTC).timestamp())
    _chega(
        settings,
        *(_msg(canal, f"W{n:03}", f"Msg {n:03}", ts=inicio + 60 * n) for n in range(250)),
    )
    chat = _conversa(db)
    _le_tudo(db, chat)  # sem não lidas: a conversa não carrega até a primeira delas

    def id_de(n: int) -> str:
        return str(db.scalar(select(WhatsAppMessage.id).where(WhatsAppMessage.wa_id == f"W{n:03}")))

    entrar(client, "ana@x.com")
    url = f"/whatsapp/conversa/{chat.public_id}"
    so_mensagens = {"HX-Request": "true", "HX-Target": "mensagens"}
    html = client.get(url).text
    assert "Msg 249<" in html and "Msg 200<" in html and "Msg 199<" not in html
    assert _anteriores(html) == (id_de(200), "100") and _desde(html) is None

    r = client.get(url, params={"anteriores": id_de(200), "quantas": 100}, headers=so_mensagens)
    assert "Msg 100<" in r.text and "Msg 099<" not in r.text and "Msg 249<" in r.text
    assert _desde(r.text) == id_de(100) and _anteriores(r.text) == (id_de(100), "100")
    # Mais que 100 de uma vez, não.
    r = client.get(url, params={"anteriores": id_de(200), "quantas": 5000}, headers=so_mensagens)
    assert "Msg 100<" in r.text and "Msg 099<" not in r.text
    r = client.get(url, params={"anteriores": id_de(100), "quantas": 100}, headers=so_mensagens)
    assert "Msg 000<" in r.text and "Msg 249<" in r.text
    assert _desde(r.text) == id_de(0) and _anteriores(r.text) is None

    # A atualização com a mais antiga da tela: sem mudança, 204; com mensagem nova, todas.
    versao = _versao(r.text)
    desde = {**so_mensagens, "HX-Desde": id_de(0)}
    assert client.get(url, params={"versao": versao}, headers=desde).status_code == 204
    _chega(settings, _msg(canal, "W250", "Msg 250", ts=inicio + 60 * 250))
    r = client.get(url, params={"versao": versao}, headers=desde)
    assert r.status_code == 200 and "Msg 000<" in r.text and "Msg 250<" in r.text
    assert _desde(r.text) == id_de(0)
    # Sem o cabeçalho (a conversa aberta de novo), as últimas 50.
    r = client.get(url, params={"versao": versao}, headers=so_mensagens)
    assert "Msg 201<" in r.text and "Msg 200<" not in r.text and _desde(r.text) is None
    # A mensagem de outra conversa não vale como a mais antiga da tela.
    r = client.get(url, params={"anteriores": "999999999"}, headers=so_mensagens)
    assert r.status_code == 200 and "Msg 200<" not in r.text


def test_o_lid_com_o_numero_conhecido_junta_a_conversa(db: Session, settings: Settings) -> None:

    ana = criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    lid, outro_lid = "123@lid", "456@lid"
    _chega(
        settings,
        _msg(canal, "N1", "Pelo número"),
        _msg(
            canal,
            "L1",
            "Pelo LID",
            jid=lid,
            sender=lid,
            ts=int(datetime(2026, 11, 18, 14, 0, tzinfo=UTC).timestamp()),
        ),
        _msg(canal, "N1", "Pelo número", jid=lid, sender=lid),  # a mesma, nas duas
        _msg(canal, "S1", "Só pelo LID", jid=outro_lid, sender=outro_lid, push_name="Pedro"),
    )
    pares = [
        {"lid": lid, "pn": CLIENTE},
        {"lid": outro_lid, "pn": "5511777770000@s.whatsapp.net"},
        {"lid": "789@lid", "pn": "5511666660000@s.whatsapp.net"},  # sem conversa: nada muda
    ]
    db.add(WhatsAppPin(user_id=ana.id, chat_id=_conversa(db, lid).id, position=0))
    db.commit()
    _chega(settings, {"type": "lids", "channel": str(canal.public_id), "lids": pares})
    db.expire_all()
    conversas = {c.jid: c for c in db.scalars(select(WhatsAppChat))}
    assert set(conversas) == {CLIENTE, "5511777770000@s.whatsapp.net"}
    maria = conversas[CLIENTE]
    textos = db.scalars(
        select(WhatsAppMessage.body)
        .where(WhatsAppMessage.chat_id == maria.id)
        .order_by(WhatsAppMessage.sent_at)
    ).all()
    assert textos == ["Pelo número", "Pelo LID"]
    # As não lidas das duas somam (a repetida tinha contado na do LID).
    assert _nao_lidas(db, maria) == {"ana@x.com": 3}
    assert maria.last_message_at == datetime(2026, 11, 18, 14, 0, tzinfo=UTC)
    assert conversas["5511777770000@s.whatsapp.net"].name == "Pedro"
    # A fixada pela conversa do LID continua fixada, agora na do número.
    assert db.scalars(select(WhatsAppPin.chat_id)).all() == [maria.id]


def test_nomes_no_meio_do_lote_valem_para_as_mensagens_seguintes(
    db: Session, settings: Settings
) -> None:
    """A conversa lida no começo do lote vê o nome que chegou depois (o pushName não o troca)."""
    canal = _numero(db)
    nomes = [{"jid": CLIENTE, "name": "Maria"}, {"jid": CLIENTE, "name": "Maria Silva"}]
    _chega(
        settings,
        _msg(canal, "M1", "Enviada pelo celular", from_me=True),  # sem nome: é nossa
        {"type": "names", "channel": str(canal.public_id), "names": nomes},
        _msg(canal, "M2", "Oi", push_name="Maria Cliente"),
    )
    assert _conversa(db).name == "Maria Silva"


def test_o_lid_bloqueado_continua_bloqueado_ao_juntar(db: Session, settings: Settings) -> None:
    """A conversa do LID bloqueada (ou com nome de exibição, o cliente escolhido pelo responsável
    e a última resposta automática) não perde isso na do número."""
    canal = _numero(db)
    lid = "123@lid"
    _chega(settings, _msg(canal, "N1", "Pelo número"), _msg(canal, "L1", "Pelo LID", jid=lid))
    ana = criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    padaria_id = uuid.UUID(criar_cliente(db, "Padaria", "11222333000181"))
    padaria = db.scalar(select(Client).where(Client.public_id == padaria_id))
    assert padaria is not None
    respondida = datetime(2026, 11, 18, 15, 30, tzinfo=UTC)
    pelo_numero = _conversa(db)
    pelo_lid = _conversa(db, lid)
    pelo_lid.blocked_at = datetime(2026, 11, 18, 15, 0, tzinfo=UTC)
    pelo_lid.blocked_by_id = ana.id
    pelo_lid.display_name = "Maria (golpe)"
    pelo_lid.client_id = padaria.id
    pelo_lid.auto_replied_at = respondida
    pelo_numero.auto_replied_at = respondida - timedelta(hours=1)
    db.commit()
    _chega(
        settings,
        {"type": "lids", "channel": str(canal.public_id), "lids": [{"lid": lid, "pn": CLIENTE}]},
    )
    maria = _conversa(db)
    assert maria.blocked_at is not None and maria.blocked_by_id == ana.id
    assert maria.display_name == "Maria (golpe)" and _nao_lidas(db, maria) == {}
    # O cliente escolhido (o que a assistente de IA pode citar) e a pausa da resposta automática
    # (a mais recente das duas) passam para a do número.
    assert maria.client_id == padaria.id and maria.auto_replied_at == respondida


def test_abas_todas_e_nao_lidas_com_a_ordem(
    client: TestClient, db: Session, settings: Settings
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    outro = "5511888880000@s.whatsapp.net"
    _chega(
        settings,
        _msg(canal, "M1", "Mensagem da Maria"),
        _msg(canal, "M2", "Mensagem do João", jid=outro, sender=outro, push_name="João"),
    )
    _le_tudo(db, _conversa(db, outro))
    entrar(client, "ana@x.com")
    html = client.get("/whatsapp").text
    assert "+55" not in html.split('id="lista-conversas"')[0]  # o número saiu do topo
    assert "Maria Cliente" in html and "João" in html
    nao_lidas = client.get("/whatsapp", params={"filtro": "nao_lidas"}).text
    assert "Maria Cliente" in nao_lidas and "João" not in nao_lidas
    assert "Lidas<" not in html  # a aba Lidas saiu
    # A João chegou por último: em cima por padrão; com a ordem invertida, embaixo.
    assert html.index("João") < html.index("Maria Cliente")
    assert "Mais recentes primeiro" in html and "filtro=todas&amp;ordem=antigas" in html
    antigas = client.get("/whatsapp", params={"ordem": "antigas"}).text
    assert antigas.index("Maria Cliente") < antigas.index("João")
    assert "Mais antigas primeiro" in antigas
    # Aberta, a conversa fica lida e sai da aba Não lidas na hora.
    maria = _conversa(db)
    html = client.get(f"/whatsapp/conversa/{maria.public_id}", params={"filtro": "nao_lidas"}).text
    assert "Nenhuma conversa aqui." in html


def _lista(client: TestClient, **params: str) -> list[str]:
    """Os nomes da lista de conversas, na ordem da tela, com * nas fixadas."""
    partes = client.get("/whatsapp", params=params).text.split('id="lista-conversas"')
    if len(partes) == 1:
        return []  # nenhuma conversa
    html = partes[1]
    itens = html.split("<li ")[1:]
    nome = re.compile(r'<span class="truncate font-(?:medium|semibold)">([^<]+)<')
    nomes = [nome.search(i) for i in itens]
    return [
        ("*" if "data-fixada" in i else "") + n.group(1)
        for i, n in zip(itens, nomes, strict=True)
        if n
    ]


def test_fixadas_no_topo_na_ordem_de_cada_pessoa(
    client: TestClient, db: Session, settings: Settings
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    criar_usuario(db, "bia@x.com", nome="Bia", grupos={"Suporte": "member"})
    canal = _numero(db)

    def hora(h: int) -> int:
        return int(datetime(2026, 11, 18, h, 0, tzinfo=UTC).timestamp())

    contatos = {"Ciro": 10, "Duda": 11, "Edu": 12}  # Edu é a mais recente
    _chega(
        settings,
        *(
            _msg(
                canal,
                n,
                "Oi",
                jid=f"55119{h}@s.whatsapp.net",
                sender=f"55119{h}@s.whatsapp.net",
                push_name=n,
                ts=hora(h),
            )
            for n, h in contatos.items()
        ),
    )
    ciro, duda = _conversa(db, "5511910@s.whatsapp.net"), _conversa(db, "5511911@s.whatsapp.net")
    _le_tudo(db, duda)
    entrar(client, "ana@x.com")
    assert _lista(client) == ["Edu", "Duda", "Ciro"]

    def fixar(chat: WhatsAppChat, valor: str = "1") -> None:
        r = client.post(
            f"/whatsapp/conversa/{chat.public_id}/fixar",
            data={"csrf_token": token_csrf(client), "fixar": valor},
            headers={"HX-Request": "true"},
        )
        assert r.status_code == 204 and r.headers["HX-Trigger"] == "whatsapp-lista"

    fixar(ciro)
    fixar(duda)  # a última fixada fica em cima
    assert _lista(client) == ["*Duda", "*Ciro", "Edu"]
    # As fixadas ficam no topo também na ordem invertida, e passam pelo filtro de não lidas.
    assert _lista(client, ordem="antigas") == ["*Duda", "*Ciro", "Edu"]
    assert _lista(client, filtro="nao_lidas") == ["*Ciro", "Edu"]
    # Arrastando: a nova ordem.
    ordem = {
        "csrf_token": token_csrf(client),
        "conversas": [str(ciro.public_id), str(duda.public_id)],
    }
    with consultas(client) as sql:
        assert client.post("/whatsapp/fixadas/ordem", data=ordem).status_code == 204
    assert len([s for s in sql if s.startswith("UPDATE whatsapp_pins")]) == 1  # um só, com todas
    assert _lista(client) == ["*Ciro", "*Duda", "Edu"]
    # São só da Ana.
    client.post("/api/v1/auth/logout")
    entrar(client, "bia@x.com")
    assert _lista(client) == ["Edu", "Duda", "Ciro"]
    client.post("/api/v1/auth/logout")
    entrar(client, "ana@x.com")
    fixar(ciro, "0")
    assert _lista(client) == ["*Duda", "Edu", "Ciro"]
    # Sem o token CSRF, não fixa.
    r = client.post(f"/whatsapp/conversa/{ciro.public_id}/fixar", data={"fixar": "1"})
    assert r.status_code == 403


def test_a_busca_do_topo_procura_conversas_e_mensagens(
    client: TestClient, db: Session, settings: Settings
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    outro = "5511888880000@s.whatsapp.net"
    _chega(
        settings,
        _msg(canal, "M1", "Preciso da segunda via do boleto"),
        _msg(canal, "M2", "Bom dia", jid=outro, sender=outro, push_name="João"),
    )
    entrar(client, "ana@x.com")
    html = client.get("/whatsapp").text
    # Nesta tela, a busca do topo é do WhatsApp.
    assert 'action="/whatsapp"' in html and "Buscar conversas e mensagens" in html
    assert 'action="/chamados"' not in html
    # Pelo nome, sem diferença de acentos; e pelo número.
    assert _lista(client, q="joao") == ["João"]
    assert _lista(client, q="88888") == ["João"]
    # E pelo número como a tela o mostra.
    assert _lista(client, q="+55 (11) 88888-0000") == ["João"]
    # Pelo texto da mensagem: a conversa não tem o texto no nome, a mensagem aparece embaixo.
    html = client.get("/whatsapp", params={"q": "BOLETO"}).text
    achadas = html.split('id="mensagens-achadas"')[1]
    assert "Maria Cliente" in achadas and "segunda via do boleto" in achadas
    assert 'id="lista-conversas"' in html and "Mensagens" in html
    # A busca continua na atualização da lista e nos links.
    assert "q=BOLETO" in html
    html = client.get("/whatsapp", params={"q": "xyz%"}).text
    assert "Nada encontrado para “xyz%”." in html


def test_abrir_a_foto_do_contato_mostra_a_original(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    """A lista e o painel mostram a miniatura do WhatsApp; abrir a foto para ver (com zoom) mostra
    a original, que a ponte baixa na primeira vez e fica guardada enquanto a miniatura não muda."""
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"))
    maria = _conversa(db)
    ponte.media = settings.whatsapp_dir / "media"
    miniatura = ponte.media / "avatars" / "c" / "5511999990000.jpg"
    miniatura.parent.mkdir(parents=True)
    miniatura.write_bytes(b"\xff\xd8mini")
    evento = {"type": "avatar", "channel": str(canal.public_id), "jid": CLIENTE}
    _chega(settings, {**evento, "path": "avatars/c/5511999990000.jpg"})
    entrar(client, "ana@x.com")
    url = f"/whatsapp/conversa/{maria.public_id}/foto"
    painel = client.get(f"/whatsapp/conversa/{maria.public_id}/dados").text
    assert re.search(r'data-ver-foto="[^"]+/foto\?v=\w+&amp;original=1"', painel)
    # A ponte fora do ar: a miniatura, sem o navegador guardar (tenta de novo depois).
    ponte.fora = True
    r = client.get(url, params={"original": "1"})
    assert r.content == b"\xff\xd8mini" and r.headers["cache-control"] == "no-store"
    ponte.fora = False
    # A original, baixada uma vez só.
    ponte.original = b"\xff\xd8grande"
    r = client.get(url, params={"original": "1"})
    assert r.content == b"\xff\xd8grande"
    assert r.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert client.get(url, params={"original": "1"}).content == b"\xff\xd8grande"
    assert ponte.originais == [CLIENTE]
    assert client.get(url).content == b"\xff\xd8mini"  # a lista continua com a miniatura
    # A miniatura baixada de novo (a foto pode ter mudado): busca a original outra vez.
    original = ponte.media / "avatars" / "c" / "5511999990000.full.jpg"
    os.utime(miniatura, (original.stat().st_mtime + 10,) * 2)
    ponte.original = b"\xff\xd8nova"
    assert client.get(url, params={"original": "1"}).content == b"\xff\xd8nova"
    # Sem foto no WhatsApp agora: fica a miniatura.
    os.utime(miniatura, (original.stat().st_mtime + 10,) * 2)
    ponte.original = None
    assert client.get(url, params={"original": "1"}).content == b"\xff\xd8mini"


def test_a_foto_do_contato_vem_da_ponte(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"))
    maria = _conversa(db)
    # Conectou: a tarefa pede à ponte as fotos que faltam.
    _chega(settings, {"type": "connection", "channel": str(canal.public_id), "state": "connected"})
    tarefa = db.scalar(select(Job).where(Job.task == "whatsapp.avatars"))
    assert tarefa is not None

    async def pedir(sm: async_sessionmaker[AsyncSession]) -> None:
        async with sm() as s:
            await whatsapp_messages.request_avatars(s, ponte, canal.id)

    rodar(settings, pedir)
    assert ponte.fotos == [(canal.public_id, [CLIENTE])]
    entrar(client, "ana@x.com")
    assert f"/whatsapp/conversa/{maria.public_id}/foto" not in client.get("/whatsapp").text
    # A ponte achou a foto.
    foto = settings.whatsapp_dir / "media" / "avatars" / "c" / "maria.jpg"
    foto.parent.mkdir(parents=True)
    foto.write_bytes(b"\xff\xd8foto")
    evento = {"type": "avatar", "channel": str(canal.public_id), "jid": CLIENTE}
    _chega(settings, {**evento, "path": "avatars/c/maria.jpg"})
    assert f"/whatsapp/conversa/{maria.public_id}/foto?v=" in client.get("/whatsapp").text
    r = client.get(f"/whatsapp/conversa/{maria.public_id}/foto")
    assert r.status_code == 200 and r.content == b"\xff\xd8foto"
    # A URL muda com a foto (`?v=` com o hash): o navegador a guarda sem perguntar de novo.
    assert r.headers["cache-control"] == "private, max-age=31536000, immutable"
    # Olhada agora: não pede de novo.
    ponte.fotos.clear()
    rodar(settings, pedir)
    assert ponte.fotos == []
    # Sem foto (ou escondida): volta a inicial.
    _chega(settings, {**evento, "path": None})
    assert client.get(f"/whatsapp/conversa/{maria.public_id}/foto").status_code == 404
    # Quem não é do grupo não vê.
    client.post("/api/v1/auth/logout")
    criar_usuario(db, "rui@x.com", nome="Rui", grupos={"Outro": "member"})
    entrar(client, "rui@x.com")
    assert client.get(f"/whatsapp/conversa/{maria.public_id}/foto").status_code == 403


def test_painel_do_contato_com_o_nome_de_exibicao(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"), _msg(canal, "M2", "Tudo bem?"))
    maria = _conversa(db)
    ponte.dados = {"about": "Disponível"}
    entrar(client, "ana@x.com")
    url = f"/whatsapp/conversa/{maria.public_id}"
    assert f'hx-get="{url}/dados"' in client.get(url).text
    html = client.get(f"{url}/dados").text
    assert 'id="painel"' in html and "Dados do contato" in html
    assert "+55 (11) 99999-0000" in html and "Disponível" in html and "Maria Cliente" in html
    # O número de mensagens guardadas e, no Sobre, desde quando (a data simples, sem o "Hoje").
    assert re.search(r'font-semibold">2</span>\s*<span class="text-xs text-muted">mensagens<', html)
    assert re.search(r'Desde</dt><dd class="min-w-0">\d\d/\d\d/\d{4}<', html)
    # Sem foto, não há o que ampliar.
    assert "data-ver-foto" not in html
    # O número só embaixo do nome (sem a linha Telefone), com o copiar; o nome de exibição fica
    # atrás do lápis.
    assert html.count("+55 (11) 99999-0000") == 2
    assert 'data-copia-texto="+55 (11) 99999-0000"' in html
    assert "Telefone:" not in html and 'aria-label="Editar o nome de exibição"' in html
    assert '<form method="post" action="' + url + '/nome-exibicao"' in html
    assert html.split(f'action="{url}/nome-exibicao"')[1].split(">")[0].endswith(" hidden")
    # O campo já vem com o nome do WhatsApp escrito, para editar ou apagar.
    assert 'name="nome" value="Maria Cliente"' in html
    # O nome de exibição troca o nome na lista, no topo e na busca (só no TicketFlow).
    dados = {"csrf_token": token_csrf(client), "nome": "  Maria (financeiro) "}
    r = client.post(f"{url}/nome-exibicao", data=dados)
    assert r.status_code == 200 and r.headers["HX-Trigger"] == "whatsapp-lista"
    assert "Nome de exibição salvo." in r.text and 'hx-swap-oob="true"' in r.text
    assert _conversa(db).display_name == "Maria (financeiro)"
    assert _lista(client) == ["Maria (financeiro)"]
    assert _lista(client, q="financeiro") == ["Maria (financeiro)"]
    assert ponte.renomeados == []  # não muda nada no WhatsApp
    # Grande demais: o erro aparece no painel.
    dados["nome"] = "x" * 101
    r = client.post(f"{url}/nome-exibicao", data=dados)
    assert r.status_code == 422 and "limite de 100 caracteres" in r.text
    # O campo volta aberto, para corrigir.
    assert not r.text.split(f'action="{url}/nome-exibicao"')[1].split(">")[0].endswith(" hidden")
    # Vazio volta ao nome do WhatsApp.
    dados["nome"] = ""
    client.post(f"{url}/nome-exibicao", data=dados)
    assert _lista(client) == ["Maria Cliente"]
    # Salvar o nome do WhatsApp sem mudar não o congela como nome de exibição.
    dados["nome"] = "Maria Cliente"
    client.post(f"{url}/nome-exibicao", data=dados)
    assert _conversa(db).display_name is None
    # Contato não é grupo: não renomeia nem adiciona.
    r = client.post(f"{url}/grupo/nome", data={"csrf_token": token_csrf(client), "nome": "X"})
    assert r.status_code == 422 and "não é um grupo" in r.text
    # Sem a ponte, o painel abre com o que o TicketFlow sabe.
    ponte.fora = True
    html = client.get(f"{url}/dados").text
    assert "A ponte do WhatsApp não está rodando." in html and "+55 (11) 99999-0000" in html


def test_painel_do_grupo_renomeia_adiciona_e_troca_a_foto(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    pedro = "5511777770000@s.whatsapp.net"
    _chega(
        settings,
        _msg(
            canal,
            "G1",
            "Bom dia",
            jid=GRUPO_WA,
            sender=pedro,
            push_name="Pedro",
            chat_name="Equipe",
        ),
    )
    # As conversas com a Maria, com o Pedro (que já está no grupo) e com a Rita, que só recebeu
    # mensagem nossa (a conversa fica sem nome) e falou em outro grupo.
    rita = "5511444440000@s.whatsapp.net"
    _chega(
        settings,
        _msg(canal, "M1", "Oi"),
        _msg(canal, "P1", "Oi", jid=pedro, sender=pedro, push_name="Pedro"),
        _msg(canal, "R1", "Oi", jid=rita, sender=None, from_me=True),
        _msg(
            canal,
            "R2",
            "Oi",
            jid="120363999@g.us",
            sender=rita,
            push_name="Rita",
            chat_name="Outro",
        ),
    )
    grupo_wa = _conversa(db, GRUPO_WA)
    ponte.dados = {
        "subject": "Equipe",
        "description": "Grupo da equipe",
        "created": int(datetime(2026, 1, 5, tzinfo=UTC).timestamp()),
        "participants": [
            {"jid": "1@lid", "phone": None, "admin": None, "me": False},
            {"jid": pedro, "phone": pedro, "admin": None, "me": False},
            {
                "jid": "5511555550000@s.whatsapp.net",
                "phone": "5511555550000@s.whatsapp.net",
                "admin": "superadmin",
                "me": True,
            },
        ],
    }
    ponte.media = settings.whatsapp_dir / "media"
    # As fotos do grupo e da conversa com o Pedro.
    conversa_pedro = _conversa(db, pedro)
    grupo_wa.avatar_path, grupo_wa.avatar_hash = "avatars/g.jpg", "abc"
    conversa_pedro.avatar_path, conversa_pedro.avatar_hash = "avatars/p.jpg", "def"
    db.commit()
    entrar(client, "ana@x.com")
    url = f"/whatsapp/conversa/{grupo_wa.public_id}"
    html = client.get(f"{url}/dados").text
    # O clique na foto do grupo a amplia; o Pedro aparece com a foto da conversa com ele.
    assert f'data-ver-foto="{url}/foto?v=abc&amp;original=1"' in html
    assert "Dados do grupo" in html and "Grupo da equipe" in html and "3 participantes" in html
    participantes = html.split('id="participantes"')[1]
    # Você e os admins primeiro; o nome que o TicketFlow conhece; o número escondido pelo LID.
    assert (
        participantes.index("Você")
        < participantes.index("Pedro")
        < participantes.index("Número escondido")
    )
    assert "+55 (11) 77777-0000" in participantes and "Admin" in participantes
    assert f'src="/whatsapp/conversa/{conversa_pedro.public_id}/foto?v=def"' in participantes
    # Quem tem conversa aqui abre ela (o Pedro); os outros, não. Com poucos, sem o filtro.
    assert f'href="/whatsapp/conversa/{conversa_pedro.public_id}"' in participantes
    assert participantes.count("<a href=") == 1 and "Buscar participante" not in html
    # Para adicionar, os contatos do número que ainda não estão no grupo.
    escolher = html.split('id="contatos-do-grupo"')[1].split("</ul>")[0]
    assert 'data-filtra-lista="contatos-do-grupo"' in html
    assert 'data-nome="Maria Cliente 5511999990000"' in escolher
    assert "Pedro" not in escolher
    assert 'data-nome="Rita 5511444440000"' in escolher
    assert 'data-poe-numero="numeros" value="5511444440000"' in escolher
    assert "Só o pessoal do TicketFlow vê" not in html
    # O nosso número é admin: troca a foto, renomeia e adiciona (fechado até clicar).
    assert "Trocar a foto do grupo" in html and 'aria-label="Renomear o grupo"' in html
    assert "<details data-adicionar>" in html
    # O nome no topo é o que renomeia (não há a linha Nome do grupo no Sobre nem o nome de
    # exibição no grupo).
    assert "Nome do grupo</dt>" not in html and "Editar o nome de exibição" not in html
    csrf = token_csrf(client)
    # Renomear: muda no WhatsApp e aqui; o nome de exibição antigo sai, para o novo aparecer.
    grupo_wa.display_name = "Apelido antigo"
    db.commit()
    r = client.post(f"{url}/grupo/nome", data={"csrf_token": csrf, "nome": " Equipe de suporte "})
    assert r.status_code == 200 and "Grupo renomeado no WhatsApp." in r.text
    assert ponte.renomeados == [(GRUPO_WA, "Equipe de suporte")]
    renomeado = _conversa(db, GRUPO_WA)
    assert renomeado.name == "Equipe de suporte" and renomeado.display_name is None
    # Adicionar: cada número com o que o WhatsApp respondeu.
    ponte.adicionar = {"5521988880000": "403"}
    numeros = "+55 11 96666-0000, 5521988880000; 12"
    r = client.post(f"{url}/grupo/participantes", data={"csrf_token": csrf, "numeros": numeros})
    adicionados = r.text.split('id="adicionados"')[1]
    assert "+55 (11) 96666-0000" in adicionados and "Adicionado" in adicionados
    assert "+55 (21) 98888-0000" in adicionados and "só aceita convite" in adicionados
    assert "+12<" not in adicionados  # curto demais: não é número
    assert "<details data-adicionar open>" in r.text
    r = client.post(f"{url}/grupo/participantes", data={"csrf_token": csrf, "numeros": "abc"})
    assert r.status_code == 422 and "código do país" in r.text
    # Trocar a foto: só imagem; o arquivo vai para a ponte e não fica na pasta.
    foto = {"foto": ("nova.png", b"\x89PNGfoto", "image/png")}
    r = client.post(f"{url}/grupo/foto", data={"csrf_token": csrf}, files=foto)
    assert r.status_code == 200 and "Foto do grupo trocada" in r.text
    assert ponte.fotos_do_grupo == [(GRUPO_WA, b"\x89PNGfoto")]
    assert not list((ponte.media / "out").rglob("foto-*"))
    texto = {"foto": ("a.txt", b"oi", "text/plain")}
    r = client.post(f"{url}/grupo/foto", data={"csrf_token": csrf}, files=texto)
    assert r.status_code == 422 and "Escolha uma foto" in r.text

    # O WhatsApp recusou (o número não é admin): a tela explica.
    async def recusa(*_: Any) -> None:
        raise BridgeError("O WhatsApp não deixou: o número precisa ser administrador do grupo.")

    ponte.group_subject = recusa  # type: ignore[method-assign,assignment]
    r = client.post(f"{url}/grupo/nome", data={"csrf_token": csrf, "nome": "Outro"})
    assert r.status_code == 422 and "precisa ser administrador" in r.text
    assert not r.text.split(f'action="{url}/grupo/nome"')[1].split(">")[0].endswith(" hidden")
    # Sem o token CSRF, nada muda.
    r = client.post(f"{url}/grupo/nome", data={"nome": "Outro"})
    assert r.status_code == 403
    # Sem ser admin, num grupo em que só os admins mudam os dados e adicionam: nada disso aparece.
    participantes = ponte.dados["participants"]
    participantes[2]["admin"] = None
    ponte.dados |= {"restrict": True, "member_add": False}
    html = client.get(f"{url}/dados").text
    assert "Trocar a foto do grupo" not in html and "Renomear o grupo" not in html
    assert "Equipe de suporte" in html and "Adicionar participantes" not in html
    # Se o grupo deixa todos adicionarem, adicionar volta.
    ponte.dados["member_add"] = True
    html = client.get(f"{url}/dados").text
    assert "Adicionar participantes" in html and "Renomear o grupo" not in html
    # Fora do grupo, nada.
    participantes[2]["me"] = False
    ponte.dados |= {"restrict": False}
    html = client.get(f"{url}/dados").text
    assert "Adicionar participantes" not in html and "Renomear o grupo" not in html
    # Quem não é do grupo do número não abre o painel.
    client.post("/api/v1/auth/logout")
    criar_usuario(db, "rui@x.com", nome="Rui", grupos={"Outro": "member"})
    entrar(client, "rui@x.com")
    assert client.get(f"{url}/dados").status_code == 403


def _atualizar_lista(html: str) -> str:
    """O endereço da atualização da lista: o hx-get do #conversas, com a versão (o data-lista,
    que o whatsapp.js manda)."""
    achado = re.search(r'hx-get="(/whatsapp/lista[^"]+)" data-lista="(\w+)"', html)
    assert achado is not None
    return f"{achado.group(1).replace('&amp;', '&')}&lista={achado.group(2)}"


def _linhas(html: str) -> list[str]:
    """As chaves das linhas da lista (o data-v de cada <li>), na ordem."""
    return re.findall(r'<li data-v="(\w+)"', html)


def test_a_lista_so_volta_quando_muda(client: TestClient, db: Session, settings: Settings) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"))
    maria = _conversa(db)
    entrar(client, "ana@x.com")
    html = client.get(f"/whatsapp/conversa/{maria.public_id}").text
    # A conversa abre sem recarregar a página: os links da lista trocam só o #conversa.
    assert 'id="whatsapp"' in html and 'hx-boost="true" hx-target="#conversa"' in html
    assert re.search(
        r'hx-get="/whatsapp/lista[^"]+" data-lista="\w+" hx-include="#conversa-aberta"', html
    )
    # A conversa aberta vai junto, do #conversa-aberta (o hx-include).
    aberta = f"&aberta={maria.public_id}"
    assert f'id="conversa-aberta" name="aberta" value="{maria.public_id}"' in html
    url = _atualizar_lista(html) + aberta
    assert client.get(url).status_code == 204  # nada mudou
    _chega(settings, _msg(canal, "M2", "Mais uma"))
    r = client.get(url)
    assert r.status_code == 200 and "Mais uma" in r.text
    # O nome de exibição também muda a lista.
    assert 'aria-current="page"' in r.text  # a aberta, marcada
    url = _atualizar_lista(r.text) + aberta
    assert client.get(url).status_code == 204
    dados = {"csrf_token": token_csrf(client), "nome": "Maria F."}
    client.post(f"/whatsapp/conversa/{maria.public_id}/nome-exibicao", data=dados)
    assert client.get(url).status_code == 200


def test_a_atualizacao_da_lista_traz_so_as_linhas_que_mudaram(
    client: TestClient, db: Session, settings: Settings
) -> None:
    """Com 300 conversas, trocar a lista inteira custava ~700 ms no navegador: a tela manda as
    linhas que tem (`linhas`) e recebe só as que mudaram, a ordem de todas e as abas."""
    ana = criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    for i in range(3):
        _chega(
            settings, {**_msg(canal, f"M{i}", f"Oi {i}"), "jid": f"55119000000{i}@s.whatsapp.net"}
        )
    entrar(client, "ana@x.com")
    html = client.get("/whatsapp").text
    linhas = _linhas(html)
    assert len(linhas) == 3
    url = _atualizar_lista(html) + "&linhas=" + ".".join(linhas)
    assert client.get(url).status_code == 204  # nada mudou
    # Chegou mensagem na de baixo: só ela volta, e sobe.
    _chega(
        settings,
        {
            **_msg(canal, "M9", "Chegou agora"),
            "jid": "551190000000@s.whatsapp.net",
            "ts": int(datetime(2026, 11, 18, 14, 0, tzinfo=UTC).timestamp()),
        },
    )
    r = client.get(url)
    assert r.status_code == 200 and r.headers["HX-Lista"] == "linhas"
    voltou = _linhas(r.text)
    assert len(voltou) == 1 and "Chegou agora" in r.text
    ordem = re.search(r'data-ordem="([\w.]+)"', r.text)
    assert ordem is not None and ordem.group(1).split(".") == [voltou[0], linhas[0], linhas[1]]
    assert 'id="abas-origem"' in r.text and 'id="conversas"' not in r.text
    # A versão nova: com as linhas de agora, nada mudou.
    agora = [voltou[0], linhas[0], linhas[1]]
    lista = re.search(r'data-lista="(\w+)"', r.text)
    assert lista is not None
    url = re.sub(r"&lista=\w+", f"&lista={lista.group(1)}", url).split("&linhas=")[0]
    assert client.get(url + "&linhas=" + ".".join(agora)).status_code == 204
    # Virou responsável: o menu muda em todas as linhas.
    db.add(WhatsAppChannelManager(channel_id=canal.id, user_id=ana.id))
    db.commit()
    r = client.get(url + "&linhas=" + ".".join(agora))
    assert len(_linhas(r.text)) == 3 and "/bloquear" in r.text
    # Sem as linhas (a primeira atualização) e na busca: a lista inteira.
    assert 'id="conversas"' in client.get(url).text
    r = client.get(url + "&q=Oi&linhas=" + ".".join(agora))
    assert "HX-Lista" not in r.headers and 'id="conversas"' in r.text


def test_abrir_pela_lista_troca_so_a_conversa(
    client: TestClient, db: Session, settings: Settings
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    outro = "5511888880000@s.whatsapp.net"
    _chega(settings, _msg(canal, "M1", "Oi"), _msg(canal, "O1", "Olá", jid=outro, sender=outro))
    maria, joao = _conversa(db), _conversa(db, outro)
    entrar(client, "ana@x.com")
    pagina = client.get(f"/whatsapp/conversa/{maria.public_id}").text
    # Os emojis vêm uma vez, fora do #conversa (o whatsapp.js os copia ao abrir a carinha).
    assert pagina.count('<template id="emojis">') == 1 and 'data-emoji="👍"' in pagina
    # A janela do chamado novo também (o "Novo chamado" do topo a abre sem sair da conversa).
    assert pagina.count('id="novo-chamado-janela"') == 1 and "data-conversa-whatsapp" in pagina
    hx = {"HX-Request": "true", "HX-Target": "conversa"}
    r = client.get(f"/whatsapp/conversa/{joao.public_id}?filtro=todas&ordem=recentes", headers=hx)
    trecho = r.text
    # Só a conversa (com a busca do topo, as abas, o painel e o título), sem a página e a lista.
    assert r.status_code == 200 and "<html" not in trecho and 'id="conversas"' not in trecho
    assert f'data-conversa="{joao.public_id}"' in trecho and 'id="mensagens"' in trecho
    assert 'id="busca-whatsapp"' in trecho and 'id="filtros-whatsapp"' in trecho
    assert f'action="/whatsapp/conversa/{joao.public_id}"' in trecho  # a busca, nesta conversa
    assert '<div id="painel" hidden></div>' in trecho and trecho.startswith("<title>")
    assert "Olá" in trecho and "data-emoji=" not in trecho and "novo-chamado-janela" not in trecho
    # Lida: a lista se atualiza na hora (ela não veio); aberta de novo, não precisa.
    assert r.headers.get("HX-Trigger") == "whatsapp-lista"
    r = client.get(f"/whatsapp/conversa/{joao.public_id}", headers=hx)
    assert "HX-Trigger" not in r.headers
    # A atualização das mensagens também volta só com a conversa, e sem consultar o que fica fora
    # do #mensagens (as mensagens rápidas, do campo e da janela). O Encaminhar do menu de cada
    # mensagem (can_forward) continua.
    with consultas(client) as sql:
        client.get(f"/whatsapp/conversa/{joao.public_id}", headers=hx)
    with consultas(client) as so_mensagens:
        r = client.get(
            f"/whatsapp/conversa/{joao.public_id}", headers={**hx, "HX-Target": "mensagens"}
        )
    assert 'id="mensagens"' in r.text and 'id="conversas"' not in r.text
    assert any("FROM quick_replies" in s for s in sql)
    assert len(so_mensagens) == len(sql) - 1
    assert not any("FROM quick_replies" in s for s in so_mensagens)
    assert "/encaminhar" in r.text
    # As listas das janelas passam pelo acesso da conversa.
    client.post("/api/v1/auth/logout")
    criar_usuario(db, "rui@x.com", nome="Rui", grupos={"Outro": "member"})
    entrar(client, "rui@x.com")
    for lista in ("contatos", "destinos"):
        assert client.get(f"/whatsapp/conversa/{maria.public_id}/{lista}").status_code == 403


def test_cada_pessoa_le_a_conversa_por_si(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    criar_usuario(db, "bia@x.com", nome="Bia", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"), _msg(canal, "M2", "Tudo bem?"))
    chat = _conversa(db)
    assert _nao_lidas(db, chat) == {"ana@x.com": 2, "bia@x.com": 2}
    # A Ana abre a conversa: lida só para ela.
    entrar(client, "ana@x.com")
    client.get(f"/whatsapp/conversa/{chat.public_id}")
    assert _nao_lidas(db, chat) == {"bia@x.com": 2}
    assert _lista(client, filtro="nao_lidas") == []
    client.post("/api/v1/auth/logout")
    # A Bia continua vendo as dela, na lista, na aba Não lidas e no aviso do menu.
    entrar(client, "bia@x.com")
    assert "2 mensagens não lidas" in client.get("/whatsapp").text
    assert _lista(client, filtro="nao_lidas") == ["Maria Cliente"]
    assert 'data-avisos="1"' in client.get("/whatsapp/aviso").text
    # A mensagem nova conta para as duas; a Bia lê, e a da Ana fica.
    _chega(settings, _msg(canal, "M3", "Alô?"))
    assert _nao_lidas(db, chat) == {"ana@x.com": 1, "bia@x.com": 3}
    client.get(f"/whatsapp/conversa/{chat.public_id}")
    assert _nao_lidas(db, chat) == {"ana@x.com": 1}
    # O que a Bia manda ao cliente é não lido para a Ana (como se cada uma tivesse o seu número),
    # não para ela; a cópia que a ponte devolve não conta de novo.
    r = client.post(
        f"/whatsapp/conversa/{chat.public_id}/enviar",
        data={"csrf_token": token_csrf(client), "texto": "Já vou ver"},
    )
    assert r.status_code == 200
    assert _nao_lidas(db, chat) == {"ana@x.com": 2}
    [(_, _, _, wa_id)] = ponte.enviadas
    _chega(settings, _msg(canal, wa_id, "*Bia:*\nJá vou ver", from_me=True))
    assert _nao_lidas(db, chat) == {"ana@x.com": 2}
    # A mandada pelo celular do número conta para todos; a resposta automática, não.
    _chega(settings, _msg(canal, "CEL1", "Pelo celular", from_me=True))
    assert _nao_lidas(db, chat) == {"ana@x.com": 3, "bia@x.com": 1}


def test_a_pre_carga_nao_marca_como_lida(
    client: TestClient, db: Session, settings: Settings
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"), _msg(canal, "M2", "Tudo bem?"))
    chat = _conversa(db)
    assert _nao_lidas(db, chat) == {"ana@x.com": 2}
    entrar(client, "ana@x.com")
    url = f"/whatsapp/conversa/{chat.public_id}"
    # O mouse parado sobre a conversa: o trecho vem, mas ela continua não lida (e a lista, igual).
    hx = {"HX-Request": "true", "HX-Target": "conversa", "HX-Preloaded": "true"}
    r = client.get(url, headers=hx)
    assert r.status_code == 200 and "Tudo bem?" in r.text and "HX-Trigger" not in r.headers
    assert _nao_lidas(db, chat) == {"ana@x.com": 2}
    # O clique usa a pré-carga e marca como lida; a lista se atualiza.
    r = client.post(f"{url}/lida", data={"csrf_token": token_csrf(client)})
    assert r.status_code == 204 and r.headers["HX-Trigger"] == "whatsapp-lista"
    assert _nao_lidas(db, chat) == {}
    # Já lida, a lista não precisa; sem o CSRF, nada; quem não é do grupo do número, não.
    r = client.post(f"{url}/lida", data={"csrf_token": token_csrf(client)})
    assert r.status_code == 204 and "HX-Trigger" not in r.headers
    assert client.post(f"{url}/lida").status_code == 403
    client.post("/api/v1/auth/logout")
    criar_usuario(db, "rui@x.com", nome="Rui", grupos={"Outro": "member"})
    entrar(client, "rui@x.com")
    assert client.post(f"{url}/lida", data={"csrf_token": token_csrf(client)}).status_code == 403


def _escuta(database_url: str) -> psycopg.Connection[Any]:
    url = make_url(database_url).set(drivername="postgresql")
    conn = psycopg.connect(url.render_as_string(hide_password=False), autocommit=True)
    conn.execute("LISTEN whatsapp")
    return conn


def _avisos(escuta: psycopg.Connection[Any]) -> list[Any]:
    return [json.loads(n.payload) for n in escuta.notifies(timeout=0.5)]


def test_o_banco_avisa_as_telas_no_commit(
    client: TestClient, db: Session, settings: Settings, database_url: str
) -> None:
    ana = criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    bia = criar_usuario(db, "bia@x.com", nome="Bia", grupos={"Suporte": "member"})
    canal = _numero(db)
    with _escuta(database_url) as escuta:
        # A conversa nova e as duas mensagens, numa transação: um aviso só, com o número.
        _chega(settings, _msg(canal, "M1", "Oi"), _msg(canal, "M2", "Tudo bem?"))
        chat = _conversa(db)
        aviso = {"canal": canal.id, "conversa": str(chat.public_id)}
        assert _avisos(escuta) == [aviso]
        # Marcar como lida (a tela) avisa só quem leu: as não lidas dela não mudam a tela dos
        # outros do grupo.
        entrar(client, "ana@x.com")
        client.post(
            f"/whatsapp/conversa/{chat.public_id}/lida", data={"csrf_token": token_csrf(client)}
        )
        assert _avisos(escuta) == [{**aviso, "pessoa": ana.id}]
        # O chat interno avisa as duas pessoas da conversa: a mensagem, a leitura de quem mandou e,
        # quando a outra abre o chat interno, o ✓✓ (os ticks de quem mandou mudam).
        client.post(
            f"/whatsapp/interno/{bia.public_id}/enviar",
            data={"csrf_token": token_csrf(client), "texto": "Oi, Bia"},
        )
        avisos = _avisos(escuta)
        assert avisos and all(set(a["interno"]) == {ana.id, bia.id} for a in avisos)
        tela_da_bia = outra_sessao(client)
        entrar(tela_da_bia, "bia@x.com")
        tela_da_bia.get("/whatsapp/interno")
        avisos = _avisos(escuta)
        assert avisos and all(set(a["interno"]) == {ana.id, bia.id} for a in avisos)


def test_a_foto_so_avisa_e_muda_a_lista_quando_muda(
    client: TestClient, db: Session, settings: Settings, database_url: str
) -> None:
    """Ao conectar, a ponte olha centenas de fotos, uma por segundo: a mesma foto olhada de novo só
    agenda a próxima verificação (sem aviso, sem mudar a lista e o ?v= da foto, que o navegador
    guarda). O arquivo é regravado no mesmo caminho: o ?v= é do conteúdo."""
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"))
    maria = _conversa(db)
    entrar(client, "ana@x.com")
    foto = settings.whatsapp_dir / "media" / "avatars" / "c" / "maria.jpg"
    foto.parent.mkdir(parents=True)
    foto.write_bytes(b"\xff\xd8foto")
    evento = {
        "type": "avatar",
        "channel": str(canal.public_id),
        "jid": CLIENTE,
        "path": "avatars/c/maria.jpg",
    }
    aviso = {"canal": canal.id, "conversa": str(maria.public_id)}

    def tela() -> tuple[str, str]:
        """O ?v= da foto e a atualização da lista (com a impressão)."""
        html = client.get("/whatsapp").text
        v = re.search(rf"/whatsapp/conversa/{maria.public_id}/foto\?v=(\w+)", html)
        assert v is not None
        return v.group(1), _atualizar_lista(html)

    with _escuta(database_url) as escuta:
        _chega(settings, evento)
        assert _avisos(escuta) == [aviso]
        v, lista = tela()
        db.expire_all()
        olhada = db.get(WhatsAppChat, maria.id).avatar_checked_at  # type: ignore[union-attr]
        # Olhada de novo, a mesma foto: sem aviso, a lista e o ?v= iguais.
        _chega(settings, evento)
        assert _avisos(escuta) == []
        assert client.get(lista).status_code == 204
        assert tela()[0] == v
        db.expire_all()
        assert db.get(WhatsAppChat, maria.id).avatar_checked_at > olhada  # type: ignore[union-attr,operator]
        # A foto mudou, no mesmo arquivo: avisa, e o ?v= muda.
        foto.write_bytes(b"\xff\xd8outra")
        _chega(settings, evento)
        assert _avisos(escuta) == [aviso]
        assert client.get(lista).status_code == 200
        assert tela()[0] != v
        # Sem foto (ou escondida): avisa.
        _chega(settings, {**evento, "path": None})
        assert _avisos(escuta) == [aviso]


def test_mudar_o_acesso_avisa_quem_ganhou_ou_perdeu(
    db: Session, settings: Settings, database_url: str
) -> None:
    """As telas abertas leem os números da pessoa ao conectar: quem ganha ou perde o acesso (o
    grupo, o grupo do número) ou vira responsável é avisado, e a tela dela reconecta."""
    ana = criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    bia = criar_usuario(db, "bia@x.com", nome="Bia", grupos={"Outro": "member"})
    cris = criar_usuario(db, "cris@x.com", nome="Cris", grupos={"Outro": "member"})
    canal = _numero(db)
    suporte, outro = grupo(db, "Suporte"), grupo(db, "Outro")

    def acesso(escuta: psycopg.Connection[Any]) -> list[list[int]]:
        return [sorted(a["acesso"]) for a in _avisos(escuta) if "acesso" in a]

    with _escuta(database_url) as escuta:
        db.add(TeamMember(team_id=suporte.id, user_id=bia.id))
        db.commit()
        assert acesso(escuta) == [[bia.id]]
        db.execute(
            delete(TeamMember).where(TeamMember.team_id == suporte.id, TeamMember.user_id == ana.id)
        )
        db.commit()
        assert acesso(escuta) == [[ana.id]]
        # O papel no grupo não muda o acesso.
        db.execute(update(TeamMember).where(TeamMember.user_id == bia.id).values(role="supervisor"))
        db.commit()
        assert acesso(escuta) == []
        # O número vai para outro grupo: quem estava num ou no outro.
        canal.team_id = outro.id
        db.commit()
        assert acesso(escuta) == [sorted([bia.id, cris.id])]
        canal.name = "Vendas"
        db.commit()
        assert acesso(escuta) == []
        # Responsável: o menu da conversa muda (bloquear).
        db.add(WhatsAppChannelManager(channel_id=canal.id, user_id=cris.id))
        db.commit()
        assert acesso(escuta) == [[cris.id]]
        db.execute(delete(WhatsAppChannelManager))
        db.commit()
        assert acesso(escuta) == [[cris.id]]


def test_a_tela_recebe_os_avisos_pelo_sse(
    client: TestClient,
    db: Session,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    criar_usuario(db, "rui@x.com", nome="Rui", grupos={"Outro": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"))
    chat = _conversa(db)
    # Sem sessão, não.
    assert client.get("/whatsapp/eventos", follow_redirects=False).status_code == 303
    monkeypatch.setattr(push, "LIFETIME", 1.5)
    monkeypatch.setattr(push, "KEEPALIVE", 0.3)
    ana, rui = client, outra_sessao(client)
    entrar(ana, "ana@x.com")
    entrar(rui, "rui@x.com")
    respostas: dict[str, Any] = {}

    def ouvir(nome: str, c: TestClient) -> None:
        respostas[nome] = c.get("/whatsapp/eventos")

    ouvintes = [threading.Thread(target=ouvir, args=a) for a in (("ana", ana), ("rui", rui))]
    for ouvinte in ouvintes:
        ouvinte.start()
    time.sleep(0.6)  # a escuta do banco começa com a primeira tela
    _chega(settings, _msg(canal, "M2", "Chegou agora"))
    for ouvinte in ouvintes:
        ouvinte.join(5)
    r = respostas["ana"]
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["x-accel-buffering"] == "no"
    assert r.text.startswith("retry: 2000\n\n") and ": ping\n\n" in r.text
    assert f"event: whatsapp\ndata: {chat.public_id}\n\n" in r.text
    # Quem não atende o número não fica sabendo.
    assert "event: whatsapp" not in respostas["rui"].text


def test_conversa_bloqueada_nao_abre_nem_pelo_endereco(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    """Bloqueada pelo responsável, a conversa não existe para quem atende: nem pelo endereço
    direto. A tela aberta nela volta para a lista."""
    criar_usuario(db, "bia@x.com", nome="Bia", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"))
    chat = _conversa(db)
    url = f"/whatsapp/conversa/{chat.public_id}"
    entrar(client, "bia@x.com")
    assert client.get(url).status_code == 200
    chat.blocked_at = datetime.now(UTC)
    db.commit()
    assert client.get(url).status_code == 404
    assert client.get(f"{url}/arquivo/1").status_code == 404
    r = client.get(url, params={"versao": "x"}, headers={"HX-Request": "true"})
    assert r.status_code == 404 and r.headers["HX-Redirect"] == "/whatsapp"
    r = client.post(f"{url}/enviar", data={"csrf_token": token_csrf(client), "texto": "x"})
    assert r.status_code == 404 and not ponte.enviadas
    # A atualização da lista com ela aberta continua (sem ela).
    r = client.get("/whatsapp/lista", params={"aberta": str(chat.public_id)})
    assert r.status_code == 200 and "Maria Cliente" not in r.text


def test_responsavel_bloqueia_pelo_menu_e_a_administracao_desbloqueia(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    ana = criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    criar_usuario(db, "bia@x.com", nome="Bia", grupos={"Suporte": "member"})
    canal = _numero(db)
    db.add(WhatsAppChannelManager(channel_id=canal.id, user_id=ana.id))
    db.commit()
    outro = "5511888880000@s.whatsapp.net"
    _chega(
        settings,
        _msg(canal, "M1", "Promoção imperdível"),
        _msg(canal, "J1", "Oi", jid=outro, sender=outro, push_name="João"),
    )
    maria, joao = _conversa(db), _conversa(db, outro)
    url = f"/whatsapp/conversa/{maria.public_id}"
    # Quem não é responsável não tem o Bloquear (o menu da conversa só com o Silenciar, nem o
    # painel); bloquear é recusado.
    entrar(client, "bia@x.com")
    assert "/bloquear" not in client.get("/whatsapp").text
    assert "Bloquear a conversa" not in client.get(f"{url}/dados").text
    r = client.post(f"{url}/bloquear", data={"csrf_token": token_csrf(client)})
    assert r.status_code == 403
    client.post("/api/v1/auth/logout")
    # A responsável tem o menu em cada conversa e, no fim do painel, à parte, o Bloquear.
    entrar(client, "ana@x.com")
    html = client.get(f"/whatsapp/conversa/{joao.public_id}").text
    lista = html.split('id="conversa"', 1)[0]  # sem o menu de cada mensagem
    assert lista.count('aria-label="Mais opções"') == 2 and f"{url}/bloquear" in html
    painel = client.get(f"{url}/dados").text
    assert "Bloquear a conversa" in painel and f'hx-post="{url}/bloquear"' in painel
    # Bloqueia a Maria com a conversa do João aberta: volta para a do João, sem a Maria.
    volta = f"/whatsapp/conversa/{joao.public_id}?filtro=todas&ordem=recentes"
    dados = {"csrf_token": token_csrf(client), "volta": volta}
    r = client.post(f"{url}/bloquear", data=dados, headers={"HX-Request": "true"})
    assert r.status_code == 204 and r.headers["HX-Redirect"] == volta
    assert _lista(client) == ["João"]
    assert "Promoção" not in client.get("/whatsapp", params={"q": "promo"}).text
    # Bloquear a conversa aberta volta para a lista do número; endereço de fora não é aceito.
    dados = {"csrf_token": token_csrf(client), "volta": "https://outro.site/whatsapp"}
    r = client.post(
        f"/whatsapp/conversa/{joao.public_id}/bloquear", data=dados, headers={"HX-Request": "true"}
    )
    assert r.headers["HX-Redirect"] == f"/whatsapp?numero={canal.public_id}"
    assert _lista(client) == []
    # O que chega continua guardado, sem contar como não lida.
    _chega(settings, _msg(canal, "M2", "Mais promoção"))
    maria = _conversa(db)
    assert _nao_lidas(db, maria) == {}
    assert maria.blocked_at is not None and maria.blocked_by_id == ana.id
    assert db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.wa_id == "M2")) is not None
    bloqueio = db.scalar(select(AuditLog).where(AuditLog.action == "whatsapp_chat.blocked"))
    assert bloqueio is not None and bloqueio.after == {"jid": CLIENTE}
    client.post("/api/v1/auth/logout")
    entrar(client, "bia@x.com")
    assert _lista(client) == []
    # A responsável que não é administradora não abre a administração do número.
    client.post("/api/v1/auth/logout")
    entrar(client, "ana@x.com")
    assert client.get(f"/admin/whatsapp/{canal.public_id}").status_code == 403
    client.post("/api/v1/auth/logout")
    # A administração lista as bloqueadas e desbloqueia.
    entrar(client, "adm@x.com")
    admin = f"/admin/whatsapp/{canal.public_id}"
    html = client.get(admin).text.split('id="bloqueados"')[1]
    assert "Maria Cliente" in html and "+55 (11) 99999-0000" in html and "por Ana" in html
    assert "Spam" not in html
    r = client.post(
        f"{admin}/desbloquear/{maria.public_id}", data={"csrf_token": token_csrf(client)}
    )
    assert r.status_code == 200 and "Maria Cliente" not in r.text.split('id="bloqueados"')[1]
    assert _conversa(db).blocked_at is None
    assert db.scalar(select(AuditLog).where(AuditLog.action == "whatsapp_chat.unblocked"))
    client.post("/api/v1/auth/logout")
    entrar(client, "bia@x.com")
    assert _lista(client) == ["Maria Cliente"]


def test_no_grupo_do_whatsapp_aparece_quem_mandou(
    client: TestClient, db: Session, settings: Settings
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(
        settings,
        _msg(
            canal,
            "G1",
            "Bom dia, grupo",
            jid=GRUPO_WA,
            chat_name="Clientes ACME",
            sender="5511888880000@s.whatsapp.net",
            push_name="João ACME",
        ),
        _msg(
            canal,
            "G2",
            "Sem nome",
            jid=GRUPO_WA,
            sender="5511777770000@s.whatsapp.net",
            push_name=None,
        ),
    )
    chat = _conversa(db, GRUPO_WA)
    assert chat.is_group and chat.name == "Clientes ACME"
    entrar(client, "ana@x.com")
    html = client.get(f"/whatsapp/conversa/{chat.public_id}").text
    assert "João ACME" in html and "+55 (11) 77777-0000" in html


def test_no_grupo_quem_foi_marcado_aparece_pelo_nome(
    client: TestClient, db: Session, settings: Settings
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db, phone="5511555550000")
    joao = {"jid": GRUPO_WA, "sender": "5511888880000@s.whatsapp.net", "push_name": "João ACME"}
    marcados = {
        "5511888880000": "5511888880000@s.whatsapp.net",  # o nome com que escreveu no grupo
        "5511555550000": "5511555550000@s.whatsapp.net",  # o nosso número
        "999": "999@lid",  # sem o número: os dígitos
    }
    _chega(
        settings,
        _msg(canal, "M1", "oi", **joao),
        _msg(canal, "M2", "@5511888880000 @5511555550000 @999", jid=GRUPO_WA, mentions=marcados),
    )
    m = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.wa_id == "M2"))
    assert m is not None and m.mentions is not None
    assert m.mentions["5511888880000"] == {
        "jid": "5511888880000@s.whatsapp.net",
        "name": "João ACME",
    }
    entrar(client, "ana@x.com")
    html = client.get(f"/whatsapp/conversa/{_conversa(db, GRUPO_WA).public_id}").text
    assert '<span class="mencao" title="+55 (11) 88888-0000">@João ACME</span>' in html
    assert ">@Suporte</span>" in html and '<span class="mencao">@999</span>' in html
    # Na lista, a prévia também.
    assert html.count(">@João ACME</span>") == 2


def test_marcar_no_grupo_com_arroba(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db, phone="5511555550000")
    joao = "5511888880000@s.whatsapp.net"
    _chega(
        settings,
        _msg(canal, "C1", "oi"),
        _msg(canal, "M1", "oi", jid=GRUPO_WA, sender=joao, push_name="João ACME"),
    )
    grupo_wa = _conversa(db, GRUPO_WA)
    ponte.dados = {
        "participants": [
            {"jid": "1@lid", "phone": None, "admin": None, "me": False},
            {"jid": joao, "phone": joao, "admin": None, "me": False},
            {
                "jid": "5511555550000@s.whatsapp.net",
                "phone": "5511555550000@s.whatsapp.net",
                "admin": "superadmin",
                "me": True,
            },
        ]
    }
    entrar(client, "ana@x.com")
    url = f"/whatsapp/conversa/{grupo_wa.public_id}"
    # A lista do @ só no grupo.
    assert f'data-carregar="{url}/mencoes"' in client.get(url).text
    assert (
        "sugestoes-mencao" not in client.get(f"/whatsapp/conversa/{_conversa(db).public_id}").text
    )
    # Os participantes menos o nosso número: pelo nome que o TicketFlow conhece, com o telefone;
    # o que só o LID identifica, por último.
    html = client.get(f"{url}/mencoes").text
    assert f'data-mencao="{joao}" data-nome="João ACME" data-detalhe="+55 (11) 88888-0000"' in html
    assert html.index("João ACME") < html.index('data-nome="1"')
    assert "5511555550000" not in html

    # O @nome escolhido vira @ e o número (o jid vai à ponte); o que saiu do texto e o jid que
    # não é de pessoa não marcam ninguém.
    mencoes = [
        {"nome": "João ACME", "id": joao},
        {"nome": "Rita", "id": "x@g.us"},
        {"nome": "Apagado", "id": "1@lid"},
    ]
    dados = {"csrf_token": token_csrf(client), "texto": "@João ACME pode ver? @Rita"}
    r = client.post(f"{url}/enviar", data={**dados, "mencoes": json.dumps(mencoes)})
    assert r.status_code == 200
    m = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.from_me.is_(True)))
    assert m is not None and m.body == "@5511888880000 pode ver? @Rita"
    assert m.mentions == {"5511888880000": {"jid": joao, "name": "João ACME"}}
    assert ponte.enviadas[-1][2].endswith("@5511888880000 pode ver? @Rita")
    assert ponte.extras[-1]["mentions"] == [joao]
    assert '<span class="mencao" title="+55 (11) 88888-0000">@João ACME</span>' in r.text

    # Sem a ponte, a lista vem vazia (o @ continua como texto).
    ponte.fora = True
    assert "data-mencao" not in client.get(f"{url}/mencoes").text


def test_contato_que_chega_tem_o_botao_conversar(
    client: TestClient, db: Session, settings: Settings
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(
        settings,
        # O Abel já tem conversa, guardada sem o nono dígito (o celular antigo no WhatsApp).
        _msg(canal, "A0", "oi", jid="555499092800@s.whatsapp.net", push_name="Abel"),
        _msg(canal, "C1", "Abel Ediza", kind="contact", phone="5554999092800"),
        _msg(canal, "C2", "Pedro", kind="contact", phone="5521966665555"),
    )
    abel = _conversa(db, "555499092800@s.whatsapp.net")
    entrar(client, "ana@x.com")
    html = client.get(f"/whatsapp/conversa/{_conversa(db).public_id}").text
    # Com conversa, o botão a abre; sem ela, a janela de nova conversa com o nome e o telefone.
    assert re.search(rf'<a href="/whatsapp/conversa/{abel.public_id}"[^>]*>.*?Conversar</a>', html)
    assert re.search(
        r'<button type="button" data-abre-dialogo="nova-conversa" data-telefone="\+5521966665555"'
        r' data-nome="Pedro"[^>]*>.*?Conversar</button>',
        html,
    )
    assert 'id="nova-conversa"' in html


def _baloes(html: str, db: Session, *wa_ids: str) -> dict[str, str]:
    """As classes do balão de cada mensagem (pelo id do WhatsApp)."""
    classes = {}
    for wa_id in wa_ids:
        m = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.wa_id == wa_id))
        assert m is not None
        achou = re.search(rf'<div id="m-{m.id}" class="([^"]*)"', html)
        assert achou, wa_id
        classes[wa_id] = achou[1]
    return classes


def test_mensagens_seguidas_da_mesma_pessoa_ficam_juntas(
    client: TestClient, db: Session, settings: Settings
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    joao = {"jid": GRUPO_WA, "sender": "5511888880000@s.whatsapp.net", "push_name": "João ACME"}
    celular = {"from_me": True, "push_name": None}
    _chega(
        settings,
        _msg(canal, "S1", "um", **joao),
        _msg(canal, "S2", "dois", **joao),
        # O mesmo João pelo LID (antes de a ponte conhecer o par): continua junto.
        _msg(canal, "S3", "três", **{**joao, "sender": "123@lid"}),
        _msg(canal, "S4", "quatro", jid=GRUPO_WA, sender="5511777770000@s.whatsapp.net"),
        _msg(canal, "S5", "cinco", jid=GRUPO_WA, **celular),
        _msg(canal, "S6", "seis", jid=GRUPO_WA, **celular),
        # No dia seguinte, a sequência recomeça (com o separador do dia, sem o espaço a mais).
        _msg(
            canal,
            "S7",
            "sete",
            jid=GRUPO_WA,
            ts=int(datetime(2026, 11, 19, 13, 0, tzinfo=UTC).timestamp()),
            **celular,
        ),
        # Na conversa individual, o contato pelo LID e depois pelo número é a mesma sequência.
        _msg(canal, "C1", "oi", sender="999@lid"),
        _msg(canal, "C2", "tudo bem?"),
    )
    entrar(client, "ana@x.com")
    html = client.get(f"/whatsapp/conversa/{_conversa(db, GRUPO_WA).public_id}").text
    b = _baloes(html, db, "S1", "S2", "S3", "S4", "S5", "S6", "S7")
    # O primeiro de cada sequência fica solto; os seguintes encaixam nele (balao-seguinte).
    assert "balao-outro" in b["S1"] and "balao-seguinte" not in b["S1"]
    assert "balao-seguinte" in b["S2"] and "balao-seguinte" in b["S3"]
    assert "balao-seguinte" not in b["S4"]
    assert "balao-meu" in b["S5"] and "balao-seguinte" not in b["S5"]
    assert "balao-seguinte" in b["S6"]
    assert "balao-seguinte" not in b["S7"] and "mt-1.5" not in b["S7"] and "mt-1.5" in b["S4"]
    # O nome aparece só no primeiro; nos seguintes, só para o leitor de tela.
    assert html.count("João ACME</p>") == 1
    assert html.count('<span class="sr-only">João ACME: </span>') == 2

    html = client.get(f"/whatsapp/conversa/{_conversa(db).public_id}").text
    b = _baloes(html, db, "C1", "C2")
    assert "balao-seguinte" not in b["C1"] and "balao-seguinte" in b["C2"]
    # O botão de ir para o fim (o whatsapp.js mostra e conta as novas), fora do #mensagens.
    assert 'id="ir-ao-fim"' in html.split('id="mensagens"', 1)[0]
    assert 'data-rotulo-nova="Ir para o fim: 1 mensagem nova"' in html


def test_mensagem_de_outra_pessoa_do_ticketflow_fica_a_esquerda_como_num_grupo(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    criar_usuario(db, "bia@x.com", nome="Bia", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"), _msg(canal, "CEL1", "Pelo cel", from_me=True))
    chat = _conversa(db)
    url = f"/whatsapp/conversa/{chat.public_id}"
    for email, texto in (("ana@x.com", "Da Ana"), ("bia@x.com", "Da Bia")):
        entrar(client, email)
        client.post(f"{url}/enviar", data={"csrf_token": token_csrf(client), "texto": texto})
    [ana, bia], celular = [wa_id for *_, wa_id in ponte.enviadas], "CEL1"

    # Para a Bia: a dela à direita; a da Ana à esquerda, com o nome, no tom de colega (o do
    # balão enviado, mais fraco); a do celular, da empresa.
    b = _baloes(client.get(url).text, db, ana, bia, celular)
    assert "self-start" in b[ana] and "self-end" in b[bia] and "self-end" in b[celular]
    assert "bg-balao-colega" in b[ana] and "bg-balao-enviado" in b[bia]
    assert "Ana: Da Ana" in client.get("/whatsapp", params={"q": "Da"}).text

    entrar(client, "ana@x.com")
    b = _baloes(client.get(url).text, db, ana, bia, celular)
    assert "self-end" in b[ana] and "self-start" in b[bia] and "self-end" in b[celular]
    busca = client.get("/whatsapp", params={"q": "Da"}).text
    assert "Você: Da Ana" in busca and "Bia: Da Bia" in busca


def test_envio_vai_com_o_nome_em_negrito_e_aparece_em_cima_da_mensagem(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana Souza", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"))
    chat = _conversa(db)
    entrar(client, "ana@x.com")
    url = f"/whatsapp/conversa/{chat.public_id}/enviar"

    r = client.post(url, data={"csrf_token": token_csrf(client), "texto": "  Já vou ver  "})
    assert r.status_code == 200
    [(canal_id, jid, texto, wa_id)] = ponte.enviadas
    assert (canal_id, jid, texto) == (canal.public_id, CLIENTE, "*Ana Souza:*\nJá vou ver")
    enviada = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.wa_id == wa_id))
    assert enviada is not None and enviada.body == "Já vou ver" and enviada.status == "sent"
    assert "Ana Souza" in r.text and "Já vou ver" in r.text

    # A cópia que o WhatsApp devolve (mesmo id) não entra de novo; a mandada pelo celular entra.
    _chega(
        settings,
        _msg(canal, wa_id, "*Ana Souza:*\nJá vou ver", from_me=True, sender=None),
        _msg(canal, "CEL1", "Mandei pelo celular", from_me=True, sender=None),
    )
    assert len(db.scalars(select(WhatsAppMessage)).all()) == 3
    html = client.get(f"/whatsapp/conversa/{chat.public_id}").text
    assert "Pelo celular" in html and "*Ana Souza:*" not in html

    # Começada com "\\", vai sem a assinatura e sem o "\\" (o robô de outra empresa espera só a
    # opção); aqui fica como foi escrita. A cópia da edição que o WhatsApp devolve não muda nada.
    r = client.post(url, data={"csrf_token": token_csrf(client), "texto": "\\\\ 2"})
    assert r.status_code == 200 and ponte.enviadas[-1][2] == "2"
    sem_nome = db.scalar(
        select(WhatsAppMessage).where(WhatsAppMessage.wa_id == ponte.enviadas[-1][3])
    )
    assert sem_nome is not None and sem_nome.body == "\\\\ 2"
    evento = {"type": "edit", "channel": str(canal.public_id), "id": sem_nome.wa_id}
    _chega(settings, {**evento, "jid": CLIENTE, "from_me": True, "text": "2"})
    db.expire_all()
    assert sem_nome.body == "\\\\ 2" and sem_nome.edited_at is None
    r = client.post(url, data={"csrf_token": token_csrf(client), "texto": " \\\\ "})
    assert r.status_code == 422 and "Escreva a mensagem." in r.text
    # Com uma barra só (um comando), vai como foi escrita, com a assinatura.
    client.post(url, data={"csrf_token": token_csrf(client), "texto": "\\menu"})
    assert ponte.enviadas[-1][2] == "*Ana Souza:*\n\\menu"

    # Sem a assinatura, vai só o texto.
    canal.sign_messages = False
    db.commit()
    client.post(url, data={"csrf_token": token_csrf(client), "texto": "Pronto"})
    assert ponte.enviadas[-1][2] == "Pronto"

    r = client.post(url, data={"csrf_token": token_csrf(client), "texto": "   "})
    assert r.status_code == 422 and "Escreva a mensagem." in r.text


def test_envio_de_arquivos_vai_pela_fila_com_a_legenda_assinada(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"))
    chat = _conversa(db)
    entrar(client, "ana@x.com")
    r = client.post(
        f"/whatsapp/conversa/{chat.public_id}/enviar",
        data={"csrf_token": token_csrf(client), "texto": "Segue o orçamento"},
        files=[
            ("arquivos", ("orçamento.pdf", b"%PDF-1.7", "application/pdf")),
            ("arquivos", ("foto.png", b"\x89PNGfoto", "image/png")),
            ("arquivos", ("pagina.html", b"<script>alert(1)</script>", "text/html")),
        ],
    )
    assert r.status_code == 200
    pdf, foto, pagina = db.scalars(
        select(WhatsAppMessage).where(WhatsAppMessage.from_me).order_by(WhatsAppMessage.id)
    ).all()
    assert (pdf.kind, pdf.body, pdf.file_size) == ("document", "Segue o orçamento", 8)
    assert (foto.kind, foto.body, pagina.kind) == ("image", None, "document")
    assert all(m.status == "pending" for m in (pdf, foto, pagina))
    assert "orçamento.pdf" in r.text and f"/arquivo/{foto.id}" in r.text
    # O ícone pelo tipo: a etiqueta do PDF e, no tipo sem cor, a extensão.
    assert 'fill="#d93025"' in r.text and ">PDF</text>" in r.text and ">HTML</text>" in r.text
    jobs = db.scalars(select(Job.args).where(Job.task == "whatsapp.send")).all()
    assert sorted(j["message_id"] for j in jobs) == [pdf.id, foto.id, pagina.id]
    # Os da mesma conversa saem um por vez, na ordem (o `group_key`).
    grupos = db.scalars(select(Job.group_key).where(Job.task == "whatsapp.send")).all()
    assert set(grupos) == {f"whatsapp.chat:{chat.id}"}

    # O arquivo do cliente que não é foto, vídeo ou áudio só baixa, nunca abre na tela.
    html = client.get(f"/whatsapp/conversa/{chat.public_id}/arquivo/{pagina.id}")
    assert html.headers["content-type"] == "application/octet-stream"
    assert html.headers["content-disposition"].startswith("attachment")
    assert html.headers["cache-control"] == "private, max-age=31536000, immutable"
    # O PDF abre no leitor do navegador, numa aba nova; o Baixar da mensagem continua baixando.
    endereco = f"/whatsapp/conversa/{chat.public_id}/arquivo/{pdf.id}"
    assert re.search(rf'<a href="{endereco}" [^>]*target="_blank"', r.text)
    aberto = client.get(endereco)
    assert aberto.headers["content-type"] == "application/pdf"
    assert aberto.headers["content-disposition"].startswith("inline")
    baixado = client.get(endereco, params={"baixar": 1})
    assert baixado.headers["content-disposition"].startswith("attachment")

    async def enviar(sm: async_sessionmaker[AsyncSession]) -> None:
        async with sm() as s:
            for m in (pdf, foto):
                await whatsapp_messages.retry_send(s, ponte, m.id)

    rodar(settings, enviar)
    primeiro, segundo = ponte.midias
    assert primeiro["caption"] == "*Ana:*\nSegue o orçamento"
    assert (primeiro["kind"], primeiro["file_name"]) == ("document", "orçamento.pdf")
    assert segundo["caption"] == "*Ana:*" and segundo["path"] == foto.media_path
    assert (settings.whatsapp_dir / "media" / segundo["path"]).read_bytes() == b"\x89PNGfoto"
    db.expire_all()
    assert pdf.status == "sent"

    # De outro grupo: o arquivo não abre.
    criar_usuario(db, "caio@x.com", nome="Caio", grupos={"Infra": "member"})
    caio = TestClient(client.app)
    caio.portal = client.portal
    entrar(caio, "caio@x.com")
    assert caio.get(f"/whatsapp/conversa/{chat.public_id}/arquivo/{foto.id}").status_code == 403


def _gravado_no_chrome(pasta: Path) -> bytes:
    """Um segundo de áudio em WebM com Opus, como o Chrome grava."""
    arquivo = pasta / "gravado.webm"
    comando = ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=1"]
    subprocess.run([*comando, "-c:a", "libopus", str(arquivo)], check=True)  # noqa: S603
    return arquivo.read_bytes()


def test_audio_gravado_vai_como_mensagem_de_voz_em_ogg(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa, tmp_path: Path
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"))
    chat = _conversa(db)
    pergunta = db.scalars(select(WhatsAppMessage).where(WhatsAppMessage.wa_id == "M1")).one()
    entrar(client, "ana@x.com")
    url = f"/whatsapp/conversa/{chat.public_id}/enviar"
    r = client.post(
        url,
        data={"csrf_token": token_csrf(client), "texto": "", "responde": str(pergunta.id)},
        files={"gravacao": ("audio.webm", _gravado_no_chrome(tmp_path), "audio/webm;codecs=opus")},
    )
    assert r.status_code == 200
    voz = db.scalars(select(WhatsAppMessage).where(WhatsAppMessage.from_me)).one()
    assert (voz.kind, voz.mime_type, voz.body) == ("voice", "audio/ogg; codecs=opus", None)
    assert voz.reply_to_wa_id == "M1" and voz.status == "pending"
    salvo = settings.whatsapp_dir / "media" / str(voz.media_path)
    assert salvo.read_bytes()[:4] == b"OggS" and voz.file_size == salvo.stat().st_size
    assert [p.name for p in salvo.parent.iterdir()] == [salvo.name]  # a gravação não fica
    assert db.scalar(select(Job.args).where(Job.task == "whatsapp.send")) == {"message_id": voz.id}

    async def enviar(sm: async_sessionmaker[AsyncSession]) -> None:
        async with sm() as s:
            await whatsapp_messages.retry_send(s, ponte, voz.id)

    rodar(settings, enviar)
    enviada = ponte.midias[-1]
    assert (enviada["kind"], enviada["caption"]) == ("voice", None)  # sem a assinatura

    # O que o ffmpeg não lê: o erro na conversa, sem mensagem e sem arquivo.
    r = client.post(
        url,
        data={"csrf_token": token_csrf(client), "texto": ""},
        files={"gravacao": ("audio.webm", b"nada de audio", "audio/webm")},
    )
    assert r.status_code == 422 and "Não foi possível preparar o áudio gravado." in r.text
    assert db.scalars(select(WhatsAppMessage).where(WhatsAppMessage.from_me)).all() == [voz]
    assert [p.name for p in salvo.parent.iterdir()] == [salvo.name]


def test_disco_quase_cheio_recusa_o_arquivo(
    client: TestClient, db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"))
    chat = _conversa(db)
    entrar(client, "ana@x.com")
    monkeypatch.setattr(whatsapp_messages, "disk_ok", lambda _path: False)
    r = client.post(
        f"/whatsapp/conversa/{chat.public_id}/enviar",
        data={"csrf_token": token_csrf(client), "texto": ""},
        files=[("arquivos", ("a.pdf", b"x", "application/pdf"))],
    )
    assert r.status_code == 422 and "Espaço em disco insuficiente" in r.text
    assert db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.from_me)) is None


def test_sem_a_ponte_a_mensagem_espera_na_fila(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"))
    chat = _conversa(db)
    entrar(client, "ana@x.com")
    ponte.fora = True
    r = client.post(
        f"/whatsapp/conversa/{chat.public_id}/enviar",
        data={"csrf_token": token_csrf(client), "texto": "Oi!"},
    )
    assert r.status_code == 200 and "Enviando" in r.text
    mensagem = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.from_me))
    assert mensagem is not None and mensagem.status == "pending"
    job = db.scalar(select(Job).where(Job.task == "whatsapp.send"))
    assert job is not None and job.args == {"message_id": mensagem.id}

    # A fila tenta de novo: com a ponte de volta, a mensagem sai.
    ponte.fora = False

    async def reenviar(sm: async_sessionmaker[AsyncSession]) -> None:
        async with sm() as s:
            await whatsapp_messages.retry_send(s, ponte, mensagem.id)

    rodar(settings, reenviar)
    db.expire_all()
    assert mensagem.status == "sent" and ponte.enviadas[0][2] == "*Ana:*\nOi!"


def test_responder_cita_a_mensagem_aqui_e_no_whatsapp(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Qual o prazo?"), _msg(canal, "G1", "Oi", jid=GRUPO_WA))
    chat = _conversa(db)
    pergunta = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.wa_id == "M1"))
    do_grupo = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.wa_id == "G1"))
    assert pergunta is not None and do_grupo is not None
    entrar(client, "ana@x.com")
    url = f"/whatsapp/conversa/{chat.public_id}/enviar"
    html = client.get(f"/whatsapp/conversa/{chat.public_id}").text
    assert f'data-msg="{pergunta.id}"' in html and 'data-msg-copiar="Qual o prazo?"' in html
    assert 'data-emoji="👍"' in html  # o seletor de emojis do campo de escrever

    r = client.post(
        url, data={"csrf_token": token_csrf(client), "texto": "Amanhã", "responde": pergunta.id}
    )
    assert r.status_code == 200
    assert ponte.extras[-1] == {
        "quoted": {"id": "M1", "from_me": False, "participant": None, "text": "Qual o prazo?"},
        "forwarded": False,
        "mentions": None,
    }
    resposta = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.body == "Amanhã"))
    assert resposta is not None and resposta.reply_to_wa_id == "M1"
    assert f'href="#m-{pergunta.id}"' in r.text

    # De outra conversa: vai sem a citação.
    client.post(
        url, data={"csrf_token": token_csrf(client), "texto": "Outra", "responde": do_grupo.id}
    )
    assert ponte.extras[-1]["quoted"] is None

    # O cliente responde no WhatsApp: a citação aparece; a de uma mensagem que não está guardada,
    # não.
    _chega(
        settings,
        _msg(canal, "M2", "Ótimo", reply_to=resposta.wa_id),
        _msg(canal, "M3", "E aquilo?", reply_to="ANTIGA"),
    )
    html = client.get(f"/whatsapp/conversa/{chat.public_id}").text
    assert html.count(f'href="#m-{pergunta.id}"') == 1
    assert html.count(f'href="#m-{resposta.id}"') == 1
    assert html.count('href="#m-') == 2

    # No grupo, a citação leva quem mandou.
    grupo_wa = _conversa(db, GRUPO_WA)
    client.post(
        f"/whatsapp/conversa/{grupo_wa.public_id}/enviar",
        data={"csrf_token": token_csrf(client), "texto": "Oi!", "responde": do_grupo.id},
    )
    assert ponte.extras[-1] == {
        "quoted": {"id": "G1", "from_me": False, "participant": CLIENTE, "text": "Oi"},
        "forwarded": False,
        "mentions": None,
    }


def test_encaminhar_para_outras_conversas_do_numero(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    outro = "5511888880000@s.whatsapp.net"
    _chega(
        settings,
        _msg(canal, "M1", "Endereço: Rua A, 10"),
        _msg(canal, "F1", None, kind="image", mime="image/jpeg"),
        _msg(canal, "O1", "Oi", jid=outro, sender=outro, push_name="João"),
        _msg(canal, "E1", "Veja", jid=outro, sender=outro, forwarded=True),
    )
    chat, destino = _conversa(db), _conversa(db, outro)
    texto = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.wa_id == "M1"))
    foto = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.wa_id == "F1"))
    assert texto is not None and foto is not None
    entrar(client, "ana@x.com")
    html = client.get(f"/whatsapp/conversa/{chat.public_id}").text
    # A janela lista as outras conversas quando abre (não vêm com a conversa); a foto ainda não
    # baixada não encaminha.
    para = 'name="para" value="{}"'
    destinos = f"/whatsapp/conversa/{chat.public_id}/destinos"
    assert f'hx-get="{destinos}"' in html and 'name="para"' not in html
    lista = client.get(destinos).text
    assert para.format(destino.public_id) in lista and para.format(chat.public_id) not in lista
    assert f"/mensagem/{texto.id}/encaminhar" in html
    assert f"/mensagem/{foto.id}/encaminhar" not in html

    volta = f"/whatsapp/conversa/{chat.public_id}?filtro=todas"
    r = client.post(
        f"/whatsapp/conversa/{chat.public_id}/mensagem/{texto.id}/encaminhar",
        data={"csrf_token": token_csrf(client), "volta": volta, "para": [str(destino.public_id)]},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == volta
    copia = db.scalar(
        select(WhatsAppMessage).where(
            WhatsAppMessage.chat_id == destino.id, WhatsAppMessage.from_me
        )
    )
    assert copia is not None and copia.forwarded and copia.body == "Endereço: Rua A, 10"
    job = db.scalar(select(Job.args).where(Job.task == "whatsapp.send"))
    assert job == {"message_id": copia.id}

    async def enviar(sm: async_sessionmaker[AsyncSession]) -> None:
        async with sm() as s:
            await whatsapp_messages.retry_send(s, ponte, copia.id)

    rodar(settings, enviar)
    # Vai como estava (sem a assinatura), marcada como encaminhada.
    assert ponte.enviadas[-1][1:3] == (outro, "Endereço: Rua A, 10")
    assert ponte.extras[-1] == {"quoted": None, "forwarded": True, "mentions": None}
    html = client.get(f"/whatsapp/conversa/{destino.public_id}").text
    assert html.count("Encaminhada") == 2  # a nossa e a que chegou encaminhada

    # O arquivo baixado encaminha apontando para o mesmo; sem destino válido, o aviso.
    foto.media_path = "in/x/F1"
    db.commit()
    url = f"/whatsapp/conversa/{chat.public_id}/mensagem/{foto.id}/encaminhar"
    client.post(url, data={"csrf_token": token_csrf(client), "para": [str(destino.public_id)]})
    db.expire_all()
    copia_foto = db.scalar(
        select(WhatsAppMessage).where(
            WhatsAppMessage.media_path == "in/x/F1", WhatsAppMessage.from_me
        )
    )
    assert copia_foto is not None and (copia_foto.kind, copia_foto.forwarded) == ("image", True)
    r = client.post(url, data={"csrf_token": token_csrf(client), "para": [str(uuid.uuid4())]})
    assert "Escolha para quem encaminhar." in r.text
    # A mensagem de outra conversa não encaminha por esta.
    r = client.post(
        f"/whatsapp/conversa/{destino.public_id}/mensagem/{texto.id}/encaminhar",
        data={"csrf_token": token_csrf(client), "para": [str(chat.public_id)]},
    )
    assert "Mensagem não encontrada." in r.text


def test_anexar_contato_e_localizacao(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    outro = "5511988887777@s.whatsapp.net"
    _chega(
        settings,
        _msg(canal, "M1", "Oi"),
        _msg(canal, "O1", "Olá", jid=outro, sender=outro, push_name="João"),
    )
    chat, joao = _conversa(db), _conversa(db, outro)
    entrar(client, "ana@x.com")
    base = f"/whatsapp/conversa/{chat.public_id}"
    html = client.get(base).text
    # O menu Anexar e, na janela do contato, os contatos do número (quando ela abre).
    assert "Localização atual" in html and 'data-abre-dialogo="contato"' in html
    assert 'data-abre-dialogo="rapidas"' in html and 'id="sugestoes-rapidas"' in html
    assert f'hx-get="{base}/contatos"' in html and 'name="contato"' not in html
    assert f'name="contato" value="{joao.public_id}"' in client.get(f"{base}/contatos").text

    # A localização atual: as coordenadas do navegador.
    dados = {"csrf_token": token_csrf(client), "latitude": "-23.55", "longitude": "-46.63"}
    r = client.post(f"{base}/localizacao", data=dados)
    assert r.status_code == 200 and "https://www.google.com/maps?q=-23.55,-46.63" in r.text
    assert ponte.outros[-1] == {
        "tipo": "location",
        "jid": CLIENTE,
        "latitude": -23.55,
        "longitude": -46.63,
        "name": None,
        "quoted": None,
        "forwarded": False,
    }
    r = client.post(f"{base}/localizacao", data={**dados, "latitude": "91"})
    assert r.status_code == 422 and "Não foi possível obter a localização." in r.text

    # O contato escolhido na lista e o digitado (o telefone só com os dígitos).
    token = token_csrf(client)
    r = client.post(f"{base}/contato", data={"csrf_token": token, "contato": str(joao.public_id)})
    # No balão (não na janela de contatos, que também mostra o João).
    baloes = r.text.split('id="mensagens"', 1)[1].split('id="escrever"', 1)[0]
    assert r.status_code == 200 and "+55 (11) 98888-7777" in baloes
    assert (ponte.outros[-1]["name"], ponte.outros[-1]["phone"]) == ("João", "5511988887777")
    dados = {"csrf_token": token, "nome": " Carlos  Lima ", "telefone": "+55 (11) 97777-6666"}
    client.post(f"{base}/contato", data=dados)
    assert (ponte.outros[-1]["name"], ponte.outros[-1]["phone"]) == ("Carlos Lima", "5511977776666")
    r = client.post(f"{base}/contato", data={**dados, "telefone": "9999"})
    assert r.status_code == 422 and "com o código do país e o DDD" in r.text
    r = client.post(f"{base}/contato", data={"csrf_token": token})
    assert r.status_code == 422 and "Escolha um contato ou informe" in r.text

    # O contato e a localização que chegam do cliente aparecem do mesmo jeito.
    _chega(
        settings,
        _msg(canal, "C1", "Pedro", kind="contact", phone="5521966665555"),
        _msg(canal, "L1", "Loja", kind="location", latitude=-22.9, longitude=-43.2),
    )
    html = client.get(base).text
    assert "+55 (21) 96666-5555" in html and "https://www.google.com/maps?q=-22.9,-43.2" in html
    assert 'data-msg-copiar="+5521966665555"' in html

    # A localização encaminha com as coordenadas.
    loja = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.wa_id == "L1"))
    assert loja is not None
    client.post(
        f"{base}/mensagem/{loja.id}/encaminhar",
        data={"csrf_token": token, "para": [str(joao.public_id)]},
    )
    copia = db.scalar(
        select(WhatsAppMessage).where(WhatsAppMessage.chat_id == joao.id, WhatsAppMessage.from_me)
    )
    assert copia is not None
    assert (copia.kind, copia.latitude, copia.body, copia.forwarded) == (
        "location",
        -22.9,
        "Loja",
        True,
    )


def test_apagar_para_todos_so_a_propria_e_no_prazo(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    criar_usuario(db, "bia@x.com", nome="Bia", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"))
    chat = _conversa(db)
    base = f"/whatsapp/conversa/{chat.public_id}"
    entrar(client, "ana@x.com")
    client.post(f"{base}/enviar", data={"csrf_token": token_csrf(client), "texto": "Errei"})
    errada = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.body == "Errei"))
    do_cliente = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.wa_id == "M1"))
    assert errada is not None and do_cliente is not None and errada.status == "sent"
    apagar = f"{base}/mensagem/{errada.id}/apagar"
    html = client.get(base).text
    assert f'data-msg-apagar="{apagar}"' in html and f"/mensagem/{do_cliente.id}/apagar" not in html

    # Outra pessoa do grupo não apaga a da Ana (nem vê a opção).
    bia = outra_sessao(client)
    entrar(bia, "bia@x.com")
    assert f'action="{apagar}"' not in bia.get(base).text
    r = bia.post(apagar, data={"csrf_token": token_csrf(bia)})
    assert r.status_code == 422 and "Só quem mandou a mensagem pode apagá-la." in r.text

    # Sem a ponte, não apaga (o cliente continuaria vendo).
    ponte.fora = True
    r = client.post(apagar, data={"csrf_token": token_csrf(client)})
    assert r.status_code == 422 and errada.deleted_at is None
    ponte.fora = False
    r = client.post(apagar, data={"csrf_token": token_csrf(client)})
    assert r.status_code == 200 and "Você apagou esta mensagem" in r.text and "Errei" not in r.text
    assert ponte.apagadas == [(CLIENTE, errada.wa_id)]
    db.expire_all()
    assert errada.deleted_at is not None and errada.body is None
    assert "Mensagem apagada" in bia.get(base).text

    # Fora do prazo do WhatsApp (2 dias), não.
    client.post(f"{base}/enviar", data={"csrf_token": token_csrf(client), "texto": "Antiga"})
    antiga = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.body == "Antiga"))
    assert antiga is not None
    antiga.sent_at = datetime.now(UTC) - timedelta(days=3)
    db.commit()
    assert f"/mensagem/{antiga.id}/apagar" not in client.get(base).text
    r = client.post(f"{base}/mensagem/{antiga.id}/apagar", data={"csrf_token": token_csrf(client)})
    assert r.status_code == 422 and "até 2 dias depois do envio" in r.text

    # O cliente apaga a dele no WhatsApp: aparece como apagada (a conversa aberta se atualiza).
    versao = _versao(client.get(base).text)
    _chega(
        settings, {"type": "revoke", "channel": str(canal.public_id), "id": "M1", "jid": CLIENTE}
    )
    db.expire_all()
    assert do_cliente.deleted_at is not None and do_cliente.body is None
    r = client.get(base, params={"versao": versao})
    assert r.status_code == 200
    assert client.get(base, params={"versao": _versao(r.text)}).status_code == 204
    html = client.get(base).text
    # No balão (com o ícone) e, por ser a última da conversa, na prévia da lista.
    assert html.count("</svg>Mensagem apagada</p>") == 1 and ">Oi<" not in html


def test_aviso_de_apagar_ou_editar_so_vale_de_quem_escreveu(
    db: Session, settings: Settings
) -> None:
    """O aviso traz o id da mensagem, que quem manda escolhe: um contato não reescreve a nossa
    nem apaga a de outra conversa, e no grupo um participante não mexe na de outro."""
    canal = _numero(db)
    joao, ana, bia = (
        "5511888880000@s.whatsapp.net",
        "5511777770000@s.whatsapp.net",
        "5511666660000@s.whatsapp.net",
    )
    _chega(
        settings,
        _msg(canal, "NOSSA", "O reembolso foi negado.", from_me=True, sender=None),
        _msg(canal, "M1", "Segue o comprovante"),
        _msg(canal, "J1", "Oi", jid=joao, sender=joao),
        _msg(canal, "G1", "Pix: chave 1", jid=GRUPO_WA, sender=ana, chat_name="Grupo"),
    )
    aviso = {"channel": str(canal.public_id), "from_me": False}
    _chega(
        settings,
        # O João, pela conversa dele, com os ids da conversa da Maria.
        {**aviso, "type": "edit", "jid": joao, "sender": joao, "id": "NOSSA", "text": "Aprovado"},
        {**aviso, "type": "revoke", "jid": joao, "sender": joao, "id": "M1"},
        # A Maria, na conversa dela, com o id da nossa mensagem.
        {
            **aviso,
            "type": "edit",
            "jid": CLIENTE,
            "sender": CLIENTE,
            "id": "NOSSA",
            "text": "Aprovado",
        },
        {**aviso, "type": "revoke", "jid": CLIENTE, "sender": CLIENTE, "id": "NOSSA"},
        # No grupo, a Bia com o id da mensagem da Ana.
        {
            **aviso,
            "type": "edit",
            "jid": GRUPO_WA,
            "sender": bia,
            "id": "G1",
            "text": "Pix: chave 2",
        },
        {**aviso, "type": "revoke", "jid": GRUPO_WA, "sender": bia, "id": "G1"},
    )

    def mensagem(wa_id: str) -> WhatsAppMessage:
        db.expire_all()
        found = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.wa_id == wa_id))
        assert found is not None
        return found

    assert (
        mensagem("NOSSA").body == "O reembolso foi negado." and mensagem("NOSSA").deleted_at is None
    )
    assert mensagem("M1").deleted_at is None
    assert mensagem("G1").body == "Pix: chave 1" and mensagem("G1").deleted_at is None
    # Quem escreveu edita e apaga: a Ana no grupo, a Maria a dela e nós (pelo celular) a nossa.
    _chega(
        settings,
        {
            **aviso,
            "type": "edit",
            "jid": GRUPO_WA,
            "sender": ana,
            "id": "G1",
            "text": "Pix: chave 3",
        },
        {**aviso, "type": "revoke", "jid": CLIENTE, "sender": CLIENTE, "id": "M1"},
        {
            **aviso,
            "type": "edit",
            "jid": CLIENTE,
            "from_me": True,
            "sender": None,
            "id": "NOSSA",
            "text": "Negado.",
        },
    )
    assert mensagem("G1").body == "Pix: chave 3"
    assert mensagem("M1").deleted_at is not None
    assert mensagem("NOSSA").body == "Negado."


def test_arquivo_baixado_so_entra_na_mensagem_de_quem_mandou(
    db: Session, settings: Settings
) -> None:
    """O id é escolhido por quem manda: o arquivo de outra pessoa com o mesmo id não entra no lugar
    do da mensagem, e o primeiro arquivo fica."""
    canal = _numero(db)
    ana, bia = "5511777770000@s.whatsapp.net", "5511666660000@s.whatsapp.net"
    _chega(
        settings,
        _msg(canal, "G1", None, jid=GRUPO_WA, sender=ana, kind="document", mime="application/pdf"),
    )
    arquivo = {
        "type": "media",
        "channel": str(canal.public_id),
        "jid": GRUPO_WA,
        "id": "G1",
        "from_me": False,
    }
    _chega(settings, {**arquivo, "sender": bia, "path": "in/c/bia/G1", "mime": "application/pdf"})

    def caminho() -> str | None:
        db.expire_all()
        return db.scalar(select(WhatsAppMessage.media_path).where(WhatsAppMessage.wa_id == "G1"))

    assert caminho() is None
    _chega(settings, {**arquivo, "sender": ana, "path": "in/c/ana/G1", "mime": "application/pdf"})
    assert caminho() == "in/c/ana/G1"
    _chega(settings, {**arquivo, "sender": ana, "path": "in/c/ana/outro", "mime": "text/html"})
    assert caminho() == "in/c/ana/G1"


def test_editar_so_o_proprio_texto_e_no_prazo(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    criar_usuario(db, "bia@x.com", nome="Bia", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"))
    chat = _conversa(db)
    base = f"/whatsapp/conversa/{chat.public_id}"
    entrar(client, "ana@x.com")
    client.post(f"{base}/enviar", data={"csrf_token": token_csrf(client), "texto": "Amanah"})
    minha = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.body == "Amanah"))
    assert minha is not None
    html = client.get(base).text
    assert 'data-msg-editar="Amanah"' in html and 'id="editando"' in html
    assert html.count("data-msg-editar=") == 1  # a do cliente não edita

    # Editar: muda aqui e no WhatsApp (com a assinatura de novo), sem mandar outra.
    dados = {"csrf_token": token_csrf(client), "texto": " Amanhã ", "edita": str(minha.id)}
    r = client.post(f"{base}/enviar", data=dados)
    assert r.status_code == 200 and "Amanhã" in r.text and "Editada" in r.text
    assert ponte.editadas == [(minha.wa_id, "*Ana:*\nAmanhã")]
    assert len(ponte.enviadas) == 1
    db.expire_all()
    assert minha.body == "Amanhã" and minha.edited_at is not None
    # A cópia da edição que o WhatsApp devolve (com a assinatura) não muda nada.
    evento = {"type": "edit", "channel": str(canal.public_id), "id": minha.wa_id}
    _chega(settings, {**evento, "jid": CLIENTE, "from_me": True, "text": "*Ana:*\nAmanhã"})
    db.expire_all()
    assert minha.body == "Amanhã"

    # Outra pessoa não edita a da Ana; vazio não vai; sem a ponte, não muda.
    bia = outra_sessao(client)
    entrar(bia, "bia@x.com")
    r = bia.post(f"{base}/enviar", data={**dados, "csrf_token": token_csrf(bia), "texto": "x"})
    assert r.status_code == 422 and "Só dá para editar o texto" in r.text
    r = client.post(f"{base}/enviar", data={**dados, "texto": "  "})
    assert r.status_code == 422 and "Escreva a mensagem." in r.text
    ponte.fora = True
    r = client.post(f"{base}/enviar", data={**dados, "texto": "Depois"})
    assert r.status_code == 422 and "A ponte do WhatsApp não está rodando." in r.text
    ponte.fora = False
    db.expire_all()
    assert minha.body == "Amanhã"

    # Depois dos 15 minutos do WhatsApp, não.
    minha.sent_at = datetime.now(UTC) - timedelta(minutes=16)
    db.commit()
    assert "data-msg-editar=" not in client.get(base).text
    r = client.post(f"{base}/enviar", data={**dados, "texto": "Tarde"})
    assert r.status_code == 422 and "até 15 minutos depois do envio" in r.text

    # O cliente edita a dele no WhatsApp: o texto novo, com "Editada" (a conversa aberta se
    # atualiza).
    versao = _versao(client.get(base).text)
    _chega(settings, {**evento, "id": "M1", "jid": CLIENTE, "text": "Oi, tudo bem?"})
    r = client.get(base, params={"versao": versao})
    assert r.status_code == 200
    assert client.get(base, params={"versao": _versao(r.text)}).status_code == 204
    html = client.get(base).text
    assert "Oi, tudo bem?" in html and html.count(">Editada<") == 2


def test_reacoes_ver_e_reagir_em_nome_do_numero(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    """As reações que chegam aparecem no pé do balão (quem reagiu, ao passar o mouse); pelo menu, a
    pessoa reage em nome do número, que tem uma reação só, como no WhatsApp."""
    ana = criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    bia_id = criar_usuario(db, "bia@x.com", nome="Bia", grupos={"Suporte": "member"}).id
    canal = _numero(db)
    joao, rita = "5511888880000@s.whatsapp.net", "5511777770000@s.whatsapp.net"
    _chega(
        settings,
        _msg(canal, "M1", "Oi"),
        _msg(canal, "J1", "Olá", jid=joao, sender=joao),
        _msg(canal, "G1", "Bom dia", jid=GRUPO_WA, sender=rita, push_name="Rita", chat_name="ACME"),
    )
    chat = _conversa(db)
    base = f"/whatsapp/conversa/{chat.public_id}"
    m1 = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.wa_id == "M1"))
    assert m1 is not None
    reagir = f"{base}/mensagem/{m1.id}/reagir"
    entrar(client, "ana@x.com")
    html = client.get(base).text
    assert f'data-msg-reagir="{reagir}"' in html and "data-msg-reacao=" not in html

    def reacoes() -> dict[str, str] | None:
        db.expire_all()
        return db.scalar(select(WhatsAppMessage.reactions).where(WhatsAppMessage.id == m1.id))

    # O cliente reage: a conversa aberta se atualiza e mostra a reação.
    versao = _versao(html)
    evento = {"type": "reaction", "channel": str(canal.public_id), "id": "M1", "from_me": False}
    _chega(settings, {**evento, "jid": CLIENTE, "sender": CLIENTE, "emoji": "❤️"})
    r = client.get(base, params={"versao": versao})
    assert r.status_code == 200 and "Reações: Maria Cliente: ❤️" in r.text
    # O João não reage, pela conversa dele, à mensagem da Maria.
    _chega(settings, {**evento, "jid": joao, "sender": joao, "emoji": "😂"})
    assert reacoes() == {CLIENTE: "❤️"}

    # A Ana reage pelo número: vai à ponte com a chave da mensagem.
    r = client.post(reagir, data={"csrf_token": token_csrf(client), "emoji": "👍"})
    assert r.status_code == 200 and 'title="Você: 👍\nMaria Cliente: ❤️"' in r.text
    assert ponte.reacoes == [(CLIENTE, {"id": "M1", "from_me": False, "participant": None}, "👍")]
    assert reacoes() == {CLIENTE: "❤️", f"me:{ana.id}": "👍"}

    # A Bia vê a da Ana (o menu marca o emoji); a dela substitui a do número.
    bia = outra_sessao(client)
    entrar(bia, "bia@x.com")
    html = bia.get(base).text
    assert "Ana: 👍" in html and 'data-msg-reacao="👍"' in html
    r = bia.post(reagir, data={"csrf_token": token_csrf(bia), "emoji": "🙏"})
    assert r.status_code == 200 and "Você: 🙏" in r.text and "Ana: 👍" not in r.text
    assert reacoes() == {CLIENTE: "❤️", f"me:{bia_id}": "🙏"}
    # O mesmo emoji de novo tira a reação.
    bia.post(reagir, data={"csrf_token": token_csrf(bia), "emoji": "🙏"})
    assert ponte.reacoes[-1][2] == ""
    assert reacoes() == {CLIENTE: "❤️"}

    # Pelo celular, o número reage; a reação que o cliente tira some.
    _chega(settings, {**evento, "jid": CLIENTE, "from_me": True, "sender": None, "emoji": "😂"})
    _chega(settings, {**evento, "jid": CLIENTE, "sender": CLIENTE, "emoji": ""})
    assert reacoes() == {"me": "😂"}
    assert "Pelo celular: 😂" in client.get(base).text

    # No grupo, a chave leva quem escreveu, e a reação mostra o nome dele.
    g1 = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.wa_id == "G1"))
    assert g1 is not None
    grupo_url = f"/whatsapp/conversa/{_conversa(db, GRUPO_WA).public_id}"
    client.post(
        f"{grupo_url}/mensagem/{g1.id}/reagir",
        data={"csrf_token": token_csrf(client), "emoji": "👍"},
    )
    assert ponte.reacoes[-1] == (
        GRUPO_WA,
        {"id": "G1", "from_me": False, "participant": rita},
        "👍",
    )
    _chega(settings, {**evento, "id": "G1", "jid": GRUPO_WA, "sender": rita, "emoji": "🎉"})
    assert "Rita: 🎉" in client.get(grupo_url).text

    # Texto não é reação; a mensagem apagada não tem reações.
    r = client.post(reagir, data={"csrf_token": token_csrf(client), "emoji": "ok"})
    assert r.status_code == 422 and "Escolha um emoji para reagir." in r.text
    _chega(settings, {**evento, "type": "revoke", "jid": CLIENTE, "sender": CLIENTE})
    assert reacoes() is None
    r = client.post(reagir, data={"csrf_token": token_csrf(client), "emoji": "👍"})
    assert r.status_code == 422 and len(ponte.reacoes) == 4


def test_fixar_mensagens_para_todos_e_ver_as_fixadas_por_outros(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    """Fixar pelo menu escolhe o prazo e vai à ponte em nome do número; a faixa no topo da conversa
    mostra as fixadas por qualquer um (a equipe, o celular, o contato), até 3; a 4ª tira a mais
    antiga; desafixar e apagar tiram da faixa."""
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    criar_usuario(db, "bia@x.com", nome="Bia", grupos={"Suporte": "member"})
    canal = _numero(db)
    rita = "5511777770000@s.whatsapp.net"
    _chega(
        settings,
        *(_msg(canal, f"M{i}", f"Mensagem {i}") for i in range(1, 5)),
        _msg(canal, "G1", "Bom dia", jid=GRUPO_WA, sender=rita, push_name="Rita", chat_name="ACME"),
    )
    chat = _conversa(db)
    base = f"/whatsapp/conversa/{chat.public_id}"
    ids = {
        m.wa_id: m.id
        for m in db.scalars(select(WhatsAppMessage).where(WhatsAppMessage.chat_id == chat.id))
    }
    fixar = f"{base}/mensagem/{ids['M1']}/fixar"
    entrar(client, "ana@x.com")
    html = client.get(base).text
    assert f'data-msg-fixar="{fixar}"' in html and "data-fixadas" not in html
    assert 'id="fixar"' in html  # a janela do prazo

    # A Ana fixa por 24 horas: vai à ponte com a chave da mensagem; a faixa mostra a fixada.
    csrf = token_csrf(client)
    r = client.post(fixar, data={"csrf_token": csrf, "duracao": "86400"})
    assert r.status_code == 200 and "data-fixadas" in r.text and "Fixada por Você" in r.text
    assert f'data-msg-fixar="{fixar}" data-msg-fixada' in r.text
    assert ponte.fixadas == [(CLIENTE, {"id": "M1", "from_me": False, "participant": None}, 86400)]
    db.expire_all()
    m1 = db.get(WhatsAppMessage, ids["M1"])
    assert m1 is not None and m1.pinned_by and m1.pinned_until and m1.pinned_at
    assert m1.pinned_until - m1.pinned_at == timedelta(hours=24)

    # A Bia vê quem fixou. Outro prazo não vale.
    bia = outra_sessao(client)
    entrar(bia, "bia@x.com")
    assert "Fixada por Ana" in bia.get(base).text
    r = client.post(fixar, data={"csrf_token": csrf, "duracao": "60"})
    assert r.status_code == 422 and "Escolha por quanto tempo fixar." in r.text

    # O cliente fixa outra pelo WhatsApp e o número, pelo celular, mais uma: a conversa aberta se
    # atualiza e mostra as três, da fixada por último para trás.
    versao = _versao(client.get(base).text)
    agora = int(time.time())
    evento = {"type": "pin", "channel": str(canal.public_id), "jid": CLIENTE, "pinned": True}
    _chega(
        settings,
        {
            **evento,
            "id": "M2",
            "from_me": False,
            "sender": CLIENTE,
            "seconds": 604800,
            "ts": agora + 10,
        },
    )
    _chega(
        settings,
        {
            **evento,
            "id": "M3",
            "from_me": True,
            "sender": None,
            "seconds": 2592000,
            "ts": agora + 11,
        },
    )
    r = client.get(base, params={"versao": versao})
    assert r.status_code == 200
    faixa = r.text[
        r.text.index("data-fixadas") : r.text.index("</nav>", r.text.index("data-fixadas"))
    ]
    assert faixa.count("data-fixada-item") == 3
    assert faixa.index("Mensagem 3") < faixa.index("Mensagem 2") < faixa.index("Mensagem 1")
    assert "Fixada por Pelo celular" in faixa and "Fixada por Maria Cliente" in faixa
    assert client.get(base, params={"versao": _versao(r.text)}).status_code == 204

    # A 4ª tira a fixada há mais tempo (a da Ana).
    client.post(
        f"{base}/mensagem/{ids['M4']}/fixar", data={"csrf_token": csrf, "duracao": "604800"}
    )
    db.expire_all()
    fixadas = db.scalars(
        select(WhatsAppMessage.wa_id).where(WhatsAppMessage.pinned_until.is_not(None))
    ).all()
    assert sorted(fixadas) == ["M2", "M3", "M4"]

    # O cliente desafixa a dele; o aviso antigo (o histórico fora de ordem) não fixa de novo.
    _chega(
        settings,
        {
            **evento,
            "id": "M2",
            "from_me": False,
            "sender": CLIENTE,
            "pinned": False,
            "ts": agora + 12,
        },
    )
    _chega(
        settings,
        {
            **evento,
            "id": "M2",
            "from_me": False,
            "sender": CLIENTE,
            "seconds": 604800,
            "ts": agora + 10,
        },
    )
    # O de prazo já vencido também não.
    _chega(
        settings,
        {
            **evento,
            "id": "M1",
            "from_me": False,
            "sender": CLIENTE,
            "seconds": 86400,
            "ts": agora - 90000,
        },
    )
    db.expire_all()
    fixadas = db.scalars(
        select(WhatsAppMessage.wa_id).where(WhatsAppMessage.pinned_until.is_not(None))
    ).all()
    assert sorted(fixadas) == ["M3", "M4"]

    # Desafixar pelo menu ("0"); a apagada sai da faixa.
    r = client.post(f"{base}/mensagem/{ids['M4']}/fixar", data={"csrf_token": csrf, "duracao": "0"})
    assert r.status_code == 200 and ponte.fixadas[-1][2] == 0
    _chega(
        settings,
        {
            "type": "revoke",
            "channel": str(canal.public_id),
            "jid": CLIENTE,
            "id": "M3",
            "from_me": False,
            "sender": CLIENTE,
        },
    )
    assert "data-fixadas" not in client.get(base).text

    # O prazo vencido sai da faixa sozinho.
    db.execute(
        update(WhatsAppMessage)
        .where(WhatsAppMessage.id == ids["M2"])
        .values(
            pinned_at=func.now() - timedelta(days=2), pinned_until=func.now() - timedelta(days=1)
        )
    )
    db.commit()
    assert "data-fixadas" not in client.get(base).text

    # No grupo, a chave leva quem escreveu.
    g1 = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.wa_id == "G1"))
    assert g1 is not None
    grupo_url = f"/whatsapp/conversa/{_conversa(db, GRUPO_WA).public_id}"
    client.post(
        f"{grupo_url}/mensagem/{g1.id}/fixar", data={"csrf_token": csrf, "duracao": "604800"}
    )
    assert ponte.fixadas[-1] == (
        GRUPO_WA,
        {"id": "G1", "from_me": False, "participant": rita},
        604800,
    )


def test_gifs_salvos_do_numero_salvar_enviar_e_tirar(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    """O GIF que chega entra na biblioteca do número pelo menu da mensagem (uma cópia, uma vez só);
    pelo painel, sai como GIF (respondendo), e tirar da biblioteca não leva o arquivo do enviado."""
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    joao = "5511888880000@s.whatsapp.net"
    _chega(
        settings,
        _msg(canal, "M1", "Oi"),
        _msg(canal, "G1", None, kind="gif"),
        _msg(canal, "J1", "Olá", jid=joao, sender=joao),
    )
    media = media_dir(settings)
    (media / "in" / "c").mkdir(parents=True)
    (media / "in" / "c" / "G1").write_bytes(b"mp4-do-gif")
    _chega(
        settings,
        {
            "type": "media",
            "channel": str(canal.public_id),
            "jid": CLIENTE,
            "id": "G1",
            "path": "in/c/G1",
            "mime": "video/mp4",
            "size": 10,
        },
    )
    chat = _conversa(db)
    base = f"/whatsapp/conversa/{chat.public_id}"
    gif_msg = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.wa_id == "G1"))
    texto = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.wa_id == "M1"))
    assert gif_msg is not None and texto is not None
    entrar(client, "ana@x.com")
    html = client.get(base).text
    salvar = f"{base}/mensagem/{gif_msg.id}/salvar-gif"
    assert f'data-msg-salvar-gif="{salvar}"' in html
    assert f'data-msg-salvar-gif="{base}/mensagem/{texto.id}/salvar-gif"' not in html
    # O painel vem quando abre; vazio, diz como salvar.
    assert f'hx-get="{base}/gifs"' in html and 'id="form-gif"' in html
    assert "Nenhum GIF salvo ainda." in client.get(f"{base}/gifs").text

    # Salvo duas vezes, entra uma vez só, com uma cópia do arquivo.
    for _ in range(2):
        assert client.post(salvar, data={"csrf_token": token_csrf(client)}).status_code == 204
    db.expire_all()
    gif = db.scalars(select(WhatsAppGif)).one()
    copia = media / gif.media_path
    assert gif.media_path.startswith(f"gifs/{canal.public_id}/")
    assert copia.read_bytes() == b"mp4-do-gif"
    painel = client.get(f"{base}/gifs").text
    assert f'data-gif="{gif.id}"' in painel and f'src="{base}/gifs/{gif.id}"' in painel
    arquivo = client.get(f"{base}/gifs/{gif.id}")
    assert arquivo.content == b"mp4-do-gif" and arquivo.headers["content-type"] == "video/mp4"
    # A mensagem de texto não é GIF.
    r = client.post(
        f"{base}/mensagem/{texto.id}/salvar-gif", data={"csrf_token": token_csrf(client)}
    )
    assert r.status_code == 404 and r.text == "Mensagem não encontrada."

    # Enviar pelo painel: GIF (o MP4 que toca em loop), respondendo, pela fila.
    r = client.post(
        f"{base}/gif",
        data={"csrf_token": token_csrf(client), "gif": str(gif.id), "responde": str(texto.id)},
    )
    assert r.status_code == 200
    enviado = db.scalar(
        select(WhatsAppMessage).where(WhatsAppMessage.from_me, WhatsAppMessage.kind == "gif")
    )
    assert enviado is not None and enviado.mime_type == "video/mp4"
    assert enviado.reply_to_wa_id == "M1" and enviado.media_path
    assert db.scalar(select(Job.args).where(Job.task == "whatsapp.send")) == {
        "message_id": enviado.id
    }
    r = client.post(f"{base}/gif", data={"csrf_token": token_csrf(client), "gif": "999"})
    assert r.status_code == 422 and "GIF não encontrado." in r.text

    # Encaminhado, o GIF continua GIF.
    destino = _conversa(db, joao)
    client.post(
        f"{base}/mensagem/{gif_msg.id}/encaminhar",
        data={"csrf_token": token_csrf(client), "para": [str(destino.public_id)]},
    )
    assert (
        db.scalar(
            select(WhatsAppMessage.kind).where(
                WhatsAppMessage.chat_id == destino.id, WhatsAppMessage.from_me
            )
        )
        == "gif"
    )

    # Tirar da biblioteca apaga a cópia; o enviado tem a dele.
    r = client.post(f"{base}/gifs/{gif.id}/remover", data={"csrf_token": token_csrf(client)})
    assert r.status_code == 200 and "Nenhum GIF salvo ainda." in r.text
    assert not copia.exists() and (media / enviado.media_path).read_bytes() == b"mp4-do-gif"
    assert client.get(f"{base}/gifs/{gif.id}").status_code == 404


# Mensagens automáticas (a página do número, só o administrador) -------------------------------


def _agora(minutos: int = 0) -> int:
    return int((datetime.now(UTC) - timedelta(minutes=minutos)).timestamp())


def test_resposta_automatica_fora_do_expediente_com_a_pausa(
    client: TestClient,
    db: Session,
    settings: Settings,
    ponte: PonteFalsa,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    url = f"/admin/whatsapp/{canal.public_id}/resposta-automatica"

    # Só o administrador configura, numa tela só das mensagens automáticas (o número leva a ela).
    tela = f"/admin/whatsapp/{canal.public_id}/automaticas"
    entrar(client, "ana@x.com")
    assert client.get(tela).status_code == 403
    r = client.post(url, data={"csrf_token": token_csrf(client), "ativar": "1", "texto": "x"})
    assert r.status_code == 403
    client.post("/api/v1/auth/logout")
    entrar(client, "adm@x.com")
    numero = client.get(f"/admin/whatsapp/{canal.public_id}").text
    assert f'href="{tela}"' in numero and 'id="resposta-texto"' not in numero
    assert "Resposta fora do expediente" in client.get(tela).text
    token = token_csrf(client)
    r = client.post(url, data={"csrf_token": token, "ativar": "1", "texto": " ", "pausa": "15"})
    assert r.status_code == 422 and "Escreva a resposta automática" in r.text
    r = client.post(
        url, data={"csrf_token": token, "ativar": "1", "texto": "Já voltamos", "pausa": "0"}
    )
    assert r.status_code == 422 and "de 1 a 1440 minutos" in r.text
    dados = {"csrf_token": token, "ativar": "1", "texto": " Já voltamos ", "pausa": "15"}
    r = client.post(url, data=dados, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == tela
    db.expire_all()
    assert (canal.auto_reply_enabled, canal.auto_reply_text, canal.auto_reply_pause) == (
        True,
        "Já voltamos",
        15,
    )
    assert db.scalar(select(AuditLog).where(AuditLog.action == "whatsapp_channel.auto_reply"))

    def respostas() -> list[WhatsAppMessage]:
        db.expire_all()
        return list(
            db.scalars(
                select(WhatsAppMessage)
                .where(WhatsAppMessage.automatic)
                .order_by(WhatsAppMessage.id)
            )
        )

    # Fora do expediente: a primeira mensagem do cliente recebe; a seguinte, dentro da pausa, não.
    monkeypatch.setattr(whatsapp_ingest, "in_team_hours", lambda *_: False)
    _chega(settings, _msg(canal, "A1", "Oi", ts=_agora()))
    _chega(settings, _msg(canal, "A2", "Alô?", ts=_agora()))
    (resposta,) = respostas()
    assert (resposta.body, resposta.status, resposta.author_id) == ("Já voltamos", "pending", None)
    job = db.scalar(select(Job.args).where(Job.task == "whatsapp.send"))
    assert job == {"message_id": resposta.id}
    assert _nao_lidas(db, _conversa(db)) == {"ana@x.com": 2}  # a resposta automática não conta

    # Passada a pausa, responde de novo.
    chat = _conversa(db)
    chat.auto_replied_at = datetime.now(UTC) - timedelta(minutes=16)
    db.commit()
    _chega(settings, _msg(canal, "A3", "Tem alguém?", ts=_agora()))
    assert len(respostas()) == 2

    # Grupo, mensagem antiga (a ponte estava parada) e dentro do expediente: não responde.
    chat.auto_replied_at = None
    db.commit()
    _chega(
        settings,
        _msg(canal, "G1", "Bom dia", jid=GRUPO_WA, ts=_agora()),
        _msg(canal, "V1", "De ontem", ts=_agora(60)),
    )
    assert len(respostas()) == 2
    monkeypatch.setattr(whatsapp_ingest, "in_team_hours", lambda *_: True)
    _chega(settings, _msg(canal, "A4", "E agora?", ts=_agora()))
    assert len(respostas()) == 2

    # Vai sem a assinatura e aparece como resposta automática.
    async def enviar(sm: async_sessionmaker[AsyncSession]) -> None:
        async with sm() as s:
            await whatsapp_messages.retry_send(s, ponte, resposta.id)

    rodar(settings, enviar)
    assert ponte.enviadas[-1][2] == "Já voltamos"
    client.post("/api/v1/auth/logout")
    entrar(client, "ana@x.com")
    html = client.get(f"/whatsapp/conversa/{chat.public_id}").text
    assert "Resposta automática" in html


def test_mensagem_para_todos_os_grupos_agora_ou_agendada(
    client: TestClient,
    db: Session,
    settings: Settings,
    ponte: PonteFalsa,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    canal = _numero(db)
    entrar(client, "adm@x.com")
    url = f"/admin/whatsapp/{canal.public_id}/grupos"
    token = token_csrf(client)

    # Sem grupos, não vai.
    r = client.post(url, data={"csrf_token": token, "texto": "Aviso", "intervalo": "10"})
    assert r.status_code == 422 and "ainda não tem grupos" in r.text

    outro_grupo = "120363000000000001@g.us"
    _chega(
        settings,
        _msg(canal, "G1", "Oi", jid=GRUPO_WA, chat_name="ACME"),
        _msg(canal, "G2", "Oi", jid=outro_grupo, chat_name="Beta"),
        _msg(canal, "C1", "Oi"),
    )
    r = client.post(url, data={"csrf_token": token, "texto": "Aviso", "intervalo": "4"})
    assert r.status_code == 422 and "de 5 a 600 segundos" in r.text
    passado = datetime.now() - timedelta(hours=1)
    dados = {"csrf_token": token, "texto": "Aviso", "intervalo": "8", "quando": "agendar"}
    r = client.post(url, data={**dados, "dia": f"{passado:%Y-%m-%d}", "hora": f"{passado:%H:%M}"})
    assert r.status_code == 422 and "no futuro" in r.text

    # Agora: na hora, uma mensagem em cada grupo, espaçadas por um tempo sorteado de 5 s ao máximo.
    r = client.post(url, data={**dados, "quando": "agora"}, follow_redirects=False)
    assert r.status_code == 303
    agora = db.scalar(select(WhatsAppBroadcast))
    assert agora is not None and agora.status == "scheduled"
    job = db.scalar(select(Job).where(Job.task == "whatsapp.broadcast"))
    assert job is not None and job.args == {"broadcast_id": agora.id}

    async def disparar(sm: async_sessionmaker[AsyncSession], broadcast_id: int) -> None:
        async with sm() as s:
            await whatsapp_channels.run_broadcast(s, broadcast_id)

    rodar(settings, lambda sm: disparar(sm, agora.id))
    db.expire_all()
    assert (agora.status, agora.groups) == ("sent", 2)
    enviadas = db.scalars(
        select(WhatsAppMessage).where(WhatsAppMessage.from_me).order_by(WhatsAppMessage.id)
    ).all()
    assert [m.body for m in enviadas] == ["Aviso", "Aviso"]
    vezes = sorted(j.run_after for j in db.scalars(select(Job).where(Job.task == "whatsapp.send")))
    assert 5 <= (vezes[1] - vezes[0]).total_seconds() <= 8
    assert db.scalar(select(AuditLog).where(AuditLog.action == "whatsapp_broadcast.created"))

    # Cada grupo sai na sua vez, e a hora da mensagem passa a ser a do envio (a ordem na conversa
    # e os prazos de editar e de apagar contam dela, não da criação); a conversa sobe na lista.
    monkeypatch.setattr(worker, "get_bridge", lambda _s: ponte)
    criada = enviadas[1].sent_at
    vez = db.scalar(
        select(Job).where(Job.task == "whatsapp.send").order_by(Job.run_after.desc()).limit(1)
    )
    assert vez is not None and vez.args["scheduled"] is True

    async def sair(sm: async_sessionmaker[AsyncSession]) -> None:
        async with sm() as s:
            await worker.TASKS["whatsapp.send"](s, settings, vez.args)

    rodar(settings, sair)
    db.expire_all()
    saiu = db.get(WhatsAppMessage, vez.args["message_id"])
    assert saiu is not None and saiu.status == "sent" and saiu.sent_at > criada
    grupo_da_vez = db.get(WhatsAppChat, saiu.chat_id)
    assert grupo_da_vez is not None and grupo_da_vez.last_message_at == saiu.sent_at

    # Agendada: aparece na lista e cancela; na hora, a tarefa não faz nada.
    amanha = datetime.now() + timedelta(days=1)
    dia, hora = f"{amanha:%Y-%m-%d}", f"{amanha:%H:%M}"
    client.post(url, data={**dados, "dia": dia, "hora": hora, "texto": "Amanhã"})
    agendada = db.scalar(select(WhatsAppBroadcast).where(WhatsAppBroadcast.body == "Amanhã"))
    assert agendada is not None and agendada.status == "scheduled"
    assert "Agendado" in client.get(f"/admin/whatsapp/{canal.public_id}/automaticas").text
    client.post(f"{url}/{agendada.public_id}/cancelar", data={"csrf_token": token})
    rodar(settings, lambda sm: disparar(sm, agendada.id))
    db.expire_all()
    assert agendada.status == "canceled" and agendada.groups is None
    assert len(db.scalars(select(WhatsAppMessage).where(WhatsAppMessage.from_me)).all()) == 2
    r = client.post(f"{url}/{agendada.public_id}/cancelar", data={"csrf_token": token})
    assert "já saiu ou foi cancelado" in r.text


def test_mensagens_automaticas_com_foto_video_ou_audio(
    client: TestClient,
    db: Session,
    settings: Settings,
    ponte: PonteFalsa,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    canal = _numero(db)
    entrar(client, "adm@x.com")
    base = f"/admin/whatsapp/{canal.public_id}"
    token = token_csrf(client)

    # Só foto, vídeo ou áudio.
    r = client.post(
        f"{base}/resposta-automatica",
        data={"csrf_token": token, "ativar": "1", "texto": "", "pausa": "15"},
        files={"arquivo": ("tabela.pdf", b"%PDF", "application/pdf")},
    )
    assert r.status_code == 422 and "Escolha uma foto, um vídeo ou um áudio." in r.text

    # A resposta só com o áudio: liga sem texto. Com o texto, o áudio vai depois dele (o áudio
    # não tem legenda no WhatsApp).
    client.post(
        f"{base}/resposta-automatica",
        data={"csrf_token": token, "ativar": "1", "texto": "Já voltamos", "pausa": "15"},
        files={"arquivo": ("aviso.ogg", b"OggS", "audio/ogg")},
    )
    db.expire_all()
    assert canal.auto_reply_media_name == "aviso.ogg"
    assert (
        settings.whatsapp_dir / "media" / str(canal.auto_reply_media_path)
    ).read_bytes() == b"OggS"
    assert "Arquivo: aviso.ogg" in client.get(f"{base}/automaticas").text
    monkeypatch.setattr(whatsapp_ingest, "in_team_hours", lambda *_: False)
    _chega(settings, _msg(canal, "A1", "Oi", ts=_agora()))
    db.expire_all()
    texto, audio = db.scalars(
        select(WhatsAppMessage).where(WhatsAppMessage.automatic).order_by(WhatsAppMessage.id)
    ).all()
    assert (texto.kind, texto.body, audio.kind, audio.body) == (
        "text",
        "Já voltamos",
        "audio",
        None,
    )
    assert audio.media_path == canal.auto_reply_media_path

    # Tirar o arquivo: sem texto, não liga.
    dados = {"csrf_token": token, "ativar": "1", "texto": "", "pausa": "15", "tirar_arquivo": "1"}
    r = client.post(f"{base}/resposta-automatica", data=dados)
    assert r.status_code == 422 and "Escreva a resposta automática" in r.text

    # Para os grupos: o vídeo com o texto de legenda, uma mensagem por grupo.
    _chega(settings, _msg(canal, "G1", "Oi", jid=GRUPO_WA, chat_name="ACME"))
    r = client.post(
        f"{base}/grupos",
        data={"csrf_token": token, "texto": "Novidade", "intervalo": "5", "quando": "agora"},
        files={"arquivo": ("promo.mp4", b"video", "video/mp4")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    envio = db.scalar(select(WhatsAppBroadcast))
    assert envio is not None and envio.media_name == "promo.mp4"

    async def disparar(sm: async_sessionmaker[AsyncSession]) -> None:
        async with sm() as s:
            await whatsapp_channels.run_broadcast(s, envio.id)

    rodar(settings, disparar)
    grupo_wa = _conversa(db, GRUPO_WA)
    (video,) = db.scalars(
        select(WhatsAppMessage).where(
            WhatsAppMessage.chat_id == grupo_wa.id, WhatsAppMessage.from_me
        )
    ).all()
    assert (video.kind, video.body, video.media_path) == ("video", "Novidade", envio.media_path)
    assert "Arquivo: promo.mp4" in client.get(f"{base}/automaticas").text


def test_previa_das_mensagens_automaticas(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    """A prévia ao lado de cada formulário: o texto formatado pelo servidor (o mesmo do chat) e o
    arquivo guardado da resposta. Só mostra: não grava nem envia nada."""
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db, sign_messages=True)
    base = f"/admin/whatsapp/{canal.public_id}/automaticas"

    entrar(client, "ana@x.com")
    r = client.post(f"{base}/previa", data={"csrf_token": token_csrf(client), "texto": "x"})
    assert r.status_code == 403
    client.post("/api/v1/auth/logout")

    entrar(client, "adm@x.com")
    token = token_csrf(client)
    tela = client.get(base).text
    assert 'data-previa="previa-resposta"' in tela and 'data-previa="previa-grupos"' in tela
    assert 'id="previa-balao"' in tela and "js/automaticas.js" in tela
    # A assinatura vai só na mensagem para os grupos; sem arquivo guardado, a resposta não tem.
    assert tela.count('data-assinatura="Adm"') == 1 and "data-arquivo-url" not in tela
    assert client.get(f"{base}/arquivo").status_code == 404

    assert client.post(f"{base}/previa", data={"texto": "x"}).status_code == 403
    r = client.post(f"{base}/previa", data={"csrf_token": token, "texto": "*Adm:*\nOi <b>_já_"})
    assert r.status_code == 200
    assert r.text == "<strong>Adm:</strong>\nOi &lt;b&gt;<em>já</em>"

    client.post(
        f"/admin/whatsapp/{canal.public_id}/resposta-automatica",
        data={"csrf_token": token, "texto": "", "pausa": "15"},
        files={"arquivo": ("aviso.png", b"\x89PNG", "image/png")},
    )
    tela = client.get(base).text
    assert (
        f'data-arquivo-tipo="image" data-arquivo-nome="aviso.png" data-arquivo-url="{base}/arquivo"'
        in tela
    )
    r = client.get(f"{base}/arquivo")
    assert (r.status_code, r.content, r.headers["content-type"]) == (200, b"\x89PNG", "image/png")
    assert not db.scalars(select(WhatsAppMessage)).all()


def test_painel_com_os_chamados_do_cliente_e_a_ficha(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa, cenario: dict[str, Any]
) -> None:
    canal = _numero(db, "TI")
    _chega(settings, _msg(canal, "M1", "Oi"))
    maria = _conversa(db)
    url = f"/whatsapp/conversa/{maria.public_id}"
    # Sem cliente: sem a lista de chamados (e sem abrir chamado: ele fica no topo da tela), e a
    # janela do chamado novo vem sem cliente.
    html = client.get(f"{url}/dados").text
    assert 'id="chamados-titulo"' not in html and "Nenhum chamado" not in html
    assert "/chamados/novo" not in html
    vazio = client.get(f"/chamados/novo?flutuante=1&conversa={maria.public_id}").text
    assert f'value="{cenario["cliente"]}"' not in vazio
    # O telefone da conversa no cadastro: os chamados em andamento dele, os 5 primeiros.
    padrao = db.scalar(select(Client).where(Client.public_id == uuid.UUID(cenario["cliente"])))
    assert padrao is not None
    padrao.phones = ["11999990000"]
    db.commit()
    html = client.get(f"{url}/dados").text
    assert "Nenhum chamado em andamento." in html
    numeros = [registrar(client, cenario, title=f"Pedido {n}")["number"] for n in range(6)]
    html = client.get(f"{url}/dados").text
    mostrados = [int(n) for n in re.findall(r'href="/chamados/(\d+)"', html)]
    assert len(mostrados) == 5 and set(mostrados) < set(numeros)
    # O número dos chamados em andamento: até 5, e "5+" com mais.
    assert re.search(r'font-semibold">5\+</span>\s*<span class="text-xs text-muted">chamados', html)
    assert f"/chamados?aba=todos&amp;status=todos&amp;cliente={cenario['cliente']}" in html
    # A Ana não vê clientes: o nome sem link para a ficha.
    assert f'href="/admin/clientes/{cenario["cliente"]}"' not in html
    # A janela do chamado novo aberta nesta conversa vem com o cliente dela.
    novo = f"/chamados/novo?flutuante=1&conversa={maria.public_id}"
    form = client.get(novo).text
    assert f'value="{cenario["cliente"]}"' in form and "Cliente Padrão" in form
    # Inativo, ou com a conversa errada, sem cliente.
    for endereco in (
        f"/chamados/novo?flutuante=1&conversa={uuid.uuid4()}",
        "/chamados/novo?conversa=x",
    ):
        assert client.get(endereco).status_code == 200
        assert f'value="{cenario["cliente"]}"' not in client.get(endereco).text
    padrao.is_active = False
    db.commit()
    assert f'value="{cenario["cliente"]}"' not in client.get(novo).text
    padrao.is_active = True
    db.commit()
    # Quem cuida de clientes abre a ficha.
    grupo(db, "TI").manages_clients = True
    db.commit()
    assert f'href="/admin/clientes/{cenario["cliente"]}"' in client.get(f"{url}/dados").text


def test_painel_poe_o_telefone_no_cadastro_do_cliente(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa, cenario: dict[str, Any]
) -> None:
    canal = _numero(db, "TI")
    _chega(settings, _msg(canal, "M1", "Oi"))
    maria = _conversa(db)
    url = f"/whatsapp/conversa/{maria.public_id}"
    # Quem não cuida de clientes não tem o atalho, e a rota recusa.
    assert "Adicionar este telefone a um cliente" not in client.get(f"{url}/dados").text
    dados = {"csrf_token": token_csrf(client), "cliente": cenario["cliente"]}
    r = client.post(f"{url}/telefone-cliente", data=dados)
    assert r.status_code == 422 and "Sem permissão para editar clientes." in r.text
    grupo(db, "TI").manages_clients = True
    db.commit()
    html = client.get(f"{url}/dados").text
    assert "Adicionar este telefone a um cliente" in html
    assert f'<option value="{cenario["cliente"]}">Cliente Padrão</option>' in html
    r = client.post(f"{url}/telefone-cliente", data=dados)
    assert r.status_code == 200 and "Telefone adicionado ao cadastro de Cliente Padrão." in r.text
    assert "Adicionar este telefone a um cliente" not in r.text  # agora a conversa tem cliente
    padrao = db.scalar(select(Client).where(Client.public_id == uuid.UUID(cenario["cliente"])))
    assert padrao is not None and padrao.phones == ["11999990000"]
    assert db.scalar(select(AuditLog).where(AuditLog.action == "client.updated")) is not None
    # De novo: não repete o telefone.
    client.post(f"{url}/telefone-cliente", data=dados)
    db.expire_all()
    assert padrao.phones == ["11999990000"]
    # O número de fora do Brasil não entra no cadastro.
    _chega(settings, _msg(canal, "E1", "Hi", jid="14155550000@s.whatsapp.net"))
    fora = _conversa(db, "14155550000@s.whatsapp.net")
    assert (
        "Adicionar este telefone"
        not in client.get(f"/whatsapp/conversa/{fora.public_id}/dados").text
    )
    r = client.post(f"/whatsapp/conversa/{fora.public_id}/telefone-cliente", data=dados)
    assert r.status_code == 422 and "Só o telefone do Brasil" in r.text


def test_painel_galeria_de_midia_documentos_e_links(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(
        settings,
        _msg(canal, "T1", "Veja https://exemplo.com/a. E www.site.com.br"),
        _msg(canal, "T2", "```https://codigo.com``` sem link"),
    )
    maria = _conversa(db)
    quando = datetime(2026, 11, 18, 14, 0, tzinfo=UTC)

    def arquivo(wa_id: str, kind: str, **extra: Any) -> WhatsAppMessage:
        m = WhatsAppMessage(
            chat_id=maria.id,
            wa_id=wa_id,
            from_me=False,
            kind=kind,
            status="received",
            sent_at=quando,
            **extra,
        )
        db.add(m)
        return m

    foto = arquivo("F1", "image", media_path="in/f1.jpg", mime_type="image/jpeg")
    video = arquivo("V1", "video", media_path="in/v1.mp4", mime_type="video/mp4")
    arquivo("F2", "image")  # não baixada: fora da galeria
    arquivo("F3", "image", media_path="in/f3.jpg", deleted_at=quando)  # apagada: fora
    pdf = arquivo(
        "D1", "document", media_path="in/d1.pdf", file_name="contrato.pdf", file_size=2048
    )
    db.commit()
    entrar(client, "ana@x.com")
    url = f"/whatsapp/conversa/{maria.public_id}"
    # O painel mostra as últimas fotos e abre a galeria; o número conta a foto, o vídeo e o PDF.
    html = client.get(f"{url}/dados").text
    numero = r'font-semibold">3</span>\s*<span class="text-xs text-muted">fotos e arquivos'
    assert re.search(numero, html)
    assert f'hx-get="{url}/midia"' in html and f'src="{url}/arquivo/{foto.id}"' in html
    midia = client.get(f"{url}/midia").text
    assert 'aria-current="page">Mídia<' in midia
    assert f"{url}/arquivo/{foto.id}" in midia and f"{url}/arquivo/{video.id}" in midia
    # A foto (o link, o do visualizador e a imagem) e o vídeo (o link e o vídeo); nada mais.
    assert midia.count(f"{url}/arquivo/") == 5
    docs = client.get(f"{url}/midia?aba=documentos").text
    assert f"{url}/arquivo/{pdf.id}" in docs and "contrato.pdf" in docs and "2 KB" in docs
    links = client.get(f"{url}/midia?aba=links").text
    assert 'href="https://exemplo.com/a"' in links and 'href="https://www.site.com.br"' in links
    assert "codigo.com" not in links
    # Aba desconhecida: a de mídia.
    assert 'aria-current="page">Mídia<' in client.get(f"{url}/midia?aba=x").text
    # Outra conversa vazia: os avisos.
    _chega(settings, _msg(canal, "O1", "Oi", jid="5511888880000@s.whatsapp.net"))
    outra = _conversa(db, "5511888880000@s.whatsapp.net")
    base = f"/whatsapp/conversa/{outra.public_id}/midia"
    assert "Nenhuma foto ou vídeo nesta conversa." in client.get(base).text
    assert "Nenhum documento" in client.get(f"{base}?aba=documentos").text
    assert "Nenhum link" in client.get(f"{base}?aba=links").text


def test_painel_fixa_e_marca_como_nao_lida(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"))
    maria = _conversa(db)
    entrar(client, "ana@x.com")
    url = f"/whatsapp/conversa/{maria.public_id}"
    client.get(url)  # abrir lê
    assert _nao_lidas(db, maria) == {}
    html = client.get(f"{url}/dados").text
    # Fixar fica na lista de conversas, não no painel.
    assert "Fixar conversa" not in html and "Marcar como não lida" not in html
    assert "Bloquear a conversa" not in html  # só os responsáveis
    # Não lida: só para ela, e a tela sai da conversa (para a lista do número).
    dados = {"csrf_token": token_csrf(client), "volta": url}
    r = client.post(f"{url}/nao-lida", data=dados, headers={"HX-Request": "true"})
    assert (
        r.status_code == 204 and r.headers["HX-Redirect"] == f"/whatsapp?numero={canal.public_id}"
    )
    assert _nao_lidas(db, maria) == {"ana@x.com": 1}
    # De novo, ou com mensagens por ler, a conta não muda.
    client.post(f"{url}/nao-lida", data=dados)
    assert _nao_lidas(db, maria) == {"ana@x.com": 1}


def _grupo_com_admin(
    db: Session, settings: Settings, ponte: PonteFalsa
) -> tuple[WhatsAppChannel, WhatsAppChat, str]:
    """O grupo com o nosso número admin, o Pedro (admin), o Caio e quem criou o grupo."""
    canal = _numero(db)
    pedro = "5511777770000@s.whatsapp.net"
    _chega(settings, _msg(canal, "G1", "Bom dia", jid=GRUPO_WA, sender=pedro, chat_name="Equipe"))
    ponte.dados = {
        "subject": "Equipe",
        "description": "Grupo da equipe",
        "participants": [
            {"jid": pedro, "phone": pedro, "admin": "admin", "me": False},
            {"jid": "77@lid", "phone": None, "admin": None, "me": False},
            {"jid": "88@lid", "phone": None, "admin": "superadmin", "me": False},
            {"jid": "5511555550000@s.whatsapp.net", "phone": None, "admin": "admin", "me": True},
        ],
    }
    return canal, _conversa(db, GRUPO_WA), pedro


def test_painel_do_grupo_participantes_e_descricao(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    _, grupo_wa, pedro = _grupo_com_admin(db, settings, ponte)
    entrar(client, "ana@x.com")
    url = f"/whatsapp/conversa/{grupo_wa.public_id}"
    html = client.get(f"{url}/dados").text
    # O menu de cada um: o Pedro (admin) sai de admin; o 77 vira admin; quem criou o grupo e o
    # nosso número ficam sem menu.
    participantes = html.split('id="participantes"')[1]
    assert participantes.count("<details data-menu") == 2
    assert f'value="{pedro}"' in participantes and 'value="77@lid"' in participantes
    assert 'value="88@lid"' not in participantes
    assert "Tirar de admin" in participantes and "Promover a admin" in participantes
    csrf = token_csrf(client)
    dados = {"csrf_token": csrf, "participante": "77@lid", "acao": "promote"}
    r = client.post(f"{url}/grupo/participante", data=dados)
    assert r.status_code == 200 and "Promovido a admin." in r.text
    r = client.post(
        f"{url}/grupo/participante", data={**dados, "participante": pedro, "acao": "remove"}
    )
    assert r.status_code == 200 and "Tirado do grupo." in r.text
    assert ponte.participantes == [(GRUPO_WA, ["77@lid"], "promote"), (GRUPO_WA, [pedro], "remove")]
    tirado = db.scalar(
        select(AuditLog).where(AuditLog.action == "whatsapp_chat.participant_removed")
    )
    assert tirado is not None and tirado.after == {"participant": pedro}
    # O WhatsApp recusou; ação ou participante estranhos nem chegam à ponte.
    ponte.resposta_participantes = "406"
    r = client.post(f"{url}/grupo/participante", data=dados)
    assert r.status_code == 422 and "O WhatsApp não fez a mudança" in r.text
    r = client.post(f"{url}/grupo/participante", data={**dados, "acao": "apagar"})
    assert r.status_code == 422 and "Participante ou ação inválidos." in r.text
    r = client.post(f"{url}/grupo/participante", data={**dados, "participante": "x@g.us"})
    assert r.status_code == 422 and len(ponte.participantes) == 3
    # A descrição: com o lápis; muda no WhatsApp; vazia apaga; grande demais volta aberta.
    assert 'aria-label="Editar a descrição"' in html and "Grupo da equipe" in html
    r = client.post(
        f"{url}/grupo/descricao", data={"csrf_token": csrf, "descricao": " Nova\r\nlinha "}
    )
    assert r.status_code == 200 and "Descrição do grupo alterada" in r.text
    client.post(f"{url}/grupo/descricao", data={"csrf_token": csrf, "descricao": ""})
    assert ponte.descricoes == [(GRUPO_WA, "Nova\nlinha"), (GRUPO_WA, "")]
    r = client.post(f"{url}/grupo/descricao", data={"csrf_token": csrf, "descricao": "x" * 2049})
    assert r.status_code == 422 and "limite de 2048" in r.text
    assert not r.text.split(f'action="{url}/grupo/descricao"')[1].split(">")[0].endswith(" hidden")
    # Sem ser admin, num grupo que só deixa os admins: sem menus e sem o lápis da descrição.
    ponte.dados["participants"][3]["admin"] = None
    ponte.dados["restrict"] = True
    html = client.get(f"{url}/dados").text
    assert "<details data-menu" not in html and "Editar a descrição" not in html
    assert "Grupo da equipe" in html and "Link de convite" not in html


def test_painel_do_grupo_link_e_convite_para_quem_a_privacidade_barrou(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    _, grupo_wa, _ = _grupo_com_admin(db, settings, ponte)
    entrar(client, "ana@x.com")
    url = f"/whatsapp/conversa/{grupo_wa.public_id}"
    # O link vem quando a pessoa abre o "Link de convite".
    html = client.get(f"{url}/dados").text
    assert f'hx-get="{url}/grupo/convite" hx-trigger="toggle once"' in html
    r = client.get(f"{url}/grupo/convite")
    assert (
        'value="https://chat.whatsapp.com/Codigo123"' in r.text
        and 'data-copia="link-convite"' in r.text
    )
    csrf = token_csrf(client)
    r = client.post(f"{url}/grupo/convite/redefinir", data={"csrf_token": csrf})
    assert "https://chat.whatsapp.com/NovoCodigo" in r.text and "o anterior não funciona" in r.text
    assert ponte.convites == [(GRUPO_WA, False), (GRUPO_WA, True)]
    assert client.post(f"{url}/grupo/convite/redefinir", data={}).status_code == 403
    # A privacidade barrou: o resultado traz o botão com o convite que o WhatsApp devolveu.
    ponte.adicionar = {"5521988880000": "403"}
    numeros = "5521988880000, 5511966660000"
    r = client.post(f"{url}/grupo/participantes", data={"csrf_token": csrf, "numeros": numeros})
    adicionados = r.text.split('id="adicionados"')[1]
    assert adicionados.count("Enviar convite") == 1
    assert '"codigo": "cod0000"' in adicionados and '"vence": "1767225600"' in adicionados
    dados = {
        "csrf_token": csrf,
        "numero": "5521988880000",
        "codigo": "cod0000",
        "vence": "1767225600",
    }
    r = client.post(f"{url}/grupo/convidar", data=dados)
    assert r.status_code == 200 and "Convite enviado" in r.text
    assert ponte.convites_enviados == [(GRUPO_WA, "5521988880000", "cod0000", 1767225600)]
    r = client.post(f"{url}/grupo/convidar", data={**dados, "codigo": "<x>"})
    assert "Convite inválido." in r.text and len(ponte.convites_enviados) == 1
    # Sem a ponte, o erro no lugar do link.
    ponte.fora = True
    assert "A ponte do WhatsApp não está rodando." in client.get(f"{url}/grupo/convite").text


def test_painel_sair_do_grupo(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    ana = criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal, grupo_wa, _ = _grupo_com_admin(db, settings, ponte)
    entrar(client, "ana@x.com")
    url = f"/whatsapp/conversa/{grupo_wa.public_id}"
    # Só os responsáveis pelo número.
    assert "Sair do grupo" not in client.get(f"{url}/dados").text
    r = client.post(f"{url}/grupo/sair", data={"csrf_token": token_csrf(client)})
    assert r.status_code == 422 and "Só os responsáveis pelo número" in r.text and not ponte.saidas
    db.add(WhatsAppChannelManager(channel_id=canal.id, user_id=ana.id))
    db.commit()
    assert "Sair do grupo" in client.get(f"{url}/dados").text
    ponte.dados = {"left": True}  # depois de sair, o WhatsApp não mostra mais o grupo
    r = client.post(f"{url}/grupo/sair", data={"csrf_token": token_csrf(client)})
    assert r.status_code == 200 and "O número saiu do grupo." in r.text
    assert "O número não está mais neste grupo" in r.text and "Sair do grupo" not in r.text
    assert ponte.saidas == [GRUPO_WA]
    saiu = db.scalar(select(AuditLog).where(AuditLog.action == "whatsapp_chat.left_group"))
    assert saiu is not None and saiu.actor_user_id == ana.id
    # A conversa continua na lista.
    assert _lista(client) == ["Equipe"]


def test_nova_conversa_pelo_mais_com_o_numero_do_whatsapp(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    entrar(client, "ana@x.com")
    html = client.get("/whatsapp").text
    assert 'data-abre-dialogo="nova-conversa"' in html and 'id="nova-conversa"' in html
    assert 'data-abre-dialogo="novo-grupo"' in html and 'id="novo-grupo"' in html
    csrf = token_csrf(client)
    dados = {"csrf_token": csrf, "numero": str(canal.public_id), "nome": "Maria da Silva"}
    r = client.post("/whatsapp/nova-conversa", data={**dados, "telefone": "1234"})
    assert "Informe o telefone com o código do país e o DDD." in r.text
    r = client.post("/whatsapp/nova-conversa", data={**dados, "telefone": "+55 11 98888-0000"})
    assert "Este número não tem WhatsApp." in r.text
    # O WhatsApp diz o jid certo (o celular antigo, sem o 9).
    ponte.no_whatsapp = {"5511988880000": "551188880000@s.whatsapp.net"}
    r = client.post(
        "/whatsapp/nova-conversa",
        data={**dados, "telefone": "+55 (11) 98888-0000"},
        headers={"HX-Request": "true"},
    )
    nova = _conversa(db, "551188880000@s.whatsapp.net")
    assert (
        r.status_code == 204 and r.headers["HX-Redirect"] == f"/whatsapp/conversa/{nova.public_id}"
    )
    assert nova.display_name == "Maria da Silva" and not nova.is_group
    assert client.get(f"/whatsapp/conversa/{nova.public_id}").status_code == 200
    # Sem mensagem, ainda não aparece na lista.
    assert _lista(client) == []
    # A que já existe abre ela mesma; sem o nome, o de exibição fica.
    r = client.post(
        "/whatsapp/nova-conversa",
        data={**dados, "nome": "", "telefone": "5511988880000"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == f"/whatsapp/conversa/{nova.public_id}"
    assert db.scalar(select(func.count()).select_from(WhatsAppChat)) == 1
    assert _conversa(db, nova.jid).display_name == "Maria da Silva"
    # A bloqueada pelo responsável não abre.
    db.execute(update(WhatsAppChat).values(blocked_at=func.now()))
    db.commit()
    r = client.post("/whatsapp/nova-conversa", data={**dados, "telefone": "5511988880000"})
    assert "foi bloqueada por um responsável" in r.text
    # O número de outro grupo não; sem a ponte, o aviso.
    outro = _numero(db, "Financeiro")
    r = client.post(
        "/whatsapp/nova-conversa",
        data={**dados, "numero": str(outro.public_id), "telefone": "5511977770000"},
    )
    assert "Número do WhatsApp não encontrado." in r.text
    ponte.fora = True
    r = client.post("/whatsapp/nova-conversa", data={**dados, "telefone": "5511977770000"})
    assert "A ponte do WhatsApp não está rodando." in r.text
    assert (
        client.post("/whatsapp/nova-conversa", data={**dados, "csrf_token": ""}).status_code == 403
    )


def test_novo_grupo_pelo_mais_com_os_contatos_e_o_convite(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"))
    entrar(client, "ana@x.com")
    # Os contatos do número, quando a janela abre.
    r = client.get("/whatsapp/novo-grupo/contatos", params={"numero": str(canal.public_id)})
    assert 'data-filtra-lista="novo-grupo-contatos"' in r.text
    assert 'data-nome="Maria Cliente 5511999990000"' in r.text
    assert 'data-poe-numero="novo-grupo-numeros" value="5511999990000"' in r.text
    csrf = token_csrf(client)
    dados = {"csrf_token": csrf, "numero": str(canal.public_id), "nome": " Projeto X "}
    r = client.post("/whatsapp/novo-grupo", data={**dados, "nome": "", "numeros": "5511999990000"})
    assert "Informe o nome do grupo." in r.text
    r = client.post("/whatsapp/novo-grupo", data={**dados, "numeros": "abc"})
    assert "Informe os números com o código do país e o DDD." in r.text
    ponte.criar = {"5511999990000": "404"}
    r = client.post("/whatsapp/novo-grupo", data={**dados, "numeros": "5511999990000"})
    assert "Nenhum dos números tem WhatsApp." in r.text and _lista(client) == ["Maria Cliente"]
    # Todos entraram: abre o grupo, que já aparece na lista.
    ponte.criar = {}
    r = client.post(
        "/whatsapp/novo-grupo",
        data={**dados, "numeros": "5511999990000, 5521988880000"},
        headers={"HX-Request": "true"},
    )
    grupo_wa = _conversa(db, GRUPO_WA)
    assert (
        r.status_code == 204
        and r.headers["HX-Redirect"] == f"/whatsapp/conversa/{grupo_wa.public_id}"
    )
    assert ponte.criados[-1] == ("Projeto X", ["5511999990000", "5521988880000"])
    assert grupo_wa.is_group and grupo_wa.name == "Projeto X"
    assert _lista(client) == ["Projeto X", "Maria Cliente"]
    # Quem não entrou aparece na janela, com o convite para quem a privacidade barrou.
    ponte.criar = {"5521988880000": "403", "5531977770000": "404"}
    numeros = "5511999990000; 5521988880000\n5531977770000"
    r = client.post(
        "/whatsapp/novo-grupo", data={**dados, "numeros": numeros}, headers={"HX-Request": "true"}
    )
    assert r.headers["HX-Retarget"] == "#novo-grupo-conteudo"
    assert r.headers["HX-Trigger"] == "whatsapp-lista"
    assert f'data-vai-ao-fechar="/whatsapp/conversa/{grupo_wa.public_id}"' in r.text
    assert r.text.count("Enviar convite") == 1 and '"codigo": "cod0000"' in r.text
    assert "Não tem WhatsApp" in r.text and "Adicionado" in r.text
    r = client.post(
        f"/whatsapp/conversa/{grupo_wa.public_id}/grupo/convidar",
        data={"csrf_token": csrf, "numero": "5521988880000", "codigo": "cod0000", "vence": "1"},
    )
    assert "Convite enviado" in r.text
    assert ponte.convites_enviados == [(GRUPO_WA, "5521988880000", "cod0000", 1)]
    # Com a foto: o grupo já sai com ela (o arquivo passa pela pasta media e é apagado).
    ponte.criar, ponte.media = {}, settings.whatsapp_dir / "media"
    criados = len(ponte.criados)
    texto = {"foto": ("a.txt", b"oi", "text/plain")}
    r = client.post("/whatsapp/novo-grupo", data={**dados, "numeros": "5511999990000"}, files=texto)
    assert "Escolha uma foto (JPG, PNG ou WebP)." in r.text and len(ponte.criados) == criados
    foto = {"foto": ("capa.png", b"\x89PNGcapa", "image/png")}
    r = client.post(
        "/whatsapp/novo-grupo",
        data={**dados, "numeros": "5511999990000"},
        files=foto,
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 204 and ponte.fotos_do_grupo == [(GRUPO_WA, b"\x89PNGcapa")]
    assert not list((ponte.media / "out").rglob("foto-*"))
    # A ponte não pôs a foto: o grupo foi criado, e a janela avisa.
    ponte.recusa_foto = True
    r = client.post("/whatsapp/novo-grupo", data={**dados, "numeros": "5511999990000"}, files=foto)
    assert "A foto não foi colocada: A ponte do WhatsApp recusou o pedido." in r.text
    assert "Nem todos entraram" not in r.text and len(ponte.criados) == criados + 2


def test_busca_na_conversa_acha_so_as_mensagens_dela(
    client: TestClient, db: Session, settings: Settings
) -> None:
    """A lupa do topo da conversa: busca só nela, sem diferença de acentos, sem as apagadas, com o
    texto em destaque; clicar leva à mensagem (data-carregar: a conversa desde antes dela)."""
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(
        settings,
        _msg(canal, "B1", "A impressora parou de novo"),
        _msg(canal, "B2", "Bom dia"),
        _msg(canal, "B3", "A impressão saiu torta"),
        _msg(canal, "B4", "Impressora apagada"),
        _msg(canal, "B5", "Impressora do grupo", jid=GRUPO_WA, sender=CLIENTE),
    )
    db.execute(
        # Apagada como em messages._erase: sem o texto.
        update(WhatsAppMessage)
        .where(WhatsAppMessage.wa_id == "B4")
        .values(deleted_at=func.now(), body=None)
    )
    db.commit()
    entrar(client, "ana@x.com")
    chat = _conversa(db)
    base = f"/whatsapp/conversa/{chat.public_id}"

    html = client.get(base).text
    assert (
        "data-abre-busca" in html
        and f'hx-get="{base}/busca?filtro=todas&amp;ordem=recentes"' in html
    )

    ids = {
        m.wa_id: m.id
        for m in db.scalars(select(WhatsAppMessage).where(WhatsAppMessage.wa_id.like("B%")))
    }
    r = client.get(f"{base}/busca", params={"q": "IMPRESSA"})
    assert r.status_code == 200
    # "impressa" sem acento acha a impressão (a impressora, não), com o trecho dela em destaque.
    assert re.findall(r'data-ir-mensagem="m-(\d+)"', r.text) == [str(ids["B3"])]
    assert "A <mark>impressã</mark>o saiu torta" in r.text

    r = client.get(f"{base}/busca", params={"q": "impress"})
    # As mais novas primeiro (mesmo horário: pelo id), só as desta conversa e sem a apagada.
    achadas = re.findall(r'data-ir-mensagem="m-(\d+)"', r.text)
    assert achadas == [str(ids["B3"]), str(ids["B1"])]
    assert "Maria Cliente" in r.text
    assert (
        f"{base}?filtro=todas&amp;ordem=recentes&amp;anteriores={ids['B3']}&amp;quantas=10"
        in r.text
    )

    assert "Nenhuma mensagem com “xyz” nesta conversa." in client.get(f"{base}/busca?q=xyz").text
    assert "data-ir-mensagem" not in client.get(f"{base}/busca?q=").text


# Reenviar, a linha das não lidas e silenciar ----------------------------------------------------


def test_reenviar_a_mensagem_que_nao_foi_enviada(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    criar_usuario(db, "bia@x.com", nome="Bia", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"))
    chat = _conversa(db)
    entrar(client, "ana@x.com")
    url = f"/whatsapp/conversa/{chat.public_id}"
    ponte.fora = True
    client.post(f"{url}/enviar", data={"csrf_token": token_csrf(client), "texto": "Oi!"})
    mensagem = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.from_me))
    assert mensagem is not None and mensagem.status == "pending"
    reenviar = f"{url}/mensagem/{mensagem.id}/reenviar"
    botao = f'hx-post="{reenviar}"'
    # Enquanto a fila tenta, não há o que reenviar.
    assert botao not in client.get(url).text

    # A fila desiste: a mensagem fica "Não enviada", com o Reenviar só para quem a mandou.
    async def desistir(sm: async_sessionmaker[AsyncSession]) -> None:
        async with sm() as s:
            await whatsapp_messages.give_up_send(s, mensagem.id)

    rodar(settings, desistir)
    html = client.get(url).text
    assert "Não enviada" in html and botao in html and "Reenviar" in html
    bia = outra_sessao(client)
    entrar(bia, "bia@x.com")
    assert botao not in bia.get(url).text
    r = bia.post(reenviar, data={"csrf_token": token_csrf(bia)})
    assert r.status_code == 422 and "Só quem mandou a mensagem pode reenviá-la." in r.text
    db.expire_all()
    assert mensagem.status == "failed"

    # Chegou outra do cliente depois; a reenviada vai para o fim, com a hora de agora e o mesmo
    # id do WhatsApp. Sem o CSRF, nada.
    _chega(settings, _msg(canal, "M2", "Alguém aí?", ts=int(datetime.now(UTC).timestamp())))
    assert client.post(reenviar).status_code == 403
    antes = mensagem.sent_at
    ponte.fora = False
    r = client.post(reenviar, data={"csrf_token": token_csrf(client)})
    assert r.status_code == 200 and botao not in r.text
    m2 = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.wa_id == "M2"))
    assert m2 is not None
    assert r.text.index(f'id="m-{m2.id}"') < r.text.index(f'id="m-{mensagem.id}"')
    db.expire_all()
    assert mensagem.status == "sent" and mensagem.sent_at > antes
    assert [(e[2], e[3]) for e in ponte.enviadas] == [("*Ana:*\nOi!", mensagem.wa_id)]
    assert _conversa(db).last_message_at == mensagem.sent_at
    # De novo (dois cliques), não manda outra vez.
    client.post(reenviar, data={"csrf_token": token_csrf(client)})
    assert len(ponte.enviadas) == 1

    # Sem a ponte, o reenvio vai para a fila, como um envio novo.
    db.execute(
        update(WhatsAppMessage).where(WhatsAppMessage.id == mensagem.id).values(status="failed")
    )
    db.execute(delete(Job))
    db.commit()
    ponte.fora = True
    client.post(reenviar, data={"csrf_token": token_csrf(client)})
    db.expire_all()
    assert mensagem.status == "pending"
    job = db.scalar(select(Job).where(Job.task == "whatsapp.send"))
    assert job is not None and job.args == {"message_id": mensagem.id}


def _linha_nova(html: str) -> tuple[str, str] | None:
    """A linha das não lidas: o texto e a mensagem que vem logo depois dela."""
    achou = re.search(
        r'data-linha-novas role="separator" aria-label="([^"]+)".*?id="m-(\d+)"', html, re.S
    )
    return (achou.group(1), achou.group(2)) if achou else None


def test_a_linha_das_nao_lidas_ao_abrir_a_conversa(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"))
    chat = _conversa(db)
    entrar(client, "ana@x.com")
    url = f"/whatsapp/conversa/{chat.public_id}"
    # A primeira vez abre na linha; tudo lido, sem ela.
    assert _linha_nova(client.get(url).text) is not None
    assert _linha_nova(client.get(url).text) is None
    _chega(settings, _msg(canal, "M2", "Tudo bem?"), _msg(canal, "M3", "Preciso de ajuda"))
    ids = {m.wa_id: str(m.id) for m in db.scalars(select(WhatsAppMessage))}
    # A pré-carga já traz a linha (e não marca como lida); abrir também, antes da primeira que a
    # pessoa não leu. A conversa só vem uma vez com ela: depois, já lida, não.
    pre = {"HX-Request": "true", "HX-Target": "conversa", "HX-Preloaded": "true"}
    assert _linha_nova(client.get(url, headers=pre).text) == ("2 mensagens não lidas", ids["M2"])
    assert _linha_nova(client.get(url).text) == ("2 mensagens não lidas", ids["M2"])
    assert _linha_nova(client.get(url).text) is None
    # Com a conversa aberta, o que chega não traz a linha (a troca só do #mensagens).
    _chega(settings, _msg(canal, "M4", "Alô?"))
    so_mensagens = {"HX-Request": "true", "HX-Target": "mensagens"}
    assert _linha_nova(client.get(url, headers=so_mensagens).text) is None
    # As mandadas pela própria pessoa não contam; uma só não lida, no singular.
    client.post(f"{url}/enviar", data={"csrf_token": token_csrf(client), "texto": "Oi!"})
    _chega(settings, _msg(canal, "M5", "Obrigada"))
    ids = {m.wa_id: str(m.id) for m in db.scalars(select(WhatsAppMessage))}
    assert _linha_nova(client.get(url).text) == ("1 mensagem não lida", ids["M5"])


def test_a_linha_das_nao_lidas_carrega_a_conversa_ate_ela(
    client: TestClient, db: Session, settings: Settings
) -> None:
    """Com mais não lidas que as 50 do começo, a conversa abre desde um pouco antes delas (e as
    atualizações continuam desde lá: o data-desde)."""
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, *(_msg(canal, f"L{n:02}", f"Lida {n:02}") for n in range(10)))
    chat = _conversa(db)
    _le_tudo(db, chat)
    _chega(settings, *(_msg(canal, f"N{n:02}", f"Nova {n:02}") for n in range(60)))
    ids = {m.wa_id: str(m.id) for m in db.scalars(select(WhatsAppMessage))}
    entrar(client, "ana@x.com")
    html = client.get(f"/whatsapp/conversa/{chat.public_id}").text
    assert _linha_nova(html) == ("60 mensagens não lidas", ids["N00"])
    assert "Lida 06<" not in html and "Lida 07<" in html and "Nova 59<" in html
    assert re.search(rf'id="mensagens"[^>]*data-desde="{ids["L07"]}"', html)


def test_desafixar_pelo_celular_no_mesmo_segundo_de_fixar_pelo_ticketflow(
    client: TestClient, db: Session, settings: Settings, ponte: PonteFalsa
) -> None:
    """O aviso da ponte vem em segundos inteiros: fixar pelo TicketFlow guarda a hora sem os
    microssegundos, e o desafixar pelo celular no mesmo segundo não fica "antes" dela."""
    criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Mensagem 1"))
    chat = _conversa(db)
    m1 = db.scalar(select(WhatsAppMessage).where(WhatsAppMessage.wa_id == "M1"))
    assert m1 is not None
    entrar(client, "ana@x.com")
    fixar = f"/whatsapp/conversa/{chat.public_id}/mensagem/{m1.id}/fixar"
    client.post(fixar, data={"csrf_token": token_csrf(client), "duracao": "86400"})
    db.refresh(m1)
    assert m1.pinned_at is not None and m1.pinned_at.microsecond == 0

    _chega(
        settings,
        {
            "type": "pin",
            "channel": str(canal.public_id),
            "jid": CLIENTE,
            "id": "M1",
            "from_me": True,
            "sender": None,
            "pinned": False,
            "ts": int(m1.pinned_at.timestamp()),
        },
    )
    db.refresh(m1)
    assert m1.pinned_until is None and m1.pinned_by is None


def test_silenciar_a_conversa_so_para_quem_silenciou(
    client: TestClient, db: Session, settings: Settings, database_url: str
) -> None:
    ana = criar_usuario(db, "ana@x.com", nome="Ana", grupos={"Suporte": "member"})
    criar_usuario(db, "bia@x.com", nome="Bia", grupos={"Suporte": "member"})
    canal = _numero(db)
    _chega(settings, _msg(canal, "M1", "Oi"), _msg(canal, "M2", "Tudo bem?"))
    chat = _conversa(db)
    entrar(client, "ana@x.com")
    url = f"/whatsapp/conversa/{chat.public_id}/silenciar"
    hx = {"HX-Request": "true"}  # sem ele, a resposta leva à conversa, que a abre (lida)
    html = client.get("/whatsapp").text
    # O menu da conversa (para todos, não só os responsáveis) tem o Silenciar, e a janela da
    # duração fica fora da lista.
    assert f'data-silenciar="{url}"' in html and 'id="silenciar"' in html
    assert (
        "Conversas não lidas: 1" in html and 'data-avisos="1"' in client.get("/whatsapp/aviso").text
    )

    # Silenciada por 8 horas: a lista se atualiza; o aviso do menu e a aba WhatsApp não contam
    # mais, mas a linha mostra as não lidas (em cinza) e ela continua na aba Não lidas.
    with _escuta(database_url) as escuta:
        r = client.post(
            url, data={"csrf_token": token_csrf(client), "duracao": "28800"}, headers=hx
        )
        assert r.status_code == 204 and r.headers["HX-Trigger"] == "whatsapp-lista"
        # O aviso só para as telas da Ana (a `pessoa`): as da Bia não pedem a lista de novo.
        assert _avisos(escuta) == [
            {"canal": canal.id, "conversa": str(chat.public_id), "pessoa": ana.id}
        ]
    mute = db.scalar(select(WhatsAppMute))
    assert mute is not None and mute.user_id == ana.id and mute.until is not None
    assert timedelta(hours=7, minutes=59) < mute.until - datetime.now(UTC) <= timedelta(hours=8)
    html = client.get("/whatsapp").text
    assert "Conversas não lidas" not in html and "Silenciada" in html
    assert "2 mensagens não lidas" in html and "Tirar o silêncio" in html
    assert f'data-silenciar="{url}"' not in html
    assert 'data-avisos="0"' in client.get("/whatsapp/aviso").text
    assert _lista(client, filtro="nao_lidas") == ["Maria Cliente"]
    # A Bia não silenciou.
    bia = outra_sessao(client)
    entrar(bia, "bia@x.com")
    assert 'data-avisos="1"' in bia.get("/whatsapp/aviso").text
    assert "Silenciada" not in bia.get("/whatsapp").text

    # Passado o prazo, volta a contar; "Sempre" não tem prazo.
    db.execute(update(WhatsAppMute).values(until=datetime.now(UTC) - timedelta(minutes=1)))
    db.commit()
    assert 'data-avisos="1"' in client.get("/whatsapp/aviso").text
    client.post(url, data={"csrf_token": token_csrf(client), "duracao": "0"}, headers=hx)
    db.expire_all()
    mute = db.scalar(select(WhatsAppMute))
    assert mute is not None and mute.until is None
    assert 'data-avisos="0"' in client.get("/whatsapp/aviso").text

    # Tirar o silêncio; outra duração, sem o CSRF ou de fora do grupo do número, não.
    client.post(url, data={"csrf_token": token_csrf(client)}, headers=hx)
    assert db.scalar(select(func.count()).select_from(WhatsAppMute)) == 0
    assert 'data-avisos="1"' in client.get("/whatsapp/aviso").text
    for duracao in ("60", "²"):  # "²" é dígito para o isdigit(), mas não um número
        r = client.post(url, data={"csrf_token": token_csrf(client), "duracao": duracao})
        assert r.status_code == 422
    assert client.post(url, data={"duracao": "0"}).status_code == 403
    criar_usuario(db, "rui@x.com", nome="Rui", grupos={"Outro": "member"})
    rui = outra_sessao(client)
    entrar(rui, "rui@x.com")
    assert rui.post(url, data={"csrf_token": token_csrf(rui), "duracao": "0"}).status_code == 403
    assert db.scalar(select(func.count()).select_from(WhatsAppMute)) == 0
