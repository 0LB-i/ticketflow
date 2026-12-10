# 20. Quadro de projetos (retirado; para retomar no futuro)

O quadro de projetos (`/projetos`) foi construído em 2026-12-09 e retirado em 2026-12-10. A ideia é boa, mas ainda não faz falta no dia a dia da equipe. Este documento guarda o que foi feito e o que foi decidido, para ele poder voltar quando houver uso.

## 20.1 O que era

Um "Miro leve": uma aba para planejar e acompanhar um trabalho grande da equipe num quadro, com as **etapas** (caixas) ligadas por **setas**. O Miro completo foi descartado por ser complexo demais: ficaram de fora o cursor dos outros ao vivo, o desenho livre e as figuras à vontade.

- **Lista** (`/projetos`): os projetos em cartões (nome, pessoal ou o grupo, quantas etapas, quando mudou), os mexidos por último primeiro. "Novo" abria numa janela no meio da tela e ia direto para o quadro.
- **Quadro** (`/projetos/{id}`): ocupava a área inteira. A barra de cima tinha voltar, nome, dono, Nova etapa, zoom, Ver tudo e Editar (nome e dono). O Remover pedia confirmação com um segundo clique.

## 20.2 Regras decididas com o usuário

- **Quem vê:** o projeto é de uma pessoa (só ela vê) **ou** de um grupo (todos do grupo veem e mexem), nunca dos dois. Quem não vê recebe 404, e o admin não tem acesso especial.
- **Quem muda o dono e apaga:** quem criou, o dono do projeto pessoal ou o supervisor do grupo. Passar um projeto do grupo para "Só eu" o tira de quem criou.
- **Sem confirmação ao apagar** etapa, seta ou zona: a tecla Delete ou o menu apagam direto ("Sem abrir janela, só apagar").
- **Sem texto de ajuda:** as frases de explicação nas janelas de criar e editar e a legenda no rodapé do quadro foram tiradas a pedido.
- **Ciclos recusados:** uma seta que faria a etapa depender dela mesma é recusada, para a ordem das etapas fazer sentido.

## 20.3 O que o quadro fazia

- **Vista:** arrastar o fundo move a vista. A roda do mouse aproxima e afasta em volta do ponteiro (de 20% a 250%). Ver tudo enquadra todas as etapas, e o quadro sempre abre assim (a vista não fica guardada).
- **Etapas:** duplo clique no fundo cria uma etapa e no título a edita. As formas são retângulo (200 px de largura, a altura do texto), quadrado e círculo (160 px de lado, título cortado em 5 linhas). As cores são as 14 das etiquetas do WhatsApp, ou nenhuma. Movem de 10 em 10 px.
- **Setas:** cada etapa tem uma bolinha em cada um dos 4 lados. Arrastar uma bolinha até outra etapa cria a seta, que sai daquele lado e chega no lado da outra mais perto de onde foi solta. Da mesma bolinha saem quantas setas se quiser. A seta pode ser curva (o padrão) ou reta, e contínua ou pontilhada.
- **Dobra da seta:** a seta escolhida mostra uma bolinha no meio. Arrastada, grava o ponto por onde a seta passa, com encaixe de 12 px no alinhamento com as pontas, para os trechos ficarem retos e formar um L. O duplo clique na bolinha tira a dobra.
- **Chamado na etapa:** pelo menu, a etapa podia ser vinculada a um chamado, usando a mesma busca de chamado da agenda. Embaixo do título aparecia um link com o número e o status na cor do status. Quem não vê o chamado via só o número, em cinza.
- **Zonas:** áreas de borda pontilhada **embaixo** das etapas e das setas, com as mesmas formas e cores. O título fica centralizado no topo: arrastar por ele move a zona, e o duplo clique o edita. O canto de baixo à direita muda o tamanho (no mínimo 80 px; quadrado e círculo ficam com os lados iguais). O resto da zona deixa o clique passar para o fundo. As zonas não têm setas e não levam as etapas junto ao mover; levar as etapas foi oferecido, mas não chegou a ser decidido.
- **Menu do botão direito** (no lugar do menu do navegador), conforme o que foi clicado:
  - **fundo:** adicionar etapa ou zona de cada forma no ponto clicado, e Ver tudo;
  - **etapa:** editar, vincular chamado, forma, cor e apagar;
  - **zona:** editar, forma, cor e apagar;
  - **seta:** curva ou reta, contínua ou pontilhada, tirar a dobra e apagar.

  Com o menu aberto, a barra flutuante de forma e cor some, para não aparecerem as duas.
- **Barra flutuante:** a forma e a cor da etapa ou da zona escolhida, mostrada acima dela.
- **Salvar:** cada mudança ia na hora ao servidor. Criar, ligar e apagar só aparecem depois da resposta; mover e renomear aparecem na hora e voltam ao que eram se o servidor recusar. Não havia atualização ao vivo: o que outra pessoa mudou aparecia ao recarregar.

## 20.4 Banco (o desenho final)

