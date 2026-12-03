"""Outbox, fila de tarefas e worker (F1-S4-03, docs/03 "Eventos de domínio")."""

import asyncio
import os
import signal
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session

from chamados import cli
from chamados.config import Settings
from chamados.core.timezone import LOCAL_TZ
from chamados.db import revision
from chamados.db.engine import create_engine
from chamados.db.session import make_sessionmaker
from chamados.modules.jobs import service, worker
from chamados.modules.jobs.models import Job, OutboxEvent
from chamados.modules.tickets.models import Ticket
from tests.apoio import API, registrar, rodar


def eventos_do_outbox(db: Session) -> list[OutboxEvent]:
    db.expire_all()
    return list(db.scalars(select(OutboxEvent).order_by(OutboxEvent.id)))


# --- outbox -----------------------------------------------------------------------------------


def test_eventos_do_chamado_vao_para_o_outbox(
    client: TestClient,
    cenario: dict[str, Any],
    db: Session,
) -> None:
    numero = registrar(client, cenario)["number"]
    ticket = db.scalars(select(Ticket).where(Ticket.number == numero)).one()
    r = client.post(f"{API}/{numero}/comments", json={"body": "Troquei o toner."})
    assert r.status_code == 201, r.text
    # O comentário de uma ação vai no evento dela (comment_id), sem um comment.created à parte.
    acao = {"action": "wait", "comment": "Aguardando o fornecedor"}
    assert client.post(f"{API}/{numero}/transitions", json=acao).status_code == 200

    criado, comentario, espera = eventos_do_outbox(db)
    assert criado.event_type == "ticket.created"
    assert criado.payload["ticket_id"] == ticket.id
    assert criado.payload["actor_user_id"] == ticket.created_by_id
    assert criado.payload["data"]["assignee"]["id"] == cenario["ana"]
    assert criado.processed_at is None
    # O comentário novo não vai para o histórico (ele é o próprio registro), mas vai para o
    # outbox: as notificações (docs/10 §10.10) precisam dele.
    assert comentario.event_type == "comment.created"
    assert comentario.payload["ticket_id"] == ticket.id
    assert comentario.payload["data"]["comment_id"] == r.json()["id"]
    assert espera.event_type == "ticket.status_changed"
    assert "comment_id" in espera.payload["data"]


# --- fila -------------------------------------------------------------------------------------


def test_dois_workers_nao_pegam_a_mesma_tarefa(db: Session, settings: Settings) -> None:
    db.add_all(Job(task="teste.espera", args={"n": n}) for n in range(3))
    db.commit()
    rodando: list[int] = []

    async def tres_workers(sm: async_sessionmaker[AsyncSession]) -> list[bool]:
        # Cada tarefa só termina quando as três estão rodando ao mesmo tempo: sem o SKIP LOCKED,
        # um worker esperaria o lock do outro, a espera estouraria e a tarefa rodaria de novo.
        todas = asyncio.Event()

        async def espera(_db: AsyncSession, _s: Settings, args: dict[str, Any]) -> None:
            rodando.append(args["n"])
            if len(rodando) == 3:
                todas.set()
            await asyncio.wait_for(todas.wait(), 5)

        tasks = {"teste.espera": espera}
        result = await asyncio.gather(*(service.run_next(sm, settings, tasks) for _ in range(3)))
        return [*result, await service.run_next(sm, settings, tasks)]

    assert rodar(settings, tres_workers) == [True, True, True, False]
    assert sorted(rodando) == [0, 1, 2]
    db.expire_all()
    for job in db.scalars(select(Job)):
        assert (job.status, job.attempts, job.last_error) == ("done", 1, None)
        assert job.finished_at is not None


