"""Chat do WhatsApp: `whatsapp_chats` só avisa a tela (migração 0070) quando muda o que ela mostra.

Ao conectar o número, a ponte olha até 500 fotos, uma por segundo, e cada resposta grava
`avatar_checked_at` (a próxima verificação), mesmo com a foto igual: era um aviso, e a lista
inteira redesenhada em cada aba, por segundo, por até ~8 min. Agora:

- `avatar_hash`: os 16 primeiros caracteres do sha256 do arquivo da foto, gravado pelo worker no
  evento `avatar`. Muda só quando a foto muda: é o `?v=` da foto (o arquivo é regravado no mesmo
  caminho, e o navegador guarda pelo endereço) e entra na impressão da lista no lugar de
  `avatar_checked_at`. As fotos de antes ficam com o `?v=` que já tinham (de quando foi olhada).
- o gatilho de UPDATE só avisa quando muda uma coluna que a tela mostra (`SHOWN`); o de INSERT
  continua avisando sempre.

Revision ID: 0072
Revises: 0071
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0072"
down_revision: str | None = "0071"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# As colunas de whatsapp_chats que a tela mostra (a lista, o topo da conversa e o painel);
# `blocked_at` tira a conversa da lista. Coluna nova que a tela mostre entra aqui.
SHOWN = (
    "jid",
    "is_group",
    "name",
    "display_name",
    "unread",
    "last_message_at",
    "avatar_path",
    "avatar_hash",
    "blocked_at",
)


def upgrade() -> None:
    op.add_column("whatsapp_chats", sa.Column("avatar_hash", sa.Text()))
    op.execute(
        "UPDATE whatsapp_chats"
        " SET avatar_hash = extract(epoch FROM avatar_checked_at)::bigint::text"
        " WHERE avatar_path IS NOT NULL AND avatar_checked_at IS NOT NULL"
    )
    changed = " OR ".join(f"OLD.{c} IS DISTINCT FROM NEW.{c}" for c in SHOWN)
    op.execute("DROP TRIGGER whatsapp_chats_notify ON whatsapp_chats")
    op.execute(
        "CREATE TRIGGER whatsapp_chats_notify AFTER INSERT ON whatsapp_chats"
        " FOR EACH ROW EXECUTE FUNCTION whatsapp_notify_chat()"
    )
    op.execute(
        "CREATE TRIGGER whatsapp_chats_notify_update AFTER UPDATE ON whatsapp_chats"
        f" FOR EACH ROW WHEN ({changed}) EXECUTE FUNCTION whatsapp_notify_chat()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER whatsapp_chats_notify_update ON whatsapp_chats")
    op.execute("DROP TRIGGER whatsapp_chats_notify ON whatsapp_chats")
    op.execute(
        "CREATE TRIGGER whatsapp_chats_notify AFTER INSERT OR UPDATE ON whatsapp_chats"
        " FOR EACH ROW EXECUTE FUNCTION whatsapp_notify_chat()"
    )
    op.drop_column("whatsapp_chats", "avatar_hash")
