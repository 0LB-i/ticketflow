"""Consultas a serviços de fora da tela Ferramentas: o WHOIS pelo RDAP (rdap.org leva ao registro
certo: LACNIC, ARIN, Registro.br…) e o roteamento BGP pelo RIPEstat. O IP, o ASN ou o domínio
consultado sai do servidor para esses serviços; nada da pessoa nem do cliente vai junto."""

import asyncio
import contextlib
import ipaddress
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx2

from chamados.modules.tools.ipcalc import ToolError
from chamados.modules.tools.network import HOSTNAME

TIMEOUT = 10.0
RDAP = "https://rdap.org"
RIPESTAT = "https://stat.ripe.net/data"
USER_AGENT = "TicketFlow-Ferramentas/1.0"
MAX_PREFIXES = 300
# Os papéis dos contatos e as datas do RDAP que a tela traduz (ferramentas.whois.papeis.<x> e
# .eventos.<x>); os outros aparecem como vieram.
ROLES = {"registrant", "abuse", "technical", "administrative", "billing", "noc"}
EVENTS = {"registration": "registro", "expiration": "vencimento", "last changed": "alteracao"}
ASN = re.compile(r"(?i)(?:AS)?\s*(\d{1,10})")


def parse_resource(text: str) -> tuple[str, str]:
    """("ip", "8.8.8.8" ou "8.8.8.0/24"), ("asn", "15169") ou ("domain", "exemplo.com.br")."""
    text = text.strip().rstrip(".")
    if not text:
        raise ToolError("vazio")
    if match := ASN.fullmatch(text):
        number = int(match.group(1))
        if not 0 < number < 2**32:
            raise ToolError("recursoInvalido", valor=text)
        return "asn", str(number)
    try:
        return "ip", str(
            ipaddress.ip_network(text, strict=False) if "/" in text else ipaddress.ip_address(text)
        )
    except ValueError:
        pass
    if "." in text and HOSTNAME.fullmatch(text):
        return "domain", text.lower()
    raise ToolError("recursoInvalido", valor=text)


async def _get(
    client: httpx2.AsyncClient, url: str, params: dict[str, str] | None = None
) -> tuple[Any, str]:
    """O JSON da resposta e o servidor que respondeu (depois dos redirecionamentos)."""
    try:
        response = await client.get(url, params=params)
    except httpx2.TimeoutException:
        raise ToolError("servicoSemResposta") from None
    except httpx2.HTTPError:
        raise ToolError("servicoFalhou") from None
    if response.status_code == 404:
        raise ToolError("naoEncontrado")
    if response.status_code >= 400:
        raise ToolError("servicoFalhou")
    try:
        return response.json(), response.url.host
    except ValueError:
        raise ToolError("servicoFalhou") from None


def _client() -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        timeout=TIMEOUT,
        follow_redirects=True,
        trust_env=False,
        headers={"User-Agent": USER_AGENT},
    )


# --- RDAP (WHOIS) ------------------------------------------------------------------------------


@dataclass
class Contact:
    roles: list[str]
    name: str
    emails: list[str]
    phones: list[str]


@dataclass
class Rdap:
    kind: str  # ip, asn, domain
    query: str
    name: str = ""
    handle: str = ""
    facts: list[tuple[str, str]] = field(default_factory=list)  # (ferramentas.whois.<chave>, valor)
    contacts: list[Contact] = field(default_factory=list)
    events: list[tuple[str, datetime | str]] = field(default_factory=list)  # (ação, quando)
    source: str = ""  # o servidor RDAP que respondeu
    raw: str = ""
    # O ASN do bloco (de um IP: o do registro ou, sem ele, o que o anuncia) e os blocos que ele
    # anuncia, todos, separados por versão; None: o RIPEstat não respondeu.
    asns: list[tuple[str, str]] = field(default_factory=list)  # (número, dono)
    blocks: "AsnBlocks | None" = None


@dataclass
class AsnBlocks:
    asn: str
    v4: list[str]
    v6: list[str]

    @property
    def summary_v4(self) -> list[str]:
        return _collapse(self.v4)

    @property
    def summary_v6(self) -> list[str]:
        return _collapse(self.v6)


def _collapse(prefixes: list[str]) -> list[str]:
    """Os prefixos (de uma versão só) juntados no menor número de blocos: os mais específicos somem
    dentro do maior."""
    nets: list[Any] = [ipaddress.ip_network(p, strict=False) for p in prefixes]
    return [str(n) for n in ipaddress.collapse_addresses(nets)]


