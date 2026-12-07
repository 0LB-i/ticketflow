"""Calculadoras de endereçamento IP da tela Ferramentas (modules/tools/ipcalc.py)."""

import ipaddress

import pytest

from chamados.modules.tools import ipcalc
from chamados.modules.tools.ipcalc import ToolError


def test_ipv4_com_mascara_em_varios_formatos() -> None:
    for texto in ("192.168.10.37/26", "192.168.10.37 255.255.255.192", " 192.168.10.37 / 26 "):
        r = ipcalc.ipv4(texto)
        assert str(r.network) == "192.168.10.0/26"
        assert (str(r.first), str(r.last), str(r.broadcast)) == (
            "192.168.10.1",
            "192.168.10.62",
            "192.168.10.63",
        )
        assert (r.hosts, r.total, str(r.wildcard)) == (62, 64, "0.0.0.63")
        assert r.kind.key == "privado" and r.ptr == "37.10.168.192.in-addr.arpa"
    assert ipcalc.ipv4("10.0.0.1").network.prefixlen == 32
    r = ipcalc.ipv4("10.0.0.0/31")
    assert (r.hosts, r.broadcast, r.note) == (2, None, "p31")
    assert ipcalc.ipv4("1.2.3.4/24").binary_mask == "11111111.11111111.11111111.00000000"
    with pytest.raises(ToolError) as e:
        ipcalc.ipv4("2804::1/64")
    assert e.value.key == "versaoErrada"
    with pytest.raises(ToolError, match="redeInvalida"):
        ipcalc.ipv4("300.1.1.1/24")


def test_ipv6_blocos_e_mac_do_eui64() -> None:
    r = ipcalc.ipv6("2804:abcd:1234::1/56")
    assert str(r.network) == "2804:abcd:1234::/56"
    assert r.exploded == "2804:abcd:1234:0000:0000:0000:0000:0001"
    assert r.blocks == [(60, 16), (64, 256)]
    assert r.kind.public and r.mac is None
    # SLAAC com EUI-64: o MAC volta com o bit U/L desfeito.
    assert ipcalc.ipv6("fe80::0211:22ff:fe33:4455").mac == "00:11:22:33:44:55"
    assert str(ipcalc.ipv6("::ffff:10.0.0.1").ipv4) == "10.0.0.1"


@pytest.mark.parametrize(
    ("ip", "tipo"),
    [
        ("100.64.1.1", "cgnat"),
        ("172.31.255.1", "privado"),
        ("172.32.0.1", "publico"),
        ("169.254.0.9", "linkLocal"),
        ("203.0.113.5", "documentacao"),
        ("239.1.1.1", "multicast"),
        ("2001:db8::1", "documentacao"),
        ("fd00::1", "ula"),
        ("fe80::1", "linkLocal"),
        ("2804::1", "publico"),
    ],
)
def test_tipo_do_ip(ip: str, tipo: str) -> None:
    assert ipcalc.classify(ipaddress.ip_address(ip)).key == tipo


def test_tipo_de_uma_lista_marca_os_invalidos() -> None:
    itens = ipcalc.classify_many("10.0.0.1, x\n2804::1")
    assert [(i.text, i.kind.key if i.kind else None) for i in itens] == [
        ("10.0.0.1", "privado"),
        ("x", None),
        ("2804::1", "publico"),
    ]


def test_mascara_em_qualquer_formato() -> None:
    for texto in ("27", "/27", "255.255.255.224", "0.0.0.31"):
        assert ipcalc.parse_mask(texto) == 27
    with pytest.raises(ToolError):
        ipcalc.parse_mask("255.0.255.0")
    tabela = ipcalc.mask_table()
    assert len(tabela) == 33 and [r.prefix for r in (tabela[0], tabela[-1])] == [32, 0]
    assert (tabela[0].hosts, tabela[1].hosts, tabela[2].hosts) == (1, 2, 2)


def test_divisao_em_partes_iguais_e_por_hosts() -> None:
    r = ipcalc.split("10.20.0.0/22", "/24")
    assert r.count == 4 and [str(s.network) for s in r.subnets][-1] == "10.20.3.0/24"
    assert ipcalc.split("2804::/32", "64").count == 2**32  # mostra só as primeiras
    assert len(ipcalc.split("2804::/32", "64").subnets) == ipcalc.MAX_LIST
    with pytest.raises(ToolError, match="prefixoMenor"):
        ipcalc.split("10.0.0.0/24", "22")

    r = ipcalc.vlsm("192.168.0.0/24", "20, 100, 2")
    assert [(s.label, str(s.network)) for s in r.subnets] == [
        ("100", "192.168.0.0/25"),
        ("20", "192.168.0.128/27"),
        ("2", "192.168.0.160/30"),
    ]
    assert [str(n) for n in r.free] == [
        "192.168.0.164/30",
        "192.168.0.168/29",
        "192.168.0.176/28",
        "192.168.0.192/26",
    ]
    with pytest.raises(ToolError, match="naoCabe"):
        ipcalc.vlsm("192.168.0.0/26", "60, 10")


