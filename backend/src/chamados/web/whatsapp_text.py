"""O texto das mensagens do chat com a formatação do WhatsApp: *negrito*, _itálico_, ~riscado~,
```monoespaçado``` (pode ter várias linhas) e `código`, e os endereços (http://, https://, www.)
viram links; quem a mensagem marca (@ e o número ou o LID) aparece pelo nome. O texto é escapado
antes: nada do que a pessoa digita vira HTML. O visual fica em `.texto-whatsapp`
(static/css/input.css)."""

import re
import unicodedata
from functools import partial
from html import escape

from markupsafe import Markup

from chamados.web.formatting import format_international_phone

# Trechos que não recebem formatação: o bloco ``` (com a quebra de linha colada antes e depois,
# que o bloco já separa), o `código` e os endereços (um _ ou * do endereço não pode virar itálico
# ou negrito). O endereço começa fora de palavra (foo.www.bar.com e a@www.x.com não são links) e o
# www. precisa de um domínio com ponto. A menção (@ e os dígitos) só muda se a mensagem marca alguém
# com eles.
_TOKENS = re.compile(
    r"(?P<pre>\n?)```(?P<block>.+?)```(?P<post>\n?)"
    r"|`(?P<code>[^`\n]+)`"
    r"|(?<![\w.@/-])(?P<url>(?:https?://\w|www\.[\w-]+\.\w)[^\s<>\"']*)"
    r"|(?<![\w@])@(?P<mention>\d+)(?!\w)",
    re.DOTALL | re.IGNORECASE,
)
# Pontuação no fim do endereço é da frase, não dele ("veja https://x.com.").
_URL_END = ".,;:!?'\""
# Na prévia da lista só cabe o começo: formatar a mensagem inteira lá é trabalho à toa.
PREVIEW = 300


def _emphasis(marker: str) -> re.Pattern[str]:
    """O marcador colado no texto (sem espaço logo depois de abrir nem logo antes de fechar),
    numa linha só, sem letra ou número encostado por fora (2*3*4 e nome_do_arquivo não mudam).
    Sem o próprio marcador no meio: a busca de cada um para no próximo, e a mensagem longa cheia
    de * não trava (com ele, o custo crescia com o quadrado do tamanho)."""
    m = re.escape(marker)
    return re.compile(rf"(?<![^\W_]){m}(?=[^\s{m}])([^\n{m}]*?[^\s{m}]){m}(?![^\W_])")


_EMPHASIS = [(_emphasis("*"), "strong"), (_emphasis("_"), "em"), (_emphasis("~"), "s")]
_TAG = re.compile(r"<(/?)(strong|em|s)>")


def _wrap(tag: str, match: re.Match[str]) -> str:
    """Só formata o que não corta outra formatação ao meio (*a _b* c_ fica só com o negrito): as
    tags de dentro abrem e fecham na ordem."""
    open_tags: list[str] = []
    for closing, name in _TAG.findall(match[1]):
        if not closing:
            open_tags.append(name)
        elif not open_tags or open_tags.pop() != name:
            return match[0]
    if open_tags:
        return match[0]
    return f"<{tag}>{match[1]}</{tag}>"


def _url(raw: str, before: str) -> tuple[str, str]:
    """O endereço sem a pontuação do fim (o parêntese só sai se não abriu nele; o * _ ~ só se o
    mesmo marcador abriu colado antes dele, como em *https://x.com*) e o que sobrou."""
    end = _URL_END + (before if before in "*_~" else "")
    url = raw.rstrip(end)
    while url.endswith(")") and url.count("(") < url.count(")"):
        url = url[:-1].rstrip(end)
    return url, raw[len(url) :]


def _mention(mention: dict[str, str | None]) -> tuple[str, str]:
    """O nome de quem foi marcado (sem ele, o número; pelo LID, os dígitos) e o número, para o
    título."""
    user, _, server = str(mention.get("jid") or "").partition("@")
    phone = ""
    if server == "s.whatsapp.net" and user.isdigit():
        phone = format_international_phone(user)
    return mention.get("name") or phone or user, phone