def test_tarefa_que_falha_volta_com_espera_e_tem_limite(db: Session, settings: Settings) -> None:
    db.add(Job(task="teste.falha", max_attempts=3))
    db.commit()

    async def falha(_db: AsyncSession, _s: Settings, _args: dict[str, Any]) -> None:
        raise RuntimeError("SMTP fora do ar")

    def tentar() -> bool:
        return rodar(settings, lambda sm: service.run_next(sm, settings, {"teste.falha": falha}))

    def estado() -> tuple[str, int, str | None, timedelta]:
        db.commit()  # transação nova: o now() é o de agora
        job = db.scalars(select(Job)).one()
        espera = db.scalar(select(Job.run_after - func.now()))
        assert espera is not None
        return job.status, job.attempts, job.last_error, espera

    def ja_pode() -> None:
        db.execute(text("UPDATE jobs SET run_after = now() - interval '1 second'"))
        db.commit()

    assert tentar()
    status, tentativas, erro, espera = estado()
    assert (status, tentativas) == ("queued", 1)
    assert erro is not None and "SMTP fora do ar" in erro
    assert timedelta(seconds=25) < espera <= timedelta(seconds=30)
    assert not tentar()  # ainda esperando

    ja_pode()
    assert tentar()
    status, tentativas, _, espera = estado()
    assert (status, tentativas) == ("queued", 2)
    assert timedelta(seconds=115) < espera <= timedelta(minutes=2)

    ja_pode()
    assert tentar()
    status, tentativas, erro, _ = estado()
    assert (status, tentativas) == ("failed", 3)
    assert db.scalars(select(Job.finished_at)).one() is not None
    ja_pode()
    assert not tentar()  # falhou de vez: não volta


def test_tarefa_nao_segura_transacao_aberta(db: Session, settings: Settings) -> None:
    """A tarefa roda sem transação aberta na fila: com o prazo de transação parada curto, uma
    tarefa mais longa que ele termina (antes, a trava da linha segurava a transação até o fim, e
    o envio de um vídeo impedia o vacuum de limpar o banco por até 30 min)."""
    db.add(Job(task="teste.longa"))
    db.commit()

    async def longa(_db: AsyncSession, _s: Settings, _args: dict[str, Any]) -> None:
        await asyncio.sleep(1.5)

    async def main() -> bool:
        engine = create_engine(settings.database_url, idle_in_transaction="1s")
        try:
            return await service.run_next(
                make_sessionmaker(engine), settings, {"teste.longa": longa}
            )
        finally:
            await engine.dispose()

    assert asyncio.run(main())
    db.expire_all()
    job = db.scalars(select(Job)).one()
    assert (job.status, job.attempts, job.last_error) == ("done", 1, None)


def test_mesmo_grupo_na_ordem_outros_ao_mesmo_tempo(db: Session, settings: Settings) -> None:
    """As tarefas da mesma conversa rodam uma por vez, na ordem; as de outra, ao mesmo tempo."""
    db.add_all(
        [
            Job(task="teste.envio", args={"n": "a1"}, group_key="a"),
            Job(task="teste.envio", args={"n": "a2"}, group_key="a"),
            Job(task="teste.envio", args={"n": "b1"}, group_key="b"),
        ]
    )
    db.commit()
    rodaram: list[str] = []

    async def main(sm: async_sessionmaker[AsyncSession]) -> list[bool]:
        duas = asyncio.Event()

        async def envio(_db: AsyncSession, _s: Settings, args: dict[str, Any]) -> None:
            rodaram.append(args["n"])
            if len(rodaram) == 2:
                duas.set()
            # A a1 e a b1 rodam juntas; a a2 só depois da a1.
            if len(rodaram) <= 2:
                await asyncio.wait_for(duas.wait(), 5)

        tasks = {"teste.envio": envio}
        juntas = await asyncio.gather(*(service.run_next(sm, settings, tasks) for _ in range(3)))
        return [*juntas, await service.run_next(sm, settings, tasks)]

    # Das três filas, só duas acham tarefa: a a2 espera a a1. Depois, a a2.
    assert sorted(rodar(settings, main)[:3]) == [False, True, True]
    assert sorted(rodaram[:2]) == ["a1", "b1"] and rodaram[2] == "a2"


