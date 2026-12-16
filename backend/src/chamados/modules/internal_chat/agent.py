"""O assistente de IA no chat interno (3.15.1). A pessoa escreve para a integração (a conta de um
token de API) que tem um assistente ligado na tela Conexões externas (`connections`); o envio
põe na fila a tarefa `internal_chat.agent_reply` (`service._ask_agent`), e o worker leva a
mensagem ao servidor de API do assistente (`connections.client.ask`, ex.: o Hermes) e grava a
resposta na conversa, em nome da integração. Enquanto ele trabalha, o lado da integração na conversa
(`InternalChatMember.activity`) diz o que ele está fazendo, e a conversa aberta mostra; o que ele
diz no meio do trabalho (os comentários) vai para a conversa na hora, como no WhatsApp.

Uma sessão do assistente por conversa (`conversation` e `X-Hermes-Session-Key`): cada pessoa
conversa com ele à parte. Ele age com as permissões do token da integração, quem quer que
pergunte; só fica sabendo quem perguntou (`instructions`)."""

from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from chamados.config import Settings
from chamados.core.i18n import translate
from chamados.modules.connections.client import ask
from chamados.modules.connections.service import agent_for
from chamados.modules.identity.models import User
from chamados.modules.internal_chat import service
from chamados.modules.internal_chat.models import InternalChat, InternalChatMember, InternalMessage
from chamados.modules.organization.models import Team, TeamMember
from chamados.modules.system.service import user_locale
from chamados.modules.whatsapp.service import MAX_TEXT

GAVE_UP = "Não consegui responder agora. Tente de novo daqui a pouco."


def _chunks(text: str) -> Iterator[str]:
    """A resposta em mensagens de até `MAX_TEXT`, cortada numa quebra de linha quando dá."""
    while len(text) > MAX_TEXT:
        cut = text.rfind("\n", 0, MAX_TEXT)
        if cut <= 0:
            cut = MAX_TEXT
        yield text[:cut]
        text = text[cut:].lstrip("\n")
    if text:
        yield text


def _input(messages: Sequence[InternalMessage]) -> str:
    lines = []
    for m in messages:
        if m.file_name:
            lines.append(f"[Arquivo anexado, que você não recebe: {m.file_name}]")
        if m.body:
            lines.append(m.body)
    return "\n".join(lines)


async def _instructions(db: AsyncSession, person: User) -> str:
    teams = await db.scalars(
        select(Team.name)
        .join(TeamMember, TeamMember.team_id == Team.id)
        .where(TeamMember.user_id == person.id)
        .order_by(Team.name)
    )
    name = person.display_name or person.full_name
    who = ", ".join([person.role.name, *teams])
    return (
        f"Você está no chat interno do TicketFlow, numa conversa só com {name} ({who}). "
        "O texto da sua resposta vai direto para essa conversa."
    )


async def _context(
    db: AsyncSession, args: dict[str, Any]
) -> tuple[list[InternalMessage], InternalChat, User, int] | None:
    """As mensagens da pessoa ainda não apagadas, a conversa, a pessoa e a integração; None se
    não há mais o que responder (apagadas, ou já respondidas: a tarefa pode rodar de novo)."""
    messages = list(
        await db.scalars(
            select(InternalMessage)
            .where(
                InternalMessage.id.in_(args["message_ids"]), InternalMessage.deleted_at.is_(None)
            )
            .order_by(InternalMessage.id)
        )
    )
    if not messages:
        return None
    chat = await db.get(InternalChat, messages[0].chat_id)
    person = await db.get(User, messages[0].author_id)
    # A tarefa só nasce na conversa de duas pessoas (não no canal: service._ask_agent).
    if chat is None or person is None or chat.team_id is not None:  # impossível
        return None
    agent_id = chat.user_b_id if chat.user_a_id == person.id else chat.user_a_id
    if agent_id is None:  # impossível: a conversa de duas pessoas tem as duas
        return None
    answered = await db.scalar(
        select(InternalMessage.id).where(
            InternalMessage.chat_id == chat.id,
            InternalMessage.author_id == agent_id,
            InternalMessage.reply_to_id == messages[0].id,
        )
    )
    return None if answered else (messages, chat, person, agent_id)