def whatsapp_text(
    text: str | None, inline: bool = False, mentions: dict[str, dict[str, str | None]] | None = None
) -> Markup:
    """O HTML do texto. `inline` (a prévia na lista de conversas, que já é um link): só o começo,
    os endereços ficam como texto e o bloco ``` vira um trecho de código na linha. `mentions`: quem
    a mensagem marca (`WhatsAppMessage.mentions`)."""
    if not text:
        return Markup("")
    pieces: list[str] = []

    def keep(html: str) -> str:
        pieces.append(html)
        return f"\x00{len(pieces) - 1}\x00"

    out: list[str] = []
    last = 0
    source = text.replace("\x00", "")
    if inline:
        source = source[:PREVIEW]
    for match in _TOKENS.finditer(source):
        out.append(escape(source[last : match.start()]))
        last = match.end()
        if match["block"] is not None:
            content = escape(match["block"].strip("\n"))
            # Em linha própria (ou com várias linhas), o bloco ocupa a largura; no meio da frase,
            # fica na linha, como o `código`.
            starts = match.start() == 0 or bool(match["pre"])
            ends = match.end() == len(source) or bool(match["post"])
            if not inline and ((starts and ends) or "\n" in match["block"].strip("\n")):
                out.append(keep(f'<code class="bloco">{content}</code>'))
            else:
                out.append(match["pre"] + keep(f"<code>{content}</code>") + match["post"])
        elif match["code"] is not None:
            out.append(keep(f"<code>{escape(match['code'])}</code>"))
        elif match["mention"] is not None:
            found = (mentions or {}).get(match["mention"])
            if found is None:
                out.append(escape(match[0]))
            else:
                name, phone = _mention(found)
                title = f' title="{escape(phone)}"' if phone and phone != name else ""
                out.append(keep(f'<span class="mencao"{title}>@{escape(name)}</span>'))
        elif inline:
            out.append(keep(escape(match["url"])))
        else:
            url, rest = _url(match["url"], source[match.start() - 1 : match.start()])
            href = url if url.lower().startswith("http") else f"https://{url}"
            attrs = f'href="{escape(href)}" target="_blank" rel="noopener noreferrer"'
            out.append(keep(f"<a {attrs}>{escape(url)}</a>") + escape(rest))
    out.append(escape(source[last:]))

    html = "".join(out)
    for pattern, tag in _EMPHASIS:
        html = pattern.sub(partial(_wrap, tag), html)
    html = re.sub(r"\x00(\d+)\x00", lambda m: pieces[int(m[1])], html)
    return Markup(html)  # noqa: S704 (o texto da pessoa foi escapado acima)


def links(source: str) -> list[tuple[str, str]]:
    """Os endereços do texto (como aparecem e o href), pela mesma regra que `whatsapp` os mostra
    como link: fora dos blocos de código e sem a pontuação do fim. A galeria do painel."""
    found = []
    for match in _TOKENS.finditer(source):
        if match["url"] is not None:
            url, _ = _url(match["url"], source[match.start() - 1 : match.start()])
            found.append((url, url if url.lower().startswith("http") else f"https://{url}"))
    return found


def _fold(char: str) -> str:
    """A letra sem acento e minúscula, do mesmo tamanho (um caractere): as posições do texto
    dobrado valem no original."""
    base = unicodedata.normalize("NFD", char)[0]
    low = base.lower()
    return low if len(low) == 1 else base


def highlight(text: str, term: str, around: int = 40) -> Markup:
    """O trecho da mensagem em volta do texto buscado (a busca na conversa), com ele em <mark>,
    sem diferença de acentos nem de maiúsculas, como a busca no banco. O texto é escapado; as
    quebras de linha viram espaço."""
    text = " ".join(text.split())
    folded = "".join(_fold(c) for c in text)
    key = "".join(_fold(c) for c in " ".join(term.split()))
    first = folded.find(key) if key else -1
    if first < 0:
        return Markup("{}{}").format(text[: around * 3], "…" if len(text) > around * 3 else "")
    start = max(0, first - around)
    end = min(len(text), first + len(key) + around * 2)
    parts: list[Markup] = []
    pos = start
    while (found := folded.find(key, pos)) != -1 and found + len(key) <= end:
        parts.append(
            Markup("{}<mark>{}</mark>").format(text[pos:found], text[found : found + len(key)])
        )
        pos = found + len(key)
    parts.append(Markup.escape(text[pos:end]))
    return Markup("{}{}{}").format(
        "…" if start else "", Markup("").join(parts), "…" if end < len(text) else ""
    )
