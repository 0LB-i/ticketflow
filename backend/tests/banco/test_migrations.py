"""Migrações sobem e descem (docs/12 §12.4), os comandos `chamados db` e a busca em português
ignora acentos."""

import pytest
from alembic import command
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.orm import Session

from chamados import cli
from chamados.cli import alembic_config
from chamados.modules.identity.models import User
from chamados.modules.identity.passwords import verify_password
from chamados.modules.organization.models import Team
from tests.conftest import criar_usuario


def _tsvector(url: str, texto: str) -> str:
    engine = create_engine(url)
    with engine.connect() as conn:
        value = conn.execute(text("SELECT to_tsvector('pt_br', :t)::text"), {"t": texto})
        result = str(value.scalar_one())
    engine.dispose()
    return result


def test_busca_pt_br_sem_acentos(database_url: str) -> None:
    assert _tsvector(database_url, "Impressão") == _tsvector(database_url, "impressao")


@pytest.mark.usefixtures("migracoes")
def test_downgrade_e_upgrade(database_url: str, db: Session) -> None:
    # O `db` começa com as tabelas vazias: o que o teste anterior deixou (ex.: chamado sem
    # categoria) impediria o downgrade.
    cfg = alembic_config(database_url)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    assert "impress" in _tsvector(database_url, "Impressora")


@pytest.mark.usefixtures("migracoes", "cli_no_banco_de_teste")
def test_db_upgrade_downgrade_current(sync_engine: Engine, db: Session) -> None:
    # Só a última migração: descer até a base e voltar é o test_downgrade_e_upgrade.
    def revisao() -> str:
        with sync_engine.connect() as conn:
            return str(conn.scalar(text("SELECT version_num FROM alembic_version")))

    head = revisao()
    cli.main(["db", "downgrade", "-1"])
    assert revisao() != head
    cli.main(["db", "upgrade"])
    assert revisao() == head
    cli.main(["db", "current"])


@pytest.mark.usefixtures("migracoes")
def test_migracao_cria_o_admin_padrao(db: Session, database_url: str) -> None:
    """Administrador padrão admin/admin com troca obrigatória de senha (docs/09 §9.2)."""
    cfg = alembic_config(database_url)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    admin = db.scalar(select(User).where(User.username == "admin"))
    assert admin is not None
    assert admin.email is None and admin.role.code == "admin"
    assert admin.must_change_password
    assert verify_password(admin.password_hash, "admin")[0]
    assert [(m.team.name, m.role) for m in admin.memberships] == [("Administradores", "member")]
    assert admin.memberships[0].team.manages_clients  # a 0048 marca o grupo da carga inicial
    # Rodar de novo não duplica nem recria quem já existe. Encerra a transação antes:
    # ela segura um lock em users e a migração ficaria esperando para sempre.
    db.rollback()
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    assert len(db.scalars(select(User).where(User.username == "admin")).all()) == 1
    assert len(db.scalars(select(Team).where(Team.name == "Administradores")).all()) == 1


@pytest.mark.usefixtures("migracoes")
def test_0048_marca_o_grupo_administradores(db: Session, database_url: str) -> None:
    """O acesso aos clientes passa do nome do grupo para teams.manages_clients."""
    cfg = alembic_config(database_url)
    db.rollback()
    command.downgrade(cfg, "0047")
    # Na 0047 a coluna não existe: os grupos entram por SQL, não pelo modelo.
    db.execute(text("INSERT INTO teams (name) VALUES (' ADMINISTRADORES '), ('Suporte')"))
    db.commit()
    command.upgrade(cfg, "head")
    marcas: dict[str, bool] = dict(
        db.execute(text("SELECT name, manages_clients FROM teams")).all()
    )
    assert marcas == {" ADMINISTRADORES ": True, "Suporte": False}


def test_0051_converte_os_escopos_em_permissoes(db: Session, database_url: str) -> None:
    """Os tokens que já existiam ficam com o mesmo acesso; o downgrade volta ao escopo."""
    cfg = alembic_config(database_url)
    criar_usuario(db, "ana@x.com")
    db.rollback()
    command.downgrade(cfg, "0050")
    # Na 0050 a coluna é `scope`: os tokens entram por SQL, não pelo modelo.
    db.execute(
        text(
            "INSERT INTO api_tokens (user_id, name, scope, token_hash) "
            "SELECT id, 'Leitura', 'read', 'h1' FROM users LIMIT 1"
        )
    )
    db.execute(
        text(
            "INSERT INTO api_tokens (user_id, name, scope, token_hash) "
            "SELECT id, 'Escrita', 'write', 'h2' FROM users LIMIT 1"
        )
    )
    db.commit()
    command.upgrade(cfg, "head")
    permissoes: dict[str, list[str]] = dict(
        db.execute(text("SELECT name, permissions FROM api_tokens")).all()
    )
    assert permissoes == {
        "Leitura": ["tickets.view", "reports.view"],
        "Escrita": [
            "tickets.view",
            "tickets.create",
            "tickets.edit",
            "tickets.delete",
            "reports.view",
        ],
    }
    db.commit()
    command.downgrade(cfg, "0050")
    escopos: dict[str, str] = dict(db.execute(text("SELECT name, scope FROM api_tokens")).all())
    assert escopos == {"Leitura": "read", "Escrita": "write"}
    db.commit()
    command.upgrade(cfg, "head")


@pytest.mark.usefixtures("migracoes")
def test_0076_espaco_livre_para_os_ticks(db: Session, database_url: str) -> None:
    """As páginas das mensagens do WhatsApp guardam 10% para os ticks (UPDATE HOT)."""

    def opcoes() -> object:
        db.rollback()
        return db.scalar(
            text("SELECT reloptions FROM pg_class WHERE oid = 'whatsapp_messages'::regclass")
        )

    assert opcoes() == ["fillfactor=90"]
    cfg = alembic_config(database_url)
    command.downgrade(cfg, "0075")
    assert opcoes() is None
    command.upgrade(cfg, "head")
    assert opcoes() == ["fillfactor=90"]


@pytest.mark.usefixtures("migracoes")
def test_0079_indices_do_chat(db: Session, database_url: str) -> None:
    """Um único índice com o `wa_id` nas mensagens; nas conversas, sem o índice do
    `last_message_at` e com espaço livre para os UPDATEs de cada mensagem que chega."""

    def estado() -> tuple[set[str], object]:
        db.rollback()
        indices = set(
            db.scalars(
                text(
                    "SELECT indexname FROM pg_indexes WHERE tablename IN"
                    " ('whatsapp_messages', 'whatsapp_chats')"
                )
            )
        )
        opcoes = db.scalar(
            text("SELECT reloptions FROM pg_class WHERE oid = 'whatsapp_chats'::regclass")
        )
        return indices & (ANTES_DA_0079 | DEPOIS_DA_0079), opcoes

    assert estado() == (DEPOIS_DA_0079, ["fillfactor=80"])
    cfg = alembic_config(database_url)
    command.downgrade(cfg, "0078")
    assert estado() == (ANTES_DA_0079, None)
    command.upgrade(cfg, "head")
    assert estado() == (DEPOIS_DA_0079, ["fillfactor=80"])


ANTES_DA_0079 = {
    "whatsapp_messages_chat_id_wa_id_key",
    "whatsapp_messages_wa_id_idx",
    "whatsapp_chats_recent_idx",
}
DEPOIS_DA_0079 = {"whatsapp_messages_wa_id_chat_id_key"}
