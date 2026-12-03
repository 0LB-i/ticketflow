"""Os avisos do chat para as telas (modules/whatsapp/push.py): o que é de cada pessoa e o stream."""

import asyncio
import contextlib
import os
import signal
from collections.abc import AsyncGenerator
from typing import Any, cast

from chamados.modules.whatsapp import push


def test_cada_pessoa_recebe_so_os_avisos_dela() -> None:
    avisos: list[dict[str, Any]] = [
        {"canal": 1, "conversa": "a"},
        {"canal": 1, "conversa": "a"},
        {"canal": 2, "conversa": "b"},  # de um número que ela não atende
        {"interno": [7, 8]},
    ]
    assert push.relevant(avisos, {1}, 7) == ({"a"}, True)
    assert push.relevant(avisos, {1, 2}, 9) == ({"a", "b"}, False)
    assert push.relevant([{"interno": [8]}], {1}, 7) == (set(), False)
    # A conversa lida por alguém (as não lidas dele) só muda a tela de quem leu.
    lida = [{"canal": 1, "conversa": "a", "pessoa": 7}]
    assert push.relevant(lida, {1}, 7) == ({"a"}, False)
    assert push.relevant(lida, {1}, 9) == (set(), False)
    # A escuta caiu ou a fila encheu: tudo pode ter mudado.
    assert push.relevant([push.EVERYTHING], set(), 7) == ({"*"}, True)


def test_o_stream_avisa_responde_e_termina_ao_parar(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(push, "KEEPALIVE", 0.05)

    async def ler() -> list[str]:
        # Sem banco: a escuta não conecta (e tenta de novo); os avisos entram por publish.
        hub = push.Hub("postgresql+psycopg://ninguem@127.0.0.1:1/nada")
        stream = push.stream(hub, {1}, 7)
        partes = [await anext(stream)]
        hub.publish({"canal": 1, "conversa": "b"})
        hub.publish({"canal": 1, "conversa": "a"})
        hub.publish({"interno": [7]})
        partes.append(await anext(stream))
        partes.append(await anext(stream))
        partes.append(await anext(stream))  # nada em KEEPALIVE: o comentário
        hub.stopping.set()  # o processo vai parar: o stream termina
        partes.extend([parte async for parte in stream])
        await hub.close()
        return partes

    partes = asyncio.run(ler())
    assert partes[:4] == [
        "retry: 2000\n\n",
        "event: whatsapp\ndata: a,b\n\n",  # os que vieram juntos, numa mensagem só
        "event: interno\ndata: \n\n",
        ": ping\n\n",
    ]
    assert set(partes[4:]) <= {": ping\n\n"}


def test_parar_o_processo_encerra_os_streams() -> None:
    """O uvicorn espera as conexões abertas antes de sair (o --reload, o restart): no SIGTERM, os
    streams terminam, e o tratador dele (aqui, `uvicorn`) continua sendo chamado."""
    recebidos: list[int] = []
    antes = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}

    def uvicorn(sig: int, frame: object) -> None:
        recebidos.append(sig)

    signal.signal(signal.SIGTERM, uvicorn)
    try:

        async def ler() -> list[str]:
            hub = push.Hub("postgresql+psycopg://ninguem@127.0.0.1:1/nada")
            hub.stop_on_signals()
            stream = push.stream(hub, {1}, 7)
            assert await anext(stream) == "retry: 2000\n\n"
            os.kill(os.getpid(), signal.SIGTERM)
            resto = [parte async for parte in stream]  # termina, sem esperar LIFETIME
            await hub.close()
            return resto

        assert asyncio.run(asyncio.wait_for(ler(), 5)) in ([], [": ping\n\n"])
        assert recebidos == [signal.SIGTERM]
    finally:
        for sig, tratador in antes.items():
            signal.signal(sig, tratador)


def test_o_stream_termina_quando_muda_o_acesso_da_pessoa() -> None:
    """Os números da pessoa são lidos ao conectar: mudou o acesso dela (ou o de todos, "*"), o
    stream termina, e o navegador reconecta com os números de agora."""

    async def ler(pessoa: int, aviso: dict[str, Any]) -> list[str] | str:
        hub = push.Hub("postgresql+psycopg://ninguem@127.0.0.1:1/nada")
        stream = push.stream(hub, {1}, pessoa)
        await anext(stream)
        hub.publish(aviso)
        hub.publish({"canal": 1, "conversa": "a"})
        try:
            return await asyncio.wait_for(anext(stream), 1)
        except StopAsyncIteration:
            return []
        finally:
            await hub.close()

    def resultado(pessoa: int, aviso: dict[str, Any]) -> list[str] | str:
        return asyncio.run(ler(pessoa, aviso))

    assert resultado(7, {"acesso": [7, 8]}) == []
    assert resultado(7, {"acesso": "*"}) == []
    assert resultado(9, {"acesso": [7, 8]}) == "event: whatsapp\ndata: a\n\n"


def test_desconectar_nao_deixa_tarefas_penduradas() -> None:
    """A tela fechou: o Starlette cancela o stream no meio da espera (`_next`). As esperas pela
    fila e pela parada do processo não podem ficar para trás (eram duas por desconexão)."""

    async def desconectar_varias_vezes() -> tuple[int, int]:
        hub = push.Hub("postgresql+psycopg://ninguem@127.0.0.1:1/nada")
        for _ in range(20):
            stream = cast(AsyncGenerator[str], push.stream(hub, {1}, 7))
            await anext(stream)
            leitura = asyncio.ensure_future(anext(stream))
            await asyncio.sleep(0.01)  # esperando o próximo aviso
            leitura.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await leitura
            await stream.aclose()
        await asyncio.sleep(0.01)
        sobras = asyncio.all_tasks() - {asyncio.current_task(), hub._task}
        esperas = len(hub.stopping._waiters)
        await hub.close()
        return len(sobras), esperas

    assert asyncio.run(desconectar_varias_vezes()) == (0, 0)