async def _show(db: AsyncSession, chat: InternalChat, agent_id: int, activity: str | None) -> None:
    """O que o assistente está fazendo na conversa ("" trabalhando, o nome da ferramenta; None
    parado), sem o commit."""
    await db.execute(
        update(InternalChatMember)
        .where(InternalChatMember.chat_id == chat.id, InternalChatMember.user_id == agent_id)
        .values(activity=activity)
        .execution_options(synchronize_session=False)
    )


def _add(
    db: AsyncSession, chat: InternalChat, agent_id: int, reply_to: int | None, text: str
) -> None:
    now = datetime.now(UTC)
    db.add_all(
        InternalMessage(
            chat_id=chat.id,
            author_id=agent_id,
            body=part,
            reply_to_id=reply_to if i == 0 else None,  # a pergunta; e a marca de já respondida
            sent_at=now,
        )
        for i, part in enumerate(_chunks(text))
    )
    chat.last_message_at = now


async def _write(
    db: AsyncSession, chat: InternalChat, agent_id: int, reply_to: int, text: str
) -> None:
    _add(db, chat, agent_id, reply_to, text)
    await _show(db, chat, agent_id, None)


async def reply(db: AsyncSession, _settings: Settings, args: dict[str, Any]) -> None:
    """A tarefa `internal_chat.agent_reply`: marca como lidas (os ticks azuis), pergunta ao
    assistente e grava a resposta, citando a pergunta. Com o assistente desligado (ou a integração
    desativada, ao revogar o token) antes da vez dela, não faz nada."""
    found = await _context(db, args)
    if found is None:
        return
    messages, chat, person, agent_id = found
    conn = await agent_for(db, agent_id)
    if conn is None:
        return
    url, key = conn.url, conn.key
    instructions = await _instructions(db, person)
    await service.mark_read(db, chat, agent_id)
    await _show(db, chat, agent_id, "")
    await db.commit()  # nenhuma transação aberta enquanto o assistente pensa (3.12)
    shown = ""

    async def progress(tool: str) -> None:
        nonlocal shown
        if tool != shown:  # cada mudança avisa as telas (o gatilho da coluna)
            shown = tool
            await _show(db, chat, agent_id, tool)
            await db.commit()

    async def note(text: str) -> None:
        """O comentário vira mensagem na hora, sem citar a pergunta (a citação marca a pergunta
        respondida). Na nova tentativa, o assistente pode repetir os que já foram: esses, não."""
        sent = await db.scalar(
            select(InternalMessage.id).where(
                InternalMessage.chat_id == chat.id,
                InternalMessage.author_id == agent_id,
                InternalMessage.id > messages[0].id,
                InternalMessage.body == next(_chunks(text)),
            )
        )
        if sent is None:
            _add(db, chat, agent_id, None, text)
            await db.commit()

    session = f"ticketflow-{chat.public_id}"
    try:
        text = await ask(
            url,
            key,
            session=session,
            instructions=instructions,
            text=_input(messages),
            request_id=f"{session}-{messages[0].id}",
            progress=progress,
            note=note,
        )
    except Exception:
        await db.rollback()
        await _show(db, chat, agent_id, None)
        await db.commit()
        raise
    await _write(db, chat, agent_id, messages[0].id, text)
    await db.commit()


async def gave_up(db: AsyncSession, _settings: Settings, args: dict[str, Any]) -> None:
    """Esgotadas as tentativas, a integração avisa na conversa: a pessoa não fica esperando."""
    found = await _context(db, args)
    if found is None:
        return
    messages, chat, person, agent_id = found
    await _write(
        db, chat, agent_id, messages[0].id, translate(GAVE_UP, await user_locale(db, person))
    )
    await db.commit()