def _vcard(entity: dict[str, Any]) -> tuple[str, list[str], list[str]]:
    name, emails, phones = "", [], []
    cards = entity.get("vcardArray") or [None, []]
    for item in cards[1] if len(cards) > 1 else []:
        if not isinstance(item, list) or len(item) < 4:
            continue
        key, value = item[0], item[3]
        if key == "fn" and isinstance(value, str):
            name = value
        elif key == "email" and isinstance(value, str):
            emails.append(value)
        elif key == "tel":
            phones.append(str(value).removeprefix("tel:"))
    return name, emails, phones


def _contacts(entities: list[dict[str, Any]], out: list[Contact]) -> list[Contact]:
    """Os contatos de todas as entidades, também as de dentro (o abuse da ARIN fica dentro do
    registrant)."""
    for entity in entities:
        name, emails, phones = _vcard(entity)
        roles = [str(r) for r in entity.get("roles", [])]
        if name or emails or phones:
            out.append(Contact(roles, name or str(entity.get("handle", "")), emails, phones))
        _contacts(entity.get("entities", []), out)
    return out


def _rdap(kind: str, query: str, data: dict[str, Any], source: str) -> Rdap:
    r = Rdap(kind, query, source=source, raw=json.dumps(data, ensure_ascii=False, indent=2))
    r.handle = str(data.get("handle", ""))
    if kind == "ip":
        r.name = str(data.get("name", ""))
        cidrs = [
            f"{c.get('v4prefix') or c.get('v6prefix')}/{c.get('length')}"
            for c in data.get("cidr0_cidrs", [])
        ]
        r.facts = [
            ("faixa", f"{data.get('startAddress', '')} – {data.get('endAddress', '')}"),
            ("blocos", ", ".join(cidrs)),
            ("tipo", str(data.get("type", ""))),
            ("pais", str(data.get("country", ""))),
            ("pai", str(data.get("parentHandle", ""))),
        ]
    elif kind == "asn":
        r.name = str(data.get("name", ""))
        r.facts = [
            ("asn", f"AS{data.get('startAutnum', query)}"),
            ("pais", str(data.get("country", ""))),
            ("tipo", str(data.get("type", ""))),
        ]
    else:
        r.name = str(data.get("ldhName", query))
        servers = [str(n.get("ldhName", "")) for n in data.get("nameservers", [])]
        dnssec = (data.get("secureDNS") or {}).get("delegationSigned")
        r.facts = [
            ("situacao", ", ".join(str(s) for s in data.get("status", []))),
            ("servidoresDns", ", ".join(servers)),
            ("dnssec", "sim" if dnssec else ("nao" if dnssec is False else "")),
        ]
    r.facts = [(k, v) for k, v in r.facts if v.strip(" –")]
    r.contacts = _contacts(data.get("entities", []), [])
    for event in data.get("events", []):
        action, when = str(event.get("eventAction", "")), str(event.get("eventDate", ""))
        if action and when:
            try:
                r.events.append((action, datetime.fromisoformat(when)))
            except ValueError:
                r.events.append((action, when))
    return r


def _registry_asns(data: dict[str, Any]) -> list[str]:
    """O ASN que o registro põe no bloco: o Registro.br em `nicbr_autnum`, a ARIN na lista
    `arin_originas0_originautnums`."""
    found = data.get("nicbr_autnum") or data.get("arin_originas0_originautnums") or []
    return [str(a) for a in (found if isinstance(found, list) else [found])]


async def announced(client: httpx2.AsyncClient, asn: str) -> list[str]:
    """Todos os prefixos que o ASN anuncia (RIPEstat, as duas últimas semanas), o IPv4 primeiro."""
    data = await _stat(client, "announced-prefixes", resource=f"AS{asn}")
    return sorted(
        {str(p.get("prefix")) for p in data.get("prefixes", []) if p.get("prefix")},
        key=lambda p: (":" in p, ipaddress.ip_network(p, strict=False)),
    )


async def _asn_blocks(client: httpx2.AsyncClient, asn: str) -> AsnBlocks | None:
    try:
        prefixes = await announced(client, asn)
    except ToolError:
        return None
    return AsnBlocks(asn, [p for p in prefixes if ":" not in p], [p for p in prefixes if ":" in p])


