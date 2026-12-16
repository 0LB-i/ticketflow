"""O cliente do servidor de API de um assistente de IA (a API Responses: `POST /v1/responses`;
ex.: o Hermes, com `API_SERVER_ENABLED`): testar a conexão e perguntar."""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx2
import structlog

log = structlog.get_logger(__name__)

# O Hermes ignora o nome do modelo sem `provider`; é o nome que os exemplos dele usam.
MODEL = "hermes-agent"
# Uma tarefa grande (ex.: criar dashboards) leva dezenas de minutos. Com o streaming, os eventos
# mantêm a conexão viva e mostram o andamento; o prazo é do pedido inteiro, abaixo do prazo da
# tarefa no worker (`worker.SLOW_LEASE`, 40 min), para outra fila não pegá-la no meio.
SECONDS = 35 * 60
CHECK_SECONDS = 10

DOWN = "O assistente não respondeu: confira o endereço e se o servidor de API dele está ligado."
BAD_KEY = "O assistente recusou a chave."
REFUSED = "O assistente recusou o pedido."
NO_TEXT = "O assistente respondeu sem texto."
CUT = "O assistente parou de responder no meio do trabalho."
TOO_LONG = "O assistente passou do prazo para responder."

# O que o assistente está fazendo: o nome da ferramenta em uso (a cada uma que começa).
Progress = Callable[[str], Awaitable[None]]
# O que ele diz no meio do trabalho (os comentários, `phase: commentary`), a cada um que chega.
Note = Callable[[str], Awaitable[None]]


class AgentError(Exception):
    """O assistente não respondeu ou recusou o pedido (a mensagem vai para a tela ou o log)."""


def _client(key: str, seconds: float) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(timeout=seconds, headers={"Authorization": f"Bearer {key}"})


def _check(response: httpx2.Response) -> None:
    if response.status_code in (401, 403):
        raise AgentError(BAD_KEY)
    if response.status_code != 200:
        log.warning("assistente_recusou", status=response.status_code, body=response.text[:500])
        raise AgentError(REFUSED)


async def check(url: str, key: str) -> None:
    """Confere o endereço e a chave (`GET /v1/models`, que pede a chave) sem rodar o assistente."""
    try:
        async with _client(key, CHECK_SECONDS) as client:
            response = await client.get(url + "/v1/models")
    except httpx2.TransportError as e:
        raise AgentError(DOWN) from e
    _check(response)


def _text(item: dict[str, Any]) -> str:
    """O texto (`output_text`) de uma mensagem do assistente."""
    parts = [
        content.get("text", "").strip()
        for content in item.get("content") or []
        if content.get("type") == "output_text"
    ]
    return "\n\n".join(p for p in parts if p)


def _commentary(item: dict[str, Any]) -> bool:
    return item.get("type") == "message" and item.get("phase") == "commentary"


def _reply_text(data: dict[str, Any]) -> str:
    """O texto das mensagens do assistente, sem os comentários do meio do trabalho (já foram,
    pelo `note`) nem as chamadas de ferramentas."""
    parts = [
        _text(item)
        for item in data.get("output") or []
        if item.get("type") == "message" and not _commentary(item)
    ]
    return "\n\n".join(p for p in parts if p)


def _tool(item: dict[str, Any]) -> str | None:
    """O nome da ferramenta que o item começa (`function_call`, `mcp_call`...); None se o item é
    uma mensagem. A de um servidor MCP vai pelo nome do servidor (`mcp_zabbix_get_hosts` e o
    `server_label` `zabbix` → "Zabbix")."""
    if item.get("type") in (None, "message", "reasoning"):
        return None
    server = item.get("server_label")
    name = item.get("name") or ""
    if not server and name.startswith("mcp_"):
        server = name.removeprefix("mcp_").split("_", 1)[0]
    return server.capitalize() if server else name or None


async def _events(response: httpx2.Response) -> AsyncIterator[dict[str, Any]]:
    """Os eventos do streaming (SSE): as linhas `data:` de cada um, até a linha em branco. As
    outras (`event:`, os comentários que mantêm a conexão viva) não importam: o tipo vem no
    `type` do JSON."""
    data: list[str] = []
    async for line in response.aiter_lines():
        if line.startswith("data:"):
            data.append(line.removeprefix("data:").removeprefix(" "))
        elif not line and data:
            yield json.loads("\n".join(data))
            data = []


async def _completed(response: httpx2.Response, progress: Progress, note: Note) -> dict[str, Any]:
    """A resposta do evento `response.completed`, avisando `progress` de cada ferramenta que o
    assistente começa a usar e `note` de cada comentário do meio do trabalho."""
    async for event in _events(response):
        kind = event.get("type")
        if kind == "response.completed":
            return event.get("response") or {}
        if kind in ("response.failed", "error"):
            log.warning("assistente_falhou", evento=json.dumps(event)[:500])
            raise AgentError(REFUSED)
        if kind != "response.output_item.added":
            continue
        item = event.get("item") or {}
        if _commentary(item):
            if text := _text(item):
                await note(text)
        elif tool := _tool(item):
            await progress(tool)
    raise AgentError(CUT)


async def ask(
    url: str,
    key: str,
    *,
    session: str,
    instructions: str,
    text: str,
    request_id: str,
    progress: Progress,
    note: Note,
) -> str:
    """A resposta do assistente, na sessão da conversa, pelo streaming (`stream: true`): os
    eventos chegam enquanto ele trabalha, e a conexão não fica parada até cair. A mesma
    `Idempotency-Key` na nova tentativa: o assistente devolve a resposta que já deu, sem rodar de
    novo (se ela vier num JSON só, também serve)."""
    try:
        async with (
            asyncio.timeout(SECONDS),
            _client(key, SECONDS) as client,
            client.stream(
                "POST",
                url + "/v1/responses",
                json={
                    "model": MODEL,
                    "input": text,
                    "instructions": instructions,
                    "conversation": session,
                    "store": True,
                    "stream": True,
                },
                headers={"Idempotency-Key": request_id, "X-Hermes-Session-Key": session},
            ) as response,
        ):
            if response.status_code != 200:
                await response.aread()
            _check(response)
            if response.headers.get("content-type", "").startswith("application/json"):
                data = json.loads(await response.aread())
            else:
                data = await _completed(response, progress, note)
    except httpx2.TransportError as e:
        raise AgentError(DOWN) from e
    except TimeoutError as e:
        raise AgentError(TOO_LONG) from e
    reply = _reply_text(data)
    if not reply:
        raise AgentError(NO_TEXT)
    return reply
