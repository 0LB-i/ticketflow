"""Foto do perfil, aparência do chat e cores das telas (tela Meu perfil). A imagem enviada vira
um WebP 256×256, recortado no centro: a foto do celular serve sem a pessoa diminuir antes, e os
metadados (local, câmera) não ficam.
"""

import hashlib
import io
import re

from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool
from PIL import Image, ImageOps
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from chamados.modules.identity.models import User

AVATAR_MAX_BYTES = 5 * 1024 * 1024
AVATAR_SIZE = 256
# Abrir a imagem só lê o cabeçalho; acima disso ela nem é decodificada (bomba de descompressão).
MAX_PIXELS = 40_000_000
INVALID_AVATAR = "Foto inválida: envie uma imagem PNG, JPEG ou WebP."
# Aparência do chat: as cores do balão enviado e os fundos da conversa (static/css/input.css).
CHAT_BUBBLES = ("verde", "azul", "roxo", "rosa", "cinza")
CHAT_WALLPAPERS = ("clara", "escura", "verde", "verde-petroleo", "laranja", "grafite")
# Ou uma cor personalizada (#rrggbb), com o texto ajustado em web/palette.py (bubble_tokens).
CUSTOM_COLOR = re.compile(r"#[0-9a-fA-F]{6}")
CUSTOM_DEFAULT = "#FFE4A0"


def _webp(raw: bytes) -> bytes:
    try:
        with Image.open(io.BytesIO(raw), formats=("PNG", "JPEG", "WEBP")) as image:
            if image.width * image.height > MAX_PIXELS:
                raise HTTPException(422, INVALID_AVATAR)
            square = ImageOps.fit(
                ImageOps.exif_transpose(image).convert("RGBA"), (AVATAR_SIZE, AVATAR_SIZE)
            )
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, INVALID_AVATAR) from exc
    out = io.BytesIO()
    square.save(out, "WEBP", quality=85)
    return out.getvalue()


async def set_avatar(db: AsyncSession, user: User, raw: bytes) -> None:
    if len(raw) > AVATAR_MAX_BYTES:
        raise HTTPException(422, "A foto pode ter no máximo 5 MB.")
    data = await run_in_threadpool(_webp, raw)
    user.avatar = data
    user.avatar_hash = hashlib.sha256(data).hexdigest()[:16]
    await db.commit()


async def remove_avatar(db: AsyncSession, user: User) -> None:
    user.avatar = None
    user.avatar_hash = None
    await db.commit()


async def avatar(db: AsyncSession, user: User) -> bytes | None:
    return await db.scalar(select(User.avatar).where(User.id == user.id))


async def set_chat_look(db: AsyncSession, user: User, bubble: str, wallpaper: str) -> None:
    """O balão é uma das cores ou `#rrggbb`. Fora disso (o padrão) grava nulo: o balão na cor
    da marca e o fundo do tema."""
    custom = CUSTOM_COLOR.fullmatch(bubble)
    user.chat_bubble = bubble.upper() if custom else bubble if bubble in CHAT_BUBBLES else None
    user.chat_wallpaper = wallpaper if wallpaper in CHAT_WALLPAPERS else None
    await db.commit()


async def set_colors(db: AsyncSession, user: User, colors: dict[str, str] | None) -> None:
    """As cores das telas da pessoa (marca, neutra e fundo, já conferidas); None volta às da
    instalação."""
    user.colors = colors
    await db.commit()
