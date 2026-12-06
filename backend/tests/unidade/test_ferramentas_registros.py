"""WHOIS pelo RDAP e roteamento pelo RIPEstat (modules/tools/registry.py), com as respostas
trocadas por um transporte de mentira: sem rede."""

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest

from chamados.modules.tools import registry
from chamados.modules.tools.ipcalc import ToolError

RDAP_IP = {
    "objectClassName": "ip network",
    "handle": "177.10.0.0/16",
    "name": "PROVEDOR-X",
    "startAddress": "177.10.0.0",
    "endAddress": "177.10.255.255",
    "cidr0_cidrs": [{"v4prefix": "177.10.0.0", "length": 16}],
    "country": "BR",
    "events": [{"eventAction": "registration", "eventDate": "2013-12-02T10:21:55Z"}],
    "entities": [
        {
            "roles": ["registrant"],
            "vcardArray": ["vcard", [["fn", {}, "text", "Provedor X Ltda"]]],
            "entities": [
                {
                    "roles": ["abuse"],
                    "vcardArray": [
                        "vcard",
                        [
                            ["fn", {}, "text", "Abuso"],
                            ["email", {}, "text", "abuse@x.com.br"],
                            ["tel", {}, "uri", "tel:+55-11-5555-0000"],
                        ],
                    ],
                }
            ],
        }
    ],
}


