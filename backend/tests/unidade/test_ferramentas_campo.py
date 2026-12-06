"""Ferramentas de campo da tela Ferramentas (modules/tools/field.py)."""

from pathlib import Path

import pytest

from chamados.modules.tools import field
from chamados.modules.tools.ipcalc import ToolError


def test_mac_em_qualquer_formato(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "oui.csv").write_text(
        "Registry,Assignment,Organization Name,Organization Address\n"
        'MA-L,F4F5E8,"Google, Inc.",x\nMA-L,001122,CIMSYS Inc,y\n'
    )
    (tmp_path / "oui36.csv").write_text(
        "Registry,Assignment,Organization Name,Organization Address\nMA-S,001122334,Pequena,z\n"
    )
    original = field._vendors.__wrapped__
    monkeypatch.setattr(field, "_vendors", lambda: original(tmp_path))
    google, cisco, local, prefixo, ruim = field.macs(
        "f4f5e8123456\n0011.2233.4455\nDA-A1-19-00-00-01\nF4:F5:E8\nxyz"
    )
    assert google.vendor == "Google, Inc." and not google.local and not google.multicast
    assert dict(google.formats) == {
        "doisPontos": "F4:F5:E8:12:34:56",
        "hifen": "F4-F5-E8-12-34-56",
        "cisco": "f4f5.e812.3456",
        "huawei": "f4f5-e812-3456",
        "semSeparador": "f4f5e8123456",
    }
    assert google.link_local == "fe80::f6f5:e8ff:fe12:3456"
    assert cisco.vendor == "Pequena"  # o bloco mais específico (MA-S) ganha do MA-L
    assert local.local and local.vendor is None
    assert prefixo.vendor == "Google, Inc." and not prefixo.formats
    assert ruim.digits is None
    with pytest.raises(ToolError, match="vazio"):
        field.macs(" ")


def test_potencia_e_faixa_do_sinal() -> None:
    p = field.power("-21,5", "dbm")
    assert round(p.mw, 5) == 0.00708 and p.level == "bom"
    assert round(field.power("1", "mw").dbm, 2) == 0
    assert round(field.power("1", "uw").dbm, 2) == -30 and field.power("1", "uw").level == "ruim"
    assert field.power("-5", "dbm").level == "saturado"
    assert field.power("-26", "dbm").level == "limite"
    with pytest.raises(ToolError, match="positivo"):
        field.power("0", "mw")
    with pytest.raises(ToolError, match="numeroInvalido"):
        field.power("abc", "dbm")


def test_orcamento_optico() -> None:
    r = field.budget("+3", "2", "0,35", ["1x8", "10/90:10", ""], "4", "0,5", "4", "0,1", "")
    assert [(k, round(perda, 2)) for k, _, perda in r.items] == [
        ("fibra", 0.7),
        ("splitter", 10.5),
        ("splitter", 10.8),
        ("conectores", 2.0),
        ("emendas", 0.4),
    ]
    assert round(r.total, 2) == 24.4 and round(r.rx, 2) == -21.4 and r.level == "bom"
    with pytest.raises(ToolError):
        field.budget("3", "-1", "0.35", [], "", "", "", "", "")


def test_mtu_e_mss() -> None:
    r = field.mtu("1500", True, "1", "", "")
    assert (r.mtu, r.mss4, r.mss6, r.ping_payload) == (1488, 1448, 1428, 1460)
    assert field.mtu("", False, "", "2", "gre").mtu == 1468
    with pytest.raises(ToolError, match="mtuPequeno"):
        field.mtu("100", True, "", "", "wireguard6")
