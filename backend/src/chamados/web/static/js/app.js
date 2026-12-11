// Comportamento comum das telas do servidor (ADR 0011): JavaScript puro, sem build.

// Menus em <details data-menu>: fecham ao clicar fora, ao escolher uma opção e com Esc.
document.addEventListener('click', (e) => {
  for (const menu of document.querySelectorAll('details[data-menu][open]')) {
    if (!menu.contains(e.target) || e.target.closest('[role^="menuitem"]')) menu.open = false
  }
})
document.addEventListener('keydown', (e) => {
  if (e.key !== 'Escape') return
  for (const menu of document.querySelectorAll('details[data-menu][open]')) {
    menu.open = false
    menu.querySelector('summary').focus()
  }
})

// Tema claro, escuro ou automático (docs/17 §17.4). A escolha fica no navegador; o tema.js a
// aplica antes da primeira pintura.
const CHAVE_TEMA = 'tf-tema'
const sistemaEscuro = matchMedia('(prefers-color-scheme: dark)')

function temaSalvo() {
  try {
    return localStorage.getItem(CHAVE_TEMA) || 'automatico'
  } catch {
    return 'automatico' // armazenamento indisponível (modo privado)
  }
}

function aplicarTema(tema) {
  const escuro = tema === 'escuro' || (tema === 'automatico' && sistemaEscuro.matches)
  document.documentElement.classList.toggle('dark', escuro)
  for (const opcao of document.querySelectorAll('[data-tema]')) {
    opcao.setAttribute('aria-checked', String(opcao.dataset.tema === tema))
  }
}

document.addEventListener('click', (e) => {
  const opcao = e.target.closest('[data-tema]')
  if (!opcao) return
  try {
    localStorage.setItem(CHAVE_TEMA, opcao.dataset.tema)
  } catch {
    // sem persistência: o tema vale só nesta página
  }
  aplicarTema(opcao.dataset.tema)
})
sistemaEscuro.addEventListener('change', () => aplicarTema(temaSalvo()))
aplicarTema(temaSalvo())

// Blocos retráteis (<details data-retratil>, Meu perfil): vêm fechados; o endereço com o id de um
// (#cores, #chat, depois de salvar) já o abre.
// Sem # no endereço, getElementById('') dá null (com `location.hash && …` viria '' e o
// `?.matches` quebraria o resto do arquivo).
const retratil = document.getElementById(location.hash.slice(1))
if (retratil?.matches('details[data-retratil]')) retratil.open = true

// Aparência do chat (Meu perfil): a cor do balão e o fundo escolhidos já aparecem nas prévias dos
// dois temas ([data-previa]) e no <html>, onde o servidor os põe depois de salvar (base.html). Sem
// salvar, recarregar desfaz.
document.addEventListener('change', (e) => {
  const chave = e.target.dataset.aparencia // balao ou fundoWhatsapp
  if (!chave) return
  for (const alvo of [document.documentElement, ...document.querySelectorAll('[data-previa]')]) {
    if (e.target.value) alvo.dataset[chave] = e.target.value
    else delete alvo.dataset[chave]
  }
})
// A cor personalizada: mexer no seletor marca a opção dela e troca a folha tf-balao pela da cor
// (o servidor ajusta o texto para ela, palette.bubble_tokens), no máximo a cada 150 ms.
let esperaCorBalao
document.addEventListener('input', (e) => {
  if (!e.target.matches('[data-cor-balao]')) return
  const opcao = e.target.closest('label').querySelector('[data-aparencia]')
  if (!opcao.checked) {
    opcao.checked = true
    opcao.dispatchEvent(new Event('change', { bubbles: true }))
  }
  clearTimeout(esperaCorBalao)
  esperaCorBalao = setTimeout(async () => {
    const resposta = await fetch(`/perfil/balao?cor=${encodeURIComponent(e.target.value)}`)
    if (resposta.ok) document.getElementById('tf-balao').textContent = await resposta.text()
  }, 150)
})

// Menu lateral recolhido (só os ícones): o botão do cabeçalho alterna; a escolha fica no navegador
// e o tema.js a aplica antes da primeira pintura.
const botaoMenu = document.querySelector('[data-recolhe-menu]')
if (botaoMenu) {
  const raiz = document.documentElement
  const marcar = () => botaoMenu.setAttribute('aria-expanded', String(raiz.dataset.menu !== 'recolhido'))
  marcar()
  botaoMenu.addEventListener('click', () => {
    if (raiz.dataset.menu === 'recolhido') delete raiz.dataset.menu
    else raiz.dataset.menu = 'recolhido'
    try {
      if (raiz.dataset.menu) localStorage.setItem('tf-menu', 'recolhido')
      else localStorage.removeItem('tf-menu')
    } catch (e) {}
    marcar()
  })
}

