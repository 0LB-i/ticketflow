"""Testes que abrem conexão a partir do servidor: portas TCP e UDP e um endereço HTTP(S) (o
código, os redirecionamentos, o tempo e o certificado). O alvo passa pelas mesmas regras do ping
(`network.resolve`): nada de loopback e afins, a cada redirecionamento também."""

import asyncio
import contextlib
import socket
import ssl
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

import dns.exception
import dns.message
import dns.rcode
import httpx2

from chamados.modules.tools.ipcalc import IP, ToolError
from chamados.modules.tools.network import resolve

PORT_TIMEOUT = 3.0
HTTP_TIMEOUT = 10.0
MAX_PORTS = 10
MAX_REDIRECTS = 10
USER_AGENT = "TicketFlow-Ferramentas/1.0"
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
# --- portas ------------------------------------------------------------------------------------

# Como testar cada protocolo: (transporte, porta padrão). Os de transporte só veem se a porta
# responde; os de serviço conferem se quem responde fala aquele protocolo e mostram o que ele disse
# (o banner, a versão do TLS, o estrato do NTP, a descrição do SNMP…).
PROTOCOLS: dict[str, tuple[str, int | None]] = {
    "tcp": ("tcp", None),
    "udp": ("udp", None),
    "ambos": ("tcp", None),
    "sctp": ("sctp", None),
    "http": ("tcp", 80),
    "tls": ("tcp", 443),
    "ssh": ("tcp", 22),
    "ftp": ("tcp", 21),
    "smtp": ("tcp", 25),
    "pop3": ("tcp", 110),
    "imap": ("tcp", 143),
    "telnet": ("tcp", 23),
    "dns": ("udp", 53),
    "ntp": ("udp", 123),
    "snmp": ("udp", 161),
}
# O começo da primeira linha que cada serviço manda ao conectar.
BANNERS = {"ssh": "SSH-", "ftp": "220", "smtp": "220", "pop3": "+OK", "imap": "* "}


@dataclass(frozen=True)
class PortResult:
    port: int
    protocol: str  # a chave de PROTOCOLS (tcp, udp, ssh…)
    status: str  # aberta, fechada, semResposta… (ferramentas.porta.status.<status>)
    ms: int
    detail: str = ""  # o que o serviço respondeu

    @property
    def transport(self) -> str:
        return PROTOCOLS[self.protocol][0]


def parse_ports(text: str, default: int | None = None) -> list[int]:
    """As portas digitadas; vazio, a padrão do protocolo, se ele tiver."""
    ports: list[int] = []
    for item in text.replace(";", ",").replace(" ", ",").split(","):
        if not item.strip():
            continue
        if not item.strip().isdigit() or not 1 <= int(item) <= 65535:
            raise ToolError("portaInvalida", valor=item.strip())
        if int(item) not in ports:
            ports.append(int(item))
    if not ports and default:
        ports = [default]
    if not ports:
        raise ToolError("vazio")
    if len(ports) > MAX_PORTS:
        raise ToolError("muitasPortas", maximo=MAX_PORTS)
    return ports


def _ms(start: float) -> int:
    return round((time.monotonic() - start) * 1000)


def _printable(data: bytes) -> str:
    """A primeira linha, só com o que se lê (sem os comandos do Telnet e afins)."""
    text = data.decode("utf-8", "replace").split("\n")[0]
    return "".join(c for c in text if c.isprintable()).strip()[:200]


async def _connect(ip: IP, port: int, **kwargs: Any) -> tuple[str, Any]:
    """("aberta", (reader, writer)) ou a situação de quando não conecta."""
    try:
        conn = await asyncio.wait_for(
            asyncio.open_connection(str(ip), port, **kwargs), PORT_TIMEOUT
        )
    except TimeoutError:
        return "semResposta", None
    except ConnectionRefusedError:
        return "fechada", None
    except ssl.SSLError as exc:
        return "outroServico", exc.reason or str(exc)
    except OSError:
        return "semResposta", None
    return "aberta", conn