| Tabela | Colunas principais | Regras |
|---|---|---|
| `projects` | `public_id` (UUID, na URL), `name` (1–120), `owner_id` **ou** `team_id`, `created_by`, `created_at`, `updated_at` | `(owner_id IS NULL) <> (team_id IS NULL)`; toda mudança no quadro atualiza o `updated_at` (a ordem da lista) |
| `project_steps` | `project_id`, `title` (1–200), `x`, `y` (px do quadro), `shape` (`rect`, `square`, `circle`), `color` (14 ou nula), `ticket_id` (FK `tickets`, `ON DELETE SET NULL`) | apagar o projeto apaga as etapas (`CASCADE`) |
| `project_links` | PK (`source_id`, `target_id`), `project_id`, `source_side` e `target_side` (`top`, `right`, `bottom`, `left` ou nulos = os lados de frente), `path` (`curve`/`straight`), `dashed`, `bend_x` e `bend_y` (os dois ou nenhum) | sem ligar a etapa nela mesma; a mesma seta de novo só muda os lados; apagar a etapa apaga as setas dela |
| `project_zones` | `project_id`, `title` (1–200), `x`, `y`, `width` e `height` (40 a 20.000), `shape`, `color` | no quadrado e no círculo, largura = altura (a maior das duas) |

As migrações foram a `0015` (projetos, etapas e setas) e a `0017` (remoção). Estilo das setas, chamado na etapa e zonas nunca foram publicados.

## 20.5 Como era feito

- **Módulo** `modules/projects/` (models + service) e **telas** em `web/projects.py`, `templates/projects/` e `static/js/projeto.js` (JavaScript puro, sem biblioteca).
- **Quadro em JS:** uma `div` "mundo" deslocada e escalada com `transform`; as etapas e zonas são `div` com posição absoluta em px (não rem, para o desenho ser igual em qualquer monitor); as setas são `<path>` de um `<svg>` no mesmo mundo. A ordem das camadas é: zonas, setas, etapas.
- **Dados iniciais:** o projeto inteiro vai embutido na página como JSON (`<script type="application/json">`, aceito pela CSP por não ser executado).
- **Rotas das mudanças** respondem JSON: `{"id"}` ao criar e `{"erro"}` com a mensagem traduzida, mostrada pelo `avisar()` do `app.js`. São elas:
  - etapas: `/etapas`, `/etapas/{id}`, `/posicao`, `/estilo`, `/chamado`, `/remover`;
  - zonas: `/zonas`, `/zonas/{id}`, `/posicao` (posição e tamanho), `/estilo`, `/remover`;
  - setas: `/ligacoes`, `/ligacoes/estilo`, `/ligacoes/dobra`, `/ligacoes/remover`.
- **Fila de gravação:** as mudanças iam uma de cada vez e na ordem (uma fila de promessas com `fetch`), com o `csrf_token` lido da `<meta name="csrf">`.

**Lições que valem para a próxima vez:**

- **Clique com ponteiro preso:** com `setPointerCapture`, o `dblclick` e o `contextmenu` chegam com o próprio quadro como alvo. Use `document.elementFromPoint(x, y)` para achar o item clicado.
- **Classes do Tailwind:** as classes de cada forma e cor precisam estar escritas por inteiro no JS ou no template, senão o Tailwind não as gera.
- **Comparar JSON nos testes:** o `tojson` do Jinja ordena as chaves. Nos testes, compare o JSON lido, não o texto.
- **Erro ao editar:** chamar `db.rollback()` na rota de editar causava `MissingGreenlet`. A solução foi validar tudo antes de mudar o objeto.
- **Chamado da etapa:** vincular usa o `tickets.service.load`, que dá 403/404 se a pessoa não vê o chamado. Ao mostrar, o número, o título e o status vêm pelo `ticket_visibility_filter` de quem está vendo.

## 20.6 Próximos passos que estavam combinados

1. ~~Lista e quadro com etapas e setas~~ (feito, com formas, cores, menu, dobra, chamado e zonas).
2. Etapa com responsável, prazo e situação: cores, % do projeto e "aguardando a etapa anterior".
3. Atualização ao vivo entre quem está com o projeto aberto, reaproveitando o SSE do chat (`whatsapp/push`).
4. Modelos de processo e aviso ao responsável.

## 20.7 Para trazer de volta

O código da primeira versão (etapas, formas, cores e setas dos 4 lados, com os testes) está no commit `0ff9474`. Os arquivos podem ser recuperados com `git show 0ff9474:<caminho>` ou `git checkout 0ff9474 -- <caminho>`.

Ao voltar:

- **Migração nova:** criar uma migração nova com o desenho da seção 20.4. Não reaproveitar a `0015`, porque a `0017` apaga as tabelas.
- **Ligações com o resto do sistema:** devolver o item do menu (`_ui.html`), o registro em `web/__init__.py` e em `db/models.py`, os textos em `locales/` e `core/i18n.py`, a linha no `test_web_permissoes.py` e a seção no ARCHITECTURE.md.
- **O que não foi commitado:** o menu do botão direito, o estilo e a dobra das setas, o chamado na etapa e as zonas nunca foram commitados. Para eles, esta descrição é a referência.
