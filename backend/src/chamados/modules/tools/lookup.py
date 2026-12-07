"""Consultas de DNS da tela Ferramentas: um registro num resolvedor, o mesmo registro em vários
resolvedores lado a lado e as listas negras (DNSBL) de um IP ou de um domínio e dos seus MX. Pelo
dnspython, sem chamar o `dig`. As consultas saem do servidor do TicketFlow."""

import asyncio
import ipaddress
import time
from collections import Counter
from dataclasses import dataclass, field

import dns.asyncresolver
import dns.exception
import dns.name
import dns.resolver
import dns.reversename

from chamados.modules.tools.ipcalc import ToolError, parse_ip
from chamados.modules.tools.network import HOSTNAME

TIMEOUT = 4.0  # segundos por resolvedor
TYPES = ("A", "AAAA", "CNAME", "MX", "NS", "TXT", "SOA", "PTR", "CAA", "SRV")
# Os resolvedores públicos oferecidos na tela; "" é o do servidor (/etc/resolv.conf).
PUBLIC = {
    "8.8.8.8": "Google",
    "1.1.1.1": "Cloudflare",
    "9.9.9.9": "Quad9",
    "208.67.222.222": "OpenDNS",
}
MAX_RESOLVERS = 10


@dataclass
class Answer:
    resolver: str  # IP, ou "" para o do servidor
    status: str  # ok, nxdomain, vazio, tempo, falha (ferramentas.dns.status.<status>)
    records: list[str] = field(default_factory=list)
    ttl: int | None = None
    ms: int = 0
    differs: bool = False  # na comparação: respondeu diferente da maioria


def parse_resolver(text: str) -> str:
    """Um resolvedor é um IP (o nome precisaria de outro DNS para achar)."""
    text = text.strip()
    if not text:
        return ""
    return str(parse_ip(text))


def query_name(name: str, rtype: str) -> tuple[str, str]:
    """O nome e o tipo da consulta: um IP vira a consulta do reverso (PTR)."""
    name = name.strip().rstrip(".")
    if not name:
        raise ToolError("vazio")
    try:
        ip = ipaddress.ip_address(name)
    except ValueError:
        if not HOSTNAME.fullmatch(name):
            raise ToolError("alvoInvalido", valor=name) from None
        return name, rtype if rtype in TYPES else "A"
    return dns.reversename.from_address(str(ip)).to_text(), "PTR"


def _resolver(server: str) -> dns.asyncresolver.Resolver:
    if not server:
        resolver = dns.asyncresolver.Resolver()
    else:
        resolver = dns.asyncresolver.Resolver(configure=False)
        resolver.nameservers = [server]
    resolver.lifetime = TIMEOUT
    resolver.timeout = TIMEOUT
    return resolver


async def _resolve(name: str, rtype: str, server: str = "") -> dns.resolver.Answer | str:
    """A resposta do DNS ou, sem ela, a situação (nxdomain, vazio, tempo, falha)."""
    try:
        return await _resolver(server).resolve(name, rtype, search=False)
    except dns.resolver.NXDOMAIN:
        return "nxdomain"
    except dns.resolver.NoAnswer:
        return "vazio"
    except dns.exception.Timeout:
        return "tempo"
    except (dns.resolver.NoNameservers, dns.exception.DNSException, OSError):
        return "falha"


async def query(name: str, rtype: str, server: str = "") -> Answer:
    """Uma consulta: os registros em texto (ordenados), o TTL e o tempo de resposta."""
    start = time.monotonic()
    answer = Answer(server, "ok")
    result = await _resolve(name, rtype, server)
    if isinstance(result, str):
        answer.status = result
    else:
        answer.records = sorted(r.to_text() for r in result)
        answer.ttl = result.rrset.ttl if result.rrset is not None else None
    answer.ms = round((time.monotonic() - start) * 1000)
    return answer


async def txt(name: str) -> tuple[str, list[str]]:
    """Os TXT de um nome no resolvedor do servidor, cada um com as partes juntas (um TXT vem em
    pedaços de até 255 bytes; o SPF e o DKIM longos são assim), e a situação, como a do `query`."""
    result = await _resolve(name, "TXT")
    if isinstance(result, str):
        return result, []
    return "ok", [b"".join(r.strings).decode("utf-8", "replace") for r in result]


@dataclass
class Lookup:
    name: str
    rtype: str
    answers: list[Answer]


async def lookup(name_text: str, rtype: str, server_text: str = "") -> Lookup:
    name, rtype = query_name(name_text, rtype)
    server = parse_resolver(server_text)
    return Lookup(name, rtype, [await query(name, rtype, server)])


