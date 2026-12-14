# Propostas de repaginação do Kanban (2026-12-10)

Desenhos para escolher o novo visual da tela `/quadro`. **A escolhida foi a D1** (implementada em 2026-12-14). Cada imagem mostra o
modo claro à esquerda e o escuro à direita, já com o menu lateral novo (na cor da marca). Os dados
são de exemplo.

As colunas usam as cores dos status (as mesmas das etiquetas, `status_badge`): pendente azul,
aguardando cliente roxo, entregue verde-água, concluído verde e cancelado vermelho. Concluído e
Cancelado ficam apagados, como hoje. O cartão traz o que o real traz: título, novidade (o balão),
cliente · responsável (+N), há quanto tempo foi alterado e o tempo gasto.

| Imagem | Proposta |
|---|---|
| [D1-faixa.png](D1-faixa.png) | Faixa colorida no topo da coluna e o contador na cor do status; o cartão ganha o número do chamado e a foto da pessoa |
| [D2-borda.png](D2-borda.png) | Colunas sem fundo, separadas por linha tracejada, com uma bolinha no título; borda esquerda do cartão na cor do status |
| [D3-tingido.png](D3-tingido.png) | A coluna inteira no tom do status (pesada no escuro) |
| [D4-pilula.png](D4-pilula.png) | Título da coluna numa pílula colorida com o ícone do status; número do chamado num selo e o tempo gasto numa etiqueta |
| [D5-recolhidos.png](D5-recolhidos.png) | Colunas em andamento largas; Concluído e Cancelado recolhidos em tiras finas (muda o funcionamento: abrir a tira e soltar o cartão nela) |
| [D6-cartao-foto.png](D6-cartao-foto.png) | Colunas brancas com o ícone do status num círculo; cartão com a foto da pessoa grande à esquerda (a barrinha sob o título é só enfeite no desenho) |

Observações:

- O número do chamado no cartão (D1 e D4) não existe no cartão de hoje.
- A foto é a do perfil da pessoa, ou a inicial sem foto (macro `avatar()`).
- A recomendação foi a D1 (mais segura) ou a D4 (mais colorida); a D5 é a mais útil no dia a dia,
  mas dá mais trabalho.
