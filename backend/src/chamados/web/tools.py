"""Ferramentas (/ferramentas): uma tela com várias ferramentas do suporte, escolhidas pelo `?f=` e
listadas à esquerda por grupo. Os campos de cada uma vão na URL (dá para guardar e mandar o
link), e o resultado sai da mesma página (o HTMX troca só o `#resultado`). As regras ficam em
`modules/tools/`. Todos os usuários logados, menos o papel Cliente (page.py)."""

import socket
from collections import defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from functools import partial
from itertools import groupby
from typing import Annotated, Any

import structlog
from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import (
    HTMLResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)

from chamados.core.permissions import P
from chamados.db.session import DB
from chamados.modules.tools import field, ipcalc, links, lookup, mail, network, probes, registry
from chamados.modules.tools.ipcalc import ToolError
from chamados.modules.tools.models import ToolLink
from chamados.web.formatting import format_number
from chamados.web.page import LoggedPage, LoggedPageDep, check_csrf

router = APIRouter()
log = structlog.get_logger(__name__)

Field = Annotated[str, Form()]
URL = "/ferramentas"
LINKS = URL + "?f=links"

# Os grupos do menu da tela e as ferramentas de cada um, na ordem (os links primeiro); o nome vem
# de ferramentas.<id>.nome.
GROUPS: list[tuple[str, list[str]]] = [
    ("atendimento", ["links"]),
    (
        "rede",
        [
            "rota",
            "dns",
            "porta",
            "http",
            "email",
            "rbl",
            "whois",
        ],
    ),
    (
        "ip",
        ["calculadora", "tipoIp", "mascara", "subRedes", "pertence", "faixa", "reverso"],
    ),
    ("campo", ["mac", "optico", "mtu"]),
]
TOOLS = {tool for _, tools in GROUPS for tool in tools}
DEFAULT = "links"


async def _render(
    page: LoggedPage, db: DB, tool: str, status_code: int = 200, **context: Any
) -> HTMLResponse:
    if tool == "links":
        context = await _links_context(page, db, **context)
    return page.render(
        "tools/index.html",
        status_code=status_code,
        groups=GROUPS,
        tool=tool,
        **context,
    )


type Params = Mapping[str, str]


def _given(p: Params, key: str) -> str:
    """O campo do orçamento óptico como veio; fora da URL, o mesmo padrão que a tela mostra (um
    campo esvaziado vale 0)."""
    return p[key] if key in p else field.BUDGET_DEFAULTS[key]


# As calculadoras: o campo que precisa estar preenchido para calcular e a conta, que recebe os
# campos da URL (os que faltam valem "").
CALCULATORS: dict[str, tuple[str, Callable[[Params], Any]]] = {
    "calculadora": (
        "ip",
        lambda p: (
            ipcalc.ipv6(p["ip"])
            # Automático (sem versão): pelo que foi digitado; o IPv6 tem ":".
            if p["versao"] == "6" or (p["versao"] not in ("4", "6") and ":" in p["ip"])
            else ipcalc.ipv4(p["ip"])
        ),
    ),
    "tipoIp": ("ips", lambda p: ipcalc.classify_many(p["ips"])),
    "mascara": ("mascara", lambda p: ipcalc.parse_mask(p["mascara"])),
    "subRedes": (
        "rede",
        lambda p: (
            ipcalc.delegation(
                p["rede"], p["tamanho"], p["inicio"] or "1", p["quantos"] or "16", p["endereco"]
            )
            if p["modo"] == "delegacao"
            else ipcalc.vlsm(p["rede"], p["hosts"])
            if p["modo"] == "hosts"
            else ipcalc.split(p["rede"], p["prefixo"])
        ),
    ),
    "pertence": ("blocos", lambda p: ipcalc.contains(p["blocos"], p["ips"])),
    "faixa": ("faixa", lambda p: ipcalc.expand(p["faixa"], hosts_only=p["todos"] != "1")),
    "reverso": ("ips", lambda p: ipcalc.reverse_names(p["ips"], p["zona4"], p["zona6"])),
    "mac": ("macs", lambda p: field.macs(p["macs"])),
    "optico": (
        "tx",
        lambda p: (
            field.power(p["valor"], p["unidade"] or "dbm")
            if p["modo"] == "converter"
            else field.budget(
                p["tx"],
                p["km"],
                _given(p, "atenuacao"),
                [p["splitter1"], p["splitter2"], p["splitter3"]],
                _given(p, "conectores"),
                _given(p, "perdaConector"),
                _given(p, "emendas"),
                _given(p, "perdaEmenda"),
                p["outras"],
            )
        ),
    ),
    "mtu": (
        "mtu",
        lambda p: field.mtu(p["mtu"], p["pppoe"] == "1", p["vlans"], p["mpls"], p["tunel"]),
    ),
}


