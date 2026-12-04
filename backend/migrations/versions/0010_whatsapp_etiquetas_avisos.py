"""Criar e apagar uma etiqueta do WhatsApp também avisa as telas do número (antes, só renomear e
trocar a cor): o filtro das abas mostra as etiquetas de agora (a atualização da lista compara a
versão delas e, se mudou, volta inteira).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-04
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# No DELETE não há NEW: o número vem do OLD.
NOTIFY_TAG = """
CREATE OR REPLACE FUNCTION whatsapp_notify_tag() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify(
        'whatsapp',
        json_build_object('canal', COALESCE(NEW.channel_id, OLD.channel_id), 'conversa', '*')::text
    );
    RETURN NULL;
END
$$
"""

NOTIFY_TAG_0008 = """
CREATE OR REPLACE FUNCTION whatsapp_notify_tag() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify(
        'whatsapp', json_build_object('canal', NEW.channel_id, 'conversa', '*')::text
    );
    RETURN NULL;
END
$$
"""


def upgrade() -> None:
    op.execute(NOTIFY_TAG)
    op.execute("DROP TRIGGER whatsapp_tags_notify ON whatsapp_tags")
    op.execute(
        "CREATE TRIGGER whatsapp_tags_notify"
        " AFTER INSERT OR DELETE OR UPDATE OF name, color ON whatsapp_tags"
        " FOR EACH ROW EXECUTE FUNCTION whatsapp_notify_tag()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER whatsapp_tags_notify ON whatsapp_tags")
    op.execute(NOTIFY_TAG_0008)
    op.execute(
        "CREATE TRIGGER whatsapp_tags_notify AFTER UPDATE OF name, color ON whatsapp_tags"
        " FOR EACH ROW EXECUTE FUNCTION whatsapp_notify_tag()"
    )
