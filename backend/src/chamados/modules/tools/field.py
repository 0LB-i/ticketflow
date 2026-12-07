"""Ferramentas de campo da tela Ferramentas: fabricante e formatos de um MAC. Sem banco e sem
rede; o fabricante vem da base do IEEE do pacote `ieee-data` (install.sh)."""

import csv
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from chamados.modules.tools.ipcalc import MAX_LINES, ToolError

IEEE_DATA = Path("/usr/share/ieee-data")
# Os blocos do IEEE: grande (24 bits), médio (28) e pequeno (36), em dígitos hexadecimais.
IEEE_FILES = (("oui.csv", 6), ("mam.csv", 7), ("oui36.csv", 9))


# --- MAC ---------------------------------------------------------------------------------------


@cache
def _vendors(base: Path = IEEE_DATA) -> dict[str, str]:
    """Prefixo em hexadecimal maiúsculo → organização. Vazio se o pacote não estiver instalado."""
    out: dict[str, str] = {}
    for name, _ in IEEE_FILES:
        path = base / name
        if not path.exists():
            continue
        with path.open(encoding="utf-8", errors="replace", newline="") as f:
            for row in csv.DictReader(f):
                out[row["Assignment"].strip().upper()] = row["Organization Name"].strip()
    return out


def vendor_base_ok() -> bool:
    return bool(_vendors())


def vendor(digits: str) -> str | None:
    """A organização do bloco mais específico que contém o MAC (`digits`: 12 hex maiúsculos)."""
    table = _vendors()
    for _, size in reversed(IEEE_FILES):
        if name := table.get(digits[:size]):
            return name
    return None


@dataclass(frozen=True)
class MacInfo:
    text: str
    digits: str | None  # None: inválido
    vendor: str | None = None
    formats: tuple[tuple[str, str], ...] = ()  # (chave do formato, MAC)
    multicast: bool = False
    local: bool = False  # administrado localmente: aleatório (celular) ou definido à mão
    link_local: str | None = None  # o IPv6 link-local do EUI-64


def _mac(text: str) -> MacInfo:
    digits = re.sub(r"[\s:.\-]", "", text).upper()
    if not re.fullmatch(r"[0-9A-F]{12}|[0-9A-F]{6}", digits):
        return MacInfo(text, None)
    if len(digits) == 6:  # só o prefixo do fabricante
        return MacInfo(text, digits, vendor(digits + "000000"))
    pairs = [digits[i : i + 2] for i in range(0, 12, 2)]
    low = digits.lower()
    first = int(pairs[0], 16)
    eui = f"{first ^ 0x02:02x}{low[2:6]}fffe{low[6:]}"
    groups = [eui[i : i + 4].lstrip("0") or "0" for i in range(0, 16, 4)]
    return MacInfo(
        text,
        digits,
        vendor(digits),
        (
            ("doisPontos", ":".join(pairs)),
            ("hifen", "-".join(pairs)),
            ("cisco", ".".join(low[i : i + 4] for i in range(0, 12, 4))),
            ("huawei", "-".join(low[i : i + 4] for i in range(0, 12, 4))),
            ("semSeparador", low),
        ),
        multicast=bool(first & 0x01),
        local=bool(first & 0x02),
        link_local="fe80::" + ":".join(groups),
    )


def macs(text: str) -> list[MacInfo]:
    """Cada MAC (um por linha, em qualquer formato) com o fabricante e os outros formatos."""
    lines = [line.strip() for line in re.split(r"[\n,;]+", text) if line.strip()][:MAX_LINES]
    if not lines:
        raise ToolError("vazio")
    return [_mac(line) for line in lines]
