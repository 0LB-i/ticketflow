"""A própria empresa vira um cliente (`clients.is_own`): os chamados internos são dela e ela
conta nos relatórios como as outras. Os dados saem da configuração `company` para a linha dela
em `clients` (o telefone e o e-mail viram o primeiro da lista; o site ganha a coluna `website`).
Se a empresa já estava cadastrada como cliente (mesmo CNPJ), esse cadastro passa a ser o dela,
sem o contrato (a tela Empresa não o mostra).

O endereço continua opcional só para ela (a restrição `address` o exige dos outros clientes).

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Os campos de texto da configuração com o mesmo nome da coluna.
TEXTS = (
    "name",
    "trade_name",
    "state_registration",
    "municipal_registration",
    "website",
    "postal_code",
    "street",
    "number",
    "complement",
    "district",
    "city",
    "state",
)


def upgrade() -> None:
    op.add_column(
        "clients", sa.Column("is_own", sa.Boolean(), server_default=sa.false(), nullable=False)
    )
    op.add_column("clients", sa.Column("website", sa.Text(), nullable=True))
    for column in ("postal_code", "city", "state"):
        op.alter_column("clients", column, nullable=True)
    op.create_check_constraint(
        op.f("clients_address_check"),
        "clients",
        "is_own OR (postal_code IS NOT NULL AND city IS NOT NULL AND state IS NOT NULL)",
    )
    op.create_index(
        "clients_is_own_key",
        "clients",
        ["is_own"],
        unique=True,
        postgresql_where=sa.text("is_own"),
    )
    phones = (
        "CASE WHEN s.value->>'phone' IS NULL THEN '{}'::text[] ELSE ARRAY[s.value->>'phone'] END"
    )
    emails = (
        "CASE WHEN s.value->>'email' IS NULL THEN '{}'::text[] ELSE ARRAY[s.value->>'email'] END"
    )
    # Já cadastrada como cliente: o cadastro vira o dela, com o que a configuração tiver.
    sets = ", ".join(f"{c} = coalesce(s.value->>'{c}', clients.{c})" for c in TEXTS)
    op.execute(
        f"""
        UPDATE clients SET is_own = true, kind = 'company', {sets},
            id_number = NULL, birth_date = NULL, contract_type = NULL, contract_hours = NULL,
            phones = CASE WHEN s.value->>'phone' IS NULL THEN clients.phones ELSE
                ARRAY[s.value->>'phone'] || array_remove(clients.phones, s.value->>'phone') END,
            emails = CASE WHEN s.value->>'email' IS NULL THEN clients.emails ELSE
                ARRAY[s.value->>'email'] || array_remove(clients.emails, s.value->>'email') END
        FROM settings s
        WHERE s.key = 'company' AND clients.document = s.value->>'document'
        """
    )
    columns = ", ".join(TEXTS)
    values = ", ".join(f"s.value->>'{c}'" for c in TEXTS)
    op.execute(
        f"""
        INSERT INTO clients (is_own, kind, document, phones, emails, {columns})
        SELECT true, 'company', s.value->>'document', {phones}, {emails}, {values}
        FROM settings s
        WHERE s.key = 'company' AND NOT EXISTS (SELECT 1 FROM clients WHERE is_own)
        """
    )
    op.execute("DELETE FROM settings WHERE key = 'company'")


def downgrade() -> None:
    pairs = ", ".join(f"'{c}', {c}" for c in TEXTS)
    op.execute(
        f"""
        INSERT INTO settings (key, value)
        SELECT 'company', jsonb_strip_nulls(jsonb_build_object(
            'document', document, 'phone', phones[1], 'email', emails[1], {pairs}))
        FROM clients WHERE is_own
        """
    )
    # Ela continua como um cliente comum (com os chamados); sem o endereço, fica vazio.
    op.execute(
        "UPDATE clients SET postal_code = coalesce(postal_code, ''),"
        " city = coalesce(city, ''), state = coalesce(state, '--') WHERE is_own"
    )
    op.drop_index("clients_is_own_key", table_name="clients")
    op.drop_constraint(op.f("clients_address_check"), "clients", type_="check")
    for column in ("postal_code", "city", "state"):
        op.alter_column("clients", column, nullable=False)
    op.drop_column("clients", "website")
    op.drop_column("clients", "is_own")
