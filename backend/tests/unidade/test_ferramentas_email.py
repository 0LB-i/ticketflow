"""E-mail do domínio da tela Ferramentas (modules/tools/mail.py): MX com o PTR, SPF com as consultas
contadas, DMARC e DKIM. Sem rede: o DNS é trocado por respostas prontas."""

import asyncio
import base64

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from chamados.modules.tools import lookup, mail
from chamados.modules.tools.ipcalc import ToolError
from chamados.modules.tools.lookup import Answer


def _chave(bits: int) -> str:
    chave = rsa.generate_private_key(public_exponent=65537, key_size=bits).public_key()
    return base64.b64encode(
        chave.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    ).decode()


def _dns(
    monkeypatch: pytest.MonkeyPatch,
    registros: dict[tuple[str, str], list[str] | str],
) -> None:
    """(nome, tipo) → os registros, ou a situação ("vazio", "tempo"); o resto não existe."""

    async def query(name: str, rtype: str, server: str = "") -> Answer:
        pronto = registros.get((name, rtype), "nxdomain")
        if isinstance(pronto, str):
            return Answer(server, pronto)
        return Answer(server, "ok", pronto, 60)

    async def txt(name: str) -> tuple[str, list[str]]:
        pronto = registros.get((name, "TXT"), "nxdomain")
        return (pronto, []) if isinstance(pronto, str) else ("ok", pronto)

    monkeypatch.setattr(lookup, "query", query)
    monkeypatch.setattr(lookup, "txt", txt)


def test_aponta_o_que_esta_errado(monkeypatch: pytest.MonkeyPatch) -> None:
    _dns(
        monkeypatch,
        {
            ("exemplo.com.br", "MX"): ["10 mx.exemplo.com.br.", "20 alias.exemplo.com.br."],
            ("mx.exemplo.com.br", "A"): ["177.10.20.30"],
            # O reverso existe, mas o nome dele não volta para o IP.
            ("30.20.10.177.in-addr.arpa.", "PTR"): ["outro.provedor.net."],
            ("outro.provedor.net", "A"): ["1.2.3.4"],
            ("alias.exemplo.com.br", "CNAME"): ["mx.exemplo.com.br."],
            ("alias.exemplo.com.br", "A"): ["177.10.20.30"],
            ("exemplo.com.br", "TXT"): [
                "google-site-verification=abc",
                "v=spf1 include:a.exemplo.net ip4:177.10.20.0/24 ?all",
            ],
            # 1 + (1 + 10) consultas: passa das 10.
            ("a.exemplo.net", "TXT"): ["v=spf1 include:quebrado.net" + " mx a" * 5 + " -all"],
            ("_dmarc.exemplo.com.br", "TXT"): ["v=DMARC1; p=none"],
            ("s1._domainkey.exemplo.com.br", "TXT"): [f"v=DKIM1; k=rsa; p={_chave(1024)}"],
            ("s3._domainkey.exemplo.com.br", "TXT"): ["v=DKIM1; p="],
        },
    )
    r = asyncio.run(mail.check("Fulano@Exemplo.com.br.", "s1, s2 s3"))
    assert r.domain == "exemplo.com.br"
    assert [(m.preference, m.host) for m in r.mx] == [
        (10, "mx.exemplo.com.br"),
        (20, "alias.exemplo.com.br"),
    ]
    assert r.mx[0].ips == [mail.MxIp("177.10.20.30", "outro.provedor.net", False)]
    assert r.spf is not None and r.spf.lookups == 12
    assert [(i.name, i.depth, i.record is None) for i in r.spf.includes] == [
        ("a.exemplo.net", 1, False),
        ("quebrado.net", 2, True),
    ]
    assert r.policy == "none"
    assert [(d.selector, d.bits) for d in r.dkim] == [("s1", 1024), ("s2", None), ("s3", None)]
    problemas = [(p.level, p.key) for p in r.problems]
    # Os erros primeiro.
    assert problemas == [
        ("erro", "spfIncludeQuebrado"),
        ("erro", "spfConsultas"),
        ("erro", "dkimNaoAchou"),
        ("erro", "dkimRevogada"),
        ("aviso", "ptrNaoConfere"),
        ("aviso", "mxCname"),
        ("aviso", "ptrNaoConfere"),
        ("aviso", "spfNeutro"),
        ("aviso", "dmarcNone"),
        ("aviso", "dmarcSemRua"),
        ("aviso", "dkimCurta"),
    ]
    assert r.errors == 4 and r.warnings == 7


