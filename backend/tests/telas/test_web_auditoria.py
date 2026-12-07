"""Auditoria (/admin/auditoria): as abas Acessos, Sessões e Tudo, os filtros, o aviso do menu e o
prazo de guarda (Configurações e a rotina audit.purge)."""

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session

from chamados.config import Settings
from chamados.modules.audit import service
from chamados.modules.audit.models import AuditLog
from chamados.modules.identity.models import UserSession
from chamados.modules.system.models import SystemSetting
from tests.apoio import rodar
from tests.conftest import criar_usuario, entrar, outra_sessao, token_csrf

URL = "/admin/auditoria"
LOGIN = "/api/v1/auth/login"
AVISO = "/auditoria/aviso"


def _admin(client: TestClient, db: Session) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm Geral")
    entrar(client, "adm@x.com")


def _log(db: Session, action: str, ip: str | None = None, **dados: object) -> None:
    db.add(AuditLog(action=action, ip=ip, **dados))
    db.commit()


def test_so_quem_tem_audit_view(client: TestClient, db: Session) -> None:
    criar_usuario(db, "ana@x.com", "agent")
    entrar(client, "ana@x.com")
    assert f'href="{URL}"' not in client.get("/chamados").text
    assert client.get(URL).status_code == 403
    assert client.get(AVISO).status_code == 286

    criar_usuario(db, "aud@x.com", "auditor", nome="Auditora")
    auditor = outra_sessao(client)
    entrar(auditor, "aud@x.com")
    assert f'href="{URL}"' in auditor.get("/chamados").text
    assert auditor.get(URL).status_code == 200


def test_acessos_com_falhas_e_o_filtro(client: TestClient, db: Session) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana Souza")
    client.post(LOGIN, json={"login": "ana@x.com", "password": "errada errada"})
    client.post(LOGIN, json={"login": "MinhaSenha#2026", "password": "errada errada"})
    _admin(client, db)
    _log(db, "user.created")  # fora da aba Acessos

    r = client.get(URL)
    assert r.status_code == 200
    assert "Entrou" in r.text and "Falha no login" in r.text
    assert "Senha errada" in r.text and "Conta inexistente ou inativa" in r.text
    assert "Ana Souza" in r.text and "Conta inexistente" in r.text
    assert "MinhaSenha#2026" not in r.text  # o texto digitado sem conta não está nem no banco
    assert "Criou usuário" not in r.text

    r = client.get(URL, params={"falhas": "1"})
    assert "Falha no login" in r.text and "Entrou" not in r.text


def test_filtros_por_pessoa_ip_e_periodo(client: TestClient, db: Session) -> None:
    ana = criar_usuario(db, "ana@x.com", nome="Ana Souza")
    _admin(client, db)
    _log(db, "auth.login", "45.186.88.7", actor_user_id=ana.id)
    _log(db, "auth.login", "10.0.0.9", actor_user_id=ana.id)
    ontem = datetime.now(UTC) - timedelta(days=1)
    _log(db, "auth.logout", "45.186.88.8", actor_user_id=ana.id, created_at=ontem)

    r = client.get(URL, params={"ip": "45.186.88.0/24"})
    assert "45.186.88.7" in r.text and "45.186.88.8" in r.text and "10.0.0.9" not in r.text
    assert f'href="{URL}?aba=acessos&amp;ip=10.0.0.9"' in client.get(URL).text  # o IP filtra

    r = client.get(URL, params={"ip": "não é ip"})
    assert "IP ou faixa inválida." in r.text and "45.186.88.7" in r.text  # o filtro fica de fora

    r = client.get(URL, params={"pessoa": str(ana.public_id)})
    assert r.text.count(">Entrou<") == 2  # só os da Ana (o login do admin fica de fora)

    hoje = datetime.now().date().isoformat()
    r = client.get(URL, params={"de": hoje, "ate": hoje, "pessoa": str(ana.public_id)})
    assert "45.186.88.7" in r.text and "45.186.88.8" not in r.text


