"""Chat do WhatsApp: avisos do banco para a tela (LISTEN/NOTIFY no canal `whatsapp`), no lugar
de perguntar a cada 3 e 5 s. Gatilhos nas tabelas que a tela mostra avisam no commit, venha a
mudança do worker (o que chega pela ponte), das telas ou da administração:

- `whatsapp_messages`, `whatsapp_chats` e `whatsapp_pins`: o número e a conversa
  (`{"canal": 1, "conversa": "<public_id>"}`); a tela atualiza a lista e, se é a aberta, a conversa.
- `internal_messages` e `internal_chat_members`: as pessoas cujo número de conversas não lidas do
  chat interno (a aba Interno) pode ter mudado (`{"interno": [1, 2]}`).

O PostgreSQL junta os avisos iguais da mesma transação (a sincronização do histórico manda um por
conversa, não um por mensagem).

Revision ID: 0070
Revises: 0069
Create Date: 2026-12-01
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0070"
down_revision: str | None = "0069"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CHAT = """
CREATE FUNCTION whatsapp_notify_chat() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    linha record := COALESCE(NEW, OLD);
    conversa record;
BEGIN
    IF TG_TABLE_NAME = 'whatsapp_chats' THEN
        conversa := linha;
    ELSE
        SELECT channel_id, public_id INTO conversa FROM whatsapp_chats WHERE id = linha.chat_id;
    END IF;
    IF conversa.channel_id IS NOT NULL THEN
        PERFORM pg_notify(
            'whatsapp',
            json_build_object('canal', conversa.channel_id, 'conversa', conversa.public_id)::text
        );
    END IF;
    RETURN NULL;
END
$$
"""

INTERNAL = """
CREATE FUNCTION whatsapp_notify_internal() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    linha record := COALESCE(NEW, OLD);
    pessoas json;
BEGIN
    IF TG_TABLE_NAME = 'internal_chat_members' THEN
        pessoas := json_build_array(linha.user_id);
    ELSE
        SELECT json_agg(user_id) INTO pessoas
        FROM internal_chat_members WHERE chat_id = linha.chat_id;
    END IF;
    PERFORM pg_notify('whatsapp', json_build_object('interno', pessoas)::text);
    RETURN NULL;
END
$$
"""

TRIGGERS = (
    ("whatsapp_messages", "whatsapp_notify_chat", "INSERT OR UPDATE OR DELETE"),
    ("whatsapp_chats", "whatsapp_notify_chat", "INSERT OR UPDATE"),
    ("whatsapp_pins", "whatsapp_notify_chat", "INSERT OR UPDATE OR DELETE"),
    ("internal_messages", "whatsapp_notify_internal", "INSERT OR UPDATE"),
    ("internal_chat_members", "whatsapp_notify_internal", "UPDATE OF last_read_id"),
)


def upgrade() -> None:
    op.execute(CHAT)
    op.execute(INTERNAL)
    for table, function, events in TRIGGERS:
        op.execute(
            f"CREATE TRIGGER {table}_notify AFTER {events} ON {table}"
            f" FOR EACH ROW EXECUTE FUNCTION {function}()"
        )


def downgrade() -> None:
    for table, _, _ in TRIGGERS:
        op.execute(f"DROP TRIGGER {table}_notify ON {table}")
    op.execute("DROP FUNCTION whatsapp_notify_internal()")
    op.execute("DROP FUNCTION whatsapp_notify_chat()")
