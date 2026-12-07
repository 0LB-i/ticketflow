"""Calculadoras de endereçamento IP da tela Ferramentas, só com o `ipaddress` da biblioteca padrão.
Sem banco e sem rede: cada função lê o texto digitado e devolve o resultado, ou `ToolError` com a
chave da mensagem (`ferramentas.erros.<chave>`)."""

import ipaddress
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, cast

type IP = ipaddress.IPv4Address | ipaddress.IPv6Address
type Network = ipaddress.IPv4Network | ipaddress.IPv6Network
type Interface = ipaddress.IPv4Interface | ipaddress.IPv6Interface

MAX_LIST = 512  # linhas de sub-redes e delegações mostradas
MAX_EXPAND = 4096  # endereços de uma expansão
MAX_LINES = 200  # linhas lidas de uma lista


def digits(text: str, size: int = 9) -> int | None:
    """O número de um texto só com algarismos (0 a 9, até `size` deles); senão, None. O
    `str.isdigit` aceita "²" e outros que o `int` recusa."""
    text = text.strip()
    if 0 < len(text) <= size and text.isascii() and text.isdigit():
        return int(text)
    return None


class ToolError(Exception):
    """Entrada que a ferramenta não entende: a tela mostra `ferramentas.erros.<key>`."""

    def __init__(self, key: str, **values: Any) -> None:
        super().__init__(key)
        self.key = key
        self.values = values


# --- tipo do endereço --------------------------------------------------------------------------

# Do mais específico ao mais geral: (bloco, chave do tipo, RFC).
_V4_KINDS = [
    ("255.255.255.255/32", "broadcast", "RFC 919"),
    ("0.0.0.0/8", "estaRede", "RFC 791"),
    ("10.0.0.0/8", "privado", "RFC 1918"),
    ("100.64.0.0/10", "cgnat", "RFC 6598"),
    ("127.0.0.0/8", "loopback", "RFC 1122"),
    ("169.254.0.0/16", "linkLocal", "RFC 3927"),
    ("172.16.0.0/12", "privado", "RFC 1918"),
    ("192.0.0.0/24", "ietf", "RFC 6890"),
    ("192.0.2.0/24", "documentacao", "RFC 5737"),
    ("192.88.99.0/24", "reservado", "RFC 7526"),
    ("192.168.0.0/16", "privado", "RFC 1918"),
    ("198.18.0.0/15", "benchmark", "RFC 2544"),
    ("198.51.100.0/24", "documentacao", "RFC 5737"),
    ("203.0.113.0/24", "documentacao", "RFC 5737"),
    ("224.0.0.0/4", "multicast", "RFC 5771"),
    ("240.0.0.0/4", "reservado", "RFC 1112"),
]
_V6_KINDS = [
    ("::/128", "naoEspecificado", "RFC 4291"),
    ("::1/128", "loopback", "RFC 4291"),
    ("::ffff:0:0/96", "mapeado", "RFC 4291"),
    ("64:ff9b::/96", "nat64", "RFC 6052"),
    ("64:ff9b:1::/48", "nat64", "RFC 8215"),
    ("100::/64", "descarte", "RFC 6666"),
    ("2001::/32", "teredo", "RFC 4380"),
    ("2001:db8::/32", "documentacao", "RFC 3849"),
    ("2002::/16", "6to4", "RFC 3056"),
    ("3fff::/20", "documentacao", "RFC 9637"),
    ("fc00::/7", "ula", "RFC 4193"),
    ("fe80::/10", "linkLocal", "RFC 4291"),
    ("ff00::/8", "multicast", "RFC 4291"),
    ("2000::/3", "publico", "RFC 4291"),
]
_KINDS = [(ipaddress.ip_network(n), kind, rfc) for n, kind, rfc in _V4_KINDS + _V6_KINDS]


@dataclass(frozen=True)
class Kind:
    key: str  # ferramentas.tipos.<key>
    rfc: str

    @property
    def public(self) -> bool:
        return self.key == "publico"


def classify(ip: IP) -> Kind:
    for net, kind, rfc in _KINDS:
        if ip.version == net.version and ip in net:
            return Kind(kind, rfc)
    if ip.version == 4:
        return Kind("publico", "RFC 791")
    return Kind("reservado", "RFC 4291")


def parse_ip(text: str) -> IP:
    text = text.strip().strip("[]")
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        raise ToolError("ipInvalido", valor=text) from None