def test_tarefa_esperando_a_hora_nao_segura_o_grupo(db: Session, settings: Settings) -> None:
    """A que espera a próxima tentativa (ou um horário marcado) não segura as outras do grupo."""
    amanha = datetime.now(UTC) + timedelta(days=1)
    db.add_all(
        [
            Job(task="teste.envio", args={"n": 1}, group_key="a", run_after=amanha),
            Job(task="teste.envio", args={"n": 2}, group_key="a"),
        ]
    )
    db.commit()
    rodaram: list[int] = []

    async def envio(_db: AsyncSession, _s: Settings, args: dict[str, Any]) -> None:
        rodaram.append(args["n"])

    def tentar() -> bool:
        return rodar(settings, lambda sm: service.run_next(sm, settings, {"teste.envio": envio}))

    assert tentar() and not tentar()
    assert rodaram == [2]


def test_nova_tentativa_nao_quebra_a_ordem_do_grupo(db: Session, settings: Settings) -> None:
    """A mais antiga esperando a próxima tentativa segura a mais nova; e, com a mais nova já
    rodando, a nova tentativa da mais antiga espera (uma por vez no grupo)."""
    depois = datetime.now(UTC) + timedelta(seconds=30)
    db.add_all(
        [
            Job(task="teste.envio", args={"n": 1}, group_key="a", attempts=1, run_after=depois),
            Job(task="teste.envio", args={"n": 2}, group_key="a"),
        ]
    )
    db.commit()
    rodaram: list[int] = []

    async def envio(_db: AsyncSession, _s: Settings, args: dict[str, Any]) -> None:
        rodaram.append(args["n"])

    def tentar() -> bool:
        return rodar(settings, lambda sm: service.run_next(sm, settings, {"teste.envio": envio}))

    assert not tentar()  # a 2 espera a nova tentativa da 1
    # A 2 rodando (pega antes, por outra fila) e a 1 pronta: a 1 espera.
    db.execute(
        text(
            "UPDATE jobs SET status = 'running', run_after = now() + interval '1 hour' "
            "WHERE args->>'n' = '2'"
        )
    )
    db.execute(
        text("UPDATE jobs SET run_after = now() - interval '1 second' WHERE args->>'n' = '1'")
    )
    db.commit()
    assert not tentar()
    # A 2 terminou: a 1 roda.
    db.execute(text("UPDATE jobs SET status = 'done' WHERE args->>'n' = '2'"))
    db.commit()
    assert tentar() and rodaram == [1]


def test_tarefa_retomada_por_outra_fila_nao_tem_o_fim_nem_o_desfecho(
    db: Session, settings: Settings
) -> None:
    """Passado o prazo, outra fila pegou a tarefa de novo: a primeira não grava o fim nem roda o
    desfecho (marcaria a mensagem como não enviada enquanto ela é reenviada)."""
    db.add(Job(task="teste.falha", max_attempts=1))
    db.commit()
    desistiu: list[bool] = []

    async def main(sm: async_sessionmaker[AsyncSession]) -> bool:
        async def falha(_db: AsyncSession, _s: Settings, _args: dict[str, Any]) -> None:
            async with sm() as outra:  # a outra fila pegou a tarefa (nova tentativa)
                await outra.execute(text("UPDATE jobs SET attempts = attempts + 1"))
                await outra.commit()
            raise RuntimeError("ponte fora do ar")

        async def desiste(_db: AsyncSession, _s: Settings, _args: dict[str, Any]) -> None:
            desistiu.append(True)

        return await service.run_next(
            sm, settings, {"teste.falha": falha}, {"teste.falha": desiste}
        )

    assert rodar(settings, main)
    assert desistiu == []
    db.expire_all()
    job = db.scalars(select(Job)).one()
    assert (job.status, job.attempts) == ("running", 2)  # é da outra fila


def test_desfecho_roda_antes_de_gravar_a_falha(db: Session, settings: Settings) -> None:
    """O desfecho roda antes do commit do `failed`: se o processo cair entre os dois, a tarefa
    volta passado o prazo e o desfecho roda de novo (antes, a mensagem ficava "enviando")."""
    db.add(Job(task="teste.falha", max_attempts=1))
    db.commit()
    visto: list[str] = []

    async def falha(_db: AsyncSession, _s: Settings, _args: dict[str, Any]) -> None:
        raise RuntimeError("ponte fora do ar")

    async def main(sm: async_sessionmaker[AsyncSession]) -> bool:
        async def desiste(_db: AsyncSession, _s: Settings, _args: dict[str, Any]) -> None:
            async with sm() as outra:
                visto.append(str(await outra.scalar(select(Job.status))))

        return await service.run_next(
            sm, settings, {"teste.falha": falha}, {"teste.falha": desiste}
        )

    assert rodar(settings, main)
    assert visto == ["running"]
    db.expire_all()
    assert db.scalars(select(Job.status)).one() == "failed"


