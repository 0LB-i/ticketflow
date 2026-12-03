"""Paleta derivada das 3 cores (docs/17 §17.2) e os contrastes da WCAG 2.1 AA (§17.3)."""

import re
from pathlib import Path

import pytest

import chamados.web
from chamados.modules.identity.profile import CHAT_BUBBLES as BUBBLES
from chamados.web.palette import (
    DEFAULT_COLORS,
    DEFAULT_PALETTE,
    PRESETS,
    Colors,
    Tokens,
    bubble_stylesheet,
    bubble_tokens,
    colleague_tokens,
    contrast,
    palette,
    stylesheet,
)


def _conferir(t: Tokens) -> None:
    for fundo in (t["bg"], t["surface"], t["surface-raised"]):
        assert contrast(t["fg"], fundo) >= 4.5, f"texto sobre {fundo}"
        assert contrast(t["muted"], fundo) >= 4.5, f"texto secundário sobre {fundo}"
        assert contrast(t["primary"], fundo) >= 4.5, f"link sobre {fundo}"
    assert contrast(t["on-primary"], t["primary"]) >= 4.5, "texto do botão"
    assert contrast(t["on-primary"], t["primary-hover"]) >= 4.5, "botão com o mouse"
    assert contrast(t["primary"], t["primary-subtle"]) >= 4.5, "item de menu ativo"
    assert contrast(t["border-input"], t["surface"]) >= 3, "borda de campo"
    assert contrast(t["focus"], t["surface"]) >= 3, "contorno de foco"
    # O balão enviado do chat: o texto, a hora e o destaque (o hover) legíveis nele.
    for cor, nome in ((t["fg"], "texto"), (t["muted"], "hora"), (t["primary-hover"], "destaque")):
        assert contrast(cor, t["balao-enviado"]) >= 4.5, f"{nome} no balão enviado"
    # A série do período comparado nos gráficos: uma marca, 3:1.
    for fundo in (t["bg"], t["surface"]):
        assert contrast(t["chart-before"], fundo) >= 3, f"período anterior sobre {fundo}"


COMBINACOES: dict[str, Colors] = {
    "azul": {"brand": "#1D4ED8", "neutral": "#64748B", "background": "#F8FAFC"},
    "amarelo claro (difícil de ler)": {
        "brand": "#FDE047",
        "neutral": "#A3A3A3",
        "background": "#FFFFFF",
    },
    "laranja da marca com cinza claro": {
        "brand": "#F97316",
        "neutral": "#D4D4D4",
        "background": "#FFFFFF",
    },
    "marca quase preta": {"brand": "#111111", "neutral": "#737373", "background": "#FFFFFF"},
    "verde com fundo bege": {"brand": "#16A34A", "neutral": "#78716C", "background": "#FAF5E9"},
    "fundo cinza médio": {"brand": "#C2410C", "neutral": "#525252", "background": "#D4D4D4"},
}


def test_sem_personalizacao_usa_a_paleta_original() -> None:
    assert palette(None) is DEFAULT_PALETTE
    assert palette({**DEFAULT_COLORS, "brand": "#f97316"}) is DEFAULT_PALETTE
    assert stylesheet(None) == ""


def test_a_paleta_original_cumpre_os_contrastes() -> None:
    _conferir(DEFAULT_PALETTE["light"])
    _conferir(DEFAULT_PALETTE["dark"])


@pytest.mark.parametrize("cores", COMBINACOES.values(), ids=COMBINACOES.keys())
def test_ajusta_os_tons_e_cumpre_os_contrastes(cores: Colors) -> None:
    p = palette(cores)
    _conferir(p["light"])
    _conferir(p["dark"])
    assert p["light"]["brand"] == cores["brand"]
    assert p["light"]["surface"] == cores["background"]


@pytest.mark.parametrize("cores", PRESETS.values(), ids=PRESETS.keys())
def test_combinacoes_prontas_cumprem_os_contrastes(cores: Colors) -> None:
    _conferir(palette(cores)["light"])
    _conferir(palette(cores)["dark"])


