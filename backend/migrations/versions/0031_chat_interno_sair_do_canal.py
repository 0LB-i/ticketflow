"""Quem sai de um grupo perde o lado dele (`internal_chat_members`) no canal do grupo: se voltar,
entra como quem chega agora (`open_channel`: só as mensagens de depois de entrar contam como não
lidas). Antes o lado ficava, e as mensagens do tempo fora contavam como não lidas na volta (e as
dela não ficavam azuis até ela as ler). O gatilho vale para todas as saídas (Administração →
Grupos, o token de API e a pessoa excluída); a migração tira os lados que já sobraram.

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-16
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LEAVE_CHANNEL = """
CREATE FUNCTION internal_chat_leave_channel() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM internal_chat_members
    WHERE user_id = OLD.user_id
      AND chat_id IN (SELECT id FROM internal_chats WHERE team_id = OLD.team_id);
    RETURN NULL;
END
$$
"""


def upgrade() -> None:
    op.execute(LEAVE_CHANNEL)
    op.execute(
        "CREATE TRIGGER team_members_leave_channel AFTER DELETE ON team_members"
        " FOR EACH ROW EXECUTE FUNCTION internal_chat_leave_channel()"
    )
    op.execute(
        """
        DELETE FROM internal_chat_members AS side
        USING internal_chats AS chat
        WHERE chat.id = side.chat_id
          AND chat.team_id IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM team_members
              WHERE team_members.team_id = chat.team_id AND team_members.user_id = side.user_id
          )
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER team_members_leave_channel ON team_members")
    op.execute("DROP FUNCTION internal_chat_leave_channel()")