type AsyncTool = tuple[str, Callable[[Params], Awaitable[Any]]]

# As consultas que saem do servidor sem mexer em nada (DNS, e-mail do domínio, RDAP, RIPEstat):
# pela URL, como as calculadoras, mas só ao enviar (não a cada tecla).
LOOKUPS: dict[str, AsyncTool] = {
    "dns": (
        "nome",
        lambda p: (
            lookup.compare(p["nome"], p["tipo"] or "A", p["extras"])
            if p["modo"] == "comparar"
            else lookup.lookup(p["nome"], p["tipo"] or "A", p["resolvedor"])
        ),
    ),
    "email": ("dominio", lambda p: mail.check(p["dominio"], p["seletor"])),
    "rbl": ("ip", lambda p: lookup.blacklists(p["ip"])),
    "whois": (
        "recurso",
        lambda p: (
            registry.bgp(p["recurso"]) if p["modo"] == "bgp" else registry.whois(p["recurso"])
        ),
    ),
}
# Os testes que abrem conexão com o alvo (porta, HTTP): só por POST, com o CSRF, para outro site não
# os disparar com o navegador de quem está logado (um GET num equipamento pode mudar algo nele).
PROBES: dict[str, AsyncTool] = {
    "porta": ("alvo", lambda p: probes.ports(p["alvo"], p["portas"], p["protocolo"])),
    "http": ("url", lambda p: probes.http(p["url"])),
}


# Os conjuntos de portas do teste de porta (ferramentas.porta.conjuntos.<chave>), no TCP.
PORT_SETS = [
    ("mikrotik", "22, 8291, 8728, 8729"),
    ("web", "80, 443, 8080"),
    ("email", "25, 465, 587, 110, 995, 143, 993"),
    ("remoto", "22, 23, 3389"),
]

# Os modos cujo campo principal é outro (o converter dBm não tem a potência da OLT).
MAIN_BY_MODE = {("optico", "converter"): "valor"}
# Os campos que também precisam estar preenchidos para calcular, por modo (o primeiro modo vale
# sem nada na URL): enquanto um deles está vazio, nem resultado nem erro, em vez de "Use um
# prefixo de 0 a 32" antes de a pessoa chegar ao campo.
NEEDS_BY_MODE = {
    ("subRedes", ""): ("prefixo",),
    ("subRedes", "iguais"): ("prefixo",),
    ("subRedes", "hosts"): ("hosts",),
}


async def _calculate(page: LoggedPage, tool: str, params: Params) -> dict[str, Any]:
    """O resultado da ferramenta ou o erro traduzido; sem o campo principal, nenhum dos dois."""
    main, calculate = CALCULATORS.get(tool) or LOOKUPS.get(tool) or PROBES[tool]
    mode = params.get("modo", "")
    main = MAIN_BY_MODE.get((tool, mode), main)
    needed = (main, *NEEDS_BY_MODE.get((tool, mode), ()))
    if not all(params.get(name, "").strip() for name in needed):
        return {}
    try:
        result = calculate(defaultdict(str, params))
        if tool not in CALCULATORS:
            result = await result
    except ToolError as exc:
        return {"error": page.t("ferramentas.erros." + exc.key, **exc.values)}
    return {"result": result}


async def _tool(page: LoggedPage, db: DB, f: str, params: Params) -> HTMLResponse:
    context: dict[str, Any] = {}
    probing = f in PROBES and page.request.method == "POST"
    if f in LOOKUPS or probing:
        # A consulta pode levar de segundos a uns dois minutos (RDAP, RIPEstat, os saltos do
        # HTTP): a conexão do banco volta ao pool antes (a página não lê mais nada dele).
        await db.commit()
    if f in CALCULATORS or f in LOOKUPS or probing:
        context = await _calculate(page, f, params)
    if f == "mascara":
        context["table"] = ipcalc.mask_table()
    if f == "mac":
        context["vendor_ok"] = field.vendor_base_ok()
    if f == "optico":
        context["splitters"] = field.splitter_options()
        context["defaults"] = field.BUDGET_DEFAULTS
    if f == "mtu":
        context["tunnels"] = [(key, field.OVERHEAD[key]) for key in field.TUNNELS]
    if f == "rota" or f in LOOKUPS or f in PROBES:
        context["server"] = socket.gethostname()
    if f == "porta":
        context["known"] = probes.KNOWN_PORTS
        context["port_sets"] = PORT_SETS
        context["protocols"] = probes.PROTOCOLS
    if f == "whois":
        context["roles"], context["events"] = registry.ROLES, registry.EVENTS
    if f == "dns":
        context["types"], context["public"] = lookup.TYPES, lookup.PUBLIC
    if f == "reverso":
        context["zone_options"] = {
            v: [(p, f"/{p}") for p in prefixes] for v, prefixes in ipcalc.ZONE_PREFIXES.items()
        }
        context["zone_defaults"] = ipcalc.ZONE_DEFAULTS
    return await _render(
        page,
        db,
        f,
        params=params,
        number=partial(format_number, page.locale),
        now=datetime.now(UTC),
        **context,
    )


