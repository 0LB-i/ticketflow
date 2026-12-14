"""Agenda (/agenda): compromissos, participantes, o chamado ligado e o aviso do menu.

Cenário (a fixture `cenario`): Ana e Bia (supervisora) no TI, Caio na Infra; a Ana já entrou.
"""

import re
from datetime import date, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from chamados.core.timezone import LOCAL_TZ
from chamados.modules.appointments.models import Appointment
from tests.apoio import registrar
from tests.conftest import entrar, token_csrf

DIA = date(2026, 11, 12)  # uma quinta-feira


def _novo(client: TestClient, **dados: Any) -> Any:
    form = {
        "csrf_token": token_csrf(client),
        "visao": "semana",
        "data": DIA.isoformat(),
        "titulo": "Visita ao cliente",
        "inicio_data": DIA.isoformat(),
        "inicio_hora": "14:00",
        "fim_data": DIA.isoformat(),
        "fim_hora": "15:00",
        **dados,
    }
    return client.post("/agenda/novo", data=form, follow_redirects=False)


def _id(db: Session, titulo: str = "Visita ao cliente") -> str:
    db.expire_all()
    return str(db.scalar(select(Appointment.public_id).where(Appointment.title == titulo)))


def _aviso(client: TestClient) -> int:
    r = client.get("/agenda/aviso")
    assert r.status_code == 200
    achado = re.search(r'data-avisos="(\d+)"', r.text)
    assert achado
    return int(achado.group(1))


def _sair_e_entrar(client: TestClient, email: str) -> None:
    client.cookies.clear()
    entrar(client, email)


def test_sem_login_vai_para_o_login(client: TestClient, db: Session) -> None:
    assert client.get("/agenda", follow_redirects=False).headers["location"] == (
        "/login?volta=%2Fagenda"
    )
    # O aviso não leva ao login: para de perguntar, sem trocar nada.
    r = client.get("/agenda/aviso")
    assert r.status_code == 286
    assert r.headers["HX-Reswap"] == "none"


def test_no_menu_sem_pre_carregamento_e_com_o_aviso(
    client: TestClient, cenario: dict[str, Any]
) -> None:
    html = client.get("/chamados").text
    link = re.search(r'<a href="/agenda"[^>]*>', html)
    assert link
    # Abrir a agenda apaga o aviso: o Chrome não pode pedi-la só porque o mouse passou.
    assert "data-pre-carrega" not in link.group(0)
    assert html.count('id="aviso-agenda"') == 1  # só no menu fixo, não na gaveta


def test_criar_e_ver_no_mes_na_semana_e_no_dia(client: TestClient, cenario: dict[str, Any]) -> None:
    r = _novo(client)
    assert r.status_code == 303
    assert r.headers["location"] == f"/agenda?visao=semana&data={DIA.isoformat()}"

    for visao in ("mes", "semana", "dia"):
        html = client.get(f"/agenda?visao={visao}&data={DIA.isoformat()}").text
        assert "Visita ao cliente" in html, visao
    semana = client.get(f"/agenda?visao=semana&data={DIA.isoformat()}").text
    # Domingo a sábado, e o compromisso na altura das 14h (a grade padrão vai das 7h às 19h).
    assert "8 – 14 de novembro de 2026" in semana
    assert "14:00 – 15:00" in semana
    # Sozinho, usa a coluna menos 1rem (no máximo 20rem): o resto fica livre para criar outro.
    assert (
        "top: 58.333%; height: 8.333%; left: calc(min(100% - 1rem, 20rem) * 0.000);"
        " width: calc(min(100% - 1rem, 20rem) * 1.000 - 2px)"
    ) in semana
    assert "novembro de 2026" in client.get(f"/agenda?visao=mes&data={DIA.isoformat()}").text


# A largura útil da coluna: ela menos 1rem (livre para criar outro), no máximo 20rem.
UTIL = "min(100% - 1rem, 20rem)"


def _posicao(html: str, titulo: str) -> str:
    """O style do cartão do compromisso na grade (a posição e o tamanho)."""
    achado = re.search(r'style="([^"]*)"[^>]*>(?:(?!</a>).)*?' + titulo, html, re.S)
    assert achado, titulo
    return achado.group(1)


