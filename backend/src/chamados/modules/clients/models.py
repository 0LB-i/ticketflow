import uuid
from datetime import date, datetime

from sqlalchemy import (
    ARRAY,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Identity,
    Index,
    Integer,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from chamados.db.base import Base


def label_of(name: str | None, trade_name: str | None, city: str | None, state: str | None) -> str:
    """O `Client.label` a partir das colunas (para quem lê só elas, sem o cadastro)."""
    return name or trade_name or f"{city}/{state}"


class Client(Base):
    """Cliente atendido: pessoa física (CPF) ou jurídica (CNPJ). Não tem login no sistema.

    Os documentos, telefones e o CEP ficam só com dígitos (e letras, no CNPJ alfanumérico);
    a interface formata para exibir. Só o CEP, a cidade e a UF são obrigatórios.

    A própria empresa que usa o sistema também é um cliente (`is_own`, no máximo uma): os
    chamados internos são dela, e ela conta nos relatórios como os outros. Fica fora da tela e da
    API de clientes; é cadastrada em Administração › Empresa (`system/company.py`), com o
    endereço opcional e o site (`website`, só dela).
    """

    __tablename__ = "clients"
    __table_args__ = (
        CheckConstraint("kind IN ('person', 'company')", name="kind"),
        CheckConstraint("length(state) = 2", name="state"),
        CheckConstraint(
            "contract_type IN ('monthly', 'annual', 'on_demand')", name="contract_type"
        ),
        # As horas só no contrato mensal (por mês) ou anual (por ano).
        CheckConstraint(
            "contract_hours IS NULL OR (contract_type IN ('monthly', 'annual')"
            " AND contract_hours > 0)",
            name="contract_hours",
        ),
        CheckConstraint(
            "is_own OR (postal_code IS NOT NULL AND city IS NOT NULL AND state IS NOT NULL)",
            name="address",
        ),
        Index("clients_name_idx", text("lower(name)")),
        Index("clients_is_own_key", "is_own", unique=True, postgresql_where=text("is_own")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID, unique=True, server_default=text("gen_random_uuid()")
    )
    kind: Mapped[str] = mapped_column(Text)  # person (CPF) · company (CNPJ)
    name: Mapped[str | None] = mapped_column(Text)  # nome completo ou razão social
    trade_name: Mapped[str | None] = mapped_column(Text)  # nome fantasia
    document: Mapped[str | None] = mapped_column(Text, unique=True)  # CPF ou CNPJ
    id_number: Mapped[str | None] = mapped_column(Text)  # RG
    birth_date: Mapped[date | None] = mapped_column(Date)
    state_registration: Mapped[str | None] = mapped_column(Text)  # inscrição estadual
    municipal_registration: Mapped[str | None] = mapped_column(Text)  # inscrição municipal
    contact_name: Mapped[str | None] = mapped_column(Text)  # pessoa de contato na empresa
    emails: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    phones: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    website: Mapped[str | None] = mapped_column(Text)  # só a própria empresa
    postal_code: Mapped[str | None] = mapped_column(Text)
    street: Mapped[str | None] = mapped_column(Text)
    number: Mapped[str | None] = mapped_column(Text)
    complement: Mapped[str | None] = mapped_column(Text)
    district: Mapped[str | None] = mapped_column(Text)
    city: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    contract_type: Mapped[str | None] = mapped_column(Text)  # monthly · annual · on_demand
    contract_hours: Mapped[int | None] = mapped_column(Integer)  # por mês ou por ano
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    is_own: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    @property
    def label(self) -> str:
        """Como o cliente aparece nas listas e no chamado, mesmo sem nome."""
        return label_of(self.name, self.trade_name, self.city, self.state)