def _tokens_do_css(css: str, seletor: str) -> dict[str, str]:
    bloco = css.split(f"{seletor} {{", 1)[1].split("}", 1)[0]
    return dict(re.findall(r"--tf-([\w-]+):\s*(#[0-9a-fA-F]{6})", bloco))


def test_etiquetas_cumprem_os_contrastes() -> None:
    """As cores das etiquetas de status não mudam com a personalização: vivem só no input.css."""
    css = (Path(chamados.web.__file__).parent / "static/css/input.css").read_text()
    claro = _tokens_do_css(css, ".tema-claro")
    escuro = {**claro, **_tokens_do_css(css, ".dark")}
    for modo in (claro, escuro):
        for cor in ("blue", "violet", "teal", "green", "gray", "red"):
            assert contrast(modo[f"{cor}-fg"], modo[f"{cor}-bg"]) >= 4.5, cor


def test_cores_do_balao_cumprem_os_contrastes() -> None:
    """As cores do balão enviado de Meu perfil (input.css): o texto, a hora, o destaque, os tiques
    de lida e o erro legíveis em cada uma, nos dois temas."""
    css = (Path(chamados.web.__file__).parent / "static/css/input.css").read_text()
    claro = _tokens_do_css(css, ".tema-claro")
    escuro = {**claro, **_tokens_do_css(css, ".dark")}
    for cor in BUBBLES:
        for modo, seletor in (
            (claro, f".tema-claro[data-balao='{cor}']"),
            (escuro, f".dark [data-balao='{cor}']"),
        ):
            balao = _tokens_do_css(css, seletor)
            for token in ("fg", "muted", "blue-fg", "red-fg"):
                assert contrast(modo[token], balao["balao"]) >= 4.5, (cor, seletor, token)
            assert contrast(balao["balao-destaque"], balao["balao"]) >= 4.5, (cor, seletor)


def test_cor_personalizada_do_balao_cumpre_os_contrastes() -> None:
    """Qualquer cor (216 da grade, de 51 em 51 por canal): o texto, a hora, o destaque, os tiques
    e o erro com 4,5:1 sobre ela; a cor fica como foi escolhida."""
    for r in range(0, 256, 51):
        for g in range(0, 256, 51):
            for b in range(0, 256, 51):
                cor = f"#{r:02X}{g:02X}{b:02X}"
                t = bubble_tokens(cor)
                assert t["balao"] == cor
                for token in ("fg", "muted", "balao-destaque", "blue-fg", "red-fg"):
                    assert contrast(t[token], cor) >= 4.5, (cor, token)
                # O balão dos colegas: do lado do tema; metade da cor e metade do balão
                # recebido, quando ela já é do lado dele.
                for modo, recebido, claro in (
                    ("light", "#FFFFFF", True),
                    ("dark", "#171717", False),
                ):
                    c = colleague_tokens(cor, modo)  # type: ignore[arg-type]
                    assert (contrast(c["balao-colega"], "#000000") > 4.58) is claro, (cor, modo)
                    if (contrast(cor, "#000000") > 4.58) is claro:
                        assert c["balao-colega"] == _metade(cor, recebido), (cor, modo)
                    for token in ("fg", "muted", "balao-destaque", "blue-fg", "red-fg"):
                        assert contrast(c[token], c["balao-colega"]) >= 4.5, (cor, modo, token)


def test_folha_da_cor_personalizada_do_balao() -> None:
    """Só nos balões (as amostras têm data-balao), com data-balao=rgb no <html>; sem aspas, que o
    Jinja escaparia dentro do <style>."""
    css = bubble_stylesheet("#ffe4a0")
    assert css.startswith(
        "[data-balao=rgb] .bg-balao-enviado:not([data-balao]){--tf-balao:#FFE4A0;"
    )
    assert "--tf-fg:#171717" in css and "'" not in css and '"' not in css
    # O dos colegas: um tom mais fraco da mesma cor, para o branco no tema claro e para o fundo
    # escuro no escuro; o claro de novo por último (a prévia clara numa página escura).
    colega = "[data-balao=rgb] .bg-balao-colega:not([data-balao])"
    claro, escuro = "{--tf-balao-colega:#FFF2D0;", "{--tf-balao-colega:#3A2C00;"
    assert css.index(f"{colega}{claro}") < css.index(f".dark {colega}{escuro}")
    assert css.index(f".dark {colega}{escuro}") < css.index(f".tema-claro {colega}{claro}")
    assert bubble_stylesheet(None) == bubble_stylesheet("verde") == ""


