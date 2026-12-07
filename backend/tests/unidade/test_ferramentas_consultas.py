"""Consultas DNS, listas negras, portas e HTTP da tela Ferramentas (modules/tools/lookup.py e
probes.py). Sem rede: o DNS é trocado por respostas prontas, e as portas e o HTTP usam um servidor
local (o 127.0.0.1, que a tela recusa, liberado aqui)."""

import asyncio
import ipaddress
from collections.abc import Awaitable, Callable

import dns.message
import pytest

from chamados.modules.tools import lookup, probes
from chamados.modules.tools.ipcalc import ToolError
from chamados.modules.tools.lookup import Answer


def test_nome_ou_reverso() -> None:
    assert lookup.query_name("exemplo.com.br.", "MX") == ("exemplo.com.br", "MX")
    assert lookup.query_name("exemplo.com.br", "XYZ") == ("exemplo.com.br", "A")
    assert lookup.query_name("8.8.4.4", "A") == ("4.4.8.8.in-addr.arpa.", "PTR")
    with pytest.raises(ToolError, match="alvoInvalido"):
        lookup.query_name("a b", "A")
    with pytest.raises(ToolError, match="ipInvalido"):
        lookup.parse_resolver("dns.google")


def _dns(respostas: dict[tuple[str, str], Answer]) -> Callable[..., Awaitable[Answer]]:
    async def query(name: str, rtype: str, server: str = "") -> Answer:
        pronta = respostas.get((name, server)) or respostas.get((name, "*"))
        return (
            Answer(server, pronta.status, pronta.records, 60)
            if pronta
            else Answer(server, "nxdomain")
        )

    return query


