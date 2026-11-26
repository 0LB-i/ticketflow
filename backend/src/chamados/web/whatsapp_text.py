"""O texto das mensagens do chat com a formatação do WhatsApp: *negrito*, _itálico_, ~riscado~,
```monoespaçado``` (pode ter várias linhas) e `código`, e os endereços (http://, https://, www.)
viram links. O texto é escapado antes: nada do que a pessoa digita vira HTML. O visual fica em
`.texto-whatsapp` (static/css/input.css)."""

import re
from functools import partial
from html import escape

from markupsafe import Markup

# Trechos que não recebem formatação: o bloco ```, o `código` e os endereços (um _ ou * do
# endereço não pode virar itálico ou negrito).
_TOKENS = re.compile(
    r"```(?P<block>.+?)```"
    r"|`(?P<code>[^`\n]+)`"
    r"|(?P<url>(?:https?://|www\.)\w[^\s<>\"']*)",
    re.DOTALL | re.IGNORECASE,
)
# Pontuação no fim do endereço é da frase, não dele ("veja https://x.com.").
_URL_END = ".,;:!?*_~'\""


def _emphasis(marker: str) -> re.Pattern[str]:
    """O marcador colado no texto (sem espaço logo depois de abrir nem logo antes de fechar),
    numa linha só, sem letra ou número encostado por fora (2*3*4 e nome_do_arquivo não mudam)."""
    m = re.escape(marker)
    return re.compile(rf"(?<![^\W_]){m}(?=[^\s{m}])([^\n]*?[^\s{m}]){m}(?![^\W_])")


_EMPHASIS = [(_emphasis("*"), "strong"), (_emphasis("_"), "em"), (_emphasis("~"), "s")]
_TAGS = ("strong", "em", "s")


def _wrap(tag: str, match: re.Match[str]) -> str:
    """Só formata o que não corta outra formatação ao meio (*a _b* c_ fica só com o negrito)."""
    inner = match[1]
    if any(inner.count(f"<{t}>") != inner.count(f"</{t}>") for t in _TAGS):
        return match[0]
    return f"<{tag}>{inner}</{tag}>"


def _url(raw: str) -> tuple[str, str]:
    """O endereço sem a pontuação do fim (o parêntese só sai se não abriu nele) e o que sobrou."""
    url = raw.rstrip(_URL_END)
    while url.endswith(")") and url.count("(") < url.count(")"):
        url = url[:-1].rstrip(_URL_END)
    return url, raw[len(url) :]


def whatsapp_text(text: str | None, inline: bool = False) -> Markup:
    """O HTML do texto. `inline` (a prévia na lista de conversas, que já é um link): os endereços
    ficam como texto e o bloco ``` vira um trecho de código na linha."""
    if not text:
        return Markup("")
    pieces: list[str] = []

    def keep(html: str) -> str:
        pieces.append(html)
        return f"\x00{len(pieces) - 1}\x00"

    out: list[str] = []
    last = 0
    source = text.replace("\x00", "")
    for match in _TOKENS.finditer(source):
        out.append(escape(source[last : match.start()]))
        last = match.end()
        if match["block"] is not None:
            css = "" if inline else ' class="bloco"'
            out.append(keep(f"<code{css}>{escape(match['block'].strip(chr(10)))}</code>"))
        elif match["code"] is not None:
            out.append(keep(f"<code>{escape(match['code'])}</code>"))
        else:
            url, rest = _url(match["url"])
            if inline:
                out.append(escape(match["url"]))
                continue
            href = url if url.lower().startswith("http") else f"https://{url}"
            attrs = f'href="{escape(href)}" target="_blank" rel="noopener noreferrer"'
            link = f"<a {attrs}>{escape(url)}</a>"
            out.append(keep(link) + escape(rest))
    out.append(escape(source[last:]))

    html = "".join(out)
    for pattern, tag in _EMPHASIS:
        html = pattern.sub(partial(_wrap, tag), html)
    html = re.sub(r"\x00(\d+)\x00", lambda m: pieces[int(m[1])], html)
    return Markup(html)  # noqa: S704 (o texto da pessoa foi escapado acima)
