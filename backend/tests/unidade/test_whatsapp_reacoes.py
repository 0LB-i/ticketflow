"""A reação do WhatsApp aceita só um emoji (com os modificadores), não um texto qualquer."""

import pytest

from chamados.modules.whatsapp.messages import _valid_emoji


@pytest.mark.parametrize(
    "emoji",
    ["👍", "❤️", "👍🏽", "👨‍💻", "🇧🇷", "🏴󠁧󠁢󠁳󠁣󠁴󠁿", "1️⃣", "#️⃣", "©️", "👩🏻‍❤️‍💋‍👨🏼", "‼️", "⁉️", "ℹ️", "↔️"],
)
def test_emoji_vale(emoji: str) -> None:
    assert _valid_emoji(emoji)


@pytest.mark.parametrize(
    "texto", ["", "ok", "1", "!", "#", "a👍", "👍 ", "→", "1⃣a", "‍", "️", "👍" * 17]
)
def test_texto_nao_vale(texto: str) -> None:
    assert not _valid_emoji(texto)
