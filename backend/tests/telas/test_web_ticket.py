"""Telas do servidor de registro e detalhe do chamado (ADR 0011).

Cenário (a fixture `cenario`): Ana e Bia (supervisora) no TI, Caio na Infra.
"""

import json
import re
from datetime import UTC, datetime
from html import unescape
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text

from chamados.core.timezone import LOCAL_TZ
from tests.apoio import API, anexo, aviso, eventos, formulario, registrar, status_id
from tests.conftest import consultas, criar_cliente, criar_usuario, entrar, grupo


def _novo(cenario: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "grupo": cenario["ti"],
        "titulo": "Impressora parada",
        "descricao": "Não imprime **nada**",
        "client_id": cenario["cliente"],
        "cliente_nome": "Cliente Padrão",
        "responsaveis": [cenario["ana"]],
        "inicio_ajustado": "0",
        **extra,
    }


# --- registro -----------------------------------------------------------------------------------


def test_tela_de_registro(client: TestClient, cenario: dict[str, Any]) -> None:
    r = client.get("/chamados/novo")
    assert r.status_code == 200
    assert "<title>Novo chamado · TicketFlow</title>" in r.text
    assert "tiptap-3.31.4.js" in r.text
    # Ana só está no TI: o grupo já vem escolhido, e ela é a responsável.
    assert f'<option value="{cenario["ti"]}" selected>TI</option>' in r.text
    assert f'name="responsaveis" value="{cenario["ana"]}"' in r.text
    # Trocar de grupo traz os membros dele (o HTMX troca só o trecho #responsaveis).
    r = client.get(f"/chamados/novo?grupo={cenario['ti']}")
    assert f'<option value="{cenario["bia"]}">Bia</option>' in r.text
    # Já concluído, só o supervisor registra.
    assert ">Concluído</option>" not in r.text
    entrar(client, "bia@x.com")
    assert ">Concluído</option>" in client.get("/chamados/novo").text

    entrar(client, "auditor@x.com")
    assert "Você ainda não é membro de nenhum grupo" in client.get("/chamados/novo").text


def test_registro_em_grupos_ativos(client: TestClient, cenario: dict[str, Any], db: Any) -> None:
    # Ana também está num grupo inativo: ele não aparece, e o TI continua vindo escolhido.
    criar_usuario(db, "dani@x.com", nome="Dani", grupos={"Antigo": "member"})
    db.execute(text("UPDATE teams SET is_active = false WHERE name = 'Antigo'"))
    db.execute(
        text(
            "INSERT INTO team_members (team_id, user_id, role) SELECT t.id, u.id, 'member' "
            "FROM teams t, users u WHERE t.name = 'Antigo' AND u.email = 'ana@x.com'"
        )
    )
    db.commit()
    r = client.get("/chamados/novo")
    assert ">Antigo</option>" not in r.text
    assert f'<option value="{cenario["ti"]}" selected>TI</option>' in r.text
    # Grupo de que não é membro: não aparece, e o endereço não o escolhe.
    r = client.get(f"/chamados/novo?grupo={cenario['infra']}")
    assert ">Infra</option>" not in r.text
    assert f'<option value="{cenario["ti"]}" selected>TI</option>' in r.text


def test_admin_registra_em_qualquer_grupo_ativo(
    client: TestClient,
    cenario: dict[str, Any],
    db: Any,
) -> None:
    adm = str(criar_usuario(db, "adm@x.com", "admin", nome="Adm").public_id)
    grupo(db, "Antigo").is_active = False
    db.commit()
    entrar(client, "adm@x.com")
    r = client.get("/chamados/novo")
    assert ">TI</option>" in r.text and ">Infra</option>" in r.text
    assert ">Antigo</option>" not in r.text
    assert "Você ainda não é membro" not in r.text
    # Fora dos próprios grupos, quem registra não começa como responsável.
    r = client.get(f"/chamados/novo?grupo={cenario['infra']}")
    assert f'name="responsaveis" value="{adm}"' not in r.text
    assert f'<option value="{cenario["caio"]}">Caio</option>' in r.text

    dados = _novo(cenario, grupo=cenario["infra"], responsaveis=[cenario["caio"]])
    r = client.post("/chamados/novo", data=formulario(client, **dados), follow_redirects=False)
    assert r.status_code == 303, r.text
    chamado = client.get(f"{API}/{r.headers['location'].rsplit('/', 1)[1]}").json()
    assert chamado["team"]["name"] == "Infra"
    assert chamado["assignee"]["display_name"] == "Caio"