def test_tudo_certo_e_o_que_falta(monkeypatch: pytest.MonkeyPatch) -> None:
    registros: dict[tuple[str, str], list[str] | str] = {
        ("exemplo.com.br", "MX"): ["10 mx.exemplo.com.br."],
        ("mx.exemplo.com.br", "A"): ["177.10.20.30"],
        ("30.20.10.177.in-addr.arpa.", "PTR"): ["mx.exemplo.com.br."],
        ("exemplo.com.br", "TXT"): ["v=spf1 mx -all"],
        ("_dmarc.exemplo.com.br", "TXT"): ["v=DMARC1; p=reject; rua=mailto:d@exemplo.com.br"],
        ("s1._domainkey.exemplo.com.br", "TXT"): [f"v=DKIM1; p={_chave(2048)}"],
    }
    _dns(monkeypatch, registros)
    r = asyncio.run(mail.check("exemplo.com.br", "s1"))
    assert r.problems == [] and r.spf is not None and r.spf.lookups == 1
    assert r.dkim[0].bits == 2048 and r.policy == "reject"

    # Sem nada: sem MX e sem SPF são erros; sem DMARC, aviso.
    registros.clear()
    registros[("exemplo.com.br", "MX")] = "vazio"
    r = asyncio.run(mail.check("exemplo.com.br"))
    assert [p.key for p in r.problems] == ["semMx", "semSpf", "semDmarc"]

    # O DNS que não responde não vira "não tem".
    registros[("exemplo.com.br", "TXT")] = "tempo"
    r = asyncio.run(mail.check("exemplo.com.br"))
    assert [(p.key, p.values) for p in r.problems if p.key == "semResposta"] == [
        ("semResposta", {"nome": "exemplo.com.br", "tipo": "TXT"})
    ]
    assert "semSpf" not in [p.key for p in r.problems]

    registros[("exemplo.com.br", "MX")] = "nxdomain"
    with pytest.raises(ToolError, match="naoResolveu"):
        asyncio.run(mail.check("exemplo.com.br"))


def test_txt_junta_os_pedacos(monkeypatch: pytest.MonkeyPatch) -> None:
    """Um TXT grande (SPF, chave DKIM) chega em pedaços de até 255 bytes."""

    class Txt:
        strings = (b"v=spf1 include:_spf.google.com ", b"-all")

    async def resolve(name: str, rtype: str, server: str = "") -> list[Txt] | str:
        return [Txt()] if name == "exemplo.com.br" else "vazio"

    monkeypatch.setattr(lookup, "_resolve", resolve)
    assert asyncio.run(lookup.txt("exemplo.com.br")) == (
        "ok",
        ["v=spf1 include:_spf.google.com -all"],
    )
    assert asyncio.run(lookup.txt("x.com.br")) == ("vazio", [])


def test_termos_do_spf() -> None:
    assert mail._terms("v=spf1 +a:x.com/24 -ip4:1.2.3.4 redirect=_spf.x.com ~all") == [
        ("+", "a", "x.com/24"),
        ("-", "ip4", "1.2.3.4"),
        ("+", "redirect", "_spf.x.com"),
        ("~", "all", ""),
    ]
    assert mail._is_spf("V=SPF1 -all") and not mail._is_spf("v=spf10")


def test_entradas() -> None:
    assert mail.parse_selectors(" s1, s2;s1  google ") == ["s1", "s2", "google"]
    with pytest.raises(ToolError, match="seletorInvalido"):
        mail.parse_selectors("s1/x")
    with pytest.raises(ToolError, match="muitosSeletores"):
        mail.parse_selectors("a b c d e f")
    for texto in ("177.10.20.30", "exemplo", "a b.com"):
        with pytest.raises(ToolError, match="dominioInvalido"):
            lookup.parse_domain(texto)
    assert mail.tags("v=DMARC1; P = reject ;rua=mailto:x@y") == {
        "v": "DMARC1",
        "p": "reject",
        "rua": "mailto:x@y",
    }
