"""Ferramentas de campo da tela Ferramentas: fabricante e formatos de um MAC, orçamento óptico do
GPON, dBm ↔ mW com a faixa do sinal da ONU, e MTU/MSS dos encapsulamentos. Sem banco e sem rede;
o fabricante vem da base do IEEE do pacote `ieee-data` (install.sh)."""

import csv
import math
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


# --- números com vírgula -----------------------------------------------------------------------


def number(text: str, *, minimum: float | None = None) -> float:
    """Número digitado com vírgula ou ponto (e o sinal de +): ToolError("numeroInvalido")."""
    clean = text.strip().replace(" ", "").replace(",", ".").removeprefix("+")
    try:
        value = float(clean)
    except ValueError:
        raise ToolError("numeroInvalido", valor=text.strip()) from None
    if not math.isfinite(value) or (minimum is not None and value < minimum):
        raise ToolError("numeroInvalido", valor=text.strip())
    return value


# --- sinal da ONU e dBm ↔ mW ------------------------------------------------------------------

# Faixas usuais da potência recebida numa ONU GPON (dBm): acima de -8 satura; de -8 a -25 é bom;
# até -28, no limite da sensibilidade; abaixo, ruim (perde o sincronismo).
SATURATED, GOOD, LIMIT = -8.0, -25.0, -28.0


def signal_level(dbm: float) -> str:
    """ferramentas.sinal.<chave>: saturado, bom, limite ou ruim."""
    if dbm > SATURATED:
        return "saturado"
    if dbm >= GOOD:
        return "bom"
    if dbm >= LIMIT:
        return "limite"
    return "ruim"


@dataclass(frozen=True)
class Power:
    dbm: float
    mw: float
    level: str


def power(value_text: str, unit: str) -> Power:
    """A potência em dBm, mW ou µW nas três unidades, e a faixa do sinal da ONU."""
    if unit == "dbm":
        dbm = number(value_text)
    else:
        mw = number(value_text)
        if mw <= 0:
            raise ToolError("positivo")
        dbm = 10 * math.log10(mw / 1000 if unit == "uw" else mw)
    try:
        mw = 10 ** (dbm / 10)
    except OverflowError:  # muito acima de qualquer equipamento
        raise ToolError("numeroInvalido", valor=value_text.strip()) from None
    return Power(dbm, mw, signal_level(dbm))


# --- orçamento óptico --------------------------------------------------------------------------

# Perda de inserção típica (dB) dos splitters. Balanceados (PLC): 1:N. Desbalanceados (FBT): as
# duas saídas, a menor e a maior. Valores de referência: o da ficha do fabricante vale mais.
BALANCED = {"1x2": 3.7, "1x4": 7.3, "1x8": 10.5, "1x16": 13.7, "1x32": 17.1, "1x64": 20.5}
UNBALANCED = {
    "1/99": (20.5, 0.3),
    "2/98": (17.5, 0.35),
    "5/95": (14.0, 0.4),
    "10/90": (10.8, 0.7),
    "15/85": (9.0, 1.0),
    "20/80": (7.6, 1.2),
    "25/75": (6.6, 1.5),
    "30/70": (5.7, 1.9),
    "35/65": (5.0, 2.2),
    "40/60": (4.4, 2.6),
    "45/55": (3.9, 3.0),
    "50/50": (3.4, 3.4),
}


def splitter_options() -> list[tuple[str, str, float]]:
    """(valor do campo, nome, perda): os balanceados e cada saída dos desbalanceados."""
    out = [(key, key.replace("x", ":"), loss) for key, loss in BALANCED.items()]
    for key, (small, big) in UNBALANCED.items():
        low, high = key.split("/")
        out.append((f"{key}:{low}", f"{key} · {low}%", small))
        out.append((f"{key}:{high}", f"{key} · {high}%", big))
    return out


SPLITTERS = {value: (name, loss) for value, name, loss in splitter_options()}


