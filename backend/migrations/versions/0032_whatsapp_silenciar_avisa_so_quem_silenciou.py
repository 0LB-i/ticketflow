"""Silenciar avisa só as telas de quem silenciou: o aviso leva a pessoa (`pessoa`, como o da
conversa lida: push.relevant só o passa a ela). Antes o gatilho de `whatsapp_mutes` usava o aviso
da conversa (`whatsapp_notify_chat`, migração 0029), e todas as telas do grupo do número pediam a
lista de novo, sem nada mudar nelas.

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-16
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NOTIFY_MUTE = """
CREATE FUNCTION whatsapp_notify_mute() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    linha record := COALESCE(NEW, OLD);
    conversa record;
BEGIN
    SELECT channel_id, public_id INTO conversa FROM whatsapp_chats WHERE id = linha.chat_id;
    IF conversa.channel_id IS NOT NULL THEN
        PERFORM pg_notify(
            'whatsapp',
            json_build_object(
                'canal', conversa.channel_id,
                'conversa', conversa.public_id,
                'pessoa', linha.user_id
            )::text
        );
    END IF;
    RETURN NULL;
END
$$
"""


def _trigger(function: str) -> None:
    op.execute("DROP TRIGGER whatsapp_mutes_notify ON whatsapp_mutes")
    op.execute(
        "CREATE TRIGGER whatsapp_mutes_notify AFTER INSERT OR UPDATE OR DELETE ON whatsapp_mutes"
        f" FOR EACH ROW EXECUTE FUNCTION {function}()"
    )


def upgrade() -> None:
    op.execute(NOTIFY_MUTE)
    _trigger("whatsapp_notify_mute")


def downgrade() -> None:
    _trigger("whatsapp_notify_chat")
    op.execute("DROP FUNCTION whatsapp_notify_mute()")