def _lines(text: str) -> list[str]:
    """As linhas com conteúdo (também separadas por vírgula ou ponto e vírgula)."""
    parts = [p.strip() for p in re.split(r"[\n,;]+", text)]
    return [p for p in parts if p][:MAX_LINES]


@dataclass(frozen=True)
class Classified:
    text: str
    ip: IP | None
    kind: Kind | None


def classify_many(text: str) -> list[Classified]:
    """Uma lista de IPs (um por linha): o tipo de cada um; os inválidos voltam sem o tipo."""
    out = []
    for line in _lines(text):
        try:
            ip = parse_ip(line.split("/")[0])
        except ToolError:
            out.append(Classified(line, None, None))
        else:
            out.append(Classified(line, ip, classify(ip)))
    return out


# --- reverso ------------------------------------------------------------------------------------

# Os prefixos da zona do reverso oferecidos na tela: no IPv4, de octeto em octeto; no IPv6, de
# nibble em nibble (os comuns na delegação de um provedor).
ZONE_PREFIXES = {4: (8, 16, 24), 6: tuple(range(16, 65, 4))}
ZONE_DEFAULTS = {4: 24, 6: 48}


@dataclass(frozen=True)
class ReverseName:
    text: str  # a linha como foi digitada
    name: str | None  # o nome do reverso (com o ponto no fim); None: linha inválida
    zone: str = ""  # a zona do reverso
    label: str = ""  # o nome dentro da zona (o do registro PTR); vazio num bloco
    classless: bool = False  # bloco menor que a zona (no IPv4, a delegação do RFC 2317)


def _zone_prefix(text: str, version: int) -> int:
    prefix = digits(text.strip().lstrip("/"), 3) if text.strip() else ZONE_DEFAULTS[version]
    if prefix not in ZONE_PREFIXES[version]:
        raise ToolError("prefixoZona", valor=text.strip())
    return prefix


def _split(pointer: str, keep: int) -> tuple[str, str]:
    """O nome do reverso partido em (o nome dentro da zona, a zona), a zona com os últimos `keep`
    rótulos antes do in-addr.arpa / ip6.arpa."""
    labels = pointer.split(".")
    cut = len(labels) - 2 - keep
    return ".".join(labels[:cut]), ".".join(labels[cut:]) + "."


