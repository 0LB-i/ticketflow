"""Os dados da empresa que usa o sistema (Administração › Empresa): razão social e CNPJ, os
obrigatórios, e o resto opcional (inscrições, contato, endereço). A empresa é um cliente, o da
própria empresa (`Client.is_own`): os chamados internos são dela e ela conta nos relatórios como
os outros. Os dados são normalizados como os dos clientes (só dígitos no CNPJ, telefone e CEP); o
telefone e o e-mail são os primeiros das listas do cliente. Também vão para o cabeçalho dos PDFs
de relatório (`letterhead`).
"""

from typing import Annotated, Any

from fastapi import HTTPException
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from chamados.core.text import optional_text, required_text
from chamados.modules.clients import documents as doc
from chamados.modules.clients.models import Client

Text200 = Annotated[str, Field(max_length=200)]
Short = Annotated[str, Field(max_length=50)]


class CompanyIn(BaseModel):
    name: Text200 = Field(description="razão social")
    trade_name: Text200 | None = Field(default=None, description="nome fantasia")
    document: Short = Field(description="CNPJ, com ou sem pontuação (o alfanumérico também)")
    state_registration: Short | None = Field(default=None, description='IE, ou "ISENTO"')
    municipal_registration: Short | None = Field(default=None, description="IM")
    phone: Short | None = Field(default=None, description="com o DDD")
    email: EmailStr | None = None
    website: Text200 | None = None
    postal_code: Short | None = None
    street: Text200 | None = None
    number: Short | None = Field(default=None, description='"S/N" quando não houver')
    complement: Text200 | None = None
    district: Text200 | None = None
    city: Text200 | None = None
    state: str | None = Field(default=None, min_length=2, max_length=2, description="UF")


class Company(CompanyIn):
    email: str | None = None  # na saída, o que está gravado (sem revalidar)


def clean(data: CompanyIn) -> dict[str, Any]:
    """Valida e normaliza. Devolve os valores como vão para a configuração."""
    v: dict[str, Any] = {
        field: optional_text(value) if isinstance(value, str) else value
        for field, value in data.model_dump().items()
    }
    v["name"] = required_text(" ".join(data.name.split()), "Informe a razão social.")
    v["document"] = doc.normalize_document(data.document)
    if not v["document"]:
        raise HTTPException(422, "Informe o CNPJ.")
    if not doc.valid_cnpj(v["document"]):
        raise HTTPException(422, "CNPJ inválido.")
    if v["state_registration"]:
        v["state_registration"] = v["state_registration"].upper()
    if v["phone"]:
        v["phone"] = doc.normalize_phone(v["phone"])
        if not doc.valid_phone(v["phone"]):
            raise HTTPException(422, "Telefone inválido: informe o DDD e o número.")
    if v["email"]:
        v["email"] = v["email"].lower()
    if v["postal_code"]:
        v["postal_code"] = doc.only_digits(v["postal_code"])
        if len(v["postal_code"]) != 8:
            raise HTTPException(422, "CEP inválido: são 8 números.")
    if v["state"]:
        v["state"] = v["state"].upper()
        if v["state"] not in doc.UFS:
            raise HTTPException(422, "UF inválida.")
    return v


# Os campos que têm a coluna com o mesmo nome em `clients` (o telefone e o e-mail são listas).
COLUMNS = tuple(f for f in CompanyIn.model_fields if f not in ("phone", "email"))


def _of(client: Client) -> Company:
    return Company.model_validate(
        {f: getattr(client, f) for f in COLUMNS}
        | {
            "phone": client.phones[0] if client.phones else None,
            "email": client.emails[0] if client.emails else None,
        }
    )


async def get_company(db: AsyncSession) -> Company | None:
    client = await db.scalar(select(Client).where(Client.is_own))
    return _of(client) if client else None


async def save_company(db: AsyncSession, values: dict[str, Any]) -> tuple[Company, list[str]]:
    """Grava os dados limpos (`clean`) no cliente da empresa, sem o commit; devolve como ficaram
    e os campos que mudaram. Sem ele ainda, o cliente com o mesmo CNPJ (a empresa já cadastrada
    como cliente) passa a ser o dela, sem o contrato (que a tela Empresa não mostra) e com o que
    ela deixou vazio (os outros telefones e e-mails depois dos dela); sem esse, um novo. O nome e
    o CNPJ não repetem os de outro cliente (409)."""
    client = await db.scalar(select(Client).where(Client.is_own).with_for_update())
    phones: list[str] = []
    emails: list[str] = []
    if client is None:
        client = await db.scalar(select(Client).where(Client.document == values["document"]))
        if client is not None:
            client.is_own, client.kind, client.is_active = True, "company", True
            client.id_number = client.birth_date = None
            client.contract_type = client.contract_hours = None
            values = {
                f: getattr(client, f) if v is None and f in COLUMNS else v
                for f, v in values.items()
            }
            phones, emails = client.phones, client.emails
    others = select(Client.id).where(Client.id != (client.id if client else 0))
    if await db.scalar(others.where(Client.document == values["document"])):
        raise HTTPException(409, "Já existe um cliente com este CPF/CNPJ.")
    if await db.scalar(
        others.where(
            func.lower(func.unaccent(Client.name)) == func.lower(func.unaccent(values["name"]))
        )
    ):
        raise HTTPException(409, "Já existe um cliente com este nome.")
    before = _of(client).model_dump() if client else {}
    changed = sorted(f for f, value in values.items() if before.get(f) != value)
    if client is None:
        client = Client(is_own=True, kind="company")
        db.add(client)
    for field in COLUMNS:
        setattr(client, field, values[field])
    phone, email = values["phone"], values["email"]
    client.phones = ([phone] if phone else []) + [p for p in phones if p != phone]
    client.emails = ([email] if email else []) + [e for e in emails if e != email]
    await db.flush()
    return _of(client), changed


def letterhead(company: Company | None) -> list[str]:
    """As linhas da empresa no cabeçalho dos PDFs: o nome fantasia (quando há), a razão social, o
    CNPJ e o e-mail (quando há). Sem os dados cadastrados, nenhuma."""
    if company is None:
        return []
    cnpj = f"CNPJ {doc.format_document(company.document, 'company')}"
    lines = [company.trade_name, company.name, cnpj, company.email]
    return [line for line in lines if line]


async def get_letterhead(db: AsyncSession) -> list[str]:
    return letterhead(await get_company(db))
