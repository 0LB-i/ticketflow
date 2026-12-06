"""Diagnósticos de rede da tela Ferramentas (modules/tools/network.py): o alvo, os comandos e a
execução com prazo. Sem rede: os comandos de verdade não rodam aqui."""

import asyncio
import ipaddress

import pytest

from chamados.modules.tools import network
from chamados.modules.tools.ipcalc import ToolError


@pytest.mark.parametrize(
    "alvo",
    ["127.0.0.1", "0.0.0.0", "255.255.255.255", "224.0.0.1", "::1", "fe80::1", "::ffff:10.0.0.1"],  # noqa: S104
)
def test_enderecos_que_nao_se_testam(alvo: str) -> None:
    with pytest.raises(ToolError, match="alvoProibido"):
        asyncio.run(network.resolve(alvo))


def test_alvo_ip_ou_nome() -> None:
    ip, texto = asyncio.run(network.resolve(" 100.64.10.1 "))
    assert ip == ipaddress.ip_address("100.64.10.1") and texto == "100.64.10.1"
    assert asyncio.run(network.resolve("[2804::1]"))[0].version == 6
    with pytest.raises(ToolError, match="versaoErrada"):
        asyncio.run(network.resolve("10.0.0.1", "6"))
    for ruim in ("-c 1 10.0.0.1", "a;b", "10.0.0.1 && ls", "$(id)"):
        with pytest.raises(ToolError, match="alvoInvalido"):
            asyncio.run(network.resolve(ruim))
    with pytest.raises(ToolError, match="naoResolveu"):
        asyncio.run(network.resolve("nao-existe.invalid"))
    with pytest.raises(ToolError, match="alvoProibido"):
        asyncio.run(network.resolve("localhost", "4"))


def test_comandos_com_limites() -> None:
    v4, v6 = ipaddress.ip_address("10.0.0.1"), ipaddress.ip_address("2804::1")
    assert network.ping(v4, "999", "70000", True).argv == [
        "ping",
        "-4",
        "-n",
        "-O",
        "-W",
        "2",
        "-c",
        "20",
        "-s",
        "8972",
        "-M",
        "do",
        "--",
        "10.0.0.1",
    ]
    assert network.ping(v6, "x").argv[-6:] == ["-c", "4", "-s", "56", "--", "2804::1"]
    t = network.traceroute(v4, "5", names=False, method="udp")
    assert t.argv == ["traceroute", "-4", "-w", "2", "-q", "3", "-m", "5", "-n", "--", "10.0.0.1"]
    assert "-I" in network.traceroute(v4).argv
    assert network.mtr(v6, "0").argv[network.mtr(v6, "0").argv.index("-c") + 1] == "1"
    assert network.ping(v4).title == "ping -4 -n -O -W 2 -c 4 -s 56 10.0.0.1"


def test_execucao_linha_a_linha_e_prazo() -> None:
    async def tudo(cmd: network.Command, seconds: float = 5) -> list[str]:
        return [line async for line in network.run(cmd, seconds)]

    assert asyncio.run(tudo(network.Command(["printf", "a\\nb\\n"], ""))) == ["a\n", "b\n"]
    with pytest.raises(TimeoutError):
        asyncio.run(tudo(network.Command(["sleep", "5"], ""), 0.2))


def test_uma_execucao_por_pessoa() -> None:
    async def cenario() -> None:
        async with network.slot(1):
            with pytest.raises(ToolError, match="jaRodando"):
                network.check_free(1)
            network.check_free(2)
        network.check_free(1)

    asyncio.run(cenario())


def test_nome_com_algum_endereco_proibido(monkeypatch: pytest.MonkeyPatch) -> None:
    """Um nome com um IP público e o ::1: recusado, mesmo que o primeiro sirva."""

    async def getaddrinfo(*args: object, **kwargs: object) -> list[tuple[object, ...]]:
        return [(0, 0, 0, "", ("1.2.3.4", 0)), (0, 0, 0, "", ("::1", 0, 0, 0))]

    loop = asyncio.new_event_loop()
    monkeypatch.setattr(loop, "getaddrinfo", getaddrinfo)
    with pytest.raises(ToolError, match="alvoProibido"):
        loop.run_until_complete(network.resolve("rebind.exemplo.com"))
    loop.close()


def test_numeros_so_com_algarismos() -> None:
    assert network.ping(ipaddress.ip_address("10.0.0.1"), "²").argv[7] == "4"
