# Propostas de repaginação do painel do contato e do grupo (2026-12-15)

Desenhos para escolher o novo visual do painel lateral que abre ao clicar no nome da conversa do
WhatsApp (`whatsapp/_painel.html`). Cada imagem tem quatro telas: **contato em cima, grupo
embaixo; claro à esquerda, escuro à direita**. O resto da tela é o de hoje (visual C10). Os dados
são de exemplo.

Em comum às cinco:

- **Painel mais estreito**: 384 px no lugar de 512 (`w-96` no lugar de `w-128`), para a conversa
  não ficar apertada com a lista e o painel abertos.
- **O nome do dado em cima e o valor embaixo**, no lugar de "Cliente: ACME" na mesma linha.
- **Lápis só ao passar o mouse** (ou com o foco do teclado) nos dados que se editam; hoje ele fica
  sempre à vista em cada linha.
- **Ações à vista no topo**: Criar chamado, Buscar na conversa, Fixar / Desafixar e Não lida (no
  grupo, o link de convite). Hoje Criar chamado fica no meio e Fixar / Não lida, no fim.
- **Copiar o telefone** com um clique, ao lado do número.
- **Etiquetas em pílulas com o "+"** para pôr outra, sem abrir o lápis.
- **Status do chamado em pílula** e a linha inteira do chamado clicável.
- **Participantes com a foto e o selo Admin**; ao passar o mouse, abrir a conversa com a pessoa e
  o menu (promover, tirar de admin, remover).
- **Sair do grupo e Bloquear** separados no pé, em vermelho.

**A escolhida foi a P5** (implementada em 2026-12-15). O "Criar chamado" ficou com o nome de
antes, "Abrir chamado"; o botão de copiar o telefone, Sair do grupo e Bloquear e o + das etiquetas
vieram junto. A inicial sem foto continua no tom claro da marca. A largura voltou aos 512 px de
antes (`w-128`): com 384 ficava apertado.

| Imagem | Proposta |
|---|---|
| [P1-cartoes.png](P1-cartoes.png) | **Cartões**: a ordem de hoje, cada bloco num cartão arredondado sobre o fundo quente da C10. Foto grande no centro, as quatro ações em botões quadrados com o nome embaixo, os chamados com o número e o "Ver os 12 chamados da ACME" no pé do cartão. No grupo, a câmera na foto troca a foto |
| [P2-abas.png](P2-abas.png) | **Abas**: topo compacto (foto, nome, telefone, o cliente e as etiquetas) e as abas Resumo · Chamados · Mídia (· Participantes, no grupo), com o número em cada uma. Quase sem rolagem: cada assunto na sua aba. O grupo abre direto em Participantes |
| [P3-atendimento.png](P3-atendimento.png) | **Atendimento primeiro**: o cliente num cartão no topo, com os números (em andamento, aguardando cliente, no total) e o botão "Criar chamado para Maria"; depois os chamados, "Esta conversa" (etiquetas, Fixada como chave liga/desliga, não lida, mídia) e, por último, "Sobre o contato" recolhível. Sem cliente, o cartão vira o convite "Escolher o cliente" |
| [P4-secoes.png](P4-secoes.png) | **Seções recolhíveis**: topo compacto com as ações em ícones e cada assunto numa linha que abre e fecha, com o resumo à direita quando fechada ("36 itens", "2 em andamento"). O painel lembra quais a pessoa deixou abertas. A mais densa |
| [P5-capa.png](P5-capa.png) | **Capa**: uma faixa na cor da foto (com o pontilhado da C10) e a foto sobre ela, as ações em pílulas, três números (mensagens, chamados abertos, fotos e arquivos) e as seções com o título pequeno em maiúsculas, como a lista do chat. A mais "com cara de perfil" |

Observações:

- O que é novo (não só visual): o total da mídia ("36"), os números do cliente da P3 e da P5
  (contar os chamados) e lembrar as seções abertas da P4. O resto usa o que o painel já tem.
- A P2 e a P4 escondem parte do conteúdo atrás de um clique (a aba, a seção); a P1, a P3 e a P5
  continuam com tudo numa coluna só, que rola.
- Nos desenhos, a inicial sem foto aparece colorida, como nas propostas do chat; hoje ela é no tom
  claro da marca (`chat_avatar`) e continuaria assim. Por isso a capa da P5 seria na cor da marca,
  não na cor da foto.
- A recomendação é a **P3**: põe o cliente e os chamados (o que diferencia o chat do TicketFlow)
  no topo e deixa os dados do WhatsApp, que se consultam menos, no fim. Para mudar menos, a **P1**.
