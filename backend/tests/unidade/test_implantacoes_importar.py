"""A leitura do CSV da importação: a confirmação lê a prévia sempre com vírgula, sem adivinhar o
separador, e as colunas vazias do fim ficam de fora sem travar."""

import time

import pytest
from fastapi import HTTPException

from chamados.modules.implementations.importing import read_csv, read_preview


def test_previa_sempre_com_virgula() -> None:
    # O ponto e vírgula em toda linha não vira o separador: fica no texto da célula.
    previa = "Cliente,Rede\r\nA,10.0.0.1; 10.0.0.2\r\nB,10.0.1.1; 10.0.1.2\r\n"
    assert read_preview(previa) == [
        ["Cliente", "Rede"],
        ["A", "10.0.0.1; 10.0.0.2"],
        ["B", "10.0.1.1; 10.0.1.2"],
    ]
    assert read_preview("Cliente;Obs\r\nA;b\r\n") == [["Cliente;Obs"], ["A;b"]]


def test_colunas_vazias_do_fim_ficam_de_fora() -> None:
    assert read_csv(b"Cliente,Obs,,\r\nA,,,\r\nB,x\r\n") == [
        ["Cliente", "Obs"],
        ["A", ""],
        ["B", "x"],
    ]
    with pytest.raises(HTTPException, match="até 100 colunas"):
        read_csv(("Cliente" + ",x" * 101 + "\r\nA\r\n").encode())


def test_linha_cheia_de_virgulas_nao_trava() -> None:
    # Perto dos 256 KB: uma linha com 200 mil vírgulas e mil linhas embaixo.
    arquivo = ("Cliente" + "," * 200_000 + "\r\n" + "x\r\n" * 1000).encode()
    inicio = time.perf_counter()
    tabela = read_csv(arquivo)
    assert time.perf_counter() - inicio < 1
    assert len(tabela) == 1001 and tabela[0] == ["Cliente"]