// A tela de entrar (depois do logoff ou da sessão expirada) apaga os rascunhos do chat
// (static/js/whatsapp.js): o próximo a entrar nesta aba não os vê.
if (document.querySelector('form[action="/login"]')) {
  try {
    for (const chave of Object.keys(sessionStorage)) {
      if (chave.startsWith('tf-rascunho:')) sessionStorage.removeItem(chave)
    }
  } catch {}
}

// Diálogos nativos (<dialog>): o botão com data-abre-dialogo="id" abre; data-fecha-dialogo e o
// clique fora (no fundo escurecido) fecham. Esc o navegador já trata.
document.addEventListener('click', (e) => {
  const abre = e.target.closest('[data-abre-dialogo]')
  if (abre) document.getElementById(abre.dataset.abreDialogo).showModal()
  const fecha = e.target.closest('[data-fecha-dialogo]')
  if (fecha) fecha.closest('dialog').close()
  // No fundo, o alvo do clique é o próprio <dialog>, mas fora do retângulo dele.
  if (e.target instanceof HTMLDialogElement) {
    const r = e.target.getBoundingClientRect()
    const fora = e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom
    if (fora) e.target.close()
  }
})

// Avisos (docs/13 §13.6): os de sucesso somem em 5 s, contados de novo depois que o mouse e o
// foco saem deles (dá tempo de ler); todos fecham pelo X.
document.addEventListener('click', (e) => {
  e.target.closest('[data-fecha-aviso]')?.closest('[data-aviso]').remove()
})
for (const aviso of document.querySelectorAll('[data-aviso="success"]')) {
  let espera
  let mouse = false
  let foco = false
  const contar = () => {
    clearTimeout(espera)
    if (!mouse && !foco) espera = setTimeout(() => aviso.remove(), 5000)
  }
  aviso.addEventListener('mouseenter', () => {
    mouse = true
    contar()
  })
  aviso.addEventListener('mouseleave', () => {
    mouse = false
    contar()
  })
  aviso.addEventListener('focusin', () => {
    foco = true
    contar()
  })
  aviso.addEventListener('focusout', (e) => {
    foco = aviso.contains(e.relatedTarget)
    contar()
  })
  contar()
}

// Um aviso criado aqui (o modelo do toasts(), em _ui.html): o texto, com o círculo girando
// enquanto `carregando`; o de erro, com a borda vermelha, fica até ser fechado.
function avisar(texto, { erro = false, carregando = false } = {}) {
  const modelo = document.querySelector('template[data-aviso-modelo]')
  const aviso = modelo.content.firstElementChild.cloneNode(true)
  aviso.setAttribute('role', erro ? 'alert' : 'status')
  aviso.classList.toggle('border-danger', erro)
  aviso.classList.toggle('border-border', !erro)
  aviso.querySelector('[data-aviso-carregando]').hidden = !carregando
  aviso.querySelector('[data-aviso-texto]').textContent = texto
  modelo.closest('[data-avisos]').append(aviso)
  return aviso
}

// O nome do arquivo no Content-Disposition: o com acentos (`filename*`) ou o simples.
function nomeDoArquivo(cabecalho) {
  const utf8 = /filename\*=UTF-8''([^;]+)/i.exec(cabecalho || '')
  if (utf8) return decodeURIComponent(utf8[1])
  return /filename="([^"]+)"/i.exec(cabecalho || '')?.[1] || ''
}

