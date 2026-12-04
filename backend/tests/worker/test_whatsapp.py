"""O consumidor da ponte do WhatsApp (dentro do worker): grava os eventos e só então confirma."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session

from chamados.config import Settings
from chamados.db import revision
from chamados.db.engine import create_engine
from chamados.db.session import make_sessionmaker
from chamados.modules.jobs import service as jobs
from chamados.modules.jobs import worker
from chamados.modules.jobs.models import Job
from chamados.modules.whatsapp import consumer
from chamados.modules.whatsapp import ingest as whatsapp_ingest
from chamados.modules.whatsapp import messages as whatsapp_messages
from chamados.modules.whatsapp.bridge import DOWN, Bridge, BridgeError, media_dir
from chamados.modules.whatsapp.models import WhatsAppChannel, WhatsAppChat, WhatsAppMessage
from tests.apoio import rodar
from tests.conftest import grupo


class PonteComEventos(Bridge):
    def __init__(self, eventos: list[dict[str, Any]]) -> None:
        super().__init__(socket=None)  # type: ignore[arg-type]
        self.eventos = eventos
        self.confirmados: list[int] = []

    async def events(self, wait: int) -> list[dict[str, Any]]:
        return self.eventos

    async def ack(self, upto: int) -> None:
        self.confirmados.append(upto)


def _canal(db: Session) -> WhatsAppChannel:
    canal = WhatsAppChannel(name="Suporte", team_id=grupo(db, "Suporte").id)
    db.add(canal)
    db.commit()
    return canal


def _evento(canal: WhatsAppChannel, seq: int, wa_id: str) -> dict[str, Any]:
    return {
        "seq": seq,
        "type": "message",
        "channel": str(canal.public_id),
        "id": wa_id,
        "jid": "5511999990000@s.whatsapp.net",
        "from_me": False,
        "ts": 1763470000,
        "kind": "text",
        "text": "Oi",
    }


def test_grava_e_confirma_ate_o_ultimo(db: Session, settings: Settings) -> None:
    canal = _canal(db)
    ponte = PonteComEventos([_evento(canal, 7, "A"), _evento(canal, 9, "B")])

    async def lote(sm: async_sessionmaker[AsyncSession]) -> int:
        return await consumer.drain(sm, ponte, media_dir(settings), 0)

    assert rodar(settings, lote) == 2
    assert ponte.confirmados == [9]
    assert sorted(db.scalars(select(WhatsAppMessage.wa_id))) == ["A", "B"]


def test_evento_que_o_banco_recusa_nao_trava_os_outros(db: Session, settings: Settings) -> None:
    """Texto com NUL o PostgreSQL nunca aceita: sem descartar, o lote voltaria para sempre."""
    canal = _canal(db)
    ruim = {**_evento(canal, 2, "RUIM"), "text": "a\x00b"}
    ponte = PonteComEventos([_evento(canal, 1, "A"), ruim, _evento(canal, 3, "B")])

    async def lote(sm: async_sessionmaker[AsyncSession]) -> int:
        return await consumer.drain(sm, ponte, media_dir(settings), 0)

    assert rodar(settings, lote) == 3
    assert ponte.confirmados == [3]
    assert sorted(db.scalars(select(WhatsAppMessage.wa_id))) == ["A", "B"]


def test_sem_gravar_nao_confirma(
    db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Se a gravação falha, a ponte guarda os eventos e entrega de novo."""
    canal = _canal(db)
    ponte = PonteComEventos([_evento(canal, 1, "A")])

    async def falha(_db: AsyncSession, _events: Any, _media: Path) -> None:
        raise RuntimeError("banco fora do ar")

    monkeypatch.setattr(whatsapp_ingest, "ingest", falha)

    async def lote(sm: async_sessionmaker[AsyncSession]) -> int:
        return await consumer.drain(sm, ponte, media_dir(settings), 0)

    with pytest.raises(RuntimeError):
        rodar(settings, lote)
    assert ponte.confirmados == []


def test_sem_a_ponte_espera_e_para_com_o_worker(settings: Settings) -> None:
    """Sem a ponte instalada, o consumidor espera e sai no pedido de parada."""

    async def roda(sm: async_sessionmaker[AsyncSession]) -> None:
        stop = asyncio.Event()
        tarefa = asyncio.create_task(consumer.run(sm, settings, stop))
        await asyncio.sleep(0.2)
        stop.set()
        await asyncio.wait_for(tarefa, 2)

    rodar(settings, roda)


