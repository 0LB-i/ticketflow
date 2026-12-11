"""Telas da verificação em duas etapas: ligar e desligar em Meu perfil, o código no login e o
administrador desligando a de outra pessoa (docs/09 §9.3.1)."""

import re
import time

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from chamados.modules.audit.models import AuditLog
from chamados.modules.clients.models import Client
from chamados.modules.identity import mfa
from chamados.modules.identity.models import User
from chamados.modules.identity.sessions import now
from tests.apoio import formulario
from tests.conftest import SENHA, criar_cliente, criar_usuario, entrar, outra_sessao

SEGREDO = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"


def _codigo(segredo: str = SEGREDO, deslocamento: int = 0) -> str:
    return mfa.totp(segredo, int(time.time()) // 30 + deslocamento)


def _ligada(db: Session, user: User) -> None:
    user.totp_secret = SEGREDO
    user.totp_enabled_at = now()
    db.commit()


def _senha(client: TestClient, volta: str = "/chamados") -> str:
    r = client.post(
        "/login",
        data={"login": "ana@exemplo.com", "senha": SENHA, "volta": volta},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    return r.headers["location"]


def test_ligar_em_meu_perfil(client: TestClient, db: Session) -> None:
    ana = criar_usuario(db)
    entrar(client)
    outro_navegador = outra_sessao(client)
    entrar(outro_navegador)
    html = client.get("/perfil").text
    assert 'id="mfa"' in html and "Desligada" in html
    assert 'action="/perfil/mfa/iniciar"' in html

    r = client.post("/perfil/mfa/iniciar", data=formulario(client))
    assert r.status_code == 200 and r.url.path == "/perfil"
    assert "<svg" in r.text and "Confirmar e ligar" in r.text
    db.refresh(ana)
    assert ana.totp_secret and ana.totp_enabled_at is None
    chave = " ".join(ana.totp_secret[i : i + 4] for i in range(0, len(ana.totp_secret), 4))
    assert chave in r.text

    # Código errado: a página de novo, com o erro, ainda desligada.
    r = client.post("/perfil/mfa/ligar", data=formulario(client, codigo="000000"))
    assert r.status_code == 422
    assert "Código inválido. Confira se o horário do celular está certo." in r.text

    r = client.post("/perfil/mfa/ligar", data=formulario(client, codigo=_codigo(ana.totp_secret)))
    assert r.status_code == 200
    codigos = re.findall(r"<li>([a-z2-9]{5}-[a-z2-9]{5})</li>", r.text)
    assert len(codigos) == mfa.RECOVERY_COUNT
    assert "Guarde os seus códigos de recuperação" in r.text
    db.refresh(ana)
    assert ana.totp_enabled_at is not None and len(ana.recovery_codes) == mfa.RECOVERY_COUNT
    assert db.scalar(select(AuditLog.action).where(AuditLog.action == "auth.mfa_enabled"))
    # A sessão do outro navegador valia sem o segundo passo: foi encerrada.
    assert outro_navegador.get("/api/v1/me").status_code == 401
    assert client.get("/api/v1/me").status_code == 200

    # Os códigos aparecem uma vez só.
    html = client.get("/perfil").text
    assert codigos[0] not in html
    assert f"Códigos de recuperação restantes: {mfa.RECOVERY_COUNT}." in html


def test_cancelar_antes_de_confirmar(client: TestClient, db: Session) -> None:
    ana = criar_usuario(db)
    entrar(client)
    client.post("/perfil/mfa/iniciar", data=formulario(client))
    r = client.post("/perfil/mfa/cancelar", data=formulario(client))
    assert r.status_code == 200 and 'action="/perfil/mfa/iniciar"' in r.text
    db.refresh(ana)
    assert ana.totp_secret is None


def test_login_pede_o_codigo_e_volta_para_a_pagina_pedida(client: TestClient, db: Session) -> None:
    _ligada(db, criar_usuario(db))
    destino = _senha(client, volta="/chamados/1234")
    assert destino == "/login/codigo?volta=%2Fchamados%2F1234"
    assert client.get("/api/v1/me").status_code == 401

    html = client.get(destino).text
    assert 'name="codigo"' in html and 'autocomplete="one-time-code"' in html
    assert 'class="painel-entrada' in html  # o layout das telas de entrada

    r = client.post(
        "/login/codigo",
        data={"codigo": "000000", "volta": "/chamados/1234"},
        follow_redirects=False,
    )
    assert r.status_code == 401 and "Código inválido." in r.text

    r = client.post(
        "/login/codigo",
        data={"codigo": _codigo(), "volta": "/chamados/1234"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == "/chamados/1234"
    assert client.get("/api/v1/me").status_code == 200


def test_tela_do_codigo_sem_o_passo_do_meio_volta_ao_login(client: TestClient, db: Session) -> None:
    r = client.get("/login/codigo?volta=/relatorios", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login?volta=%2Frelatorios&expirou=1"
    r = client.post("/login/codigo", data={"codigo": "123456"}, follow_redirects=False)
    assert r.headers["location"].startswith("/login?")


def test_codigo_recusa_envio_de_outro_site(client: TestClient, db: Session) -> None:
    _ligada(db, criar_usuario(db))
    _senha(client)
    r = client.post(
        "/login/codigo", data={"codigo": _codigo()}, headers={"Sec-Fetch-Site": "cross-site"}
    )
    assert r.status_code == 403
    assert client.get("/api/v1/me").status_code == 401


def test_desligar_e_gerar_outros_codigos_pedem_um_codigo(client: TestClient, db: Session) -> None:
    ana = criar_usuario(db)
    _ligada(db, ana)
    _senha(client)
    client.post("/login/codigo", data={"codigo": _codigo(deslocamento=-1)})

    r = client.post("/perfil/mfa/codigos", data=formulario(client, codigo="111111"))
    assert r.status_code == 422 and "Código inválido." in r.text

    r = client.post("/perfil/mfa/codigos", data=formulario(client, codigo=_codigo()))
    novos = re.findall(r"<li>([a-z2-9]{5}-[a-z2-9]{5})</li>", r.text)
    assert len(novos) == mfa.RECOVERY_COUNT

    # Um código de recuperação também serve para desligar.
    r = client.post("/perfil/mfa/desligar", data=formulario(client, codigo=novos[0]))
    assert r.status_code == 200 and 'action="/perfil/mfa/iniciar"' in r.text
    db.refresh(ana)
    assert ana.totp_enabled_at is None and ana.totp_secret is None
    assert db.scalar(select(func.count()).where(AuditLog.action == "auth.mfa_disabled")) == 1


def test_cliente_tambem_liga(client: TestClient, db: Session) -> None:
    """Opcional para todos os papéis: o Cliente chega a Meu perfil."""
    empresa = criar_cliente(db, "Empresa", "11222333000181")
    cliente = criar_usuario(db, "cli@exemplo.com", "client", nome="Cli")
    cliente.client_id = db.scalars(select(Client.id).where(Client.public_id == empresa)).one()
    db.commit()
    entrar(client, "cli@exemplo.com")
    assert 'action="/perfil/mfa/iniciar"' in client.get("/perfil").text


def test_admin_desliga_a_de_outra_pessoa_na_tela_de_usuarios(
    client: TestClient, db: Session
) -> None:
    ana = criar_usuario(db)
    _ligada(db, ana)
    criar_usuario(db, "admin@exemplo.com", "admin", nome="Admin")
    entrar(client, "admin@exemplo.com")
    html = client.get(f"/admin/usuarios?editar={ana.public_id}").text
    assert "Verificação em duas etapas ligada." in html
    assert f'action="/admin/usuarios/{ana.public_id}/mfa/desligar"' in html

    r = client.post(f"/admin/usuarios/{ana.public_id}/mfa/desligar", data=formulario(client))
    assert r.status_code == 200
    assert "Verificação em duas etapas desligada" in r.text
    db.refresh(ana)
    assert ana.totp_enabled_at is None


def test_colaborador_nao_desliga_a_de_outra_pessoa(client: TestClient, db: Session) -> None:
    ana = criar_usuario(db)
    _ligada(db, ana)
    criar_usuario(db, "bruno@exemplo.com", nome="Bruno")
    entrar(client, "bruno@exemplo.com")
    r = client.post(
        f"/admin/usuarios/{ana.public_id}/mfa/desligar",
        data=formulario(client),
        follow_redirects=False,
    )
    assert r.status_code == 403
    db.refresh(ana)
    assert ana.totp_enabled_at is not None


def test_lembrar_o_navegador_e_esquecer_em_meu_perfil(client: TestClient, db: Session) -> None:
    _ligada(db, criar_usuario(db))
    destino = _senha(client)
    assert 'name="lembrar"' in client.get(destino).text
    r = client.post(
        "/login/codigo",
        data={"codigo": _codigo(), "lembrar": "1", "volta": "/chamados"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and "tf_navegador" in client.cookies
    html = client.get("/perfil").text
    assert "Navegadores que não pedem o código (30 dias): 1." in html

    # Neste navegador, o login vai direto (só a senha).
    client.post("/sair", data=formulario(client))
    assert _senha(client) == "/chamados"

    r = client.post("/perfil/mfa/esquecer", data=formulario(client))
    assert r.status_code == 200 and "Navegadores que não pedem" not in r.text
    assert db.scalar(
        select(AuditLog.action).where(AuditLog.action == "auth.mfa_browsers_forgotten")
    )
    client.post("/sair", data=formulario(client))
    assert _senha(client).startswith("/login/codigo")


def test_codigo_errado_mantem_o_lembrar_marcado(client: TestClient, db: Session) -> None:
    _ligada(db, criar_usuario(db))
    _senha(client)
    r = client.post("/login/codigo", data={"codigo": "000000", "lembrar": "1"})
    assert r.status_code == 401
    assert re.search(r'name="lembrar" value="1" checked', r.text)
