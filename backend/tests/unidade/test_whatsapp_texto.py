"""O texto das mensagens do chat com a formatação do WhatsApp (web/whatsapp_text.py)."""

import time

import pytest

from chamados.web.whatsapp_text import highlight, whatsapp_text


@pytest.mark.parametrize(
    ("texto", "html"),
    [
        ("*negrito*", "<strong>negrito</strong>"),
        ("_itálico_ e ~riscado~", "<em>itálico</em> e <s>riscado</s>"),
        ("*_os dois_*", "<strong><em>os dois</em></strong>"),
        ("_*os dois*_", "<em><strong>os dois</strong></em>"),
        ("das *últimas 6 horas* dos CGNAT", "das <strong>últimas 6 horas</strong> dos CGNAT"),
        ("- *Candelária:* gráfico", "- <strong>Candelária:</strong> gráfico"),
        ("`chamados db upgrade`", "<code>chamados db upgrade</code>"),
        ("```linha 1\nlinha *2*```", '<code class="bloco">linha 1\nlinha *2*</code>'),
        # Não formata: conta, nome de arquivo, marcador com espaço, quebra de linha no meio.
        ("2*3*4", "2*3*4"),
        ("nome_do_arquivo_final.txt", "nome_do_arquivo_final.txt"),
        ("5 * 3 * 2", "5 * 3 * 2"),
        ("* item", "* item"),
        ("*começa\ntermina*", "*começa\ntermina*"),
        # Corta outra formatação ao meio: fica só a primeira.
        ("*a _b* c_", "<strong>a _b</strong> c_"),
    ],
)
def test_formatacao(texto: str, html: str) -> None:
    assert whatsapp_text(texto) == html


def test_links() -> None:
    link = '<a href="{}" target="_blank" rel="noopener noreferrer">{}</a>'
    assert (
        whatsapp_text("veja https://x.com/a_b_c.")
        == "veja " + link.format("https://x.com/a_b_c", "https://x.com/a_b_c") + "."
    )
    assert (
        whatsapp_text("(www.site.com.br)")
        == "(" + link.format("https://www.site.com.br", "www.site.com.br") + ")"
    )
    assert whatsapp_text("https://pt.wikipedia.org/wiki/Rio_(cidade)") == link.format(
        "https://pt.wikipedia.org/wiki/Rio_(cidade)", "https://pt.wikipedia.org/wiki/Rio_(cidade)"
    )
    # O & do endereço sai escapado no atributo e no texto.
    assert 'href="https://a.com/?x=1&amp;y=2"' in whatsapp_text("https://a.com/?x=1&y=2")
    # Só http(s) e www. viram link.
    assert "<a" not in whatsapp_text("javascript:alert(1) ftp://x.com")
    assert (
        whatsapp_text("*https://x.com*")
        == "<strong>" + link.format("https://x.com", "https://x.com") + "</strong>"
    )


def test_na_lista_o_endereco_fica_como_texto() -> None:
    assert whatsapp_text("https://x.com *ok*", inline=True) == "https://x.com <strong>ok</strong>"
    assert whatsapp_text("```a```", inline=True) == "<code>a</code>"


@pytest.mark.parametrize(
    "texto",
    [
        "<script>alert(1)</script>",
        '*<img src=x onerror="alert(1)">*',
        "`<b>`",
        'https://x.com/"><script>',
        "\x000\x00 *x*",
    ],
)
def test_html_digitado_fica_como_texto(texto: str) -> None:
    html = str(whatsapp_text(texto))
    assert "<script" not in html and "<img" not in html and "<b>" not in html
    assert "\x00" not in html


LINK = '<a href="{0}" target="_blank" rel="noopener noreferrer">{0}</a>'


def test_bloco_em_linha_propria_leva_as_quebras_coladas() -> None:
    # Sem a linha em branco depois (e antes) do bloco, que já separa.
    assert whatsapp_text("antes\n```x```\ndepois") == 'antes<code class="bloco">x</code>depois'
    # No meio da frase, fica na linha.
    assert whatsapp_text("rode ```ls``` aqui") == "rode <code>ls</code> aqui"


def test_tags_aninhadas_na_ordem() -> None:
    html = str(whatsapp_text("*a _b* *c_ d*"))
    assert html.count("<strong>") == html.count("</strong>")
    assert "<em>" not in html  # o itálico cortaria o negrito ao meio


@pytest.mark.parametrize(
    ("texto", "html"),
    [
        ("foo.www.bar.com", "foo.www.bar.com"),
        ("abcwww.site.com", "abcwww.site.com"),
        ("contato@www.empresa.com.br", "contato@www.empresa.com.br"),
        ("www.a", "www.a"),
        ("https://site.com/_promo_", LINK.format("https://site.com/_promo_")),
        ("https://x.com/*a*", LINK.format("https://x.com/*a*")),
    ],
)
def test_onde_comeca_e_termina_o_endereco(texto: str, html: str) -> None:
    assert whatsapp_text(texto) == html


def test_na_lista_o_endereco_nao_ganha_formatacao() -> None:
    assert (
        whatsapp_text("https://site.com/_promo_ ok", inline=True) == "https://site.com/_promo_ ok"
    )


@pytest.mark.parametrize(
    "texto",
    [
        "*a " * 21000,
        "_a " * 21000,
        "*a b*c " * 9300,
        "~" * 60000,
        "http://a" + ")" * 65000,
        "https://x.com/" + ")." * 32000,
    ],
    ids=["negrito", "italico", "misturado", "riscado", "parenteses", "parenteses-e-ponto"],
)
def test_mensagem_longa_cheia_de_marcadores_nao_trava(texto: str) -> None:
    inicio = time.perf_counter()
    whatsapp_text(texto)
    assert time.perf_counter() - inicio < 1


def test_vazio() -> None:
    assert whatsapp_text(None) == "" and whatsapp_text("") == ""


def test_mencao_aparece_pelo_nome() -> None:
    marcados: dict[str, dict[str, str | None]] = {
        "5511999990000": {"jid": "5511999990000@s.whatsapp.net", "name": "Maria <Ltda>"},
        "5511888880000": {"jid": "5511888880000@s.whatsapp.net", "name": None},
        "123": {"jid": "123@lid", "name": None},
    }
    html = whatsapp_text("oi @5511999990000, @5511888880000 e @123; @777 não", mentions=marcados)
    assert html == (
        'oi <span class="mencao" title="+55 (11) 99999-0000">@Maria &lt;Ltda&gt;</span>, '
        '<span class="mencao">@+55 (11) 88888-0000</span> e <span class="mencao">@123</span>; '
        "@777 não"
    )
    # Sem a lista (a mensagem de antes), o texto fica como veio; o e-mail não é menção.
    assert whatsapp_text("oi @123") == "oi @123"
    assert whatsapp_text("a@123", mentions=marcados) == "a@123"


def test_a_busca_mostra_a_mensagem_inteira_com_o_texto_em_destaque() -> None:
    """Sem diferença de acentos nem de maiúsculas, todas as vezes, com o texto escapado."""
    assert (
        highlight("A Impressão <b> parou", "impressao")
        == "A <mark>Impressão</mark> &lt;b&gt; parou"
    )
    longo = "a" * 100 + "\nalvo " + "b" * 200 + " ALVO"
    assert (
        highlight(longo, "alvo")
        == "a" * 100 + "\n<mark>alvo</mark> " + "b" * 200 + " <mark>ALVO</mark>"
    )
    assert highlight("sem nada", "xyz") == "sem nada"
