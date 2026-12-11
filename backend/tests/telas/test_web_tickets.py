"""Layout das telas do servidor e lista de chamados com as filas (ADR 0011).

Cenário (a fixture `cenario`): Ana e Bia (supervisora) no TI, Caio na Infra.
"""

import re
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from chamados.modules.system.models import SystemSetting
from chamados.web.tickets import _page_numbers
from tests.apoio import API, registrar, status_id
from tests.conftest import criar_cliente, criar_usuario, entrar, token_csrf


def _numeros(html: str) -> list[int]:
    """Números dos chamados na tabela, na ordem (cada linha abre o seu chamado, data-abre)."""
    return [int(n) for n in re.findall(r'data-abre="/chamados/(\d+)"', html)]


def test_sem_login_vai_para_o_login(client: TestClient, db: Session) -> None:
    assert client.get("/", follow_redirects=False).headers["location"] == "/chamados"
    r = client.get("/chamados", follow_redirects=False)
    assert r.headers["location"] == "/login"  # a tela inicial não precisa de "volta"
    r = client.get("/chamados?aba=todos", follow_redirects=False)
    assert r.headers["location"] == "/login?volta=%2Fchamados%3Faba%3Dtodos"


def test_sessao_expirada_no_meio_do_uso(client: TestClient, db: Session) -> None:
    # Num POST, a "volta" seria aberta com GET depois do login: vai para a tela inicial.
    r = client.post("/chamados/status-em-massa", data={"numeros": [1]}, follow_redirects=False)
    assert r.headers["location"] == "/login"
    # Num pedido do HTMX, troca a página inteira em vez de encaixar o login num trecho.
    r = client.get("/chamados?pagina=2", headers={"HX-Request": "true"}, follow_redirects=False)
    assert r.headers["hx-redirect"] == "/login?volta=%2Fchamados%3Fpagina%3D2"
    # Com a página de origem (HX-Current-URL), a volta é ela, não o trecho.
    headers = {"HX-Request": "true", "HX-Current-URL": "https://x/chamados?aba=todos"}
    r = client.get("/clientes/opcoes?q=ab", headers=headers, follow_redirects=False)
    assert r.headers["hx-redirect"] == "/login?volta=%2Fchamados%3Faba%3Dtodos"


def test_parametro_invalido_mostra_uma_pagina(client: TestClient, db: Session) -> None:
    criar_usuario(db, grupos={"TI": "member"})
    entrar(client)
    r = client.get("/chamados?pagina=lixo")
    assert r.status_code == 422
    assert r.headers["content-type"].startswith("text/html")
    # No idioma da pessoa.
    client.post("/idioma", data={"csrf_token": token_csrf(client), "locale": "en"})
    assert '<html lang="en">' in client.get("/chamados?pagina=lixo").text
    assert client.get("/api/v1/tickets?cursor=lixo").headers["content-type"] == (
        "application/problem+json"
    )


def test_endereco_inexistente_fora_da_api_da_a_pagina_de_erro(client: TestClient) -> None:
    # Sem a SPA, nenhum endereço cai num index.html: fora de /api, a página de erro das telas.
    for caminho in ("/uma/rota/qualquer", "/sem-acesso", "/assets/app.js"):
        r = client.get(caminho)
        assert r.status_code == 404
        assert r.headers["content-type"].startswith("text/html")
        assert "Não encontrado" in r.text


def test_senha_provisoria_leva_a_troca(client: TestClient, db: Session) -> None:
    criar_usuario(db, trocar_senha=True)
    entrar(client)
    r = client.get("/chamados", follow_redirects=False)
    assert r.headers["location"] == "/trocar-senha"


