"""Os avisos do banco para as telas do chat (SSE: a do WhatsApp e a do chat interno), no lugar de
perguntar a cada 3 e 5 s.

Os gatilhos das migrações 0001, 0002 e 0006 avisam no canal `whatsapp` do PostgreSQL
(LISTEN/NOTIFY) quando muda uma conversa ou o chat interno, no commit, venha a mudança do worker ou
das telas (`whatsapp_notify_chat`, `whatsapp_notify_unread` e `whatsapp_notify_internal`), e
quando muda o acesso de alguém aos números (`whatsapp_notify_access`). Cada processo do
app tem uma central (`Hub`, no lifespan): uma conexão só, fora do pool, que escuta o canal e repassa
a cada tela aberta (`GET /whatsapp/eventos`, `stream`). A tela atualiza a lista e, se mudou a
conversa aberta, as mensagens (static/js/whatsapp.js).
"""

import asyncio
import contextlib
import json
import signal
import threading
from collections.abc import AsyncIterator, Iterable
from types import FrameType
from typing import Any

import psycopg
import structlog
from sqlalchemy.engine import make_url

log = structlog.get_logger(__name__)

CHANNEL = "whatsapp"
QUEUE = 1000  # avisos guardados por tela; cheia, ela recebe "tudo mudou"
RETRY = 2.0  # s entre as tentativas de voltar a escutar
EVERYTHING: dict[str, Any] = {"tudo": True}  # avisos perdidos (a escuta caiu, a fila encheu)
KEEPALIVE = 15.0  # s: um comentário, para o nginx (60 s sem dados) e o navegador
LIFETIME = 300.0  # s: a tela reconecta sozinha (e relê os números da pessoa)
RECONNECT = 2000  # ms que o navegador espera para reconectar


class Hub:
    def __init__(self, database_url: str) -> None:
        url = make_url(database_url).set(drivername="postgresql")
        self._url = url.render_as_string(hide_password=False)
        self._queues: set[asyncio.Queue[dict[str, Any]]] = set()
        self._task: asyncio.Task[None] | None = None
        # O processo vai parar: os streams terminam (o uvicorn espera as conexões abertas).
        self.stopping = asyncio.Event()

    def stop_on_signals(self) -> None:
        """No uvicorn (o systemd e o --reload mandam SIGTERM; o Ctrl+C, SIGINT): antes do tratador
        dele, encerra os streams. Sem isso, ele esperaria para sempre as telas abertas."""
        if threading.current_thread() is not threading.main_thread():
            return  # fora da thread principal (os testes), sem sinais
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous = signal.getsignal(sig)

            def handler(signum: int, frame: FrameType | None, previous: Any = previous) -> None:
                loop.call_soon_threadsafe(self.stopping.set)
                if callable(previous):
                    previous(signum, frame)
                elif previous == signal.SIG_DFL:
                    signal.signal(signum, signal.SIG_DFL)
                    signal.raise_signal(signum)

            signal.signal(sig, handler)

    @contextlib.asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
        """Os avisos para uma tela, enquanto ela está aberta. A escuta começa com a primeira."""
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._listen())
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(QUEUE)
        self._queues.add(queue)
        try:
            yield queue
        finally:
            self._queues.discard(queue)

    async def close(self) -> None:
        self.stopping.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    def publish(self, notice: dict[str, Any]) -> None:
        for queue in self._queues:
            try:
                queue.put_nowait(notice)
            except asyncio.QueueFull:
                # A tela não está lendo: em vez dos avisos guardados, "tudo mudou".
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(EVERYTHING)

    async def _listen(self) -> None:
        first = True
        while True:
            try:
                async with await psycopg.AsyncConnection.connect(
                    self._url, autocommit=True, keepalives_idle=30
                ) as conn:
                    await conn.execute(f"LISTEN {CHANNEL}")
                    if not first:
                        self.publish(EVERYTHING)  # o que mudou enquanto a escuta estava fora
                    first = False
                    async for notify in conn.notifies():
                        try:
                            self.publish(json.loads(notify.payload))
                        except ValueError:
                            log.warning("whatsapp.aviso_invalido", payload=notify.payload)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("whatsapp.avisos_sem_conexao", exc_info=True)
                await asyncio.sleep(RETRY)


def relevant(
    notices: Iterable[dict[str, Any]], channels: set[int], user_id: int
) -> tuple[set[str], bool]:
    """Dos avisos, o que é desta pessoa: as conversas dos números dela que mudaram ("*": todas) e
    se o chat interno dela mudou. A conversa lida por alguém (`pessoa`, o DELETE das não lidas)
    só muda a tela de quem leu."""
    chats: set[str] = set()
    internal = False
    for notice in notices:
        if notice.get("tudo"):
            chats.add("*")
            internal = True
        elif notice.get("canal") in channels:
            if notice.get("pessoa", user_id) == user_id:
                chats.add(str(notice["conversa"]))
        elif user_id in (notice.get("interno") or ()):
            internal = True
    return chats, internal


def access_changed(notices: Iterable[dict[str, Any]], user_id: int) -> bool:
    """Se mudou o acesso da pessoa aos números (o grupo dela, o grupo de um número, responsável)."""
    return any(n.get("acesso") == "*" or user_id in (n.get("acesso") or ()) for n in notices)


async def _next(
    queue: asyncio.Queue[dict[str, Any]], stopping: asyncio.Event, wait: float
) -> list[dict[str, Any]] | None:
    """Os avisos que chegaram (os que vieram juntos, de uma vez), ou None no prazo ou ao parar.
    As duas esperas terminam sempre: a tela que fecha cancela o stream no meio do asyncio.wait."""
    get = asyncio.ensure_future(queue.get())
    stop = asyncio.ensure_future(stopping.wait())
    try:
        done, _ = await asyncio.wait({get, stop}, timeout=wait, return_when=asyncio.FIRST_COMPLETED)
    finally:
        get.cancel()
        stop.cancel()
    if get not in done:
        return None
    notices = [get.result()]
    while not queue.empty():
        notices.append(queue.get_nowait())
    return notices


async def stream(hub: Hub, channels: set[int], user_id: int) -> AsyncIterator[str]:
    """O SSE de uma tela: `whatsapp` com as conversas que mudaram (separadas por vírgula; "*":
    todas) e `interno`. Um comentário a cada KEEPALIVE; termina em LIFETIME, ao parar o processo e
    quando muda o acesso da pessoa (o navegador reconecta sozinho, com os números de agora, e
    atualiza a lista e a conversa aberta)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + LIFETIME
    async with hub.subscribe() as queue:
        yield f"retry: {RECONNECT}\n\n"
        while not hub.stopping.is_set() and (left := deadline - loop.time()) > 0:
            notices = await _next(queue, hub.stopping, min(KEEPALIVE, left))
            if notices is None:
                yield ": ping\n\n"
                continue
            if access_changed(notices, user_id):
                return
            chats, internal = relevant(notices, channels, user_id)
            if chats:
                yield f"event: whatsapp\ndata: {','.join(sorted(chats))}\n\n"
            if internal:
                yield "event: interno\ndata: \n\n"
