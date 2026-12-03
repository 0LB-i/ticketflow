"""Índices do chat do WhatsApp: menos índices para manter a cada mensagem.

- `whatsapp_messages`: o único `(chat_id, wa_id)` e o `(wa_id)` viram um só, `UNIQUE (wa_id,
  chat_id)`. Ele garante o mesmo (o `ON CONFLICT (chat_id, wa_id)` do ingest o acha: a ordem das
  colunas não importa) e serve à busca pelo id do WhatsApp sem a conversa (os ticks, os arquivos
  baixados). Com 600 mil mensagens, 99 MB viram 39 MB, e cada mensagem gravada entra num índice a
  menos.
- `whatsapp_chats`: sai o `whatsapp_chats_recent_idx` (`channel_id, last_message_at`). A lista não
  o usa (a ordem começa pelas fixadas: o PostgreSQL lê as conversas do número e ordena), e, com o
  `last_message_at` nele, cada mensagem que chega (o `unread` e o `last_message_at` mudam)
  reescrevia os índices da conversa: nenhum desses UPDATEs era HOT. Com o `fillfactor = 80` (a
  tabela é pequena), a versão nova cabe na mesma página.

O índice novo é criado antes de apagar os antigos, com a trava de escrita nas mensagens enquanto
é montado (segundos numa tabela grande): o que chega espera na ponte.

Revision ID: 0079
Revises: 0078
Create Date: 2026-12-03
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0079"
down_revision: str | None = "0078"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_unique_constraint(
        op.f("whatsapp_messages_wa_id_chat_id_key"), "whatsapp_messages", ["wa_id", "chat_id"]
    )
    op.drop_constraint(
        op.f("whatsapp_messages_chat_id_wa_id_key"), "whatsapp_messages", type_="unique"
    )
    op.drop_index("whatsapp_messages_wa_id_idx", table_name="whatsapp_messages")
    op.drop_index("whatsapp_chats_recent_idx", table_name="whatsapp_chats")
    op.execute("ALTER TABLE whatsapp_chats SET (fillfactor = 80)")


def downgrade() -> None:
    op.execute("ALTER TABLE whatsapp_chats RESET (fillfactor)")
    op.execute(
        "CREATE INDEX whatsapp_chats_recent_idx"
        " ON whatsapp_chats (channel_id, last_message_at DESC NULLS LAST)"
    )
    op.create_index("whatsapp_messages_wa_id_idx", "whatsapp_messages", ["wa_id"])
    op.create_unique_constraint(
        op.f("whatsapp_messages_chat_id_wa_id_key"), "whatsapp_messages", ["chat_id", "wa_id"]
    )
    op.drop_constraint(
        op.f("whatsapp_messages_wa_id_chat_id_key"), "whatsapp_messages", type_="unique"
    )
