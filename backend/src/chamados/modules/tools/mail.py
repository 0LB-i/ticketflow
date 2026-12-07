"""E-mail do domínio (tela Ferramentas): os servidores MX (com o PTR de cada IP), o SPF (com as
consultas DNS que ele gasta, de no máximo 10), o DMARC e o DKIM dos seletores digitados, e a lista
do que está errado. Pelo DNS do servidor (lookup.query e lookup.txt)."""

import asyncio
import base64
import binascii
import ipaddress
import re
from dataclasses import dataclass, field

import dns.reversename
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import load_der_public_key

from chamados.modules.tools import lookup
from chamados.modules.tools.ipcalc import ToolError

MAX_MX = 10  # servidores MX conferidos
MAX_IPS = 4  # IPs conferidos de cada MX
SPF_LIMIT = 10  # consultas DNS de um SPF (RFC 7208 §4.6.4); passou, o SPF dá erro (permerror)
MAX_SPF_RECORDS = 30  # SPFs buscados nos include e redirect (contra laços e árvores enormes)
MAX_SELECTORS = 5
# Os termos do SPF que gastam uma consulta DNS (os outros, como ip4 e all, não gastam).
SPF_LOOKUPS = {"include", "a", "mx", "ptr", "exists", "redirect"}
SELECTOR = re.compile(r"[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*")
FAILED = ("tempo", "falha")  # o DNS não respondeu: não dá para dizer que falta


@dataclass
class Problem:
    level: str  # erro ou aviso (ferramentas.email.niveis.<level>)
    key: str  # ferramentas.email.problemas.<key>
    values: dict[str, str | int] = field(default_factory=dict)


@dataclass
class MxIp:
    ip: str
    ptr: str  # o nome do reverso; "" sem PTR
    confirmed: bool  # o nome do PTR volta para o mesmo IP


@dataclass
class Mx:
    preference: int
    host: str
    ips: list[MxIp]


@dataclass
class SpfInclude:
    name: str  # o domínio do include ou do redirect
    record: str | None  # o SPF dele; None: não achou um (só)
    depth: int  # 1 para os do SPF do domínio, 2 para os de dentro deles...


@dataclass
class Spf:
    record: str
    lookups: int
    includes: list[SpfInclude]


@dataclass
class Dkim:
    selector: str
    record: str | None
    key_type: str = ""
    bits: int | None = None


@dataclass
class Report:
    domain: str
    mx: list[Mx]
    spf: Spf | None
    dmarc: str | None
    policy: str  # o p= do DMARC
    dkim: list[Dkim]
    problems: list[Problem]

    @property
    def errors(self) -> int:
        return sum(p.level == "erro" for p in self.problems)

    @property
    def warnings(self) -> int:
        return sum(p.level == "aviso" for p in self.problems)


def parse_selectors(text: str) -> list[str]:
    """Os seletores do DKIM (o s= do cabeçalho DKIM-Signature), separados por vírgula ou espaço."""
    selectors = list(dict.fromkeys(s for s in re.split(r"[\s,;]+", text.strip()) if s))
    for selector in selectors:
        if not SELECTOR.fullmatch(selector):
            raise ToolError("seletorInvalido", valor=selector)
    if len(selectors) > MAX_SELECTORS:
        raise ToolError("muitosSeletores", maximo=MAX_SELECTORS)
    return selectors


def tags(record: str) -> dict[str, str]:
    """As etiquetas de um DMARC ou DKIM ("v=DMARC1; p=reject"), com o nome em minúsculas."""
    found: dict[str, str] = {}
    for part in record.split(";"):
        key, sep, value = part.partition("=")
        if sep:
            found.setdefault(key.strip().lower(), value.strip())
    return found


async def check(domain_text: str, selectors_text: str = "") -> Report:
    domain = lookup.parse_domain(domain_text)
    selectors = parse_selectors(selectors_text)
    problems: list[Problem] = []
    mx_answer, spf_txt, dmarc_txt, dkim_txt = await asyncio.gather(
        lookup.query(domain, "MX"),
        lookup.txt(domain),
        lookup.txt(f"_dmarc.{domain}"),
        asyncio.gather(*(lookup.txt(f"{s}._domainkey.{domain}") for s in selectors)),
    )
    if mx_answer.status == "nxdomain":
        raise ToolError("naoResolveu", valor=domain)
    # Cada parte com a sua lista, para os problemas saírem na ordem da tela (MX, SPF...), e não na
    # de quem respondeu primeiro.
    mx_problems: list[Problem] = []
    mx, spf = await asyncio.gather(
        _mx(domain, mx_answer, mx_problems), _spf(domain, *spf_txt, problems)
    )
    problems[:0] = mx_problems
    dmarc, policy = _dmarc(domain, *dmarc_txt, problems)
    dkim = [
        _dkim(domain, s, *answer, problems) for s, answer in zip(selectors, dkim_txt, strict=True)
    ]
    problems.sort(key=lambda p: p.level != "erro")  # os erros primeiro
    return Report(domain, mx, spf, dmarc, policy, dkim, problems)


