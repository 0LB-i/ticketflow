"""Importa todos os modelos, para o Alembic e para os relacionamentos por nome."""

from chamados.modules.appointments.models import Appointment, AppointmentAttendee
from chamados.modules.attachments.models import Attachment
from chamados.modules.audit.models import AuditLog
from chamados.modules.catalog.models import Category, ResolutionCode, TicketStatus
from chamados.modules.clients.models import Client
from chamados.modules.identity.models import AuthToken, User, UserSession
from chamados.modules.implementations.models import (
    ImplementationCell,
    ImplementationColumn,
    ImplementationList,
    ImplementationRow,
    ImplementationStatus,
)
from chamados.modules.internal_chat.models import InternalChat, InternalChatMember, InternalMessage
from chamados.modules.jobs.models import Job, OutboxEvent
from chamados.modules.organization.models import Role, Team, TeamMember
from chamados.modules.projects.models import Project, ProjectLink, ProjectStep
from chamados.modules.quick_replies.models import QuickReply
from chamados.modules.reports.models import ReportExport
from chamados.modules.system.models import SystemSetting, WorkSchedule
from chamados.modules.tickets.models import (
    Ticket,
    TicketComment,
    TicketEvent,
    TicketTeam,
)
from chamados.modules.tools.models import ToolLink
from chamados.modules.whatsapp.models import (
    WhatsAppBroadcast,
    WhatsAppChannel,
    WhatsAppChannelManager,
    WhatsAppChat,
    WhatsAppMessage,
)

__all__ = [
    "Appointment",
    "AppointmentAttendee",
    "Attachment",
    "AuditLog",
    "AuthToken",
    "Category",
    "Client",
    "ImplementationCell",
    "ImplementationColumn",
    "ImplementationList",
    "ImplementationRow",
    "ImplementationStatus",
    "InternalChat",
    "InternalChatMember",
    "InternalMessage",
    "Job",
    "OutboxEvent",
    "Project",
    "ProjectLink",
    "ProjectStep",
    "QuickReply",
    "ReportExport",
    "ResolutionCode",
    "Role",
    "SystemSetting",
    "Team",
    "TeamMember",
    "Ticket",
    "TicketComment",
    "TicketEvent",
    "TicketStatus",
    "TicketTeam",
    "ToolLink",
    "User",
    "UserSession",
    "WhatsAppBroadcast",
    "WhatsAppChannel",
    "WhatsAppChannelManager",
    "WhatsAppChat",
    "WhatsAppMessage",
    "WorkSchedule",
]
