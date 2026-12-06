"""Diagnósticos de rede da tela Ferramentas que rodam no servidor: ping, traceroute e MTR. O alvo é
resolvido e conferido aqui, e o comando recebe só o IP, numa lista de argumentos fixa (nunca pelo
shell). A saída chega linha a linha (`run`), com prazo; uma execução por pessoa por vez em cada
processo do uvicorn.

O ping e o MTR usam o socket ICMP sem privilégio (`net.ipv4.ping_group_range` com o grupo do
serviço, posto pelo `scripts/ferramentas-sistema.sh`): o `NoNewPrivileges` do serviço tira a
capacidade CAP_NET_RAW dos binários."""

import asyncio
import ipaddress
import re
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import structlog

from chamados.modules.tools.ipcalc import IP, ToolError, digits

log = structlog.get_logger(__name__)

TIMEOUT = 90  # segundos, para qualquer comando
HOSTNAME = re.compile(
    r"(?=.{1,253}$)([a-zA-Z0-9_]([a-zA-Z0-9_-]{0,61}[a-zA-Z0-9])?\.)*"
    r"[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.?"
)
# Quem está rodando um diagnóstico neste processo (user_id), e o limite do processo.
_running: set[int] = set()
_slots = asyncio.Semaphore(8)


def forbidden(ip: IP) -> bool:
    """O servidor não testa a si mesmo nem endereços que não são de um equipamento."""
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast:
        return True
    if isinstance(ip, ipaddress.IPv4Address):
        return ip == ipaddress.IPv4Address("255.255.255.255") or ip in ipaddress.ip_network(
            "0.0.0.0/8"
        )
    # Link-local IPv6 precisaria da interface (fe80::1%eth0); o mapeado é um IPv4 disfarçado.
    return ip.is_link_local or ip.ipv4_mapped is not None


async def resolve(target: str, family: str = "") -> tuple[IP, str]:
    """O IP do alvo (endereço ou nome) e o texto limpo. `family`: "4", "6" ou "" (o primeiro que o
    DNS der, preferindo o IPv4)."""
    target = target.strip().strip("[]")
    if not target:
        raise ToolError("vazio")
    try:
        ip: IP = ipaddress.ip_address(target)
    except ValueError:
        if not HOSTNAME.fullmatch(target):
            raise ToolError("alvoInvalido", valor=target) from None
        families = {"4": socket.AF_INET, "6": socket.AF_INET6}
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(
                target, None, family=families.get(family, socket.AF_UNSPEC), type=socket.SOCK_DGRAM
            )
        except (socket.gaierror, UnicodeError):
            raise ToolError("naoResolveu", valor=target) from None
        addresses = [ipaddress.ip_address(str(info[4][0]).split("%")[0]) for info in infos]
        # Todos os endereços do nome passam pela conferência, não só o usado: um nome com um IP
        # público e o ::1 não serve para chegar ao próprio servidor.
        for address in addresses:
            if forbidden(address):
                raise ToolError("alvoProibido", valor=str(address)) from None
        addresses.sort(key=lambda a: a.version)
        ip = addresses[0]
    if family in ("4", "6") and ip.version != int(family):
        raise ToolError("versaoErrada", versao=family)
    if forbidden(ip):
        raise ToolError("alvoProibido", valor=str(ip))
    return ip, target


def _int(text: str, default: int, low: int, high: int) -> int:
    number = digits(text, 6)
    return default if number is None else min(max(number, low), high)


@dataclass(frozen=True)
class Command:
    argv: list[str]
    title: str  # a linha de cima da saída: o comando, como se fosse digitado


def ping(ip: IP, count: str = "", size: str = "", dont_fragment: bool = False) -> Command:
    n = _int(count, 4, 1, 20)
    payload = _int(size, 56, 0, 8972)
    argv = ["ping", f"-{ip.version}", "-n", "-O", "-W", "2", "-c", str(n), "-s", str(payload)]
    if dont_fragment:
        argv += ["-M", "do"]
    return Command([*argv, "--", str(ip)], " ".join([*argv, str(ip)]))


def traceroute(ip: IP, hops: str = "", names: bool = False, method: str = "icmp") -> Command:
    argv = ["traceroute", f"-{ip.version}", "-w", "2", "-q", "3", "-m", str(_int(hops, 30, 1, 64))]
    if method == "icmp":
        argv.append("-I")
    if not names:
        argv.append("-n")
    return Command([*argv, "--", str(ip)], " ".join([*argv, str(ip)]))


def mtr(ip: IP, cycles: str = "", names: bool = False) -> Command:
    argv = ["mtr", f"-{ip.version}", "--report", "--report-wide", "--aslookup"]
    argv += ["-c", str(_int(cycles, 10, 1, 30)), "-m", "30"]
    if not names:
        argv.append("-n")
    return Command([*argv, "--", str(ip)], " ".join([*argv, str(ip)]))


def check_free(user_id: int) -> None:
    """ToolError se a pessoa já tem um diagnóstico rodando, ou se o processo está cheio."""
    if user_id in _running:
        raise ToolError("jaRodando")
    if _slots.locked():
        raise ToolError("ocupado")


@asynccontextmanager
async def slot(user_id: int) -> AsyncIterator[None]:
    """Uma execução por pessoa por vez (neste processo), e no máximo 8 no processo."""
    check_free(user_id)
    _running.add(user_id)
    try:
        async with _slots:
            yield
    finally:
        _running.discard(user_id)


async def run(command: Command, seconds: float = TIMEOUT) -> AsyncIterator[str]:
    """As linhas da saída (a de erros junto), até o fim do comando; passado o prazo, encerra o
    processo e levanta TimeoutError. Se quem pediu sai (o gerador é fechado), também encerra."""
    proc = await asyncio.create_subprocess_exec(
        *command.argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    stdout = proc.stdout
    if stdout is None:  # não acontece: PIPE acima
        return
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    try:
        while True:
            line = await asyncio.wait_for(stdout.readline(), max(deadline - loop.time(), 0))
            if not line:
                await proc.wait()
                return
            yield line.decode("utf-8", "replace")
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
