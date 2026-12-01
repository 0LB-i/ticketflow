"""Chat do WhatsApp: avisa as telas abertas de quem ganhou ou perdeu o acesso a um número.

A tela lê os números da pessoa ao conectar aos avisos (`GET /whatsapp/eventos`), e a conexão dura
até 5 min: quem saía do grupo continuava recebendo os avisos das conversas do número (só os ids),
quem entrava só passava a receber depois, e quem virava responsável só via a opção de bloquear na
atualização de reserva. Agora, no canal `whatsapp` (migração 0070), `{"acesso": [pessoas]}`
(`"*"`, todas, se a lista não cabe no aviso), e o stream dessas pessoas termina: o navegador
reconecta, relê os números e atualiza a lista e a conversa aberta.

- `team_members`: quem entrou, saiu ou trocou de grupo (o papel não muda o acesso);
- `whatsapp_channels`: o número novo, apagado ou que mudou de grupo, as pessoas dos dois grupos;
- `whatsapp_channel_managers`: quem virou ou deixou de ser responsável.

Revision ID: 0073
Revises: 0072
Create Date: 2026-12-01
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0073"
down_revision: str | None = "0072"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# O aviso do PostgreSQL vai até 8000 bytes (e, maior, desfaria a mudança): acima disto, "*".
ACCESS = """
CREATE FUNCTION whatsapp_notify_access() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    pessoas json;
BEGIN
    IF TG_TABLE_NAME = 'whatsapp_channels' THEN
        IF TG_OP = 'UPDATE' AND OLD.team_id IS NOT DISTINCT FROM NEW.team_id THEN
            RETURN NULL;
        END IF;
        SELECT json_agg(DISTINCT user_id) INTO pessoas FROM team_members
        WHERE team_id IN (
            CASE WHEN TG_OP <> 'INSERT' THEN OLD.team_id END,
            CASE WHEN TG_OP <> 'DELETE' THEN NEW.team_id END
        );
    ELSIF TG_OP = 'INSERT' THEN
        pessoas := json_build_array(NEW.user_id);
    ELSIF TG_OP = 'DELETE' OR OLD.user_id = NEW.user_id THEN
        pessoas := json_build_array(OLD.user_id);
    ELSE
        pessoas := json_build_array(OLD.user_id, NEW.user_id);
    END IF;
    IF pessoas IS NOT NULL THEN
        IF length(pessoas::text) > 7000 THEN
            pessoas := '"*"';
        END IF;
        PERFORM pg_notify('whatsapp', json_build_object('acesso', pessoas)::text);
    END IF;
    RETURN NULL;
END
$$
"""

TRIGGERS = (
    ("team_members", "INSERT OR DELETE OR UPDATE OF team_id, user_id"),
    ("whatsapp_channels", "INSERT OR DELETE OR UPDATE OF team_id"),
    ("whatsapp_channel_managers", "INSERT OR DELETE OR UPDATE"),
)


def upgrade() -> None:
    op.execute(ACCESS)
    for table, events in TRIGGERS:
        op.execute(
            f"CREATE TRIGGER {table}_notify AFTER {events} ON {table}"
            " FOR EACH ROW EXECUTE FUNCTION whatsapp_notify_access()"
        )


def downgrade() -> None:
    for table, _ in TRIGGERS:
        op.execute(f"DROP TRIGGER {table}_notify ON {table}")
    op.execute("DROP FUNCTION whatsapp_notify_access()")