def _no_answer(problems: list[Problem], name: str, rtype: str) -> None:
    problems.append(Problem("erro", "semResposta", {"nome": name, "tipo": rtype}))


# --- MX ----------------------------------------------------------------------------------------


async def _mx(domain: str, answer: lookup.Answer, problems: list[Problem]) -> list[Mx]:
    if answer.status in FAILED:
        _no_answer(problems, domain, "MX")
        return []
    if answer.status != "ok":
        problems.append(Problem("erro", "semMx"))
        return []
    pairs = sorted((int(p), h.rstrip(".").lower()) for p, h in (r.split() for r in answer.records))
    if all(not host for _, host in pairs):  # o MX nulo (RFC 7505): o domínio não recebe e-mail
        problems.append(Problem("aviso", "mxNulo"))
        return []
    pairs = [(p, h) for p, h in pairs if h][:MAX_MX]
    found: list[list[Problem]] = [[] for _ in pairs]
    hosts = await asyncio.gather(*(_mx_host(h, f) for (_, h), f in zip(pairs, found, strict=True)))
    problems.extend(p for f in found for p in f)
    return [Mx(p, h, ips) for (p, h), ips in zip(pairs, hosts, strict=True)]


async def _mx_host(host: str, problems: list[Problem]) -> list[MxIp]:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        problems.append(Problem("erro", "mxIp", {"host": host}))
        return []
    cname, v4, v6 = await asyncio.gather(
        lookup.query(host, "CNAME"), lookup.query(host, "A"), lookup.query(host, "AAAA")
    )
    if cname.status == "ok":
        problems.append(Problem("aviso", "mxCname", {"host": host}))
    ips = (v4.records + v6.records)[:MAX_IPS]
    if not ips:
        if v4.status in FAILED or v6.status in FAILED:
            _no_answer(problems, host, "A/AAAA")
        else:
            problems.append(Problem("erro", "mxSemIp", {"host": host}))
        return []
    found: list[list[Problem]] = [[] for _ in ips]
    result = await asyncio.gather(
        *(_reverse(ip, host, f) for ip, f in zip(ips, found, strict=True))
    )
    problems.extend(p for f in found for p in f)
    return list(result)


async def _reverse(ip: str, host: str, problems: list[Problem]) -> MxIp:
    """O PTR do IP e se o nome dele volta para o mesmo IP: sem isso, muitos servidores recusam ou
    mandam para o spam o e-mail que sai deste IP."""
    answer = await lookup.query(dns.reversename.from_address(ip).to_text(), "PTR")
    if not answer.records:
        if answer.status in FAILED:
            _no_answer(problems, ip, "PTR")
        else:
            problems.append(Problem("aviso", "semPtr", {"ip": ip, "host": host}))
        return MxIp(ip, "", False)
    ptr = answer.records[0].rstrip(".")
    back = await lookup.query(ptr, "AAAA" if ":" in ip else "A")
    address = ipaddress.ip_address(ip)
    confirmed = any(ipaddress.ip_address(r) == address for r in back.records)
    if not confirmed:
        problems.append(Problem("aviso", "ptrNaoConfere", {"ip": ip, "ptr": ptr}))
    return MxIp(ip, ptr, confirmed)


# --- SPF ---------------------------------------------------------------------------------------


def _is_spf(record: str) -> bool:
    lower = record.strip().lower()
    return lower == "v=spf1" or lower.startswith("v=spf1 ")


def _terms(record: str) -> list[tuple[str, str, str]]:
    """Os termos de um SPF: (qualificador, nome em minúsculas, valor). "~all" vira ("~", "all",
    ""), "include:_spf.google.com" vira ("+", "include", "_spf.google.com")."""
    found = []
    for term in record.split()[1:]:
        qualifier = term[0] if term[0] in "+-~?" else "+"
        body = term.lstrip("+-~?")
        match = re.match(r"([A-Za-z0-9_.-]+)([:=/]?)(.*)", body)
        if match:
            name, sep, value = match.groups()
            found.append((qualifier, name.lower(), value if sep in (":", "=") else ""))
    return found


