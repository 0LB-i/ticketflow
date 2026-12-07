"""Login, sessão, CSRF e força bruta (docs/09 §9.3 e §9.7)."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session

from chamados.config import Settings
from chamados.modules.audit.models import AuditLog
from chamados.modules.identity import ratelimit
from chamados.modules.identity import router as identity_router
from chamados.modules.identity.models import LoginIpFailure, User, UserSession
from chamados.modules.identity.passwords import verify_password
from chamados.modules.identity.sessions import now
from tests.apoio import rodar
from tests.conftest import SENHA, FakeMailer, criar_usuario, entrar, outra_sessao

LOGIN = "/api/v1/auth/login"


def test_login_cria_sessao_e_me_traz_papel_grupos_e_permissoes(
    client: TestClient, db: Session
) -> None:
    criar_usuario(db, grupos={"TI – Suporte": "supervisor"})
    r = client.post(LOGIN, json={"login": "ANA@exemplo.com", "password": SENHA})
    assert r.status_code == 204
    # Sem HTTPS (cookie_secure desligado, como nos testes), os nomes ficam sem o __Host-.
    cookies = {c.split("=")[0]: c for c in r.headers.get_list("set-cookie")}
    assert set(cookies) == {"tf_sessao", "tf_csrf"}
    assert all("HttpOnly" in c and "SameSite=lax" in c for c in cookies.values())

    me = client.get("/api/v1/me").json()
    assert me["email"] == "ana@exemplo.com"
    assert me["role"] == "agent"
    assert me["teams"][0]["name"] == "TI – Suporte" and me["teams"][0]["role"] == "supervisor"
    assert "ticket.approve" in me["permissions"]
    assert "admin.users" not in me["permissions"]
    assert db.scalar(select(AuditLog.action).where(AuditLog.action == "auth.login"))


def test_cookies_com_prefixo_host_em_producao(client: TestClient, db: Session) -> None:
    """Com HTTPS, `__Host-`: outro sistema em *.empresa.com.br não grava o cookie."""
    client.app.state.settings.cookie_secure = True  # type: ignore[attr-defined]
    client.base_url = "https://testserver"  # o navegador só manda cookie Secure por HTTPS
    criar_usuario(db)
    r = client.post(LOGIN, json={"login": "ana@exemplo.com", "password": SENHA})
    assert r.status_code == 204
    cookies = {c.split("=")[0]: c.split("; ")[1:] for c in r.headers.get_list("set-cookie")}
    assert set(cookies) == {"__Host-tf_sessao", "__Host-tf_csrf"}
    for atributos in cookies.values():
        assert {"HttpOnly", "Secure", "Path=/"} <= set(atributos)
        assert not any(a.lower().startswith("domain") for a in atributos)

    # A sessão vale na API e nas telas.
    client.headers["X-CSRF-Token"] = client.cookies["__Host-tf_csrf"]
    assert client.get("/api/v1/me").status_code == 200
    assert client.patch("/api/v1/me", json={"locale": "en"}).status_code == 200
    assert client.get("/chamados", follow_redirects=False).status_code == 200


def test_cookie_sem_prefixo_nao_vale_em_producao(client: TestClient, db: Session) -> None:
    """O cookie antigo `tf_sessao` (de antes do __Host-) não autentica mais."""
    client.app.state.settings.cookie_secure = True  # type: ignore[attr-defined]
    client.base_url = "https://testserver"
    criar_usuario(db)
    client.post(LOGIN, json={"login": "ana@exemplo.com", "password": SENHA})
    token = client.cookies["__Host-tf_sessao"]

    antigo = outra_sessao(client)
    antigo.base_url = "https://testserver"
    antigo.cookies.set("tf_sessao", token)
    assert antigo.get("/api/v1/me").status_code == 401
    r = antigo.get("/chamados", follow_redirects=False)
    assert r.headers["location"] == "/login"


def test_mensagem_generica_nao_revela_se_o_email_existe(client: TestClient, db: Session) -> None:
    criar_usuario(db)
    senha_errada = client.post(LOGIN, json={"login": "ana@exemplo.com", "password": "x" * 12})
    sem_conta = client.post(LOGIN, json={"login": "ninguem@exemplo.com", "password": "x" * 12})
    assert senha_errada.status_code == sem_conta.status_code == 401
    assert senha_errada.json() == sem_conta.json()
    assert senha_errada.json()["detail"] == "E-mail ou senha inválidos."


def test_falha_sem_conta_nao_guarda_o_texto_digitado_na_auditoria(
    client: TestClient, db: Session
) -> None:
    """Quem digita a senha no campo do login por engano não a deixa em claro na auditoria."""
    criar_usuario(db)
    client.post(LOGIN, json={"login": "MinhaSenha#2026", "password": "x" * 12})
    client.post(LOGIN, json={"login": "ana@exemplo.com", "password": "x" * 12})
    falhas = db.scalars(
        select(AuditLog).where(AuditLog.action == "auth.login_failed").order_by(AuditLog.id)
    ).all()
    assert [f.after for f in falhas] == [
        {"motivo": "conta inexistente ou inativa"},
        {"login": "ana@exemplo.com", "motivo": "senha errada"},
    ]


def test_usuario_inativo_ou_sem_senha_nao_entra(client: TestClient, db: Session) -> None:
    criar_usuario(db, "inativo@exemplo.com", ativo=False)
    criar_usuario(db, "convidado@exemplo.com", senha=None)
    for email in ("inativo@exemplo.com", "convidado@exemplo.com"):
        assert client.post(LOGIN, json={"login": email, "password": SENHA}).status_code == 401


def test_sem_sessao_da_401(client: TestClient) -> None:
    r = client.get("/api/v1/me")
    assert r.status_code == 401
    assert r.headers["content-type"] == "application/problem+json"


def test_csrf_obrigatorio_e_logout(client: TestClient, db: Session) -> None:
    criar_usuario(db)
    entrar(client)
    csrf = client.headers.pop("X-CSRF-Token")
    assert client.post("/api/v1/auth/logout").status_code == 403
    assert client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": "errado"}).status_code == 403
    assert client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 204
    assert client.get("/api/v1/me").status_code == 401


def test_sessao_expira_sem_uso(client: TestClient, db: Session) -> None:
    criar_usuario(db)
    entrar(client)
    db.execute(update(UserSession).values(last_seen_at=now() - timedelta(hours=9)))
    db.commit()
    assert client.get("/api/v1/me").status_code == 401


def test_sessao_expira_no_prazo_maximo(client: TestClient, db: Session) -> None:
    criar_usuario(db)
    entrar(client)
    db.execute(update(UserSession).values(expires_at=now() - timedelta(seconds=1)))
    db.commit()
    assert client.get("/api/v1/me").status_code == 401


def _falhas(
    db: Session, user: User, n: int, ip: str = "desconhecido", ha: timedelta = timedelta(0)
) -> None:
    """n falhas de senha na conta vindas do IP, há `ha`. O do TestClient ("testclient") não é um
    endereço: o login o conta como "desconhecido"."""
    db.add_all(LoginIpFailure(ip=ip, user_id=user.id, at=now() - ha) for _ in range(n))
    db.commit()


def _falhas_da_conta(db: Session, user: User) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(LoginIpFailure)
            .where(LoginIpFailure.user_id == user.id)
        )
        or 0
    )


def test_bloqueio_apos_10_falhas_avisa_o_dono(
    client: TestClient, db: Session, mailer: FakeMailer
) -> None:
    user = criar_usuario(db)
    _falhas(db, user, 9, ha=timedelta(minutes=5))
    assert client.post(LOGIN, json={"login": user.email, "password": "x" * 12}).status_code == 401
    assert "bloqueada" in mailer.sent[-1][1]
    # Bloqueada para este IP, nem a senha certa entra
    assert client.post(LOGIN, json={"login": user.email, "password": SENHA}).status_code == 401
    # Quando as falhas saem da janela de 15 minutos, volta a entrar
    db.execute(update(LoginIpFailure).values(at=now() - timedelta(minutes=16)))
    db.commit()
    assert client.post(LOGIN, json={"login": user.email, "password": SENHA}).status_code == 204


def test_falhas_de_outro_ip_nao_bloqueiam_o_dono(client: TestClient, db: Session) -> None:
    """Quem ataca de outro endereço bloqueia só a si mesmo: o dono continua entrando."""
    user = criar_usuario(db)
    _falhas(db, user, 10, ip="203.0.113.7")
    assert client.post(LOGIN, json={"login": user.email, "password": SENHA}).status_code == 204
    # O login certo zera só as falhas deste IP
    assert _falhas_da_conta(db, user) == 10


def test_espera_progressiva_apos_5_falhas(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = criar_usuario(db)
    _falhas(db, user, 5)
    conferidas: list[str | None] = []

    def verify(password_hash: str | None, password: str) -> tuple[bool, bool]:
        conferidas.append(password_hash)
        return verify_password(password_hash, password)

    monkeypatch.setattr(identity_router, "verify_password", verify)
    # Dentro da espera, a tentativa é recusada sem conferir a senha, mas leva o tempo de uma
    # conferência (a do hash falso): a resposta rápida revelaria que a conta existe.
    assert client.post(LOGIN, json={"login": user.email, "password": SENHA}).status_code == 401
    assert conferidas == [None]
    db.execute(update(LoginIpFailure).values(at=now() - timedelta(minutes=2)))
    db.commit()
    assert client.post(LOGIN, json={"login": user.email, "password": SENHA}).status_code == 204
    assert _falhas_da_conta(db, user) == 0


def test_limite_por_ip(client: TestClient, db: Session) -> None:
    for _ in range(20):
        client.post(LOGIN, json={"login": "ninguem@exemplo.com", "password": "x" * 12})
    r = client.post(LOGIN, json={"login": "ninguem@exemplo.com", "password": "x" * 12})
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) > 0


def test_bloqueio_do_ip_vai_uma_vez_para_a_auditoria(client: TestClient, db: Session) -> None:
    """A primeira recusa registra o bloqueio; as seguintes, na mesma janela, não."""
    for _ in range(23):
        client.post(LOGIN, json={"login": "ninguem@exemplo.com", "password": "x" * 12})
    acoes = db.scalars(select(AuditLog.action).order_by(AuditLog.id)).all()
    assert acoes == ["auth.login_failed"] * 20 + ["auth.ip_blocked"]

    # Passada a janela, um novo bloqueio é outro registro.
    janela = timedelta(seconds=ratelimit.IP_WINDOW_SECONDS + 1)
    db.execute(update(AuditLog).values(created_at=AuditLog.created_at - janela))
    db.commit()
    assert client.post(LOGIN, json={"login": "x@x.com", "password": "x" * 12}).status_code == 429
    assert db.scalar(select(func.count()).where(AuditLog.action == "auth.ip_blocked")) == 2


def _em_paralelo(client: TestClient, n: int, login: str) -> list[int]:
    """n tentativas de login com a senha errada ao mesmo tempo (o TestClient atende todas no
    mesmo event loop, como o uvicorn)."""
    with ThreadPoolExecutor(n) as pool:
        respostas = pool.map(
            lambda _: client.post(LOGIN, json={"login": login, "password": "x" * 12}), range(n)
        )
        return sorted(r.status_code for r in respostas)


def test_falhas_em_paralelo_contam_todas_na_conta(client: TestClient, db: Session) -> None:
    """Sem travar a linha do usuário, as tentativas simultâneas liam a mesma contagem e cada uma
    gravava +1: o bloqueio por conta nunca chegava."""
    user = criar_usuario(db)
    assert _em_paralelo(client, 4, "ana@exemplo.com") == [401] * 4
    assert _falhas_da_conta(db, user) == 4


def test_limite_por_ip_vale_para_tentativas_em_paralelo(client: TestClient, db: Session) -> None:
    """A tentativa conta assim que começa: com 19 falhas, de 5 simultâneas só 1 passa."""
    for _ in range(19):
        client.post(LOGIN, json={"login": "ninguem@exemplo.com", "password": "x" * 12})
    assert _em_paralelo(client, 5, "ninguem@exemplo.com") == [401, 429, 429, 429, 429]


def test_login_certo_nao_conta_como_falha_do_ip(client: TestClient, db: Session) -> None:
    criar_usuario(db)
    for _ in range(25):
        assert (
            client.post(LOGIN, json={"login": "ana@exemplo.com", "password": SENHA}).status_code
            == 204
        )


def test_troca_de_senha_mantem_so_a_sessao_atual(client: TestClient, db: Session) -> None:
    criar_usuario(db)
    entrar(client)
    outro = outra_sessao(client)
    entrar(outro)
    r = client.post(
        "/api/v1/me/password",
        json={"current_password": "errada errada", "new_password": "nova senha bem longa"},
    )
    assert r.status_code == 422
    r = client.post(
        "/api/v1/me/password",
        json={"current_password": SENHA, "new_password": "nova senha bem longa"},
    )
    assert r.status_code == 204
    assert client.get("/api/v1/me").status_code == 200
    assert outro.get("/api/v1/me").status_code == 401


def test_limite_por_ip_esquece_quem_saiu_da_janela(settings: Settings, db: Session) -> None:
    """As tentativas fora da janela saem da tabela, de todos os IPs (senão ela só cresceria)."""

    async def falhas(sessions: async_sessionmaker[AsyncSession]) -> None:
        async with sessions() as s:
            for i in range(100):
                await ratelimit.ip_attempt(s, f"10.0.0.{i}")
            _, certo = await ratelimit.ip_attempt(s, "10.0.1.1")
            assert certo is not None
            await ratelimit.ip_succeeded(s, certo)  # login certo: a tentativa sai na hora
            await s.commit()

    rodar(settings, falhas)
    assert db.scalar(select(func.count()).select_from(LoginIpFailure)) == 100
    janela = timedelta(seconds=ratelimit.IP_WINDOW_SECONDS + 1)
    db.execute(update(LoginIpFailure).values(at=LoginIpFailure.at - janela))
    db.commit()

    async def de_novo(sessions: async_sessionmaker[AsyncSession]) -> None:
        async with sessions() as s:
            assert (await ratelimit.ip_attempt(s, "10.0.0.1"))[0] == 0

    rodar(settings, de_novo)
    assert db.scalars(select(LoginIpFailure.ip)).all() == ["10.0.0.1"]  # só a tentativa nova
