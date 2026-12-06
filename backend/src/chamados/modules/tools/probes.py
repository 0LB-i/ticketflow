"""Testes que abrem conexão a partir do servidor: portas TCP e um endereço HTTP(S) (o código, os
redirecionamentos, o tempo e o certificado). O alvo passa pelas mesmas regras do ping
(`network.resolve`): nada de loopback e afins, a cada redirecionamento também."""

import asyncio
import contextlib
import ssl
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit

import httpx2

from chamados.modules.tools.ipcalc import IP, ToolError
from chamados.modules.tools.network import resolve

PORT_TIMEOUT = 3.0
HTTP_TIMEOUT = 10.0
MAX_PORTS = 10
MAX_REDIRECTS = 10
USER_AGENT = "TicketFlow-Ferramentas/1.0"
# Nomes das portas que o suporte mais testa (a tela mostra ao lado do número).
KNOWN_PORTS = {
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


# --- portas ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class PortResult:
    port: int
    status: str  # aberta, fechada, sem resposta (ferramentas.porta.status.<status>)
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


async def _port(ip: IP, port: int) -> PortResult:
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
    return PortResult(port, status, round((time.monotonic() - start) * 1000))


async def ports(target: str, ports_text: str, family: str = "") -> tuple[IP, str, list[PortResult]]:
    ip, name = await resolve(target, family)
    wanted = parse_ports(ports_text)
    return ip, name, list(await asyncio.gather(*(_port(ip, p) for p in wanted)))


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