async def whois(text: str) -> Rdap:
    """O registro do IP, bloco, ASN ou domínio. De um IP ou bloco, também o ASN (o do registro ou,
    sem ele, o que anuncia o bloco) e todos os blocos que esse ASN anuncia; de um ASN, os blocos
    dele."""
    kind, query = parse_resource(text)
    path = {"ip": "ip", "asn": "autnum", "domain": "domain"}[kind]
    async with _client() as client:
        data, source = await _get(client, f"{RDAP}/{path}/{query}")
        r = _rdap(kind, query, data, source)
        if kind == "ip":
            numbers = _registry_asns(data)
            if not numbers:
                with contextlib.suppress(ToolError):
                    info = await _stat(client, "network-info", resource=query.split("/")[0])
                    numbers = [str(a) for a in info.get("asns", [])]
            holders = await asyncio.gather(*(_holder(client, a) for a in numbers))
            r.asns = list(zip(numbers, holders, strict=True))
        elif kind == "asn":
            numbers = [query]
        else:
            return r
        if numbers:
            r.blocks = await _asn_blocks(client, numbers[0])
    return r


# --- BGP (RIPEstat) ----------------------------------------------------------------------------


@dataclass
class Origin:
    asn: str
    holder: str
    rpki: str  # valid, invalid, unknown… ou "" sem resposta


@dataclass
class Routing:
    kind: str  # ip ou asn
    query: str
    prefix: str = ""
    origins: list[Origin] = field(default_factory=list)
    seeing: int | None = None  # coletores do RIS que veem o prefixo
    peers: int | None = None
    first_seen: str = ""
    less_specific: list[str] = field(default_factory=list)
    # ASN
    holder: str = ""
    announced: bool | None = None
    prefixes: list[str] = field(default_factory=list)
    prefix_count: int = 0
    upstreams: list[str] = field(default_factory=list)  # os vizinhos à esquerda


async def _stat(client: httpx2.AsyncClient, call: str, **params: str) -> dict[str, Any]:
    data, _ = await _get(
        client, f"{RIPESTAT}/{call}/data.json", {**params, "sourceapp": "ticketflow"}
    )
    return dict(data.get("data") or {})


async def _holder(client: httpx2.AsyncClient, asn: str) -> str:
    try:
        return str((await _stat(client, "as-overview", resource=f"AS{asn}")).get("holder", ""))
    except ToolError:
        return ""


async def _rpki(client: httpx2.AsyncClient, asn: str, prefix: str) -> str:
    try:
        data = await _stat(client, "rpki-validation", resource=f"AS{asn}", prefix=prefix)
    except ToolError:
        return ""
    return str(data.get("status", ""))


async def bgp(text: str) -> Routing:
    """Um IP ou bloco: o prefixo anunciado, quem o origina (com o RPKI) e quantos coletores o
    veem. Um ASN: o dono, os prefixos anunciados e os vizinhos de cima (os trânsitos)."""
    kind, query = parse_resource(text)
    if kind == "domain":
        raise ToolError("bgpSemDominio")
    r = Routing(kind, query)
    async with _client() as client:
        if kind == "ip":
            info = await _stat(client, "network-info", resource=query.split("/")[0])
            r.prefix = str(info.get("prefix") or "")
            asns = [str(a) for a in info.get("asns", [])]
            if not r.prefix:
                return r
            status, holders, rpkis = await asyncio.gather(
                _stat(client, "routing-status", resource=r.prefix),
                asyncio.gather(*(_holder(client, a) for a in asns)),
                asyncio.gather(*(_rpki(client, a, r.prefix) for a in asns)),
            )
            r.origins = [Origin(a, h, v) for a, h, v in zip(asns, holders, rpkis, strict=True)]
            version = "v6" if ":" in r.prefix else "v4"
            visibility = (status.get("visibility") or {}).get(version) or {}
            r.seeing = visibility.get("ris_peers_seeing")
            r.peers = visibility.get("total_ris_peers")
            r.first_seen = str((status.get("first_seen") or {}).get("time", ""))
            r.less_specific = [
                f"{x.get('prefix')} (AS{x.get('origin')})" for x in status.get("less_specifics", [])
            ]
        else:
            overview, prefixes, neighbours = await asyncio.gather(
                _stat(client, "as-overview", resource=f"AS{query}"),
                announced(client, query),
                _stat(client, "asn-neighbours", resource=f"AS{query}"),
            )
            r.holder = str(overview.get("holder", ""))
            r.announced = overview.get("announced")
            r.prefix_count = len(prefixes)
            r.prefixes = prefixes[:MAX_PREFIXES]
            left = [n for n in neighbours.get("neighbours", []) if n.get("type") == "left"]
            left.sort(key=lambda n: -int(n.get("power", 0)))
            r.upstreams = [f"AS{n.get('asn')}" for n in left]
    return r