# As ferramentas que viraram uma opção de outra: (a ferramenta, o campo e o valor da opção).
ALIASES = {
    "ipv4": ("calculadora", "versao", "4"),
    "ipv6": ("calculadora", "versao", "6"),
    "ping": ("rota", "modo", "ping"),
    "traceroute": ("rota", "modo", "traceroute"),
    "mtr": ("rota", "modo", "mtr"),
    "resolvedores": ("dns", "modo", "comparar"),
    "bgp": ("whois", "modo", "bgp"),
    "delegacao": ("subRedes", "modo", "delegacao"),
    "dbm": ("optico", "modo", "converter"),
}


@router.get(URL)
async def tools_page(page: LoggedPageDep, db: DB, f: str = DEFAULT) -> HTMLResponse:
    params = dict(page.request.query_params)
    if f in ALIASES:  # os endereços de quando eram ferramentas separadas
        if f == "delegacao" and "rede" not in params and "prefixo" in params:
            params["rede"] = params.pop("prefixo")  # o bloco era o campo "prefixo"
        f, name, value = ALIASES[f]
        params.setdefault(name, value)
    if f == "subRedes" and "modo" not in params and params.get("hosts", "").strip():
        params["modo"] = "hosts"  # antes dos modos, os hosts preenchidos escolhiam o VLSM
    if f not in TOOLS:
        f = DEFAULT
    if f == "links":
        return await _render(
            page, db, f, creating=params.get("novo", ""), editing=params.get("editar", "")
        )
    return await _tool(page, db, f, params)


@router.post(URL + "/testar")
async def probe(page: LoggedPageDep, db: DB) -> HTMLResponse:
    """Porta e HTTP: o formulário vem por POST (com o CSRF) e volta a página com o resultado."""
    form = await page.request.form()
    params = {k: v for k, v in form.items() if isinstance(v, str) and k != "csrf_token"}
    check_csrf(page, str(form.get("csrf_token", "")))
    if params.get("f") not in PROBES:
        raise HTTPException(404)
    log.info("ferramenta", ferramenta=params["f"], alvo=params.get("alvo") or params.get("url"))
    return await _tool(page, db, params["f"], params)


# --- diagnósticos que rodam no servidor (ping, traceroute, MTR) --------------------------------

# Os modos da ferramenta "rota" (o campo `modo`).

STREAMS: dict[str, Callable[[ipcalc.IP, Params], network.Command]] = {
    "ping": lambda ip, p: network.ping(ip, p["quantidade"], p["tamanho"], p["df"] == "1"),
    "traceroute": lambda ip, p: network.traceroute(ip, p["saltos"], p["nomes"] == "1", p["metodo"]),
    "mtr": lambda ip, p: network.mtr(ip, p["ciclos"], p["nomes"] == "1"),
}