def test_sessoes_com_a_duracao_e_a_situacao(client: TestClient, db: Session) -> None:
    criar_usuario(db, "ana@x.com", nome="Ana Souza")
    ana = outra_sessao(client)
    entrar(ana, "ana@x.com")
    assert ana.post("/api/v1/auth/logout").status_code == 204
    _admin(client, db)
    # A sessão da Ana durou 90 minutos.
    db.execute(
        update(UserSession)
        .where(UserSession.revoked_at.is_not(None))
        .values(created_at=UserSession.last_seen_at - timedelta(minutes=90))
    )
    db.commit()

    r = client.get(URL, params={"aba": "sessoes"})
    assert "Ana Souza" in r.text and "1h30" in r.text
    assert "Encerrada" in r.text and "Ativa" in r.text  # a do admin continua
    assert "Sessões: 2 · tempo total: 1h30" in r.text


def test_tudo_com_o_alvo_e_o_tipo(client: TestClient, db: Session) -> None:
    ana = criar_usuario(db, "ana@x.com", nome="Ana Souza")
    _admin(client, db)
    _log(
        db,
        "user.updated",
        target_type="user",
        target_id=str(ana.public_id),
        before={"is_active": True, "full_name": "Ana Souza"},
        after={"is_active": False, "full_name": "Ana Souza"},
    )
    _log(db, "report.exported", after={"format": "pdf"})

    r = client.get(URL, params={"aba": "tudo"})
    assert "Alterou usuário" in r.text and "Exportou relatório" in r.text and "Entrou" in r.text
    assert "is_active: sim → não" in r.text and "full_name" not in r.text  # só o que mudou
    assert "Ana Souza" in r.text  # o alvo

    r = client.get(URL, params={"aba": "tudo", "tipo": "usuarios"})
    assert "Alterou usuário" in r.text and "Exportou relatório" not in r.text


def test_aviso_do_menu_conta_os_bloqueios_ate_abrir_os_acessos(
    client: TestClient, db: Session
) -> None:
    _admin(client, db)
    assert 'data-avisos="0"' in client.get(AVISO).text
    _log(db, "auth.ip_blocked", "45.186.88.7")
    _log(db, "auth.locked")
    _log(db, "auth.login_failed")  # falha sem bloqueio não acende
    _log(db, "auth.locked", created_at=datetime.now(UTC) - timedelta(days=2))  # fora das 24 h
    assert 'data-avisos="2"' in client.get(AVISO).text
    assert 'id="aviso-auditoria"' in client.get("/chamados").text

    client.get(URL, params={"aba": "tudo"})  # outra aba não apaga
    assert 'data-avisos="2"' in client.get(AVISO).text
    client.get(URL)
    assert 'data-avisos="0"' in client.get(AVISO).text


def test_prazo_nas_configuracoes(client: TestClient, db: Session) -> None:
    _admin(client, db)
    assert 'value="sempre" selected' in client.get("/admin/configuracoes").text
    r = client.post(
        "/admin/configuracoes/auditoria",
        data={"csrf_token": token_csrf(client), "meses": "12"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    valor = db.scalar(select(SystemSetting.value).where(SystemSetting.key == "audit_retention"))
    assert valor == {"months": 12}
    assert 'value="12" selected' in client.get("/admin/configuracoes").text
    mudanca = db.scalar(select(AuditLog).where(AuditLog.action == "settings.updated"))
    assert mudanca is not None and mudanca.after == {"audit_retention": {"months": 12}}


def test_limpeza_apaga_so_o_que_passou_do_prazo(
    client: TestClient, db: Session, settings: Settings
) -> None:
    criar_usuario(db, "ana@x.com")
    entrar(outra_sessao(client), "ana@x.com")  # a sessão que vai envelhecer
    velho = datetime.now(UTC) - timedelta(days=400)
    db.execute(
        update(UserSession).values(
            created_at=velho, last_seen_at=velho, expires_at=velho + timedelta(days=7)
        )
    )
    db.execute(update(AuditLog).values(created_at=velho))
    db.commit()
    entrar(client, "ana@x.com")  # a de agora

    def limpar(months: int | None) -> tuple[int, int]:
        async def fn(sessions: async_sessionmaker[AsyncSession]) -> tuple[int, int]:
            async with sessions() as s:
                return await service.purge(s, months, datetime.now(UTC))

        return rodar(settings, fn)

    assert limpar(None) == (0, 0)  # sem prazo, nada
    assert limpar(12) == (1, 1)
    assert db.scalar(select(func.count()).select_from(AuditLog)) == 1  # o login de agora
    assert db.scalar(select(func.count()).select_from(UserSession)) == 1  # a sessão de agora