def test_layout_menu_conforme_permissao(client: TestClient, db: Session) -> None:
    criar_usuario(db, nome="Ana Souza", grupos={"TI": "member"})
    entrar(client)
    r = client.get("/chamados")
    assert r.status_code == 200
    assert "<title>Chamados · TicketFlow</title>" in r.text
    assert '<meta name="fuso" content="America/Sao_Paulo">' in r.text  # para o chamado.js
    assert 'href="/chamados" class="flex h-10' in r.text
    assert 'aria-current="page"' in r.text
    assert "/chamados/novo" in r.text  # agente registra
    assert "/admin/usuarios" not in r.text  # e não administra
    assert "Ana Souza" in r.text

    criar_usuario(db, "admin@exemplo.com", "admin", nome="Admin")
    entrar(client, "admin@exemplo.com")
    r = client.get("/chamados")
    assert "/admin/usuarios" in r.text
    assert "/admin/configuracoes" in r.text
    assert "/admin/clientes" in r.text  # o papel Administrador (e o grupo marcado) vê os clientes


def test_filas_contadores_e_filtros(client: TestClient, cenario: dict[str, Any]) -> None:
    meu = registrar(client, cenario, title="Comigo")["number"]
    parado = registrar(client, cenario, title="Parado")["number"]
    client.post(f"{API}/{parado}/transitions", json={"action": "wait", "comment": "Esperando"})
    da_bia = registrar(client, cenario, title="Com a Bia", assignee=cenario["bia"])["number"]
    aguardando, concluido_id = (
        status_id(client, "Aguardando cliente"),
        status_id(client, "Concluído"),
    )

    r = client.get("/chamados")  # sem aba: Meus
    assert _numeros(r.text) == [parado, meu]
    assert 'aria-current="page">\n      Meus' in r.text
    # O contador da aba aberta na cor da marca; o das outras, cinza.
    contador = '<span class="rounded-full px-2 text-sm tabular-nums {}">{}</span>'
    assert contador.format("bg-primary/10 text-primary", 2) in r.text
    assert contador.format("bg-surface-raised", 1) in r.text

    assert _numeros(client.get("/chamados?aba=aguardando").text) == [parado]
    assert _numeros(client.get("/chamados?aba=todos").text) == [da_bia, parado, meu]
    assert _numeros(client.get(f"/chamados?aba=todos&status={aguardando}").text) == [parado]
    assert _numeros(client.get("/chamados?aba=todos&responsavel=eu").text) == [parado, meu]
    # Status também nas outras filas, só com os status delas; responsável, fora da aba Meus.
    assert _numeros(client.get(f"/chamados?aba=meus&status={aguardando}").text) == [parado]
    assert _numeros(client.get(f"/chamados?aba=meus&status={concluido_id}").text) == [parado, meu]
    assert _numeros(client.get("/chamados?aba=aguardando&responsavel=eu").text) == [parado]
    assert 'name="responsavel"' not in client.get("/chamados?aba=meus").text
    r = client.get(f"/chamados?aba=todos&grupo={cenario['infra']}")
    assert "Nenhum chamado encontrado." in r.text
    assert _numeros(client.get("/chamados?aba=todos&grupo=invalido").text) == [da_bia, parado, meu]


def test_lista_vazia_diz_o_que_fazer(client: TestClient, cenario: dict[str, Any]) -> None:
    registrar(client, cenario, title="Com a Bia", assignee=cenario["bia"])
    # Meus sem chamados: a dica, registrar um (além do botão do cabeçalho) e a aba Todos.
    r = client.get("/chamados")
    assert "Nenhum chamado com você." in r.text
    assert "Quando alguém atribuir um chamado a você" in r.text
    assert r.text.count('href="/chamados/novo"') == 2
    assert "Ver a aba Todos (1)" in r.text
    # Com filtro, limpar os filtros (também na barra acima da lista); com busca, limpar a busca.
    r = client.get(f"/chamados?aba=todos&grupo={cenario['infra']}")
    assert "Nenhum chamado com os filtros escolhidos." in r.text
    assert r.text.count("Limpar os filtros") == 2
    assert "Ver a aba Todos" not in r.text
    r = client.get("/chamados?aba=todos&q=inexistente")
    assert "Confira o número ou tente outras palavras." in r.text
    assert r.text.count("Limpar a busca") == 2