// Downloads demorados (`data-baixa`: os PDFs, o ZIP e os CSV dos relatórios levam segundos e o
// navegador não mostra nada até o arquivo chegar). O arquivo vem pelo fetch, com o aviso
// "Gerando o arquivo…" no canto até chegar; outro clique no mesmo endereço enquanto isso não
// pede de novo (cada PDF de um cliente entra no Histórico e na auditoria), e a falha (o erro do
// servidor, o prazo do nginx) vira um aviso de erro no lugar de um download quebrado. Com Ctrl,
// Shift ou o botão do meio, o link segue o caminho normal (o `download` dele).
const baixando = new Set()
document.addEventListener('click', async (e) => {
  const link = e.target.closest('a[data-baixa]')
  if (!link || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return
  e.preventDefault()
  const url = link.href
  if (baixando.has(url)) return
  baixando.add(url)
  link.closest('details[data-menu]')?.removeAttribute('open')
  const modelo = document.querySelector('template[data-aviso-modelo]').dataset
  const aviso = avisar(modelo.baixando, { carregando: true })
  try {
    const resposta = await fetch(url)
    // A sessão venceu: o servidor mandou para o login; o navegador vai até lá.
    if (resposta.redirected) {
      aviso.remove()
      location.assign(url)
      return
    }
    if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`)
    const arquivo = await resposta.blob()
    const salvar = document.createElement('a')
    salvar.href = URL.createObjectURL(arquivo)
    salvar.download = nomeDoArquivo(resposta.headers.get('Content-Disposition'))
    document.body.append(salvar)
    salvar.click()
    salvar.remove()
    setTimeout(() => URL.revokeObjectURL(salvar.href), 60000)
    aviso.remove()
    // Para a tela marcar o que já foi baixado (o "Baixado hoje" da Clientes geral).
    link.dispatchEvent(new CustomEvent('baixa:pronta', { bubbles: true }))
  } catch {
    aviso.remove()
    avisar(modelo.erroBaixar, { erro: true })
  } finally {
    baixando.delete(url)
  }
})

// Envio duplo (duplo clique em Registrar, Comentar…): enquanto a resposta não chega, o
// formulário não sai de novo e os botões de envio dele (também os de fora, com form="id") ficam
// esmaecidos. A trava solta sozinha em 5 s, para quem parou o envio (Esc, botão Parar) poder
// enviar de novo sem recarregar. O ouvinte fica na window: roda depois dos do document, então
// não prende o formulário que um deles segurou (o chamado.js espera os anexos subirem).
const destravar = new WeakMap()
function travar(form, travado) {
  clearTimeout(destravar.get(form))
  if (travado) destravar.set(form, setTimeout(() => travar(form, false), 5000))
  form.toggleAttribute('data-travado', travado)
  for (const botao of form.elements) {
    if (botao.type !== 'submit') continue
    if (travado) botao.setAttribute('aria-disabled', 'true')
    else botao.removeAttribute('aria-disabled')
  }
}
addEventListener('submit', (e) => {
  const form = e.target
  if (form.method !== 'post') return
  if ('travado' in form.dataset) e.preventDefault()
  else if (!e.defaultPrevented) travar(form, true)
})
// Ao voltar para a página (cache do navegador), o formulário pode ser enviado de novo.
addEventListener('pageshow', () => {
  for (const form of document.querySelectorAll('form[data-travado]')) travar(form, false)
})

// Formulários de filtro: aplicam ao escolher uma opção. Datas não: o Chrome dispara o change a
// cada parte digitada (vão com o botão Aplicar ou o Enter). As etiquetas aplicam no chamado.js,
// depois de entrar no formulário.
document.addEventListener('change', (e) => {
  const form = e.target.form
  if (!form?.matches('[data-envia-ao-mudar]') || e.target.type === 'date') return
  if (!e.target.matches('[data-chips-adiciona]')) form.requestSubmit()
})

// Cadastro de usuário: os campos que dependem do papel (a empresa do Cliente; os grupos dos
// outros). Os de outro papel ficam num <fieldset disabled>, que o navegador não valida nem envia.
document.addEventListener('change', (e) => {
  if (e.target.name !== 'role' || !e.target.form?.matches('[data-por-papel]')) return
  for (const el of e.target.form.querySelectorAll('[data-se-papel]')) {
    el.hidden = el.disabled = !el.dataset.sePapel.split(' ').includes(e.target.value)
  }
})

// Token de API: a linha Clientes aparece com o papel Administrador ou com um grupo que cadastra
// clientes (data-cadastra-clientes); escondida, as caixas ficam desligadas.
document.addEventListener('change', (e) => {
  const form = e.target.form
  if (!['role', 'team_ids'].includes(e.target.name) || !form?.querySelector('[data-se-clientes]')) return
  const ligada = form.elements.role.value === 'admin' || Boolean(form.querySelector('[data-cadastra-clientes]:checked'))
  for (const el of form.querySelectorAll('[data-se-clientes]')) el.hidden = el.disabled = !ligada
})

// Status em massa (lista de chamados): a janela do pé da tela aparece com a primeira seleção.
function atualizarSelecao() {
  const barra = document.getElementById('em-massa')
  if (!barra) return
  const caixas = [...document.querySelectorAll('[data-seleciona]')]
  const marcadas = caixas.filter((c) => c.checked).length
  barra.hidden = marcadas === 0
  const contagem = barra.querySelector('[data-contagem]')
  contagem.textContent = contagem.dataset.contagem.replace('{n}', marcadas)
  const todos = document.querySelector('[data-marca-todos]')
  if (todos) todos.checked = caixas.length > 0 && marcadas === caixas.length
  // Espaço no fim da página para a janela não cobrir as últimas linhas.
  document.querySelector('[data-em-massa-espaco]')?.classList.toggle('pb-28', marcadas > 0)
}
document.addEventListener('change', (e) => {
  if (e.target.matches('[data-marca-todos]')) {
    for (const caixa of document.querySelectorAll('[data-seleciona]')) caixa.checked = e.target.checked
  }
  if (e.target.matches('[data-marca-todos], [data-seleciona]')) atualizarSelecao()
})
document.addEventListener('click', (e) => {
  if (!e.target.closest('[data-limpa-selecao]')) return
  for (const caixa of document.querySelectorAll('[data-seleciona]')) caixa.checked = false
  atualizarSelecao()
})
// O navegador pode restaurar as caixas marcadas ao voltar para a página.
addEventListener('pageshow', atualizarSelecao)

// Linha ou cartão que abre um endereço (data-abre, a lista de chamados e o quadro): o clique em
// qualquer ponto dele, menos nos links e campos e na célula da caixa de seleção; nem ao soltar o
// mouse depois de selecionar um texto para copiar. Ctrl/⌘ ou o botão do meio abrem numa aba nova, como num link.
function abrirLinha(e) {
  const linha = e.target.closest('[data-abre]')
  if (!linha || e.target.closest('a, button, input, select, label, td:has([data-seleciona])')) return
  if (getSelection().toString()) return
  if (e.button === 1 || e.ctrlKey || e.metaKey) window.open(linha.dataset.abre, '_blank')
  else if (e.button === 0) location.href = linha.dataset.abre
}
document.addEventListener('click', abrirLinha)
document.addEventListener('auxclick', abrirLinha)
// No teclado, a linha ou o cartão recebe o foco (tabindex) e abre com o Enter.
document.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && e.target.matches('[data-abre]')) location.href = e.target.dataset.abre
})

// Permissões do token (admin/tokens): a linha "Todas as áreas" marca ou desmarca a coluna, e fica
// marcada quando a coluna toda está.
document.addEventListener('change', (e) => {
  const coluna = e.target.dataset.marcaColuna ?? e.target.dataset.coluna
  if (!coluna) return
  const tabela = e.target.closest('table')
  // As desligadas (a linha de outro papel, escondida) ficam de fora.
  const caixas = [...tabela.querySelectorAll(`[data-coluna="${coluna}"]`)].filter((c) => !c.disabled)
  if (e.target.dataset.marcaColuna) {
    for (const caixa of caixas) caixa.checked = e.target.checked
  } else {
    tabela.querySelector(`[data-marca-coluna="${coluna}"]`).checked = caixas.every((c) => c.checked)
  }
})

// Filtro de uma lista de caixas (data-filtra-lista="#id", os grupos do alcance no WhatsApp de um
// token): esconde os itens [data-filtravel] sem o texto digitado, sem diferença de acentos. O
// Enter no campo não envia o formulário.
const semAcentos = (texto) => texto.normalize('NFD').replace(/\p{Diacritic}/gu, '').toLowerCase()
document.addEventListener('input', (e) => {
  const campo = e.target.closest?.('[data-filtra-lista]')
  if (!campo) return
  const termo = semAcentos(campo.value.trim())
  for (const item of document.querySelectorAll(`${campo.dataset.filtraLista} [data-filtravel]`)) {
    item.hidden = termo !== '' && !semAcentos(item.textContent).includes(termo)
  }
})
document.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && e.target.matches?.('[data-filtra-lista]')) e.preventDefault()
})

// Painéis e janelas abertos pelo endereço (data-abre-ao-carregar): abrem quando a página ou o
// trecho trocado pelo HTMX chega; ao fechar, o endereço volta ao da lista (data-volta).
function abrirAoCarregar(raiz) {
  for (const janela of raiz.querySelectorAll('dialog[data-abre-ao-carregar]:not([open])')) {
    // Resposta de um POST (ex.: o link de acesso): o endereço passa a ser o da tela, para um
    // F5 não enviar de novo.
    if (janela.dataset.endereco) history.replaceState(null, '', janela.dataset.endereco)
    janela.showModal()
    if (janela.dataset.volta) {
      janela.addEventListener('close', () => history.replaceState(null, '', janela.dataset.volta))
    }
  }
}
htmx.onLoad(abrirAoCarregar)

// Copiar (o link de acesso para repassar quando não há e-mail configurado e o valor do token de
// API recém-criado).
document.addEventListener('click', async (e) => {
  const botao = e.target.closest('[data-copia]')
  if (!botao) return
  const campo = document.getElementById(botao.dataset.copia)
  try {
    await navigator.clipboard.writeText(campo.value)
  } catch {
    // Sem permissão (ou sem HTTPS): o texto fica selecionado para o Ctrl+C.
    campo.select()
    return
  }
  const texto = botao.textContent
  botao.textContent = botao.dataset.copiado
  setTimeout(() => (botao.textContent = texto), 2000)
})

// Calendário e listas de horários: os campos de data e hora continuam os nativos (digitar e o
// valor enviado não mudam), mas a janela que abre é a nossa, porque a do navegador não aceita
// CSS. Abre com o clique, Alt+↓ ou F4; o tempo gasto (data-sugestoes, os horários sugeridos)
// também com ↓. A janela é um popover (camada de cima, também sobre os <dialog>), centralizada
// sob o campo; Esc e o clique fora fecham. Na tela de toque fica a janela do sistema.
// O período (data-periodo, nos filtros da lista de chamados) é um botão com o calendário só nosso.
const usaJanelas = 'showPopover' in HTMLElement.prototype && matchMedia('(pointer: fine)').matches
const CAMPO_COM_JANELA = 'input[type=date], input[type=time], input[data-sugestoes], button[data-periodo]'
const HORARIOS = Array.from({ length: 48 }, (_, i) => `${String(i >> 1).padStart(2, '0')}:${i % 2 ? '30' : '00'}`)
let janelaAberta = null // { campo, janela }
let cliqueFecha = false

const idiomaDaPagina = document.documentElement.lang || 'pt-BR'
const textoMes = new Intl.DateTimeFormat(idiomaDaPagina, { month: 'long', year: 'numeric' })
const textoDia = new Intl.DateTimeFormat(idiomaDaPagina, { dateStyle: 'full' })
const textoSemana = new Intl.DateTimeFormat(idiomaDaPagina, { weekday: 'short' })

const isoDoDia = (d) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
function diaDoIso(iso) {
  const [ano, mes, dia] = iso.split('-').map(Number)
  return new Date(ano, mes - 1, dia)
}
// "Hoje" no fuso da empresa (data-fuso), como o campo de data e hora do chamado.
const hojeNoFuso = () =>
  new Intl.DateTimeFormat('en-CA', { timeZone: document.documentElement.dataset.fuso || undefined }).format(new Date())

function posicionarJanela() {
  if (!janelaAberta) return
  const c = janelaAberta.campo.getBoundingClientRect()
  const j = janelaAberta.janela.getBoundingClientRect()
  const esquerda = Math.max(8, Math.min(c.left + (c.width - j.width) / 2, innerWidth - j.width - 8))
  // Sem espaço embaixo, abre em cima do campo.
  const embaixo = c.bottom + 4 + j.height <= innerHeight - 8 || c.top - 4 - j.height < 8
  janelaAberta.janela.style.left = `${esquerda}px`
  janelaAberta.janela.style.top = `${embaixo ? c.bottom + 4 : c.top - 4 - j.height}px`
}

function abrirJanela(campo, janela) {
  janelaAberta?.janela.hidePopover()
  janela.popover = 'auto'
  janela.tabIndex = -1 // o clique num ponto sem botão deixa o foco na janela
  janela.addEventListener('beforetoggle', (e) => {
    // Fechada com o foco dentro (Esc, escolha): o foco volta ao campo.
    if (e.newState === 'closed' && janela.contains(document.activeElement)) campo.focus()
  })
  janela.addEventListener('toggle', (e) => {
    if (e.newState !== 'closed') return
    janela.remove()
    if (janelaAberta?.janela === janela) janelaAberta = null
  })
  // Ao lado do campo: dentro de um <dialog> aberto, o resto da página não recebe cliques.
  campo.after(janela)
  janela.showPopover()
  janelaAberta = { campo, janela }
  posicionarJanela()
}

function escolherValor(campo, valor) {
  campo.value = valor
  campo.dispatchEvent(new Event('input', { bubbles: true }))
  campo.dispatchEvent(new Event('change', { bubbles: true }))
  janelaAberta?.janela.hidePopover()
  campo.focus()
}

const seta = (d) =>
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" class="size-4" aria-hidden="true"><path d="${d}"/></svg>`

// Os dois campos escondidos do período: o começo e o fim.
const camposDoPeriodo = (botao) => botao.dataset.periodo.split(' ').map((nome) => botao.form.elements[nome])

/** Mostra o mês de `dia` e, com `focar`, põe o foco nesse dia. */
function desenharCalendario(janela, campo, dia, focar = false) {
  // No período, as duas pontas (ou só o começo, já clicado) e os dias entre elas.
  let [de, ate] = [campo.value, campo.value]
  if ('periodo' in campo.dataset) {
    const inicio = janela.dataset.inicio
    ;[de, ate] = inicio ? [inicio, inicio] : camposDoPeriodo(campo).map((c) => c.value)
  }
  const mes = new Date(dia.getFullYear(), dia.getMonth(), 1)
  const inicio = new Date(mes.getFullYear(), mes.getMonth(), 1 - mes.getDay())
  const diasNoMes = new Date(mes.getFullYear(), mes.getMonth() + 1, 0).getDate()
  const hoje = hojeNoFuso()
  const alvo = isoDoDia(dia)
  janela.dataset.mes = isoDoDia(mes)
  janela.querySelector('[data-titulo]').textContent = textoMes.format(mes)
  let linhas = ''
  for (let semana = 0; semana < Math.ceil((mes.getDay() + diasNoMes) / 7); semana++) {
    linhas += '<tr>'
    for (let i = 0; i < 7; i++) {
      const d = new Date(inicio.getFullYear(), inicio.getMonth(), inicio.getDate() + semana * 7 + i)
      const iso = isoDoDia(d)
      const escolhido = iso === de || iso === ate
      const fora = (campo.min && iso < campo.min) || (campo.max && iso > campo.max)
      const cor = escolhido
        ? 'bg-primary font-medium text-on-primary hover:bg-primary-hover'
        : de && ate && iso > de && iso < ate
          ? 'bg-primary-subtle hover:bg-surface-raised'
          : iso === hoje
          ? 'font-semibold text-primary hover:bg-surface-raised'
          : d.getMonth() !== mes.getMonth()
            ? 'text-muted hover:bg-surface-raised'
            : 'hover:bg-surface-raised'
      linhas += `<td role="gridcell" aria-selected="${escolhido}"><button type="button" data-dia="${iso}" tabindex="${iso === alvo ? 0 : -1}" aria-label="${textoDia.format(d)}"${iso === hoje ? ' aria-current="date"' : ''}${fora ? ' disabled' : ''} class="size-9 rounded-md tabular-nums disabled:cursor-not-allowed disabled:opacity-40 ${cor}">${d.getDate()}</button></td>`
    }
    linhas += '</tr>'
  }
  janela.querySelector('tbody').innerHTML = linhas
  if (focar) janela.querySelector(`[data-dia="${alvo}"]`)?.focus()
}

function abrirCalendario(campo, focar) {
  const janela = document.createElement('div')
  janela.className = 'fixed inset-auto m-0 rounded-lg border border-border bg-surface p-2 text-fg shadow-lg'
  const semana = Array.from({ length: 7 }, (_, i) => {
    const nome = textoSemana.format(new Date(2026, 0, 4 + i)).replace('.', '')
    return `<th scope="col" class="size-9 text-xs font-normal text-muted">${nome}</th>`
  })
  janela.innerHTML = `
    <div class="flex items-center justify-between gap-2 pb-1">
      <button type="button" data-muda-mes="-1" class="inline-flex size-8 items-center justify-center rounded-md text-muted hover:bg-surface-raised hover:text-fg">${seta('m15 18-6-6 6-6')}</button>
      <span data-titulo aria-live="polite" class="font-medium first-letter:uppercase"></span>
      <button type="button" data-muda-mes="1" class="inline-flex size-8 items-center justify-center rounded-md text-muted hover:bg-surface-raised hover:text-fg">${seta('m9 18 6-6-6-6')}</button>
    </div>
    <table role="grid" class="border-collapse"><thead><tr>${semana.join('')}</tr></thead><tbody></tbody></table>`
  const [anterior, proximo] = janela.querySelectorAll('[data-muda-mes]')
  anterior.setAttribute('aria-label', document.body.dataset.mesAnterior)
  proximo.setAttribute('aria-label', document.body.dataset.proximoMes)
  // Período: o rodapé com Limpar (sem filtro) e Hoje (só o dia de hoje); os textos vêm do botão.
  if ('periodo' in campo.dataset) {
    const rodape = document.createElement('div')
    rodape.className = 'flex justify-between gap-2 border-t border-border pt-2'
    for (const [acao, texto] of [['limpar', campo.dataset.limpar], ['hoje', campo.dataset.hoje]]) {
      const botao = document.createElement('button')
      botao.type = 'button'
      botao.dataset.periodoAcao = acao
      botao.textContent = texto
      // O Limpar em destaque; o Hoje em cinza.
      const cor = acao === 'limpar' ? 'text-primary' : 'text-muted hover:text-fg'
      botao.className = `rounded-md px-2 py-1 text-sm hover:bg-surface-raised ${cor}`
      rodape.append(botao)
    }
    janela.append(rodape)
  }

  janela.addEventListener('click', (e) => {
    const acao = e.target.closest('[data-periodo-acao]')?.dataset.periodoAcao
    if (acao === 'limpar') aplicarPeriodo(campo, janela, '', '')
    if (acao === 'hoje') aplicarPeriodo(campo, janela, hojeNoFuso(), hojeNoFuso())
    const muda = e.target.closest('[data-muda-mes]')
    if (muda) {
      const mes = diaDoIso(janela.dataset.mes)
      desenharCalendario(janela, campo, new Date(mes.getFullYear(), mes.getMonth() + Number(muda.dataset.mudaMes), 1))
    }
    const dia = e.target.closest('[data-dia]')
    if (dia && 'periodo' in campo.dataset) escolherPeriodo(campo, janela, dia.dataset.dia)
    else if (dia) escolherValor(campo, dia.dataset.dia)
  })
  // Setas: dia a dia e semana a semana; Page Up/Down: mês a mês.
  janela.addEventListener('keydown', (e) => {
    const atual = e.target.closest('[data-dia]')
    if (!atual) return
    const d = diaDoIso(atual.dataset.dia)
    const passo = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[e.key]
    let novo
    if (passo) novo = new Date(d.getFullYear(), d.getMonth(), d.getDate() + passo)
    else if (e.key === 'PageUp' || e.key === 'PageDown') {
      const mes = d.getMonth() + (e.key === 'PageUp' ? -1 : 1)
      novo = new Date(d.getFullYear(), mes, Math.min(d.getDate(), new Date(d.getFullYear(), mes + 1, 0).getDate()))
    } else return
    e.preventDefault()
    const iso = isoDoDia(novo)
    if ((campo.min && iso < campo.min) || (campo.max && iso > campo.max)) return
    desenharCalendario(janela, campo, novo, true)
  })

  abrirJanela(campo, janela)
  const valor = 'periodo' in campo.dataset ? camposDoPeriodo(campo).find((c) => c.value)?.value : campo.value
  desenharCalendario(janela, campo, diaDoIso(valor || hojeNoFuso()), focar)
  posicionarJanela()
}

// Período: o primeiro clique marca o começo; o segundo, o fim (antes do começo, os dois trocam), e
// o filtro aplica. Fechar o calendário no meio deixa o período como estava.
function escolherPeriodo(botao, janela, iso) {
  const inicio = janela.dataset.inicio
  if (!inicio) {
    janela.dataset.inicio = iso
    desenharCalendario(janela, botao, diaDoIso(iso), true)
    return
  }
  if (iso < inicio) aplicarPeriodo(botao, janela, iso, inicio)
  else aplicarPeriodo(botao, janela, inicio, iso)
}

function aplicarPeriodo(botao, janela, inicio, fim) {
  const [de, ate] = camposDoPeriodo(botao)
  de.value = inicio
  ate.value = fim
  janela.hidePopover()
  botao.form.requestSubmit()
}

function abrirLista(campo, valores, focar) {
  const lista = document.createElement('ul')
  lista.setAttribute('role', 'listbox')
  const rotulo = campo.labels?.[0]?.textContent.trim() || campo.getAttribute('aria-label')
  if (rotulo) lista.setAttribute('aria-label', rotulo)
  lista.className = 'fixed inset-auto m-0 max-h-72 overflow-y-auto rounded-lg border border-border bg-surface p-1 text-fg shadow-lg'
  lista.style.minWidth = `${campo.offsetWidth}px`
  for (const valor of valores) {
    const item = document.createElement('li')
    item.setAttribute('role', 'option')
    item.setAttribute('aria-selected', String(valor === campo.value))
    item.tabIndex = -1
    item.dataset.valor = item.textContent = valor
    item.className =
      'flex cursor-default rounded px-2 py-1.5 tabular-nums select-none hover:bg-surface-raised focus:bg-surface-raised focus:outline-none aria-selected:font-medium aria-selected:text-primary'
    lista.append(item)
  }
  lista.addEventListener('click', (e) => {
    const item = e.target.closest('[role=option]')
    if (item) escolherValor(campo, item.dataset.valor)
  })
  lista.addEventListener('keydown', (e) => {
    const item = e.target.closest('[role=option]')
    if (!item) return
    const destino = {
      ArrowDown: item.nextElementSibling,
      ArrowUp: item.previousElementSibling,
      Home: lista.firstElementChild,
      End: lista.lastElementChild,
    }[e.key]
    if (destino !== undefined) {
      e.preventDefault()
      destino?.focus()
    } else if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault()
      escolherValor(campo, item.dataset.valor)
    }
  })

  abrirJanela(campo, lista)
  // A lista começa no horário do campo (ou no seguinte).
  const atual = [...lista.children].find((i) => i.dataset.valor >= campo.value) ?? lista.lastElementChild
  if (!atual) return
  lista.scrollTop = atual.offsetTop - (lista.clientHeight - atual.offsetHeight) / 2
  if (focar) atual.focus()
}

function abrirJanelaDoCampo(campo, focar) {
  if (campo.type === 'date' || 'periodo' in campo.dataset) abrirCalendario(campo, focar)
  else if (campo.type === 'time') abrirLista(campo, HORARIOS, focar)
  else abrirLista(campo, [...document.getElementById(campo.dataset.sugestoes).options].map((o) => o.value), focar)
}

if (usaJanelas) {
  // O <datalist> do navegador sai; os horários dele vão para a nossa lista.
  htmx.onLoad((raiz) => {
    for (const campo of raiz.querySelectorAll('input[data-sugestoes][list]')) {
      campo.dataset.sugestoes = campo.getAttribute('list')
      campo.removeAttribute('list')
    }
  })
  // Clique no campo com a janela aberta: o clique fora já a fechou, e ela não abre de novo.
  document.addEventListener('pointerdown', (e) => (cliqueFecha = e.target === janelaAberta?.campo), true)
  document.addEventListener('click', (e) => {
    const campo = e.target.closest?.(CAMPO_COM_JANELA)
    if (!campo || campo.disabled || campo.readOnly) return
    e.preventDefault() // o Firefox abre a janela dele ao clicar no campo
    if (cliqueFecha) cliqueFecha = false
    else abrirJanelaDoCampo(campo, false)
  })
  document.addEventListener('keydown', (e) => {
    const campo = e.target.closest?.(CAMPO_COM_JANELA)
    if (!campo || campo.readOnly) return
    const abre = e.key === 'ArrowDown' && (e.altKey || 'sugestoes' in campo.dataset)
    if (!abre && e.key !== 'F4') return
    e.preventDefault()
    abrirJanelaDoCampo(campo, true)
  })
  // Digitar no campo: o calendário vai para o mês digitado; a lista de horários fecha.
  document.addEventListener('input', (e) => {
    if (!e.isTrusted || e.target !== janelaAberta?.campo) return
    if (e.target.type !== 'date') janelaAberta.janela.hidePopover()
    else if (e.target.value) desenharCalendario(janelaAberta.janela, e.target, diaDoIso(e.target.value))
  })
  // Tab para fora fecha. Depois do evento: ao trocar o mês, o botão focado é refeito.
  document.addEventListener('focusout', () =>
    setTimeout(() => {
      if (!janelaAberta || !document.hasFocus()) return
      const ativo = document.activeElement
      if (ativo !== janelaAberta.campo && !janelaAberta.janela.contains(ativo)) janelaAberta.janela.hidePopover()
    }),
  )
  addEventListener('resize', posicionarJanela)
  addEventListener('scroll', posicionarJanela, true)
}

// Avisos do menu (os trechos #aviso-agenda, #aviso-chat e #aviso-auditoria: as conversas não lidas
// do WhatsApp e do chat interno e os bloqueios de acesso, perguntados a cada minuto): havendo
// algum, o ícone da aba ganha a bolinha vermelha, como nos aplicativos de mensagem (o título fica
// como está, sem o número).
const avisosDaAba = {}
document.addEventListener('htmx:load', (e) => {
  const aviso = e.detail.elt
  if (!['aviso-agenda', 'aviso-chat', 'aviso-auditoria'].includes(aviso.id) || !('avisos' in aviso.dataset)) return
  avisosDaAba[aviso.id] = Number(aviso.dataset.avisos)
  marcarFavicon(Object.values(avisosDaAba).some((avisos) => avisos > 0))
})

// A bolinha vermelha no canto de cima do ícone, desenhada num canvas por cima do favicon de
// sempre; sem avisos, volta o de sempre. A imagem carrega uma vez, na primeira bolinha (os avisos
// podem acabar enquanto ela carrega: aí não desenha).
const favicon = document.querySelector('link[rel="icon"]')
const faviconDeSempre = favicon && { href: favicon.href, type: favicon.type }
let faviconImagem = null
let faviconComAviso = false

function marcarFavicon (comAviso) {
  if (!favicon || comAviso === faviconComAviso) return
  faviconComAviso = comAviso
  if (!comAviso) {
    Object.assign(favicon, faviconDeSempre)
    return
  }
  if (!faviconImagem) {
    faviconImagem = new Image()
    faviconImagem.addEventListener('load', desenharFavicon)
    faviconImagem.src = faviconDeSempre.href
  } else if (faviconImagem.complete) {
    desenharFavicon()
  }
}

function desenharFavicon () {
  if (!faviconComAviso) return
  const lado = 64
  const tela = document.createElement('canvas')
  tela.width = tela.height = lado
  const g = tela.getContext('2d')
  g.drawImage(faviconImagem, 0, 0, lado, lado)
  // A borda branca destaca a bolinha do fundo do ícone.
  g.beginPath()
  g.arc(48, 16, 14, 0, 2 * Math.PI)
  g.fillStyle = '#dc2626'
  g.fill()
  g.lineWidth = 4
  g.strokeStyle = '#fff'
  g.stroke()
  favicon.type = 'image/png'
  favicon.href = tela.toDataURL('image/png')
}

// Cronômetros das tarefas (tickets/timers.py): o servidor manda os segundos contados até montar
// a página (data-cronometro), e daqui em diante o navegador soma a diferença do relógio dele
// (Date.now: continua certo depois de o computador dormir), sem perguntar de novo. Iniciar, parar ou descartar avisa o topo (evento
// `cronometro`, tickets/_cronometros.html).
function formatarCronometro(segundos) {
  const h = Math.floor(segundos / 3600)
  const m = String(Math.floor((segundos % 3600) / 60)).padStart(2, '0')
  const s = String(segundos % 60).padStart(2, '0')
  return `${h}:${m}:${s}`
}
setInterval(() => {
  const agora = Date.now()
  for (const el of document.querySelectorAll('[data-cronometro]')) {
    el.cronometroDesde ??= agora
    const segundos = Number(el.dataset.cronometro) + Math.floor((agora - el.cronometroDesde) / 1000)
    el.textContent = formatarCronometro(segundos)
  }
}, 1000)
document.addEventListener('htmx:afterRequest', (e) => {
  if (e.detail.successful && /\/cronometro\/[a-z]+$/.test(e.detail.pathInfo.requestPath)) {
    htmx.trigger(document.body, 'cronometro')
  }
})