def test_tarefa_do_worker_que_caiu_volta_depois_do_prazo(db: Session, settings: Settings) -> None:
    """O worker caiu no meio (a tarefa ficou `running`): passado o prazo, ela volta, e a
    tentativa já contada vale. Na última tentativa, falha de vez, com o desfecho."""
    passou = datetime.now(UTC) - timedelta(seconds=1)
    prazo = datetime.now(UTC) + timedelta(hours=1)  # ainda rodando
    db.add_all(
        [
            Job(task="teste.envio", args={"n": 1}, status="running", attempts=1, run_after=passou),
            Job(task="teste.envio", args={"n": 2}, status="running", attempts=1, run_after=prazo),
            Job(task="teste.envio", args={"n": 3}, status="running", attempts=5, run_after=passou),
        ]
    )
    db.commit()
    rodaram: list[int] = []
    desistiu: list[int] = []

    async def envio(_db: AsyncSession, _s: Settings, args: dict[str, Any]) -> None:
        rodaram.append(args["n"])

    async def desiste(_db: AsyncSession, _s: Settings, args: dict[str, Any]) -> None:
        desistiu.append(args["n"])

    async def main(sm: async_sessionmaker[AsyncSession]) -> list[bool]:
        tasks, gave_up = {"teste.envio": envio}, {"teste.envio": desiste}
        return [await service.run_next(sm, settings, tasks, gave_up) for _ in range(3)]

    assert rodar(settings, main) == [True, True, False]
    assert rodaram == [1] and desistiu == [3]
    db.expire_all()
    estado = {j.args["n"]: (j.status, j.attempts) for j in db.scalars(select(Job))}
    assert estado == {1: ("done", 2), 2: ("running", 1), 3: ("failed", 6)}
    falhou = db.scalars(select(Job).where(Job.status == "failed")).one()
    assert falhou.last_error == "O worker parou durante a tarefa."


# --- repasse do outbox ------------------------------------------------------------------------


async def avisar(db: AsyncSession, _settings: Settings, event: OutboxEvent) -> None:
    service.enqueue(db, "teste.avisar", ticket_id=event.payload["ticket_id"])


def repassar(settings: Settings, handlers: dict[str, service.Handler]) -> int:
    async def main(sm: async_sessionmaker[AsyncSession]) -> int:
        async with sm() as session:
            return await service.relay(session, settings, handlers)

    return rodar(settings, main)


def test_evento_de_transacao_desfeita_nao_vira_tarefa(
    client: TestClient,
    cenario: dict[str, Any],
    db: Session,
    settings: Settings,
) -> None:
    numero = registrar(client, cenario)["number"]
    url = f"{API}/{numero}/comments"
    tarefa = client.post(url, json={"body": "Primeira versão"}).json()["id"]
    assert repassar(settings, {}) == 2  # o registro e a tarefa, sem handler: só marcados
    # A edição grava o evento e depois recusa o anexo: a transação é desfeita com ele.
    editar = {"body": "Segunda versão", "attachment_ids": [str(uuid.uuid4())]}
    assert client.patch(f"{url}/{tarefa}", json=editar).status_code == 422
    assert repassar(settings, {"comment.edited": avisar}) == 0
    assert db.scalars(select(Job)).all() == []

    editar["attachment_ids"] = []
    assert client.patch(f"{url}/{tarefa}", json=editar).status_code == 200
    assert repassar(settings, {"comment.edited": avisar}) == 1
    db.expire_all()
    job = db.scalars(select(Job)).one()
    assert job.task == "teste.avisar"
    assert job.args == {"ticket_id": db.scalars(select(Ticket.id)).one()}
    assert all(e.processed_at is not None for e in eventos_do_outbox(db))
    assert repassar(settings, {"comment.edited": avisar}) == 0  # não repassa de novo


