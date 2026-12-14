# Propostas de repaginação do Chat (2026-12-14)

Desenhos para escolher o novo visual da tela do chat (`/whatsapp` e a aba Interno, que usam o
mesmo layout). Cada imagem mostra o modo claro à esquerda e o escuro à direita. Os dados são de
exemplo.

Em comum às três:

- **Foto ou inicial colorida** (cor fixa pelo nome) no lugar do círculo claro igual para todos.
- **Etiquetas da conversa** à vista na linha da lista.
- **Cabeçalho da conversa com as ações à vista:** buscar na conversa, Criar chamado, abrir o painel
  e o menu; abaixo do nome, o telefone e o cliente ligado.
- **Hora dentro do balão, na mesma linha do texto** quando cabe (balões mais baixos).
- **Campo de escrever numa pílula só**, com emoji, GIF e anexar dentro, e o microfone/enviar redondo.
- **Aviso na conversa quando alguém abre um chamado a partir dela** (novo).

| Imagem | Proposta |
|---|---|
| [C1-refino.png](C1-refino.png) | Mesma estrutura de hoje, refinada: WhatsApp / Interno como abas com ícone, Todas / Não lidas num seletor, a conversa aberta marcada com uma barra na cor da marca. Mantém o fundo e a cor do balão escolhidos em Meu perfil |
| [C2-painel-fixo.png](C2-painel-fixo.png) | A C1 com o painel do contato **aberto ao lado** em telas largas: Criar chamado, o cliente, as etiquetas, os chamados (com o status) e a mídia. Hoje esse painel já existe, mas abre por cima |
| [C3-moderno.png](C3-moderno.png) | Visual mais limpo: título "Conversas", lista com a seleção arredondada, sem o fundo desenhado, balões sem a pontinha (o enviado na cor da marca, cheio), a foto do contato ao lado da mensagem recebida e o campo de escrever flutuando |

Observações:

- A C3 deixa de usar o fundo e a cor do balão de Meu perfil (seria preciso decidir o que fazer com
  essa opção).
- A recomendação é a C2: liga a conversa aos chamados, que é o que diferencia o chat do TicketFlow
  de um WhatsApp Web.

## Segunda rodada: rebranding com recursos novos (C4 a C9)

Seis propostas que mudam mais que o visual: cada uma traz recursos novos para o WhatsApp e o chat
interno. Cada imagem tem quatro telas: **WhatsApp em cima, Interno embaixo; claro à esquerda,
escuro à direita**. Os dados são de exemplo. O item do menu passa a se chamar **Chat** (hoje é
"WhatsApp", mas a tela tem as duas abas).

Em comum às seis (o que já valia para a C1 a C3, mais):

- **Cartão do chamado** na conversa quando alguém cita `#1004` (o título, o status e o cliente).
- **Ctrl K** na busca do topo, para ir direto a uma conversa.
- O enviar e o microfone redondos, o campo numa pílula só.

| Imagem | Proposta | Recursos novos |
|---|---|---|
| [C4-central.png](C4-central.png) | **Central de atendimento**: o chat como caixa de entrada do suporte | Filtros Abertas / Minhas / Sem responsável / Resolvidas; **responsável** pela conversa e o botão **Resolver**; tempo esperando resposta (com a meta de 1ª resposta); **nota interna** que o cliente não vê; aviso de quem mais está na conversa. No Interno: aba Menções, status da pessoa e **compartilhar uma conversa do WhatsApp** com um colega |
| [C5-contexto.png](C5-contexto.png) | **Contexto do cliente**: a C2 levada adiante | Painel fixo com abas (Resumo, Chamados, Mídia, Notas); o contrato do cliente com as horas usadas no mês; **linha do tempo** do contato. No Interno, o painel da pessoa: a agenda de agora, os chamados com ela e os arquivos trocados |
| [C6-copiloto.png](C6-copiloto.png) | **Copiloto**: a IA dentro do chat | **Resumo da conversa**, **sugestões de resposta**, **Melhorar** o texto antes de enviar, prioridade da lista lida pela IA. No Interno, o Hermes com visual próprio, respostas com cartões de chamado e **botões de ação** |
| [C7-equipe.png](C7-equipe.png) | **Equipe e atalhos**: para quem usa o teclado | Navegação por caixas, etiquetas e números (com o estado da conexão); **Ctrl K com ações** de uma tecla; mensagens em linha, sem balão. No Interno, **canais por grupo**, mensagens diretas e **conversas paralelas** (threads), "digitando…" |
| [C8-foco.png](C8-foco.png) | **Foco**: menos moldura, mais conversa | A lista vira um trilho de fotos; a conversa centralizada; **agendar envio**, **lembrete de retorno**, arquivar. No Interno, **status pessoal** (Em reunião até 11:00, Em campo, Não perturbe) e silenciar |
| [C9-sob-medida.png](C9-sob-medida.png) | **Sob medida**: cada pessoa ajusta o chat | Janela **Aparência do chat** com prévia ao vivo: densidade, tamanho do texto, cor do balão (com degradê), fundo, formato dos balões, Enter envia, assinatura e som; o áudio com a velocidade (1,5×). Amplia o que já existe em Meu perfil |

Observações:

- As propostas não se excluem: dá para escolher uma como base e trazer recursos das outras (ex.: a
  C5 com a nota interna e o responsável da C4).
