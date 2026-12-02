"""Filtro de saída do WhatsApp para a assistente de IA (MCP): o texto que vai a uma conversa só
cita os chamados e os contatos do cliente dela (`whatsapp.service.chat_clients`).

É a barreira contra o cliente que, na própria conversa, pede à assistente dados de outro cliente
("qual o status do chamado 1234?", "me passa o telefone do fulano"): as instruções do servidor
pedem para não fazer, e aqui o servidor recusa. Pega o que tem forma: o número de um chamado de
outro cliente e telefone (brasileiro, com ou sem o DDD), e-mail, CPF ou CNPJ que não sejam do
cliente, da própria conversa (no grupo, de quem já mandou mensagem nela), da empresa ou da equipe.
Na dúvida, recusa: um protocolo com a forma de telefone também volta. O vazamento escrito com
outras palavras passa (e o telefone de fora do Brasil): para ele, só a sessão da assistente presa
à conversa.
"""

import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from chamados.core.permissions import CLIENT_ROLE
from chamados.modules.clients import documents as doc
from chamados.modules.clients.models import Client
from chamados.modules.identity.models import User
from chamados.modules.organization.models import Role
from chamados.modules.system.company import get_company
from chamados.modules.tickets.models import Ticket
from chamados.modules.whatsapp import service as whatsapp
from chamados.modules.whatsapp.models import WhatsAppChat, WhatsAppMessage

# A citação de um chamado: "#1234", "chamado 1234", "chamado: 1234", "chamado nº. 1234", "chamado
# número 1234", "ticket (1234)", o endereço ".../chamados/1234". A lista que vem depois ("chamados
# 1234, 1235 e 1236"), pela MORE_TICKETS.
TICKET = re.compile(
    r"(?:#|\b(?:chamados?|tickets?)\b[\s:#(/-]*"
    r"(?:(?:n(?:[º°o]|\.\s*[º°o])?|n[úu]mero|num)\.?[\s:#]*)?)(\d{3,9})\b",
    re.IGNORECASE,
)
MORE_TICKETS = re.compile(r"\s*(?:,|;|&|\be\b|\bou\b|\band\b)\s*#?(\d{3,9})\b", re.IGNORECASE)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
DIGITS = re.compile(r"\d+")
# O que liga os pedaços de um telefone ou documento: "(11) 98888-7777", "123.456.789-09",
# "11.222.333/0001-81", "+55 11". Uma quebra de linha separa.
GLUE = re.compile(r"[ ().\-/+]{1,3}")
MAX_PARTS = 5  # o CNPJ com a pontuação tem 5 pedaços
# O CNPJ alfanumérico (a partir de 2026) só é reconhecido com a pontuação.
CNPJ_ALNUM = re.compile(r"\b[0-9A-Z]{2}\.[0-9A-Z]{3}\.[0-9A-Z]{3}/[0-9A-Z]{4}-\d{2}\b", re.I)


def _phone(digits: str) -> str | None:
    """O telefone brasileiro, com o DDD e sem o 55: celular (com o 9, ou o antigo, sem ele) ou
    fixo (de 2 a 5); aceita o 0 do DDD e o código da operadora (0 21 11 9…). None se não é um."""
    d = digits.lstrip("0")
    if len(d) in (12, 13) and not d.startswith("55"):
        d = d[2:]
    p = doc.normalize_phone(d)
    mobile = (len(p) == 11 and p[2] == "9") or (len(p) == 10 and p[2] in "6789")
    landline = len(p) == 10 and p[2] in "2345"
    return p if (mobile or landline) and doc.valid_phone(p) else None


def _local(digits: str, shown: str) -> bool:
    """O número sem o DDD, com o hífen: 98888-7777, 3333-4444."""
    return "-" in shown and (
        (len(digits) == 9 and digits[0] == "9") or (len(digits) == 8 and digits[0] in "23456789")
    )


def _tickets(text: str) -> dict[int, str]:
    """Os números de chamado citados, cada um como apareceu."""
    found: dict[int, str] = {}
    for m in TICKET.finditer(text):
        found.setdefault(int(m.group(1)), m.group(0).strip())
        position = m.end()
        while more := MORE_TICKETS.match(text, position):
            found.setdefault(int(more.group(1)), more.group(1))
            position = more.end()
    return found


