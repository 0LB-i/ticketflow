"""O assistente de IA no chat interno (`internal_chat.agent`): a tarefa leva a mensagem ao servidor
de API dele (a API Responses com streaming, simulada aqui) e grava a resposta na conversa, em nome
da integração, mostrando o andamento e os comentários enquanto ele trabalha; esgotadas as
tentativas, avisa na conversa."""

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


def _sse(*eventos: dict[str, Any]) -> httpx2.Response:
    """O streaming (SSE): cada evento com o `event:` e o `data:`, e um comentário de manter viva."""
    corpo = ": keep-alive\n\n" + "".join(
        f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in eventos
    )
    return httpx2.Response(200, content=corpo, headers={"content-type": "text/event-stream"})


def _resposta(*itens: dict[str, Any]) -> httpx2.Response:
    """O streaming de uma resposta: cada item começa (`output_item.added`) e, no fim, a resposta
    inteira (`response.completed`)."""
    return _sse(
        {"type": "response.created", "response": {"status": "in_progress"}},
        *({"type": "response.output_item.added", "item": item} for item in itens),
        {
            "type": "response.completed",
            "response": {"object": "response", "status": "completed", "output": list(itens)},
        },
    )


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

    # O comentário do meio do trabalho vai antes, à parte e sem citar a pergunta.
    [comentario, resposta] = _do_assistente(db, hermes)
    assert comentario.body == "Vou olhar a fila." and comentario.reply_to_id is None
    assert resposta.chat_id == chat.id and resposta.reply_to_id == pergunta.id
    assert resposta.body == "Há 3 chamados abertos."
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
    assert corpo["stream"] is True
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


def _andamento(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """O que a conversa mostrou do assistente, na ordem (`agent._show`)."""
    mostrou: list[str | None] = []
    show = agent._show

    async def espia(db: Any, chat: InternalChat, agent_id: int, activity: str | None) -> None:
        mostrou.append(activity)
        await show(db, chat, agent_id, activity)

    monkeypatch.setattr(agent, "_show", espia)
    return mostrou


def test_mostra_o_andamento_enquanto_trabalha(
    db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ana, hermes, _conexao, chat, _pergunta = _cenario(db)
    mostrou = _andamento(monkeypatch)
    _assistente(
        monkeypatch,
        lambda _r: _resposta(
            {"type": "function_call", "name": "mcp_zabbix_get_problems"},
            {"type": "function_call", "name": "mcp_zabbix_get_hosts"},
            {"type": "mcp_call", "server_label": "grafana", "name": "create_dashboard"},
            {"type": "function_call", "name": "list_tickets"},
            _mensagem("Pronto, 9 dashboards criados."),
        ),
    )
    assert _rodar(settings)
    # Trabalhando; a mesma ferramenta seguida não avisa de novo; parado com a resposta.
    assert mostrou == ["", "Zabbix", "Grafana", "list_tickets", None]
    [resposta] = _do_assistente(db, hermes)
    assert resposta.body == "Pronto, 9 dashboards criados."
    lado = db.get(InternalChatMember, (chat.id, hermes.id))
    assert lado is not None and lado.activity is None


def test_comentario_vai_na_hora_e_a_nova_tentativa_nao_o_repete(
    db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A conexão cai depois do comentário: ele já está na conversa, e a nova tentativa (que o
    assistente pode repetir pela `Idempotency-Key`) não o grava de novo."""
    _ana, hermes, _conexao, _chat, _pergunta = _cenario(db)
    comentario = _mensagem("Vou olhar o Zabbix.", phase="commentary")
    _assistente(
        monkeypatch,
        lambda _r: _sse({"type": "response.output_item.added", "item": comentario}),
    )
    assert _rodar(settings)
    assert db.scalar(select(Job.status)) == "queued"
    assert [m.body for m in _do_assistente(db, hermes)] == ["Vou olhar o Zabbix."]

    _assistente(monkeypatch, lambda _r: _resposta(comentario, _mensagem("Tudo no ar.")))
    job = db.scalar(select(Job))
    assert job is not None
    job.run_after = datetime.now(UTC)
    db.commit()
    assert _rodar(settings)
    assert [m.body for m in _do_assistente(db, hermes)] == ["Vou olhar o Zabbix.", "Tudo no ar."]


def test_a_resposta_repetida_num_json_so_tambem_serve(
    db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A nova tentativa com a mesma `Idempotency-Key` pode voltar a resposta guardada sem o
    streaming."""
    _ana, hermes, _conexao, _chat, _pergunta = _cenario(db)
    _assistente(
        monkeypatch,
        lambda _r: httpx2.Response(200, json={"status": "completed", "output": [_mensagem("Oi!")]}),
    )
    assert _rodar(settings)
    assert [m.body for m in _do_assistente(db, hermes)] == ["Oi!"]


@pytest.mark.parametrize(
    ("eventos", "erro"),
    [
        ([{"type": "response.failed", "response": {"error": {"message": "x"}}}], client.REFUSED),
        ([{"type": "error", "message": "x"}], client.REFUSED),
        # A conexão fechou antes do `response.completed`.
        ([{"type": "response.output_item.added", "item": {"type": "function_call"}}], client.CUT),
    ],
)
def test_streaming_sem_resposta_tenta_de_novo_e_tira_o_andamento(
    db: Session,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    eventos: list[dict[str, Any]],
    erro: str,
) -> None:
    _ana, hermes, _conexao, chat, _pergunta = _cenario(db)
    mostrou = _andamento(monkeypatch)
    _assistente(monkeypatch, lambda _r: _sse(*eventos))
    assert _rodar(settings)
    job = db.scalar(select(Job))
    assert job is not None and job.status == "queued" and job.last_error == f"AgentError: {erro}"
    assert _do_assistente(db, hermes) == [] and mostrou[0] == "" and mostrou[-1] is None
    lado = db.get(InternalChatMember, (chat.id, hermes.id))
    assert lado is not None and lado.activity is None