def test_handler_que_falha_nao_trava_os_outros(db: Session, settings: Settings) -> None:
    db.add_all(
        OutboxEvent(event_type=tipo, payload={"ticket_id": n})
        for n, tipo in enumerate(["teste.quebra", "ticket.created", "sem.handler"])
    )
    db.commit()

    async def quebra(session: AsyncSession, _settings: Settings, event: OutboxEvent) -> None:
        service.enqueue(session, "teste.avisar", ticket_id=-1)  # desfeito junto com a falha
        raise ValueError("payload inesperado")

    assert repassar(settings, {"teste.quebra": quebra, "ticket.created": avisar}) == 3
    quebrado, criado, sem_handler = eventos_do_outbox(db)
    assert quebrado.error == "ValueError: payload inesperado"
    assert criado.error is None and sem_handler.error is None
    assert all(e.processed_at is not None for e in (quebrado, criado, sem_handler))
    assert [j.args for j in db.scalars(select(Job))] == [{"ticket_id": 1}]


# --- rotinas ----------------------------------------------------------------------------------


def test_rotina_agendada_uma_vez_por_dia(db: Session, settings: Settings) -> None:
    rotinas = {"attachments.purge": time(3, 0)}

    def agendar(agora: datetime) -> None:
        async def main(sm: async_sessionmaker[AsyncSession]) -> None:
            async with sm() as session:
                await service.schedule(session, rotinas, agora)

        rodar(settings, main)

    # 21/10 às 23:30 em São Paulo ainda é dia 21, embora em UTC já seja 22.
    agendar(datetime(2026, 10, 22, 2, 30, tzinfo=UTC))
    agendar(datetime(2026, 10, 22, 2, 31, tzinfo=UTC))  # outro worker, ou a volta seguinte
    agendar(datetime(2026, 10, 22, 4, 0, tzinfo=UTC))  # dia 22 em São Paulo
    jobs = db.scalars(select(Job).order_by(Job.id)).all()
    assert [(j.task, j.dedup_key) for j in jobs] == [
        ("attachments.purge", "attachments.purge:2026-10-21"),
        ("attachments.purge", "attachments.purge:2026-10-22"),
    ]
    assert [j.run_after for j in jobs] == [
        datetime(2026, 10, 21, 6, 0, tzinfo=UTC),  # 03:00 em São Paulo
        datetime(2026, 10, 22, 6, 0, tzinfo=UTC),
    ]


def test_rotinas_do_worker_rodam(db: Session, settings: Settings) -> None:
    async def main(sm: async_sessionmaker[AsyncSession]) -> list[bool]:
        async with sm() as session:  # agendadas para ontem: já estão prontas
            await service.schedule(session, worker.ROUTINES, datetime.now(UTC) - timedelta(days=1))
        return [await service.run_next(sm, settings, worker.TASKS) for _ in worker.ROUTINES]

    assert rodar(settings, main) == [True] * len(worker.ROUTINES)
    assert {(j.task, j.status, j.last_error) for j in db.scalars(select(Job))} == {
        (task, "done", None) for task in worker.ROUTINES
    }