def test_registro_confere_os_campos(client: TestClient, cenario: dict[str, Any]) -> None:
    dados = _novo(cenario, titulo="Oi", client_id="", responsaveis=[])
    r = client.post("/chamados/novo", data=formulario(client, **dados))
    assert r.status_code == 422
    assert "Informe um título com pelo menos 3 letras." in r.text
    assert "Escolha o cliente." in r.text
    assert "Escolha pelo menos uma pessoa responsável." in r.text
    assert 'value="Oi"' in r.text  # o que foi digitado continua
    futuro = {"inicio_data": "2099-01-01", "inicio_hora": "10:00", "inicio_ajustado": "1"}
    r = client.post("/chamados/novo", data=formulario(client, **_novo(cenario, **futuro)))
    assert "O início não pode ficar no futuro." in r.text
    assert client.post("/chamados/novo", data=_novo(cenario)).status_code == 403  # sem CSRF


def test_registro_na_janela_do_chat(client: TestClient, cenario: dict[str, Any]) -> None:
    # Por cima do chat (tickets/_novo_janela.html): só o formulário, que envia pelo HTMX.
    r = client.get("/chamados/novo?flutuante=1")
    assert r.status_code == 200 and "<html" not in r.text and "<title>" not in r.text
    assert 'hx-post="/chamados/novo" hx-target="#novo-chamado-corpo"' in r.text
    assert '<input type="hidden" name="flutuante" value="1">' in r.text
    assert 'id="tempos-sugeridos"' in r.text and "data-fecha-dialogo" in r.text
    # O erro volta no formulário da janela.
    dados = formulario(client, **_novo(cenario, titulo="Oi", flutuante="1"))
    r = client.post("/chamados/novo", data=dados)
    assert r.status_code == 422 and "<html" not in r.text
    assert "Informe um título com pelo menos 3 letras." in r.text
    assert 'name="flutuante" value="1"' in r.text
    # Registrado: a tela fica onde está, e o aviso vem no HX-Trigger.
    r = client.post("/chamados/novo", data={**dados, "titulo": "Impressora parada"})
    assert r.status_code == 204, r.text
    evento = json.loads(r.headers["HX-Trigger"])["chamado-registrado"]
    numero = int(evento["endereco"].rsplit("/", 1)[1])
    texto = f"Chamado #{numero} registrado"
    assert evento == {"texto": texto, "endereco": f"/chamados/{numero}", "erro": False}
    assert client.get(f"{API}/{numero}").json()["title"] == "Impressora parada"
    # Fora do chat, o "Novo chamado" do topo é o link de sempre (a janela não existe).
    html = client.get("/chamados").text
    assert 'href="/chamados/novo" data-novo-chamado' in html and "novo-chamado-janela" not in html


