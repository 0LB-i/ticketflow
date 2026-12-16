"""O cronômetro das tarefas (tickets/timers.py): iniciar, parar, continuar e descartar na tela do
chamado, o tempo na tarefa nova e o aviso do topo."""

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from chamados.modules.tickets import timers
from chamados.modules.tickets.models import TicketComment, TicketTimer
from chamados.modules.tickets.timers import now
from tests.apoio import formulario, registrar
from tests.conftest import criar_cliente, criar_usuario, entrar, outra_sessao


@pytest.mark.parametrize(
    ("segundos", "minutos"),
    [(0, 1), (1, 1), (60, 1), (61, 2), (12 * 60 + 5, 13), (3600, 60), (3601, 61)],
)
def test_arredonda_para_cima_em_minutos(segundos: int, minutos: int) -> None:
    assert timers.minutes(segundos) == minutos


def _acao(client: TestClient, numero: int, acao: str) -> Any:
    return client.post(f"/chamados/{numero}/cronometro/{acao}", data=formulario(client))


def _timer(db: Session) -> TicketTimer:
    db.expire_all()
    return db.scalars(select(TicketTimer)).one()


def _voltar(db: Session, segundos: int) -> None:
    """Simula o tempo passando: a volta atual começou `segundos` antes."""
    db.execute(
        update(TicketTimer)
        .where(TicketTimer.running_since.is_not(None))
        .values(running_since=now() - timedelta(seconds=segundos))
    )
    db.commit()


def test_ligado_no_chamado_novo_segue_no_chamado(
    client: TestClient, db: Session, cenario: dict[str, Any]
) -> None:
    html = client.get("/chamados/novo").text
    assert "data-cronometro-inicia" in html and 'name="cronometro" value=""' in html
    novo = {
        "grupo": cenario["ti"],
        "titulo": "Impressora parada",
        "client_id": cenario["cliente"],
        "responsaveis": [cenario["ana"]],
        "inicio_ajustado": "0",
    }
    # Com erro, o formulário volta com ele contando de onde estava.
    r = client.post(
        "/chamados/novo", data=formulario(client, **{**novo, "titulo": "Oi"}, cronometro="95")
    )
    assert r.status_code == 422 and 'name="cronometro" value="95"' in r.text
    assert 'data-cronometro="95">0:01:35<' in r.text
    # Registrado sem tarefa: o cronômetro do chamado roda, já com os segundos contados.
    r = client.post(
        "/chamados/novo", data=formulario(client, **novo, cronometro="95"), follow_redirects=False
    )
    assert r.status_code == 303, r.text
    numero = int(r.headers["location"].rsplit("/", 1)[1])
    timer = _timer(db)
    assert timer.seconds == 95 and timer.running_since is not None
    assert db.scalar(select(func.count()).select_from(TicketComment)) == 0
    html = client.get(f"/chamados/{numero}").text
    assert "data-cronometro=" in html and "Parar" in html
    # Desligado (vazio) ou um valor estranho: nenhum cronômetro.
    for valor in ("", "-5", "abc"):
        client.post("/chamados/novo", data=formulario(client, **novo, cronometro=valor))
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(TicketTimer)) == 1
    # Com a tarefa, como no detalhe: o tempo dele vai nela (para cima, com o campo vazio; o
    # digitado vale mais), e ele não segue no chamado.
    for tempo, minutos in (("", 3), ("00:10", 10)):
        dados = formulario(client, **novo, tarefa="Troquei o toner", tarefa_tempo=tempo)
        r = client.post("/chamados/novo", data={**dados, "cronometro": "125"})
        numero = int(r.url.path.rsplit("/", 1)[1])
        [tarefa] = client.get(f"/api/v1/tickets/{numero}/comments").json()["items"]
        assert tarefa["time_spent_minutes"] == minutos
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(TicketTimer)) == 1