- O que muda mais o funcionamento (e o banco): a C4 (responsável, estado e notas da conversa), a
  C7 (canais e threads no interno, hoje só conversa de duas pessoas) e o agendar envio da C8.
- A C6 depende do assistente ligado em Conexões externas; sem ele, os botões não aparecem.
- A recomendação é a **C5 com a nota interna e o responsável da C4**: liga a conversa ao cliente e
  aos chamados e resolve a dúvida de "quem está atendendo".

## Terceira rodada: rebranding só do visual (C10 a C15)

Seis linguagens visuais para a mesma tela. O foco é o desenho e o uso. Cada imagem tem quatro
telas: **WhatsApp em cima, Interno embaixo; claro à esquerda, escuro à direita**. Os dados são de
exemplo.

**A escolhida foi a C10** (implementada em 2026-12-14): as abas WhatsApp / Interno num seletor, as
linhas da lista arredondadas com o anel da não lida na foto, os balões arredondados sem a pontinha
(os seguidos encaixados) e o dia numa pílula. O campo de escrever continua o de antes (a barra
inteira no rodapé; o cartão flutuante foi testado e desfeito), e as fotos da lista, do tamanho de
antes. Continuam o fundo e a cor do balão de Meu perfil, e o cinza da instalação (o tom de pedra
dos desenhos dependeria da cor neutra das Configurações). Ficaram de fora, por serem recursos e não
visual: o "digitando…" e o ponto de online (não existem hoje), a linha "1 mensagem nova", a barra de
ações ao lado do balão (hoje é a seta do menu) e os títulos Fixadas / Recentes na lista.

Melhorias de uso em comum às seis (nos desenhos; nem todas existem hoje, ver acima):

- **Conversa não lida** com o nome em negrito, a hora na cor da marca e o número; a lida fica mais
  apagada. A **conversa aberta** fica marcada (fundo ou barra na cor da marca).
- **Fixadas e Recentes** separadas na lista (menos na C11 e na C14, que são densas).
- **Balões seguidos agrupados**: a ponta (e, onde há, a foto) só na última mensagem da sequência.
- **Linha "1 mensagem nova"** onde a pessoa parou de ler.
- **Ações ao passar o mouse** ao lado do balão (responder, reagir, criar chamado, mais), sem cobrir o texto.
- **"Carlos está digitando…"** e o ponto de online / ausente / fora na foto, no Interno.
- A conversa abre **no fim** (as mensagens mais novas logo acima do campo de escrever).

| Imagem | Proposta | O que muda no visual |
|---|---|---|
| [C10-calor.png](C10-calor.png) | **Calor** | Tons quentes de pedra no lugar do cinza, cantos bem arredondados, sombras suaves. A não lida ganha um anel laranja em volta da foto; abas num seletor; fundo pontilhado discreto; campo de escrever flutuando |
| [C11-grafite.png](C11-grafite.png) | **Grafite** | Sóbrio e denso, para quem atende muito: linhas finas, fotos quadradas, horários em fonte de números. O balão enviado é escuro (claro no modo escuro), o que separa "eu" de "o cliente" sem depender da cor. Campo de escrever em caixa, com os atalhos (`/`, Enter, Shift+Enter) à vista |
| [C12-flutuante.png](C12-flutuante.png) | **Painéis flutuantes** | Lista, conversa e ficha do contato em três cartões soltos sobre um fundo com um brilho da marca, com o menu recolhido. O balão enviado é laranja cheio; a ficha (cliente, chamados, mídia) fica aberta ao lado em vez de abrir por cima |
| [C13-leitura.png](C13-leitura.png) | **Leitura** | Para ler histórico longo: a conversa numa coluna centralizada de 720 px, texto de 15 px com mais entrelinha, fundo liso, foto e nome só na primeira mensagem de cada sequência; a lista mostra duas linhas da última mensagem; campo de escrever largo, como num editor |
| [C14-contraste.png](C14-contraste.png) | **Alto contraste** | Acessível: texto maior, bordas fortes, botões com o nome ao lado do ícone (Buscar, Painel, Emoji, Anexar, Enviar), o foco do teclado bem visível, a não lida marcada por ponto + negrito + número (nunca só a cor), "Lida" escrito no lugar dos tiques |
| [C15-marca.png](C15-marca.png) | **Marca forte** | O laranja do TicketFlow em destaque: cabeçalho da conversa numa faixa em degradê, balão enviado em degradê, abas em pílula laranja, fundo com textura da marca. A que menos lembra um WhatsApp Web |

Observações:

- A C12, a C13 e a C15 deixam de usar o fundo e a cor do balão escolhidos em Meu perfil (seria
  preciso decidir o que fazer com essa opção). A C10, a C11 e a C14 podem manter.
- A C11 inverte o balão enviado no modo escuro (claro sobre fundo escuro); vale ver se agrada no uso.
- Os contrastes seguem o docs/17: o laranja cheio com texto branco é o `primary` (`#C2410C`), nunca o
  `brand-500`; o degradê da C15 vai do `primary` ao `primary-hover`.
- A recomendação é a **C10 com as ações e a linha de não lidas de todas**: muda a cara da tela sem
  tirar a opção de Meu perfil e sem mexer na estrutura. Para quem atende o dia todo, a **C11**.
