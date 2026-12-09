"""Projetos (/projetos): quem vê, quem muda o dono e apaga, e o quadro (etapas e setas).

Cenário (a fixture `cenario`): Ana e Bia (supervisora) no TI, Caio na Infra; a Ana já entrou.
"""

import json
import re
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from chamados.modules.clients.models import Client
from chamados.modules.projects.models import Project, ProjectLink, ProjectStep
from tests.conftest import criar_cliente, criar_usuario, entrar, outra_sessao, token_csrf


def _criar(client: TestClient, nome: str = "Migração do e-mail", grupo: str = "") -> Any:
    form = {"csrf_token": token_csrf(client), "nome": nome, "grupo": grupo}
    return client.post("/projetos/novo", data=form, follow_redirects=False)


def _url(client: TestClient, **dados: Any) -> str:
    r = _criar(client, **dados)
    assert r.status_code == 303, r.text
    url: str = r.headers["location"]
    assert re.fullmatch(r"/projetos/[0-9a-f-]{36}", url)
    return url


def _post(client: TestClient, caminho: str, **dados: Any) -> Any:
    return client.post(caminho, data={"csrf_token": token_csrf(client), **dados})


def _etapa(client: TestClient, url: str, titulo: str = "Etapa", x: int = 0, y: int = 0) -> int:
    r = _post(client, f"{url}/etapas", titulo=titulo, x=x, y=y)
    assert r.status_code == 200, r.text
    etapa: int = r.json()["id"]
    return etapa


def _dados(client: TestClient, url: str) -> Any:
    """O JSON que o quadro recebe (o <script id="dados-projeto"> da página)."""
    achado = re.search(r'id="dados-projeto">(.*?)</script>', client.get(url).text)
    assert achado
    return json.loads(achado.group(1))


def _como(client: TestClient, email: str) -> TestClient:
    outro = outra_sessao(client)
    entrar(outro, email)
    return outro


def test_sem_login_vai_para_o_login(client: TestClient, db: Session) -> None:
    r = client.get("/projetos", follow_redirects=False)
    assert r.headers["location"] == "/login?volta=%2Fprojetos"


def test_no_menu(client: TestClient, cenario: dict[str, Any]) -> None:
    assert '<a href="/projetos" ' in client.get("/chamados").text


def test_lista_vazia_e_a_janela_de_novo(client: TestClient, cenario: dict[str, Any]) -> None:
    html = client.get("/projetos").text
    assert "Nenhum projeto ainda" in html
    html = client.get("/projetos?novo=1").text
    # Só eu e os grupos da Ana (o TI), não os outros.
    assert '<option value="" selected>Só eu</option>' in html
    assert f'value="{cenario["ti"]}"' in html
    assert cenario["infra"] not in html


def test_pessoal_so_o_dono_ve(client: TestClient, cenario: dict[str, Any], db: Session) -> None:
    url = _url(client)
    projeto = db.scalar(select(Project))
    assert projeto and projeto.team_id is None and projeto.owner_id == projeto.created_by
    html = client.get("/projetos").text
    assert "Migração do e-mail" in html and "Pessoal" in html
    assert "Migração do e-mail" in client.get(url).text

    bia = _como(client, "bia@x.com")
    assert "Migração do e-mail" not in bia.get("/projetos").text
    assert bia.get(url).status_code == 404
    assert _post(bia, f"{url}/etapas", titulo="X", x=0, y=0).status_code == 404


def test_do_grupo_os_membros_veem(client: TestClient, cenario: dict[str, Any]) -> None:
    url = _url(client, grupo=cenario["ti"])
    bia = _como(client, "bia@x.com")
    assert "Migração do e-mail" in bia.get("/projetos").text
    assert bia.get(url).status_code == 200
    # Quem vê mexe no quadro.
    _etapa(bia, url, "Levantar as contas")

    caio = _como(client, "caio@x.com")
    assert "Migração do e-mail" not in caio.get("/projetos").text
    assert caio.get(url).status_code == 404


