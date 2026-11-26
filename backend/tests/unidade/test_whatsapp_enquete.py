"""A pergunta da enquete na citação (o texto que a ponte monta tem as opções embaixo)."""

from chamados.modules.whatsapp.service import poll_question


def test_a_pergunta_da_enquete() -> None:
    assert poll_question("*Melhor dia?*\n\n○ Seg\n○ Ter") == "Melhor dia?"
    assert poll_question("Só a pergunta") == "Só a pergunta"  # as guardadas antes
    assert poll_question(None) == ""
