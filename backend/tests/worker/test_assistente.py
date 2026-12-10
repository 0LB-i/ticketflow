"""O assistente de IA no chat interno (`internal_chat.agent`): a tarefa leva a mensagem ao servidor
de API dele (a API Responses, simulada aqui) e grava a resposta na conversa, em nome da
integração; esgotadas as tentativas, avisa na conversa."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from chamados.config import Settings
from chamados.modules.connections import client
from chamados.modules.connections.models import AgentConnection
from chamados.modules.identity.models import User
from chamados.modules.internal_chat import agent
from chamados.modules.internal_chat.models import InternalChat, InternalChatMember, InternalMessage
from chamados.modules.internal_chat.service import AGENT_ATTEMPTS, AGENT_TASK
from chamados.modules.jobs import service as jobs
from chamados.modules.jobs import worker
from chamados.modules.jobs.models import Job
from chamados.modules.organization.models import Role
from chamados.modules.whatsapp.service import MAX_TEXT
from tests.apoio import rodar
from tests.conftest import criar_usuario

Handler = Callable[[httpx2.Request], httpx2.Response]


def _resposta(*itens: dict[str, Any]) -> httpx2.Response:
    return httpx2.Response(200, json={"object": "response", "status": "completed", "output": itens})


def _mensagem(texto: str, **extra: Any) -> dict[str, Any]:
    return {
        "type": "message",
        "role": "assistant",
        "content": [{"type": "output_text", "text": texto}],
        **extra,
    }


def _cenario(db: Session) -> tuple[User, User, AgentConnection, InternalChat, InternalMessage]:
    ana = criar_usuario(db, "ana@x.com", nome="Ana Souza", grupos={"TI": "member"})
    papel = db.scalar(select(Role).where(Role.code == "agent"))
    hermes = User(full_name="Hermes", display_name="Hermes", role=papel, is_integration=True)
    db.add(hermes)
    db.flush()
    conexao = AgentConnection(
        name="Hermes", url="http://hermes.teste", key="chave-do-hermes", user_id=hermes.id
    )
    a, b = sorted((ana.id, hermes.id))
    chat = InternalChat(user_a_id=a, user_b_id=b)
    db.add_all([conexao, chat])
    db.flush()
    db.add_all(
        [
            InternalChatMember(chat_id=chat.id, user_id=ana.id),
            InternalChatMember(chat_id=chat.id, user_id=hermes.id),
        ]
    )
    pergunta = InternalMessage(
        chat_id=chat.id,
        author_id=ana.id,
        body="Quantos chamados abertos?",
        sent_at=datetime.now(UTC),
    )
    db.add(pergunta)
    db.flush()
    db.add(Job(task=AGENT_TASK, args={"message_ids": [pergunta.id]}, max_attempts=AGENT_ATTEMPTS))
    db.commit()
    return ana, hermes, conexao, chat, pergunta


def _assistente(monkeypatch: pytest.MonkeyPatch, handler: Handler) -> list[httpx2.Request]:
    pedidos: list[httpx2.Request] = []

    def responde(request: httpx2.Request) -> httpx2.Response:
        pedidos.append(request)
        return handler(request)

    def cliente(key: str, seconds: float) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            transport=httpx2.MockTransport(responde), headers={"Authorization": f"Bearer {key}"}
        )

    monkeypatch.setattr(client, "_client", cliente)
    return pedidos


def _rodar(settings: Settings) -> bool:
    return rodar(settings, lambda sm: jobs.run_next(sm, settings, worker.TASKS, worker.GAVE_UP))


def _do_assistente(db: Session, hermes: User) -> list[InternalMessage]:
    db.expire_all()
    return list(
        db.scalars(
            select(InternalMessage)
            .where(InternalMessage.author_id == hermes.id)
            .order_by(InternalMessage.id)
        )
    )


def test_responde_na_conversa_citando_a_pergunta(
    db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ana, hermes, _conexao, chat, pergunta = _cenario(db)
    pedidos = _assistente(
        monkeypatch,
        lambda _r: _resposta(
            _mensagem("Vou olhar a fila.", phase="commentary"),
            {"type": "function_call", "name": "list_tickets", "status": "completed"},
            _mensagem("Há 3 chamados abertos."),
        ),
    )
    assert _rodar(settings)
    assert db.scalar(select(Job.status)) == "done"

    [resposta] = _do_assistente(db, hermes)
    assert resposta.chat_id == chat.id and resposta.reply_to_id == pergunta.id
    assert resposta.body == "Há 3 chamados abertos."  # sem o comentário do meio do trabalho
    # A pergunta ficou lida (os ticks azuis do lado da Ana)
    lado = db.get(InternalChatMember, (chat.id, hermes.id))
    assert lado is not None and lado.last_read_id >= pergunta.id

    [pedido] = pedidos
    assert str(pedido.url) == "http://hermes.teste/v1/responses"
    assert pedido.headers["Authorization"] == "Bearer chave-do-hermes"
    sessao = f"ticketflow-{chat.public_id}"
    assert pedido.headers["Idempotency-Key"] == f"{sessao}-{pergunta.id}"
    assert pedido.headers["X-Hermes-Session-Key"] == sessao
    corpo = json.loads(pedido.content)
    assert corpo["input"] == "Quantos chamados abertos?" and corpo["conversation"] == sessao
    assert "Ana Souza (Colaborador, TI)" in corpo["instructions"]


def test_a_tarefa_que_roda_de_novo_nao_responde_duas_vezes(
    db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ana, hermes, _conexao, _chat, pergunta = _cenario(db)
    pedidos = _assistente(monkeypatch, lambda _r: _resposta(_mensagem("Oi!")))
    assert _rodar(settings)
    db.add(Job(task=AGENT_TASK, args={"message_ids": [pergunta.id]}))
    db.commit()
    assert _rodar(settings)
    assert len(_do_assistente(db, hermes)) == 1 and len(pedidos) == 1


def test_resposta_longa_vira_mais_de_uma_mensagem(
    db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ana, hermes, _conexao, _chat, pergunta = _cenario(db)
    longa = "a" * (MAX_TEXT - 10) + "\n" + "b" * 20
    _assistente(monkeypatch, lambda _r: _resposta(_mensagem(longa)))
    assert _rodar(settings)
    partes = _do_assistente(db, hermes)
    assert [p.body for p in partes] == ["a" * (MAX_TEXT - 10), "b" * 20]
    assert [p.reply_to_id for p in partes] == [pergunta.id, None]


def test_assistente_desligado_antes_da_vez_nao_responde(
    db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ana, hermes, conexao, _chat, _pergunta = _cenario(db)
    conexao.is_active = False
    db.commit()
    pedidos = _assistente(monkeypatch, lambda _r: _resposta(_mensagem("Oi!")))
    assert _rodar(settings)
    assert _do_assistente(db, hermes) == [] and pedidos == []


def test_falha_tenta_de_novo_e_na_ultima_avisa_na_conversa(
    db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ana, hermes, _conexao, _chat, pergunta = _cenario(db)
    _assistente(monkeypatch, lambda _r: httpx2.Response(500))
    assert _rodar(settings)
    job = db.scalar(select(Job))
    assert (
        job is not None
        and job.status == "queued"
        and job.last_error == f"AgentError: {client.REFUSED}"
    )
    assert _do_assistente(db, hermes) == []

    job.attempts, job.run_after = AGENT_ATTEMPTS - 1, datetime.now(UTC)
    db.commit()
    assert _rodar(settings)
    db.expire_all()
    assert db.scalar(select(Job.status)) == "failed"
    [aviso] = _do_assistente(db, hermes)
    assert aviso.body == agent.GAVE_UP and aviso.reply_to_id == pergunta.id
