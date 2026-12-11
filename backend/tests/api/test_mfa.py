"""Verificação em duas etapas no login, pela API (docs/09 §9.3.1)."""

import time
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from chamados.modules.audit.models import AuditLog
from chamados.modules.identity import mfa
from chamados.modules.identity.models import AuthToken, TrustedBrowser, User
from chamados.modules.identity.sessions import now
from chamados.modules.identity.tokens import sha256
from tests.conftest import SENHA, FakeMailer, criar_usuario, entrar, outra_sessao, token_csrf

LOGIN = "/api/v1/auth/login"
VERIFY = "/api/v1/auth/mfa/verify"
SEGREDO = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"


def _ligar(db: Session, user: User, recuperacao: list[str] | None = None) -> None:
    user.totp_secret = SEGREDO
    user.totp_enabled_at = now()
    user.recovery_codes = [sha256(c) for c in recuperacao or []]
    db.commit()


def _codigo(deslocamento: int = 0) -> str:
    return mfa.totp(SEGREDO, int(time.time()) // 30 + deslocamento)


def _senha(client: TestClient, email: str = "ana@exemplo.com") -> None:
    r = client.post(LOGIN, json={"login": email, "password": SENHA})
    assert r.status_code == 200, r.text
    assert r.json() == {"mfa_required": True}


def test_totp_do_rfc_6238() -> None:
    """O vetor de teste do RFC 6238 (SHA-1, segredo "12345678901234567890"), em 6 dígitos."""
    segredo = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert mfa.totp(segredo, 59 // 30) == "287082"
    assert mfa.totp(segredo, 1111111109 // 30) == "081804"


def test_sem_a_verificacao_o_login_continua_igual(client: TestClient, db: Session) -> None:
    criar_usuario(db)
    entrar(client)
    assert client.get("/api/v1/me").status_code == 200


def test_com_a_verificacao_a_senha_nao_abre_a_sessao_sem_o_codigo(
    client: TestClient, db: Session
) -> None:
    _ligar(db, criar_usuario(db))
    r = client.post(LOGIN, json={"login": "ana@exemplo.com", "password": SENHA})
    assert r.status_code == 200 and r.json() == {"mfa_required": True}
    cookies = {c.split("=")[0]: c for c in r.headers.get_list("set-cookie")}
    assert set(cookies) == {"tf_mfa"}
    assert "HttpOnly" in cookies["tf_mfa"] and "Max-Age=300" in cookies["tf_mfa"]
    assert client.get("/api/v1/me").status_code == 401
    assert db.scalar(select(func.count()).where(AuditLog.action == "auth.login")) == 0

    r = client.post(VERIFY, json={"code": _codigo()})
    assert r.status_code == 204, r.text
    assert "tf_mfa" not in client.cookies
    assert client.get("/api/v1/me").status_code == 200
    login = db.scalar(select(AuditLog).where(AuditLog.action == "auth.login"))
    assert login is not None and login.after == {"mfa": "totp"}


def test_o_codigo_vale_uma_vez_so(client: TestClient, db: Session) -> None:
    _ligar(db, criar_usuario(db))
    _senha(client)
    codigo = _codigo()
    assert client.post(VERIFY, json={"code": codigo}).status_code == 204

    outro = outra_sessao(client)
    _senha(outro)
    r = outro.post(VERIFY, json={"code": codigo})
    assert r.status_code == 401
    assert r.json()["detail"] == "Código inválido."


def test_aceita_o_intervalo_vizinho_e_o_codigo_com_espaco(client: TestClient, db: Session) -> None:
    _ligar(db, criar_usuario(db))
    _senha(client)
    codigo = _codigo(-1)
    assert client.post(VERIFY, json={"code": f" {codigo[:3]} {codigo[3:]} "}).status_code == 204


def test_codigo_de_outro_horario_nao_vale(client: TestClient, db: Session) -> None:
    _ligar(db, criar_usuario(db))
    _senha(client)
    assert client.post(VERIFY, json={"code": _codigo(-3)}).status_code == 401
    assert client.get("/api/v1/me").status_code == 401
    assert db.scalar(select(func.count()).where(AuditLog.action == "auth.mfa_failed")) == 1


def test_codigo_de_recuperacao_vale_uma_vez(client: TestClient, db: Session) -> None:
    user = criar_usuario(db)
    _ligar(db, user, ["abcde23456", "fghjk78923"])
    _senha(client)
    assert client.post(VERIFY, json={"code": "ABCDE-23456"}).status_code == 204
    usado = db.scalar(select(AuditLog).where(AuditLog.action == "auth.mfa_recovery_used"))
    assert usado is not None and usado.after == {"restantes": 1}

    outro = outra_sessao(client)
    _senha(outro)
    assert outro.post(VERIFY, json={"code": "abcde-23456"}).status_code == 401
    assert outro.post(VERIFY, json={"code": "fghjk-78923"}).status_code == 204


def test_sem_o_passo_do_meio_ou_fora_do_prazo(client: TestClient, db: Session) -> None:
    _ligar(db, criar_usuario(db))
    r = client.post(VERIFY, json={"code": _codigo()})
    assert r.status_code == 401
    assert r.json()["detail"] == "O tempo para digitar o código acabou. Entre de novo."

    _senha(client)
    db.execute(update(AuthToken).values(expires_at=now() - timedelta(seconds=1)))
    db.commit()
    assert client.post(VERIFY, json={"code": _codigo()}).status_code == 401
    assert client.get("/api/v1/me").status_code == 401


def test_dez_codigos_errados_de_qualquer_lugar_encerram_o_passo_e_avisam(
    client: TestClient, db: Session, mailer: FakeMailer
) -> None:
    """Quem chega ao código já sabe a senha: as falhas da conta contam de qualquer endereço
    (as 9 anteriores, de outros lugares, ficam na auditoria), e o dono recebe o e-mail."""
    ana = criar_usuario(db)
    _ligar(db, ana)
    for i in range(mfa.MAX_FAILURES - 1):
        db.add(AuditLog(action="auth.mfa_failed", actor_user_id=ana.id, ip=f"10.0.0.{i + 1}"))
    db.commit()
    _senha(client)
    assert client.post(VERIFY, json={"code": "000000"}).status_code == 401
    assert [assunto for _, assunto, _ in mailer.sent] == [
        "Sua conta do TicketFlow foi bloqueada por 15 minutos"
    ]
    # O passo do meio acabou; com a senha de novo, o código certo ainda espera a janela.
    assert client.post(VERIFY, json={"code": _codigo()}).status_code == 401
    _senha(client)
    assert client.post(VERIFY, json={"code": _codigo()}).status_code == 429
    assert client.get("/api/v1/me").status_code == 401


def test_admin_desliga_a_verificacao_de_outra_pessoa(client: TestClient, db: Session) -> None:
    ana = criar_usuario(db)
    _ligar(db, ana, ["abcde23456"])
    criar_usuario(db, "admin@exemplo.com", "admin", nome="Admin")
    entrar(client, "admin@exemplo.com")
    url = f"/api/v1/users/{ana.public_id}"
    assert client.get(url).json()["mfa"] is True

    assert client.delete(f"{url}/mfa").status_code == 204
    assert client.get(url).json()["mfa"] is False
    db.refresh(ana)
    assert (ana.totp_secret, ana.totp_enabled_at, ana.recovery_codes) == (None, None, [])
    assert db.scalar(select(AuditLog.action).where(AuditLog.action == "user.mfa_reset"))
    assert client.delete(f"{url}/mfa").status_code == 409

    # Ela entra só com a senha.
    entrar(outra_sessao(client))


def test_so_admin_desliga_a_de_outra_pessoa(client: TestClient, db: Session) -> None:
    ana = criar_usuario(db)
    _ligar(db, ana)
    criar_usuario(db, "bruno@exemplo.com", nome="Bruno")
    _ligar(db, db.scalars(select(User).where(User.email == "bruno@exemplo.com")).one())
    _senha(client, "bruno@exemplo.com")
    assert client.post(VERIFY, json={"code": _codigo()}).status_code == 204
    client.headers["X-CSRF-Token"] = token_csrf(client)
    assert client.delete(f"/api/v1/users/{ana.public_id}/mfa").status_code == 403


def _lembrado(client: TestClient) -> None:
    """Senha e código com "lembrar", e sai (o navegador fica com o cookie de 30 dias)."""
    _senha(client)
    r = client.post(VERIFY, json={"code": _codigo(), "remember": True})
    assert r.status_code == 204, r.text
    client.headers["X-CSRF-Token"] = token_csrf(client)
    assert client.post("/api/v1/auth/logout").status_code == 204
    del client.headers["X-CSRF-Token"]


def test_navegador_lembrado_pede_so_a_senha(client: TestClient, db: Session) -> None:
    _ligar(db, criar_usuario(db))
    _senha(client)
    r = client.post(VERIFY, json={"code": _codigo(), "remember": True})
    cookie = next(c for c in r.headers.get_list("set-cookie") if c.startswith("tf_navegador="))
    assert "HttpOnly" in cookie and f"Max-Age={30 * 86400}" in cookie
    lembrado = db.scalars(select(TrustedBrowser)).one()
    assert lembrado.token_hash == sha256(client.cookies["tf_navegador"])
    assert lembrado.expires_at - now() > timedelta(days=29)
    client.headers["X-CSRF-Token"] = token_csrf(client)
    client.post("/api/v1/auth/logout")

    # Só a senha: a sessão já sai no login.
    entrar(client)
    assert client.get("/api/v1/me").status_code == 200
    ultimo = db.scalars(
        select(AuditLog).where(AuditLog.action == "auth.login").order_by(AuditLog.id.desc())
    ).first()
    assert ultimo is not None and ultimo.after == {"mfa": "navegador"}

    # A senha continua: o cookie não entra sozinho.
    outro = outra_sessao(client)
    outro.cookies.set("tf_navegador", client.cookies["tf_navegador"])
    r = outro.post(LOGIN, json={"login": "ana@exemplo.com", "password": "x" * 12})
    assert r.status_code == 401


def test_sem_lembrar_pede_o_codigo_de_novo(client: TestClient, db: Session) -> None:
    _ligar(db, criar_usuario(db))
    _senha(client)
    r = client.post(VERIFY, json={"code": _codigo()})
    assert not any(c.startswith("tf_navegador=") for c in r.headers.get_list("set-cookie"))
    client.headers["X-CSRF-Token"] = token_csrf(client)
    client.post("/api/v1/auth/logout")
    _senha(client)


def test_o_navegador_lembrado_e_de_uma_pessoa_so(client: TestClient, db: Session) -> None:
    _ligar(db, criar_usuario(db))
    _lembrado(client)
    bruno = criar_usuario(db, "bruno@exemplo.com", nome="Bruno")
    _ligar(db, bruno)
    _senha(client, "bruno@exemplo.com")


def test_lembrado_vencido_pede_o_codigo(client: TestClient, db: Session) -> None:
    _ligar(db, criar_usuario(db))
    _lembrado(client)
    db.execute(update(TrustedBrowser).values(expires_at=now() - timedelta(seconds=1)))
    db.commit()
    _senha(client)


def test_trocar_a_senha_esquece_os_navegadores(client: TestClient, db: Session) -> None:
    _ligar(db, criar_usuario(db))
    _lembrado(client)
    entrar(client)
    nova = "OutraSenha#2026"
    r = client.post("/api/v1/me/password", json={"current_password": SENHA, "new_password": nova})
    assert r.status_code == 204
    assert db.scalar(select(func.count()).select_from(TrustedBrowser)) == 0
    client.post("/api/v1/auth/logout")
    del client.headers["X-CSRF-Token"]
    r = client.post(LOGIN, json={"login": "ana@exemplo.com", "password": nova})
    assert r.status_code == 200 and r.json() == {"mfa_required": True}


def test_admin_desligar_esquece_os_navegadores(client: TestClient, db: Session) -> None:
    ana = criar_usuario(db)
    _ligar(db, ana)
    _lembrado(client)
    admin = outra_sessao(client)
    criar_usuario(db, "admin@exemplo.com", "admin", nome="Admin")
    entrar(admin, "admin@exemplo.com")
    assert admin.delete(f"/api/v1/users/{ana.public_id}/mfa").status_code == 204
    assert db.scalar(select(func.count()).select_from(TrustedBrowser)) == 0