def _block_zones(net: Network) -> list[tuple[str, bool]]:
    """As zonas do reverso de um bloco: a dele, alinhado ao octeto (IPv4) ou ao nibble (IPv6); um
    bloco que não fecha no octeto ou no nibble, as zonas do prefixo seguinte que o cobrem (um /22,
    as quatro /24); menor que a menor zona (um IPv4 /26), a zona que o contém, marcada."""
    step = 8 if net.version == 4 else 4
    largest = net.max_prefixlen - step  # a menor zona: /24 ou /124
    if net.prefixlen > largest:
        zone = _split(net.network_address.reverse_pointer, largest // step)[1]
        return [(zone, True)]
    aligned = -(-net.prefixlen // step) * step
    return [
        (_split(sub.network_address.reverse_pointer, aligned // step)[1], False)
        for sub in net.subnets(new_prefix=aligned)
    ]


def reverse_names(text: str, zone4: str = "", zone6: str = "") -> list[ReverseName]:
    """O nome do reverso de cada IP (4.3.2.1.in-addr.arpa.), partido na zona do prefixo escolhido
    (o que vai no registro PTR e a zona onde ele fica); de um bloco, a zona dele (a do bloco
    zona (ou as zonas: `_block_zones`). Os inválidos voltam sem o nome."""
    prefixes = {4: _zone_prefix(zone4, 4), 6: _zone_prefix(zone6, 6)}
    out = []
    for line in _lines(text):
        try:
            if "/" in line:
                net = parse_network(line)
            else:
                ip = parse_ip(line)
        except ToolError:
            out.append(ReverseName(line, None))
            continue
        if "/" in line:
            out += [ReverseName(line, z, z, "", small) for z, small in _block_zones(net)]
            continue
        keep = prefixes[ip.version] // (8 if ip.version == 4 else 4)
        label, zone = _split(ip.reverse_pointer, keep)
        out.append(ReverseName(line, ip.reverse_pointer + ".", zone, label))
    return out


# --- calculadoras IPv4 e IPv6 ------------------------------------------------------------------


def parse_interface(text: str, version: int | None = None) -> Interface:
    """ "10.0.0.1/24", "10.0.0.1 255.255.255.0", "10.0.0.1/255.255.255.0" ou só o endereço (/32 ou
    /128). `version`: só aceita essa versão."""
    text = re.sub(r"\s*/\s*", "/", text.strip())
    text = re.sub(r"\s+", "/", text, count=1)
    if not text:
        raise ToolError("vazio")
    try:
        iface: Interface = ipaddress.ip_interface(text)
    except ValueError:
        raise ToolError("redeInvalida", valor=text) from None
    if version and iface.version != version:
        raise ToolError("versaoErrada", versao=version)
    return iface


def _bits(value: int, width: int, group: int, sep: str) -> str:
    raw = format(value, f"0{width}b")
    return sep.join(raw[i : i + group] for i in range(0, width, group))


@dataclass(frozen=True)
class V4Info:
    address: ipaddress.IPv4Address
    network: ipaddress.IPv4Network
    netmask: ipaddress.IPv4Address
    wildcard: ipaddress.IPv4Address
    broadcast: ipaddress.IPv4Address | None
    first: ipaddress.IPv4Address
    last: ipaddress.IPv4Address
    total: int
    hosts: int
    kind: Kind
    binary_address: str
    binary_mask: str
    hex: str
    decimal: int
    ptr: str
    note: str | None  # ferramentas.ipv4.notas.<note>: /31 e /32


def first_last(net: Network) -> tuple[IP, IP, int]:
    """O primeiro e o último endereço que se dá a um equipamento, e quantos são. No IPv4, sem a
    rede e o broadcast, menos no /31 (ponto a ponto, RFC 3021) e no /32."""
    if net.version == 6 or net.prefixlen >= net.max_prefixlen - 1:
        return net.network_address, net.broadcast_address, net.num_addresses
    return net.network_address + 1, net.broadcast_address - 1, net.num_addresses - 2


def ipv4(text: str) -> V4Info:
    iface = cast(ipaddress.IPv4Interface, parse_interface(text, 4))
    net = iface.network
    first, last, hosts = first_last(net)
    address = iface.ip
    return V4Info(
        address=address,
        network=net,
        netmask=net.netmask,
        wildcard=net.hostmask,
        broadcast=net.broadcast_address if net.prefixlen < 31 else None,
        first=cast(ipaddress.IPv4Address, first),
        last=cast(ipaddress.IPv4Address, last),
        total=net.num_addresses,
        hosts=hosts,
        kind=classify(address),
        binary_address=_bits(int(address), 32, 8, "."),
        binary_mask=_bits(int(net.netmask), 32, 8, "."),
        hex="0x" + format(int(address), "08X"),
        decimal=int(address),
        ptr=address.reverse_pointer,
        note={31: "p31", 32: "p32"}.get(net.prefixlen),
    )


@dataclass(frozen=True)
class V6Info:
    address: ipaddress.IPv6Address
    exploded: str
    network: ipaddress.IPv6Network
    first: ipaddress.IPv6Address
    last: ipaddress.IPv6Address
    total_power: int  # 2 elevado a isto
    total: int
    kind: Kind
    ptr: str
    # Quantos blocos destes tamanhos cabem no prefixo (só os maiores que ele).
    blocks: list[tuple[int, int]]
    mac: str | None  # o MAC de um endereço EUI-64 (SLAAC), se for um
    ipv4: ipaddress.IPv4Address | None  # o IPv4 dentro de um mapeado (::ffff:a.b.c.d)


def mac_from_eui64(address: ipaddress.IPv6Address) -> str | None:
    """O MAC do equipamento num endereço gerado pelo SLAAC com o EUI-64 (ff:fe no meio do
    identificador da interface; o bit U/L invertido)."""
    iid = int(address) & ((1 << 64) - 1)
    raw = iid.to_bytes(8, "big")
    if raw[3:5] != b"\xff\xfe":
        return None
    mac = bytes([raw[0] ^ 0x02]) + raw[1:3] + raw[5:8]
    return ":".join(f"{b:02X}" for b in mac)


def ipv6(text: str) -> V6Info:
    iface = cast(ipaddress.IPv6Interface, parse_interface(text, 6))
    net, address = iface.network, iface.ip
    prefix = net.prefixlen
    return V6Info(
        address=address,
        exploded=address.exploded,
        network=net,
        first=net.network_address,
        last=net.broadcast_address,
        total_power=128 - prefix,
        total=net.num_addresses,
        kind=classify(address),
        ptr=address.reverse_pointer,
        blocks=[(size, 2 ** (size - prefix)) for size in (48, 56, 60, 64) if size > prefix],
        mac=mac_from_eui64(address),
        ipv4=address.ipv4_mapped,
    )


# --- máscaras ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class MaskRow:
    prefix: int
    netmask: str
    wildcard: str
    total: int
    hosts: int


def mask_table() -> list[MaskRow]:
    """De /32 a /0."""
    rows = []
    for prefix in range(32, -1, -1):
        net = ipaddress.IPv4Network(f"0.0.0.0/{prefix}")
        hosts = first_last(net)[2]
        rows.append(MaskRow(prefix, str(net.netmask), str(net.hostmask), net.num_addresses, hosts))
    return rows


def parse_mask(text: str) -> int:
    """O prefixo de "24", "/24", "255.255.255.0" ou da wildcard "0.0.0.255"."""
    text = text.strip().lstrip("/")
    if not text:
        raise ToolError("vazio")
    if (prefix := digits(text, 2)) is not None and prefix <= 32:
        return prefix
    try:
        return ipaddress.IPv4Network(f"0.0.0.0/{text}").prefixlen
    except ValueError:
        raise ToolError("mascaraInvalida", valor=text) from None


# --- sub-redes ---------------------------------------------------------------------------------


def parse_network(text: str) -> Network:
    """Um bloco: "10.0.0.0/22"; "10.0.0.7/22" vale o bloco que contém o endereço."""
    return parse_interface(text).network


@dataclass(frozen=True)
class Subnet:
    network: Network
    first: IP
    last: IP
    hosts: int
    label: str = ""  # na divisão por hosts: quantos foram pedidos


@dataclass
class Split:
    network: Network
    subnets: list[Subnet] = field(default_factory=list)
    count: int = 0  # quantas existem (podem ser mais do que as mostradas)
    free: list[Network] = field(default_factory=list)  # o que sobrou (divisão por hosts)


def _subnet(net: Network, label: str = "") -> Subnet:
    first, last, hosts = first_last(net)
    return Subnet(net, first, last, hosts, label)


def parse_prefix(text: str, maximum: int) -> int:
    prefix = digits(text.strip().lstrip("/"), 3)
    if prefix is None or prefix > maximum:
        raise ToolError("prefixoInvalido", maximo=maximum)
    return prefix


def split(network_text: str, new_prefix_text: str) -> Split:
    """Divide o bloco em partes iguais de /`new_prefix`."""
    net = parse_network(network_text)
    new_prefix = parse_prefix(new_prefix_text, net.max_prefixlen)
    if new_prefix < net.prefixlen:
        raise ToolError("prefixoMenor", prefixo=net.prefixlen)
    count = 2 ** (new_prefix - net.prefixlen)
    subnets: list[Subnet] = []
    for sub in cast(Iterable[Network], net.subnets(new_prefix=new_prefix)):
        if len(subnets) >= MAX_LIST:
            break
        subnets.append(_subnet(sub))
    return Split(net, subnets, count)


def vlsm(network_text: str, hosts_text: str) -> Split:
    """Divide o bloco IPv4 em sub-redes do tamanho de cada pedido (hosts), da maior para a menor."""
    net = parse_network(network_text)
    if net.version != 4:
        raise ToolError("vlsmSoIpv4")
    wanted = []
    for item in _lines(hosts_text.replace(" ", ",")):
        hosts = digits(item, 10)
        if hosts is None or not 1 <= hosts <= 2**31:
            raise ToolError("hostsInvalidos", valor=item)
        wanted.append(hosts)
    if not wanted:
        raise ToolError("vazio")
    result = Split(net)
    cursor = int(net.network_address)
    end = int(net.broadcast_address)
    for hosts in sorted(wanted, reverse=True):
        # Os hosts mais a rede e o broadcast; no mínimo um /30.
        prefix = min(30, 32 - math.ceil(math.log2(hosts + 2)))
        size = 2 ** (32 - prefix)
        cursor = -(-cursor // size) * size  # alinhado ao tamanho do bloco
        if cursor + size - 1 > end:
            raise ToolError("naoCabe", hosts=hosts)
        sub = ipaddress.IPv4Network((cursor, prefix))
        result.subnets.append(_subnet(sub, str(hosts)))
        cursor += size
    result.count = len(result.subnets)
    if cursor <= end:
        result.free = list(
            ipaddress.summarize_address_range(
                ipaddress.IPv4Address(cursor), ipaddress.IPv4Address(end)
            )
        )
    return result


# --- pertence ao bloco e sumarização -----------------------------------------------------------


@dataclass(frozen=True)
class Membership:
    text: str
    ip: IP | None
    blocks: list[Network]


@dataclass
class Containment:
    blocks: list[Network]
    invalid: list[str]
    members: list[Membership]
    summary: list[Network]


def contains(blocks_text: str, ips_text: str) -> Containment:
    """Em quais blocos cada IP está, e os blocos juntados no menor número de prefixos."""
    blocks: list[Network] = []
    invalid: list[str] = []
    for line in _lines(blocks_text):
        try:
            blocks.append(parse_network(line))
        except ToolError:
            invalid.append(line)
    if not blocks and not invalid:
        raise ToolError("vazio")
    members = []
    for line in _lines(ips_text):
        try:
            ip = parse_ip(line)
        except ToolError:
            members.append(Membership(line, None, []))
        else:
            members.append(Membership(line, ip, [b for b in blocks if ip in b]))
    summary: list[Network] = []
    for version in (4, 6):
        same: Iterable[Any] = [b for b in blocks if b.version == version]
        summary += list(ipaddress.collapse_addresses(same))
    return Containment(blocks, invalid, members, summary)


# --- delegação IPv6 ----------------------------------------------------------------------------


@dataclass
class Delegation:
    network: ipaddress.IPv6Network
    size: int
    count: int  # quantas delegações cabem
    start: int  # a primeira mostrada (1 = a primeira do bloco)
    rows: list[tuple[int, ipaddress.IPv6Network]]
    found: tuple[int, ipaddress.IPv6Network] | None  # a do endereço procurado
    outside: bool  # o endereço procurado está fora do bloco


def delegation(
    network_text: str,
    size_text: str,
    start_text: str = "1",
    quantity_text: str = "16",
    find: str = "",
) -> Delegation:
    """As delegações de /`size` dentro do bloco IPv6 (para cada cliente, a de número N), e de qual
    delegação é um endereço."""
    net = parse_network(network_text)
    if not isinstance(net, ipaddress.IPv6Network):
        raise ToolError("versaoErrada", versao=6)
    size = parse_prefix(size_text, 128)
    if size < net.prefixlen:
        raise ToolError("prefixoMenor", prefixo=net.prefixlen)
    count = 2 ** (size - net.prefixlen)
    start = digits(start_text, 40)
    start = 1 if start is None else start
    start = min(max(start, 1), count)
    quantity = digits(quantity_text, 4)
    quantity = 16 if quantity is None else quantity
    quantity = min(max(quantity, 1), MAX_LIST, count - start + 1)
    step = 2 ** (128 - size)
    base = int(net.network_address)
    rows = [
        (n, ipaddress.IPv6Network((base + (n - 1) * step, size)))
        for n in range(start, start + quantity)
    ]
    found, outside = None, False
    if find.strip():
        ip = parse_ip(find.split("/")[0])
        if not isinstance(ip, ipaddress.IPv6Address) or ip not in net:
            outside = True
        else:
            n = (int(ip) - base) // step + 1
            found = (n, ipaddress.IPv6Network((base + (n - 1) * step, size)))
    return Delegation(net, size, count, start, rows, found, outside)


# --- expandir faixa ----------------------------------------------------------------------------


@dataclass
class Expansion:
    addresses: list[IP]
    truncated: bool  # passou de MAX_EXPAND


def _range(line: str, hosts_only: bool) -> Iterable[IP]:
    if "-" in line:
        left, right = (p.strip() for p in line.split("-", 1))
        first = parse_ip(left)
        if digits(right, 3) is not None and first.version == 4:
            # "10.0.0.1-20": o fim só com o último octeto.
            right = left.rsplit(".", 1)[0] + "." + right
        last = parse_ip(right)
        if last.version != first.version or int(last) < int(first):
            raise ToolError("faixaInvalida", valor=line)
        make = ipaddress.IPv4Address if first.version == 4 else ipaddress.IPv6Address
        return (make(n) for n in range(int(first), int(last) + 1))
    net = parse_network(line)
    if hosts_only and net.version == 4 and net.prefixlen < 31:
        return cast(Iterable[IP], net.hosts())
    return cast(Iterable[IP], iter(net))


def expand(text: str, hosts_only: bool = True) -> Expansion:
    """Cada linha (bloco, "a-b" ou "10.0.0.1-20") vira a lista dos endereços, até MAX_EXPAND."""
    out: list[IP] = []
    lines = _lines(text)
    if not lines:
        raise ToolError("vazio")
    for line in lines:
        for ip in _range(line, hosts_only):
            if len(out) >= MAX_EXPAND:
                return Expansion(out, True)
            out.append(ip)
    return Expansion(out, False)