def test_serie_do_periodo_anterior_no_css_e_a_da_paleta_original() -> None:
    css = (Path(chamados.web.__file__).parent / "static/css/input.css").read_text()
    for seletor, tokens in (
        (".tema-claro", DEFAULT_PALETTE["light"]),
        (".dark", DEFAULT_PALETTE["dark"]),
    ):
        do_css = _tokens_do_css(css, seletor)
        assert do_css["chart-before"].upper() == tokens["chart-before"], seletor


def test_cor_ja_legivel_fica_como_foi_escolhida() -> None:
    assert palette({**DEFAULT_COLORS, "brand": "#1D4ED8"})["light"]["primary"] == "#1D4ED8"


def test_folha_de_estilo_sobrepoe_os_dois_modos() -> None:
    css = stylesheet(PRESETS["azul"])
    assert css.startswith("html:root,.tema-claro{--tf-brand:#2563EB;")
    assert "}@media screen{html.dark,.dark{--tf-brand:#2563EB;" in css  # a impressão sai no claro


def test_folha_de_estilo_calculada_uma_vez_por_combinacao() -> None:
    """Toda tela embute a folha; a paleta (~2 ms) só é derivada na primeira vez."""
    cores = {"brand": "#2563eb", "neutral": "#64748B", "background": "#FFFFFF"}
    primeira = stylesheet(cores)
    antes = palette_cache_hits()
    assert stylesheet({k: v.upper() for k, v in cores.items()}) == primeira
    assert palette_cache_hits() == antes + 1


def palette_cache_hits() -> int:
    from chamados.web import palette as modulo

    return modulo._stylesheet.cache_info().hits


def _metade(a: str, b: str) -> str:
    """color-mix(in srgb, a 50%, b): a média de cada canal, com o meio para cima."""
    x, y = (bytes.fromhex(c[1:]) for c in (a, b))
    return "#" + "".join(f"{(p + q + 1) // 2:02X}" for p, q in zip(x, y, strict=True))


@pytest.mark.parametrize(
    "cores",
    [None, *PRESETS.values(), *COMBINACOES.values()],
    ids=["original", *PRESETS, *COMBINACOES],
)
def test_balao_de_outra_pessoa_do_ticketflow_cumpre_os_contrastes(cores: Colors | None) -> None:
    """O balão de um colega (bg-balao-colega, input.css): metade do enviado, metade do recebido.
    O texto, a hora, o destaque (o nome) e os tiques legíveis nele, com a cor da marca e com cada
    cor do balão de Meu perfil, nos dois temas."""
    css = (Path(chamados.web.__file__).parent / "static/css/input.css").read_text()
    claro = _tokens_do_css(css, ".tema-claro")
    temas = {"light": claro, "dark": {**claro, **_tokens_do_css(css, ".dark")}}
    for modo, t in palette(cores).items():
        fixos = temas[modo]
        baloes = [(t["balao-enviado"], t["primary-hover"])]
        seletor = ".tema-claro[data-balao='{}']" if modo == "light" else ".dark [data-balao='{}']"
        for escolha in BUBBLES:
            tokens = _tokens_do_css(css, seletor.format(escolha))
            baloes.append((tokens["balao"], tokens["balao-destaque"]))
        for balao, destaque in baloes:
            fundo = _metade(balao, t["surface"])
            for nome, cor in (
                ("texto", t["fg"]),
                ("hora", t["muted"]),
                ("destaque", destaque),
                ("tiques", fixos["blue-fg"]),
                ("erro", fixos["red-fg"]),
            ):
                assert contrast(cor, fundo) >= 4.5, (modo, balao, nome)