def test_registro_com_a_tarefa_feita(client: TestClient, cenario: dict[str, Any]) -> None:
    assert 'name="tarefa"' in client.get("/chamados/novo").text
    # O tempo inválido ou sem texto volta no formulário, sem registrar.
    dados = formulario(client, **_novo(cenario, tarefa="", tarefa_tempo="01:30"))
    r = client.post("/chamados/novo", data=dados)
    assert r.status_code == 422 and "Descreva a tarefa feita nesse tempo." in r.text
    r = client.post(
        "/chamados/novo", data={**dados, "tarefa": "Troquei o toner", "tarefa_tempo": "1h"}
    )
    assert r.status_code == 422 and "Informe horas e minutos válidos" in r.text
    assert 'value="1h"' in r.text and "Troquei o toner" in r.text
    # Com a tarefa: ela é a primeira do chamado, com o tempo.
    dados = {**dados, "tarefa": "Troquei o toner", "tarefa_tempo": "01:30"}
    r = client.post("/chamados/novo", data=dados, follow_redirects=False)
    assert r.status_code == 303, r.text
    numero = int(r.headers["location"].rsplit("/", 1)[1])
    assert aviso(client, numero) == f"Chamado #{numero} registrado"
    [tarefa] = client.get(f"{API}/{numero}/comments").json()["items"]
    assert tarefa["body"] == "Troquei o toner" and tarefa["time_spent_minutes"] == 90
    # Sem a tarefa, o chamado sai sem nenhuma.
    r = client.post(
        "/chamados/novo", data={**dados, "tarefa": "", "tarefa_tempo": ""}, follow_redirects=False
    )
    numero = int(r.headers["location"].rsplit("/", 1)[1])
    assert client.get(f"{API}/{numero}/comments").json()["items"] == []


def test_registro(client: TestClient, cenario: dict[str, Any]) -> None:
    dados = _novo(
        cenario,
        responsaveis=[cenario["bia"], cenario["ana"]],
        contato="Seu Zé",
        inicio_data="2026-10-01",
        inicio_hora="09:30",
        inicio_ajustado="1",
    )
    r = client.post("/chamados/novo", data=formulario(client, **dados), follow_redirects=False)
    assert r.status_code == 303
    numero = int(r.headers["location"].rsplit("/", 1)[1])
    assert aviso(client, numero) == f"Chamado #{numero} registrado"
    chamado = client.get(f"{API}/{numero}").json()
    # Quem registra fica como principal, se estiver na lista.
    assert chamado["assignee"]["display_name"] == "Ana"
    assert [u["display_name"] for u in chamado["co_assignees"]] == ["Bia"]
    assert chamado["beneficiary_name"] == "Seu Zé"
    inicio = datetime.fromisoformat(chamado["started_at"])
    assert inicio == datetime(2026, 10, 1, 12, 30, tzinfo=UTC)  # 09:30 em São Paulo


def test_opcoes_de_cliente(client: TestClient, cenario: dict[str, Any], db: Any) -> None:
    criar_cliente(db, "Padaria Pão Quente", "11222333000181")
    r = client.get("/clientes/opcoes?q=padaria")
    assert 'data-nome="Padaria Pão Quente"' in r.text
    assert "Cliente Padrão" not in r.text
    assert "Nenhum cliente encontrado." in client.get("/clientes/opcoes?q=zzz").text


# --- detalhe ------------------------------------------------------------------------------------


def test_detalhe(client: TestClient, cenario: dict[str, Any]) -> None:
    numero = registrar(client, cenario, description="**urgente** <script>x</script>")["number"]
    client.post(
        f"{API}/{numero}/comments", json={"body": "Troquei o toner", "time_spent_minutes": 90}
    )
    r = client.get(f"/chamados/{numero}")
    assert r.status_code == 200
    assert f"<title>#{numero} Impressora não imprime · TicketFlow</title>" in r.text
    assert "<strong>urgente</strong> &lt;script&gt;x&lt;/script&gt;" in r.text
    assert "Troquei o toner" in r.text
    assert '<span class="tabular-nums">1h30</span>' in r.text
    assert f'action="/chamados/{numero}/tarefas"' in r.text  # comenta
    assert f'action="/chamados/{numero}/status"' in r.text
    # Entregar e cancelar: só pela troca de status, sem botão próprio.
    assert f'action="/chamados/{numero}/entregar"' not in r.text
    assert 'data-abre-dialogo="cancelar"' not in r.text

    # O auditor vê, mas não altera.
    entrar(client, "auditor@x.com")
    r = client.get(f"/chamados/{numero}")
    assert r.status_code == 200
    assert f'action="/chamados/{numero}/tarefas"' not in r.text
    assert f'action="/chamados/{numero}/status"' not in r.text

    entrar(client, "caio@x.com")
    r = client.get(f"/chamados/{numero}")
    assert r.status_code == 403
    assert "Você não tem acesso a este chamado" in r.text
    assert client.get("/chamados/999999").status_code == 404


