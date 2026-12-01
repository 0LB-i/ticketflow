"""Chat do WhatsApp: índice para a busca de mensagens pelo texto (a busca do topo da tela). Ela
procura sem diferença de acentos e em qualquer parte do texto (`ILIKE '%…%'`), o que nenhum índice
comum atende: um índice trigram (`pg_trgm`, GIN) sobre o texto sem acentos.

O `unaccent` de um argumento não pode entrar num índice (não é IMMUTABLE: depende do dicionário
que o `search_path` acha). `immutable_unaccent` chama o de dois argumentos, com o dicionário da
própria extensão, e é declarada IMMUTABLE; a busca (`service.search_messages`) usa a mesma função.

Revision ID: 0071
Revises: 0070
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0071"
down_revision: str | None = "0070"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # O esquema onde a extensão foi criada (em geral, public).
    schema = op.get_bind().scalar(
        sa.text(
            "SELECT n.nspname FROM pg_extension e"
            " JOIN pg_namespace n ON n.oid = e.extnamespace WHERE e.extname = 'unaccent'"
        )
    )
    op.execute(
        "CREATE FUNCTION immutable_unaccent(text) RETURNS text"
        " LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT"
        f" AS $$ SELECT {schema}.unaccent('{schema}.unaccent'::regdictionary, $1) $$"
    )
    op.execute(
        "CREATE INDEX whatsapp_messages_body_trgm_idx ON whatsapp_messages"
        " USING gin (immutable_unaccent(body) gin_trgm_ops)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX whatsapp_messages_body_trgm_idx")
    op.execute("DROP FUNCTION immutable_unaccent(text)")