async def _close(writer: asyncio.StreamWriter) -> None:
    writer.close()
    with contextlib.suppress(OSError, ssl.SSLError):
        await writer.wait_closed()


async def _tcp(ip: IP, port: int, protocol: str, host: str) -> PortResult:
    """TCP: conectar basta. Os serviços: o banner (SSH, FTP, SMTP, POP3, IMAP, Telnet), a resposta
    a um HEAD (HTTP) ou o aperto de mão do TLS."""
    start = time.monotonic()
    kwargs: dict[str, Any] = {}
    if protocol == "tls":
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE  # só a versão e a cifra: o certificado é do Teste HTTP
        kwargs = {"ssl": context, "server_hostname": host}
    status, conn = await _connect(ip, port, **kwargs)
    if status != "aberta":
        return PortResult(port, protocol, status, _ms(start), conn if isinstance(conn, str) else "")
    reader, writer = conn
    detail = ""
    try:
        if protocol == "tls":
            tls = writer.get_extra_info("ssl_object")
            detail = f"{tls.version()} · {tls.cipher()[0]}" if tls else ""
        elif protocol == "http":
            writer.write(
                f"HEAD / HTTP/1.0\r\nHost: {host}\r\nUser-Agent: {USER_AGENT}\r\n\r\n".encode()
            )
            await writer.drain()
            detail = _printable(await asyncio.wait_for(reader.read(512), PORT_TIMEOUT))
            if not detail:
                status = "semBanner"
            elif not detail.startswith("HTTP/"):
                status = "outroServico"
        elif protocol in BANNERS or protocol == "telnet":
            data = await asyncio.wait_for(reader.read(512), PORT_TIMEOUT)
            detail = _printable(data)
            if not data:
                status = "semBanner"
            elif protocol == "telnet":
                status = "aberta"  # o Telnet costuma começar pela negociação (IAC, 0xFF)
            elif not detail.startswith(BANNERS[protocol]):
                status = "outroServico"
    except TimeoutError:
        status = "semBanner"
    except OSError:
        status = "semBanner"
    finally:
        await _close(writer)
    return PortResult(port, protocol, status, _ms(start), detail)


async def _sctp(ip: IP, port: int) -> PortResult:
    """SCTP (sinalização de telefonia, 4G): conectar basta, como no TCP. Precisa do módulo sctp do
    kernel; sem ele, a tela diz que o servidor não testa SCTP."""
    start = time.monotonic()
    family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
    try:
        sock = socket.socket(family, socket.SOCK_STREAM, socket.IPPROTO_SCTP)
    except OSError:
        return PortResult(port, "sctp", "indisponivel", 0)
    sock.setblocking(False)
    try:
        await asyncio.wait_for(
            asyncio.get_running_loop().sock_connect(sock, (str(ip), port)), PORT_TIMEOUT
        )
    except TimeoutError:
        status = "semResposta"
    except ConnectionRefusedError:
        status = "fechada"
    except OSError:
        status = "semResposta"
    else:
        status = "aberta"
    finally:
        sock.close()
    return PortResult(port, "sctp", status, _ms(start))


# O que mandar a uma porta UDP para o serviço responder (sem resposta, não dá para saber se está
# aberta): uma consulta DNS, um pedido NTP e um GET do SNMP v2c (sysDescr, comunidade public).
UDP_PROBES = {
    "dns": dns.message.make_query(".", "NS").to_wire(),
    "ntp": b"\x1b" + bytes(47),
    "snmp": bytes.fromhex(
        "302902010104067075626c6963a01c020400000001020100020100300e300c06082b060102010101000500"
    ),
}
UDP_DEFAULT_PORTS = {53: "dns", 123: "ntp", 161: "snmp"}
SYSDESCR = bytes.fromhex("2b06010201010100")