def test_tarefa_nova_e_reabertura(client: TestClient, cenario: dict[str, Any]) -> None:
    numero = registrar(client, cenario)["number"]
    url = f"/chamados/{numero}/tarefas"
    r = client.post(url, data=formulario(client, texto="Feito", tempo="01:7"))
    assert r.status_code == 422
    assert "Informe horas e minutos válidos" in r.text
    assert ">Feito</textarea>" in r.text  # o texto não se perde
    r = client.post(url, data=formulario(client, texto="", tempo="00:30"))
    assert "Descreva a tarefa feita nesse tempo." in r.text

    r = client.post(
        url, data=formulario(client, texto="Feito", tempo="00:45"), follow_redirects=False
    )
    assert r.status_code == 303
    assert aviso(client, numero) == "Tarefa adicionada"
    assert client.get(f"{API}/{numero}").json()["time_spent_minutes"] == 45

    # Ana (agente) não conclui; Bia (supervisora) conclui
    concluir = {"status_id": status_id(client, "Concluído")}
    client.post(f"/chamados/{numero}/status", data=formulario(client, **concluir))
    assert client.get(f"{API}/{numero}").json()["status"]["kind"] == "open"
    entrar(client, "bia@x.com")
    client.post(f"/chamados/{numero}/status", data=formulario(client, **concluir))
    entrar(client, "ana@x.com")
    r = client.post(url, data=formulario(client, texto="", acao="reopen"))
    assert "Escreva na tarefa o motivo da reabertura." in r.text
    client.post(url, data=formulario(client, texto="Voltou a falhar", acao="reopen"))
    assert client.get(f"{API}/{numero}").json()["status"]["kind"] == "open"


def test_tarefa_que_cita_imagem_ja_vinculada(
    client: TestClient,
    cenario: dict[str, Any],
) -> None:
    """Copiar para a tarefa uma imagem da descrição não é "anexo já usado": ela só fica no texto.
    Uma imagem colada agora continua sendo vinculada à tarefa."""
    citada = anexo(client, "descricao.png")
    numero = registrar(
        client,
        cenario,
        description=f"![d](/api/v1/attachments/{citada})",
        attachment_ids=[citada],
    )["number"]
    nova = anexo(client, "nova.png")
    imagem = "![{}](/api/v1/attachments/{})"
    texto = f"Como na descrição: {imagem.format('d', citada)} {imagem.format('n', nova)}"
    r = client.post(
        f"/chamados/{numero}/tarefas", data=formulario(client, texto=texto), follow_redirects=False
    )
    assert r.status_code == 303
    anexos = {a["id"]: a["comment_id"] for a in client.get(f"{API}/{numero}").json()["attachments"]}
    assert anexos[citada] is None  # continua na descrição
    assert anexos[nova] is not None  # foi para a tarefa


