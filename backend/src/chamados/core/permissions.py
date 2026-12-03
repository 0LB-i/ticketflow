"""Catálogo de permissões e papéis do sistema (docs/08 §8.3).

As permissões são códigos fixos. Um papel é uma lista deles. Algumas só valem para quem é
supervisor do grupo em questão (👤 na matriz do docs/08): o papel Colaborador não as tem
globalmente, e `can()` as concede pela supervisão.

O papel Agente de IA (`ai_agent`) é o do Colaborador (`agent`) e mais o token de API
(api_token.own): a conta de um assistente de IA, que cria, ajusta e revoga os próprios tokens na
tela. Só ele e o Administrador têm token (`identity/tokens.load_api_token` recusa o dos outros
papéis).

O papel Cliente (`client`) não tem nenhuma: a pessoa é de uma empresa atendida (o cadastro de
clientes, `users.client_id`) e só vê o painel dela (web/client_panel.py), com os chamados da
empresa (a visibilidade em modules/tickets/visibility.py). As telas e a API recusam o resto.

A exceção são os clientes (client.view e client.manage): nenhum papel os tem; valem só para
os membros do grupo marcado (`teams.manages_clients`, o Administradores da instalação; pedido do
usuário), mesmo que o papel seja Administrador. Para escolher o cliente de um chamado, todos
usam GET /clients/options, que devolve só o nome.

O filtro de visibilidade de chamados (`ticket_visibility_filter`) fica em
modules/tickets/visibility.py, e as ações em um chamado, em modules/tickets/rules.py.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum


class P(StrEnum):
    TICKET_CREATE = "ticket.create"
    TICKET_VIEW_TEAM = "ticket.view_team"
    TICKET_VIEW_ALL = "ticket.view_all"
    TICKET_COMMENT = "ticket.comment"
    TICKET_EDIT = "ticket.edit"
    TICKET_ASSIGN_SELF = "ticket.assign_self"
    TICKET_ASSIGN_OTHERS = "ticket.assign_others"
    TICKET_TRANSFER = "ticket.transfer"
    TICKET_TRANSITION = "ticket.transition"
    TICKET_APPROVE = "ticket.approve"
    TICKET_MERGE = "ticket.merge"
    TICKET_BULK = "ticket.bulk"
    TICKET_HIDE_CONTENT = "ticket.hide_content"
    TICKET_EXPORT = "ticket.export"
    KB_READ = "kb.read"
    KB_WRITE = "kb.write"
    KB_PUBLISH = "kb.publish"
    REPORT_VIEW_TEAM = "report.view_team"
    REPORT_VIEW_ALL = "report.view_all"
    ADMIN_USERS = "admin.users"
    ADMIN_ORGANIZATION = "admin.organization"
    ADMIN_CATALOG = "admin.catalog"
    ADMIN_SETTINGS = "admin.settings"
    AUDIT_VIEW = "audit.view"
    CLIENT_VIEW = "client.view"
    CLIENT_MANAGE = "client.manage"
    API_TOKEN_OWN = "api_token.own"  # noqa: S105 (código de permissão, não senha)


# Concedidas a quem é supervisor do grupo do chamado (👤).
SUPERVISOR = frozenset(
    {
        P.TICKET_APPROVE,
        P.TICKET_BULK,
        P.TICKET_HIDE_CONTENT,
        P.TICKET_EXPORT,
        P.KB_PUBLISH,
        P.REPORT_VIEW_TEAM,
    }
)

AGENT = frozenset(
    {
        P.TICKET_CREATE,
        P.TICKET_VIEW_TEAM,
        P.TICKET_COMMENT,
        P.TICKET_EDIT,
        P.TICKET_ASSIGN_SELF,
        P.TICKET_ASSIGN_OTHERS,
        P.TICKET_TRANSFER,
        P.TICKET_TRANSITION,
        P.TICKET_MERGE,
        P.KB_READ,
        P.KB_WRITE,
    }
)

ROLES: dict[str, frozenset[P]] = {
    "agent": AGENT,
    "ai_agent": AGENT | {P.API_TOKEN_OWN},
    "admin": frozenset(P) - {P.CLIENT_VIEW, P.CLIENT_MANAGE},
    "auditor": frozenset(
        {
            P.TICKET_VIEW_TEAM,
            P.TICKET_VIEW_ALL,
            P.TICKET_EXPORT,
            P.KB_READ,
            P.REPORT_VIEW_TEAM,
            P.REPORT_VIEW_ALL,
            P.AUDIT_VIEW,
        }
    ),
    "client": frozenset(),
}

# Quem é membro do grupo marcado (ativo, `teams.manages_clients`) vê, cadastra, altera e inativa
# clientes (`Actor.manages_clients`).
CLIENTS = frozenset({P.CLIENT_VIEW, P.CLIENT_MANAGE})

ROLE_NAMES = {
    "agent": "Colaborador",
    "ai_agent": "Agente de IA",
    "admin": "Administrador",
    "auditor": "Auditor",
    "client": "Cliente",
}
# O papel de quem é de uma empresa atendida: só o painel dela (docs/08).
CLIENT_ROLE = "client"


@dataclass(frozen=True)
class Actor:
    """Quem está agindo, com o que importa para decidir permissões."""

    user_id: int
    role: str
    teams: frozenset[int] = field(default_factory=frozenset)
    supervises: frozenset[int] = field(default_factory=frozenset)
    manages_clients: bool = False
    client_id: int | None = None  # a empresa do papel Cliente (users.client_id)

    @property
    def permissions(self) -> frozenset[P]:
        perms = ROLES.get(self.role, frozenset())
        return perms | CLIENTS if self.manages_clients else perms


def can(actor: Actor, permission: P, team_id: int | None = None) -> bool:
    """O ator tem a permissão (no grupo indicado, quando ela depende do grupo)?"""
    if permission in actor.permissions:
        return True
    return permission in SUPERVISOR and team_id is not None and team_id in actor.supervises


def effective_permissions(actor: Actor) -> list[str]:
    """Permissões globais + as de supervisor, se supervisionar algum grupo (para a interface)."""
    perms: Iterable[P] = actor.permissions | (SUPERVISOR if actor.supervises else frozenset())
    return sorted(perms)