def test_falha_na_gravacao_nao_derruba_o_consumidor(
    db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Um erro qualquer (não só a ponte fora) vai para o log, e o consumidor tenta de novo."""
    canal = _canal(db)
    ponte = PonteComEventos([_evento(canal, 1, "A")])
    tentativas: list[int] = []

    async def falha_uma_vez(
        sm: async_sessionmaker[AsyncSession], b: Bridge, media: Path, wait: int
    ) -> int:
        tentativas.append(1)
        if len(tentativas) == 1:
            raise RuntimeError("coluna não existe")
        return await original(sm, b, media, wait)

    original = consumer.drain
    monkeypatch.setattr(consumer, "drain", falha_uma_vez)
    monkeypatch.setattr(consumer, "get_bridge", lambda _s: ponte)
    monkeypatch.setattr(consumer, "RETRY_S", 0.05)

    async def roda(sm: async_sessionmaker[AsyncSession]) -> None:
        stop = asyncio.Event()
        tarefa = asyncio.create_task(consumer.run(sm, settings, stop))
        for _ in range(100):
            if ponte.confirmados:
                break
            await asyncio.sleep(0.05)
        stop.set()
        await asyncio.wait_for(tarefa, 2)

    rodar(settings, roda)
    # A ponte falsa entrega de novo depois da confirmação: a mensagem entra uma vez só.
    assert len(tentativas) >= 2 and ponte.confirmados[0] == 1
    assert list(db.scalars(select(WhatsAppMessage.wa_id))) == ["A"]


def test_falhas_seguidas_esperam_cada_vez_mais() -> None:
    """Um erro que se repete não regrava o lote a cada 5 s (cada tentativa desfeita incha os
    índices): a espera dobra até 5 min."""
    esperas = [consumer._backoff(n) for n in range(1, 9)]
    assert esperas == [5, 10, 20, 40, 80, 160, 300, 300]


@pytest.mark.parametrize("conhecida", [True, False])
def test_banco_atrasado_espera_a_migracao_sem_gravar(
    db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch, conhecida: bool
) -> None:
    """O código novo subiu antes do `chamados db upgrade`: o consumidor não tenta gravar (cada
    tentativa desfeita incharia os índices) e os eventos ficam na ponte. Com o banco numa migração
    que o código não conhece (mais nova), grava como sempre."""
    canal = _canal(db)
    ponte = PonteComEventos([_evento(canal, 1, "A")])
    atual = db.scalar(text("SELECT version_num FROM alembic_version"))
    monkeypatch.setattr(
        revision, "code_revisions", lambda: ({atual} if conhecida else set(), "nova")
    )
    monkeypatch.setattr(consumer, "get_bridge", lambda _s: ponte)
    monkeypatch.setattr(consumer, "RETRY_S", 0.05)

    async def roda(sm: async_sessionmaker[AsyncSession]) -> None:
        stop = asyncio.Event()
        tarefa = asyncio.create_task(consumer.run(sm, settings, stop))
        for _ in range(10):
            if ponte.confirmados:
                break
            await asyncio.sleep(0.05)
        stop.set()
        await asyncio.wait_for(tarefa, 2)

    rodar(settings, roda)
    gravadas = list(db.scalars(select(WhatsAppMessage.wa_id)))
    if conhecida:
        assert ponte.confirmados == [] and gravadas == []
    else:
        assert ponte.confirmados[0] == 1 and gravadas == ["A"]


def _pendente(db: Session, canal: WhatsAppChannel) -> WhatsAppMessage:
    chat = WhatsAppChat(channel_id=canal.id, jid="5511999990000@s.whatsapp.net")
    db.add(chat)
    db.flush()
    mensagem = WhatsAppMessage(
        chat_id=chat.id,
        wa_id=whatsapp_messages.new_wa_id(),
        from_me=True,
        kind="text",
        body="Oi",
        status="pending",
        sent_at=datetime.now(UTC),
    )
    db.add(mensagem)
    db.commit()
    return mensagem


class PonteFora(Bridge):
    def __init__(self) -> None:
        super().__init__(socket=None)  # type: ignore[arg-type]

    async def send_text(self, *_args: Any, **_kwargs: Any) -> None:
        raise BridgeError(DOWN)


def test_envio_que_esgota_as_tentativas_fica_como_nao_enviado(
    db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    mensagem = _pendente(db, _canal(db))
    db.add(Job(task="whatsapp.send", args={"message_id": mensagem.id}, attempts=4))
    db.commit()
    monkeypatch.setattr(worker, "get_bridge", lambda _s: PonteFora())

    async def ultima(sm: async_sessionmaker[AsyncSession]) -> bool:
        return await jobs.run_next(sm, settings, worker.TASKS, worker.GAVE_UP)

    assert rodar(settings, ultima)
    db.expire_all()
    assert db.scalar(select(Job.status)) == "failed"
    assert mensagem.status == "failed"


def test_entregue_que_chega_durante_o_envio_nao_volta_para_enviada(
    db: Session, settings: Settings
) -> None:
    """O worker grava o "entregue" enquanto a ponte ainda responde ao envio."""
    mensagem = _pendente(db, _canal(db))

    async def roda(sm: async_sessionmaker[AsyncSession]) -> None:
        class PonteRapida(Bridge):
            def __init__(self) -> None:
                super().__init__(socket=None)  # type: ignore[arg-type]

            async def send_text(self, *_args: Any, **_kwargs: Any) -> None:
                async with sm() as outra:
                    await outra.execute(
                        update(WhatsAppMessage)
                        .where(WhatsAppMessage.id == mensagem.id)
                        .values(status="delivered")
                    )
                    await outra.commit()

        async with sm() as s:
            await whatsapp_messages.retry_send(s, PonteRapida(), mensagem.id)

    rodar(settings, roda)
    db.expire_all()
    assert mensagem.status == "delivered"


def test_envio_demorado_nao_segura_transacao_aberta(db: Session, settings: Settings) -> None:
    """Subir um vídeo passa do prazo de transação parada: a sessão não pode ficar numa transação
    durante a chamada à ponte, ou o PostgreSQL a derruba e o envio se repete."""
    mensagem = _pendente(db, _canal(db))

    class PonteLenta(Bridge):
        def __init__(self) -> None:
            super().__init__(socket=None)  # type: ignore[arg-type]

        async def send_text(self, *_args: Any, **_kwargs: Any) -> None:
            await asyncio.sleep(1.5)

    async def main() -> None:
        engine = create_engine(settings.database_url, idle_in_transaction="1s")
        try:
            async with make_sessionmaker(engine)() as s:
                await whatsapp_messages.retry_send(s, PonteLenta(), mensagem.id)
        finally:
            await engine.dispose()

    asyncio.run(main())
    db.expire_all()
    assert mensagem.status == "sent"
