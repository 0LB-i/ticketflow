"""Implantações (/implantacoes): quem vê, quem muda o dono e apaga, os status, as colunas, as
linhas e as células da grade.

Cenário (a fixture `cenario`): Ana e Bia (supervisora) no TI, Caio na Infra; a Ana já entrou. O
"Cliente Padrão" é o cliente ativo do cenário.
"""

import re
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from chamados.modules.clients.models import Client
from chamados.modules.implementations.models import (
    ImplementationCell,
    ImplementationColumn,
    ImplementationList,
    ImplementationRow,
    ImplementationStatus,
)
from tests.conftest import criar_cliente, criar_usuario, entrar, outra_sessao, token_csrf


def _criar(client: TestClient, nome: str = "Backup dos equipamentos", grupo: str = "") -> Any:
    form = {"csrf_token": token_csrf(client), "nome": nome, "grupo": grupo}
    return client.post("/implantacoes/nova", data=form, follow_redirects=False)


def _url(client: TestClient, **dados: Any) -> str:
    r = _criar(client, **dados)
    assert r.status_code == 303, r.text
    location: str = r.headers["location"]
    # A lista nova abre na janela das colunas.
    assert re.fullmatch(r"/implantacoes/[0-9a-f-]{36}\?colunas=1", location)
    return location.split("?")[0]


def _post(client: TestClient, caminho: str, **dados: Any) -> Any:
    return client.post(
        caminho, data={"csrf_token": token_csrf(client), **dados}, follow_redirects=False
    )


def _como(client: TestClient, email: str) -> TestClient:
    outro = outra_sessao(client)
    entrar(outro, email)
    return outro


def _coluna(client: TestClient, db: Session, url: str, nome: str, tipo: str = "status") -> int:
    r = _post(client, f"{url}/colunas", nome=nome, tipo=tipo)
    assert r.status_code == 303, r.text
    assert r.headers["location"] == f"{url}?colunas=1"
    found = db.scalar(
        select(ImplementationColumn.id)
        .where(ImplementationColumn.name == nome)
        .order_by(ImplementationColumn.id.desc())
    )
    assert found
    return found


def _linha(client: TestClient, db: Session, url: str, nome: str) -> int:
    r = _post(client, f"{url}/linhas", nomes=nome)
    assert r.status_code == 303, r.text
    found = db.scalar(
        select(ImplementationRow.id)
        .where(ImplementationRow.label == nome)
        .order_by(ImplementationRow.id.desc())
    )
    assert found
    return found


def _status(db: Session, nome: str) -> int:
    status = db.scalar(select(ImplementationStatus).where(ImplementationStatus.name == nome))
    assert status
    return status.id


def test_sem_login_vai_para_o_login(client: TestClient, db: Session) -> None:
    r = client.get("/implantacoes", follow_redirects=False)
    assert r.headers["location"] == "/login?volta=%2Fimplantacoes"


def test_nas_ferramentas(client: TestClient, cenario: dict[str, Any]) -> None:
    # Por enquanto, fora do menu lateral: um item das Ferramentas, que fica marcado no menu.
    assert '<a href="/implantacoes" ' not in client.get("/chamados").text
    assert '<a href="/implantacoes" data-ferramenta' in client.get("/ferramentas").text
    html = client.get("/implantacoes").text
    assert 'data-pre-carrega aria-current="page" title="Ferramentas"' in html


def test_lista_vazia_e_a_janela_de_nova(client: TestClient, cenario: dict[str, Any]) -> None:
    assert "Nenhuma lista ainda" in client.get("/implantacoes").text
    html = client.get("/implantacoes?nova=1").text
    assert '<option value="" selected>Só eu</option>' in html
    assert f'value="{cenario["ti"]}"' in html
    assert cenario["infra"] not in html


