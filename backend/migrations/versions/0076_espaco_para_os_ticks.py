"""Espaço livre nas páginas de `whatsapp_messages` para os ticks.

Cada mensagem nossa recebe de 2 a 3 UPDATEs de status (enviada, entregue, lida). Com as páginas
cheias (o `fillfactor` padrão, 100), a versão nova ia para outra página e entrava de novo em todos
os índices da mensagem, inclusive o GIN trigram do texto: só 19 de 5.000 ticks eram HOT (heap-only
tuple, que não mexe nos índices). Com 90, os INSERTs deixam 10% de cada página livres e o tick fica
na mesma página: 4.999 de 5.000, com menos WAL e sem entradas mortas nos índices. O custo é a
tabela ~10% maior; os índices não mudam.

Vale só para as páginas novas: as mensagens antigas, que não recebem mais ticks, ficam como estão
(sem reescrever a tabela). O ALTER só muda a definição, com uma trava curta.

Revision ID: 0076
Revises: 0075
Create Date: 2026-12-03
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0076"
down_revision: str | None = "0075"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE whatsapp_messages SET (fillfactor = 90)")


def downgrade() -> None:
    op.execute("ALTER TABLE whatsapp_messages RESET (fillfactor)")