def test_grupo_de_que_nao_e_membro_e_recusado(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    r = _criar(client, grupo=cenario["infra"])
    assert r.status_code == 422
    assert "Grupo inválido." in r.text
    assert db.scalar(select(Project)) is None


def test_nome_obrigatorio(client: TestClient, cenario: dict[str, Any]) -> None:
    r = _criar(client, nome="  ")
    assert r.status_code == 422
    assert "Informe o nome do projeto." in r.text


def test_csrf(client: TestClient, cenario: dict[str, Any]) -> None:
    r = client.post("/projetos/novo", data={"nome": "X"}, follow_redirects=False)
    assert r.status_code == 403
    url = _url(client)
    r = client.post(f"{url}/etapas", data={"titulo": "X", "x": 0, "y": 0})
    assert r.status_code == 403
    assert "erro" in r.json()


def test_dono_muda_so_quem_criou_ou_o_supervisor(
    client: TestClient, cenario: dict[str, Any], db: Session
) -> None:
    url = _url(client, grupo=cenario["ti"])
    # A Ana criou: renomeia.
    r = _post(client, url, nome="Renomeado", grupo=cenario["ti"])
    assert r.status_code == 200 and "Renomeado" in r.text

    # A Bia supervisiona o TI: pode; um membro que não criou, não.
    criar_usuario(db, "davi@x.com", nome="Davi", grupos={"TI": "member"})
    davi = _como(client, "davi@x.com")
    assert "Renomeado" in davi.get(url).text
    html = davi.get(f"{url}?editar=1").text
    assert "Só quem criou o projeto ou o supervisor do grupo muda de quem é." in html
    assert "/remover" not in html
    r = _post(davi, url, nome="Renomeado", grupo="")
    assert r.status_code == 422
    assert "muda o dono" in r.text
    # Renomear, sem mudar o dono, pode.
    r = _post(davi, url, nome="Pelo Davi", grupo=cenario["ti"])
    assert r.status_code == 200 and "Pelo Davi" in r.text
    assert _post(davi, f"{url}/remover").status_code == 200  # volta ao projeto com o erro
    db.expire_all()
    assert db.scalar(select(Project)) is not None

    bia = _como(client, "bia@x.com")
    r = _post(bia, url, nome="Pelo Davi", grupo="")
    assert r.status_code == 200
    db.expire_all()
    projeto = db.scalar(select(Project))
    assert projeto and projeto.team_id is None
    # Agora é pessoal da Bia: a Ana, que criou, não vê mais.
    assert client.get(url).status_code == 404


def test_apagar(client: TestClient, cenario: dict[str, Any], db: Session) -> None:
    url = _url(client)
    _etapa(client, url)
    r = client.post(
        f"{url}/remover", data={"csrf_token": token_csrf(client)}, follow_redirects=False
    )
    assert r.headers["location"] == "/projetos"
    assert db.scalar(select(Project)) is None
    assert db.scalar(select(ProjectStep)) is None


def test_quadro_etapas_e_setas(client: TestClient, cenario: dict[str, Any], db: Session) -> None:
    url = _url(client)
    a = _etapa(client, url, "Levantar as contas", 0, 0)
    b = _etapa(client, url, "Criar as caixas", 300, 0)
    c = _etapa(client, url, "Virar o MX", 600, 0)

    assert _post(client, f"{url}/etapas/{a}", titulo="  Levantar  ").json() == {}
    assert _post(client, f"{url}/etapas/{b}/posicao", x=320, y=40).json() == {}
    assert _post(client, f"{url}/ligacoes", de=a, para=b).status_code == 200
    assert _post(client, f"{url}/ligacoes", de=b, para=c).status_code == 200
    # A mesma de novo não muda nada.
    assert _post(client, f"{url}/ligacoes", de=a, para=b).status_code == 200

    # Ciclo e a etapa nela mesma são recusados.
    r = _post(client, f"{url}/ligacoes", de=c, para=a)
    assert r.status_code == 422
    assert r.json()["erro"] == "Essa ligação fecharia um ciclo entre as etapas."
    assert _post(client, f"{url}/ligacoes", de=a, para=a).status_code == 422

    # Os dados que o quadro recebe.
    dados = _dados(client, url)
    assert dados["etapas"][0]["titulo"] == "Levantar"
    assert dados["etapas"][1] == {
        "id": b,
        "titulo": "Criar as caixas",
        "x": 320,
        "y": 40,
        "forma": "rect",
        "cor": None,
    }
    assert {"de": a, "para": b, "ladoDe": None, "ladoPara": None} in dados["ligacoes"]

    # Apagar a etapa leva as setas dela.
    assert _post(client, f"{url}/etapas/{b}/remover").status_code == 200
    db.expire_all()
    assert db.scalars(select(ProjectLink)).all() == []
    assert _post(client, f"{url}/etapas/{b}", titulo="X").status_code == 404

    assert _post(client, f"{url}/ligacoes", de=a, para=c).status_code == 200
    assert _post(client, f"{url}/ligacoes/remover", de=a, para=c).status_code == 200
    db.expire_all()
    assert db.scalars(select(ProjectLink)).all() == []


def test_etapa_de_outro_projeto(client: TestClient, cenario: dict[str, Any]) -> None:
    um = _url(client, nome="Um")
    outro = _url(client, nome="Outro")
    etapa = _etapa(client, um)
    assert _post(client, f"{outro}/etapas/{etapa}/posicao", x=1, y=1).status_code == 404
    other = _etapa(client, outro)
    assert _post(client, f"{outro}/ligacoes", de=etapa, para=other).status_code == 404


def test_titulo_e_posicao_invalidos(client: TestClient, cenario: dict[str, Any]) -> None:
    url = _url(client)
    r = _post(client, f"{url}/etapas", titulo=" ", x=0, y=0)
    assert r.status_code == 422 and r.json()["erro"] == "Informe o título da etapa."
    assert _post(client, f"{url}/etapas", titulo="x" * 201, x=0, y=0).status_code == 422
    assert _post(client, f"{url}/etapas", titulo="X", x=10**7, y=0).status_code == 422


def test_papel_cliente_vai_para_o_painel(client: TestClient, db: Session) -> None:
    criar_cliente(db, "Empresa", "33445566000186")
    usuario = criar_usuario(db, "cli@x.com", "client", nome="Cli")
    usuario.client_id = db.scalar(select(Client.id))
    db.commit()
    entrar(client, "cli@x.com")
    assert client.get("/projetos", follow_redirects=False).headers["location"] == "/painel"


def test_forma_e_cor_da_etapa(client: TestClient, cenario: dict[str, Any], db: Session) -> None:
    url = _url(client)
    etapa = _etapa(client, url, "Decidir")
    # A nova é um retângulo sem cor.
    nova = _dados(client, url)["etapas"][0]
    assert (nova["forma"], nova["cor"]) == ("rect", None)

    assert _post(client, f"{url}/etapas/{etapa}/estilo", forma="circle", cor="green").json() == {}
    db.expire_all()
    passo = db.scalar(select(ProjectStep))
    assert passo and (passo.shape, passo.color) == ("circle", "green")
    assert _dados(client, url)["etapas"][0]["cor"] == "green"

    # Sem cor volta a nula.
    assert _post(client, f"{url}/etapas/{etapa}/estilo", forma="square", cor="").status_code == 200
    db.expire_all()
    passo = db.scalar(select(ProjectStep))
    assert passo and (passo.shape, passo.color) == ("square", None)

    r = _post(client, f"{url}/etapas/{etapa}/estilo", forma="estrela", cor="")
    assert r.status_code == 422 and r.json()["erro"] == "Forma inválida."
    r = _post(client, f"{url}/etapas/{etapa}/estilo", forma="rect", cor="dourado")
    assert r.status_code == 422 and r.json()["erro"] == "Cor inválida."

    # A barra tem as três formas, o sem cor e as 14 cores.
    html = client.get(url).text
    assert len(re.findall(r'data-forma="', html)) == 3
    assert len(re.findall(r'data-cor="', html)) == 15


def test_lados_da_seta(client: TestClient, cenario: dict[str, Any], db: Session) -> None:
    url = _url(client)
    a = _etapa(client, url, "A")
    b = _etapa(client, url, "B", 0, 300)
    r = _post(client, f"{url}/ligacoes", de=a, para=b, lado_de="bottom", lado_para="top")
    assert r.status_code == 200
    assert _dados(client, url)["ligacoes"] == [
        {"de": a, "para": b, "ladoDe": "bottom", "ladoPara": "top"}
    ]
    # A mesma seta de novo só muda os lados.
    _post(client, f"{url}/ligacoes", de=a, para=b, lado_de="left", lado_para="left")
    assert _dados(client, url)["ligacoes"] == [
        {"de": a, "para": b, "ladoDe": "left", "ladoPara": "left"}
    ]
    r = _post(client, f"{url}/ligacoes", de=a, para=b, lado_de="meio", lado_para="top")
    assert r.status_code == 422 and r.json()["erro"] == "Lado inválido."