def test_editar_e_remover_tarefa(client: TestClient, cenario: dict[str, Any]) -> None:
    numero = registrar(client, cenario)["number"]
    tarefa = client.post(f"{API}/{numero}/comments", json={"body": "Primeira versão"}).json()["id"]
    r = client.get(f"/chamados/{numero}?editar={tarefa}")
    assert f'action="/chamados/{numero}/tarefas/{tarefa}"' in r.text
    dados = {
        "texto": "Versão corrigida",
        "tempo": "02:00",
        "feita_data": "2026-10-10",
        "feita_hora": "08:00",
        "feita_ajustado": "1",
    }
    r = client.post(
        f"/chamados/{numero}/tarefas/{tarefa}",
        data=formulario(client, **dados),
        follow_redirects=False,
    )
    assert r.headers["location"] == f"/chamados/{numero}#tarefa-{tarefa}"
    comentario = client.get(f"{API}/{numero}/comments").json()["items"][0]
    assert comentario["body"] == "Versão corrigida"
    assert comentario["time_spent_minutes"] == 120
    assert datetime.fromisoformat(comentario["done_at"]) == datetime(2026, 10, 10, 11, tzinfo=UTC)

    # Outra pessoa não edita: a tela nem mostra o formulário.
    entrar(client, "bia@x.com")
    assert (
        f'action="/chamados/{numero}/tarefas/{tarefa}"'
        not in client.get(f"/chamados/{numero}?editar={tarefa}").text
    )
    entrar(client, "ana@x.com")

    assert "Remover esta tarefa?" in client.get(f"/chamados/{numero}?remover={tarefa}").text
    client.post(f"/chamados/{numero}/tarefas/{tarefa}/remover", data=formulario(client))
    assert client.get(f"{API}/{numero}/comments").json()["items"] == []


def test_acoes_da_lateral(client: TestClient, cenario: dict[str, Any], db: Any) -> None:
    numero = registrar(client, cenario)["number"]
    lateral = f"/chamados/{numero}"

    assert client.post(f"{lateral}/status", data={"status_id": "1"}).status_code == 403  # sem CSRF
    r = client.post(
        f"{lateral}/responsaveis", data=formulario(client, responsaveis=[cenario["bia"]])
    )
    assert aviso(client, numero, r.text) == "Responsável alterado"
    client.post(f"{lateral}/assumir", data=formulario(client))
    assert client.get(f"{API}/{numero}").json()["assignee"]["display_name"] == "Ana"

    outro = criar_cliente(db, "Padaria Pão Quente", "11222333000181")
    client.post(f"{lateral}/cliente", data=formulario(client, client_id=outro))
    assert client.get(f"{API}/{numero}").json()["client"]["name"] == "Padaria Pão Quente"

    entregue = formulario(client, status_id=status_id(client, "Entregue"))
    client.post(f"{lateral}/status", data=entregue)
    assert client.get(f"{API}/{numero}").json()["status"]["kind"] == "delivered"
    r = client.post(
        f"{lateral}/status", data=formulario(client, status_id=status_id(client, "Pendente"))
    )
    assert aviso(client, numero, r.text) == "Status alterado"

    # Transferência: os membros do grupo de destino chegam pela página com ?team_id=.
    assert (
        '<option value="' + cenario["caio"] + '">Caio</option>'
        in client.get(f"{lateral}?team_id={cenario['infra']}").text
    )
    dados = {"team_id": cenario["infra"], "assignee_id": cenario["caio"], "motivo": ""}
    r = client.post(f"{lateral}/transferir", data=formulario(client, **dados))
    assert aviso(client, numero, r.text) == "Informe o motivo da transferência."
    client.post(
        f"{lateral}/transferir", data=formulario(client, **{**dados, "motivo": "É de rede"})
    )
    assert client.get(f"{API}/{numero}").json()["team"]["name"] == "Infra"

    entrar(client, "caio@x.com")
    cancelado = formulario(client, status_id=status_id(client, "Cancelado"))
    r = client.post(f"{lateral}/status", data=cancelado)
    assert aviso(client, numero, r.text) == "Status alterado"
    assert client.get(f"{API}/{numero}").json()["status"]["kind"] == "canceled"