async def compare(name_text: str, rtype: str, extra_text: str = "") -> Lookup:
    """A mesma consulta no resolvedor do servidor, nos públicos e nos digitados (os do provedor),
    ao mesmo tempo. Marca quem respondeu diferente da maioria."""
    name, rtype = query_name(name_text, rtype)
    servers = [""]
    for item in extra_text.replace(",", "\n").split("\n"):
        if item.strip() and (server := parse_resolver(item)) not in servers:
            servers.append(server)
    servers += [s for s in PUBLIC if s not in servers]
    servers = servers[:MAX_RESOLVERS]
    answers = list(await asyncio.gather(*(query(name, rtype, s) for s in servers)))
    outcomes = Counter((a.status, tuple(a.records)) for a in answers)
    common = outcomes.most_common(1)[0][0]
    for a in answers:
        a.differs = (a.status, tuple(a.records)) != common
    return Lookup(name, rtype, answers)


# --- listas negras -----------------------------------------------------------------------------

# Listas de IPs que os servidores de e-mail consultam (o IP do cliente numa delas é o "meu e-mail
# não chega"). (zona, nome, onde pedir a retirada)
DNSBL = [
    ("zen.spamhaus.org", "Spamhaus ZEN", "https://check.spamhaus.org/"),
    ("b.barracudacentral.org", "Barracuda", "https://www.barracudacentral.org/rbl/removal-request"),
    ("bl.spamcop.net", "SpamCop", "https://www.spamcop.net/bl.shtml"),
    ("psbl.surriel.com", "PSBL", "https://psbl.org/"),
    ("dnsbl-1.uceprotect.net", "UCEPROTECT 1", "https://www.uceprotect.net/"),
    ("dnsbl-2.uceprotect.net", "UCEPROTECT 2", "https://www.uceprotect.net/"),
    ("dnsbl-3.uceprotect.net", "UCEPROTECT 3", "https://www.uceprotect.net/"),
    ("bl.mailspike.net", "Mailspike", "https://mailspike.org/"),
    ("dnsbl.dronebl.org", "DroneBL", "https://dronebl.org/lookup"),
    ("all.s5h.net", "s5h", "https://www.usenix.org.uk/content/rbl.html"),
]
# O endereço de teste das listas de IP: toda lista o mantém listado.
IP_TEST = "2.0.0.127"
# Listas de domínios (os que aparecem nos links e remetentes de spam e phishing): a consulta é o
# próprio nome. (zona, nome, onde pedir a retirada, o nome de teste que a lista mantém listado)
DOMAIN_BL = [
    ("dbl.spamhaus.org", "Spamhaus DBL", "https://check.spamhaus.org/", "dbltest.com"),
    ("multi.surbl.org", "SURBL", "https://surbl.org/surbl-analysis", "test.surbl.org"),
    ("multi.uribl.com", "URIBL", "https://admin.uribl.com/", "test.uribl.com"),
]
MAX_MX = 10  # servidores MX conferidos de um domínio
MAX_IPS = 10  # IPs conferidos de um domínio, somando os de todos os MX


@dataclass
class Listing:
    zone: str
    name: str
    removal: str
    status: str  # limpo, listado, recusado, falha (ferramentas.rbl.status.<status>)
    codes: list[str] = field(default_factory=list)
    reason: str = ""


@dataclass
class Checked:
    target: str  # o IP ou o domínio conferido
    hosts: list[str]  # os MX que levam a este IP (vazio: o próprio domínio ou o IP digitado)
    listings: list[Listing]


@dataclass
class Blacklists:
    query: str  # o IP ou o domínio digitado
    checked: list[Checked]
    domain: bool = False
    implicit: bool = False  # sem MX: os IPs são os do próprio domínio (registro A)
    no_ipv4: list[str] = field(default_factory=list)  # MX sem IPv4 (as listas são de IPv4)


def _refused(found: Answer, domain: bool = False) -> bool:
    """A lista recusou a consulta, não é uma listagem: 127.255.255.x (a Spamhaus não responde a
    quem usa um resolvedor público ou passa do limite) e, nas de domínio, 127.0.0.1 (a SURBL e a
    URIBL bloqueando o resolvedor)."""
    return bool(found.records) and all(
        c.startswith("127.255.255.") or (domain and c == "127.0.0.1") for c in found.records
    )


async def _works(zone: str, test: str, domain: bool) -> bool:
    """A lista responde a este servidor: o nome de teste aparece listado. Sem isso, "fora" não
    seria verdade."""
    found = await query(f"{test}.{zone}", "A")
    return found.status == "ok" and not _refused(found, domain)