def test_ip_no_bloco_e_sumarizacao() -> None:
    r = ipcalc.contains("177.10.0.0/24\n177.10.1.0/24\nlixo\n2804::/32", "177.10.1.77\n10.0.0.1\nx")
    assert r.invalid == ["lixo"]
    assert [(m.text, [str(b) for b in m.blocks]) for m in r.members] == [
        ("177.10.1.77", ["177.10.1.0/24"]),
        ("10.0.0.1", []),
        ("x", []),
    ]
    assert [str(n) for n in r.summary] == ["177.10.0.0/23", "2804::/32"]


def test_delegacao_ipv6() -> None:
    r = ipcalc.delegation("2804:abcd::/32", "56", "1", "3", "2804:abcd:0:1f00::1")
    assert r.count == 2**24
    assert [(n, str(b)) for n, b in r.rows] == [
        (1, "2804:abcd::/56"),
        (2, "2804:abcd:0:100::/56"),
        (3, "2804:abcd:0:200::/56"),
    ]
    assert r.found is not None and (r.found[0], str(r.found[1])) == (32, "2804:abcd:0:1f00::/56")
    assert ipcalc.delegation("2804:abcd::/32", "56", find="2001:db8::1").outside


def test_expandir_faixas() -> None:
    r = ipcalc.expand("10.0.0.0/30\n192.168.0.10-12")
    assert [str(ip) for ip in r.addresses] == [
        "10.0.0.1",
        "10.0.0.2",
        "192.168.0.10",
        "192.168.0.11",
        "192.168.0.12",
    ]
    assert len(ipcalc.expand("10.0.0.0/30", hosts_only=False).addresses) == 4
    r = ipcalc.expand("10.0.0.0/8")
    assert r.truncated and len(r.addresses) == ipcalc.MAX_EXPAND
    with pytest.raises(ToolError, match="faixaInvalida"):
        ipcalc.expand("10.0.0.9-10.0.0.1")


def test_algarismos_estranhos_nao_quebram() -> None:
    assert ipcalc.digits("²") is None and ipcalc.digits("0" * 5000) is None
    assert ipcalc.digits(" 26 ") == 26
    with pytest.raises(ToolError, match="mascaraInvalida"):
        ipcalc.parse_mask("²")
    with pytest.raises(ToolError, match="prefixoInvalido"):
        ipcalc.split("10.0.0.0/8", "²")
    assert ipcalc.delegation("2804::/32", "56", "²", "0").rows[0][0] == 1


def test_nome_do_reverso() -> None:
    """O nome do reverso de cada IP, partido na zona do prefixo escolhido (o que vai no registro
    PTR); de um bloco, a zona, ou as zonas que o cobrem; menor que a menor zona, a que o contém."""
    r = ipcalc.reverse_names("177.10.20.30\n2804:abc:1234::1; xx", "16", "48")
    assert [(x.name, x.zone, x.label) for x in r] == [
        ("30.20.10.177.in-addr.arpa.", "10.177.in-addr.arpa.", "30.20"),
        (
            "1." + "0." * 19 + "4.3.2.1.c.b.a.0.4.0.8.2.ip6.arpa.",
            "4.3.2.1.c.b.a.0.4.0.8.2.ip6.arpa.",
            "1" + ".0" * 19,
        ),
        (None, "", ""),
    ]
    assert ipcalc.reverse_names("177.10.20.30")[0].label == "30"  # padrão: /24 e /48

    def zonas(bloco: str) -> list[tuple[str | None, bool]]:
        return [(x.name, x.classless) for x in ipcalc.reverse_names(bloco)]

    assert zonas("177.10.20.0/24") == [("20.10.177.in-addr.arpa.", False)]
    assert zonas("177.10.20.64/26") == [("20.10.177.in-addr.arpa.", True)]
    assert zonas("10.0.0.0/23") == [
        ("0.0.10.in-addr.arpa.", False),
        ("1.0.10.in-addr.arpa.", False),
    ]
    assert zonas("2804:abc::/32") == [("c.b.a.0.4.0.8.2.ip6.arpa.", False)]
    assert [z for z, _ in zonas("2804:abc::/31")] == [
        "c.b.a.0.4.0.8.2.ip6.arpa.",
        "d.b.a.0.4.0.8.2.ip6.arpa.",
    ]
    for zona4, zona6 in (("20", ""), ("", "50"), ("x", "")):
        with pytest.raises(ToolError, match="prefixoZona"):
            ipcalc.reverse_names("10.0.0.1", zona4, zona6)