def _numbers(text: str) -> list[tuple[str, str]]:
    """Os telefones e documentos do texto: o trecho como apareceu e os dígitos (do CNPJ
    alfanumérico, os caracteres). Cada pedaço de
    dígitos com os vizinhos ligados por pontuação (até 5), do trecho maior para o menor: um
    telefone colado a um número de chamado ou numa lista ("11 98888-7777 / 11 97777-6666")
    aparece sozinho."""
    parts = list(DIGITS.finditer(text))
    found: list[tuple[str, str]] = []
    i = 0
    while i < len(parts):
        last = i
        while (
            last + 1 < min(len(parts), i + MAX_PARTS)
            and GLUE.fullmatch(text[parts[last].end() : parts[last + 1].start()]) is not None
        ):
            last += 1
        start = parts[i].start()
        if start and text[start - 1] in "(+":  # o "(" do DDD e o "+" do 55 vão junto
            start -= 1
        for j in range(last, i - 1, -1):
            shown = text[start : parts[j].end()]
            digits = "".join(p.group() for p in parts[i : j + 1])
            if _phone(digits) or doc.valid_cpf(digits) or doc.valid_cnpj(digits):
                found.append((shown, digits))
                i = j + 1
                break
            if _local(digits, shown):
                found.append((shown, digits))
                i = j + 1
                break
        else:
            i += 1
    found += [
        (m.group(0), doc.normalize_document(m.group(0)))
        for m in CNPJ_ALNUM.finditer(text)
        if re.search("[A-Z]", m[0], re.I)
    ]
    return found


def _phones(values: list[str | None]) -> set[str]:
    found: set[str] = set()
    for value in values:
        if value:
            found |= doc.phone_variants(doc.normalize_phone(value))
    return found


class _Allowed:
    """Os contatos que podem sair nesta conversa (lidos só quando o texto tem algum)."""

    def __init__(self) -> None:
        self.phones: set[str] = set()
        self.emails: set[str] = set()
        self.documents: set[str] = set()


async def _allowed(db: AsyncSession, chat: WhatsAppChat, clients: list[Client]) -> _Allowed:
    allowed = _Allowed()
    jids = await db.scalars(
        select(WhatsAppMessage.sender_jid)
        .where(WhatsAppMessage.chat_id == chat.id, WhatsAppMessage.sender_jid.is_not(None))
        .distinct()
    )
    people = [chat.jid, *jids]
    allowed.phones |= _phones(
        [
            user
            for user, _, server in (j.partition("@") for j in people)
            if server == "s.whatsapp.net"
        ]
    )
    for client in clients:
        allowed.phones |= _phones(list(client.phones))
        allowed.emails |= {e.lower() for e in client.emails}
        if client.document:
            allowed.documents.add(client.document)
    if company := await get_company(db):
        allowed.phones |= _phones([company.phone])
        if company.email:
            allowed.emails.add(company.email.lower())
        allowed.documents.add(doc.normalize_document(company.document))
    staff = await db.execute(
        select(User.phone, User.email)
        .join(Role, Role.id == User.role_id)
        .where(User.is_active.is_(True), User.deleted_at.is_(None), Role.code != CLIENT_ROLE)
    )
    for phone, email in staff:
        allowed.phones |= _phones([phone])
        if email:
            allowed.emails.add(email.lower())
    return allowed


async def leaks(db: AsyncSession, chat: WhatsAppChat, text: str) -> list[tuple[str, str]]:
    """O que o texto cita e não pode sair nesta conversa (vazio: pode mandar): o tipo (`ticket`
    ou `contact`) e o item como apareceu no texto ("#1234", o telefone, o e-mail), para a
    assistente saber o que tirar."""
    tickets = _tickets(text)
    emails = [m.group(0) for m in EMAIL.finditer(text)]
    numbers = _numbers(text)
    if not tickets and not emails and not numbers:
        return []
    clients = await whatsapp.chat_clients(db, chat)
    found: list[tuple[str, str]] = []

    if tickets:
        rows = await db.execute(
            select(Ticket.number, Ticket.client_id).where(Ticket.number.in_(list(tickets)))
        )
        owners = {number: client for number, client in rows}
        mine = {c.id for c in clients}
        # Um número que não é de chamado nenhum não revela nada.
        found += [
            ("ticket", shown)
            for n, shown in tickets.items()
            if n in owners and owners[n] not in mine
        ]

    if not emails and not numbers:
        return found
    allowed = await _allowed(db, chat, clients)
    found += [("contact", e) for e in emails if e.lower() not in allowed.emails]
    for shown, digits in numbers:
        phone = _phone(digits) if digits.isdigit() else None
        if (
            (phone is not None and phone in allowed.phones)
            or digits in allowed.documents
            or (_local(digits, shown) and any(p.endswith(digits) for p in allowed.phones))
        ):
            continue
        found.append(("contact", shown))
    return found