@router.post(URL + "/executar")
async def execute(page: LoggedPageDep, db: DB) -> Response:
    """Roda o diagnóstico e manda a saída aos poucos, em texto (o ferramentas.js a mostra como num
    terminal). Os erros antes de começar (alvo inválido, já rodando) voltam com 422 ou 429."""
    form = await page.request.form()
    params: Params = defaultdict(str, {k: v for k, v in form.items() if isinstance(v, str)})
    check_csrf(page, params["csrf_token"])
    tool = params["modo"] or "ping"
    if params["f"] != "rota" or tool not in STREAMS:
        raise HTTPException(404)
    user_id = page.auth.actor.user_id
    try:
        ip, target = await network.resolve(params["alvo"], params["protocolo"])
        network.check_free(user_id)
    except ToolError as exc:
        status = 429 if exc.key in ("jaRodando", "ocupado") else 422
        text = page.t("ferramentas.erros." + exc.key, **exc.values)
        return PlainTextResponse(text, status_code=status)
    command = STREAMS[tool](ip, params)
    log.info("ferramenta", ferramenta=tool, alvo=target, ip=str(ip), user_id=user_id)
    # A saída pode levar mais de um minuto: a conexão do banco volta ao pool antes.
    await db.close()

    async def output() -> AsyncIterator[str]:
        yield page.t("ferramentas.rede.origem", servidor=socket.gethostname()) + "\n"
        if target != str(ip):
            yield page.t("ferramentas.rede.resolvido", nome=target, ip=str(ip)) + "\n"
        yield f"$ {command.title}\n\n"
        try:
            async with network.slot(user_id):
                async for line in network.run(command):
                    yield line
        except TimeoutError:
            yield "\n" + page.t("ferramentas.rede.prazo", segundos=network.TIMEOUT) + "\n"
        except ToolError as exc:
            yield page.t("ferramentas.erros." + exc.key, **exc.values) + "\n"

    return StreamingResponse(
        output(),
        media_type="text/plain; charset=utf-8",
        # Sem o buffer do nginx: cada linha sai na hora.
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


# --- links -------------------------------------------------------------------------------------


def _by_category(items: Sequence[ToolLink]) -> list[tuple[str, list[ToolLink]]]:
    """Os links já vêm na ordem das categorias (sem categoria por último): só os agrupa."""
    return [
        (group[0].category or "", group)
        for _, it in groupby(items, key=lambda x: (x.category or "").lower())
        if (group := list(it))
    ]


async def _links_context(
    page: LoggedPage,
    db: DB,
    *,
    creating: str = "",
    editing: str = "",
    form: dict[str, str] | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    actor = page.auth.actor
    shared, mine = await links.list_for(db, actor.user_id)
    edited = None
    if (editing_id := ipcalc.digits(editing, 18)) is not None:
        try:
            edited = await links.load(db, actor, editing_id)
        except HTTPException:
            edited = None
    if creating not in ("empresa", "meu") or (
        creating == "empresa" and not page.can(P.ADMIN_SETTINGS)
    ):
        creating = ""
    if edited and form is None:
        form = {
            "title": edited.title,
            "url": edited.url,
            "category": edited.category or "",
            "description": edited.description or "",
        }
    return {
        "shared": _by_category(shared),
        "mine": _by_category(mine),
        "can_share": page.can(P.ADMIN_SETTINGS),
        "categories": await links.categories(db, actor.user_id),
        "edited": edited,
        "creating": creating,
        "form": form or {},
        "error": error,
        "back": LINKS,
    }


@router.post(URL + "/links")
async def save_link(
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    id: Field = "",
    tipo: Field = "meu",
    title: Field = "",
    url: Field = "",
    category: Field = "",
    description: Field = "",
) -> Response:
    """Cria (com `tipo`: empresa ou meu) ou, com `id`, edita um link."""
    check_csrf(page, csrf_token)
    data = links.LinkData(title=title, url=url, category=category, description=description)
    link_id = ipcalc.digits(id, 18)
    try:
        await links.save(db, page.auth.actor, data, shared=tipo == "empresa", link_id=link_id)
    except HTTPException as exc:
        if link_id is not None and exc.status_code in (403, 404):
            # O link não é desta pessoa (ou sumiu): o painel não reabre, o aviso vai na lista.
            response = RedirectResponse(LINKS, status_code=303)
            page.flash(response, ("error", page.api_message(exc)))
            return response
        form = {"title": title, "url": url, "category": category, "description": description}
        return await _render(
            page,
            db,
            "links",
            status_code=exc.status_code,
            creating="" if link_id else tipo,
            editing=id,
            form=form,
            error=page.api_message(exc),
        )
    response = RedirectResponse(LINKS, status_code=303)
    page.flash(response, ("success", page.t("ferramentas.links.salvo")))
    return response


@router.post(URL + "/links/{link_id}/apagar")
async def delete_link(
    link_id: int, page: LoggedPageDep, db: DB, csrf_token: Field = ""
) -> Response:
    check_csrf(page, csrf_token)
    response = RedirectResponse(LINKS, status_code=303)
    try:
        await links.delete(db, page.auth.actor, link_id)
    except HTTPException as exc:
        page.flash(response, ("error", page.api_message(exc)))
        return response
    page.flash(response, ("success", page.t("ferramentas.links.apagado")))
    return response
