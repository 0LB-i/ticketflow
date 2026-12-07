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
    assert admin.memberships[0].team.manages_clients  # o grupo da carga inicial dá os clientes
    # Rodar de novo não duplica nem recria quem já existe. Encerra a transação antes:
    # ela segura um lock em users e a migração ficaria esperando para sempre.
    db.rollback()
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    assert len(db.scalars(select(User).where(User.username == "admin")).all()) == 1
    assert len(db.scalars(select(Team).where(Team.name == "Administradores")).all()) == 1


def test_base_guarda_o_espaco_livre_e_os_indices_do_chat(db: Session) -> None:
    """O que a base deixa para o chat andar rápido: espaço livre nas páginas das mensagens (o
    tick) e das conversas (cada mensagem que chega), um único índice com o `wa_id` e nenhum no
    `last_message_at` das conversas (ARCHITECTURE.md 3.9)."""
    opcoes: dict[str, list[str]] = dict(
        db.execute(
            text(
                "SELECT relname, reloptions FROM pg_class "
                "WHERE relname IN ('whatsapp_messages', 'whatsapp_chats')"
            )
        ).all()
    )
    assert opcoes == {"whatsapp_messages": ["fillfactor=90"], "whatsapp_chats": ["fillfactor=80"]}
    indices = set(
        db.scalars(
            text(
                "SELECT indexname FROM pg_indexes WHERE tablename = 'whatsapp_messages' "
                "AND indexdef LIKE '%wa_id%' "
                "UNION ALL SELECT indexname FROM pg_indexes WHERE tablename = 'whatsapp_chats' "
                "AND indexdef LIKE '%last_message_at%'"
            )
        )
    )
    assert indices == {"whatsapp_messages_wa_id_chat_id_key"}


@pytest.mark.usefixtures("migracoes")
def test_0012_a_empresa_vira_cliente(database_url: str, db: Session) -> None:
    """Os dados da configuração `company` vão para o cliente da própria empresa: um novo, ou o
    cliente que já tinha o mesmo CNPJ (sem perder o que ela não tinha). A volta os devolve."""
    cfg = alembic_config(database_url)
    db.rollback()

    def migrar(empresa: str, cliente: str | None) -> list[tuple[object, ...]]:
        command.downgrade(cfg, "0011")
        with db.begin():
            db.execute(text("DELETE FROM clients"))
            db.execute(text("DELETE FROM settings WHERE key = 'company'"))  # a da volta
            db.execute(
                text("INSERT INTO settings (key, value) VALUES ('company', CAST(:v AS jsonb))"),
                {"v": empresa},
            )
            if cliente:
                db.execute(text(cliente))
        command.upgrade(cfg, "head")
        with db.begin():
            assert db.scalar(text("SELECT count(*) FROM settings WHERE key = 'company'")) == 0
            return [
                tuple(r)
                for r in db.execute(
                    text(
                        "SELECT is_own, name, document, phones, emails, website, city, notes"
                        " FROM clients ORDER BY id"
                    )
                )
            ]

    empresa = (
        '{"name": "TI Ltda", "document": "11222333000181", "phone": "1133334444",'
        ' "email": "ti@ti.com.br", "website": "ti.com.br"}'
    )
    assert migrar(empresa, None) == [
        (
            True,
            "TI Ltda",
            "11222333000181",
            ["1133334444"],
            ["ti@ti.com.br"],
            "ti.com.br",
            None,
            None,
        )
    ]
    ja_cliente = (
        "INSERT INTO clients (kind, name, trade_name, document, phones, emails, postal_code,"
        " city, state, notes) VALUES ('company', 'TI', 'TI', '11222333000181',"
        " '{1144445555}', '{}', '01310100', 'São Paulo', 'SP', 'a nota')"
    )
    assert migrar(empresa, ja_cliente) == [
        (
            True, "TI Ltda", "11222333000181", ["1133334444", "1144445555"], ["ti@ti.com.br"],
            "ti.com.br", "São Paulo", "a nota",
        )
    ]  # fmt: skip
    command.downgrade(cfg, "0011")
    with db.begin():
        volta = db.scalar(text("SELECT value FROM settings WHERE key = 'company'"))
        assert volta["name"] == "TI Ltda" and volta["phone"] == "1133334444"
        db.execute(text("DELETE FROM settings WHERE key = 'company'"))
        db.execute(text("DELETE FROM clients"))
    command.upgrade(cfg, "head")
