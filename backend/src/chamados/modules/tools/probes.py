"""Testes que abrem conexão a partir do servidor: portas TCP e UDP e um endereço HTTP(S) (o
código, os redirecionamentos, o tempo e o certificado). O alvo passa pelas mesmas regras do ping
(`network.resolve`): nada de loopback e afins, a cada redirecionamento também."""

import asyncio
import contextlib
import ssl
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

import dns.message
import httpx2

from chamados.modules.tools.ipcalc import IP, ToolError
from chamados.modules.tools.network import resolve

PORT_TIMEOUT = 3.0
HTTP_TIMEOUT = 10.0
MAX_PORTS = 10
MAX_REDIRECTS = 10
USER_AGENT = "TicketFlow-Ferramentas/1.0"
PROTOCOLS = ("tcp", "udp", "ambos")
# Nomes das portas que o suporte mais testa, por protocolo (a tela mostra ao lado do número).
KNOWN_TCP = {
    21: "FTP",
    22: "SSH",
    23: "Telnet",
    25: "SMTP",
    53: "DNS",
    80: "HTTP",
    110: "POP3",
    143: "IMAP",
    443: "HTTPS",
    465: "SMTPS",
    587: "SMTP (envio)",
    993: "IMAPS",
    995: "POP3S",
    3389: "RDP",
    7547: "TR-069",
    8080: "HTTP alternativo",
    8291: "Winbox",
    8728: "API MikroTik",
    8729: "API MikroTik (TLS)",
}
KNOWN_UDP = {
    53: "DNS",
    67: "DHCP",
    69: "TFTP",
    123: "NTP",
    161: "SNMP",
    500: "IPsec (IKE)",
    514: "Syslog",
    1194: "OpenVPN",
    1701: "L2TP",
    1812: "RADIUS",
    1813: "RADIUS (contabilidade)",
    3799: "RADIUS (CoA)",
    4500: "IPsec (NAT-T)",
    5060: "SIP",
    51820: "WireGuard",
}
# O que mandar a uma porta UDP para o serviço responder (sem resposta, não dá para saber se está
# aberta): uma consulta DNS, um pedido NTP e um GET do SNMP v2c (sysDescr, comunidade public).
UDP_PROBES = {
    53: dns.message.make_query(".", "NS").to_wire(),
    123: b"\x1b" + bytes(47),
    161: bytes.fromhex(
        "302902010104067075626c6963a01c020400000001020100020100300e300c06082b060102010101000500"
    ),
}


# --- portas ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class PortResult:
    port: int
    protocol: str  # tcp ou udp
    status: str  # aberta, fechada, semResposta, abertaOuFiltrada (ferramentas.porta.status.<x>)
    ms: int


def parse_ports(text: str) -> list[int]:
    ports: list[int] = []
    for item in text.replace(";", ",").replace(" ", ",").split(","):
        if not item.strip():
            continue
        if not item.strip().isdigit() or not 1 <= int(item) <= 65535:
            raise ToolError("portaInvalida", valor=item.strip())
        if int(item) not in ports:
            ports.append(int(item))
    if not ports:
        raise ToolError("vazio")
    if len(ports) > MAX_PORTS:
        raise ToolError("muitasPortas", maximo=MAX_PORTS)
    return ports


async def _tcp(ip: IP, port: int) -> PortResult:
    start = time.monotonic()
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(str(ip), port), PORT_TIMEOUT)
    except TimeoutError:
        status = "semResposta"
    except ConnectionRefusedError:
        status = "fechada"
    except OSError:
        status = "semResposta"
    else:
        status = "aberta"
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()
    return PortResult(port, "tcp", status, round((time.monotonic() - start) * 1000))


class _Udp(asyncio.DatagramProtocol):
    """A primeira notícia da porta: uma resposta (aberta) ou o ICMP de porta inalcançável, que o
    Linux entrega ao socket UDP conectado como ConnectionRefusedError (fechada)."""

    def __init__(self) -> None:
        self.status: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    def datagram_received(self, data: bytes, addr: tuple[str | Any, int]) -> None:
        if not self.status.done():
            self.status.set_result("aberta")

    def error_received(self, exc: Exception) -> None:
        if not self.status.done():
            closed = isinstance(exc, ConnectionRefusedError)
            self.status.set_result("fechada" if closed else "abertaOuFiltrada")


async def _udp(ip: IP, port: int) -> PortResult:
    """Sem conexão no UDP: manda o pedido do serviço (ou um byte) duas vezes, com 1 s entre elas,
    e espera. Calada, a porta pode estar aberta (o serviço ignorou) ou filtrada."""
    start = time.monotonic()
    loop = asyncio.get_running_loop()
    try:
        transport, protocol = await loop.create_datagram_endpoint(_Udp, remote_addr=(str(ip), port))
    except OSError:
        return PortResult(port, "udp", "semResposta", 0)
    payload = UDP_PROBES.get(port, b"\x00")
    try:
        for attempt in range(2):
            transport.sendto(payload)
            wait = 1.0 if attempt == 0 else PORT_TIMEOUT - 1.0
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.shield(protocol.status), wait)
                break
        status = protocol.status.result() if protocol.status.done() else "abertaOuFiltrada"
    finally:
        transport.close()
    return PortResult(port, "udp", status, round((time.monotonic() - start) * 1000))