@dataclass(frozen=True)
class Budget:
    tx: float
    items: list[tuple[str, str, float]]  # (chave do item, detalhe, perda em dB)
    total: float
    rx: float
    level: str


# Os valores que a tela do orçamento já traz preenchidos; um link sem eles calcula com os mesmos.
BUDGET_DEFAULTS = {
    "atenuacao": "0,35",
    "conectores": "4",
    "perdaConector": "0,5",
    "emendas": "4",
    "perdaEmenda": "0,1",
}


def budget(
    tx_text: str,
    km_text: str,
    attenuation_text: str,
    splitters: list[str],
    connectors_text: str,
    connector_loss_text: str,
    splices_text: str,
    splice_loss_text: str,
    other_text: str,
) -> Budget:
    """O sinal que deve chegar à ONU: a potência da OLT menos a fibra, os splitters, os conectores,
    as emendas e outras perdas."""
    tx = number(tx_text)
    km = number(km_text or "0", minimum=0)
    attenuation = number(attenuation_text or "0", minimum=0)
    connectors = number(connectors_text or "0", minimum=0)
    connector_loss = number(connector_loss_text or "0", minimum=0)
    splices = number(splices_text or "0", minimum=0)
    splice_loss = number(splice_loss_text or "0", minimum=0)
    other = number(other_text or "0", minimum=0)
    items: list[tuple[str, str, float]] = []
    if km:
        items.append(("fibra", f"{km:g} km × {attenuation:g} dB/km", km * attenuation))
    for value in splitters:
        if value in SPLITTERS:
            name, loss = SPLITTERS[value]
            items.append(("splitter", name, loss))
    if connectors:
        items.append(
            ("conectores", f"{connectors:g} × {connector_loss:g} dB", connectors * connector_loss)
        )
    if splices:
        items.append(("emendas", f"{splices:g} × {splice_loss:g} dB", splices * splice_loss))
    if other:
        items.append(("outras", "", other))
    total = sum(loss for _, _, loss in items)
    rx = tx - total
    return Budget(tx, items, total, rx, signal_level(rx))


# --- MTU e MSS ---------------------------------------------------------------------------------

# Bytes que cada encapsulamento tira do MTU do enlace.
OVERHEAD = {
    "pppoe": 8,
    "vlan": 4,
    "mpls": 4,
    "gre": 24,
    "ipip": 20,
    "eoip": 42,
    "vxlan": 50,
    "l2tp": 40,
    "wireguard4": 60,
    "wireguard6": 80,
}
TUNNELS = ("gre", "ipip", "eoip", "vxlan", "l2tp", "wireguard4", "wireguard6")


@dataclass(frozen=True)
class Mtu:
    link: int
    items: list[tuple[str, int, int]]  # (encapsulamento, quantidade, bytes)
    mtu: int
    mss4: int
    mss6: int
    ping_payload: int  # o tamanho do ping sem fragmentar (MTU - 28 do IPv4 e do ICMP)


def mtu(link_text: str, pppoe: bool, vlans_text: str, labels_text: str, tunnel: str) -> Mtu:
    link = int(number(link_text or "1500", minimum=68))
    vlans = int(number(vlans_text or "0", minimum=0))
    labels = int(number(labels_text or "0", minimum=0))
    items = []
    if pppoe:
        items.append(("pppoe", 1, OVERHEAD["pppoe"]))
    if vlans:
        items.append(("vlan", vlans, OVERHEAD["vlan"] * vlans))
    if labels:
        items.append(("mpls", labels, OVERHEAD["mpls"] * labels))
    if tunnel in TUNNELS:
        items.append((tunnel, 1, OVERHEAD[tunnel]))
    result = link - sum(size for _, _, size in items)
    if result < 68:
        raise ToolError("mtuPequeno")
    return Mtu(link, items, result, result - 40, result - 60, result - 28)
