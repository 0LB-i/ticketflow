"""O cliente do servidor de API de um assistente de IA (a API Responses: `POST /v1/responses`;
ex.: o Hermes, com `API_SERVER_ENABLED`): testar a conexão e perguntar."""

from typing import Any

import httpx2
import structlog

log = structlog.get_logger(__name__)

# O Hermes ignora o nome do modelo sem `provider`; é o nome que os exemplos dele usam.
MODEL = "hermes-agent"
# O assistente pode levar minutos (ferramentas, buscas); a tarefa é das demoradas (worker.SLOW).
SECONDS = 600
CHECK_SECONDS = 10

DOWN = "O assistente não respondeu: confira o endereço e se o servidor de API dele está ligado."
BAD_KEY = "O assistente recusou a chave."
REFUSED = "O assistente recusou o pedido."
NO_TEXT = "O assistente respondeu sem texto."


class AgentError(Exception):
    """O assistente não respondeu ou recusou o pedido (a mensagem vai para a tela ou o log)."""


def _client(key: str, seconds: float) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(timeout=seconds, headers={"Authorization": f"Bearer {key}"})


async def _request(
    url: str, key: str, method: str, path: str, seconds: float, **kwargs: Any
) -> httpx2.Response:
    try:
        async with _client(key, seconds) as client:
            response = await client.request(method, url + path, **kwargs)
    except httpx2.TransportError as e:
        raise AgentError(DOWN) from e
    if response.status_code in (401, 403):
        raise AgentError(BAD_KEY)
    if response.status_code != 200:
        log.warning("assistente_recusou", status=response.status_code, body=response.text[:500])
        raise AgentError(REFUSED)
    return response


async def check(url: str, key: str) -> None:
    """Confere o endereço e a chave (`GET /v1/models`, que pede a chave) sem rodar o assistente."""
    await _request(url, key, "GET", "/v1/models", CHECK_SECONDS)


def _reply_text(data: dict[str, Any]) -> str:
    """O texto das mensagens do assistente (`output_text`), sem os comentários do meio do
    trabalho (`phase: commentary`) nem as chamadas de ferramentas."""
    parts = [
        content.get("text", "").strip()
        for item in data.get("output") or []
        if item.get("type") == "message" and item.get("phase") != "commentary"
        for content in item.get("content") or []
        if content.get("type") == "output_text"
    ]
    return "\n\n".join(p for p in parts if p)


async def ask(
    url: str, key: str, *, session: str, instructions: str, text: str, request_id: str
) -> str:
    """A resposta do assistente, na sessão da conversa. A mesma `Idempotency-Key` na nova
    tentativa: o assistente devolve a resposta que já deu, sem rodar de novo."""
    response = await _request(
        url,
        key,
        "POST",
        "/v1/responses",
        SECONDS,
        json={
            "model": MODEL,
            "input": text,
            "instructions": instructions,
            "conversation": session,
            "store": True,
        },
        headers={"Idempotency-Key": request_id, "X-Hermes-Session-Key": session},
    )
    reply = _reply_text(response.json())
    if not reply:
        raise AgentError(NO_TEXT)
    return reply
