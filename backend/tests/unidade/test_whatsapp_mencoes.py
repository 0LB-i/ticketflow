"""Marcar com @ no envio (whatsapp.service.mark_mentions): o @nome escolhido na lista vira o @ com
a chave (os dígitos do jid; no chat interno, o id da pessoa)."""

from chamados.modules.whatsapp.service import Mention, mark_mentions


def test_o_nome_mais_comprido_primeiro_e_so_o_nome_inteiro() -> None:
    texto, marcados = mark_mentions(
        "@Ana Lima, @Ana e @Anabela", [Mention("Ana", "1"), Mention("Ana Lima", "2", "2@lid")]
    )
    assert texto == "@2, @1 e @Anabela"
    assert marcados == {
        "2": {"jid": "2@lid", "name": "Ana Lima"},
        "1": {"jid": None, "name": "Ana"},
    }


def test_o_nome_que_saiu_do_texto_nao_marca() -> None:
    assert mark_mentions("sem ninguém", [Mention("Ana", "1")]) == ("sem ninguém", None)
