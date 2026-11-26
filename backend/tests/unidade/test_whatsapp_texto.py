"""O texto das mensagens do chat com a formatação do WhatsApp (web/whatsapp_text.py)."""

import pytest

from chamados.web.whatsapp_text import whatsapp_text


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


def test_vazio() -> None:
    assert whatsapp_text(None) == "" and whatsapp_text("") == ""