def _transporte(rotas: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> list[str]:
    pedidos: list[str] = []

    def responde(request: httpx2.Request) -> httpx2.Response:
        pedidos.append(str(request.url))
        for trecho, corpo in rotas.items():
            if trecho in str(request.url):
                return httpx2.Response(200, json=corpo)
        return httpx2.Response(404)

    monkeypatch.setattr(
        registry, "_client", lambda: httpx2.AsyncClient(transport=httpx2.MockTransport(responde))
    )
    return pedidos


def test_o_que_se_consulta() -> None:
    assert registry.parse_resource("AS263432") == ("asn", "263432")
    assert registry.parse_resource("as 15169") == ("asn", "15169")
    assert registry.parse_resource("177.10.20.7/24") == ("ip", "177.10.20.0/24")
    assert registry.parse_resource("2804::1") == ("ip", "2804::1")
    assert registry.parse_resource("Exemplo.com.BR.") == ("domain", "exemplo.com.br")
    for ruim in ("", "abc", "AS0", "x y.com"):
        with pytest.raises(ToolError):
            registry.parse_resource(ruim)


def test_whois_com_o_contato_de_abuso(monkeypatch: pytest.MonkeyPatch) -> None:
    pedidos = _transporte({"/ip/177.10.20.30": RDAP_IP}, monkeypatch)
    r = asyncio.run(registry.whois("177.10.20.30"))
    assert pedidos[0] == "https://rdap.org/ip/177.10.20.30"
    assert r.name == "PROVEDOR-X"
    assert ("blocos", "177.10.0.0/16") in r.facts and ("pais", "BR") in r.facts
    assert [(c.roles, c.name, c.emails, c.phones) for c in r.contacts] == [
        (["registrant"], "Provedor X Ltda", [], []),
        (["abuse"], "Abuso", ["abuse@x.com.br"], ["+55-11-5555-0000"]),
    ]
    assert r.events == [("registration", datetime(2013, 12, 2, 10, 21, 55, tzinfo=UTC))]
    assert json.loads(r.raw)["name"] == "PROVEDOR-X"
    with pytest.raises(ToolError, match="naoEncontrado"):
        asyncio.run(registry.whois("exemplo.com.br"))


def test_bgp_de_um_ip_e_de_um_asn(monkeypatch: pytest.MonkeyPatch) -> None:
    def stat(dados: dict[str, Any]) -> dict[str, Any]:
        return {"data": dados}

    _transporte(
        {
            "network-info": stat({"asns": ["263432"], "prefix": "177.10.20.0/24"}),
            "routing-status": stat(
                {
                    "visibility": {"v4": {"ris_peers_seeing": 290, "total_ris_peers": 300}},
                    "first_seen": {"time": "2014-01-01T00:00:00"},
                    "less_specifics": [{"prefix": "177.10.0.0/16", "origin": 263432}],
                }
            ),
            "rpki-validation": stat({"status": "valid"}),
            "as-overview": stat({"holder": "PROVEDOR X", "announced": True}),
            "announced-prefixes": stat(
                {"prefixes": [{"prefix": "2804:11b0::/32"}, {"prefix": "177.10.0.0/16"}]}
            ),
            "asn-neighbours": stat(
                {
                    "neighbours": [
                        {"asn": 6939, "type": "left", "power": 10},
                        {"asn": 16735, "type": "left", "power": 99},
                        {"asn": 64512, "type": "right", "power": 500},
                    ]
                }
            ),
        },
        monkeypatch,
    )
    r = asyncio.run(registry.bgp("177.10.20.30"))
    assert r.prefix == "177.10.20.0/24" and (r.seeing, r.peers) == (290, 300)
    assert [(o.asn, o.holder, o.rpki) for o in r.origins] == [("263432", "PROVEDOR X", "valid")]
    assert r.less_specific == ["177.10.0.0/16 (AS263432)"]
    r = asyncio.run(registry.bgp("AS263432"))
    assert r.holder == "PROVEDOR X" and r.prefix_count == 2
    assert r.prefixes == ["177.10.0.0/16", "2804:11b0::/32"]  # o IPv4 primeiro
    assert r.upstreams == ["AS16735", "AS6939"]
    with pytest.raises(ToolError, match="bgpSemDominio"):
        asyncio.run(registry.bgp("exemplo.com.br"))


def test_whois_traz_o_asn_e_todos_os_blocos_dele(monkeypatch: pytest.MonkeyPatch) -> None:
    def stat(dados: dict[str, Any]) -> dict[str, Any]:
        return {"data": dados}

    anunciados = stat(
        {
            "prefixes": [
                {"prefix": "2804:11b0:300::/40"},
                {"prefix": "177.10.1.0/24"},
                {"prefix": "177.10.0.0/23"},
                {"prefix": "2804:11b0::/32"},
                {"prefix": "45.177.32.0/22"},
            ]
        }
    )
    _transporte(
        {
            # O Registro.br põe o ASN no bloco (nicbr_autnum): nem precisa do BGP.
            "/ip/177.10.20.30": {**RDAP_IP, "nicbr_autnum": 263432},
            "/autnum/263432": {"objectClassName": "autnum", "startAutnum": 263432},
            "as-overview": stat({"holder": "PROVEDOR X"}),
            "announced-prefixes": anunciados,
        },
        monkeypatch,
    )
    r = asyncio.run(registry.whois("177.10.20.30"))
    assert r.asns == [("263432", "PROVEDOR X")]
    assert r.blocks is not None and r.blocks.asn == "263432"
    assert r.blocks.v4 == ["45.177.32.0/22", "177.10.0.0/23", "177.10.1.0/24"]
    assert r.blocks.v6 == ["2804:11b0::/32", "2804:11b0:300::/40"]
    assert r.blocks.summary_v4 == ["45.177.32.0/22", "177.10.0.0/23"]
    assert r.blocks.summary_v6 == ["2804:11b0::/32"]
    r = asyncio.run(registry.whois("AS263432"))
    assert r.blocks is not None and len(r.blocks.v4) == 3


def test_whois_sem_asn_no_registro_usa_o_bgp(monkeypatch: pytest.MonkeyPatch) -> None:
    _transporte(
        {
            "/ip/177.10.20.30": RDAP_IP,
            "network-info": {"data": {"asns": ["64500"], "prefix": "177.10.20.0/24"}},
        },
        monkeypatch,
    )
    r = asyncio.run(registry.whois("177.10.20.30"))
    # O dono e os blocos não vieram (o RIPEstat não respondeu): o ASN aparece mesmo assim.
    assert r.asns == [("64500", "")] and r.blocks is None
