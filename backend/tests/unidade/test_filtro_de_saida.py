"""O que o filtro de saída do WhatsApp (mcp_server/guard.py) reconhece como telefone, documento e
número de chamado, e o celular com e sem o nono dígito para achar o cliente da conversa
(clients/documents.py)."""

import pytest

from chamados.modules.clients.documents import phone_variants
from chamados.modules.mcp_server.guard import _numbers, _phone, _tickets


def test_o_celular_com_e_sem_o_nono_digito() -> None:
    assert phone_variants("11999990000") == {"11999990000", "1199990000"}
    assert phone_variants("1199990000") == {"1199990000", "11999990000"}
    assert phone_variants("1133334444") == {"1133334444"}  # fixo


@pytest.mark.parametrize(
    ("digitos", "telefone"),
    [
        ("11988887777", "11988887777"),
        ("5511988887777", "11988887777"),
        ("1133334444", "1133334444"),
        ("2188887777", "2188887777"),  # o celular antigo, sem o 9 (como o WhatsApp guarda)
        ("011988887777", "11988887777"),  # o 0 do DDD
        ("02111988887777", "11988887777"),  # o código da operadora
        ("02122026", None),  # uma data
        ("1203456789", None),  # 0 depois do DDD: não é telefone
    ],
)
def test_o_que_e_telefone(digitos: str, telefone: str | None) -> None:
    assert _phone(digitos) == telefone


@pytest.mark.parametrize(
    ("texto", "achados"),
    [
        ("Ligue (21) 98888-7777", ["(21) 98888-7777"]),
        # Colado ao número de um chamado, numa lista ou depois de uma data, sai sozinho
        ("Seu chamado #1234 (21) 98888-7777", ["(21) 98888-7777"]),
        ("11 98888-7777 / 11 97777-6666", ["11 98888-7777", "11 97777-6666"]),
        ("um\n11 98888-7777\noutro\n11 97777-6666", ["11 98888-7777", "11 97777-6666"]),
        ("02/12/2026 11 98888-7777", ["11 98888-7777"]),
        ("+55 11 98888-7777", ["+55 11 98888-7777"]),
        ("sem o DDD: 98888-7777", ["98888-7777"]),
        ("CPF 529.982.247-25 e CNPJ 11.222.333/0001-81", ["529.982.247-25", "11.222.333/0001-81"]),
        ("CNPJ 12.ABC.345/01DE-35", ["12.ABC.345/01DE-35"]),
        ("Protocolo 2026120214, retorno em 02/12/2026 às 14:00", []),
    ],
)
def test_telefones_e_documentos_no_texto(texto: str, achados: list[str]) -> None:
    assert [trecho for trecho, _ in _numbers(texto)] == achados


@pytest.mark.parametrize(
    ("texto", "numeros"),
    [
        ("o #1234 saiu", [1234]),
        ("chamado 1234", [1234]),
        ("Chamado nº 1234", [1234]),
        ("chamado n.º 1234", [1234]),
        ("chamado: 1234", [1234]),
        ("chamado número 1234", [1234]),
        ("seu chamado (1234)", [1234]),
        ("ticket #1234", [1234]),
        ("veja em https://suporte.exemplo/chamados/1234", [1234]),
        ("os chamados 1234, 1235 e 1236", [1234, 1235, 1236]),
        ("Rua das Flores, 1234", []),
    ],
)
def test_o_numero_do_chamado(texto: str, numeros: list[int]) -> None:
    assert list(_tickets(texto)) == numeros
