"""Regras das mensagens rápidas: cada pessoa vê, cria, edita e apaga só as suas. O atalho (o que se
digita depois de //) fica em minúsculas, só com letras, números, - e _."""

import re
from collections.abc import Sequence

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from chamados.modules.quick_replies.models import QuickReply

SHORTCUT = re.compile(r"[\w-]{1,30}")
MAX_TEXT = 4096

NOT_FOUND = "Mensagem rápida não encontrada."
BAD_SHORTCUT = "O atalho pode ter até 30 letras, números, - ou _ (sem espaços)."
EMPTY = "Escreva a mensagem."
TOO_LONG = "A mensagem passou do limite de 4096 caracteres."
DUPLICATE = "Você já tem uma mensagem rápida com este atalho."


async def list_for(db: AsyncSession, user_id: int) -> Sequence[QuickReply]:
    """As mensagens rápidas da pessoa, pelo atalho."""
    return (
        await db.scalars(
            select(QuickReply).where(QuickReply.user_id == user_id).order_by(QuickReply.shortcut)
        )
    ).all()


async def _mine(db: AsyncSession, user_id: int, reply_id: int) -> QuickReply:
    reply = await db.get(QuickReply, reply_id)
    if reply is None or reply.user_id != user_id:
        raise HTTPException(404, NOT_FOUND)
    return reply


async def save(
    db: AsyncSession, user_id: int, shortcut: str, body: str, reply_id: int | None = None
) -> QuickReply:
    """Cria (ou, com `reply_id`, edita) uma mensagem rápida da pessoa."""
    shortcut = shortcut.strip().removeprefix("//").lower()
    body = body.strip()
    if not SHORTCUT.fullmatch(shortcut):
        raise HTTPException(422, BAD_SHORTCUT)
    if not body:
        raise HTTPException(422, EMPTY)
    if len(body) > MAX_TEXT:
        raise HTTPException(422, TOO_LONG)
    reply = await _mine(db, user_id, reply_id) if reply_id is not None else None
    taken = await db.scalar(
        select(QuickReply.id).where(
            QuickReply.user_id == user_id,
            QuickReply.shortcut == shortcut,
            QuickReply.id != (reply.id if reply else 0),
        )
    )
    if taken is not None:
        raise HTTPException(422, DUPLICATE)
    if reply is None:
        reply = QuickReply(user_id=user_id, shortcut=shortcut, body=body)
        db.add(reply)
    else:
        reply.shortcut, reply.body = shortcut, body
    await db.commit()
    return reply


async def delete(db: AsyncSession, user_id: int, reply_id: int) -> None:
    await db.delete(await _mine(db, user_id, reply_id))
    await db.commit()
