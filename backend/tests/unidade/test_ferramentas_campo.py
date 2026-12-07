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