def test_nova_lista_vem_com_os_status_padrao(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    url = _url(client)
    lista = db.scalar(select(ImplementationList))
    assert lista and lista.team_id is None and lista.owner_id == lista.created_by
    nomes = db.scalars(
        select(ImplementationStatus.name).order_by(ImplementationStatus.position)
    ).all()
    assert nomes == ["Pendente", "Em andamento", "Parcial", "OK", "Não se aplica"]
    html = client.get(url).text
    assert "A lista ainda está vazia" in html
    assert "Backup dos equipamentos" in client.get("/implantacoes").text


def test_pessoal_so_o_dono_ve(client: TestClient, cenario: dict[str, Any]) -> None:
    url = _url(client)
    bia = _como(client, "bia@x.com")
    assert "Backup dos equipamentos" not in bia.get("/implantacoes").text
    assert bia.get(url).status_code == 404
    assert _post(bia, f"{url}/colunas", nome="X", tipo="status").status_code == 404
    r = _post(bia, f"{url}/celula", linha=1, coluna=1, valor="")
    assert r.status_code == 404
    assert r.text == "Lista não encontrada."


def test_do_grupo_os_membros_veem_e_mexem(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    url = _url(client, grupo=cenario["ti"])
    bia = _como(client, "bia@x.com")
    assert "Backup dos equipamentos" in bia.get("/implantacoes").text
    _coluna(bia, db, url, "Mikrotik")

    caio = _como(client, "caio@x.com")
    assert "Backup dos equipamentos" not in caio.get("/implantacoes").text
    assert caio.get(url).status_code == 404


def test_grupo_de_que_nao_e_membro_e_recusado(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    r = _criar(client, grupo=cenario["infra"])
    assert r.status_code == 422
    assert "Grupo inválido." in r.text
    assert db.scalar(select(ImplementationList)) is None


def test_nome_obrigatorio(client: TestClient, cenario: dict[str, Any]) -> None:
    r = _criar(client, nome="  ")
    assert r.status_code == 422
    assert "Informe o nome da lista." in r.text


def test_csrf(client: TestClient, cenario: dict[str, Any]) -> None:
    r = client.post("/implantacoes/nova", data={"nome": "X"}, follow_redirects=False)
    assert r.status_code == 403
    url = _url(client)
    r = client.post(f"{url}/celula", data={"linha": 1, "coluna": 1, "valor": ""})
    assert r.status_code == 403
    assert client.post(f"{url}/colunas", data={"nome": "X", "tipo": "text"}).status_code == 403


def test_dono_muda_so_quem_criou_ou_o_supervisor(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    url = _url(client, grupo=cenario["ti"])
    criar_usuario(db, "davi@x.com", nome="Davi", grupos={"TI": "member"})
    davi = _como(client, "davi@x.com")
    html = davi.get(f"{url}?editar=1").text
    assert "Só quem criou a lista ou o supervisor do grupo muda de quem é." in html
    assert "/remover" not in html
    r = _post(davi, url, nome="Renomeada", grupo="")
    assert r.status_code == 422
    assert "muda o dono" in r.text
    # Renomear, sem mudar o dono, pode.
    assert _post(davi, url, nome="Pelo Davi", grupo=cenario["ti"]).status_code == 303
    assert "Pelo Davi" in davi.get(url).text
    _post(davi, f"{url}/remover")
    db.expire_all()
    assert db.scalar(select(ImplementationList)) is not None

    bia = _como(client, "bia@x.com")
    assert _post(bia, url, nome="Pelo Davi", grupo="").status_code == 303
    # Agora é pessoal da Bia: a Ana, que criou, não vê mais.
    assert client.get(url).status_code == 404


def test_apagar(client: TestClient, cenario: dict[str, Any], db: Session) -> None:
    url = _url(client)
    coluna = _coluna(client, db, url, "Mikrotik")
    linha = _linha(client, db, url, "Servidor de arquivos")
    _post(client, f"{url}/celula", linha=linha, coluna=coluna, valor=_status(db, "OK"))
    r = _post(client, f"{url}/remover")
    assert r.headers["location"] == "/implantacoes"
    for model in (ImplementationList, ImplementationStatus, ImplementationRow):
        assert db.scalar(select(model)) is None
    assert db.scalar(select(ImplementationCell)) is None


def test_celulas_de_status_e_de_texto(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    url = _url(client)
    mikrotik = _coluna(client, db, url, "Mikrotik")
    ip = _coluna(client, db, url, "Servidor BKP", "text")
    linha = _linha(client, db, url, "Servidor de arquivos")
    ok = _status(db, "OK")

    r = _post(client, f"{url}/celula", linha=linha, coluna=mikrotik, valor=ok)
    assert r.status_code == 200
    # A célula volta redesenhada, com a cor do status e quem mudou.
    assert f'<option value="{ok}" selected class="bg-green-solid text-on-solid ' in r.text
    assert 'title="Alterado por Ana em ' in r.text
    r = _post(client, f"{url}/celula", linha=linha, coluna=ip, valor="  172.16.10.14 ")
    assert ">172.16.10.14</textarea>" in r.text

    html = client.get(url).text
    assert f'<option value="{ok}" selected' in html
    assert ">172.16.10.14</textarea>" in html

    # Vazio apaga a célula.
    _post(client, f"{url}/celula", linha=linha, coluna=ip, valor=" ")
    db.expire_all()
    cells = db.scalars(select(ImplementationCell)).all()
    assert [(c.column_id, c.status_id) for c in cells] == [(mikrotik, ok)]

    # Texto longo demais e status que não existe são recusados, em texto.
    r = _post(client, f"{url}/celula", linha=linha, coluna=ip, valor="x" * 201)
    assert r.status_code == 422
    assert r.text == "O texto da célula pode ter até 200 caracteres."
    assert (
        _post(client, f"{url}/celula", linha=linha, coluna=mikrotik, valor="999999").status_code
        == 404
    )
    assert (
        _post(client, f"{url}/celula", linha=linha, coluna=mikrotik, valor="ok").status_code == 404
    )
    # "²" passa no isdigit(), mas não é um id; nem o que não cabe no bigint.
    for invalido in ("²", "9" * 30):
        r = _post(client, f"{url}/celula", linha=linha, coluna=mikrotik, valor=invalido)
        assert r.status_code == 404


def test_celula_de_outra_lista(client: TestClient, cenario: dict[str, Any], db: Session) -> None:
    um = _url(client, nome="Um")
    outra = _url(client, nome="Outra")
    coluna = _coluna(client, db, um, "Zabbix")
    linha = _linha(client, db, um, "Servidor")
    outra_coluna = _coluna(client, db, outra, "Grafana")
    outra_linha = _linha(client, db, outra, "Servidor")
    assert _post(client, f"{outra}/celula", linha=linha, coluna=outra_coluna).status_code == 404
    assert _post(client, f"{outra}/celula", linha=outra_linha, coluna=coluna).status_code == 404
    # O status de uma lista não vale na outra.
    status = db.scalar(
        select(ImplementationStatus.id)
        .join(ImplementationList)
        .where(ImplementationList.name == "Um")
    )
    r = _post(client, f"{outra}/celula", linha=outra_linha, coluna=outra_coluna, valor=status)
    assert r.status_code == 404


def test_colunas(client: TestClient, cenario: dict[str, Any], db: Session) -> None:
    url = _url(client)
    a = _coluna(client, db, url, "Mikrotik")
    b = _coluna(client, db, url, "Huawei")
    _linha(client, db, url, "Servidor")

    def ordem() -> list[str]:
        return re.findall(r'/colunas/\d+/remover"[^>]*>([^<]+)</button>', client.get(url).text)

    assert ordem() == ["Mikrotik", "Huawei"]
    # A ordem nova, arrastada na janela: todos os ids, na ordem.
    r = _post(client, f"{url}/ordem/colunas", ordem=[b, a])
    assert r.status_code == 303 and r.headers["location"] == f"{url}?colunas=1"
    assert ordem() == ["Huawei", "Mikrotik"]
    # Faltando uma (a lista mudou nesse meio tempo), recusa e não muda nada.
    r = _post(client, f"{url}/ordem/colunas", ordem=[a])
    assert r.status_code == 422
    assert "A lista mudou enquanto você arrastava. Tente de novo." in r.text
    assert ordem() == ["Huawei", "Mikrotik"]
    # A janela leva a alça e a ordem atual.
    html = client.get(f"{url}?colunas=1").text
    assert f'data-ordenavel="ordem-colunas" data-ordem="{b},{a}"' in html
    assert "data-alca-ordem" in html and "/mover" not in html

    _post(client, f"{url}/colunas/{a}", nome="  MikroTik ")
    assert ordem() == ["Huawei", "MikroTik"]
    r = _post(client, f"{url}/colunas/{a}", nome="")
    assert r.status_code == 422 and "Informe o nome da coluna." in r.text
    r = _post(client, f"{url}/colunas", nome="X", tipo="planilha")
    assert r.status_code == 422 and "Tipo de coluna inválido." in r.text

    _post(client, f"{url}/colunas/{a}/remover")
    assert ordem() == ["Huawei"]
    assert _post(client, f"{url}/colunas/{a}", nome="Y").status_code == 404


def test_status_novo_editado_e_removido(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    url = _url(client)
    coluna = _coluna(client, db, url, "Zabbix")
    linha = _linha(client, db, url, "Servidor")
    r = _post(client, f"{url}/status", nome="Aguardando o cliente", cor="violet")
    assert r.headers["location"] == f"{url}?status=1"
    novo = _status(db, "Aguardando o cliente")
    html = client.get(url).text
    assert f'<option value="{novo}" class="bg-violet-solid text-on-solid ' in html

    r = _post(client, f"{url}/status/{novo}", nome="Aguardando", cor="roxo")
    assert r.status_code == 422 and "Cor inválida." in r.text
    _post(client, f"{url}/status/{novo}", nome="Aguardando", cor="pink")
    db.expire_all()
    status = db.get(ImplementationStatus, novo)
    assert status and (status.name, status.color) == ("Aguardando", "pink")

    # A cor livre (a tela de cor): #rrggbb, guardada em minúsculas; o texto é sempre preto.
    assert 'data-cor-livre value="#808080"' in client.get(f"{url}?status=1").text
    _post(client, f"{url}/status/{novo}", nome="Aguardando", cor="#1A2B3C")
    db.expire_all()
    assert db.get(ImplementationStatus, novo).color == "#1a2b3c"  # type: ignore[union-attr]
    html = client.get(f"{url}?status=1").text
    assert 'text-on-solid" style="background-color: #1a2b3c"' in html
    assert 'value="#1a2b3c" form="status-' in html and "checked" in html
    _post(client, f"{url}/status/{novo}", nome="Aguardando", cor="#ffee00")
    assert 'text-on-solid my-0.5 hover:brightness-95" style="background-color: #ffee00"' in (
        client.get(url).text
    )
    for ruim in ("#12345", "#gggggg", "1a2b3c"):
        r = _post(client, f"{url}/status/{novo}", nome="Aguardando", cor=ruim)
        assert r.status_code == 422 and "Cor inválida." in r.text

    # O último sobe um lugar.
    ids = db.scalars(select(ImplementationStatus.id).order_by(ImplementationStatus.position)).all()
    _post(client, f"{url}/ordem/status", ordem=[*ids[:-2], ids[-1], ids[-2]])
    db.expire_all()
    nomes = db.scalars(
        select(ImplementationStatus.name).order_by(ImplementationStatus.position)
    ).all()
    assert nomes[-2:] == ["Aguardando", "Não se aplica"]

    # Apagar o status esvazia as células com ele.
    _post(client, f"{url}/celula", linha=linha, coluna=coluna, valor=novo)
    _post(client, f"{url}/status/{novo}/remover")
    db.expire_all()
    assert db.get(ImplementationStatus, novo) is None
    assert db.scalar(select(ImplementationCell)) is None


def test_linhas_de_clientes_e_livres(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    url = _url(client)
    _coluna(client, db, url, "Mikrotik")
    criar_cliente(db, "Zeta Telecom", "11222333000181")
    inativo = criar_cliente(db, "Inativo Ltda", "11444777000161", ativo=False)

    html = client.get(f"{url}?linhas=1").text
    assert "Cliente Padrão" in html and "Zeta Telecom" in html
    assert "Inativo Ltda" not in html

    r = _post(
        client, f"{url}/linhas", clientes=[cenario["cliente"]], nomes="Servidor\n\n Servidor \nRack"
    )
    assert r.status_code == 303
    html = client.get(url).text
    # Em ordem alfabética, e o nome livre repetido entra uma vez só.
    assert re.findall(r'/linhas/\d+/remover"[^>]*>([^<]+)</button>', html) == [
        "Cliente Padrão",
        "Rack",
        "Servidor",
    ]
    # O cliente já na lista some das opções e não entra de novo.
    assert f'value="{cenario["cliente"]}"' not in client.get(f"{url}?linhas=1").text
    _post(client, f"{url}/linhas", clientes=[cenario["cliente"]])
    assert db.scalar(select(ImplementationRow.id).where(ImplementationRow.client_id.is_not(None)))
    assert len(db.scalars(select(ImplementationRow)).all()) == 3

    # O cliente inativo não entra; nem nada, sem cliente nem nome.
    r = _post(client, f"{url}/linhas", clientes=[inativo])
    assert r.status_code == 422 and "Cliente inválido." in r.text
    r = _post(client, f"{url}/linhas", nomes="  ")
    assert r.status_code == 422 and "Escolha um cliente ou escreva um nome." in r.text

    # O nome livre muda; o do cliente vem do cadastro.
    rack = db.scalar(select(ImplementationRow.id).where(ImplementationRow.label == "Rack"))
    cliente = db.scalar(
        select(ImplementationRow.id).where(ImplementationRow.client_id.is_not(None))
    )
    _post(client, f"{url}/linhas/{rack}", nome="Rack 2")
    # O nome de outra linha livre não vale (a importação juntaria as duas).
    r = _post(client, f"{url}/linhas/{rack}", nome="Servidor")
    assert r.status_code == 422 and "Já há uma linha com esse nome." in r.text
    r = _post(client, f"{url}/linhas/{cliente}", nome="Outro nome")
    assert r.status_code == 422 and "A linha de um cliente leva o nome do cadastro." in r.text

    _post(client, f"{url}/linhas/{rack}/remover")
    db.expire_all()
    assert db.get(ImplementationRow, rack) is None
    # O cliente que ficou inativo continua na lista, marcado.
    db.execute(update(Client).values(is_active=False))
    db.commit()
    assert "Cliente Padrão</button> <span" in client.get(url).text


def test_papel_cliente_vai_para_o_painel(client: TestClient, db: Session) -> None:
    criar_cliente(db, "Empresa", "33445566000186")
    usuario = criar_usuario(db, "cli@x.com", "client", nome="Cli")
    usuario.client_id = db.scalar(select(Client.id))
    db.commit()
    entrar(client, "cli@x.com")
    assert client.get("/implantacoes", follow_redirects=False).headers["location"] == "/painel"


def test_grade_com_os_botoes_de_mais(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    url = _url(client)
    # Só com uma coluna a grade já aparece, com o + das linhas embaixo e o das colunas ao lado.
    _coluna(client, db, url, "Mikrotik")
    html = client.get(url).text
    assert "A lista ainda está vazia" not in html
    assert f'hx-get="{url}?linhas=1" hx-select="#painel"' in html
    assert 'aria-label="Adicionar linhas"' in html
    assert 'aria-label="Adicionar coluna"' in html


def test_largura_da_coluna(client: TestClient, cenario: dict[str, Any], db: Session) -> None:
    url = _url(client)
    coluna = _coluna(client, db, url, "Versão", "text")
    linha = _linha(client, db, url, "Servidor")
    caminho = f"{url}/colunas/{coluna}/largura"

    assert _post(client, caminho, largura=150).status_code == 204
    html = client.get(url).text
    assert 'data-fixa style="width: 150px; min-width: 150px"' in html
    # A célula da coluna com largura também leva o data-fixa (o texto quebra na largura).
    r = _post(client, f"{url}/celula", linha=linha, coluna=coluna, valor="texto")
    assert f'<td data-coluna="{coluna}" data-fixa ' in r.text

    for invalida in (10, 5000, "x", "²"):
        r = _post(client, caminho, largura=invalida)
        assert r.status_code == 422 and r.text == "Largura inválida."

    # Vazio volta a acompanhar o conteúdo.
    assert _post(client, caminho, largura="").status_code == 204
    db.expire_all()
    assert db.get(ImplementationColumn, coluna).width is None  # type: ignore[union-attr]

    outra = _url(client, nome="Outra")
    assert _post(client, f"{outra}/colunas/{coluna}/largura", largura=150).status_code == 404
    bia = _como(client, "bia@x.com")
    assert _post(bia, caminho, largura=150).status_code == 404


# Importar planilha --------------------------------------------------------------------------------

PLANILHA = (
    ",SERVIDOR BKP,MIKROTIK,OLT-VSOL,VERSAO,\r\n"
    "CLIENTE PADRAO,172.16.10.14,OK,ok,NETKEEP,Verificar\r\n"
    "BNTEL,172.16.254.50,ok,Parcial,3,\r\n"
    "ITALYNET,,,7,,\r\n"
    ",,,,,\r\n"
    "Servidor de arquivos,10.0.0.1,-,,2,PRONTO\r\n"
    ",,,,,\r\n"
)


def _enviar(client: TestClient, url: str, conteudo: bytes, nome: str = "aba.csv") -> Any:
    return client.post(
        f"{url}/importar",
        data={"csrf_token": token_csrf(client)},
        files={"arquivo": (nome, conteudo, "text/csv")},
    )


def _campo_csv(html: str) -> str:
    found = re.search(r'name="csv" value="([^"]*)"', html, re.S)
    assert found
    return found.group(1).replace("&#34;", '"').replace("&quot;", '"').replace("&amp;", "&")


def test_importar_previa(client: TestClient, cenario: dict[str, Any], db: Session) -> None:
    url = _url(client)
    assert (
        'action="' + url + '/importar" enctype="multipart/form-data"'
        in client.get(f"{url}?importar=1").text
    )
    r = _enviar(client, url, PLANILHA.encode())
    assert r.status_code == 200, r.text
    html = r.text
    # As colunas: B (IP) e E (versão) de texto; C e D de status (o 7 vira status novo); a F, sem
    # cabeçalho, ganha o nome pela letra.
    tipos = dict(
        re.findall(r'name="coluna_(\d+)_tipo".*?<option value="(\w+)" selected', html, re.S)
    )
    assert tipos == {"1": "text", "2": "status", "3": "status", "4": "text", "5": "text"}
    assert 'name="coluna_5_nome" value="Coluna F"' in html
    assert "Status novos: 7" in html
    # As linhas: o cliente achado pelo nome (sem acentos e maiúsculas); os outros, nome livre.
    assert re.search(
        rf'name="linha_1".*?<option value="{cenario["cliente"]}" selected>Cliente Padrão',
        html,
        re.S,
    )
    assert re.search(
        r'name="linha_2".*?<option value="livre" selected>Nome livre: BNTEL', html, re.S
    )
    assert "1 de 4 achadas no cadastro de clientes" in html
    # Nada gravado ainda.
    assert db.scalar(select(ImplementationColumn)) is None


def test_importar_confirma(client: TestClient, cenario: dict[str, Any], db: Session) -> None:
    url = _url(client)
    _coluna(client, db, url, "Mikrotik")  # aproveitada (mesmo nome e tipo)
    csv_text = _campo_csv(_enviar(client, url, PLANILHA.encode()).text)
    form = {
        "csrf_token": token_csrf(client),
        "csv": csv_text,
        **{f"coluna_{i}_incluir": "1" for i in (1, 2, 3, 4)},  # a F fica de fora
        **{
            f"coluna_{i}_tipo": t
            for i, t in {1: "text", 2: "status", 3: "status", 4: "text"}.items()
        },
        "coluna_1_nome": "Servidor BKP",
        "coluna_2_nome": "MIKROTIK",
        "coluna_3_nome": "OLT-VSOL",
        "coluna_4_nome": "Versão",
        "linha_1": cenario["cliente"],
        "linha_2": "livre",
        "linha_3": "pular",
        "linha_5": "livre",
    }
    r = client.post(f"{url}/importar/confirmar", data=form, follow_redirects=False)
    assert r.status_code == 303, r.text
    assert r.headers["location"] == url

    db.expire_all()
    colunas = db.scalars(select(ImplementationColumn.name).order_by(ImplementationColumn.position))
    assert colunas.all() == ["Mikrotik", "Servidor BKP", "OLT-VSOL", "Versão"]
    linhas = db.scalars(select(ImplementationRow).order_by(ImplementationRow.id)).all()
    assert [(r.client_id is not None, r.label) for r in linhas] == [
        (True, None),
        (False, "BNTEL"),
        (False, "Servidor de arquivos"),
    ]
    # O 7 da ITALYNET não entrou (linha pulada): nenhum status novo.
    assert db.scalar(select(ImplementationStatus).where(ImplementationStatus.name == "7")) is None
    html = client.get(url).text
    assert ">172.16.10.14</textarea>" in html
    assert ">NETKEEP</textarea>" in html
    ok = _status(db, "OK")
    assert f'<option value="{ok}" selected' in html
    # "-" é o Não se aplica.
    assert f'<option value="{_status(db, "Não se aplica")}" selected' in html
    assert "Verificar" not in html

    # De novo, com a mesma planilha: aproveita as linhas e as colunas, sem duplicar.
    r = client.post(f"{url}/importar/confirmar", data=form, follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    assert len(db.scalars(select(ImplementationRow)).all()) == 3
    assert len(db.scalars(select(ImplementationColumn)).all()) == 4


def test_importar_status_novo_e_erros(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    url = _url(client)
    csv_text = _campo_csv(_enviar(client, url, PLANILHA.encode()).text)
    base = {"csrf_token": token_csrf(client), "csv": csv_text, "coluna_3_incluir": "1"}
    base |= {"coluna_3_nome": "OLT-VSOL", "coluna_3_tipo": "status"}

    # O mesmo cliente em duas linhas é recusado, com a prévia de volta e nada gravado.
    form = base | {"linha_1": cenario["cliente"], "linha_2": cenario["cliente"]}
    r = client.post(f"{url}/importar/confirmar", data=form)
    assert r.status_code == 422
    assert "O mesmo cliente foi escolhido em duas linhas." in r.text
    assert 'name="csv"' in r.text
    assert db.scalar(select(ImplementationColumn)) is None

    r = client.post(f"{url}/importar/confirmar", data=base | {"linha_1": "x"})
    assert r.status_code == 422 and "Cliente inválido." in r.text

    # A prévia acima do limite da confirmação (1 MB) tem a mensagem dela, não a dos 256 KB.
    r = client.post(f"{url}/importar/confirmar", data=base | {"csv": "x" * (1100 * 1024)})
    assert r.status_code == 422
    assert "A prévia veio grande demais. Envie a planilha de novo." in r.text

    # O 7 vira status novo, cinza, no fim.
    assert (
        client.post(f"{url}/importar/confirmar", data=base, follow_redirects=False).status_code
        == 303
    )
    db.expire_all()
    novo = db.scalar(select(ImplementationStatus).where(ImplementationStatus.name == "7"))
    assert novo and novo.color == "gray" and novo.position == 5


def test_importar_arquivo_invalido(client: TestClient, cenario: dict[str, Any]) -> None:
    url = _url(client)
    r = _enviar(client, url, b"so o cabecalho\n")
    assert r.status_code == 422
    assert "A planilha precisa do cabeçalho e de pelo menos uma linha." in r.text
    r = _enviar(client, url, b"x" * (300 * 1024))
    assert r.status_code == 422 and "A planilha pode ter até 256 KB." in r.text
    # Excel: ponto e vírgula e Windows-1252.
    r = _enviar(client, url, ";Situação\r\nJoão;OK\r\n".encode("cp1252"))
    assert r.status_code == 200
    assert 'value="Situação"' in r.text and "Nome livre: João" in r.text
    r = client.post(f"{url}/importar", data={"csrf_token": token_csrf(client)})
    assert r.status_code == 422 and "Escolha o arquivo da planilha." in r.text


def test_importar_planilha_do_excel_perto_do_limite(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    """A planilha do Excel (Windows-1252) que passa no limite de 256 KB também passa na
    confirmação, regravada em UTF-8 (o "€" vira 3 bytes: o CSV da prévia passa de 256 KB)."""
    url = _url(client)
    linhas = "".join(f"Linha {i};{'€' * 190}\r\n" for i in range(1000))
    arquivo = f"Cliente;Obs\r\n{linhas}".encode("cp1252")
    assert len(arquivo) < 256 * 1024
    csv_text = _campo_csv(_enviar(client, url, arquivo).text)
    assert len(csv_text.encode()) > 256 * 1024
    form = {
        "csrf_token": token_csrf(client),
        "csv": csv_text,
        "coluna_1_incluir": "1",
        "coluna_1_nome": "Obs",
        "coluna_1_tipo": "text",
        # Como o navegador: a escolha de cada linha (mais de 1000 campos ao todo).
        **{f"linha_{i}": "livre" for i in range(1, 1001)},
    }
    r = client.post(f"{url}/importar/confirmar", data=form, follow_redirects=False)
    assert r.status_code == 303, r.text
    assert len(db.scalars(select(ImplementationRow)).all()) == 1000


def test_importar_mais_celulas_que_os_parametros_de_uma_consulta(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    """1000 linhas × 14 colunas: 14 mil células, mais que os 65.535 parâmetros que uma consulta do
    Postgres aceita (5 por célula). Grava tudo, em partes."""
    url = _url(client)
    cabecalho = "Cliente," + ",".join(f"C{i}" for i in range(1, 15))
    linhas = "".join(f"Linha {i}," + ",".join(["OK"] * 14) + "\r\n" for i in range(1000))
    csv_text = _campo_csv(_enviar(client, url, f"{cabecalho}\r\n{linhas}".encode()).text)
    form = {
        "csrf_token": token_csrf(client),
        "csv": csv_text,
        **{f"coluna_{i}_incluir": "1" for i in range(1, 15)},
        **{f"coluna_{i}_nome": f"C{i}" for i in range(1, 15)},
        **{f"coluna_{i}_tipo": "text" for i in range(1, 15)},
        **{f"linha_{i}": "livre" for i in range(1, 1001)},
    }
    r = client.post(f"{url}/importar/confirmar", data=form, follow_redirects=False)
    assert r.status_code == 303, r.text
    assert len(db.scalars(select(ImplementationCell)).all()) == 14_000


def test_pelo_titulo_volta_a_grade(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    url = _url(client)
    coluna = _coluna(client, db, url, "Mikrotik")
    outra = _coluna(client, db, url, "Huawei")
    linha = _linha(client, db, url, "Servidor")
    html = client.get(url).text
    # Os títulos da coluna e da linha livre se renomeiam, a coluna se arrasta e os dois se
    # removem (#menu-grade).
    assert (
        f'data-titulo data-mover data-renomear="{url}/colunas/{coluna}" data-nome="Mikrotik"'
        in html
    )
    assert f'data-renomear="{url}/linhas/{linha}" data-nome="Servidor"' in html
    assert f'data-acao="{url}/colunas/{coluna}/remover"' in html
    assert f'data-acao="{url}/linhas/{linha}/remover"' in html
    assert 'id="menu-grade" popover' in html and "data-rolagem" in html
    r = _post(client, f"{url}/colunas/{coluna}", nome=" MikroTik ", volta="grade")
    assert r.headers["location"] == url
    r = _post(client, f"{url}/linhas/{linha}", nome="Servidor 2", volta="grade")
    assert r.headers["location"] == url
    r = _post(client, f"{url}/ordem/colunas", ordem=[outra, coluna], volta="grade")
    assert r.headers["location"] == url
    db.expire_all()
    assert db.get(ImplementationColumn, coluna).name == "MikroTik"  # type: ignore[union-attr]
    assert db.get(ImplementationColumn, coluna).position == 1  # type: ignore[union-attr]
    assert db.get(ImplementationRow, linha).label == "Servidor 2"  # type: ignore[union-attr]
    r = _post(client, f"{url}/colunas/{coluna}", nome="", volta="grade")
    assert r.status_code == 303 and r.headers["location"] == url
    # Pelo HTMX, o erro vem em texto, para o aviso do canto.
    r = client.post(
        f"{url}/colunas/{coluna}",
        data={"csrf_token": token_csrf(client), "nome": "", "volta": "grade"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 422 and r.text == "Informe o nome da coluna."
    _post(client, f"{url}/colunas/{outra}/remover", volta="grade")

    r = _post(client, f"{url}/colunas/{coluna}/remover", volta="grade")
    assert r.headers["location"] == url
    r = _post(client, f"{url}/linhas/{linha}/remover", volta="grade")
    assert r.headers["location"] == url
    db.expire_all()
    assert db.scalar(select(ImplementationColumn)) is None
    assert db.scalar(select(ImplementationRow)) is None
    # A que já não existe volta à grade com o aviso.
    r = _post(client, f"{url}/linhas/{linha}/remover", volta="grade")
    assert r.status_code == 303 and r.headers["location"] == url


def test_janela_pelo_htmx_continua_aberta(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    url = _url(client)
    _coluna(client, db, url, "Mikrotik")
    html = client.get(f"{url}?colunas=1").text
    # A janela vai pelo HTMX (troca o conteúdo dela e a grade, fora dela).
    assert 'id="painel-conteudo" class="contents" hx-boost="true"' in html
    assert 'hx-select-oob="#grade"' in html and '<div id="grade" ' in html
    # O erro, pelo HTMX, vem com 200, para a janela mostrá-lo.
    r = client.post(
        f"{url}/colunas",
        data={"csrf_token": token_csrf(client), "nome": "", "tipo": "status"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert "Informe o nome da coluna." in r.text