def test_admin_filtra_concluidos_e_cancelados_em_todas_as_filas(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    criar_usuario(db, "admin@x.com", "admin", nome="Admin", grupos={"TI": "member"})
    entrar(client, "admin@x.com")
    aberto = registrar(client, cenario)["number"]
    concluido = registrar(client, cenario)["number"]
    cancelado = registrar(client, cenario)["number"]
    client.post(
        f"{API}/{concluido}/transitions",
        json={"action": "close", "comment": "Pronto", "resolution_code_id": 1},
    )
    client.post(f"{API}/{cancelado}/transitions", json={"action": "cancel", "comment": "Engano"})

    concluido_id, cancelado_id = status_id(client, "Concluído"), status_id(client, "Cancelado")
    for aba in ("meus", "aguardando"):
        r = client.get(f"/chamados?aba={aba}")
        assert f'<option value="{concluido_id}">Concluído</option>' in r.text
        assert f'<option value="{cancelado_id}">Cancelado</option>' in r.text
    # A fila continua a mesma (os meus, os dos meus grupos); o status escolhido troca o "em
    # andamento". Sem escolha, só os em andamento, e as contagens também.
    assert _numeros(client.get("/chamados?aba=meus").text) == [aberto]
    assert _numeros(client.get(f"/chamados?aba=meus&status={concluido_id}").text) == [concluido]
    assert _numeros(client.get(f"/chamados?aba=meus&status={cancelado_id}").text) == [cancelado]
    assert _numeros(client.get(f"/chamados?aba=aguardando&status={concluido_id}").text) == [
        concluido
    ]

    # Para os demais, nada muda: as filas só têm os em andamento.
    entrar(client, "ana@x.com")
    r = client.get("/chamados?aba=meus")
    assert f'<option value="{concluido_id}">' not in r.text
    assert _numeros(client.get(f"/chamados?aba=meus&status={concluido_id}").text) == []


def test_todos_comeca_nos_em_andamento(client: TestClient, cenario: dict[str, Any]) -> None:
    aberto = registrar(client, cenario)["number"]
    encerrado = registrar(client, cenario)["number"]
    client.post(f"{API}/{encerrado}/transitions", json={"action": "cancel", "comment": "Engano"})
    cancelado_id = status_id(client, "Cancelado")
    assert _numeros(client.get("/chamados?aba=todos").text) == [aberto]
    assert _numeros(client.get("/chamados?aba=todos&status=todos").text) == [encerrado, aberto]
    assert _numeros(client.get(f"/chamados?aba=todos&status={cancelado_id}").text) == [encerrado]
    # A contagem da aba também é a dos em andamento.
    r = client.get("/chamados?aba=todos")
    assert re.search(r'Todos\s*<span class="rounded-full[^"]*">1</span>', r.text)


def test_filtro_de_cliente(client: TestClient, cenario: dict[str, Any], db: Session) -> None:
    outro = criar_cliente(db, "Outro Cliente", "11222333000181")
    do_padrao = registrar(client, cenario)["number"]
    do_outro = registrar(client, cenario, client_id=outro)["number"]
    r = client.get(f"/chamados?aba=todos&cliente={outro}")
    assert _numeros(r.text) == [do_outro]
    assert "Outro Cliente" in r.text  # a etiqueta do escolhido
    r = client.get(f"/chamados?aba=todos&cliente={outro}&cliente={cenario['cliente']}")
    assert _numeros(r.text) == [do_outro, do_padrao]
    assert _numeros(client.get("/chamados?aba=todos&cliente=sem-cliente").text) == []
    # Trocar de aba mantém o cliente.
    assert f"/chamados?aba=meus&amp;cliente={outro}" in r.text


def test_filtro_de_periodo(client: TestClient, cenario: dict[str, Any]) -> None:
    antigo = registrar(client, cenario, started_at="2026-03-10T23:30:00-03:00")["number"]
    recente = registrar(client, cenario, started_at="2026-03-20T09:00:00-03:00")["number"]
    assert _numeros(client.get("/chamados?aba=todos&de=2026-03-11").text) == [recente]
    assert _numeros(client.get("/chamados?aba=todos&ate=2026-03-10").text) == [antigo]
    r = client.get("/chamados?aba=todos&de=2026-03-10&ate=2026-03-20")
    assert _numeros(r.text) == [recente, antigo]
    # Um campo só, com as duas datas, que abre um calendário (app.js).
    assert 'data-periodo="de ate" data-limpar="Limpar" data-hoje="Hoje"' in r.text
    assert "10/03/2026 – 20/03/2026" in r.text
    assert 'name="de" value="2026-03-10"' in r.text and 'name="ate" value="2026-03-20"' in r.text
    assert "Qualquer data" in client.get("/chamados?aba=todos").text
    # Fim antes do início: o aviso, e o período não filtra.
    r = client.get("/chamados?aba=todos&de=2026-03-20&ate=2026-03-10")
    assert "A data final precisa ser igual ou depois da inicial." in r.text
    assert _numeros(r.text) == [recente, antigo]
    assert _numeros(client.get("/chamados?aba=todos&de=invalida").text) == [recente, antigo]


def test_limpar_os_filtros_mantem_a_aba_e_a_busca(
    client: TestClient, cenario: dict[str, Any]
) -> None:
    registrar(client, cenario)
    assert "Limpar os filtros" not in client.get("/chamados?aba=todos&q=toner").text
    r = client.get(f"/chamados?aba=todos&grupo={cenario['ti']}&de=2026-03-01&q=toner")
    assert 'href="/chamados?aba=todos&amp;q=toner"' in r.text
    assert "Limpar os filtros" in r.text


def test_quem_nao_tem_grupo_comeca_em_todos(
    client: TestClient,
    cenario: dict[str, Any],
) -> None:
    numero = registrar(client, cenario)["number"]
    entrar(client, "auditor@x.com")
    r = client.get("/chamados")
    assert 'aria-current="page">\n      Todos' in r.text
    assert _numeros(r.text) == [numero]


def test_busca(client: TestClient, cenario: dict[str, Any]) -> None:
    impressora = registrar(client, cenario, title="Impressora travada")["number"]
    registrar(client, cenario, title="Monitor apagado")
    r = client.get("/chamados?aba=todos&q=%231234", follow_redirects=False)
    assert r.headers["location"] == "/chamados/1234"
    r = client.get("/chamados?aba=todos&q=impressora")
    assert _numeros(r.text) == [impressora]
    assert "Resultados da busca por “impressora”" in r.text
    assert 'href="/chamados?aba=todos"' in r.text  # limpar a busca


def test_paginas_numeradas(client: TestClient, cenario: dict[str, Any]) -> None:
    """25 por página, sem nada nas Configurações."""
    numeros = [registrar(client, cenario)["number"] for _ in range(26)]
    numeros.reverse()  # o mais novo primeiro
    r = client.get("/chamados?aba=todos")
    assert _numeros(r.text) == numeros[:25]
    assert "1–25 de 26" in r.text
    assert 'href="/chamados?aba=todos" aria-current="page" aria-label="Página 1"' in r.text
    assert 'href="/chamados?aba=todos&amp;pagina=2" aria-label="Página 2"' in r.text
    r = client.get("/chamados?aba=todos&pagina=2")
    assert _numeros(r.text) == numeros[25:]
    assert "26–26 de 26" in r.text
    # O status em massa volta para a mesma página.
    assert 'name="volta" value="/chamados?aba=todos&amp;pagina=2"' in r.text
    # Fora do intervalo: a mais próxima.
    assert _numeros(client.get("/chamados?aba=todos&pagina=9").text) == numeros[25:]
    assert _numeros(client.get("/chamados?aba=todos&pagina=0").text) == numeros[:25]
    # Os filtros contam: com uma página só, sem a paginação.
    r = client.get(f"/chamados?aba=todos&q={numeros[0]}0")  # nenhum
    assert "Páginas da lista" not in r.text


def test_numeros_das_paginas() -> None:
    assert _page_numbers(1, 1) == [1]
    assert _page_numbers(1, 5) == [1, 2, 3, 4, 5]
    assert _page_numbers(1, 20) == [1, 2, 3, None, 20]
    assert _page_numbers(10, 20) == [1, None, 8, 9, 10, 11, 12, None, 20]
    assert _page_numbers(4, 20) == [1, 2, 3, 4, 5, 6, None, 20]
    assert _page_numbers(5, 20) == [1, 2, 3, 4, 5, 6, 7, None, 20]  # sem "…" no lugar do 2
    assert _page_numbers(20, 20) == [1, None, 18, 19, 20]


def test_chamados_por_pagina_das_configuracoes(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    db.add(SystemSetting(key="ticket_list", value={"page_size": 50}))
    db.commit()
    numeros = [registrar(client, cenario)["number"] for _ in range(26)]
    r = client.get("/chamados")
    assert _numeros(r.text) == numeros[::-1]
    assert "Páginas da lista" not in r.text  # uma página só
    # Todos: uma página só, com o total.
    db.query(SystemSetting).filter_by(key="ticket_list").update({"value": {"page_size": None}})
    db.commit()
    numeros += [registrar(client, cenario)["number"] for _ in range(25)]
    r = client.get("/chamados?pagina=2")
    assert _numeros(r.text) == numeros[::-1]
    assert "Páginas da lista" not in r.text


def test_cabecalho_ordena_pela_coluna_em_tres_cliques(
    client: TestClient, cenario: dict[str, Any]
) -> None:
    banana = registrar(client, cenario, title="Banana")["number"]
    arvore = registrar(client, cenario, title="Árvore")["number"]
    abacaxi = registrar(client, cenario, title="abacaxi")["number"]

    # Sem ordem: o mais novo primeiro, e o título leva de A a Z.
    r = client.get("/chamados?aba=todos")
    assert _numeros(r.text) == [abacaxi, arvore, banana]
    assert 'href="/chamados?aba=todos&amp;ordem=titulo"' in r.text
    assert "aria-sort" not in r.text
    # De A a Z sem olhar maiúscula e acento; o próximo clique inverte.
    r = client.get("/chamados?aba=todos&ordem=titulo")
    assert _numeros(r.text) == [abacaxi, arvore, banana]
    assert 'aria-sort="ascending"' in r.text
    assert 'href="/chamados?aba=todos&amp;ordem=-titulo"' in r.text
    # De Z a A; o terceiro clique volta à ordem padrão.
    r = client.get("/chamados?aba=todos&ordem=-titulo")
    assert _numeros(r.text) == [banana, arvore, abacaxi]
    assert 'aria-sort="descending"' in r.text
    assert 'href="/chamados?aba=todos"' in r.text
    # Os filtros guardam a ordem; um valor desconhecido é a ordem padrão.
    assert '<input type="hidden" name="ordem" value="-titulo">' in r.text
    assert _numeros(client.get("/chamados?aba=todos&ordem=lixo").text) == [
        abacaxi,
        arvore,
        banana,
    ]


def test_cada_coluna_ordena_nos_dois_sentidos(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    zeta = criar_cliente(db, "Zeta Ltda", "11222333000181")
    primeiro = registrar(client, cenario, started_at="2026-03-10T09:00:00-03:00")["number"]
    segundo = registrar(client, cenario, client_id=zeta, started_at="2026-03-20T09:00:00-03:00")[
        "number"
    ]
    # A Bia comenta no primeiro: ele passa a ser o de movimentação mais recente.
    entrar(client, "bia@x.com")
    client.post(f"{API}/{primeiro}/comments", json={"body": "Mexido por último"})
    entrar(client, "ana@x.com")
    for coluna, crescente in {
        "cliente": [primeiro, segundo],  # "Cliente Padrão" antes de "Zeta Ltda"
        "inicio": [primeiro, segundo],
        "movimentacao": [segundo, primeiro],
    }.items():
        assert _numeros(client.get(f"/chamados?aba=todos&ordem={coluna}").text) == crescente
        r = client.get(f"/chamados?aba=todos&ordem=-{coluna}")
        assert _numeros(r.text) == crescente[::-1], coluna
    # Mesmo responsável: no empate, a ordem padrão (o mais novo primeiro).
    for coluna in ("responsavel", "-responsavel"):
        r = client.get(f"/chamados?aba=todos&ordem={coluna}")
        assert _numeros(r.text) == [segundo, primeiro], coluna


def test_ordena_pelas_horas_e_pagina_na_ordem(client: TestClient, cenario: dict[str, Any]) -> None:
    numeros = [registrar(client, cenario)["number"] for _ in range(26)]
    for minutos, numero in enumerate(numeros, start=1):
        client.post(
            f"{API}/{numero}/comments", json={"body": "Feito", "time_spent_minutes": minutos}
        )
    r = client.get("/chamados?aba=todos&ordem=horas")
    assert _numeros(r.text) == numeros[:25]  # do menor tempo ao maior
    assert 'href="/chamados?aba=todos&amp;ordem=horas&amp;pagina=2"' in r.text
    assert _numeros(client.get("/chamados?aba=todos&ordem=horas&pagina=2").text) == numeros[25:]
    assert _numeros(client.get("/chamados?aba=todos&ordem=-horas").text)[0] == numeros[-1]


def test_status_em_massa(client: TestClient, cenario: dict[str, Any]) -> None:
    status = {s["name"]: s["id"] for s in client.get("/api/v1/statuses").json()["items"]}
    a = registrar(client, cenario)["number"]
    b = registrar(client, cenario)["number"]
    # Ana não supervisiona: a lista não tem a seleção.
    assert 'id="em-massa"' not in client.get("/chamados").text

    entrar(client, "bia@x.com")
    assert 'id="em-massa"' in client.get("/chamados?aba=todos").text
    dados = {
        "numeros": [a, b, 9999],
        "status_id": status["Concluído"],
        "csrf_token": token_csrf(client),
        "volta": "/chamados?aba=todos",
    }
    assert (
        client.post("/chamados/status-em-massa", data={**dados, "csrf_token": "x"}).status_code
        == 403
    )
    r = client.post("/chamados/status-em-massa", data=dados, follow_redirects=False)
    assert r.headers["location"] == "/chamados?aba=todos"
    r = client.get("/chamados?aba=todos")
    assert "Chamados alterados: 2" in r.text
    assert "Não mudaram: #9999 (Chamado não encontrado.)" in r.text
    assert "Chamados alterados" not in client.get("/chamados?aba=todos").text  # aviso some
    assert client.get(f"{API}/{a}").json()["status"]["name"] == "Concluído"

    r = client.post("/chamados/status-em-massa", data={**dados, "status_id": 99})
    assert 'data-aviso="error"' in r.text
    assert "Chamados alterados" not in r.text

    # Mais de 200 de uma vez: a API recusa, e a tela avisa.
    r = client.post("/chamados/status-em-massa", data={**dados, "numeros": list(range(1, 202))})
    assert "Selecione no máximo 200 chamados de cada vez." in r.text
    # Muitas falhas: o aviso lista as 10 primeiras (o cookie do aviso tem limite de 4 KB).
    r = client.post("/chamados/status-em-massa", data={**dados, "numeros": list(range(1, 16))})
    assert "#10 (Chamado não encontrado.) e mais 5" in r.text


def test_idioma_da_pessoa(client: TestClient, db: Session) -> None:
    user = criar_usuario(db, grupos={"TI": "member"})
    entrar(client)
    csrf = token_csrf(client)
    dados = {"csrf_token": csrf, "locale": "en", "volta": "/chamados?aba=todos"}
    r = client.post("/idioma", data=dados, follow_redirects=False)
    assert r.headers["location"] == "/chamados?aba=todos"
    r = client.get("/chamados")
    assert '<html lang="en">' in r.text
    assert "<title>Tickets · TicketFlow</title>" in r.text

    client.post("/idioma", data={**dados, "locale": "padrao"})
    db.refresh(user)
    assert user.locale is None
    client.post("/idioma", data={**dados, "locale": "fr"})  # ignorado
    db.refresh(user)
    assert user.locale is None
