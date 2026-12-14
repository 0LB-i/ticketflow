# Propostas de repaginação dos Relatórios (2026-12-14)

Desenhos para escolher o novo visual das telas do menu **Relatórios**: as 7 abas de hoje
(Produtividade, Clientes, Clientes geral, Histórico, Horas extras, Chamados e Minhas horas). São
**5 variações**, cada uma com UX e visual próprios, desenhadas para as 7 telas. Cada tela tem **uma
imagem no modo claro e outra no escuro** (`…-claro.png` e `…-escuro.png`), 70 imagens no total. Os
dados são de exemplo e os mesmos em todas, para comparar lado a lado.

O menu lateral é o de hoje (laranja no claro, escuro no escuro), menos na R2, que o recolhe.

| Pasta | Proposta | A ideia |
|---|---|---|
| [R1-refino](R1-refino) | **Refino** | A estrutura de hoje, polida. A mais segura |
| [R2-analista](R2-analista) | **Analista** | Denso, para cruzar números: filtros sempre à vista num painel e tabelas com mapa de calor |
| [R3-resumo](R3-resumo) | **Resumo** | O relatório se lê como um texto, igual ao PDF que vai para o cliente |
| [R4-central](R4-central) | **Central de relatórios** | As abas viram uma lista lateral agrupada por assunto, com a descrição de cada uma |
| [R5-exploracao](R5-exploracao) | **Exploração** | Cartões em mosaico e um painel de detalhe que abre ao lado ao clicar num item |

As telas, em cada pasta: `1-produtividade`, `2-clientes`, `3-clientes-geral`, `4-historico`,
`5-horas-extras`, `6-chamados` e `7-minhas-horas`.

## R1 · Refino

- **Abas com ícone** e a descrição da aba logo abaixo.
- **Filtros num cartão só**, numa linha: o período com as datas à vista, as etiquetas e o
  "Limpar filtros". O **Comparar com** e o **Baixar** sobem para o topo da página.
- **Cartões com a variação** numa pílula colorida (verde melhorou, vermelho piorou) e um
  **minigráfico** da tendência.
- Gráficos em cartões com título, subtítulo e os botões de baixar o CSV e de mais ações.
- Tabelas com **barra pequena** na coluna de horas e a linha de total.
- Clientes: o cartão novo **"Horas e o plano dos clientes"** (rosca: no plano, além do plano, sem plano).
- Histórico: busca por cliente e filtro por tipo.
- Minhas horas: o anel do quanto foi lançado da semana e o dia aberto com as tarefas.

## R2 · Analista

- **Menu recolhido** (só ícones) e um **painel de filtros fixo à esquerda**: o período numa lista
  (Mês atual, Mês anterior, Últimos 30 dias…), as datas, o Comparar com num seletor e os grupos, as
  pessoas e os clientes com **caixas de marcar e o total de cada um** ao lado.
- As abas num **seletor compacto** no topo, junto com CSV, PDF e Imprimir.
- Os números numa **faixa só**, com o valor de antes ("antes 381h50").
- Gráficos menores, lado a lado; tabelas densas com **mapa de calor** (a célula mais escura é a maior),
  **ordenação** pelo título da coluna e colunas calculadas (média por tarefa, % do plano usado).
- Clientes geral vira **uma tabela com caixas de marcar** ("Baixar os marcados (ZIP)") e a prévia do
  PDF do cliente escolhido embaixo.
- Minhas horas: a semana **hora a hora** (mapa de calor), com o tempo fora do expediente marcado.

## R3 · Resumo

- Uma **coluna central** de leitura, fundo de papel quente; título grande com o período.
- Os filtros viram **uma frase** com as escolhas sublinhadas: "De **1 a 14 de dezembro**, para **o
  grupo Suporte N1**… comparado com **o período anterior**".
