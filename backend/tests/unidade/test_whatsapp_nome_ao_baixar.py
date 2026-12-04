"""O nome do arquivo ao baixar uma mensagem do chat: a extensão do tipo só entra quando falta."""

from pathlib import Path

import pytest

from chamados.modules.whatsapp.messages import download_name

SALVO = Path("in/canal/3EB0ABC")


@pytest.mark.parametrize(
    ("nome", "mime", "esperado"),
    [
        (None, "image/jpeg", "3EB0ABC.jpg"),  # a foto do WhatsApp não tem nome
        (None, "audio/ogg; codecs=opus", "3EB0ABC.ogg"),
        ("notas", "text/plain", "notas.txt"),
        ("Relatório v2.0 final", "application/pdf", "Relatório v2.0 final.pdf"),
        ("rel.pdf", "application/pdf", "rel.pdf"),
        # Extensão que o Python não conhece, ou outra que não a do tipo: fica como está.
        ("extrato.ofx", "application/octet-stream", "extrato.ofx"),
        ("servidor.log", "text/plain", "servidor.log"),
        ("backup.gz", "application/gzip", "backup.gz"),
        # O tipo genérico daria .bin: sem extensão mesmo.
        ("notas", "application/octet-stream", "notas"),
        (None, None, "3EB0ABC"),
    ],
)
def test_nome_ao_baixar(nome: str | None, mime: str | None, esperado: str) -> None:
    assert download_name(nome, SALVO, mime) == esperado
