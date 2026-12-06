"""Regras dos links da tela Ferramentas: todos veem os da empresa (`owner_id` nulo) e os seus; os da
empresa só quem tem `admin.settings` cria, edita e apaga; os pessoais, só o dono."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from chamados.core.permissions import Actor, P, can
from chamados.modules.tools.models import ToolLink

NOT_FOUND = "Link não encontrado."
FORBIDDEN = "Você não tem permissão para esta ação."
NO_TITLE = "Escreva o nome do link (até 80 caracteres)."
BAD_URL = "Endereço inválido: use um link http:// ou https://."
TOO_LONG = "A categoria vai até 40 caracteres e a descrição até 200."
# Um esquema sem "//" (javascript:, mailto:…); "host:8080" é um nome com a porta.
OTHER_SCHEME = re.compile(r"[a-zA-Z][\w+.-]*:(?!\d)")


@dataclass(frozen=True)
class LinkData:
    title: str
    url: str
    category: str = ""
    description: str = ""


async def list_for(db: AsyncSession, user_id: int) -> tuple[Sequence[ToolLink], Sequence[ToolLink]]:
    """Os da empresa e os da pessoa, por categoria (sem categoria por último) e nome."""
    links = (
        await db.scalars(
            select(ToolLink)
            .where((ToolLink.owner_id.is_(None)) | (ToolLink.owner_id == user_id))
            .order_by(
                ToolLink.category.is_(None),
                func.lower(ToolLink.category),
                func.lower(ToolLink.title),
            )
        )
    ).all()
    return [x for x in links if x.owner_id is None], [x for x in links if x.owner_id is not None]


def normalize_url(url: str) -> str:
    """Sem o esquema, vale https://. Só http e https, com o nome do site."""
    url = url.strip()
    if url and "://" not in url and not OTHER_SCHEME.match(url):
        url = "https://" + url
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 (uma porta inválida dá ValueError)
    except ValueError:
        raise HTTPException(422, BAD_URL) from None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname or len(url) > 2048:
        raise HTTPException(422, BAD_URL)
    return url


def _can_edit(actor: Actor, link: ToolLink) -> bool:
    if link.owner_id is None:
        return can(actor, P.ADMIN_SETTINGS)
    return link.owner_id == actor.user_id


async def load(db: AsyncSession, actor: Actor, link_id: int) -> ToolLink:
    """Um link que a pessoa pode editar (o pessoal de outra pessoa: 404, como se não existisse)."""
    link = await db.get(ToolLink, link_id)
    if link is None or link.owner_id not in (None, actor.user_id):
        raise HTTPException(404, NOT_FOUND)
    if not _can_edit(actor, link):
        raise HTTPException(403, FORBIDDEN)
    return link


async def save(
    db: AsyncSession, actor: Actor, data: LinkData, *, shared: bool, link_id: int | None = None
) -> ToolLink:
    """Cria (ou, com `link_id`, edita) um link da empresa (`shared`) ou da pessoa."""
    title, category, description = (
        data.title.strip(),
        data.category.strip(),
        data.description.strip(),
    )
    if not title or len(title) > 80:
        raise HTTPException(422, NO_TITLE)
    if len(category) > 40 or len(description) > 200:
        raise HTTPException(422, TOO_LONG)
    url = normalize_url(data.url)
    if link_id is None:
        if shared and not can(actor, P.ADMIN_SETTINGS):
            raise HTTPException(403, FORBIDDEN)
        link = ToolLink(owner_id=None if shared else actor.user_id, title=title, url=url)
        db.add(link)
    else:
        link = await load(db, actor, link_id)
        link.title, link.url = title, url
    link.category, link.description = category or None, description or None
    await db.commit()
    return link


async def delete(db: AsyncSession, actor: Actor, link_id: int) -> None:
    await db.delete(await load(db, actor, link_id))
    await db.commit()


async def categories(db: AsyncSession, user_id: int) -> list[str]:
    """As categorias em uso (para sugerir no campo)."""
    rows = await db.scalars(
        select(ToolLink.category)
        .where(
            ToolLink.category.is_not(None),
            (ToolLink.owner_id.is_(None)) | (ToolLink.owner_id == user_id),
        )
        .distinct()
        .order_by(ToolLink.category)
    )
    return [c for c in rows if c]