def test_os_que_se_sobrepoem_ficam_em_cascata(client: TestClient, cenario: dict[str, Any]) -> None:
    _novo(client, titulo="Primeiro")
    _novo(client, titulo="Segundo", inicio_hora="14:30", fim_hora="15:30")
    _novo(client, titulo="Depois", inicio_hora="16:00", fim_hora="17:00")
    html = client.get(f"/agenda?visao=dia&data={DIA.isoformat()}").text
    # O segundo começa 30% mais à direita, por cima (vem depois no HTML), com o contorno.
    assert f"left: calc({UTIL} * 0.000); width: calc({UTIL} * 1.000 - 2px)" in _posicao(
        html, "Primeiro"
    )
    assert f"left: calc({UTIL} * 0.300); width: calc({UTIL} * 0.700 - 2px)" in _posicao(
        html, "Segundo"
    )
    assert html.index("Primeiro") < html.index("Segundo")
    assert html.count("ring-2 ring-surface") == 1
    # O das 16h, sozinho.
    assert "* 0.000); width: calc(min(100% - 1rem, 20rem) * 1.000 - 2px)" in _posicao(
        html, "Depois"
    )


def test_dia_inteiro_vai_ate_a_meia_noite_do_ultimo_dia(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    r = _novo(client, titulo="Férias", dia_inteiro="1", fim_data="2026-11-13", inicio_hora="")
    assert r.status_code == 303
    db.expire_all()
    a = db.scalar(select(Appointment).where(Appointment.title == "Férias"))
    assert a is not None and a.all_day
    assert a.starts_at == datetime(2026, 11, 12, tzinfo=LOCAL_TZ)
    assert a.ends_at == datetime(2026, 11, 14, tzinfo=LOCAL_TZ)
    # O formulário mostra o último dia, não a meia-noite seguinte.
    html = client.get(f"/agenda?visao=semana&data={DIA.isoformat()}&editar={a.public_id}").text
    assert 'name="fim_data" type="date" value="2026-11-13"' in html


def test_erros_voltam_com_o_que_foi_digitado(client: TestClient, cenario: dict[str, Any]) -> None:
    r = _novo(client, fim_hora="13:00")
    assert r.status_code == 422
    assert "O fim do compromisso precisa ser depois do início." in r.text
    assert 'value="Visita ao cliente"' in r.text  # o painel continua aberto, preenchido
    r = _novo(client, titulo="  ")
    assert r.status_code == 422
    assert "Informe o título do compromisso." in r.text
    r = _novo(client, inicio_hora="")
    assert r.status_code == 422
    assert "Informe uma data e hora válidas." in r.text


def test_participante_ve_mas_so_o_dono_altera(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    assert _novo(client, participantes=[cenario["bia"]]).status_code == 303
    id_ = _id(db)

    _sair_e_entrar(client, "bia@x.com")
    html = client.get(f"/agenda?visao=semana&data={DIA.isoformat()}&editar={id_}").text
    assert "Criado por Ana." in html
    assert '<fieldset class="flex flex-col gap-4" disabled>' in html
    assert 'form="form-compromisso"' not in html  # sem Salvar
    assert f"/agenda/{id_}/remover" not in html
    r = _novo(client)  # a Bia cria o dela normalmente
    assert r.status_code == 303
    form = {
        "csrf_token": token_csrf(client),
        "titulo": "Mudei",
        "inicio_data": DIA.isoformat(),
        "inicio_hora": "14:00",
        "fim_data": DIA.isoformat(),
        "fim_hora": "15:00",
    }
    r = client.post(f"/agenda/{id_}", data=form)
    assert r.status_code == 422
    assert "Só quem criou o compromisso pode alterá-lo." in r.text
    r = client.post(f"/agenda/{id_}/remover", data={"csrf_token": token_csrf(client)})
    assert r.status_code == 200  # volta com o aviso de erro
    assert "Só quem criou o compromisso pode removê-lo." in r.text

    # Quem não participa nem sabe que existe.
    _sair_e_entrar(client, "caio@x.com")
    assert "Visita ao cliente" not in client.get(f"/agenda?visao=semana&data={DIA}").text
    assert client.get(f"/agenda?editar={id_}").status_code == 404


def test_o_dono_altera_tira_participantes_e_remove(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    _novo(client, participantes=[cenario["bia"], cenario["caio"]])
    id_ = _id(db)
    r = client.post(
        f"/agenda/{id_}",
        data={
            "csrf_token": token_csrf(client),
            "titulo": "Visita remarcada",
            "inicio_data": DIA.isoformat(),
            "inicio_hora": "16:00",
            "fim_data": DIA.isoformat(),
            "fim_hora": "17:00",
            "participantes": [cenario["bia"]],
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    db.expire_all()
    a = db.scalar(select(Appointment).where(Appointment.public_id == id_))
    assert a is not None and a.title == "Visita remarcada"
    assert sorted(x.user.display_name for x in a.attendees) == ["Ana", "Bia"]

    r = client.post(
        f"/agenda/{id_}/remover", data={"csrf_token": token_csrf(client)}, follow_redirects=False
    )
    assert r.status_code == 303
    db.expire_all()
    assert db.scalar(select(Appointment).where(Appointment.public_id == id_)) is None


def test_participante_invalido(client: TestClient, cenario: dict[str, Any]) -> None:
    r = _novo(client, participantes=["00000000-0000-0000-0000-000000000000"])
    assert r.status_code == 422
    assert "Participante inválido." in r.text


def test_chamado_ligado_passa_pela_visibilidade(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    numero = registrar(client, cenario, title="Impressora do financeiro")["number"]
    # A busca acha pelo número e pelo texto, só os que a pessoa vê.
    assert "Impressora do financeiro" in client.get(f"/agenda/chamados?q={numero}").text
    assert "Impressora do financeiro" in client.get("/agenda/chamados?q=impressora").text

    r = _novo(client, chamado=f"#{numero}", participantes=[cenario["caio"]])
    assert r.status_code == 303
    html = client.get(f"/agenda?visao=semana&data={DIA.isoformat()}").text
    assert f"#{numero} · Impressora do financeiro" in html
    assert f'href="/chamados/{numero}"' in client.get(f"/agenda?editar={_id(db)}").text

    # O Caio (Infra) participa, mas não vê o chamado do TI: só o número.
    _sair_e_entrar(client, "caio@x.com")
    html = client.get(f"/agenda?visao=semana&data={DIA.isoformat()}").text
    assert f"#{numero}" in html
    assert "Impressora do financeiro" not in html
    assert "Impressora do financeiro" not in client.get(f"/agenda/chamados?q={numero}").text
    # E não liga um chamado que não vê.
    r = _novo(client, chamado=str(numero))
    assert r.status_code == 422
    assert "Você não tem acesso a este chamado." in r.text
    r = _novo(client, chamado="999999")
    assert r.status_code == 422
    assert "Chamado não encontrado." in r.text


def test_aviso_15_minutos_antes_e_apaga_ao_abrir_a_agenda(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    agora = datetime.now(LOCAL_TZ).replace(second=0, microsecond=0)
    daqui = agora + timedelta(minutes=10)
    longe = agora + timedelta(hours=2)

    def novo(titulo: str, inicio: datetime, **extra: Any) -> None:
        fim = inicio + timedelta(minutes=30)
        r = _novo(
            client,
            titulo=titulo,
            inicio_data=inicio.date().isoformat(),
            inicio_hora=inicio.strftime("%H:%M"),
            fim_data=fim.date().isoformat(),
            fim_hora=fim.strftime("%H:%M"),
            **extra,
        )
        assert r.status_code == 303

    novo("Reunião já", daqui, participantes=[cenario["bia"]])
    novo("Reunião depois", longe)
    novo("Dia todo", agora, dia_inteiro="1")  # o dia inteiro não avisa
    assert _aviso(client) == 1

    # Abrir a agenda mostra o que está para começar e apaga o aviso (só de quem abriu).
    html = client.get("/agenda").text
    assert "Começam em breve" in html
    assert "Reunião já" in html.split("Começam em breve")[1].split("</ul>")[0]
    assert _aviso(client) == 0
    assert "Começam em breve" not in client.get("/agenda").text
    # Abrir o painel pelo HTMX não conta como abrir a agenda.
    _sair_e_entrar(client, "bia@x.com")
    assert _aviso(client) == 1
    client.get("/agenda?novo=1", headers={"HX-Request": "true"})
    assert _aviso(client) == 1

    # Mudar o horário acende o aviso de novo para todos.
    _sair_e_entrar(client, "ana@x.com")
    id_ = _id(db, "Reunião já")
    mais_tarde = daqui + timedelta(minutes=2)
    r = client.post(
        f"/agenda/{id_}",
        data={
            "csrf_token": token_csrf(client),
            "titulo": "Reunião já",
            "inicio_data": mais_tarde.date().isoformat(),
            "inicio_hora": mais_tarde.strftime("%H:%M"),
            "fim_data": (mais_tarde + timedelta(minutes=30)).date().isoformat(),
            "fim_hora": (mais_tarde + timedelta(minutes=30)).strftime("%H:%M"),
            "participantes": [cenario["bia"]],
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert _aviso(client) == 1


def test_o_dia_tem_as_24_horas_e_abre_nas_7(client: TestClient, cenario: dict[str, Any]) -> None:
    html = client.get(f"/agenda?visao=dia&data={DIA.isoformat()}").text
    horas = re.findall(r"tabular-nums\">(\d\d:00)</span></div>", html)
    assert horas == [f"{h:02d}:00" for h in range(24)]
    assert re.search(r"data-rolar-ate><span[^>]*>07:00", html)
    # Um compromisso às 14h (das 0h às 24h) e, antes das 7h, a grade abre nele.
    _novo(client, inicio_hora="05:00", fim_hora="06:00")
    html = client.get(f"/agenda?visao=dia&data={DIA.isoformat()}").text
    assert "top: 20.833%; height: 4.167%" in html
    assert re.search(r"data-rolar-ate><span[^>]*>05:00", html)
    # A semana continua das 7h às 19h, esticada até o compromisso.
    semana = client.get(f"/agenda?visao=semana&data={DIA.isoformat()}").text
    assert re.findall(r"(\d\d):00</span></div>", semana)[0] == "05"


def _arrastar(client: TestClient, id_: str, inicio: int, fim: int, dia: date = DIA) -> Any:
    return client.post(
        f"/agenda/{id_}/horario",
        data={
            "csrf_token": token_csrf(client),
            "visao": "dia",
            "data": DIA.isoformat(),
            "dia": dia.isoformat(),
            "inicio": str(inicio),
            "fim": str(fim),
        },
        follow_redirects=False,
    )


def test_arrastar_as_bordas_no_dia(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    _novo(client, participantes=[cenario["bia"]])
    id_ = _id(db)
    dia = client.get(f"/agenda?visao=dia&data={DIA.isoformat()}").text
    # Só no dia, e com as duas bordas.
    assert f'data-compromisso="{id_}" data-inicio="840" data-fim="900"' in dia
    assert dia.count("data-alca=") == 2
    assert 'id="form-horario"' in dia
    # Quem participa aparece no cartão do dia (quem criou primeiro), mas não no da semana.
    assert '<span class="truncate">Ana, Bia</span>' in dia
    semana = client.get(f"/agenda?visao=semana&data={DIA.isoformat()}").text
    assert "data-alca=" not in semana
    assert "Ana, Bia" not in semana

    # Das 13:30 às 16:15; a página volta ao dia.
    r = _arrastar(client, id_, 13 * 60 + 30, 16 * 60 + 15)
    assert r.status_code == 303
    assert r.headers["location"] == f"/agenda?visao=dia&data={DIA.isoformat()}"
    db.expire_all()
    a = db.scalar(select(Appointment).where(Appointment.public_id == id_))
    assert a is not None
    assert a.starts_at == datetime(2026, 11, 12, 13, 30, tzinfo=LOCAL_TZ)
    assert a.ends_at == datetime(2026, 11, 12, 16, 15, tzinfo=LOCAL_TZ)
    # Até a meia-noite: o fim é 1440.
    assert _arrastar(client, id_, 23 * 60, 1440).status_code == 303
    db.expire_all()
    a = db.scalar(select(Appointment).where(Appointment.public_id == id_))
    assert a is not None and a.ends_at == datetime(2026, 11, 13, tzinfo=LOCAL_TZ)

    # O fim antes do início e valores fora do dia voltam com o erro, sem mudar nada.
    r = _arrastar(client, id_, 600, 600)
    assert (
        "O fim do compromisso precisa ser depois do início."
        in client.get(r.headers["location"]).text
    )
    r = _arrastar(client, id_, 600, 1500)
    assert "Informe uma data e hora válidas." in client.get(r.headers["location"]).text

    # Quem participa não tem as bordas nem consegue mudar.
    _sair_e_entrar(client, "bia@x.com")
    dia = client.get(f"/agenda?visao=dia&data={DIA.isoformat()}").text
    assert "data-alca=" not in dia
    r = _arrastar(client, id_, 600, 660)
    assert "Só quem criou o compromisso pode alterá-lo." in client.get(r.headers["location"]).text


def test_o_que_atravessa_a_meia_noite_nao_tem_bordas(
    client: TestClient, cenario: dict[str, Any]
) -> None:
    _novo(client, inicio_hora="22:00", fim_data="2026-11-13", fim_hora="02:00")
    html = client.get(f"/agenda?visao=dia&data={DIA.isoformat()}").text
    assert "22:00 – 02:00" in html
    assert 'class="truncate">Ana' not in html  # sozinha, sem a lista de participantes
    assert "data-alca=" not in html


def test_linha_da_hora_atual_e_o_que_passou_apagado(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    hoje = datetime.now(LOCAL_TZ).date()
    for titulo, dia in (("Ontem", hoje - timedelta(days=1)), ("Amanhã", hoje + timedelta(days=1))):
        r = _novo(client, titulo=titulo, inicio_data=dia.isoformat(), fim_data=dia.isoformat())
        assert r.status_code == 303
    # O que já terminou fica apagado (o mouse o acende); o que vem não.
    ontem = client.get(f"/agenda?visao=dia&data={hoje - timedelta(days=1)}").text
    amanha = client.get(f"/agenda?visao=dia&data={hoje + timedelta(days=1)}").text
    assert "opacity-60 transition-opacity hover:opacity-100" in ontem
    assert "opacity-60" not in amanha
    # A linha da hora atual só na coluna de hoje (no dia, as 24 horas: sempre à vista).
    assert re.search(
        r'data-hora-atual [^>]*style="top: [\d.]+%"', client.get("/agenda?visao=dia").text
    )
    assert "data-hora-atual" not in ontem


def test_novo_abre_com_o_cursor_no_titulo(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    assert (
        'id="campo-titulo" name="titulo" type="text" value="" required maxlength="200" autofocus=""'
        in (client.get("/agenda?novo=1").text)
    )
    _novo(client)
    assert "autofocus" not in client.get(f"/agenda?editar={_id(db)}").text


def test_titulo_da_semana_sem_repetir_o_mes_e_o_ano(
    client: TestClient, cenario: dict[str, Any]
) -> None:
    def titulo(data: str) -> str:
        html = client.get(f"/agenda?visao=semana&data={data}").text
        achado = re.search(r"<h1[^>]*>([^<]*)</h1>", html)
        assert achado
        return achado.group(1)

    assert titulo("2026-12-01") == "29 de novembro – 5 de dezembro de 2026"
    assert titulo("2026-12-30") == "27 de dezembro de 2026 – 2 de janeiro de 2027"
    html = client.get(f"/agenda?visao=dia&data={DIA.isoformat()}").text
    assert "qui, 12 de novembro de 2026" in html


def test_cor_pela_origem_e_o_filtro_do_painel(client: TestClient, cenario: dict[str, Any]) -> None:
    _novo(client, titulo="Meu compromisso")
    _sair_e_entrar(client, "bia@x.com")
    _novo(
        client,
        titulo="Convite da Bia",
        inicio_hora="10:00",
        fim_hora="11:00",
        participantes=[cenario["ana"]],
    )
    _sair_e_entrar(client, "ana@x.com")
    url = f"/agenda?visao=semana&data={DIA.isoformat()}"
    html = client.get(url).text
    # Os criados pela pessoa na cor da marca e os convites em roxo.
    assert "tinta-meu" in html.split("Meu compromisso")[0].rsplit("<a ", 1)[1]
    assert "tinta-convite" in html.split("Convite da Bia")[0].rsplit("<a ", 1)[1]
    contas = dict(
        re.findall(
            r'name="(meus|convites)" value="1"[^>]*>\s*<span[^>]*>[^<]*</span>\s*<span[^>]*>(\d+)<',
            html,
        )
    )
    assert contas == {"meus": "1", "convites": "1"}

    # Desmarcar os convites os esconde (o cookie vale nas próximas vezes); as contas continuam.
    r = client.post(
        "/agenda/mostrar",
        data={
            "csrf_token": token_csrf(client),
            "visao": "semana",
            "data": DIA.isoformat(),
            "meus": "1",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == url
    assert "tf_agenda_ocultar=convites" in r.headers["set-cookie"]
    html = client.get(url).text
    assert "Meu compromisso" in html and "Convite da Bia" not in html
    assert re.search(r'name="convites" value="1" class="[^"]*">', html)  # desmarcado
    assert re.search(r'name="meus" value="1" class="[^"]*" checked>', html)
    # Marcar de novo mostra tudo.
    client.post(
        "/agenda/mostrar",
        data={
            "csrf_token": token_csrf(client),
            "visao": "semana",
            "data": DIA.isoformat(),
            "meus": "1",
            "convites": "1",
        },
    )
    assert "Convite da Bia" in client.get(url).text
    # Sem o CSRF, nada muda.
    r = client.post("/agenda/mostrar", data={"visao": "semana", "data": DIA.isoformat()})
    assert r.status_code == 403


def test_mini_calendario_e_os_de_hoje(client: TestClient, cenario: dict[str, Any]) -> None:
    hoje = datetime.now(LOCAL_TZ).date()
    _novo(
        client,
        titulo="Reunião de hoje",
        inicio_data=hoje.isoformat(),
        fim_data=hoje.isoformat(),
        inicio_hora="23:00",
        fim_hora="23:30",
    )
    _novo(
        client,
        titulo="Visita de amanhã",
        inicio_data=(hoje + timedelta(days=1)).isoformat(),
        fim_data=(hoje + timedelta(days=1)).isoformat(),
    )
    html = client.get(f"/agenda?visao=semana&data={DIA.isoformat()}").text
    # Os de hoje, mesmo com a grade em outra semana; o de amanhã não.
    hoje_html = html.split('id="hoje-titulo"')[1].split("</section>")[0]
    assert "Reunião de hoje" in hoje_html and "23:00 – 23:30" in hoje_html
    assert "Visita de amanhã" not in hoje_html

    # O mini calendário mostra o mês da grade, com a semana dela marcada; as setas trocam só ele.
    mini = html.split('id="mini-calendario"')[1].split("</section>")[0]
    assert "novembro de 2026" in mini
    assert mini.count("bg-primary/10") == 7
    assert 'href="/agenda?visao=semana&amp;data=2026-11-12&amp;mes=2026-12"' in mini
    html = client.get(f"/agenda?visao=semana&data={DIA.isoformat()}&mes=2026-12").text
    mini = html.split('id="mini-calendario"')[1].split("</section>")[0]
    assert "dezembro de 2026" in mini and "bg-primary/10" not in mini
    # O ponto nos dias com compromisso.
    _novo(client, titulo="No dia 3", inicio_data="2026-12-03", fim_data="2026-12-03")
    html = client.get("/agenda?visao=mes&data=2026-12-10").text
    mini = html.split('id="mini-calendario"')[1].split("</section>")[0]
    dia3 = re.search(r'data=2026-12-03"[^>]*>3(.*?)</a>', mini, re.S)
    dia4 = re.search(r'data=2026-12-04"[^>]*>4(.*?)</a>', mini, re.S)
    assert dia3 and "rounded-full bg-primary" in dia3.group(1)
    assert dia4 and dia4.group(1).strip() == ""