def test_data_de_conclusao_abaixo_do_status(client: TestClient, cenario: dict[str, Any]) -> None:
    """Concluído ou cancelado: abaixo do status, a data da mudança, que pode ser corrigida."""
    numero = registrar(client, cenario)["number"]
    lateral = f"/chamados/{numero}"
    assert f'action="{lateral}/conclusao"' not in client.get(lateral).text  # em aberto, não

    mudar = formulario(client, status_id=status_id(client, "Cancelado"))
    client.post(f"{lateral}/status", data=mudar)
    html = client.get(lateral).text
    assert "Cancelado em</legend>" in html
    agora = datetime.now(LOCAL_TZ)
    assert f'name="conclusao_data" value="{agora:%Y-%m-%d}"' in html  # a da mudança

    def corrigir(dia: str, hora: str) -> str:
        versao = re.search(r'name="versao" value="([^"]*)"', html)
        assert versao
        dados = formulario(
            client, versao=unescape(versao.group(1)), conclusao_data=dia, conclusao_hora=hora
        )
        return aviso(client, numero, client.post(f"{lateral}/conclusao", data=dados).text)

    assert corrigir("2026-10-15", "10:30") == "Data alterada"
    cancelado = client.get(f"{API}/{numero}").json()["canceled_at"]
    assert datetime.fromisoformat(cancelado) == datetime(2026, 10, 15, 10, 30, tzinfo=LOCAL_TZ)
    html = client.get(lateral).text
    assert 'name="conclusao_data" value="2026-10-15"' in html
    assert 'name="conclusao_hora" value="10:30"' in html
    amanha = f"{agora.year + 1}-01-01"
    assert corrigir(amanha, "10:00") == "A data de conclusão não pode ficar no futuro."

    # O do concluído, só quem conclui (Ana, agente, não vê o campo).
    entrar(client, "bia@x.com")
    mudar = formulario(client, status_id=status_id(client, "Concluído"))
    client.post(f"{lateral}/status", data=mudar)
    assert "Concluído em</legend>" in client.get(lateral).text
    entrar(client, "ana@x.com")
    assert f'action="{lateral}/conclusao"' not in client.get(lateral).text


def test_editar_titulo(client: TestClient, cenario: dict[str, Any]) -> None:
    """Editar, ao lado do título, troca o título por um campo (?titulo=editar)."""
    numero = registrar(client, cenario)["number"]
    lateral = f"/chamados/{numero}"
    assert f'href="{lateral}?titulo=editar"' in client.get(lateral).text
    html = client.get(f"{lateral}?titulo=editar").text
    assert 'name="titulo" value="Impressora não imprime"' in html
    versao = re.search(r'action="[^"]*/titulo".*?name="versao" value="([^"]*)"', html, re.S)
    assert versao

    dados = formulario(client, titulo="  Impressora do 3º andar ", versao=unescape(versao.group(1)))
    r = client.post(f"{lateral}/titulo", data=dados)
    assert aviso(client, numero, r.text) == "Título alterado"
    assert client.get(f"{API}/{numero}").json()["title"] == "Impressora do 3º andar"
    # Com a versão de antes (outra pessoa mudou), não sobrescreve.
    r = client.post(f"{lateral}/titulo", data={**dados, "titulo": "Outro"})
    assert aviso(client, numero, r.text).startswith("O chamado mudou desde que você o abriu")
    assert client.get(f"{API}/{numero}").json()["title"] == "Impressora do 3º andar"

    # Quem não edita não vê o botão nem o campo.
    entrar(client, "auditor@x.com")
    html = client.get(lateral).text
    assert "Impressora do 3º andar" in html and "?titulo=editar" not in html
    assert 'name="titulo"' not in client.get(f"{lateral}?titulo=editar").text