def test_iniciar_parar_e_o_tempo_vai_na_tarefa(
    client: TestClient, db: Session, cenario: dict[str, Any]
) -> None:
    numero = registrar(client, cenario)["number"]
    html = client.get(f"/chamados/{numero}").text
    assert f'hx-post="/chamados/{numero}/cronometro/iniciar"' in html

    r = _acao(client, numero, "iniciar")
    assert r.status_code == 200 and r.url.path == f"/chamados/{numero}"
    assert "data-cronometro=" in r.text and "Parar" in r.text
    assert _timer(db).running_since is not None

    # Fechar a página não para: o tempo segue no servidor.
    _voltar(db, 12 * 60 + 5)
    html = client.get(f"/chamados/{numero}").text
    assert 'data-cronometro="725"' in html and "0:12:05" in html

    r = _acao(client, numero, "parar")
    timer = _timer(db)
    assert timer.running_since is None and timer.stopped_at is not None
    assert timer.seconds >= 725
    # O tempo da tarefa nova vem preenchido, arredondado para cima.
    assert 'id="nova-tarefa-tempo" name="tempo" value="00:13"' in r.text
    assert "O tempo vai na tarefa ao salvar." not in r.text  # sem a legenda

    parou = timer.stopped_at
    r = client.post(
        f"/chamados/{numero}/tarefas",
        data=formulario(client, texto="Troquei o toner", tempo="00:13"),
    )
    assert r.status_code == 200
    tarefa = db.scalars(select(TicketComment).where(TicketComment.body == "Troquei o toner")).one()
    assert tarefa.time_spent_minutes == 13
    assert tarefa.done_at == parou  # os relatórios contam o trabalho até a hora em que parou
    assert db.scalar(select(func.count()).select_from(TicketTimer)) == 0
    assert f'hx-post="/chamados/{numero}/cronometro/iniciar"' in r.text


def test_continuar_soma_as_voltas(client: TestClient, db: Session, cenario: dict[str, Any]) -> None:
    numero = registrar(client, cenario)["number"]
    _acao(client, numero, "iniciar")
    _voltar(db, 10 * 60)
    _acao(client, numero, "parar")
    r = _acao(client, numero, "iniciar")
    assert "Parar" in r.text
    _voltar(db, 5 * 60)
    _acao(client, numero, "parar")
    assert timers.minutes(_timer(db).seconds) == 15


def test_adicionar_a_tarefa_com_ele_rodando_para_e_leva_o_tempo(
    client: TestClient, db: Session, cenario: dict[str, Any]
) -> None:
    numero = registrar(client, cenario)["number"]
    _acao(client, numero, "iniciar")
    _voltar(db, 7 * 60 + 20)
    antes = now()
    r = client.post(f"/chamados/{numero}/tarefas", data=formulario(client, texto="Configurei"))
    assert r.status_code == 200
    tarefa = db.scalars(select(TicketComment).where(TicketComment.body == "Configurei")).one()
    assert tarefa.time_spent_minutes == 8  # 7 min 20 s, para cima
    assert tarefa.done_at >= antes  # a hora em que parou: agora
    assert db.scalar(select(func.count()).select_from(TicketTimer)) == 0


def test_com_ele_rodando_o_tempo_digitado_vale(
    client: TestClient, db: Session, cenario: dict[str, Any]
) -> None:
    numero = registrar(client, cenario)["number"]
    _acao(client, numero, "iniciar")
    _voltar(db, 7 * 60)
    client.post(
        f"/chamados/{numero}/tarefas", data=formulario(client, texto="Visita", tempo="01:30")
    )
    tarefa = db.scalars(select(TicketComment).where(TicketComment.body == "Visita")).one()
    assert tarefa.time_spent_minutes == 90
    assert db.scalar(select(func.count()).select_from(TicketTimer)) == 0


def test_tarefa_que_falha_nao_para_o_cronometro(
    client: TestClient, db: Session, cenario: dict[str, Any]
) -> None:
    numero = registrar(client, cenario)["number"]
    _acao(client, numero, "iniciar")
    r = client.post(
        f"/chamados/{numero}/tarefas", data=formulario(client, texto="Algo", tempo="abc")
    )
    assert r.status_code == 422
    assert _timer(db).running_since is not None