def test_rotinas_conferidas_so_quando_o_dia_muda(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O worker só pergunta ao banco pelas rotinas do dia na partida e na virada do dia, não a
    cada volta do loop (a cada 2 s e a cada aviso)."""
    conferidas: list[date] = []

    async def schedule(_db: AsyncSession, _rotinas: Any, agora: datetime) -> None:
        conferidas.append(agora.astimezone(LOCAL_TZ).date())

    monkeypatch.setattr(service, "schedule", schedule)
    hoje = datetime.now(LOCAL_TZ).date()

    async def main(sm: async_sessionmaker[AsyncSession]) -> list[date]:
        dia = await worker.schedule_routines(sm, None)  # a partida
        for _ in range(5):  # as voltas seguintes, no mesmo dia
            dia = await worker.schedule_routines(sm, dia)
        # O dia virou desde a última conferência.
        return [dia, await worker.schedule_routines(sm, hoje - timedelta(days=1))]

    assert rodar(settings, main) == [hoje, hoje]
    assert conferidas == [hoje, hoje]  # a partida e a virada; as 5 voltas, não


def test_limpeza_da_fila_e_do_outbox(db: Session, settings: Settings) -> None:
    def ha(dias: int) -> datetime:
        return datetime.now(UTC) - timedelta(days=dias)

    db.add_all(
        [
            Job(task="feita.antiga", status="done", finished_at=ha(8)),
            Job(task="feita.recente", status="done", finished_at=ha(6)),
            Job(task="falhou.recente", status="failed", finished_at=ha(8)),
            Job(task="falhou.antiga", status="failed", finished_at=ha(31)),
            Job(task="na.fila", created_at=ha(40)),
            OutboxEvent(event_type="processado.antigo", payload={}, processed_at=ha(8)),
            OutboxEvent(event_type="processado.recente", payload={}, processed_at=ha(6)),
            OutboxEvent(event_type="pendente", payload={}, created_at=ha(40)),
        ]
    )
    db.commit()

    async def limpar(sm: async_sessionmaker[AsyncSession]) -> None:
        async with sm() as session:
            await service.cleanup(session, settings, {})

    rodar(settings, limpar)
    db.expire_all()
    assert sorted(db.scalars(select(Job.task))) == ["falhou.recente", "feita.recente", "na.fila"]
    assert sorted(db.scalars(select(OutboxEvent.event_type))) == [
        "pendente",
        "processado.recente",
    ]


# --- worker -----------------------------------------------------------------------------------


def test_worker_termina_a_tarefa_em_curso_e_sai(
    db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    db.add_all([Job(task="teste.para"), Job(task="teste.para")])
    db.commit()

    async def main() -> None:
        stop = asyncio.Event()

        async def para(_db: AsyncSession, _s: Settings, _args: dict[str, Any]) -> None:
            stop.set()  # o pedido de parada chega no meio da tarefa
            await asyncio.sleep(0.1)

        monkeypatch.setitem(worker.TASKS, "teste.para", para)
        monkeypatch.setattr(worker, "ROUTINES", {})
        await asyncio.wait_for(worker.run(settings, stop), 10)

    asyncio.run(main())
    assert [j.status for j in db.scalars(select(Job).order_by(Job.id))] == ["done", "queued"]


def test_worker_espera_a_migracao_sem_cair(
    db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O código novo subiu antes do `chamados db upgrade`: o worker espera, sem rodar nada e sem
    cair, e segue sozinho quando a migração é aplicada."""
    db.add(Job(task="teste.depois"))
    db.commit()
    rodou: list[bool] = []

    async def main() -> None:
        stop = asyncio.Event()
        migrado = asyncio.Event()

        async def pendente(*_args: Any) -> bool:
            return not migrado.is_set()

        async def depois(_db: AsyncSession, _s: Settings, _args: dict[str, Any]) -> None:
            rodou.append(True)
            stop.set()

        monkeypatch.setattr(revision, "pending", pendente)
        monkeypatch.setitem(worker.TASKS, "teste.depois", depois)
        monkeypatch.setattr(worker, "ROUTINES", {})
        monkeypatch.setattr(worker, "MIGRATION_RETRY_SECONDS", 0.05)
        tarefa = asyncio.create_task(worker.run(settings, stop))
        await asyncio.sleep(0.5)
        assert rodou == [] and not tarefa.done()  # esperando, sem cair
        migrado.set()
        await asyncio.wait_for(tarefa, 10)

    asyncio.run(main())
    assert rodou == [True]
    db.expire_all()
    assert db.scalars(select(Job.status)).one() == "done"


def test_envio_demorado_do_whatsapp_nao_segura_as_outras_tarefas(
    db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O whatsapp.send roda na fila das demoradas: um vídeo subindo não atrasa os e-mails."""
    db.add_all([Job(task="whatsapp.send"), Job(task="teste.rapida")])
    db.commit()

    async def main() -> None:
        stop = asyncio.Event()
        rapida_rodou = asyncio.Event()

        async def demorada(_db: AsyncSession, _s: Settings, _args: dict[str, Any]) -> None:
            # Só termina depois da outra: numa fila só, ela nunca rodaria (e esta daria timeout).
            await asyncio.wait_for(rapida_rodou.wait(), 5)
            stop.set()

        async def rapida(_db: AsyncSession, _s: Settings, _args: dict[str, Any]) -> None:
            rapida_rodou.set()

        monkeypatch.setitem(worker.TASKS, "whatsapp.send", demorada)
        monkeypatch.setitem(worker.TASKS, "teste.rapida", rapida)
        monkeypatch.setattr(worker, "ROUTINES", {})
        await asyncio.wait_for(worker.run(settings, stop), 10)

    asyncio.run(main())
    db.expire_all()
    assert [j.status for j in db.scalars(select(Job).order_by(Job.id))] == ["done", "done"]


@pytest.mark.parametrize("entra", ["tarefa", "demorada", "evento"])
def test_worker_acorda_na_hora_com_o_aviso_do_banco(
    entra: str, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tarefa nova (na fila principal ou na das demoradas) e o evento do outbox acordam o
    worker pelo aviso do banco (o gatilho jobs_notify), sem esperar a volta de reserva."""
    monkeypatch.setattr(worker, "IDLE_SECONDS", 30)
    monkeypatch.setattr(worker, "ROUTINES", {})

    async def main() -> float:
        loop = asyncio.get_running_loop()
        stop = asyncio.Event()
        ociosas = 0
        espera = worker.idle

        async def idle(wake: asyncio.Event, stop: asyncio.Event) -> None:
            nonlocal ociosas
            ociosas += 1
            try:
                await espera(wake, stop)
            finally:
                ociosas -= 1

        async def para(*_args: Any) -> None:
            stop.set()

        monkeypatch.setattr(worker, "idle", idle)
        monkeypatch.setitem(worker.TASKS, "teste.rapida", para)
        monkeypatch.setitem(worker.TASKS, "whatsapp.send", para)
        monkeypatch.setitem(worker.HANDLERS, "teste.evento", para)
        rodando = asyncio.create_task(worker.run(settings, stop))
        engine = create_engine(settings.database_url)
        try:
            async with make_sessionmaker(engine)() as db:
                # A escuta no ar e todas as filas (a principal e as demoradas) esperando, duas
                # vezes seguidas: o que entra agora só é visto pelo aviso.
                escutando = text(
                    "SELECT 1 FROM pg_stat_activity"
                    " WHERE datname = current_database() AND query LIKE 'LISTEN jobs%'"
                )
                prontas = 0
                for _ in range(100):
                    paradas = ociosas == 1 + worker.SLOW_LANES and await db.scalar(escutando)
                    prontas = prontas + 1 if paradas else 0
                    if prontas == 2:
                        break
                    await asyncio.sleep(0.25)
                assert prontas == 2
                if entra == "evento":
                    db.add(OutboxEvent(event_type="teste.evento", payload={}))
                else:
                    task = "whatsapp.send" if entra == "demorada" else "teste.rapida"
                    db.add(Job(task=task))
                await db.commit()
        finally:
            await engine.dispose()
        inicio = loop.time()
        await asyncio.wait_for(rodando, 10)
        return loop.time() - inicio

    assert asyncio.run(main()) < 5  # a reserva seria de 30 s


@pytest.mark.usefixtures("cli_no_banco_de_teste")
def test_worker_encerra_com_sigterm_depois_da_tarefa(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O `chamados worker` (o processo do systemd) termina a tarefa em curso e sai."""
    db.add(Job(task="teste.sigterm"))
    db.commit()

    async def sigterm(_db: AsyncSession, _s: Settings, _args: dict[str, Any]) -> None:
        os.kill(os.getpid(), signal.SIGTERM)  # o que o systemctl stop faz
        await asyncio.sleep(0.1)

    monkeypatch.setitem(worker.TASKS, "teste.sigterm", sigterm)
    monkeypatch.setattr(worker, "ROUTINES", {})
    cli.main(["worker"])
    db.expire_all()
    assert db.scalars(select(Job.status)).one() == "done"