- **Em resumo**: um parágrafo escrito a partir dos números ("A equipe lançou 412h30… a hora extra
  subiu 21%… o dia mais cheio foi quarta, 9/12").
- Números grandes sem caixa, com a variação e o valor de antes; gráficos sem grade, com o rótulo e
  uma nota no próprio dado ("Pico na quarta, 9/12").
- PDF, CSV, Imprimir e **Copiar link** como links no topo.
- Clientes geral mostra cada cliente **como a página do PDF**; Histórico agrupado por Hoje / Esta
  semana / Antes.

## R4 · Central de relatórios

- As 7 abas viram uma **lista lateral agrupada** (Equipe, Clientes, Chamados, Pessoal), cada uma com
  a descrição de uma linha, **busca** e **favoritos** (a estrela).
- O relatório aberto ganha uma **faixa na cor da marca** com o caminho (Relatórios › Equipe), o nome,
  a descrição, o **período em destaque** e os botões de favoritar, imprimir e Baixar; os cartões de
  número sobem sobre a faixa.
- Filtros como **etiquetas**: "+ Grupo", "+ Pessoa"; os escolhidos ficam cheios, com o ×.
- Clientes: "Plano dos clientes" com o **% do plano usado** de cada um (vermelho passou).
- Chamados: os tempos e a reabertura em **anéis**; o em aberto numa rosca por status.
- Clientes geral em **cartões por cliente** (Ver / PDF); Minhas horas com **um anel por dia** e a
  lista dos dias com horas faltando ao lado.

## R5 · Exploração

- Abas em **pílula**; os filtros numa **cápsula só** (período, filtros escolhidos, "+ Filtro",
  comparação e Baixar).
- **Cartões em mosaico**, com um grande em destaque (o número principal e o gráfico dele).
- **Painel de detalhe à direita**: clicar numa pessoa, num cliente, num dia ou num grupo mostra o que
  está por trás do número sem sair da tela, com ações ("Filtrar o relatório por Bruno", "PDF
  detalhado deste cliente", "Abrir no Kanban filtrado", "Abrir na Agenda").
- Gráficos novos: **extra × horas por pessoa** (dispersão) e **quando a hora extra acontece** (hora do
  dia × dia da semana).
- Histórico em **miniaturas de PDF**, e o painel mostra os filtros usados antes de gerar de novo.

## O que muda além do visual

O que os desenhos mostram e hoje não existe (para pesar o trabalho de cada uma):

| Recurso | Onde | O que precisa |
|---|---|---|
| Minigráfico da tendência nos cartões | R1 | Os números dos períodos anteriores (mais consultas por cartão) |
| Total de cada opção ao lado do filtro | R2 | Uma contagem por grupo, pessoa e cliente |
| Ordenar a tabela pela coluna | R2 | Na tela (JavaScript) ou pela URL |
| Marcar clientes e baixar só os marcados | R2 | O ZIP aceitar a lista de clientes |
| Semana hora a hora; hora extra por hora × dia | R2, R5 | O horário das tarefas (hoje há a conclusão e a duração; o início seria estimado) |
| Parágrafo "Em resumo" | R3 | Frases montadas a partir dos números, em português e inglês |
| Copiar link | R3 | Só a tela (o link já guarda os filtros) |
| Busca e favoritos de relatório | R4 | Guardar os favoritos por pessoa (banco) |
| Painel de detalhe ao clicar | R5 | Uma rota por tipo de item (pessoa, cliente, dia, grupo) |
| Busca no Histórico; filtros usados na prévia | R1, R2, R5 | A busca é nova; os filtros já ficam guardados na URL de cada entrada |

Observações:

- As variações não se excluem: dá para usar uma como base e trazer peças de outras (ex.: a R1 com o
  painel de detalhe da R5, ou a R4 com o parágrafo "Em resumo" da R3).
- A R3 combina com o PDF: o mesmo texto e os mesmos números da tela iriam para o papel.
- A R2 aperta a tela para caber o painel de filtros; com o menu aberto, ficaria apertada.
- A R4 resolve a barra de abas cheia (7 abas hoje, e cada aba nova a deixaria maior).
- A recomendação é a **R4 como estrutura**, com os cartões e os gráficos da **R1** (organiza as 7
  telas e explica cada uma sem mexer no que já funciona) e, num segundo passo, o **painel de
  detalhe da R5** em Produtividade, Clientes e Chamados. Para quem vive nos números, a **R2**.