async def _check(
    name: str, zone: str, label: str, removal: str, works: bool, domain: bool = False
) -> Listing:
    """O nome (o IP invertido ou o domínio) numa lista; `works`: a lista respondeu ao teste."""
    item = Listing(zone, label, removal, "limpo")
    query_name = f"{name}.{zone}"
    found = await query(query_name, "A")
    if found.status == "ok" and not _refused(found, domain):
        item.status, item.codes = "listado", found.records
        reason = await query(query_name, "TXT")
        item.reason = " ".join(r.strip('"') for r in reason.records)
    elif found.status not in ("ok", "nxdomain", "vazio"):
        item.status = "falha"  # a consulta do IP não teve resposta: não dá para dizer "fora"
    elif _refused(found, domain) or not works:
        item.status = "recusado"
    return item


async def _check_ips(ips: list[ipaddress.IPv4Address]) -> list[list[Listing]]:
    """Cada IP em todas as listas de IP; o teste de cada lista vai uma vez só."""
    works = await asyncio.gather(*(_works(zone, IP_TEST, False) for zone, _, _ in DNSBL))
    return list(
        await asyncio.gather(
            *(
                asyncio.gather(
                    *(
                        _check(_reversed(ip), *entry, ok)
                        for entry, ok in zip(DNSBL, works, strict=True)
                    )
                )
                for ip in ips
            )
        )
    )


async def _check_domain(name: str) -> list[Listing]:
    async def one(zone: str, label: str, removal: str, test: str) -> Listing:
        return await _check(name, zone, label, removal, await _works(zone, test, True), True)

    return list(await asyncio.gather(*(one(*entry) for entry in DOMAIN_BL)))


def _reversed(ip: ipaddress.IPv4Address) -> str:
    return ".".join(reversed(str(ip).split(".")))


def parse_domain(text: str) -> str:
    """Um domínio; de um e-mail (fulano@exemplo.com.br), a parte depois do @."""
    name = text.strip().rsplit("@", 1)[-1].strip().rstrip(".").lower()
    if not name:
        raise ToolError("vazio")
    try:
        ipaddress.ip_address(name)
    except ValueError:
        if "." in name and HOSTNAME.fullmatch(name):
            return name
    raise ToolError("dominioInvalido", valor=name)


async def _ipv4(host: str) -> list[ipaddress.IPv4Address]:
    return [ipaddress.IPv4Address(r) for r in (await query(host, "A")).records]


async def blacklists(text: str) -> Blacklists:
    """Um IPv4 nas listas de IP; um domínio (ou e-mail) nas listas de domínio e os IPv4 dos seus
    servidores de e-mail (MX; sem MX, os do próprio domínio) nas listas de IP."""
    text = text.strip()
    try:
        ip = ipaddress.ip_address(text.split("/")[0].strip())
    except ValueError:
        return await _domain_blacklists(parse_domain(text))
    if not isinstance(ip, ipaddress.IPv4Address):
        raise ToolError("soIpv4")
    [listings] = await _check_ips([ip])
    return Blacklists(str(ip), [Checked(str(ip), [], listings)])


async def _domain_blacklists(domain: str) -> Blacklists:
    mx = await query(domain, "MX")
    if mx.status == "nxdomain":
        raise ToolError("naoResolveu", valor=domain)
    if mx.status not in ("ok", "vazio"):
        raise ToolError("dnsSemResposta", valor=domain)
    implicit = mx.status == "vazio"
    if implicit:
        hosts = [domain]
    else:
        # "10 mx.exemplo.com.br." pela prioridade; o MX nulo (".") diz que não recebe e-mail.
        pairs = sorted((int(p), h.rstrip(".").lower()) for p, h in (r.split() for r in mx.records))
        hosts = list(dict.fromkeys(h for _, h in pairs if h))[:MAX_MX]
    found = await asyncio.gather(*(_ipv4(h) for h in hosts))
    by_ip: dict[ipaddress.IPv4Address, list[str]] = {}
    for host, ips in zip(hosts, found, strict=True):
        for ip in ips:
            by_ip.setdefault(ip, []).append(host)
    ips = list(by_ip)[:MAX_IPS]
    domain_listings, ip_listings = await asyncio.gather(_check_domain(domain), _check_ips(ips))
    checked = [Checked(domain, [], domain_listings)] + [
        Checked(str(ip), [] if implicit else by_ip[ip], listings)
        for ip, listings in zip(ips, ip_listings, strict=True)
    ]
    no_ipv4 = [] if implicit else [h for h, ips in zip(hosts, found, strict=True) if not ips]
    return Blacklists(domain, checked, domain=True, implicit=implicit, no_ipv4=no_ipv4)