def _decode(protocol: str, data: bytes) -> tuple[bool, str]:
    """Se a resposta é do protocolo, e o que ela diz."""
    if protocol == "dns":
        try:
            message = dns.message.from_wire(data)
        except dns.exception.DNSException:  # não é DNS
            return False, _printable(data)
        return True, dns.rcode.to_text(message.rcode())
    if protocol == "ntp":
        if len(data) < 48:
            return False, ""
        return True, f"stratum {data[1]}"
    if protocol == "snmp":
        # A descrição vem depois do OID do sysDescr, numa OCTET STRING (04, tamanho, texto).
        at = data.find(SYSDESCR)
        if not data.startswith(b"\x30") or at < 0:
            return False, ""
        value = data[at + len(SYSDESCR) :]
        if len(value) > 2 and value[0] == 0x04:
            return True, _printable(value[2 : 2 + value[1]])
        return True, ""
    return True, ""


class _Udp(asyncio.DatagramProtocol):
    """A primeira notícia da porta: uma resposta (aberta) ou o ICMP de porta inalcançável, que o
    Linux entrega ao socket UDP conectado como ConnectionRefusedError (fechada)."""

    def __init__(self) -> None:
        self.status: asyncio.Future[tuple[str, bytes]] = asyncio.get_running_loop().create_future()

    def datagram_received(self, data: bytes, addr: tuple[str | Any, int]) -> None:
        if not self.status.done():
            self.status.set_result(("aberta", data))

    def error_received(self, exc: Exception) -> None:
        if not self.status.done():
            closed = isinstance(exc, ConnectionRefusedError)
            self.status.set_result(("fechada" if closed else "abertaOuFiltrada", b""))


async def _udp(ip: IP, port: int, protocol: str) -> PortResult:
    """Sem conexão no UDP: manda o pedido do serviço (no UDP puro, o do serviço da porta padrão, ou
    um byte) duas vezes, com 1 s entre elas, e espera. Calada, a porta pode estar aberta (o
    serviço ignorou) ou filtrada."""
    start = time.monotonic()
    service = protocol if protocol in UDP_PROBES else UDP_DEFAULT_PORTS.get(port, "")
    loop = asyncio.get_running_loop()
    try:
        transport, listener = await loop.create_datagram_endpoint(_Udp, remote_addr=(str(ip), port))
    except OSError:
        return PortResult(port, protocol, "semResposta", 0)
    try:
        for attempt in range(2):
            transport.sendto(UDP_PROBES.get(service, b"\x00"))
            wait = 1.0 if attempt == 0 else PORT_TIMEOUT - 1.0
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.shield(listener.status), wait)
                break
        status, data = (
            listener.status.result() if listener.status.done() else ("abertaOuFiltrada", b"")
        )
    finally:
        transport.close()
    detail = ""
    if status == "aberta" and service:
        ok, detail = _decode(service, data)
        if not ok and protocol in UDP_PROBES:
            status = "outroServico"
    return PortResult(port, protocol, status, _ms(start), detail)


async def ports(
    target: str, ports_text: str, protocol: str = "tcp"
) -> tuple[IP, str, list[PortResult]]:
    """As portas no protocolo escolhido (`ambos`: no TCP e no UDP)."""
    protocol = protocol if protocol in PROTOCOLS else "tcp"
    ip, name = await resolve(target)
    wanted = parse_ports(ports_text, PROTOCOLS[protocol][1])
    checks = []
    for port in wanted:
        transport = PROTOCOLS[protocol][0]
        if protocol == "ambos":
            checks += [_tcp(ip, port, "tcp", name), _udp(ip, port, "udp")]
        elif transport == "sctp":
            checks.append(_sctp(ip, port))
        elif transport == "udp":
            checks.append(_udp(ip, port, protocol))
        else:
            checks.append(_tcp(ip, port, protocol, name))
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
