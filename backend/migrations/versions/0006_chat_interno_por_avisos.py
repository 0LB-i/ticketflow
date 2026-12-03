"""O chat interno pelos avisos do banco (SSE), a leitura no WhatsApp avisando só quem leu e a busca
do chat interno pelo índice.

- `internal_chat_members`: o gatilho avisa também quando muda o `last_delivered_id` (✓✓) e a
  `pin_position`, e avisa as duas pessoas da conversa (os ticks de quem mandou mudam com o que a
  outra recebeu e leu). Antes avisava só quem leu, no `last_read_id`: bastava para o número da aba
  Interno, e a tela do chat interno perguntava a cada 3 e 5 s.
- `whatsapp_unread`: ler a conversa avisa só quem leu (`pessoa`): as não lidas de uma pessoa não
  mudam a tela das outras. Antes, cada leitura fazia todas as telas do grupo do número pedirem a
  lista de novo.
- `internal_messages_body_trgm_idx`: a busca de mensagens do chat interno pelo índice trigram do
  texto sem acentos, como a do WhatsApp (`immutable_unaccent`, da 0001). Com 300 mil mensagens,
  de ~350 ms (a tabela inteira, em qualquer texto) para ~70 ms num texto comum e 0,4 ms num raro.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-03
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# O chat interno: as duas pessoas da conversa, venha o aviso da mensagem ou do lado de uma delas.
NOTIFY_INTERNAL = """
CREATE OR REPLACE FUNCTION whatsapp_notify_internal() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    linha record := COALESCE(NEW, OLD);
    pessoas json;
BEGIN
    SELECT json_agg(user_id) INTO pessoas
    FROM internal_chat_members WHERE chat_id = linha.chat_id;
    PERFORM pg_notify('whatsapp', json_build_object('interno', pessoas)::text);
    RETURN NULL;
END
$$
"""
# O de antes (0001): no lado de uma pessoa, só ela.
NOTIFY_INTERNAL_0001 = """
CREATE OR REPLACE FUNCTION whatsapp_notify_internal() RETURNS trigger LANGUAGE plpgsql AS $$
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
# A conversa lida por uma pessoa: o aviso leva quem leu (push.relevant só o passa a ela).
NOTIFY_UNREAD = """
CREATE FUNCTION whatsapp_notify_unread() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    conversa record;
BEGIN
    SELECT channel_id, public_id INTO conversa FROM whatsapp_chats WHERE id = OLD.chat_id;
    IF conversa.channel_id IS NOT NULL THEN
        PERFORM pg_notify(
            'whatsapp',
            json_build_object(
                'canal', conversa.channel_id, 'conversa', conversa.public_id, 'pessoa', OLD.user_id
            )::text
        );
    END IF;
    RETURN NULL;
END
$$
"""


def _members_trigger(columns: str) -> None:
    op.execute("DROP TRIGGER internal_chat_members_notify ON internal_chat_members")
    op.execute(
        f"CREATE TRIGGER internal_chat_members_notify AFTER UPDATE OF {columns}"
        " ON internal_chat_members FOR EACH ROW EXECUTE FUNCTION whatsapp_notify_internal()"
    )


def _unread_trigger(function: str) -> None:
    op.execute("DROP TRIGGER whatsapp_unread_notify ON whatsapp_unread")
    op.execute(
        "CREATE TRIGGER whatsapp_unread_notify AFTER DELETE ON whatsapp_unread"
        f" FOR EACH ROW EXECUTE FUNCTION {function}()"
    )


def upgrade() -> None:
    op.execute(NOTIFY_INTERNAL)
    _members_trigger("last_read_id, last_delivered_id, pin_position")
    op.execute(NOTIFY_UNREAD)
    _unread_trigger("whatsapp_notify_unread")
    op.execute(
        "CREATE INDEX internal_messages_body_trgm_idx ON internal_messages"
        " USING gin (immutable_unaccent(body) gin_trgm_ops)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX internal_messages_body_trgm_idx")
    _unread_trigger("whatsapp_notify_chat")
    op.execute("DROP FUNCTION whatsapp_notify_unread()")
    _members_trigger("last_read_id")
    op.execute(NOTIFY_INTERNAL_0001)