def test_editar_descricao(client: TestClient, cenario: dict[str, Any]) -> None:
    """Editar descrição troca o texto do registro pelo editor (?descricao=editar), com imagem."""
    numero = registrar(client, cenario, description="Texto antigo")["number"]
    lateral = f"/chamados/{numero}"
    assert f'href="{lateral}?descricao=editar"' in client.get(lateral).text
    html = client.get(f"{lateral}?descricao=editar").text
    assert ">Texto antigo</textarea>" in html
    versao = re.search(r'action="[^"]*/descricao".*?name="versao" value="([^"]*)"', html, re.S)
    assert versao

    imagem = anexo(client)
    texto = f"Texto novo\n\n![print](/api/v1/attachments/{imagem})"
    dados = formulario(client, descricao=texto, versao=unescape(versao.group(1)))
    r = client.post(f"{lateral}/descricao", data=dados)
    assert aviso(client, numero, r.text) == "Descrição alterada"
    chamado = client.get(f"{API}/{numero}").json()
    assert chamado["description"] == texto
    assert [a["id"] for a in chamado["attachments"]] == [imagem]
    assert eventos(client, numero)[-1]["payload"]["changes"]["description"] == {
        "from": "Texto antigo",
        "to": texto,
    }

    # Quem não edita não vê o botão nem o editor.
    entrar(client, "auditor@x.com")
    html = client.get(lateral).text
    assert "Texto novo" in html and "?descricao=editar" not in html
    html = client.get(f"{lateral}?descricao=editar").text
    assert f'action="{lateral}/descricao"' not in html


def _forms_de_responsaveis(html: str, url: str) -> list[tuple[list[str], str]]:
    """Os formulários da lateral que mandam a lista de responsáveis: (o que enviam, o rótulo do
    botão X, ou "" no "Atribuir a")."""
    forms = re.findall(rf'<form method="post" action="{url}"[^>]*>(.*?)</form>', html, re.S)
    return [
        (
            re.findall(r'<input type="hidden" name="responsaveis" value="([^"]+)">', f),
            next(iter(re.findall(r'aria-label="(Remover [^"]+)"', f)), ""),
        )
        for f in forms
    ]


def test_varios_responsaveis_na_lateral(client: TestClient, cenario: dict[str, Any]) -> None:
    numero = registrar(client, cenario)["number"]
    url = f"/chamados/{numero}/responsaveis"
    r = client.get(f"/chamados/{numero}")
    # Quem atribui vê as etiquetas, e não a linha "Responsável"; a única não tem o X.
    assert '<dt class="text-muted">Responsável</dt>' not in r.text
    assert _forms_de_responsaveis(r.text, url) == [([cenario["ana"]], "")]  # a única, sem X
    assert '<option value="*">Todas as pessoas do grupo</option>' in r.text
    assert f'<option value="{cenario["bia"]}">Bia</option>' in r.text

    # O grupo todo entra sem tirar quem já está.
    r = client.post(url, data=formulario(client, responsaveis=[cenario["ana"], "*"]))
    assert aviso(client, numero, r.text) == "Responsável alterado"
    chamado = client.get(f"{API}/{numero}").json()
    assert chamado["assignee"]["display_name"] == "Ana"
    assert [u["display_name"] for u in chamado["co_assignees"]] == ["Bia"]
    r = client.get(f"/chamados/{numero}")
    # O "Atribuir a" reenvia todos; o X de cada um envia os demais.
    ana, bia = cenario["ana"], cenario["bia"]
    assert _forms_de_responsaveis(r.text, url) == [
        ([ana, bia], ""),
        ([bia], "Remover Ana"),
        ([ana], "Remover Bia"),
    ]
    assert '<option value="*">' not in r.text  # não sobrou ninguém de fora

    # Tirar a Ana: a Bia vira a principal.
    client.post(url, data=formulario(client, responsaveis=[cenario["bia"]]))
    chamado = client.get(f"{API}/{numero}").json()
    assert chamado["assignee"]["display_name"] == "Bia" and chamado["co_assignees"] == []

    r = client.post(url, data=formulario(client))  # lista vazia
    assert aviso(client, numero, r.text) == "Algo deu errado. Tente de novo."
    r = client.post(url, data=formulario(client, responsaveis=[cenario["caio"]]))  # de outro grupo
    assert aviso(client, numero, r.text) == "O responsável precisa ser um membro ativo do grupo."

    # Sem assign_others (o auditor): a linha "Responsável", sem o formulário.
    entrar(client, "auditor@x.com")
    r = client.get(f"/chamados/{numero}")
    assert '<dt class="text-muted">Responsável</dt>' in r.text
    assert f'action="{url}"' not in r.text
    r = client.post(url, data=formulario(client, responsaveis=[cenario["ana"]]))
    assert 'data-aviso="error"' in r.text
    assert client.get(f"{API}/{numero}").json()["assignee"]["display_name"] == "Bia"