def test_parado_e_tarefa_sem_tempo_fica_com_o_cronometro(
    client: TestClient, db: Session, cenario: dict[str, Any]
) -> None:
    numero = registrar(client, cenario)["number"]
    _acao(client, numero, "iniciar")
    _acao(client, numero, "parar")
    client.post(f"/chamados/{numero}/tarefas", data=formulario(client, texto="Só um recado"))
    assert db.scalar(select(func.count()).select_from(TicketTimer)) == 1  # apagou o tempo: fica


def test_descartar(client: TestClient, db: Session, cenario: dict[str, Any]) -> None:
    numero = registrar(client, cenario)["number"]
    _acao(client, numero, "iniciar")
    _acao(client, numero, "parar")
    r = _acao(client, numero, "descartar")
    assert db.scalar(select(func.count()).select_from(TicketTimer)) == 0
    assert 'value=""' in r.text.split('id="nova-tarefa-tempo"')[1].split(">")[0]


def test_varios_ao_mesmo_tempo_e_o_aviso_do_topo(
    client: TestClient, db: Session, cenario: dict[str, Any]
) -> None:
    assert 'hx-get="/chamados/cronometros"' in client.get("/chamados").text
    assert "<details" not in client.get("/chamados/cronometros").text

    um = registrar(client, cenario, title="Impressora")["number"]
    dois = registrar(client, cenario, title="Rede lenta")["number"]
    _acao(client, um, "iniciar")
    _acao(client, dois, "iniciar")
    assert db.scalar(select(func.count()).select_from(TicketTimer)) == 2

    html = client.get("/chamados/cronometros").text
    assert "Cronômetros rodando: 2" in html
    assert f'href="/chamados/{um}#cronometro"' in html and "Rede lenta" in html

    _acao(client, um, "parar")
    html = client.get("/chamados/cronometros").text
    assert "Cronômetros rodando: 1" in html and "Impressora" not in html


def test_cada_pessoa_tem_o_seu(client: TestClient, db: Session, cenario: dict[str, Any]) -> None:
    numero = registrar(client, cenario)["number"]
    _acao(client, numero, "iniciar")
    bia = outra_sessao(client)
    entrar(bia, "bia@x.com")
    assert f'hx-post="/chamados/{numero}/cronometro/iniciar"' in bia.get(f"/chamados/{numero}").text
    assert "<details" not in bia.get("/chamados/cronometros").text


def test_quem_nao_ve_o_chamado_nao_usa(
    client: TestClient, db: Session, cenario: dict[str, Any]
) -> None:
    numero = registrar(client, cenario)["number"]
    caio = outra_sessao(client)
    entrar(caio, "caio@x.com")  # Infra: não vê o chamado do TI
    r = _acao(caio, numero, "iniciar")
    assert r.status_code == 403
    assert db.scalar(select(func.count()).select_from(TicketTimer)) == 0


def test_concluido_com_o_cronometro_ligado_ainda_para(
    client: TestClient, db: Session, cenario: dict[str, Any]
) -> None:
    numero = registrar(client, cenario)["number"]
    _acao(client, numero, "iniciar")
    concluido = client.post(
        f"/api/v1/tickets/{numero}/transitions",
        json={"action": "close", "comment": "Feito", "resolution_code_id": 1},
    )
    assert concluido.status_code == 200, concluido.text
    html = client.get(f"/chamados/{numero}").text
    assert f'hx-post="/chamados/{numero}/cronometro/parar"' in html
    _acao(client, numero, "parar")
    assert _timer(db).running_since is None


def test_cliente_nao_tem_o_aviso(client: TestClient, db: Session) -> None:
    from chamados.modules.clients.models import Client

    empresa = criar_cliente(db, "Empresa", "11222333000181")
    cliente = criar_usuario(db, "cli@exemplo.com", "client", nome="Cli")
    cliente.client_id = db.scalars(select(Client.id).where(Client.public_id == empresa)).one()
    db.commit()
    entrar(client, "cli@exemplo.com")
    assert client.get("/chamados/cronometros").status_code == 286