def test_reverso_de_ips_e_blocos(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cada endereço de um bloco e cada IP, sem repetir; o PTR e a ida e volta (o nome volta para
    o mesmo IP); a zona do reverso de cada bloco. Mais de 256 endereços, recusa."""
    respostas = {
        ("1.20.10.177.in-addr.arpa.", "*"): Answer("", "ok", ["cliente-1.provedor.net.br."]),
        ("cliente-1.provedor.net.br", "*"): Answer("", "ok", ["177.10.20.1"]),
        ("2.20.10.177.in-addr.arpa.", "*"): Answer("", "ok", ["mail.exemplo.com.br."]),
        ("mail.exemplo.com.br", "*"): Answer("", "ok", ["200.1.1.1"]),
        ("3.20.10.177.in-addr.arpa.", "*"): Answer("", "tempo"),
    }
    v6 = ipaddress.ip_address("2804:abc::1").reverse_pointer + "."
    respostas[(v6, "*")] = Answer("", "ok", ["v6.provedor.net.br."])
    respostas[("v6.provedor.net.br", "*")] = Answer("", "ok", ["2804:abc::1"])
    monkeypatch.setattr(lookup, "query", _dns(respostas))

    r = asyncio.run(lookup.reverse("177.10.20.0/30\n177.10.20.1; 2804:abc::1", "1.1.1.1"))
    assert r.resolver == "1.1.1.1"
    assert [(z.block, z.zone, z.classless) for z in r.zones] == [
        ("177.10.20.0/30", "20.10.177.in-addr.arpa", True)
    ]
    assert [(i.ip, i.status, i.ptrs, i.confirmed) for i in r.items] == [
        ("177.10.20.0", "sem", [], None),
        ("177.10.20.1", "ok", ["cliente-1.provedor.net.br"], True),
        ("177.10.20.2", "ok", ["mail.exemplo.com.br"], False),
        ("177.10.20.3", "tempo", [], None),
        ("2804:abc::1", "ok", ["v6.provedor.net.br"], True),
    ]
    assert r.items[0].name == "0.20.10.177.in-addr.arpa."
    zona = asyncio.run(lookup.reverse("2804:abc::/120")).zones[0]
    assert zona.zone == "0.0." * 11 + "c.b.a.0.4.0.8.2.ip6.arpa" and not zona.classless
    assert len(asyncio.run(lookup.reverse("177.10.20.7/24")).items) == 256
    for texto in ("2804:abc::/64", "177.10.20.0/24, 177.10.21.0/24"):
        with pytest.raises(ToolError, match="muitosEnderecos"):
            asyncio.run(lookup.reverse(texto))
    with pytest.raises(ToolError, match="ipInvalido"):
        asyncio.run(lookup.reverse("exemplo.com.br"))
    with pytest.raises(ToolError, match="vazio"):
        asyncio.run(lookup.reverse(" , "))


def test_compara_e_marca_quem_responde_diferente(monkeypatch: pytest.MonkeyPatch) -> None:
    certo = Answer("", "ok", ["200.160.2.3"])
    monkeypatch.setattr(
        lookup,
        "query",
        _dns(
            {
                ("registro.br", "*"): certo,
                ("registro.br", "10.0.0.53"): Answer("", "ok", ["1.2.3.4"]),
            }
        ),
    )
    r = asyncio.run(lookup.compare("registro.br", "A", "10.0.0.53, 10.0.0.53"))
    assert [a.resolver for a in r.answers] == ["", "10.0.0.53", *lookup.PUBLIC]
    assert [a.resolver for a in r.answers if a.differs] == ["10.0.0.53"]


def test_listas_negras(monkeypatch: pytest.MonkeyPatch) -> None:
    listado, teste = Answer("", "ok", ["127.0.0.2"]), Answer("", "ok", ["127.0.0.2"])
    recusou = Answer("", "ok", ["127.255.255.254"])
    respostas = {(f"2.0.0.127.{zona}", "*"): teste for zona, _, _ in lookup.DNSBL}
    respostas[("30.20.10.177.bl.spamcop.net", "*")] = listado
    respostas[("30.20.10.177.zen.spamhaus.org", "*")] = recusou
    # Esta lista não respondeu nem o endereço de teste: "fora" não seria verdade.
    del respostas[("2.0.0.127.psbl.surriel.com", "*")]
    monkeypatch.setattr(lookup, "query", _dns(respostas))
    r = asyncio.run(lookup.blacklists("177.10.20.30"))
    assert not r.domain and [c.target for c in r.checked] == ["177.10.20.30"]
    situacao = {x.zone: x.status for x in r.checked[0].listings}
    assert situacao["bl.spamcop.net"] == "listado"
    assert situacao["zen.spamhaus.org"] == "recusado"
    assert situacao["psbl.surriel.com"] == "recusado"
    assert situacao["b.barracudacentral.org"] == "limpo"
    with pytest.raises(ToolError, match="soIpv4"):
        asyncio.run(lookup.blacklists("2804::1"))


def test_listas_negras_de_um_dominio(monkeypatch: pytest.MonkeyPatch) -> None:
    ok = Answer("", "ok", ["127.0.0.2"])
    respostas = {(f"2.0.0.127.{zona}", "*"): ok for zona, _, _ in lookup.DNSBL}
    respostas |= {(f"{teste}.{zona}", "*"): ok for zona, _, _, teste in lookup.DOMAIN_BL}
    respostas |= {
        ("exemplo.com.br", "*"): Answer(
            "", "ok", ["20 mx2.exemplo.com.br.", "10 MX1.exemplo.com.br."]
        ),
        ("mx1.exemplo.com.br", "*"): Answer("", "ok", ["177.10.20.30"]),
        ("exemplo.com.br.dbl.spamhaus.org", "*"): Answer("", "ok", ["127.0.1.2"]),
        # A URIBL bloqueando o resolvedor: 127.0.0.1 não é listagem.
        ("exemplo.com.br.multi.uribl.com", "*"): Answer("", "ok", ["127.0.0.1"]),
        ("30.20.10.177.bl.spamcop.net", "*"): Answer("", "ok", ["127.0.0.2"]),
    }
    monkeypatch.setattr(lookup, "query", _dns(respostas))
    r = asyncio.run(lookup.blacklists("Fulano@Exemplo.com.br"))
    assert r.domain and r.query == "exemplo.com.br" and not r.implicit
    assert [(c.target, c.hosts) for c in r.checked] == [
        ("exemplo.com.br", []),
        ("177.10.20.30", ["mx1.exemplo.com.br"]),
    ]
    assert r.no_ipv4 == ["mx2.exemplo.com.br"]  # sem IPv4, não conferido
    dominio = {x.zone: x.status for x in r.checked[0].listings}
    assert dominio == {
        "dbl.spamhaus.org": "listado",
        "multi.surbl.org": "limpo",
        "multi.uribl.com": "recusado",
    }
    assert {x.zone: x.status for x in r.checked[1].listings}["bl.spamcop.net"] == "listado"

    # Sem MX, o e-mail vai para o próprio domínio (registro A): são os IPs dele.
    respostas[("exemplo.com.br", "*")] = Answer("", "vazio")
    respostas[("exemplo.com.br", "A")] = Answer("", "ok", ["177.10.20.31"])

    async def por_tipo(name: str, rtype: str, server: str = "") -> Answer:
        pronta = respostas.get((name, rtype)) or respostas.get((name, "*"))
        return pronta or Answer(server, "nxdomain")

    monkeypatch.setattr(lookup, "query", por_tipo)
    r = asyncio.run(lookup.blacklists("exemplo.com.br"))
    assert r.implicit and [c.target for c in r.checked] == ["exemplo.com.br", "177.10.20.31"]
    for texto, erro in [("a b", "dominioInvalido"), ("localhost", "dominioInvalido")]:
        with pytest.raises(ToolError, match=erro):
            asyncio.run(lookup.blacklists(texto))
    respostas[("exemplo.com.br", "*")] = Answer("", "nxdomain")
    with pytest.raises(ToolError, match="naoResolveu"):
        asyncio.run(lookup.blacklists("exemplo.com.br"))


def test_portas_e_http(monkeypatch: pytest.MonkeyPatch) -> None:
    async def local(target: str) -> tuple[ipaddress.IPv4Address, str]:
        return ipaddress.IPv4Address("127.0.0.1"), target

    monkeypatch.setattr(probes, "resolve", local)
    assert probes.parse_ports("22 80,80;443") == [22, 80, 443]
    with pytest.raises(ToolError, match="portaInvalida"):
        probes.parse_ports("70000")
    with pytest.raises(ToolError, match="muitasPortas"):
        probes.parse_ports(",".join(str(p) for p in range(1, 12)))

    async def responder(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            pedido = (await reader.readuntil(b"\r\n\r\n")).decode()
        except asyncio.IncompleteReadError:  # o teste de porta só conecta e sai
            writer.close()
            return
        if pedido.startswith("GET /velho"):
            writer.write(b"HTTP/1.1 301 Moved\r\nLocation: /novo\r\nContent-Length: 0\r\n\r\n")
        else:
            writer.write(b"HTTP/1.1 200 OK\r\nServer: teste\r\nContent-Length: 2\r\n\r\nok")
        await writer.drain()
        writer.close()

    async def cenario() -> None:
        servidor = await asyncio.start_server(responder, "127.0.0.1", 0)
        porta = servidor.sockets[0].getsockname()[1]
        async with servidor:
            _, _, portas = await probes.ports("x", f"{porta}, 1")
            assert [(p.port, p.protocol, p.status) for p in portas] == [
                (porta, "tcp", "aberta"),
                (1, "tcp", "fechada"),
            ]
            r = await probes.http(f"http://127.0.0.1:{porta}/velho")
            assert [(h.status, h.location) for h in r.hops] == [(301, "/novo"), (200, "")]
            assert r.server == "teste" and not r.error and r.certificate is None

    asyncio.run(cenario())

    # UDP: o serviço que responde, a porta fechada (o ICMP de inalcançável) e a calada.
    class Eco(asyncio.DatagramProtocol):
        def connection_made(self, transport: asyncio.BaseTransport) -> None:
            self.transport = transport

        def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
            assert isinstance(self.transport, asyncio.DatagramTransport)
            self.transport.sendto(data, addr)

    class Mudo(asyncio.DatagramProtocol):
        pass

    async def udp() -> list[tuple[int, str]]:
        loop = asyncio.get_running_loop()
        eco, _ = await loop.create_datagram_endpoint(Eco, local_addr=("127.0.0.1", 0))
        mudo, _ = await loop.create_datagram_endpoint(Mudo, local_addr=("127.0.0.1", 0))
        aberta = eco.get_extra_info("sockname")[1]
        calada = mudo.get_extra_info("sockname")[1]
        monkeypatch.setattr(probes, "PORT_TIMEOUT", 1.2)
        try:
            _, _, portas = await probes.ports("x", f"{aberta}, 9, {calada}", "udp")
        finally:
            eco.close()
            mudo.close()
        return [(p.port, p.status) for p in portas]

    portas_udp = asyncio.run(udp())
    assert portas_udp[0][1] == "aberta" and portas_udp[1] == (9, "fechada")
    assert portas_udp[2][1] == "abertaOuFiltrada"
    with pytest.raises(ToolError, match="urlInvalida"):
        probes.normalize_url("ftp://x")


def test_protocolos_de_servico(monkeypatch: pytest.MonkeyPatch) -> None:
    async def local(target: str) -> tuple[ipaddress.IPv4Address, str]:
        return ipaddress.IPv4Address("127.0.0.1"), target

    monkeypatch.setattr(probes, "resolve", local)
    # Vazio: a porta padrão do serviço; no TCP puro, precisa digitar.
    assert probes.parse_ports("", 22) == [22]
    with pytest.raises(ToolError, match="vazio"):
        probes.parse_ports("", None)

    def servidor(saudacao: bytes) -> Callable[..., Awaitable[None]]:
        async def atende(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            if saudacao:
                writer.write(saudacao)
            else:  # HTTP: responde ao HEAD
                await reader.readuntil(b"\r\n\r\n")
                writer.write(b"HTTP/1.1 200 OK\r\nServer: x\r\n\r\n")
            await writer.drain()
            writer.close()

        return atende

    async def cenario() -> list[tuple[str, str, str]]:
        out = []
        for protocolo, saudacao in [
            ("ssh", b"SSH-2.0-OpenSSH_9.6\r\n"),
            ("ftp", b"SSH-2.0-OpenSSH_9.6\r\n"),  # outro serviço na porta
            ("http", b""),
            ("smtp", b"220 mail.x ESMTP\r\n"),
        ]:
            srv = await asyncio.start_server(servidor(saudacao), "127.0.0.1", 0)
            porta = srv.sockets[0].getsockname()[1]
            async with srv:
                _, _, (r,) = await probes.ports("x", str(porta), protocolo)
            out.append((r.protocol, r.status, r.detail))
        return out

    assert asyncio.run(cenario()) == [
        ("ssh", "aberta", "SSH-2.0-OpenSSH_9.6"),
        ("ftp", "outroServico", "SSH-2.0-OpenSSH_9.6"),
        ("http", "aberta", "HTTP/1.1 200 OK"),
        ("smtp", "aberta", "220 mail.x ESMTP"),
    ]


def test_respostas_udp_dos_servicos() -> None:
    resposta = dns.message.make_response(dns.message.make_query(".", "NS"))
    assert probes._decode("dns", resposta.to_wire()) == (True, "NOERROR")
    assert probes._decode("dns", b"lixo")[0] is False
    ntp = bytes([0x1C, 2]) + bytes(46)
    assert probes._decode("ntp", ntp) == (True, "stratum 2")
    descricao = b"RouterOS RB750"
    snmp = (
        b"\x30\x30\x02\x01\x01\x04\x06public\xa2\x23"
        + bytes.fromhex("020400000001020100020100301530130608")
        + probes.SYSDESCR
        + bytes([0x04, len(descricao)])
        + descricao
    )
    assert probes._decode("snmp", snmp) == (True, "RouterOS RB750")


def test_rbl_sem_resposta_do_ip_nao_vira_fora(monkeypatch: pytest.MonkeyPatch) -> None:
    respostas = {
        (f"2.0.0.127.{zona}", "*"): Answer("", "ok", ["127.0.0.2"]) for zona, _, _ in lookup.DNSBL
    }

    async def query(name: str, rtype: str, server: str = "") -> Answer:
        if name.startswith("30.20.10.177."):
            return Answer(server, "tempo")
        return respostas.get((name, "*")) or Answer(server, "nxdomain")

    monkeypatch.setattr(lookup, "query", query)
    r = asyncio.run(lookup.blacklists("177.10.20.30"))
    assert {x.status for x in r.checked[0].listings} == {"falha"}


def test_udp_inalcancavel_e_sem_resposta() -> None:
    async def cenario() -> tuple[str, str]:
        fechada, inalcancavel = probes._Udp(), probes._Udp()
        fechada.error_received(ConnectionRefusedError())
        inalcancavel.error_received(OSError(113, "No route to host"))
        return fechada.status.result()[0], inalcancavel.status.result()[0]

    assert asyncio.run(cenario()) == ("fechada", "semResposta")


def test_texto_do_telnet_e_snmp_longo() -> None:
    assert probes._printable(b"\xff\xfb\x01\xff\xfd\x18Login: ") == "Login:"
    descricao = ("Cisco IOS Software " * 10).strip().encode()
    snmp = b"\x30\x81\xc0" + probes.SYSDESCR + b"\x04\x81" + bytes([len(descricao)]) + descricao
    assert probes._decode("snmp", snmp) == (True, descricao.decode())


def test_redirecionamento_proibido_guarda_os_saltos(monkeypatch: pytest.MonkeyPatch) -> None:
    chamadas: list[str] = []

    async def resolve(target: str) -> tuple[ipaddress.IPv4Address, str]:
        chamadas.append(target)
        if target == "interno":
            raise ToolError("alvoProibido", valor="10.0.0.1")
        return ipaddress.IPv4Address("127.0.0.1"), target

    monkeypatch.setattr(probes, "resolve", resolve)

    async def responder(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(
            b"HTTP/1.1 302 Found\r\nLocation: http://interno/\r\nContent-Length: 0\r\n\r\n"
        )
        await writer.drain()
        writer.close()

    async def cenario() -> probes.HttpCheck:
        srv = await asyncio.start_server(responder, "127.0.0.1", 0)
        porta = srv.sockets[0].getsockname()[1]
        async with srv:
            return await probes.http(f"http://site.exemplo:{porta}/")

    r = asyncio.run(cenario())
    assert [h.status for h in r.hops] == [302]
    assert r.error == "redirecionamentoBloqueado" and r.detail == "http://interno/"
    assert chamadas == ["site.exemplo", "interno"]


def test_alvo_com_a_porta(monkeypatch: pytest.MonkeyPatch) -> None:
    assert probes.split_target(" 177.10.20.30:8291 ") == ("177.10.20.30", "8291")
    assert probes.split_target("cpe.cliente:22") == ("cpe.cliente", "22")
    assert probes.split_target("[2804::1]:443") == ("2804::1", "443")
    assert probes.split_target("2804::1") == ("2804::1", "")

    async def local(target: str) -> tuple[ipaddress.IPv4Address, str]:
        assert target == "cpe.cliente"
        return ipaddress.IPv4Address("127.0.0.1"), target

    monkeypatch.setattr(probes, "resolve", local)
    monkeypatch.setattr(probes, "PORT_TIMEOUT", 0.5)
    _, _, portas = asyncio.run(probes.ports("cpe.cliente:1", "1, 2"))
    assert [p.port for p in portas] == [1, 2]
