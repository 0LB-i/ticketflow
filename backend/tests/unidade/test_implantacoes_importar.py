"""A confirmação da importação lê o CSV da prévia sempre com vírgula, sem adivinhar o separador."""

from chamados.modules.implementations.importing import read_preview


def test_previa_sempre_com_virgula() -> None:
    # O ponto e vírgula em toda linha não vira o separador: fica no texto da célula.
    previa = "Cliente,Rede\r\nA,10.0.0.1; 10.0.0.2\r\nB,10.0.1.1; 10.0.1.2\r\n"
    assert read_preview(previa) == [
        ["Cliente", "Rede"],
        ["A", "10.0.0.1; 10.0.0.2"],
        ["B", "10.0.1.1; 10.0.1.2"],
    ]
    assert read_preview("Cliente;Obs\r\nA;b\r\n") == [["Cliente;Obs"], ["A;b"]]
