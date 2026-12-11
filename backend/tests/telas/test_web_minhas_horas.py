"""Minhas horas (a aba de Relatórios `/relatorios/minhas-horas`): o tempo lançado por dia na
semana contra o expediente e os dias do mês com horas faltando (docs/14 §14.10)."""

from datetime import date, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from chamados.modules.reports import my_hours
from tests.apoio import dia_util_passado, em, registrar, tarefa
from tests.conftest import entrar, outra_sessao

# Expediente padrão da instalação: seg–sex, 08:00–18:00 com intervalo de 12:00 a 13:30 = 8h30.
EXPEDIENTE = 8 * 60 + 30


def _dia(html: str, dia: date) -> str:
    """O trecho de um dia na tela."""
    return html.split(f'id="dia-{dia.isoformat()}"')[1].split("</details>")[0]


def test_semana_com_o_lancado_contra_o_expediente(
    client: TestClient, db: Session, cenario: dict[str, Any]
) -> None:
    seg = dia_util_passado()
    numero = registrar(client, cenario, title="Impressora do 3º andar")["number"]
    tarefa(client, numero, EXPEDIENTE, em(seg, 17))
    tarefa(client, numero, 120, em(seg + timedelta(days=1), 10))
    tarefa(client, numero, 60, em(seg + timedelta(days=5), 9))  # sábado

    r = client.get(f"/relatorios/minhas-horas?semana={(seg + timedelta(days=2)).isoformat()}")
    assert r.status_code == 200
    html = r.text
    assert "<title>Minhas horas · Relatórios · TicketFlow</title>" in html
    assert 'href="/relatorios/minhas-horas"' in html  # Esta semana (outra semana aberta)
    assert f'href="/relatorios/minhas-horas?semana={(seg - timedelta(days=7)).isoformat()}"' in html

    segunda = _dia(html, seg)
    assert "Completo" in segunda and "8h30" in segunda
    assert f'href="/chamados/{numero}"' in segunda and "Impressora do 3º andar" in segunda
    assert "Cliente Padrão" in segunda and "17:00" in segunda
    assert "Faltam 6h30" in _dia(html, seg + timedelta(days=1))
    assert "Faltam 8h30" in _dia(html, seg + timedelta(days=2))
    sabado = _dia(html, seg + timedelta(days=5))
    assert "Folga" in sabado and "1h" in sabado

    # Na semana: 8h30 + 2h + 1h lançadas; 5 × 8h30 de expediente; faltam 6h30 + 3 × 8h30.
    assert "11h30" in html and "de 42h30 de expediente" in html
    assert "32h" in html


def test_so_as_tarefas_da_propria_pessoa(
    client: TestClient, db: Session, cenario: dict[str, Any]
) -> None:
    seg = dia_util_passado()
    numero = registrar(client, cenario)["number"]
    bia = outra_sessao(client)
    entrar(bia, "bia@x.com")
    tarefa(bia, numero, 300, em(seg, 15))
    html = client.get(f"/relatorios/minhas-horas?semana={seg.isoformat()}").text
    assert "Faltam 8h30" in _dia(html, seg)
    assert "Nenhuma tarefa com tempo neste dia." in _dia(html, seg)


def test_hoje_e_o_futuro_ainda_nao_faltam(
    client: TestClient, db: Session, cenario: dict[str, Any]
) -> None:
    html = client.get("/relatorios/minhas-horas").text
    hoje = date.today()
    assert "Esta semana" not in html  # já é a semana de hoje
    trecho = _dia(html, hoje)
    assert "Faltam" not in trecho
    for i in range(1, 7 - hoje.weekday()):
        assert "Faltam" not in _dia(html, hoje + timedelta(days=i))


def test_dias_do_mes_com_horas_faltando(
    client: TestClient, db: Session, cenario: dict[str, Any]
) -> None:
    # Novembro de 2026: 21 dias úteis (seg 2 a seg 30); a segunda, dia 2, completa.
    numero = registrar(client, cenario)["number"]
    tarefa(client, numero, EXPEDIENTE, em(date(2026, 11, 2), 17))
    html = client.get("/relatorios/minhas-horas?semana=2026-11-04").text
    assert "Dias com horas faltando em novembro de 2026: 20" in html
    assert (
        'href="/relatorios/minhas-horas?semana=2026-11-02"' in html
    )  # o dia 3, na semana do dia 2
    assert "ter 03/11" in html and "−8h30" in html


def test_semana_invalida_vira_a_de_hoje(client: TestClient, cenario: dict[str, Any]) -> None:
    r = client.get("/relatorios/minhas-horas?semana=ontem")
    assert r.status_code == 200 and "Esta semana" not in r.text


def test_aba_de_relatorios_e_fora_do_menu(client: TestClient, cenario: dict[str, Any]) -> None:
    html = client.get("/relatorios").text
    assert 'href="/relatorios/minhas-horas?' in html and "Minhas horas" in html
    assert 'href="/minhas-horas"' not in client.get("/chamados").text
    # Na própria aba, as abas de Relatórios em cima, com ela marcada.
    aba = client.get("/relatorios/minhas-horas").text
    assert 'aria-current="page">Minhas horas</a>' in aba
    assert 'href="/relatorios/historico' in aba


def test_mes_da_semana_e_o_da_quinta() -> None:
    assert my_hours.month_of_week(date(2026, 11, 30)) == date(2026, 12, 1)
    assert my_hours.month_of_week(date(2026, 12, 28)) == date(2026, 12, 1)
