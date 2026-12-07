"""Ferramentas (/ferramentas): a tela de todos os usuários (menos o papel Cliente) e os links, os
da empresa (só quem tem admin.settings cadastra) e os de cada pessoa."""

import ipaddress
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from chamados.modules.tools import lookup, network, probes, registry
from chamados.modules.tools.models import ToolLink
from chamados.web import tools
from tests.api.test_papel_cliente import usuario_cliente
from tests.conftest import criar_cliente, criar_usuario, entrar, outra_sessao, token_csrf

URL = "/ferramentas"


def _links(db: Session) -> list[tuple[str, str, str | None, bool]]:
    db.expire_all()
    return [
        (x.title, x.url, x.category, x.owner_id is None)
        for x in db.scalars(select(ToolLink).order_by(ToolLink.id))
    ]


def test_tela_aberta_a_todos_menos_ao_cliente(client: TestClient, db: Session) -> None:
    r = client.get(URL, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")

    criar_usuario(db, "ana@x.com")
    entrar(client, "ana@x.com")
    r = client.get(URL)
    assert r.status_code == 200
    assert 'href="/ferramentas"' in r.text  # o item do menu
    # O filtro da lista procura também pelas palavras-chave de cada ferramenta.
    assert 'data-palavras="dividir divisor vlsm' in r.text and "data-sem-ferramentas" in r.text
    assert "Ferramentas" in r.text and "Meus links" in r.text
    # Ferramenta desconhecida: abre a primeira.
    assert client.get(URL + "?f=nada").status_code == 200

    usuario_cliente(db, criar_cliente(db, "Empresa X", "11222333000181"))
    nav = outra_sessao(client)
    entrar(nav, "cli@x.com")
    r = nav.get(URL, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/painel"


def test_links_pessoais_e_da_empresa(client: TestClient, db: Session) -> None:
    criar_usuario(db, "adm@x.com", "admin", nome="Adm")
    criar_usuario(db, "ana@x.com", nome="Ana")
    entrar(client, "adm@x.com")
    token = token_csrf(client)

    # Da empresa (admin.settings): o esquema é opcional e vira https.
    dados = {"csrf_token": token, "tipo": "empresa", "title": "Painel OLT", "url": "olt.local/x"}
    r = client.post(URL + "/links", data={**dados, "category": "Rede"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/ferramentas?f=links"
    r = client.post(URL + "/links", data={**dados, "title": "", "url": "javascript:alert(1)"})
    assert r.status_code == 422 and "Escreva o nome do link" in r.text
    r = client.post(URL + "/links", data={**dados, "url": "javascript:alert(1)"})
    assert r.status_code == 422 and "Endereço inválido" in r.text
    assert 'value="javascript:alert(1)"' in r.text  # o que foi digitado continua no painel
    assert _links(db) == [("Painel OLT", "https://olt.local/x", "Rede", True)]

    # Quem não tem admin.settings: cria só os seus e não mexe nos da empresa.
    ana = outra_sessao(client)
    entrar(ana, "ana@x.com")
    ta = token_csrf(ana)
    r = ana.post(URL + "/links", data={**dados, "csrf_token": ta})
    assert r.status_code == 403
    novo = {"csrf_token": ta, "tipo": "meu", "title": "Speedtest", "url": "https://speedtest.net"}
    assert ana.post(URL + "/links", data=novo, follow_redirects=False).status_code == 303
    empresa, meu = db.scalars(select(ToolLink).order_by(ToolLink.id)).all()
    # Editar o da empresa sem a permissão: volta à lista com o aviso (o painel não reabre).
    r = ana.post(URL + "/links", data={**novo, "id": str(empresa.id), "title": "X"})
    assert "Você não tem permissão para esta ação." in r.text and 'id="painel-titulo"' not in r.text
    assert _links(db)[0][0] == "Painel OLT"
    r = ana.post(
        f"{URL}/links/{empresa.id}/apagar", data={"csrf_token": ta}, follow_redirects=False
    )
    assert r.status_code == 303 and len(_links(db)) == 2

    # Ana vê os dois, sem o lápis no da empresa; o admin não vê o link pessoal de Ana.
    r = ana.get(URL + "?f=links")
    assert "Painel OLT" in r.text and "Speedtest" in r.text
    assert f"editar={empresa.id}" not in r.text and f"editar={meu.id}" in r.text
    r = client.get(URL + "?f=links")
    assert "Painel OLT" in r.text and "Speedtest" not in r.text
    r = client.post(URL + "/links", data={**dados, "id": str(meu.id)}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/ferramentas?f=links"
    # O id do painel com outros algarismos não quebra a tela.
    assert client.get(URL + "?f=links&editar=²").status_code == 200

    # Editar e apagar o próprio.
    r = ana.get(f"{URL}?f=links&editar={meu.id}")
    assert 'value="Speedtest"' in r.text and "data-confirma" not in r.text
    # Apagar o da empresa pede confirmação; o pessoal, não.
    r = client.get(f"{URL}?f=links&editar={empresa.id}")
    assert 'data-confirma="Apagar o link “Painel OLT” da empresa?' in r.text
    editado = {**novo, "id": str(meu.id), "title": "Speedtest Ookla"}
    assert ana.post(URL + "/links", data=editado, follow_redirects=False).status_code == 303
    assert _links(db)[1][0] == "Speedtest Ookla"
    r = ana.post(f"{URL}/links/{meu.id}/apagar", data={"csrf_token": ta}, follow_redirects=False)
    assert r.status_code == 303
    assert _links(db) == [("Painel OLT", "https://olt.local/x", "Rede", True)]


def test_calculadoras_de_ip(client: TestClient, db: Session) -> None:
    criar_usuario(db, "ana@x.com")
    entrar(client, "ana@x.com")

    # Reverso: o nome de cada IP partido na zona escolhida, e os nomes completos para copiar.
    r = client.get(URL + "?f=reverso&ips=177.10.20.30%0A2804:abc::/30%0Axx&zona6=32")
    assert (
        ">30.20.10.177.in-addr.arpa.</td>" in r.text and ">20.10.177.in-addr.arpa.</td>" in r.text
    )
    assert ">30</td>" in r.text and r.text.count("É a zona do reverso do bloco.") == 4
    assert r.text.count(".b.a.0.4.0.8.2.ip6.arpa.</td>") == 4 and "Inválido" in r.text
    assert '<option value="32" selected>/32</option>' in r.text and 'id="reversos"' in r.text
    r = client.get(URL + "?f=reverso&ips=177.10.20.30&zona4=20")
    assert "Zona do reverso inválida: 20" in r.text

    # Sem nada digitado: só o formulário. Os campos vão na URL, e o resultado sai na página.
    r = client.get(URL + "?f=calculadora")
    assert r.status_code == 200 and 'name="ip"' in r.text and "192.168.10.0/26" not in r.text
    r = client.get(URL + "?f=calculadora&versao=4&ip=192.168.10.37/26")
    assert "192.168.10.0/26" in r.text and "192.168.10.62" in r.text and "Privado" in r.text
    assert 'value="192.168.10.37/26"' in r.text
    r = client.get(URL + "?f=calculadora&ip=999.1.1.1")
    assert "Endereço ou bloco inválido: 999.1.1.1" in r.text

    casos = {
        "calculadora": ("versao=6&ip=2804:abcd::1/56", "Blocos /64"),
        "tipoIp": ("ips=100.64.0.1", "CGNAT"),
        "mascara": ("mascara=255.255.255.224", 'aria-current="true"'),
        "subRedes": ("rede=10.0.0.0/24&prefixo=26", "10.0.0.192/26"),
        "pertence": ("blocos=10.0.0.0/25%0A10.0.0.128/25&ips=10.0.0.200", "10.0.0.0/24"),
        "reverso": (
            "ips=177.10.20.30&zona4=16",
            '<td class="px-3 py-2 font-mono text-sm break-all select-all">30.20</td>',
        ),
        "subRedes&modo=delegacao": (
            "rede=2804:abcd::/32&tamanho=56&quantos=2",
            "2804:abcd:0:100::/56",
        ),
        "faixa": ("faixa=10.0.0.1-3", "10.0.0.3"),
    }
    for tool, (query, esperado) in casos.items():
        r = client.get(f"{URL}?f={tool}&{query}")
        assert r.status_code == 200 and esperado in r.text, tool
    # Sem versão (Automático), pelo endereço digitado.
    assert "Blocos /64" in client.get(URL + "?f=calculadora&ip=2804:abcd::1/56").text
    assert "192.168.10.63" in client.get(URL + "?f=calculadora&ip=192.168.10.37/26").text
    # Com o campo do modo ainda vazio, nem resultado nem erro.
    r = client.get(URL + "?f=subRedes&modo=iguais&rede=10.0.0.0/24&prefixo=")
    assert 'role="alert"' not in r.text and "10.0.0.0/26" not in r.text
    r = client.get(URL + "?f=subRedes&modo=hosts&rede=10.0.0.0/24")
    assert 'role="alert"' not in r.text
    # A versão errada para o endereço, e os endereços de quando eram duas calculadoras.
    r = client.get(URL + "?f=calculadora&versao=4&ip=2804::1/64")
    assert "Use um endereço IPv4." in r.text
    r = client.get(URL + "?f=ipv6&ip=2804:abcd::1/56")
    assert "Blocos /64" in r.text and '<option value="6" selected>' in r.text
    # Algarismos que o int() recusa ("²") e números enormes: o aviso, não um erro 500.
    for query in (
        "mascara&mascara=²",
        "mascara&mascara=" + "0" * 5000,
        "subRedes&rede=10.0.0.0/8&prefixo=²",
    ):
        r = client.get(f"{URL}?f={query}")
        assert r.status_code == 200 and 'role="alert"' in r.text, query[:30]
    # Os endereços antigos: a delegação com o bloco em "prefixo" e o VLSM pelos hosts.
    r = client.get(URL + "?f=delegacao&prefixo=2804:abcd::/32&tamanho=56&quantos=2")
    assert "2804:abcd:0:100::/56" in r.text
    r = client.get(URL + "?f=subRedes&rede=10.0.0.0/24&hosts=100,20")
    assert "10.0.0.128/27" in r.text
    # O modo escolhe a divisão: por hosts é o VLSM.
    r = client.get(URL + "?f=subRedes&modo=hosts&rede=10.0.0.0/24&prefixo=26&hosts=100,20")
    assert "10.0.0.128/27" in r.text
    r = client.get(URL + "?f=delegacao")  # quando era uma ferramenta à parte
    assert 'id="modo-delegacao" name="modo" value="delegacao" checked' in r.text


def test_ferramentas_de_campo(client: TestClient, db: Session) -> None:
    criar_usuario(db, "ana@x.com")
    entrar(client, "ana@x.com")
    casos = {
        "mac": ("macs=00:11:22:33:44:55", "00-11-22-33-44-55"),
        "optico": (
            "tx=3&km=2&atenuacao=0,35&splitter1=1x16&conectores=2&perdaConector=0,5",
            "-12.80 dBm",  # com as 4 emendas padrão, que a tela mostra preenchidas
        ),
        "optico&modo=converter": ("valor=-30&unidade=dbm", "Sinal ruim"),
        "mtu": ("mtu=1500&pppoe=1&tunel=gre", "PPPoE (−8), GRE (−24)"),
    }
    for tool, (query, esperado) in casos.items():
        r = client.get(f"{URL}?f={tool}&{query}")
        assert r.status_code == 200 and esperado in r.text, tool
    # Um link só com a potência e a distância usa os padrões da tela: 3 − 3,5 − 2 − 0,4.
    assert "-2.90 dBm" in client.get(URL + "?f=optico&tx=3&km=10").text
    # Potência absurda no conversor: o aviso, não um erro 500.
    r = client.get(URL + "?f=optico&modo=converter&valor=4000")
    assert r.status_code == 200 and "Número inválido: 4000" in r.text
    # Sem nada na URL, o MTU abre com o PPPoE marcado; enviado sem ele, desmarcado.
    assert 'name="pppoe" value="1" checked' in client.get(URL + "?f=mtu").text
    assert 'name="pppoe" value="1" checked' not in client.get(URL + "?f=mtu&mtu=1500").text


def test_diagnostico_com_a_saida_aos_poucos(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    criar_usuario(db, "ana@x.com")
    entrar(client, "ana@x.com")
    r = client.get(URL + "?f=rota")
    assert 'action="/ferramentas/executar"' in r.text and "ferramentas.js" in r.text
    assert 'id="modo-ping" name="modo" value="ping" checked' in r.text
    # O endereço de quando o MTR era uma ferramenta à parte abre o mesmo item, no modo dele.
    r = client.get(URL + "?f=mtr")
    assert 'id="modo-mtr" name="modo" value="mtr" checked' in r.text
    token = token_csrf(client)

    # O comando de verdade não roda no teste: o printf faz as vezes do ping.
    monkeypatch.setitem(
        tools.STREAMS,
        "ping",
        lambda ip, p: network.Command(["printf", f"64 bytes from {ip}\\n"], "ping x"),
    )
    dados = {"csrf_token": token, "f": "rota", "modo": "ping", "alvo": "177.10.20.30"}
    r = client.post(URL + "/executar", data=dados)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    assert "$ ping x" in r.text and "64 bytes from 177.10.20.30" in r.text
    assert r.headers["x-accel-buffering"] == "no"

    r = client.post(URL + "/executar", data={**dados, "alvo": "127.0.0.1"})
    assert r.status_code == 422 and "não pode ser testado daqui: 127.0.0.1" in r.text
    r = client.post(URL + "/executar", data={**dados, "alvo": "1.1.1.1; rm -rf /"})
    assert r.status_code == 422 and "Alvo inválido" in r.text
    assert client.post(URL + "/executar", data={**dados, "f": "nada"}).status_code == 404
    assert client.post(URL + "/executar", data={**dados, "modo": "nada"}).status_code == 404
    assert client.post(URL + "/executar", data={**dados, "csrf_token": "x"}).status_code == 403


def test_consultas_dns_e_testes_por_post(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    criar_usuario(db, "ana@x.com")
    entrar(client, "ana@x.com")

    async def responde(name: str, rtype: str, server: str = "") -> lookup.Answer:
        return lookup.Answer(server, "ok", ["200.160.2.3"], 300, 12)

    monkeypatch.setattr(lookup, "query", responde)
    r = client.get(URL + "?f=dns&nome=registro.br&tipo=A&resolvedor=1.1.1.1")
    assert "200.160.2.3" in r.text and "registro.br, tipo A" in r.text and "Cloudflare" in r.text
    r = client.get(URL + "?f=dns&modo=comparar&nome=registro.br&extras=10.0.0.53")
    assert r.text.count("200.160.2.3") == 2 + len(lookup.PUBLIC)
    r = client.get(URL + "?f=resolvedores")  # quando eram duas ferramentas
    assert 'id="modo-comparar" name="modo" value="comparar" checked' in r.text
    r = client.get(URL + "?f=rbl&ip=177.10.20.30")
    assert "Spamhaus ZEN" in r.text and "Listado" in r.text

    # Porta e HTTP só por POST, com o CSRF: pela URL, só o formulário.
    chamadas: list[str] = []

    async def portas(p: Mapping[str, str]) -> tuple[Any, str, list[probes.PortResult]]:
        chamadas.append(p["alvo"])
        return (
            ipaddress.ip_address("177.10.20.30"),
            p["alvo"],
            [probes.PortResult(8291, "tcp", "aberta", 9)],
        )

    monkeypatch.setitem(tools.PROBES, "porta", ("alvo", portas))
    r = client.get(URL + "?f=porta&alvo=177.10.20.30&portas=8291")
    assert r.status_code == 200 and chamadas == [] and 'action="/ferramentas/testar"' in r.text
    dados = {
        "csrf_token": token_csrf(client),
        "f": "porta",
        "alvo": "cpe.cliente",
        "portas": "8291",
    }
    r = client.post(URL + "/testar", data=dados)
    assert r.status_code == 200 and chamadas == ["cpe.cliente"] and "Winbox" in r.text
    assert 'data-preenche-portas="22, 8291, 8728, 8729"' in r.text
    assert 'value="cpe.cliente"' in r.text
    assert client.post(URL + "/testar", data={**dados, "csrf_token": "x"}).status_code == 403
    assert client.post(URL + "/testar", data={**dados, "f": "rota"}).status_code == 404

    async def http(p: Mapping[str, str]) -> probes.HttpCheck:
        cert = probes.Certificate(
            "commonName=exemplo.com.br",
            "organizationName=Let's Encrypt",
            ["exemplo.com.br"],
            datetime(2026, 11, 1, tzinfo=UTC),
            datetime(2099, 1, 30, tzinfo=UTC),
        )
        return probes.HttpCheck(
            hops=[probes.Hop("https://exemplo.com.br", "200.1.1.1", 200, 80)],
            server="nginx",
            certificate=cert,
        )

    monkeypatch.setitem(tools.PROBES, "http", ("url", http))
    r = client.post(URL + "/testar", data={**dados, "f": "http", "url": "exemplo.com.br"})
    assert "nginx" in r.text and "Let&#39;s Encrypt" in r.text and "Vale por mais" in r.text


def test_whois_e_bgp_na_tela(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    criar_usuario(db, "ana@x.com")
    entrar(client, "ana@x.com")

    async def whois(recurso: str) -> registry.Rdap:
        contato = registry.Contact(["abuse"], "Abuso", ["abuse@x.com.br"], [])
        return registry.Rdap(
            "ip",
            "177.10.20.30",
            name="PROVEDOR-X",
            facts=[("pais", "BR")],
            contacts=[contato],
            events=[("registration", datetime(2013, 12, 2, tzinfo=UTC))],
            source="rdap.registro.br",
            raw="{}",
            asns=[("263432", "PROVEDOR X")],
            blocks=registry.AsnBlocks("263432", ["177.10.0.0/23", "177.10.1.0/24"], ["2804::/32"]),
        )

    async def bgp(recurso: str) -> registry.Routing:
        origem = registry.Origin("263432", "PROVEDOR X", "invalid")
        return registry.Routing("ip", "177.10.20.30", "177.10.20.0/24", [origem], 290, 300)

    monkeypatch.setattr(registry, "whois", whois)
    monkeypatch.setattr(registry, "bgp", bgp)
    r = client.get(URL + "?f=whois&recurso=177.10.20.30")
    assert "PROVEDOR-X" in r.text and "abuse@x.com.br" in r.text and "Abuso" in r.text
    assert "Registrado em" in r.text and "Pelo rdap.registro.br" in r.text
    assert "AS263432 · PROVEDOR X" in r.text and "Blocos anunciados pelo AS263432: 3" in r.text
    assert 'id="email-abuso" readonly value="abuse@x.com.br"' in r.text  # no topo, para copiar
    assert 'data-principal="recurso"' in r.text  # trocar o modo consulta de novo
    assert "177.10.1.0/24" in r.text and "2804::/32" in r.text
    r = client.get(URL + "?f=whois&modo=bgp&recurso=177.10.20.30")
    assert "177.10.20.0/24" in r.text and "290 de 300 coletores" in r.text
    assert "AS263432 · PROVEDOR X" in r.text
    assert "RPKI AS263432: inválido" in r.text
    r = client.get(URL + "?f=bgp")  # quando era uma ferramenta à parte
    assert 'id="modo-bgp" name="modo" value="bgp" checked' in r.text


def test_email_do_dominio_e_listas_negras_de_dominio(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    criar_usuario(db, "ana@x.com")
    entrar(client, "ana@x.com")
    registros = {
        ("exemplo.com.br", "MX"): ["10 mx.exemplo.com.br."],
        ("mx.exemplo.com.br", "A"): ["177.10.20.30"],
        ("exemplo.com.br", "TXT"): ["v=spf1 ip4:177.10.20.0/24 +all"],
        ("_dmarc.exemplo.com.br", "TXT"): ["v=DMARC1; p=quarantine; rua=mailto:d@exemplo.com.br"],
        ("2.0.0.127.bl.spamcop.net", "A"): ["127.0.0.2"],
        ("30.20.10.177.bl.spamcop.net", "A"): ["127.0.0.2"],
    }

    async def query(name: str, rtype: str, server: str = "") -> lookup.Answer:
        if (name, rtype) in registros:
            return lookup.Answer(server, "ok", registros[name, rtype], 60)
        return lookup.Answer(server, "nxdomain")

    async def txt(name: str) -> tuple[str, list[str]]:
        return ("ok", registros[name, "TXT"]) if (name, "TXT") in registros else ("nxdomain", [])

    monkeypatch.setattr(lookup, "query", query)
    monkeypatch.setattr(lookup, "txt", txt)
    r = client.get(URL + "?f=email&dominio=fulano@exemplo.com.br")
    assert r.status_code == 200 and "mx.exemplo.com.br" in r.text
    assert "O SPF termina em +all" in r.text  # o erro primeiro
    assert r.text.index("O SPF termina em +all") < r.text.index("não tem reverso (PTR)")
    assert "Erros: 1" in r.text and "Avisos: 1" in r.text
    assert "0 de 10 consultas DNS" in r.text and "Política: quarantine" in r.text
    assert "Para conferir o DKIM, digite o seletor" in r.text
    r = client.get(URL + "?f=email&dominio=exemplo.com.br&seletor=s/1")
    assert "Seletor inválido: s/1" in r.text

    # As listas negras de um domínio: o domínio e o IP do MX, cada um com as suas.
    r = client.get(URL + "?f=rbl&ip=exemplo.com.br")
    assert "Spamhaus DBL" in r.text and "MX mx.exemplo.com.br" in r.text
    assert "Listado em 1" in r.text  # o IP do MX no SpamCop