async def _spf(domain: str, status: str, records: list[str], problems: list[Problem]) -> Spf | None:
    found = [r.strip() for r in records if _is_spf(r)]
    if status in FAILED:
        _no_answer(problems, domain, "TXT")
        return None
    if not found:
        problems.append(Problem("erro", "semSpf"))
        return None
    if len(found) > 1:
        problems.append(Problem("erro", "spfDuplicado", {"n": len(found)}))
    record = found[0]
    terms = _terms(record)
    names = [name for _, name, _ in terms]
    qualifiers = {name: q for q, name, _ in terms}
    if qualifiers.get("all") == "+":
        problems.append(Problem("erro", "spfMaisAll"))
    elif qualifiers.get("all") == "?":
        problems.append(Problem("aviso", "spfNeutro"))
    elif "all" not in names and "redirect" not in names:
        problems.append(Problem("aviso", "spfSemAll"))
    if "ptr" in names:
        problems.append(Problem("aviso", "spfPtr"))
    spf = Spf(record, 0, [])
    seen = {domain}
    await _walk(spf, terms, 1, seen, problems)
    if spf.lookups > SPF_LIMIT:
        problems.append(Problem("erro", "spfConsultas", {"n": spf.lookups, "maximo": SPF_LIMIT}))
    return spf


async def _walk(
    spf: Spf, terms: list[tuple[str, str, str]], depth: int, seen: set[str], problems: list[Problem]
) -> None:
    """Soma as consultas dos termos e desce nos include e redirect (os de um nível ao mesmo tempo),
    guardando cada um em `spf.includes`, na ordem do SPF."""
    targets = []
    for _, name, value in terms:
        if name not in SPF_LOOKUPS:
            continue
        spf.lookups += 1
        target = value.rstrip(".").lower()
        # Uma macro (%{i}...) só se resolve na hora de receber o e-mail: conta, mas não desce.
        if (
            name in ("include", "redirect")
            and target
            and "%" not in target
            and target not in seen
            and len(seen) <= MAX_SPF_RECORDS
        ):
            seen.add(target)
            targets.append(target)
    answers = await asyncio.gather(*(lookup.txt(t) for t in targets))
    for target, (status, records) in zip(targets, answers, strict=True):
        found = [r.strip() for r in records if _is_spf(r)]
        include = SpfInclude(target, found[0] if len(found) == 1 else None, depth)
        spf.includes.append(include)
        if status in FAILED:
            _no_answer(problems, target, "TXT")
        elif include.record is None:
            problems.append(Problem("erro", "spfIncludeQuebrado", {"nome": target}))
        else:
            await _walk(spf, _terms(include.record), depth + 1, seen, problems)


# --- DMARC e DKIM ------------------------------------------------------------------------------


def _dmarc(
    domain: str, status: str, records: list[str], problems: list[Problem]
) -> tuple[str | None, str]:
    found = [r.strip() for r in records if r.replace(" ", "").lower().startswith("v=dmarc1")]
    if status in FAILED:
        _no_answer(problems, f"_dmarc.{domain}", "TXT")
        return None, ""
    if not found:
        problems.append(Problem("aviso", "semDmarc"))
        return None, ""
    if len(found) > 1:
        problems.append(Problem("erro", "dmarcDuplicado", {"n": len(found)}))
    record = found[0]
    found_tags = tags(record)
    policy = found_tags.get("p", "").lower()
    if policy not in ("none", "quarantine", "reject"):
        problems.append(Problem("erro", "dmarcSemP"))
    elif policy == "none":
        problems.append(Problem("aviso", "dmarcNone"))
    if "rua" not in found_tags:
        problems.append(Problem("aviso", "dmarcSemRua"))
    return record, policy


def _dkim(
    domain: str, selector: str, status: str, records: list[str], problems: list[Problem]
) -> Dkim:
    name = f"{selector}._domainkey.{domain}"
    if status in FAILED:
        _no_answer(problems, name, "TXT")
        return Dkim(selector, None)
    found = [r.strip() for r in records if "p" in tags(r)]
    if not found:
        problems.append(Problem("erro", "dkimNaoAchou", {"seletor": selector}))
        return Dkim(selector, None)
    record = found[0]
    found_tags = tags(record)
    item = Dkim(selector, record, found_tags.get("k", "rsa").lower())
    key = re.sub(r"\s", "", found_tags["p"])
    if not key:
        problems.append(Problem("erro", "dkimRevogada", {"seletor": selector}))
        return item
    if item.key_type != "rsa":
        return item  # ed25519: o tamanho é fixo
    try:
        public = load_der_public_key(base64.b64decode(key, validate=True))
    except (ValueError, binascii.Error, TypeError):
        public = None
    if not isinstance(public, rsa.RSAPublicKey):
        problems.append(Problem("erro", "dkimInvalida", {"seletor": selector}))
        return item
    item.bits = public.key_size
    if item.bits < 1024:
        problems.append(Problem("erro", "dkimFraca", {"seletor": selector, "bits": item.bits}))
    elif item.bits < 2048:
        problems.append(Problem("aviso", "dkimCurta", {"seletor": selector, "bits": item.bits}))
    return item