async def ports(
    target: str, ports_text: str, protocol: str = "tcp"
) -> tuple[IP, str, list[PortResult]]:
    """As portas no TCP, no UDP ou nos dois (`ambos`)."""
    ip, name = await resolve(target)
    wanted = parse_ports(ports_text)
    protocol = protocol if protocol in PROTOCOLS else "tcp"
    checks = []
    for port in wanted:
        if protocol in ("tcp", "ambos"):
            checks.append(_tcp(ip, port))
        if protocol in ("udp", "ambos"):
            checks.append(_udp(ip, port))
    return ip, name, list(await asyncio.gather(*checks))


# --- HTTP --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Hop:
    url: str
    ip: str
    status: int
    ms: int
    location: str = ""


@dataclass(frozen=True)
class Certificate:
    subject: str
    issuer: str
    names: list[str]
    not_before: datetime
    not_after: datetime

    def days_left(self, now: datetime) -> int:
        return (self.not_after - now).days


@dataclass
class HttpCheck:
    hops: list[Hop] = field(default_factory=list)
    server: str = ""
    content_type: str = ""
    error: str = ""  # ferramentas.http.erros.<error>
    detail: str = ""
    certificate: Certificate | None = None
    certificate_error: str = ""


def normalize_url(text: str) -> str:
    text = text.strip()
    if not text:
        raise ToolError("vazio")
    if "://" not in text:
        text = "https://" + text
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ToolError("urlInvalida", valor=text)
    return text


def _name(parts: tuple[tuple[tuple[str, str], ...], ...]) -> str:
    return ", ".join(f"{k}={v}" for rdn in parts for k, v in rdn)


def _when(text: str) -> datetime:
    return datetime.fromtimestamp(ssl.cert_time_to_seconds(text), UTC)


async def certificate(host: str, ip: IP, port: int) -> tuple[Certificate | None, str]:
    """O certificado que o servidor apresenta, conferido como um navegador faria; se não passar,
    o motivo."""
    context = ssl.create_default_context()
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(str(ip), port, ssl=context, server_hostname=host),
            HTTP_TIMEOUT,
        )
    except ssl.SSLCertVerificationError as exc:
        return None, exc.verify_message or str(exc)
    except (OSError, TimeoutError, ssl.SSLError) as exc:
        return None, str(exc) or exc.__class__.__name__
    try:
        raw = writer.get_extra_info("peercert") or {}
    finally:
        writer.close()
    names = [value for kind, value in raw.get("subjectAltName", ()) if kind == "DNS"]
    return (
        Certificate(
            subject=_name(raw.get("subject", ())),
            issuer=_name(raw.get("issuer", ())),
            names=names,
            not_before=_when(raw["notBefore"]),
            not_after=_when(raw["notAfter"]),
        ),
        "",
    )


async def http(url_text: str) -> HttpCheck:
    """Pede o endereço (GET, sem ler o corpo) e segue os redirecionamentos um a um, conferindo o
    destino de cada um; no fim, o certificado do primeiro endereço HTTPS."""
    url = normalize_url(url_text)
    result = HttpCheck()
    first_https: tuple[str, IP, int] | None = None
    async with httpx2.AsyncClient(
        timeout=HTTP_TIMEOUT, follow_redirects=False, headers={"User-Agent": USER_AGENT}
    ) as client:
        for _ in range(MAX_REDIRECTS + 1):
            parts = urlsplit(url)
            host = parts.hostname or ""
            ip = (await resolve(host))[0]
            if parts.scheme == "https" and first_https is None:
                first_https = (host, ip, parts.port or 443)
            start = time.monotonic()
            try:
                async with client.stream("GET", url) as response:
                    ms = round((time.monotonic() - start) * 1000)
                    location = response.headers.get("location", "")
                    result.hops.append(Hop(url, str(ip), response.status_code, ms, location))
                    result.server = response.headers.get("server", "")
                    result.content_type = response.headers.get("content-type", "")
            except httpx2.TimeoutException:
                result.error = "tempo"
                break
            except httpx2.ConnectError as exc:
                result.error, result.detail = "conexao", str(exc)
                break
            except httpx2.HTTPError as exc:
                result.error, result.detail = "falha", str(exc) or exc.__class__.__name__
                break
            if not (300 <= response.status_code < 400 and location):
                break
            url = urljoin(url, location)
            if urlsplit(url).scheme not in ("http", "https"):
                break
        else:
            result.error = "redirecionamentos"
    if first_https:
        result.certificate, result.certificate_error = await certificate(*first_https)
    return result