def test_casos_de_borda_das_acoes(client: TestClient, cenario: dict[str, Any], db: Any) -> None:
    numero = registrar(client, cenario)["number"]
    chamado = f"/chamados/{numero}"

    r = client.post(
        f"{chamado}/transferir", data=formulario(client, team_id=cenario["infra"], motivo="  ")
    )
    assert aviso(client, numero, r.text) == "Informe o motivo da transferência."

    # Tarefa de outra pessoa ou id inválido: volta ao chamado com o aviso.
    tarefa = client.post(f"{API}/{numero}/comments", json={"body": "Da Ana"}).json()["id"]
    entrar(client, "bia@x.com")
    r = client.post(f"{chamado}/tarefas/{tarefa}", data=formulario(client, texto="Forjado"))
    assert r.url.path == chamado
    assert 'data-aviso="error"' in r.text
    assert "Forjado" not in r.text
    r = client.post(f"{chamado}/tarefas/invalido", data=formulario(client, texto="x"))
    assert aviso(client, numero, r.text) == "Algo deu errado. Tente de novo."


def test_data_ajustada_invalida(client: TestClient, cenario: dict[str, Any]) -> None:
    dados = _novo(cenario, inicio_data="", inicio_hora="10:00", inicio_ajustado="1")
    r = client.post("/chamados/novo", data=formulario(client, **dados))
    assert r.status_code == 422
    assert "Informe uma data e hora válidas." in r.text
    # Status com algarismo que não é ASCII: ignorado, sem erro 500.
    r = client.post("/chamados/novo", data=formulario(client, **_novo(cenario, status_id="²")))
    assert r.status_code == 200  # seguiu para o chamado registrado
    assert r.url.path.startswith("/chamados/")


def test_telas_de_chamado_nao_contam_chamados_por_status(
    client: TestClient,
    cenario: dict[str, Any],
) -> None:
    """A contagem por status percorre todos os chamados: só a tela de Configurações a mostra."""
    numero = registrar(client, cenario)["number"]
    for url in (f"/chamados/{numero}", "/chamados/novo", "/chamados"):
        with consultas(client) as sql:
            assert client.get(url).status_code == 200
        assert not [q for q in sql if "GROUP BY tickets.status_id" in q], url


def test_tela_do_chamado_carrega_o_chamado_uma_vez(
    client: TestClient,
    cenario: dict[str, Any],
) -> None:
    """O detalhe e as tarefas reaproveitam o chamado carregado (com a visibilidade)."""
    numero = registrar(client, cenario)["number"]
    tarefa = client.post(f"{API}/{numero}/comments", json={"body": "Primeira"}).json()["id"]
    for url in (f"/chamados/{numero}", f"/chamados/{numero}?editar={tarefa}"):
        with consultas(client) as sql:
            r = client.get(url)
        assert r.status_code == 200
        assert len([q for q in sql if "WHERE tickets.number = " in q]) == 1, url
    assert ">Primeira</textarea>" in r.text  # a tarefa em edição continua aparecendo
