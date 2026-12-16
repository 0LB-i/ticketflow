// Chat do WhatsApp (web/templates/whatsapp/index.html): Enter envia (Shift+Enter quebra a linha; o
// texto aparece na conversa na hora, sem esperar o servidor), o campo cresce com o texto, os arquivos escolhidos (pelo clipe, arrastados sobre as mensagens ou
// colados no campo) aparecem acima do campo em miniatura (com o X para tirar), o microfone grava
// um áudio, o envio mostra o progresso, a conversa abre no fim e continua no fim quando chega
// mensagem (se a pessoa estava lá embaixo), subindo até o topo carrega as anteriores, a lista de
// conversas não volta ao topo ao se atualizar e as fixadas trocam de lugar arrastando, e o X fecha
// o painel lateral. Nas duas abas (WhatsApp e Interno), o menu de cada mensagem responde (a mensagem aparece acima do campo), copia o texto e encaminha
// (abre a janela), o botão da carinha põe emojis no campo e o clipe abre o menu Anexar (arquivo,
// contato, a localização atual e as mensagens rápidas) e o // no campo mostra as mensagens rápidas.

const PERTO_DO_FIM = 80 // px

// As atualizações automáticas marcadas com data-so-visivel (a lista e a conversa aberta) não rodam
// com a aba escondida: a conversa aberta seria marcada como lida para todos que atendem o número,
// sem ninguém olhando. Ao voltar à aba, as duas se atualizam (abaixo). Não pelo filtro [...]
// do hx-trigger: o htmx o monta com Function(), que o CSP da produção bloqueia (sem 'unsafe-eval'),
// e o filtro some sem aviso.
document.addEventListener('htmx:confirm', (evento) => {
  if (document.hidden && evento.target.hasAttribute('data-so-visivel')) evento.preventDefault()
})

// Os avisos do servidor (SSE, o data-avisos do #whatsapp; modules/whatsapp/push.py), no lugar de
// perguntar a cada 3 e 5 s: a lista se atualiza quando muda algo nos números da pessoa ou nas não
// lidas do chat interno, e a conversa aberta quando é ela que muda ("*": todas). Os que chegam
// em AVISOS_JUNTA, contados do primeiro (avisos seguidos, como os da sincronização do histórico,
// não adiam a atualização), viram uma só. A lista, que leva até ~1 s para se redesenhar com
// centenas de conversas, se atualiza no máximo a cada LISTA_INTERVALO (ultimaLista: o último
// pedido dela, venha de onde vier): o aviso que chega antes fica para o fim do intervalo, sem se
// perder. As mensagens da conversa aberta, na hora. Ao conectar (também entre a página montada e
// a conexão pode ter mudado algo), ao reconectar (o servidor fecha a cada 5 min, ou a conexão
// caiu) e ao voltar à aba, as duas se atualizam: o que mudou nesse meio tempo. Na tela do chat
// interno (data-avisos-interno), o aviso dele atualiza também a conversa aberta (204 se não foi
// ela que mudou).
const AVISOS_JUNTA = 150 // ms
const LISTA_INTERVALO = 2000 // ms
const agendadas = { lista: null, mensagens: null }
let ultimaLista = -Infinity

function atualizarTela (lista, mensagens) {
  if (mensagens && !agendadas.mensagens) {
    agendadas.mensagens = setTimeout(() => {
      agendadas.mensagens = null
      htmx.trigger(document.body, 'whatsapp-mensagens')
    }, AVISOS_JUNTA)
  }
  if (lista && !agendadas.lista) {
    const espera = Math.max(AVISOS_JUNTA, ultimaLista + LISTA_INTERVALO - performance.now())
    agendadas.lista = setTimeout(() => {
      agendadas.lista = null
      htmx.trigger(document.body, 'whatsapp-lista')
    }, espera)
  }
}

// O navegador reconecta sozinho quando a conexão cai, mas desiste depois de uma resposta que não
// é 200 (o 502 do nginx durante um reinício, o 303 da sessão expirada): aí abre outra, esperando
// RECONEXAO_INICIAL, o dobro a cada falha seguida, até RECONEXAO_MAXIMA. Depois de
// RECONEXAO_TENTATIVAS falhas seguidas (~4 min: não é um reinício, a sessão expirou), para: a
// próxima ação da pessoa já leva ao login, e a reserva de 60 s continua.
const RECONEXAO_INICIAL = 2000 // ms
const RECONEXAO_MAXIMA = 60000 // ms
const RECONEXAO_TENTATIVAS = 8
let reconexao = RECONEXAO_INICIAL
let falhas = 0

function ouvirAvisos () {
  const endereco = document.getElementById('whatsapp')?.dataset.avisos
  if (!endereco || !window.EventSource) return
  const avisos = new EventSource(endereco)
  avisos.addEventListener('open', () => {
    reconexao = RECONEXAO_INICIAL
    falhas = 0
    preCargas.clear()
    atualizarTela(true, true)
  })
  avisos.addEventListener('error', () => {
    if (avisos.readyState !== EventSource.CLOSED || ++falhas > RECONEXAO_TENTATIVAS) return
    setTimeout(ouvirAvisos, reconexao)
    reconexao = Math.min(reconexao * 2, RECONEXAO_MAXIMA)
  })
  avisos.addEventListener('whatsapp', (e) => {
    const aberta = document.getElementById('conversa')?.dataset.conversa
    const conversas = e.data.split(',')
    descartarPreCargas(conversas)
    atualizarTela(true, conversas.includes('*') || conversas.includes(aberta))
  })
  avisos.addEventListener('interno', () => {
    atualizarTela(true, 'avisosInterno' in (document.getElementById('whatsapp')?.dataset || {}))
  })
}
document.addEventListener('DOMContentLoaded', ouvirAvisos)
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && document.getElementById('whatsapp')?.dataset.avisos) atualizarTela(true, true)
})

function rolarAteOFim () {
  const mensagens = document.getElementById('mensagens')
  if (mensagens) mensagens.scrollTop = mensagens.scrollHeight
}

// O botão de ir para o fim (#ir-ao-fim): aparece longe do fim, com quantas mensagens recebidas
// chegaram depois da última que estava na tela quando a pessoa esteve no fim (pela posição, não
// pelo id: o histórico que chega depois entra no meio e não é novo). Some com o menu de uma
// mensagem aberto (o menu fica por cima do botão, e a seta dele, por baixo).
const fim = { ultima: null, noFim: true, indo: false }

function baloes (mensagens) {
  return Array.from(mensagens.querySelectorAll(':scope > [id^="m-"]'))
}

function noFimDaConversa (mensagens) {
  return mensagens.scrollHeight - mensagens.scrollTop - mensagens.clientHeight < PERTO_DO_FIM
}

function atualizarBotaoDoFim () {
  const mensagens = document.getElementById('mensagens')
  const botao = document.getElementById('ir-ao-fim')
  if (!mensagens || !botao) return
  fim.noFim = noFimDaConversa(mensagens)
  const todos = baloes(mensagens)
  if (fim.noFim) {
    fim.ultima = todos.at(-1)?.id ?? null
    fim.indo = false
    botao.hidden = true
    return
  }
  const depois = todos.slice(todos.findIndex((balao) => balao.id === fim.ultima) + 1)
  const novas = depois.filter((balao) => balao.classList.contains('self-start')).length
  const contador = botao.querySelector('[data-novas]')
  contador.textContent = novas
  contador.hidden = !novas
  const rotulo = novas === 1 ? botao.dataset.rotuloNova : novas ? botao.dataset.rotuloNovas : botao.dataset.rotulo
  botao.setAttribute('aria-label', rotulo.replace('{n}', novas))
  botao.hidden = Boolean(mensagens.querySelector('details[data-menu][open]'))
}

// Quem está no fim continua no fim quando as fotos carregam (empurram a conversa); quem subiu,
// não é puxado de volta quando uma foto antiga carrega ao passar por ela.
function seguirOFim () {
  if (fim.noFim) rolarAteOFim()
}

function seguirAsFotos (mensagens) {
  mensagens?.querySelectorAll('img, video').forEach((midia) => {
    midia.addEventListener('load', seguirOFim, { once: true })
    midia.addEventListener('loadedmetadata', seguirOFim, { once: true })
  })
}

// O campo de escrever que cresce (a resposta, os arquivos escolhidos, o texto longo) encolhe as
// mensagens sem rolar: quem estava no fim continua nele; quem não, vê o botão.
const tamanhoDasMensagens = new ResizeObserver(() => {
  if (fim.noFim) rolarAteOFim()
  atualizarBotaoDoFim()
})

function observarMensagens () {
  tamanhoDasMensagens.disconnect()
  const mensagens = document.getElementById('mensagens')
  if (mensagens) tamanhoDasMensagens.observe(mensagens)
}

// O scroll não sobe: na captura, para valer também no #mensagens novo depois de cada troca.
let botaoAgendado = false
document.addEventListener('scroll', (e) => {
  if (e.target.id !== 'mensagens' || botaoAgendado) return
  botaoAgendado = true
  requestAnimationFrame(() => {
    botaoAgendado = false
    atualizarBotaoDoFim()
    carregarAnteriores()
  })
}, true)

// As mensagens anteriores (o [data-anteriores], no topo do #mensagens quando há mais antigas):
// perto do topo, pede mais; a resposta traz o #mensagens inteiro desde elas, e a tela fica onde
// estava (htmx:afterSwap, abaixo). A conversa abre só com as últimas (service.FIRST); as outras
// vêm só pela rolagem (pedi-las logo ao abrir desenhava a conversa duas vezes: a travada da
// troca). Depois, cada pedido que troca o #mensagens (a atualização, enviar, apagar, editar) leva
// a mais antiga da tela (o data-desde, no cabeçalho HX-Desde) e as anteriores continuam lá.
const PERTO_DO_TOPO = 300 // px

function carregarAnteriores () {
  const mensagens = document.getElementById('mensagens')
  const anteriores = mensagens?.querySelector(':scope > [data-anteriores]')
  if (!anteriores || anteriores.classList.contains('htmx-request')) return
  if (mensagens.scrollTop > PERTO_DO_TOPO) return
  htmx.trigger(anteriores, 'carregar')
}

document.addEventListener('htmx:configRequest', (e) => {
  const desde = e.detail.target?.id === 'mensagens' && e.detail.target.dataset.desde
  if (desde) e.detail.headers['HX-Desde'] = desde
})

// O menu de uma mensagem abre alinhado à direita da seta; num balão curto à esquerda ele passaria
// da borda da conversa e ficaria cortado: aí abre alinhado à esquerda. Abre para baixo; nas últimas
// mensagens ele passaria do fim da conversa: aí abre para cima (se lá houver mais espaço).
function encaixarMenu (details) {
  const menu = details.querySelector(':scope > [role="menu"]')
  if (!menu) return
  menu.classList.replace('left-0', 'right-0')
  menu.classList.replace('bottom-full', 'top-full')
  menu.classList.replace('mb-1', 'mt-1')
  const caixa = document.getElementById('mensagens').getBoundingClientRect()
  const r = menu.getBoundingClientRect()
  if (r.left < caixa.left) menu.classList.replace('right-0', 'left-0')
  const seta = details.getBoundingClientRect()
  if (r.bottom > caixa.bottom && seta.top - caixa.top > caixa.bottom - seta.bottom) {
    menu.classList.replace('top-full', 'bottom-full')
    menu.classList.replace('mt-1', 'mb-1')
  }
}

// Abrir ou fechar o menu de uma mensagem esconde ou mostra o botão (o toggle não sobe).
// Fechar o menu de uma conversa: a atualização da lista que ele segurou.
document.addEventListener('toggle', (e) => {
  if (e.target.matches?.('#mensagens details[data-menu]')) {
    if (e.target.open) encaixarMenu(e.target)
    atualizarBotaoDoFim()
  }
  if (listaAdiada && !e.target.open && e.target.matches?.('#conversas details[data-menu]')) atualizarTela(true, false)
}, true)

// A descida suave acabou (ou a pessoa a interrompeu rolando): não está mais indo ao fim.
document.addEventListener('scrollend', (e) => {
  if (e.target.id === 'mensagens') fim.indo = false
}, true)

// O clique desce suave até o fim (a troca do #mensagens no meio do caminho continua indo, pelo
// fim.indo) e o foco vai para o campo de escrever, já que o botão some.
document.addEventListener('click', (e) => {
  if (!e.target.closest?.('[data-ir-ao-fim]')) return
  const mensagens = document.getElementById('mensagens')
  if (!mensagens) return
  fim.indo = true
  mensagens.scrollTo({ top: mensagens.scrollHeight, behavior: 'smooth' })
  document.querySelector('[data-envia-com-enter]')?.focus({ preventScroll: true })
})

function ajustarAltura (campo) {
  campo.style.height = 'auto'
  campo.style.height = `${campo.scrollHeight}px`
}

function tamanho (bytes) {
  const unidades = ['B', 'KB', 'MB', 'GB']
  let valor = bytes
  let i = 0
  while (valor >= 1024 && i < unidades.length - 1) {
    valor /= 1024
    i++
  }
  return `${valor.toLocaleString(document.documentElement.lang, { maximumFractionDigits: i ? 1 : 0 })} ${unidades[i]}`
}

// Os arquivos escolhidos, como no WhatsApp: a foto e o vídeo em miniatura, o resto com o ícone e a
// extensão; embaixo o nome e o tamanho, e o X para tirar. As miniaturas usam o próprio arquivo
// (URL.createObjectURL), liberado quando a lista se refaz.
let miniaturas = []

function previa (arquivo) {
  const caixa = document.createElement('div')
  caixa.className = 'flex h-24 w-full items-center justify-center overflow-hidden rounded bg-bg text-muted'
  if (/^(image|video)\//.test(arquivo.type)) {
    const url = URL.createObjectURL(arquivo)
    miniaturas.push(url)
    const midia = document.createElement(arquivo.type.startsWith('image/') ? 'img' : 'video')
    midia.src = url
    midia.className = 'size-full object-cover'
    if (midia.tagName === 'VIDEO') {
      midia.muted = true
      midia.preload = 'metadata'
    } else {
      midia.alt = ''
    }
    caixa.append(midia)
    return caixa
  }
  caixa.classList.add('flex-col', 'gap-1')
  caixa.append(document.getElementById('icone-arquivo').content.cloneNode(true))
  const extensao = arquivo.name.includes('.') ? arquivo.name.split('.').pop() : ''
  if (extensao) {
    const rotulo = document.createElement('span')
    rotulo.className = 'max-w-full truncate px-1 text-xs font-semibold uppercase'
    rotulo.textContent = extensao
    caixa.append(rotulo)
  }
  return caixa
}

function mostrarAnexos (entrada) {
  const lista = document.getElementById('anexos')
  if (!lista) return
  miniaturas.forEach((url) => URL.revokeObjectURL(url))
  miniaturas = []
  lista.replaceChildren()
  const arquivos = Array.from(entrada.files)
  arquivos.forEach((arquivo, indice) => {
    const item = document.createElement('li')
    item.className = 'relative flex w-28 flex-col gap-1 rounded-md bg-surface-raised p-1 text-xs'
    item.title = arquivo.name
    const nome = document.createElement('span')
    nome.className = 'truncate px-0.5 font-medium'
    nome.textContent = arquivo.name
    const peso = document.createElement('span')
    peso.className = 'px-0.5 text-muted'
    peso.textContent = tamanho(arquivo.size)
    const tirar = document.createElement('button')
    tirar.type = 'button'
    tirar.className = 'absolute -top-2 -right-2 inline-flex size-6 items-center justify-center rounded-full border border-border bg-surface text-sm text-muted shadow-sm hover:text-fg'
    tirar.textContent = '×'
    tirar.setAttribute('aria-label', `${entrada.dataset.tirar || 'Remover'} ${arquivo.name}`)
    tirar.addEventListener('click', () => {
      const restantes = new DataTransfer()
      Array.from(entrada.files).forEach((f, i) => { if (i !== indice) restantes.items.add(f) })
      entrada.files = restantes.files
      mostrarAnexos(entrada)
    })
    item.append(previa(arquivo), nome, peso, tirar)
    lista.append(item)
  })
  lista.hidden = arquivos.length === 0
}

// Trocar de conversa pela lista troca só o #conversa (a lista fica): a aberta passa a ser a marcada
// aqui. data-conversa: a conversa (WhatsApp) ou a pessoa (chat interno) do endereço do link.
function marcarAberta () {
  const aberta = document.getElementById('conversa')?.dataset.conversa
  if (!aberta) return
  document.querySelectorAll('#lista-conversas > li > a').forEach((link) => {
    const atual = link.pathname.endsWith(`/${aberta}`)
    link.classList.toggle('bg-primary-subtle', atual)
    link.classList.toggle('hover:bg-surface-raised', !atual)
    if (atual) link.setAttribute('aria-current', 'page')
    else link.removeAttribute('aria-current')
  })
}

// Pré-carga: com o mouse parado sobre uma conversa da lista (PRE_CARGA_ESPERA) ou o botão apertado,
// o trecho dela já vem do servidor (HX-Preloaded: o GET não a marca como lida). O clique usa o que
// veio, sem esperar a rede, e marca como lida (POST …/lida). Vale por PRE_CARGA_VALIDADE; sem ela,
// o clique segue o hx-boost da lista. Se a pré-carga falhou (ex.: a sessão expirou), a página
// inteira abre a conversa. O aviso de que a conversa mudou (e a reconexão) descarta a pré-carga
// dela; a guardada há mais de PRE_CARGA_VALIDADE sai ao guardar outra, e no máximo
// PRE_CARGA_MAXIMO ficam guardadas (o Map, na ordem em que entraram).
const PRE_CARGA_ESPERA = 80 // ms
const PRE_CARGA_VALIDADE = 10000 // ms
const PRE_CARGA_MAXIMO = 20
const preCargas = new Map() // endereço → { quando, html (promessa; null na falha) }
let preCargaAgendada = null

function descartarPreCargas (conversas) {
  for (const url of preCargas.keys()) {
    if (conversas.includes('*') || conversas.includes(url.split('?')[0].split('/').pop())) preCargas.delete(url)
  }
}

function linkDaLista (alvo) {
  return alvo.closest?.('#lista-conversas a[href^="/whatsapp/conversa/"]')
}

function preCargaValida (url) {
  const carga = preCargas.get(url)
  return carga && performance.now() - carga.quando < PRE_CARGA_VALIDADE ? carga : null
}

function preCarregar (link) {
  const url = link.getAttribute('href')
  if (link.hasAttribute('aria-current') || preCargaValida(url)) return
  const html = fetch(url, {
    headers: { 'HX-Request': 'true', 'HX-Target': 'conversa', 'HX-Current-URL': location.href, 'HX-Preloaded': 'true' }
  })
    .then((r) => (r.status === 200 && !r.headers.has('HX-Redirect') ? r.text() : null))
    .catch(() => null)
  preCargas.delete(url)
  for (const [antiga, carga] of preCargas) {
    if (preCargas.size < PRE_CARGA_MAXIMO && performance.now() - carga.quando < PRE_CARGA_VALIDADE) break
    preCargas.delete(antiga)
  }
  preCargas.set(url, { quando: performance.now(), html })
}

document.addEventListener('mouseover', (e) => {
  const link = linkDaLista(e.target)
  if (!link || link.contains(e.relatedTarget)) return
  clearTimeout(preCargaAgendada)
  preCargaAgendada = setTimeout(() => preCarregar(link), PRE_CARGA_ESPERA)
})
document.addEventListener('mouseout', (e) => {
  const link = linkDaLista(e.target)
  if (link && !link.contains(e.relatedTarget)) clearTimeout(preCargaAgendada)
})
document.addEventListener('mousedown', (e) => {
  const link = linkDaLista(e.target)
  if (link && e.button === 0) preCarregar(link)
})

// Na captura, antes do hx-boost: com a pré-carga, a troca é feita aqui, como o hx-boost faria (o
// #conversa, com a busca, as abas e o painel por fora, e o endereço no histórico), e o pedido do
// hx-boost para no htmx:confirm (o clique continua subindo: o app.js fecha os menus abertos).
// Depois, as mensagens se atualizam (o que mudou entre o aviso e o clique; 204 sem mudança). Só
// a última conversa clicada entra (trocaDeConversa): a resposta da anterior que chega depois,
// pré-carregada ou do hx-boost, não a cobre.
let trocaDeConversa = 0
let cliqueComPreCarga = null

document.addEventListener('htmx:confirm', (e) => {
  if (e.detail.triggeringEvent === cliqueComPreCarga) e.preventDefault()
})
document.addEventListener('htmx:beforeRequest', (e) => {
  if (linkDaLista(e.detail.elt)) e.detail.xhr.trocaDeConversa = trocaDeConversa
})
document.addEventListener('htmx:beforeSwap', (e) => {
  const vez = e.detail.xhr?.trocaDeConversa
  if (vez !== undefined && vez !== trocaDeConversa) e.detail.shouldSwap = false
})

document.addEventListener('click', (e) => {
  const link = linkDaLista(e.target)
  if (!link || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return
  const vez = ++trocaDeConversa
  const url = link.getAttribute('href')
  const carga = preCargaValida(url)
  if (!carga) return
  e.preventDefault()
  cliqueComPreCarga = e
  preCargas.delete(url)
  carga.html.then((html) => {
    if (vez !== trocaDeConversa) return
    if (html === null) {
      location.assign(url)
      return
    }
    history.pushState({ htmx: true }, '', url)
    // O htmx:afterSwap devolve a lista a rolagem.lista, que o htmx.swap não guarda (sem beforeSwap).
    const lista = document.querySelector('[data-mantem-rolagem]')
    if (lista) rolagem.lista = lista.scrollTop
    guardarAudio(document.getElementById('conversa'))
    htmx.swap('#conversa', html, { swapStyle: 'outerHTML', settleDelay: 20 }, {
      select: '#conversa',
      selectOOB: '#busca-whatsapp,#filtros-whatsapp,#painel',
      afterSettleCallback: () => htmx.trigger(document.body, 'whatsapp-mensagens')
    })
    const csrf = document.getElementById('lista-conversas')?.dataset.csrf
    htmx.ajax('POST', `${new URL(url, location.href).pathname}/lida`, { swap: 'none', values: { csrf_token: csrf } })
  })
}, true)

// A linha das não lidas (new_line, em whatsapp/_macros.html): o servidor só a manda ao abrir a
// conversa, antes da primeira que a pessoa não tinha lido. A conversa abre nela, com as não lidas
// embaixo (as que cabem na tela; sem passar do fim), e ela continua no lugar nas trocas do
// #mensagens (a atualização, enviar, as anteriores) enquanto a conversa fica aberta.
function abrirNaLinhaNova () {
  const mensagens = document.getElementById('mensagens')
  const linha = mensagens?.querySelector(':scope > [data-linha-novas]')
  if (!linha) return false
  const faixa = mensagens.querySelector(':scope > [data-fixadas]')
  const margem = 8 + (faixa?.offsetHeight ?? 0)
  mensagens.scrollTop += linha.getBoundingClientRect().top - mensagens.getBoundingClientRect().top - margem
  // O botão de ir para o fim conta as recebidas depois da linha.
  let lida = linha.previousElementSibling
  while (lida && !lida.id.startsWith('m-')) lida = lida.previousElementSibling
  fim.ultima = lida?.id ?? null
  fim.indo = false
  return true
}

function devolverLinhaNova (mensagens) {
  const guardada = rolagem.linhaNova
  rolagem.linhaNova = null
  if (!guardada || !mensagens || mensagens.querySelector(':scope > [data-linha-novas]')) return
  const antes = guardada.antes && document.getElementById(guardada.antes)
  if (antes?.parentElement === mensagens) antes.before(guardada.linha)
}

// A tela da conversa pronta: na abertura e depois de trocar de conversa sem recarregar a página
// (os links da lista trocam só o #conversa, nas duas abas):
// iniciar() roda de novo no #conversa novo.
function iniciar () {
  if (gravacao && !gravacao.form.isConnected) pararGravacao(false)
  const tela = document.getElementById('conversa')
  if (!tela || tela.dataset.iniciada) return
  tela.dataset.iniciada = '1'
  marcarAberta()
  colocarEnviando()
  // A conversa abre no fim: o que está nela já foi visto, e as fotos que carregam depois a
  // mantêm no fim (enquanto a pessoa não subir). Com não lidas, abre na linha delas.
  if (!abrirNaLinhaNova()) rolarAteOFim()
  atualizarBotaoDoFim()
  seguirAsFotos(document.getElementById('mensagens'))
  observarMensagens()
  carregarAnteriores()

  const campo = document.querySelector('[data-envia-com-enter]')
  if (campo) {
    if (!campo.value) campo.value = lerRascunho(campo.form)
    ajustarAltura(campo)
    campo.focus()
  }
  prepararArrastar()
}
document.addEventListener('DOMContentLoaded', iniciar)
document.addEventListener('htmx:afterSettle', iniciar)

document.addEventListener('keydown', (e) => {
  const campo = e.target.closest?.('[data-envia-com-enter]')
  if (!campo || e.key !== 'Enter' || e.shiftKey || e.isComposing) return
  e.preventDefault()
  const arquivos = campo.form.querySelector('[data-anexos-entrada]')
  if (campo.value.trim() || arquivos?.files.length) campo.form.requestSubmit()
})

document.addEventListener('input', (e) => {
  if (!e.target.matches?.('[data-envia-com-enter]')) return
  ajustarAltura(e.target)
  guardarRascunho(e.target)
})

// Rascunho: o texto digitado e não enviado fica guardado na aba (sessionStorage, por conversa) e
// volta ao abrir a conversa de novo, depois de ir a outra conversa ou a outra tela. Sai ao enviar,
// ao fechar o navegador e no logoff (a tela de entrar apaga todos, app.js). O texto da mensagem
// em edição não é rascunho: ao terminar ou desistir da edição, o rascunho volta ao campo.
const RASCUNHO = 'tf-rascunho:'

// O envio da conversa (o action do #escrever) é a chave: …/conversa/<id>/enviar ou …/interno/<id>/enviar.
function lerRascunho (form) {
  return lerRascunhoDe(form.getAttribute('action'))
}

function lerRascunhoDe (envio) {
  try {
    return sessionStorage.getItem(RASCUNHO + envio) || ''
  } catch {
    return ''
  }
}

function guardarRascunho (campo) {
  if (editando()) return
  const chave = RASCUNHO + campo.form.getAttribute('action')
  try {
    if (campo.value.trim()) sessionStorage.setItem(chave, campo.value)
    else sessionStorage.removeItem(chave)
  } catch {}
  marcarRascunhos()
}

// Na lista, a conversa com rascunho mostra "Rascunho: …" (como no WhatsApp) no lugar da última
// mensagem e dos tiques (data-previa), que voltam quando o rascunho sai. As linhas que o servidor
// manda de novo vêm sem ele: roda depois de cada troca (htmx:afterSettle, aplicarLinhas).
function marcarRascunhos () {
  const ul = document.getElementById('lista-conversas')
  if (!ul?.dataset.rascunho) return
  for (const link of ul.querySelectorAll(':scope > li > a')) {
    const previas = link.querySelectorAll('[data-previa]')
    const linha = previas[0]?.parentElement
    if (!linha) continue
    const texto = lerRascunhoDe(`${link.pathname}/enviar`).trim().replace(/\s+/g, ' ')
    previas.forEach((el) => { el.hidden = Boolean(texto) })
    let rascunho = linha.querySelector('[data-rascunho]')
    if (!texto) {
      rascunho?.remove()
      continue
    }
    if (!rascunho) {
      rascunho = document.createElement('span')
      rascunho.dataset.rascunho = ''
      rascunho.className = 'truncate text-sm text-muted'
      const rotulo = document.createElement('span')
      rotulo.className = 'font-semibold text-primary'
      rotulo.textContent = `${ul.dataset.rascunho} `
      rascunho.append(rotulo, document.createTextNode(''))
      linha.prepend(rascunho)
    }
    if (rascunho.lastChild.data !== texto) rascunho.lastChild.data = texto
  }
}
document.addEventListener('DOMContentLoaded', marcarRascunhos)
document.addEventListener('htmx:afterSettle', marcarRascunhos)

document.addEventListener('change', (e) => {
  if (e.target.matches?.('[data-anexos-entrada]')) {
    mostrarAnexos(e.target)
    document.querySelector('[data-envia-com-enter]')?.focus()
  }
})

// Arrastar arquivos sobre as mensagens (#area-mensagens, entre o nome da conversa e o campo de
// escrever): o aviso aparece e, ao soltar, os arquivos se juntam aos já escolhidos. Só arrastando
// arquivos (não um texto). Fora dessa área, soltar não faz nada (o navegador não abre o arquivo).
function arrastandoArquivos (e) {
  return Array.from(e.dataTransfer?.types || []).includes('Files')
}

document.addEventListener('dragover', (e) => {
  if (!arrastandoArquivos(e) || !document.getElementById('area-mensagens')) return
  // Na janela do chamado novo, os anexos e o editor recebem o arquivo (static/js/chamado.js).
  if (e.target.closest?.('[data-novo-chamado-janela]')) return
  e.preventDefault() // sem isto, o navegador abre o arquivo no lugar da tela
  e.dataTransfer.dropEffect = e.target.closest?.('#area-mensagens') ? 'copy' : 'none'
})
document.addEventListener('drop', (e) => {
  if (arrastandoArquivos(e) && document.getElementById('area-mensagens')) e.preventDefault()
})

function prepararArrastar () {
  const area = document.getElementById('area-mensagens')
  const aviso = document.getElementById('soltar')
  const entrada = document.querySelector('[data-anexos-entrada]')
  if (!area || !aviso || !entrada) return
  let arrastos = 0 // dragenter e dragleave disparam a cada elemento por baixo do mouse
  area.addEventListener('dragenter', (e) => {
    if (!arrastandoArquivos(e)) return
    arrastos++
    aviso.hidden = false
  })
  area.addEventListener('dragleave', (e) => {
    if (!arrastandoArquivos(e)) return
    arrastos = Math.max(0, arrastos - 1)
    if (!arrastos) aviso.hidden = true
  })
  area.addEventListener('drop', (e) => {
    if (!arrastandoArquivos(e)) return
    e.preventDefault()
    arrastos = 0
    aviso.hidden = true
    juntarArquivos(entrada, e.dataTransfer.files)
  })
}

function juntarArquivos (entrada, novos) {
  const juntos = new DataTransfer()
  for (const arquivo of [...entrada.files, ...novos]) juntos.items.add(arquivo)
  entrada.files = juntos.files
  mostrarAnexos(entrada)
  document.querySelector('[data-envia-com-enter]')?.focus()
}

// Colar (Ctrl+V) no campo de escrever: a imagem copiada (um print da tela, o "Copiar imagem" do
// navegador) ou os arquivos copiados se juntam aos escolhidos, como ao arrastar. Com texto junto,
// cola o texto: as células copiadas do Excel ou do Word também vêm como imagem.
document.addEventListener('paste', (e) => {
  const entrada = e.target.closest?.('[data-envia-com-enter]')?.form.querySelector('[data-anexos-entrada]')
  const copiado = e.clipboardData
  if (!entrada || !copiado?.files.length || copiado.types.includes('text/plain')) return
  e.preventDefault()
  juntarArquivos(entrada, copiado.files)
})

// Gravar um áudio (o microfone, no lugar do enviar com o campo vazio; whatsapp/_macros.html,
// send_buttons): a linha do campo dá lugar à faixa #gravando, com o tempo; a lixeira desiste e o
// enviar manda o áudio pelo formulário, no campo escondido `gravacao` (o WhatsApp o converte em
// mensagem de voz; o chat interno guarda como veio). O navegador só dá o microfone com HTTPS (ou
// no localhost) e com a permissão da pessoa. Trocar de conversa no meio desiste (iniciar()).
let gravacao = null // { form, gravador, enviar }

function mostrarGravando (form, gravando) {
  form.querySelector('[data-linha-escrever]').hidden = gravando
  form.querySelector('#gravando').hidden = !gravando
}

function pararGravacao (enviar) {
  if (!gravacao?.gravador) return
  gravacao.enviar = enviar
  gravacao.gravador.stop()
}

function gravar (botao) {
  const form = botao.form
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
    aviso(botao.dataset.erro, 5000)
    return
  }
  gravacao = { form, gravador: null, enviar: false }
  navigator.mediaDevices.getUserMedia({ audio: true }).then((microfone) => {
    // Trocou de conversa enquanto o navegador pedia a permissão.
    if (!form.isConnected) {
      microfone.getTracks().forEach((faixa) => faixa.stop())
      gravacao = null
      return
    }
    const gravador = new MediaRecorder(microfone)
    const pedacos = []
    const inicio = Date.now()
    const tempo = form.querySelector('[data-grava-tempo]')
    const relogio = setInterval(() => {
      const s = Math.floor((Date.now() - inicio) / 1000)
      tempo.textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
    }, 250)
    gravador.addEventListener('dataavailable', (e) => { if (e.data.size) pedacos.push(e.data) })
    gravador.addEventListener('stop', () => {
      clearInterval(relogio)
      microfone.getTracks().forEach((faixa) => faixa.stop())
      const enviar = gravacao.enviar
      gravacao = null
      if (!form.isConnected) return
      mostrarGravando(form, false)
      form.querySelector('[data-envia-com-enter]')?.focus()
      if (!enviar || !pedacos.length) return
      // O Chrome grava em WebM, o Firefox em OGG.
      const tipo = gravador.mimeType || pedacos[0].type
      const extensao = tipo.match(/^\w+\/(\w+)/)?.[1] || 'webm'
      const audio = new DataTransfer()
      audio.items.add(new File(pedacos, `audio.${extensao}`, { type: tipo }))
      form.querySelector('[data-gravacao]').files = audio.files
      form.requestSubmit()
    })
    gravacao.gravador = gravador
    tempo.textContent = '0:00'
    gravador.start()
    mostrarGravando(form, true)
  }, () => {
    gravacao = null
    aviso(botao.dataset.erro, 5000)
  })
}

document.addEventListener('click', (e) => {
  const botao = e.target.closest?.('[data-gravar]')
  if (botao && !gravacao) gravar(botao)
  if (e.target.closest?.('[data-grava-cancela]')) pararGravacao(false)
  if (e.target.closest?.('[data-grava-envia]')) pararGravacao(true)
})

// As fixadas trocam de lugar arrastando (li[data-fixada] da #lista-conversas): o item anda com o
// mouse e, ao soltar, a nova ordem vai para o servidor. Enquanto arrasta, a lista não se atualiza
// (a atualização da lista desfaria a troca).
let fixadaArrastada = null
let ordemAntes = ''

function ordemDasFixadas (lista) {
  return Array.from(lista.querySelectorAll('[data-fixada]'), (item) => item.dataset.fixada)
}

document.addEventListener('dragstart', (e) => {
  const item = e.target.closest?.('[data-fixada]')
  if (!item) return
  fixadaArrastada = item
  ordemAntes = ordemDasFixadas(item.parentElement).join()
  e.dataTransfer.effectAllowed = 'move'
  item.classList.add('opacity-50')
})

document.addEventListener('dragover', (e) => {
  if (!fixadaArrastada) return
  const alvo = e.target.closest?.('[data-fixada]')
  if (!alvo || alvo.parentElement !== fixadaArrastada.parentElement) return
  e.preventDefault()
  e.dataTransfer.dropEffect = 'move'
  if (alvo === fixadaArrastada) return
  const meio = alvo.getBoundingClientRect().top + alvo.offsetHeight / 2
  alvo.parentElement.insertBefore(fixadaArrastada, e.clientY < meio ? alvo : alvo.nextSibling)
})

document.addEventListener('drop', (e) => {
  if (fixadaArrastada) e.preventDefault()
})

document.addEventListener('dragend', () => {
  if (!fixadaArrastada) return
  const lista = fixadaArrastada.parentElement
  fixadaArrastada.classList.remove('opacity-50')
  fixadaArrastada = null
  const ordem = ordemDasFixadas(lista)
  if (ordem.join() === ordemAntes) return
  const dados = new FormData()
  dados.append('csrf_token', lista.dataset.csrf)
  ordem.forEach((id) => dados.append('conversas', id))
  fetch(lista.dataset.ordemFixadas, { method: 'POST', body: dados })
    .finally(() => document.body.dispatchEvent(new Event('whatsapp-lista')))
})

// Enquanto arrasta uma fixada ou com o menu de uma conversa aberto, a lista não se atualiza
// (a troca desfaria o arraste ou fecharia o menu): fica para quando o menu fechar (o fim do
// arraste já atualiza). Com o menu de uma mensagem aberto, as mensagens também esperam.
let listaAdiada = false
document.addEventListener('htmx:beforeRequest', (e) => {
  if (e.detail.elt?.id === 'conversas') {
    listaAdiada = Boolean(fixadaArrastada || document.querySelector('#conversas details[data-menu][open]'))
    if (listaAdiada) e.preventDefault()
    else ultimaLista = performance.now()
  } else if (e.detail.elt?.closest?.('#mensagens') && e.detail.requestConfig?.verb === 'get') {
    if (document.querySelector('#mensagens details[data-menu][open]')) e.preventDefault()
  }
})

// A atualização da lista leva a versão dela (data-lista do #conversas) e as linhas que a tela tem
// (o data-v de cada uma): sem mudança, 204; senão, só as linhas que mudaram, a ordem de todas e as
// abas (whatsapp/_linhas.html, HX-Lista: linhas). Elas entram na lista que está na tela: as que
// ficaram só mudam de lugar, sem montar 300 linhas de novo (~700 ms) nem perder a rolagem. Na
// busca e sem conversas, a lista inteira, como antes. Faltando uma linha (não deveria), pede a
// lista inteira.
let listaInteira = false
document.addEventListener('htmx:configRequest', (e) => {
  const conversas = e.detail.elt
  if (conversas?.id !== 'conversas') return
  e.detail.parameters.lista = conversas.dataset.lista
  // A versão das etiquetas do filtro: mudando, a lista volta inteira, com o filtro de agora.
  const etiquetas = document.getElementById('filtros-whatsapp')?.dataset.etiquetas
  if (etiquetas !== undefined) e.detail.parameters.etiquetas = etiquetas
  const linhas = [...document.querySelectorAll('#lista-conversas > li[data-v]')].map((li) => li.dataset.v)
  if (linhas.length && !listaInteira) e.detail.parameters.linhas = linhas.join('.')
  listaInteira = false
})
document.addEventListener('htmx:beforeSwap', (e) => {
  if (e.detail.target?.id !== 'conversas' || e.detail.xhr.getResponseHeader('HX-Lista') !== 'linhas') return
  e.detail.shouldSwap = false
  aplicarLinhas(e.detail.target, e.detail.xhr.responseText)
})

function aplicarLinhas (conversas, html) {
  const resposta = document.createElement('template')
  resposta.innerHTML = html
  const ul = document.getElementById('lista-conversas')
  const nova = resposta.content.getElementById('lista-conversas')
  const novas = [...nova.children]
  const linhas = new Map([...ul.children, ...novas].map((li) => [li.dataset.v, li]))
  const ordem = nova.dataset.ordem.split('.')
  if (!ordem.every((v) => linhas.has(v))) {
    listaInteira = true
    htmx.trigger(document.body, 'whatsapp-lista')
    return
  }
  ordem.forEach((v, i) => {
    const li = linhas.get(v)
    if (ul.children[i] !== li) ul.insertBefore(li, ul.children[i] || null)
  })
  while (ul.children.length > ordem.length) ul.lastElementChild.remove()
  novas.forEach((li) => htmx.process(li))
  document.getElementById('abas-origem')?.replaceWith(resposta.content.getElementById('abas-origem'))
  conversas.dataset.lista = nova.dataset.lista
  marcarAberta()
  marcarRascunhos()
}

// Responder: a mensagem escolhida aparece acima do campo e vai junto no envio (responde); o X
// desiste.
function limparResposta () {
  const campo = document.querySelector('[data-responde]')
  if (campo) campo.value = ''
  const caixa = document.getElementById('respondendo')
  if (caixa) caixa.hidden = true
}

// Editar (nas duas abas): o texto da mensagem escolhida vai para o campo, com a faixa "Editando"; o
// envio edita em vez de mandar outra. Desistir (o X ou o Esc) devolve ao campo o rascunho (ou o
// deixa limpo).
function editando () {
  return Boolean(document.querySelector('[data-edita]')?.value)
}

function limparEdicao ({ limparCampo = false } = {}) {
  const campo = document.querySelector('[data-edita]')
  if (!campo) return
  const estava = Boolean(campo.value)
  campo.value = ''
  document.getElementById('editando').hidden = true
  const texto = document.querySelector('[data-envia-com-enter]')
  if (texto && estava && limparCampo) {
    texto.value = lerRascunho(texto.form)
    ajustarAltura(texto)
  }
}

// O menu de uma mensagem: copiado do <template id="menu-mensagem"> no primeiro clique na seta,
// com o que o data-msg-* da mensagem diz (sem ele, a opção sai). Na captura, antes do <details>
// abrir. Os itens ganham os data-responder, data-copiar... que os cliques abaixo leem.
function montarMenu (menu) {
  const d = menu.dataset
  const conteudo = document.getElementById('menu-mensagem').content.firstElementChild.cloneNode(true)
  const item = (nome, valor) => {
    const el = conteudo.querySelector(`[data-item="${nome}"]`)
    if (valor === undefined) el.remove()
    return valor === undefined ? null : el
  }
  Object.assign(item('responder', d.msg).dataset, { responder: d.msg, responderNome: d.msgNome, responderTexto: d.msgTexto })
  const copiar = item('copiar', d.msgCopiar)
  if (copiar) copiar.dataset.copiar = d.msgCopiar
  const encaminhar = item('encaminhar', d.msgEncaminhar)
  if (encaminhar) encaminhar.dataset.encaminhar = d.msgEncaminhar
  // Fixar (abre a janela da duração) ou, na fixada, Desafixar (envia direto).
  const fixada = d.msgFixada !== undefined
  const fixar = item('fixar', fixada ? undefined : d.msgFixar)
  if (fixar) fixar.dataset.fixar = d.msgFixar
  const desafixar = item('desafixar', fixada ? d.msgFixar : undefined)
  if (desafixar) {
    desafixar.action = d.msgFixar
    desafixar.setAttribute('hx-post', d.msgFixar)
  }
  const baixar = item('baixar', d.msgBaixar)
  if (baixar) baixar.href = d.msgBaixar
  const editar = item('editar', d.msgEditar)
  if (editar) Object.assign(editar.dataset, { editar: d.msg, editarTexto: d.msgEditar })
  const apagar = item('apagar', d.msgApagar)
  if (apagar) {
    apagar.action = d.msgApagar
    apagar.setAttribute('hx-post', d.msgApagar)
  }
  const reagir = item('reagir', d.msgReagir)
  if (reagir) {
    reagir.action = d.msgReagir
    reagir.setAttribute('hx-post', d.msgReagir)
    reagir.querySelectorAll('[data-reacao]').forEach((botao) => {
      botao.setAttribute('aria-pressed', String(botao.dataset.reacao === d.msgReacao))
    })
  }
  const salvarGif = item('salvar-gif', d.msgSalvarGif)
  if (salvarGif) {
    salvarGif.action = d.msgSalvarGif
    salvarGif.setAttribute('hx-post', d.msgSalvarGif)
  }
  menu.append(conteudo)
  if (desafixar) htmx.process(desafixar)
  if (apagar) htmx.process(apagar)
  if (reagir) htmx.process(reagir)
  if (salvarGif) htmx.process(salvarGif)
}

// Salvar o GIF na biblioteca do número: o aviso "GIF salvo" (ou o erro, que vem no texto).
document.addEventListener('htmx:afterRequest', (e) => {
  const form = e.detail.elt
  if (!form?.matches?.('form[data-item="salvar-gif"]')) return
  aviso(e.detail.successful ? form.dataset.salvo : e.detail.xhr.responseText, 3000)
})

// Os GIFs da biblioteca do número: a lista vem do servidor cada vez que o painel abre (aparece o
// salvo há pouco). Clicar num envia pelo #form-gif, respondendo se houver resposta; o painel fecha.
document.addEventListener('click', (e) => {
  const painel = e.target.closest?.('summary')?.parentElement
  if (painel?.matches('details[data-gifs]') && !painel.open) htmx.trigger(painel.querySelector('[data-gifs-lista]'), 'abrir')
  const gif = e.target.closest?.('[data-gif]')
  const form = document.getElementById('form-gif')
  if (!gif || !form) return
  form.elements.gif.value = gif.dataset.gif
  form.elements.responde.value = document.querySelector('[data-responde]')?.value || ''
  gif.closest('details').open = false
  limparResposta()
  form.requestSubmit()
})

// Reagir: o emoji escolhido no menu da mensagem (um dos rápidos ou, pelo +, qualquer um) vai no
// campo `emoji` e o formulário envia; o menu fecha. O mesmo emoji de novo tira a reação.
document.addEventListener('click', (e) => {
  const reagir = e.target.closest?.('form[data-item="reagir"]')
  if (!reagir) return
  const mais = e.target.closest('[data-reagir-mais]')
  if (mais) {
    const lista = reagir.querySelector('[data-emojis-reacao]')
    if (!lista.childElementCount) lista.append(document.getElementById('emojis').content.cloneNode(true))
    lista.hidden = !lista.hidden
    mais.setAttribute('aria-expanded', String(!lista.hidden))
    return
  }
  const botao = e.target.closest('[data-reacao], [data-emoji]')
  if (!botao) return
  reagir.elements.emoji.value = botao.dataset.reacao || botao.dataset.emoji
  reagir.closest('details').open = false
  reagir.requestSubmit()
})

document.addEventListener('click', (e) => {
  const menu = e.target.closest?.('summary')?.parentElement
  if (menu?.matches('details[data-msg]') && !menu.querySelector('[role="menu"]')) montarMenu(menu)
  // Os emojis: copiados do <template id="emojis"> (um só na tela) no primeiro clique na carinha.
  const emojis = menu?.querySelector(':scope > [data-emojis]')
  if (emojis && !emojis.childElementCount) emojis.append(document.getElementById('emojis').content.cloneNode(true))
}, true)

// As listas das janelas Contato e Encaminhar (data-carrega-ao-abrir) vêm do servidor quando elas
// abrem pela primeira vez, não junto com a conversa.
function carregarAoAbrir (janela) {
  janela?.querySelectorAll('[data-carrega-ao-abrir]').forEach((lista) => htmx.trigger(lista, 'abrir'))
}
document.addEventListener('click', (e) => {
  const abre = e.target.closest?.('[data-abre-dialogo]')
  if (abre) carregarAoAbrir(document.getElementById(abre.dataset.abreDialogo))
  // O Conversar de um contato sem conversa: a janela de nova conversa vem com o telefone e o nome
  // dele (e sem o erro de antes); pelo +, vazia.
  const nova = abre?.dataset.abreDialogo === 'nova-conversa' && document.getElementById('nova-conversa')
  if (nova) {
    nova.querySelector('[name="telefone"]').value = abre.dataset.telefone || ''
    nova.querySelector('[name="nome"]').value = abre.dataset.nome || ''
    nova.querySelector('[data-erro]').replaceChildren()
  }
})

// O grupo novo em que alguém não entrou: fechar a janela abre o grupo (o close não sobe).
document.addEventListener('close', (e) => {
  const url = e.target.querySelector?.('[data-vai-ao-fechar]')?.dataset.vaiAoFechar
  if (url) location.href = url
}, true)

document.addEventListener('click', (e) => {
  const editar = e.target.closest?.('[data-editar]')
  if (editar) {
    limparResposta()
    document.querySelector('[data-edita]').value = editar.dataset.editar
    document.getElementById('editando').hidden = false
    const texto = document.querySelector('[data-envia-com-enter]')
    texto.value = editar.dataset.editarTexto
    ajustarAltura(texto)
    texto.focus()
    texto.setSelectionRange(texto.value.length, texto.value.length)
  }
  if (e.target.closest?.('[data-cancela-edicao-msg]')) limparEdicao({ limparCampo: true })
  const responder = e.target.closest?.('[data-responder]')
  if (responder) {
    limparEdicao({ limparCampo: true })
    const caixa = document.getElementById('respondendo')
    document.querySelector('[data-responde]').value = responder.dataset.responder
    caixa.querySelector('[data-responde-nome]').textContent = responder.dataset.responderNome
    caixa.querySelector('[data-responde-texto]').textContent = responder.dataset.responderTexto
    caixa.hidden = false
    document.querySelector('[data-envia-com-enter]')?.focus()
  }
  if (e.target.closest?.('[data-cancela-resposta]')) limparResposta()
  // Encaminhar: a janela abre com ninguém marcado, apontando para a mensagem escolhida.
  const encaminhar = e.target.closest?.('[data-encaminhar]')
  if (encaminhar) {
    const janela = document.getElementById('encaminhar')
    const form = janela.querySelector('[data-encaminhar-form]')
    form.action = encaminhar.dataset.encaminhar
    form.querySelectorAll('input[type=checkbox]').forEach((caixa) => { caixa.checked = false })
    const filtro = form.querySelector('[data-filtra-conversas]')
    if (filtro) {
      filtro.value = ''
      filtrarConversas(filtro)
    }
    janela.showModal()
    carregarAoAbrir(janela)
  }
  // Fixar a mensagem e silenciar a conversa (o menu dela na lista): a janela da duração (a
  // padrão marcada), apontando para a mensagem ou a conversa escolhida.
  const fixar = e.target.closest?.('[data-fixar]')
  if (fixar) abrirDuracao('fixar', fixar.dataset.fixar)
  const silenciar = e.target.closest?.('[data-silenciar]')
  if (silenciar) abrirDuracao('silenciar', silenciar.dataset.silenciar)
  const copiar = e.target.closest?.('[data-copiar]')
  if (copiar) copiarTexto(copiar.dataset.copiar, copiar.dataset.copiado)
})

function abrirDuracao (id, endereco) {
  const janela = document.getElementById(id)
  const form = janela?.querySelector('form')
  if (!form) return
  form.action = endereco
  form.setAttribute('hx-post', endereco)
  htmx.process(form)
  form.querySelector('[data-padrao]').checked = true
  janela.showModal()
}

// Fixar e silenciar: a janela fecha ao enviar; a conversa volta já com a fixada, e a lista se
// atualiza com a silenciada.
document.addEventListener('submit', (e) => {
  if (e.target.matches?.('[data-fixar-form], [data-silenciar-form]')) e.target.closest('dialog').close()
})

// A faixa das fixadas (pinned_bar): uma de cada vez. Clicar leva à mensagem (o clique da busca,
// data-ir-mensagem) e passa para a próxima, como no WhatsApp; a troca do #mensagens (que traz a
// faixa de novo) continua na mesma, enquanto a conversa não muda.
const fixadaVez = { conversa: null, i: 0 }
function mostrarFixada () {
  const itens = document.querySelectorAll('[data-fixadas] [data-fixada-item]')
  if (!itens.length) return
  const conversa = document.getElementById('conversa')?.dataset.conversa
  if (conversa !== fixadaVez.conversa) Object.assign(fixadaVez, { conversa, i: 0 })
  itens.forEach((item, i) => { item.hidden = i !== fixadaVez.i % itens.length })
}
document.addEventListener('click', (e) => {
  const item = e.target.closest?.('[data-fixada-item]')
  if (!item) return
  fixadaVez.i = [...item.parentElement.querySelectorAll('[data-fixada-item]')].indexOf(item) + 1
  // Depois do clique da busca, que pode trocar o #mensagens (a mensagem fora da tela).
  setTimeout(mostrarFixada)
})
document.addEventListener('htmx:afterSettle', mostrarFixada)

// A foto da mensagem abre na própria tela, na janela #ver-foto (com o Ctrl, ou o botão do meio, abre
// numa aba nova, como um link). Lá, o zoom: a roda do mouse aproxima pelo centro (a foto não anda
// para os lados), o clique na foto aproxima onde clicou (e volta), os botões e as teclas + - 0;
// aproximada, a foto arrasta. O clique fora
// da foto fecha (apertado e solto no fundo, sem arrastar).
const ZOOM_MIN = 1
const ZOOM_MAX = 8
const ZOOM_PASSO = 1.5
const ZOOM_CLIQUE = 2.5
const foto = { escala: 1, x: 0, y: 0, arrasto: null, arrastou: false, apertou: null }

function janelaDaFoto () {
  const janela = document.getElementById('ver-foto')
  return janela && { janela, img: janela.querySelector('[data-ver-foto-img]'), palco: janela.querySelector('[data-ver-foto-palco]') }
}

function mostrarZoom (animar) {
  const v = janelaDaFoto()
  if (!v) return
  if (foto.escala <= ZOOM_MIN) Object.assign(foto, { escala: ZOOM_MIN, x: 0, y: 0 })
  v.img.style.transition = animar ? 'transform 150ms ease-out' : 'none'
  v.img.style.transform = `translate(${foto.x}px, ${foto.y}px) scale(${foto.escala})`
  v.img.style.cursor = foto.arrasto ? 'grabbing' : foto.escala > ZOOM_MIN ? 'grab' : 'zoom-in'
  v.janela.querySelector('[data-ver-foto-nivel]').textContent = `${Math.round(foto.escala * 100)}%`
  v.janela.querySelector('[data-ver-foto-zoom="afastar"]').disabled = foto.escala <= ZOOM_MIN
  v.janela.querySelector('[data-ver-foto-zoom="original"]').disabled = foto.escala <= ZOOM_MIN
  v.janela.querySelector('[data-ver-foto-zoom="aproximar"]').disabled = foto.escala >= ZOOM_MAX
  // O botão que ficou desativado perde o foco: vai para o outro botão do zoom, não some.
  if (document.activeElement?.disabled) v.janela.querySelector('[data-ver-foto-zoom]:not(:disabled)')?.focus()
}

// A roda só na janela (passive: false): no documento, toda rolagem da tela esperaria o JS.
function rodaDaFoto (e) {
  e.preventDefault()
  zoomPara(foto.escala * Math.exp(-e.deltaY * 0.0015), null, null, false)
}

// Muda o zoom mantendo parado o ponto da tela (px, py); sem ponto, o centro.
function zoomPara (escala, px, py, animar) {
  const { palco } = janelaDaFoto()
  const r = palco.getBoundingClientRect()
  const cx = r.left + r.width / 2
  const cy = r.top + r.height / 2
  const nova = Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, escala))
  const ax = (px ?? cx) - cx
  const ay = (py ?? cy) - cy
  foto.x = ax - (ax - foto.x) * nova / foto.escala
  foto.y = ay - (ay - foto.y) * nova / foto.escala
  foto.escala = nova
  mostrarZoom(animar)
}

document.addEventListener('click', (e) => {
  const link = e.target.closest?.('[data-ver-foto]')
  if (!link || e.button || e.ctrlKey || e.metaKey || e.shiftKey) return
  e.preventDefault()
  const v = janelaDaFoto()
  v.img.src = link.href
  v.img.alt = link.querySelector('img')?.alt || ''
  v.janela.querySelector('[data-ver-foto-baixar]').href = link.dataset.verFoto
  Object.assign(foto, { escala: ZOOM_MIN, x: 0, y: 0, arrasto: null })
  mostrarZoom(false)
  if (!v.palco.dataset.roda) {
    v.palco.addEventListener('wheel', rodaDaFoto, { passive: false })
    v.palco.dataset.roda = '1'
  }
  v.janela.showModal()
})

document.addEventListener('click', (e) => {
  const v = janelaDaFoto()
  if (!v?.janela.open || !v.janela.contains(e.target)) return
  const botao = e.target.closest('[data-ver-foto-zoom]')
  if (botao) {
    const acao = botao.dataset.verFotoZoom
    zoomPara(acao === 'original' ? ZOOM_MIN : acao === 'aproximar' ? foto.escala * ZOOM_PASSO : foto.escala / ZOOM_PASSO, null, null, true)
    return
  }
  // Só vale o clique apertado e solto no mesmo lugar (a foto ou o fundo), sem arrastar.
  if (foto.arrastou || e.target !== foto.apertou) return
  if (e.target === v.img) zoomPara(foto.escala > ZOOM_MIN ? ZOOM_MIN : ZOOM_CLIQUE, e.clientX, e.clientY, true)
  else if (e.target === v.palco) v.janela.close()
})

document.addEventListener('pointerdown', (e) => {
  const v = janelaDaFoto()
  foto.arrastou = false
  foto.apertou = e.target
  if (!v?.janela.open || e.target !== v.img || e.button || foto.escala <= ZOOM_MIN) return
  foto.arrasto = { px: e.clientX, py: e.clientY, x: foto.x, y: foto.y }
  v.img.setPointerCapture(e.pointerId)
  mostrarZoom(false)
})

document.addEventListener('pointermove', (e) => {
  if (!foto.arrasto) return
  const dx = e.clientX - foto.arrasto.px
  const dy = e.clientY - foto.arrasto.py
  if (Math.abs(dx) + Math.abs(dy) > 3) foto.arrastou = true
  foto.x = foto.arrasto.x + dx
  foto.y = foto.arrasto.y + dy
  mostrarZoom(false)
})

// Solto o botão, ou perdida a captura sem soltar (Alt+Tab, o menu do botão direito): para de arrastar.
function pararDeArrastar () {
  if (!foto.arrasto) return
  foto.arrasto = null
  mostrarZoom(false)
}
document.addEventListener('pointerup', pararDeArrastar)
document.addEventListener('pointercancel', pararDeArrastar)
document.addEventListener('lostpointercapture', pararDeArrastar)

// Fechada a foto, o foco volta ao link dela; se a conversa se atualizou e o link sumiu, ao campo.
document.addEventListener('close', (e) => {
  if (e.target.id !== 'ver-foto') return
  setTimeout(() => {
    if (document.activeElement === document.body) document.querySelector('[data-envia-com-enter]')?.focus()
  })
}, true)

document.addEventListener('keydown', (e) => {
  const v = janelaDaFoto()
  if (!v?.janela.open || e.ctrlKey || e.metaKey || e.altKey) return
  const escala = { '+': foto.escala * ZOOM_PASSO, '=': foto.escala * ZOOM_PASSO, '-': foto.escala / ZOOM_PASSO, 0: ZOOM_MIN }[e.key]
  if (escala === undefined) return
  e.preventDefault()
  zoomPara(escala, null, null, true)
})

// Emojis: o escolhido entra onde está o cursor (ou no lugar do texto selecionado), e o campo cresce
// com ele. O painel continua aberto para escolher mais.
document.addEventListener('click', (e) => {
  const botao = e.target.closest?.('[data-emoji]')
  const campo = botao?.closest('form')?.querySelector('[data-envia-com-enter]')
  if (!campo) return
  const emoji = botao.dataset.emoji
  if (campo.maxLength > 0 && campo.value.length + emoji.length > campo.maxLength) return
  campo.setRangeText(emoji, campo.selectionStart, campo.selectionEnd, 'end')
  ajustarAltura(campo)
  guardarRascunho(campo)
  campo.focus()
})

// Um aviso curto no pé da tela ("Copiado", "Buscando a localização…"), que some sozinho.
function aviso (texto, ms = 1500) {
  const caixa = document.createElement('p')
  caixa.setAttribute('role', 'status')
  caixa.className = 'fixed bottom-6 left-1/2 z-50 -translate-x-1/2 rounded-md bg-fg px-3 py-2 text-sm text-bg shadow-lg'
  caixa.textContent = texto
  document.body.append(caixa)
  setTimeout(() => caixa.remove(), ms)
}

// Copiar: o texto da mensagem vai para a área de transferência, e o aviso "Copiado" aparece por
// um instante. Sem HTTPS (o navegador não oferece a API nova fora dele), pelo jeito antigo.
function copiarTexto (texto, copiado) {
  const avisar = () => aviso(copiado)
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(texto).then(avisar)
    return
  }
  const campo = document.createElement('textarea')
  campo.value = texto
  campo.setAttribute('readonly', '')
  campo.className = 'fixed -left-[9999px]'
  document.body.append(campo)
  campo.select()
  if (document.execCommand('copy')) avisar()
  campo.remove()
}

// Localização atual (o menu Anexar): o navegador pergunta à pessoa e dá as coordenadas, que vão
// pelo formulário escondido (#form-localizacao). Só com HTTPS; no computador, a precisão é a do
// Wi-Fi ou da rede.
document.addEventListener('click', (e) => {
  const botao = e.target.closest?.('[data-localizacao]')
  const form = document.getElementById('form-localizacao')
  if (!botao || !form) return
  if (!navigator.geolocation) {
    aviso(botao.dataset.erro, 5000)
    return
  }
  aviso(botao.dataset.buscando)
  navigator.geolocation.getCurrentPosition((posicao) => {
    form.elements.latitude.value = posicao.coords.latitude
    form.elements.longitude.value = posicao.coords.longitude
    form.requestSubmit()
  }, () => aviso(botao.dataset.erro, 5000), { enableHighAccuracy: true, timeout: 20000 })
})

// Enviar contato: escolher um da lista limpa o digitado, e digitar desmarca o escolhido. Sem
// nenhum dos dois, não envia; enviado (ou com o erro, que aparece na conversa), a janela fecha.
document.addEventListener('input', (e) => {
  const form = e.target.closest?.('#form-contato')
  if (!form) return
  if (e.target.matches('[data-contato-digitado]')) {
    form.querySelectorAll('input[name=contato]').forEach((radio) => { radio.checked = false })
  } else if (e.target.name === 'contato') {
    form.querySelectorAll('[data-contato-digitado]').forEach((campo) => { campo.value = '' })
  }
})
document.addEventListener('submit', (e) => {
  const form = e.target
  if (form.id !== 'form-contato') return
  const digitado = Array.from(form.querySelectorAll('[data-contato-digitado]')).every((campo) => campo.value.trim())
  if (!form.querySelector('input[name=contato]:checked') && !digitado) e.preventDefault()
}, true)
document.addEventListener('htmx:afterRequest', (e) => {
  const form = e.detail.elt
  // Só o envio: a lista de contatos que vem ao abrir a janela (GET) também passa por aqui.
  if (form?.id !== 'form-contato' || e.detail.requestConfig?.verb !== 'post') return
  form.closest('dialog')?.close()
  if (e.detail.successful) form.reset()
})

// Mensagens rápidas: ao digitar // no campo de escrever (no começo ou depois de um espaço), as da
// pessoa aparecem acima dele, filtradas pelo que vem depois (//bom → //bomdia; primeiro as que
// começam assim). Setas escolhem, Enter ou Tab trocam o //… pelo texto, Esc fecha. As opções vêm
// da janela das mensagens rápidas (li[data-rapida]), que se atualiza quando a pessoa as muda.
// Marcar com @ (mention_suggestions, só onde há o #sugestoes-mencao): o mesmo, ao digitar @, com
// quem dá para marcar (li[data-mencao] no #mencionaveis, pedidos ao servidor no primeiro @ da
// conversa), filtrado pelo começo de cada palavra do nome e depois pelo meio, sem acentos. A
// escolha põe @Nome no campo e guarda o nome e o id no envio (mencoes). Na edição, não.
let sugestao = null // { campo, lista, inicio, fim, itens, ativo }

function fecharSugestoes () {
  sugestao = null
  for (const id of ['sugestoes-rapidas', 'sugestoes-mencao']) {
    const lista = document.getElementById(id)
    if (lista) lista.hidden = true
  }
}

function semAcento (texto) {
  return texto.normalize('NFD').replace(/\p{Diacritic}/gu, '').toLocaleLowerCase()
}

function mostrarSugestoes (campo) {
  const antes = campo.value.slice(0, campo.selectionStart)
  const semSelecao = campo.selectionStart === campo.selectionEnd
  const mencao = semSelecao && !editando() && antes.match(/(?:^|\s)@([^\s@]*)$/)
  if (mencao && document.getElementById('sugestoes-mencao')) return mostrarMencoes(campo, antes, mencao[1])
  const lista = document.getElementById('sugestoes-rapidas')
  const achado = semSelecao && antes.match(/(?:^|\s)\/\/([^\s/]*)$/)
  if (!lista || !achado) return fecharSugestoes()
  const termo = achado[1].toLocaleLowerCase()
  const todas = Array.from(document.querySelectorAll('#rapidas-conteudo [data-rapida]'), (li) => ({ rotulo: `//${li.dataset.atalho}`, atalho: li.dataset.atalho, detalhe: li.dataset.texto, texto: li.dataset.texto }))
  const itens = [
    ...todas.filter((r) => r.atalho.startsWith(termo)),
    ...todas.filter((r) => !r.atalho.startsWith(termo) && r.atalho.includes(termo))
  ]
  sugestao = { campo, lista: lista.id, inicio: antes.length - termo.length - 2, fim: campo.selectionStart, itens, ativo: 0 }
  desenharSugestoes(lista)
}

function mostrarMencoes (campo, antes, digitado) {
  const lista = document.getElementById('sugestoes-mencao')
  const fonte = document.getElementById('mencionaveis')
  if (!fonte.dataset.carregado) carregarMencionaveis(fonte, campo)
  const termo = semAcento(digitado)
  const todas = Array.from(fonte.querySelectorAll('[data-mencao]'), (li) => ({
    rotulo: li.dataset.nome,
    detalhe: li.dataset.detalhe,
    texto: `@${li.dataset.nome} `,
    mencao: { nome: li.dataset.nome, id: li.dataset.mencao },
    chave: semAcento(li.dataset.nome)
  }))
  const comeca = (m) => m.chave.split(/\s+/).some((palavra) => palavra.startsWith(termo))
  const itens = [
    ...todas.filter(comeca),
    ...todas.filter((m) => !comeca(m) && m.chave.includes(termo))
  ]
  sugestao = { campo, lista: lista.id, inicio: antes.length - digitado.length - 1, fim: campo.selectionStart, itens, ativo: 0 }
  desenharSugestoes(lista, fonte.dataset.carregado === 'carregando' ? lista.dataset.carregando : lista.dataset.vazio)
}

// Uma vez por conversa (o #mencionaveis vem vazio com ela); na falha, tenta de novo no próximo @.
function carregarMencionaveis (fonte, campo) {
  fonte.dataset.carregado = 'carregando'
  fetch(fonte.dataset.carregar, { credentials: 'same-origin' })
    .then((resposta) => {
      if (!resposta.ok) throw new Error(resposta.status)
      return resposta.text()
    })
    .then((html) => {
      fonte.innerHTML = html
      fonte.dataset.carregado = 'sim'
    })
    .catch(() => { delete fonte.dataset.carregado })
    .finally(() => {
      if (sugestao?.lista === 'sugestoes-mencao' && sugestao.campo === campo && fonte.isConnected) mostrarSugestoes(campo)
    })
}

function desenharSugestoes (lista, vazioTexto = lista.dataset.vazio) {
  lista.replaceChildren()
  if (!sugestao.itens.length) {
    const vazio = document.createElement('li')
    vazio.className = 'px-3 py-2 text-sm text-muted'
    vazio.textContent = vazioTexto
    lista.append(vazio)
  }
  sugestao.itens.forEach((item, i) => {
    const opcao = document.createElement('li')
    opcao.setAttribute('role', 'option')
    opcao.setAttribute('aria-selected', String(i === sugestao.ativo))
    opcao.className = `flex cursor-pointer flex-col rounded px-3 py-2 ${i === sugestao.ativo ? 'bg-primary-subtle' : 'hover:bg-surface-raised'}`
    const rotulo = document.createElement('span')
    rotulo.className = `${item.mencao ? '' : 'font-mono '}text-sm font-semibold text-primary`
    rotulo.textContent = item.rotulo
    opcao.append(rotulo)
    if (item.detalhe) {
      const detalhe = document.createElement('span')
      detalhe.className = 'truncate text-sm text-muted'
      detalhe.textContent = item.detalhe
      opcao.append(detalhe)
    }
    // mousedown: o campo não perde o foco (nem o cursor) antes da escolha.
    opcao.addEventListener('mousedown', (e) => {
      e.preventDefault()
      usarSugestao(i)
    })
    lista.append(opcao)
  })
  lista.hidden = false
  lista.children[sugestao.ativo]?.scrollIntoView({ block: 'nearest' })
}

function usarSugestao (i) {
  const { campo, inicio, fim, itens } = sugestao
  const item = itens[i]
  fecharSugestoes()
  if (!item) return
  campo.setRangeText(item.texto, inicio, fim, 'end')
  if (item.mencao) guardarMencao(campo.form, item.mencao)
  ajustarAltura(campo)
  guardarRascunho(campo)
  campo.focus()
}

function guardarMencao (form, mencao) {
  const campo = form?.querySelector('[data-mencoes]')
  if (!campo) return
  let escolhidas = []
  try {
    escolhidas = JSON.parse(campo.value || '[]')
  } catch {}
  if (!escolhidas.some((m) => m.nome === mencao.nome && m.id === mencao.id)) escolhidas.push(mencao)
  campo.value = JSON.stringify(escolhidas)
}

document.addEventListener('input', (e) => {
  if (e.target.matches?.('[data-envia-com-enter]')) mostrarSugestoes(e.target)
})
document.addEventListener('click', (e) => {
  if (e.target.matches?.('[data-envia-com-enter]')) mostrarSugestoes(e.target)
  else if (sugestao && !e.target.closest?.('#sugestoes-rapidas, #sugestoes-mencao')) fecharSugestoes()
})
document.addEventListener('focusout', (e) => {
  if (sugestao && e.target === sugestao.campo) fecharSugestoes()
})
// Na fase de captura: antes do Enter que envia e do Esc que desiste da resposta.
document.addEventListener('keydown', (e) => {
  if (!sugestao || e.target !== sugestao.campo || e.isComposing) return
  const n = sugestao.itens.length
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    if (!n) return
    sugestao.ativo = (sugestao.ativo + (e.key === 'ArrowDown' ? 1 : n - 1)) % n
    desenharSugestoes(document.getElementById(sugestao.lista))
  } else if ((e.key === 'Enter' && !e.shiftKey) || e.key === 'Tab') {
    if (!n) return fecharSugestoes()
    usarSugestao(sugestao.ativo)
  } else if (e.key === 'Escape') {
    fecharSugestoes()
  } else {
    return
  }
  e.preventDefault()
  e.stopPropagation()
}, true)

// A janela das mensagens rápidas: o Editar de cada uma preenche o formulário; Cancelar a edição
// (o reset) volta ao formulário de criar.
document.addEventListener('click', (e) => {
  const editar = e.target.closest?.('[data-edita-rapida]')
  if (!editar) return
  const item = editar.closest('[data-rapida]')
  const form = document.querySelector('[data-rapida-form]')
  form.elements.id.value = item.dataset.id
  form.elements.atalho.value = item.dataset.atalho
  form.elements.texto.value = item.dataset.texto
  form.querySelector('[data-cancela-edicao]').hidden = false
  form.elements.atalho.focus()
})
function limparFormRapida (form) {
  form.elements.id.value = ''
  form.elements.atalho.value = ''
  form.elements.texto.value = ''
  form.querySelector('[data-cancela-edicao]').hidden = true
}
document.addEventListener('reset', (e) => {
  const form = e.target
  // O reset volta aos valores do HTML: depois de um erro na edição, eles são os da edição.
  if (form.matches?.('[data-rapida-form]')) setTimeout(() => limparFormRapida(form))
})
// Fechar a janela (o X, o fundo ou Esc) descarta o que não foi salvo: some o aviso ("salva",
// o erro) e o formulário volta vazio, fora da edição. O "close" do <dialog> não sobe: na captura.
document.addEventListener('close', (e) => {
  if (e.target.id !== 'rapidas') return
  e.target.querySelectorAll('[data-rapida-aviso]').forEach((aviso) => aviso.remove())
  const form = e.target.querySelector('[data-rapida-form]')
  if (form) limparFormRapida(form)
}, true)

// A janela das etiquetas: depois de criar, mudar ou apagar uma (data-etiquetas-mudaram), fechar
// recarrega a página, para o filtro das abas, a lista e o painel mostrarem as etiquetas de agora.
// Sem mudança, fechar só tira o aviso e, no meio de criar ou editar uma (data-volta), volta à lista.
document.addEventListener('htmx:afterSwap', (e) => {
  if (e.detail.target?.id !== 'etiquetas-conteudo') return
  const janela = document.getElementById('etiquetas')
  if (janela?.querySelector('[data-etiquetas-mudaram]')) janela.dataset.mudou = '1'
})
document.addEventListener('close', (e) => {
  if (e.target.id !== 'etiquetas') return
  if (e.target.dataset.mudou) return location.reload()
  e.target.querySelectorAll('[data-etiqueta-aviso]').forEach((aviso) => aviso.remove())
  const edicao = e.target.querySelector('[data-volta]')
  if (edicao) htmx.ajax('GET', edicao.dataset.volta, { target: edicao, swap: 'outerHTML' })
}, true)

// Encaminhar (WhatsApp): o campo da janela filtra as conversas pelo nome ou número; as marcadas
// continuam marcadas mesmo escondidas. O mesmo filtra os participantes do grupo no painel.
// Um telefone digitado (+55 11 9…, (11) 9…) vale pelos dígitos, como quer que a tela o mostre.
function filtrarConversas (campo) {
  const termo = campo.value.trim().toLocaleLowerCase()
  const digitos = /^[\d\s()+.-]+$/.test(termo) ? termo.replace(/\D/g, '') : ''
  // A lista de `data-filtra-lista` (os participantes e os contatos para o grupo) ou, na janela
  // Encaminhar, as conversas do formulário.
  const area = document.getElementById(campo.dataset.filtraLista) || campo.form
  area.querySelectorAll('li[data-nome]').forEach((item) => {
    const nome = item.dataset.nome.toLocaleLowerCase()
    const acha = nome.includes(termo) || (digitos && nome.replace(/\D/g, '').includes(digitos))
    item.hidden = Boolean(termo) && !acha
  })
}

document.addEventListener('input', (e) => {
  if (e.target.matches?.('[data-filtra-conversas]')) filtrarConversas(e.target)
})

// O Enter no filtro não encaminha (só o botão).
document.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && e.target.matches?.('[data-filtra-conversas]')) e.preventDefault()
})

// Esc no campo de escrever desiste da resposta (ou da edição).
document.addEventListener('keydown', (e) => {
  if (e.key !== 'Escape' || !e.target.matches?.('[data-envia-com-enter]')) return
  if (editando()) limparEdicao({ limparCampo: true })
  else limparResposta()
})

// Encaminhar sem ninguém marcado não envia.
document.addEventListener('submit', (e) => {
  const form = e.target
  if (form.matches?.('[data-encaminhar-form]') && !form.querySelector('input[type=checkbox]:checked')) e.preventDefault()
})

// O botão do painel lateral (os dados da conversa), à direita da lupa no topo, alterna como o do
// menu da esquerda: fechado, pede o painel (o hx-get dele, como o nome da conversa); aberto, só o
// esconde. O aria-expanded acompanha o painel (aberto pelo botão, pelo nome ou fechado pelo Esc).
function marcarPainel () {
  const painel = document.getElementById('painel')
  document.querySelector('[data-alterna-painel]')?.setAttribute('aria-expanded', String(!!painel && !painel.hidden))
}
document.addEventListener('htmx:confirm', (e) => {
  const painel = document.getElementById('painel')
  if (!e.detail.elt.matches?.('[data-alterna-painel]') || !painel || painel.hidden) return
  e.preventDefault()
  painel.hidden = true
  marcarPainel()
})
document.addEventListener('htmx:afterSettle', marcarPainel)

// Trocar a foto do grupo (o painel): o arquivo escolhido abre a janela de ajuste, com a foto
// cobrindo o quadrado (o círculo é o que o WhatsApp mostra). Arrastar move; a roda do mouse (pelo
// ponto do cursor), a barra e as teclas + - dão zoom (até 4×); as setas movem. A foto nunca deixa
// sobrar espaço vazio. "Usar a foto" manda o recorte quadrado (640 px, JPEG) no lugar do arquivo;
// Cancelar, o Esc ou fechar a janela desistem.
const RECORTE_LADO = 640
const RECORTE_ZOOM_MAX = 4
const recorte = {}

function recorteMostrar () {
  const r = recorte
  const escala = r.base * r.zoom
  r.x = Math.min(0, Math.max(r.lado - r.img.naturalWidth * escala, r.x))
  r.y = Math.min(0, Math.max(r.lado - r.img.naturalHeight * escala, r.y))
  r.img.style.transform = `translate(${r.x}px, ${r.y}px) scale(${escala})`
  r.barra.value = r.zoom
}

// Muda o zoom mantendo parado o ponto (px, py) do quadrado; sem ponto, o centro.
function recorteZoom (zoom, px = recorte.lado / 2, py = recorte.lado / 2) {
  const r = recorte
  const novo = Math.min(RECORTE_ZOOM_MAX, Math.max(1, zoom))
  r.x = px - (px - r.x) * novo / r.zoom
  r.y = py - (py - r.y) * novo / r.zoom
  r.zoom = novo
  recorteMostrar()
}

document.addEventListener('change', (e) => {
  const campo = e.target.closest?.('[data-recorta-foto]')
  if (!campo?.files.length) return
  const janela = campo.form.querySelector('[data-recorte]')
  const img = janela.querySelector('[data-recorte-img]')
  Object.assign(recorte, { campo, janela, img, area: janela.querySelector('[data-recorte-area]'), barra: janela.querySelector('[data-recorte-zoom]'), usou: false })
  URL.revokeObjectURL(img.src)
  img.style.transform = 'scale(0)'
  img.onload = () => {
    const r = recorte
    r.lado = r.area.clientWidth
    r.base = Math.max(r.lado / img.naturalWidth, r.lado / img.naturalHeight)
    r.zoom = 1
    r.x = (r.lado - img.naturalWidth * r.base) / 2
    r.y = (r.lado - img.naturalHeight * r.base) / 2
    recorteMostrar()
  }
  img.src = URL.createObjectURL(campo.files[0])
  janela.showModal()
  recorte.area.focus()
})

document.addEventListener('pointerdown', (e) => {
  const area = e.target.closest?.('[data-recorte-area]')
  if (!area || e.button !== 0) return
  area.setPointerCapture(e.pointerId)
  recorte.arrasto = { px: e.clientX, py: e.clientY, x: recorte.x, y: recorte.y }
})
document.addEventListener('pointermove', (e) => {
  const a = recorte.arrasto
  if (!a || !e.target.closest?.('[data-recorte-area]')) return
  recorte.x = a.x + e.clientX - a.px
  recorte.y = a.y + e.clientY - a.py
  recorteMostrar()
})
document.addEventListener('pointerup', () => { recorte.arrasto = null })
document.addEventListener('pointercancel', () => { recorte.arrasto = null })

document.addEventListener('wheel', (e) => {
  const area = e.target.closest?.('[data-recorte-area]')
  if (!area) return
  e.preventDefault()
  const caixa = area.getBoundingClientRect()
  recorteZoom(recorte.zoom * Math.exp(-e.deltaY * 0.0015), e.clientX - caixa.left, e.clientY - caixa.top)
}, { passive: false })

document.addEventListener('input', (e) => {
  if (e.target.matches?.('[data-recorte-zoom]')) recorteZoom(Number(e.target.value))
})

document.addEventListener('keydown', (e) => {
  if (!e.target.matches?.('[data-recorte-area]')) return
  const passo = { ArrowLeft: [10, 0], ArrowRight: [-10, 0], ArrowUp: [0, 10], ArrowDown: [0, -10] }[e.key]
  if (passo) {
    recorte.x += passo[0]
    recorte.y += passo[1]
    recorteMostrar()
  } else if (e.key === '+' || e.key === '=') {
    recorteZoom(recorte.zoom * 1.2)
  } else if (e.key === '-') {
    recorteZoom(recorte.zoom / 1.2)
  } else {
    return
  }
  e.preventDefault()
})

document.addEventListener('click', (e) => {
  if (e.target.closest?.('[data-recorte-cancela]')) {
    recorte.janela.close()
    return
  }
  if (!e.target.closest?.('[data-recorte-usa]')) return
  const r = recorte
  const escala = r.base * r.zoom
  const tela = document.createElement('canvas')
  tela.width = tela.height = Math.min(RECORTE_LADO, Math.round(r.lado / escala))
  tela.getContext('2d').drawImage(r.img, -r.x / escala, -r.y / escala, r.lado / escala, r.lado / escala, 0, 0, tela.width, tela.height)
  tela.toBlob((blob) => {
    const arquivos = new DataTransfer()
    arquivos.items.add(new File([blob], 'foto.jpg', { type: 'image/jpeg' }))
    r.campo.files = arquivos.files
    r.usou = true
    r.janela.close()
    r.campo.form.requestSubmit()
  }, 'image/jpeg', 0.9)
})

// Fechada sem "Usar a foto" (Cancelar, Esc): o arquivo escolhido sai, para escolher de novo.
document.addEventListener('close', (e) => {
  if (!e.target.matches?.('[data-recorte]')) return
  if (!recorte.usou) recorte.campo.value = ''
  URL.revokeObjectURL(recorte.img.src)
}, true)

// Copiar o número no painel: o ícone vira o tique por 2 segundos.
document.addEventListener('click', async (e) => {
  const botao = e.target.closest?.('[data-copia-texto]')
  if (!botao) return
  try {
    await navigator.clipboard.writeText(botao.dataset.copiaTexto)
  } catch {
    return // sem permissão (ou sem HTTPS): o número continua à vista para copiar
  }
  const [icone, feito] = [botao.querySelector('[data-copia-icone]'), botao.querySelector('[data-copia-feito]')]
  icone.hidden = true
  feito.hidden = false
  setTimeout(() => { icone.hidden = false; feito.hidden = true }, 2000)
})

// O Esc também fecha o painel, menos com o foco num campo (no de escrever, o Esc desiste da
// resposta), numa janela ou num menu, que fecham antes. Com o foco no painel, ele volta ao nome
// da conversa no topo.
document.addEventListener('keydown', (e) => {
  const painel = document.getElementById('painel')
  if (e.key !== 'Escape' || e.defaultPrevented || !painel || painel.hidden) return
  if (e.target.closest?.('input, textarea, select, [contenteditable], dialog, details[data-menu]')) return
  const dentro = painel.contains(e.target)
  painel.hidden = true
  marcarPainel()
  if (dentro) document.querySelector('#conversa [hx-get$="/dados"]')?.focus()
})

// Os dados que se editam no painel (o nome, o cliente, o nome e a descrição do grupo): o lápis
// troca o texto pelo formulário, com o cursor no campo (no fim do texto, para continuar dele);
// Cancelar ou Esc voltam ao texto, com o valor de antes.
function editarCampo (campo, editando) {
  const form = campo.querySelector('form')
  campo.querySelector('[data-campo-ver]').hidden = editando
  form.hidden = !editando
  if (editando) {
    const el = form.querySelector('input:not([type=hidden]), select, textarea')
    el?.focus()
    if (el?.type === 'text' || el?.type === 'textarea') el.setSelectionRange(el.value.length, el.value.length)
  } else {
    form.reset()
    campo.querySelector('[data-edita-campo]').focus()
  }
}
document.addEventListener('click', (e) => {
  const botao = e.target.closest?.('[data-edita-campo], [data-cancela-campo]')
  if (botao) editarCampo(botao.closest('[data-campo]'), botao.matches('[data-edita-campo]'))
})
document.addEventListener('keydown', (e) => {
  const campo = e.key === 'Escape' && e.target.closest?.('[data-campo] form')?.closest('[data-campo]')
  if (!campo) return
  e.preventDefault()
  editarCampo(campo, false)
})

// Escolher contatos para o grupo (o novo e o Adicionar do painel, contact_picker): o clique põe o
// número no campo dos números (junto com os digitados) ou tira, se já estava; os que estão no
// campo ficam marcados. A lista continua aberta, com a busca limpa, para escolher o próximo.
function numerosDoCampo (campo) {
  return campo.value.split(/[,;\n]+/).map((n) => n.trim()).filter(Boolean)
}
function marcarEscolhidos (seletor) {
  seletor.querySelectorAll('button[data-poe-numero]').forEach((botao) => {
    const campo = document.getElementById(botao.dataset.poeNumero)
    const tem = numerosDoCampo(campo).some((n) => n.replace(/\D/g, '') === botao.value)
    botao.setAttribute('aria-pressed', String(tem))
  })
}
function limparBusca (seletor) {
  const filtro = seletor.querySelector('[data-filtra-conversas]')
  filtro.value = ''
  filtrarConversas(filtro)
  filtro.focus()
}
document.addEventListener('click', (e) => {
  const botao = e.target.closest?.('button[data-poe-numero]')
  if (!botao) return
  const campo = document.getElementById(botao.dataset.poeNumero)
  const numeros = numerosDoCampo(campo)
  const resto = numeros.filter((n) => n.replace(/\D/g, '') !== botao.value)
  if (resto.length === numeros.length) resto.push(botao.value)
  campo.value = resto.join(', ')
  const seletor = botao.closest('[data-escolhe-contato]')
  marcarEscolhidos(seletor)
  limparBusca(seletor)
})
document.addEventListener('toggle', (e) => {
  if (!e.target.matches?.('details[data-escolhe-contato]') || !e.target.open) return
  marcarEscolhidos(e.target)
  limparBusca(e.target)
}, true)
// Na busca, o Enter escolhe o primeiro que aparece; o Esc fecha só a lista (o app.js), não a janela
// (na captura: antes do app.js fechar a lista).
document.addEventListener('keydown', (e) => {
  const seletor = e.target.closest?.('details[data-escolhe-contato][open]')
  if (!seletor) return
  if (e.key === 'Escape') e.preventDefault()
  if (e.key === 'Enter' && e.target.matches('[data-filtra-conversas]')) {
    const primeiro = [...seletor.querySelectorAll('li[data-nome]')].find((li) => !li.hidden)
    primeiro?.querySelector('button').click()
  }
}, true)

// A foto do grupo novo: a escolhida aparece no círculo.
document.addEventListener('change', (e) => {
  if (!e.target.matches?.('[data-mostra-foto]')) return
  const previa = e.target.closest('label').querySelector('[data-previa-foto]')
  if (previa.src) URL.revokeObjectURL(previa.src)
  const arquivo = e.target.files[0]
  previa.hidden = !arquivo
  if (arquivo) previa.src = URL.createObjectURL(arquivo)
  else previa.removeAttribute('src')
})

// Sem texto, sem arquivo e sem áudio gravado, não envia. Só o texto (sem editar): vai pela fila
// abaixo, sem o pedido do formulário (o stopPropagation para o htmx, que não olha o preventDefault).
document.addEventListener('submit', (e) => {
  const form = e.target
  if (form.id !== 'escrever') return
  const texto = form.querySelector('[data-envia-com-enter]')
  const arquivos = form.querySelector('[data-anexos-entrada]')
  const gravado = form.querySelector('[data-gravacao]')
  if (!texto?.value.trim() && !arquivos?.files.length && !gravado?.files.length) {
    e.preventDefault()
  } else if (texto?.value.trim() && !arquivos?.files.length && !gravado?.files.length && !editando()) {
    e.preventDefault()
    e.stopPropagation()
    enfileirarTexto(form)
  }
}, true)

// O texto sai sem esperar o servidor (como no WhatsApp): o campo fica limpo na hora e a mensagem
// aparece no fim da conversa com o relógio (o #balao-enviando, sending_bubble()), até a resposta
// do envio trocar o #mensagens com a de verdade. Os textos seguidos saem um por vez, na ordem
// (envios), também depois de trocar de conversa no meio (aí a resposta não troca nada). Os
// pedidos saem do #envios, fora do #conversa que se troca, só com os valores guardados no Enter:
// o que se escreve ou escolhe depois não vai junto. No erro, o balão sai e o texto volta ao campo
// (ou ao rascunho da conversa, se a pessoa foi para outra); o 422 mostra o aviso na conversa.
const envios = [] // { url, valores, balao, troca }
let emEnvio = null

function enfileirarTexto (form) {
  const campo = form.querySelector('[data-envia-com-enter]')
  const valores = {}
  for (const nome of ['csrf_token', 'texto', 'responde', 'filtro', 'ordem', 'mencoes']) valores[nome] = form.elements[nome]?.value ?? ''
  const balao = document.getElementById('balao-enviando').content.firstElementChild.cloneNode(true)
  balao.querySelector('[data-texto]').textContent = valores.texto.trim()
  balao.querySelector('[data-hora]').textContent = new Date().toLocaleTimeString(document.documentElement.lang || undefined, { hour: '2-digit', minute: '2-digit' })
  envios.push({ url: form.getAttribute('action'), valores, balao, troca: false })
  campo.value = ''
  // Quem foi marcado vai com este texto, não com o próximo envio.
  const mencoes = form.querySelector('[data-mencoes]')
  if (mencoes) mencoes.value = ''
  guardarRascunho(campo)
  ajustarAltura(campo)
  limparResposta()
  colocarEnviando()
  rolarAteOFim()
  enviarProximo()
}

// Os balões dos textos da conversa aberta que ainda vão, no fim do #mensagens (o novo, depois de
// cada troca). `proprio`: o desta resposta, que já veio de verdade.
function colocarEnviando (proprio = null) {
  const mensagens = document.getElementById('mensagens')
  const aberta = document.getElementById('escrever')?.getAttribute('action')
  if (!mensagens) return
  for (const item of envios) {
    if (item === proprio || item.url !== aberta || item.balao.parentElement === mensagens) continue
    // Seguido de outra nossa, encaixado nela (balao-seguinte, como os do servidor).
    const primeiro = !mensagens.lastElementChild?.classList.contains('self-end')
    item.balao.classList.toggle('mt-1.5', primeiro)
    item.balao.classList.toggle('balao-seguinte', !primeiro)
    mensagens.append(item.balao)
  }
}

function enviarProximo () {
  if (emEnvio || !envios.length) return
  emEnvio = envios[0]
  let fonte = document.getElementById('envios')
  if (!fonte) {
    fonte = document.createElement('span')
    fonte.id = 'envios'
    fonte.hidden = true
    document.body.append(fonte)
  }
  emEnvio.troca = document.getElementById('escrever')?.getAttribute('action') === emEnvio.url
  htmx.ajax('POST', emEnvio.url, {
    source: fonte,
    target: emEnvio.troca ? '#mensagens' : fonte,
    select: '#mensagens',
    swap: emEnvio.troca ? 'outerHTML' : 'none',
    values: emEnvio.valores
  }).catch(() => {})
}

// Enquanto o texto da conversa aberta vai, a atualização das mensagens espera: a resposta do envio
// já traz tudo até ele, e no meio a mensagem apareceria duas vezes (a de verdade e o balão).
document.addEventListener('htmx:beforeRequest', (e) => {
  if (emEnvio?.troca && e.detail.elt?.matches?.('#mensagens > [data-so-visivel]')) e.preventDefault()
})

// A resposta do envio (no #envios ou, se ele saiu da tela, no body): o próximo da fila.
document.addEventListener('htmx:afterRequest', (e) => {
  if (e.detail.requestConfig?.elt?.id !== 'envios' || !emEnvio) return
  const item = emEnvio
  emEnvio = null
  envios.splice(envios.indexOf(item), 1)
  if (e.detail.xhr.status !== 200) devolverTexto(item)
  setTimeout(enviarProximo)
})

function devolverTexto (item) {
  item.balao.remove()
  const juntar = (agora) => (agora.trim() ? `${item.valores.texto}\n${agora}` : item.valores.texto)
  const campo = document.querySelector('[data-envia-com-enter]')
  if (campo && !editando() && campo.form.getAttribute('action') === item.url) {
    campo.value = juntar(campo.value)
    // Quem estava marcado volta com o texto.
    try {
      for (const mencao of JSON.parse(item.valores.mencoes || '[]')) guardarMencao(campo.form, mencao)
    } catch {}
    ajustarAltura(campo)
    guardarRascunho(campo)
    return
  }
  try { sessionStorage.setItem(RASCUNHO + item.url, juntar(lerRascunhoDe(item.url))) } catch {}
  marcarRascunhos()
}

// O progresso do envio dos arquivos.
document.addEventListener('htmx:xhr:progress', (e) => {
  const form = e.detail.elt
  if (form?.id !== 'escrever' || !e.detail.lengthComputable) return
  if (!form.querySelector('[data-anexos-entrada]')?.files.length) return
  const progresso = document.getElementById('progresso')
  progresso.hidden = false
  progresso.textContent = `${Math.round((e.detail.loaded / e.detail.total) * 100)}%`
})

// Antes da troca: onde estava a rolagem. O erro do envio (422, 507) também troca, para aparecer.
const rolagem = {}
document.addEventListener('htmx:beforeSwap', (e) => {
  const alvo = e.detail.target
  if (!alvo) return
  // O erro da janela das mensagens rápidas (atalho repetido, por exemplo) e o da das etiquetas
  // (nome repetido) aparecem nelas.
  // A das etiquetas também quando a etiqueta sumiu ou a pessoa deixou de ser responsável (404, 403).
  const status = e.detail.xhr.status
  if ((alvo.id === 'rapidas-conteudo' && status === 422) ||
      (alvo.id === 'etiquetas-conteudo' && [403, 404, 422].includes(status))) {
    e.detail.shouldSwap = true
    e.detail.isError = false
  }
  if (alvo.id === 'mensagens') {
    // A resposta de um pedido feito antes de outra troca do #mensagens (a atualização que chega
    // depois das anteriores carregadas, ou o contrário): a tela já tem um #mensagens mais novo.
    if (!alvo.isConnected) {
      e.detail.shouldSwap = false
      return
    }
    rolagem.noFim = fim.indo || noFimDaConversa(alvo)
    // A linha das não lidas só vem ao abrir a conversa: a troca a traz de volta (htmx:afterSwap).
    const linha = alvo.querySelector(':scope > [data-linha-novas]')
    rolagem.linhaNova = linha ? { linha, antes: linha.nextElementSibling?.id } : null
    rolagem.mensagens = alvo.scrollTop
    // As anteriores carregadas: a mensagem que estava no topo fica no mesmo lugar da tela.
    const primeira = e.detail.requestConfig?.elt?.hasAttribute('data-anteriores') && baloes(alvo)[0]
    rolagem.ancora = primeira ? { id: primeira.id, topo: primeira.getBoundingClientRect().top } : null
    if ([422, 507].includes(e.detail.xhr.status)) {
      e.detail.shouldSwap = true
      e.detail.isError = false
    }
  }
  const lista = document.querySelector('[data-mantem-rolagem]')
  if (lista) rolagem.lista = lista.scrollTop
})

document.addEventListener('htmx:afterSwap', (e) => {
  const lista = document.querySelector('[data-mantem-rolagem]')
  if (lista && rolagem.lista !== undefined) lista.scrollTop = rolagem.lista
  if (e.detail.target?.id !== 'mensagens') return
  const mensagens = document.getElementById('mensagens')
  devolverLinhaNova(mensagens)
  // Os textos que ainda vão continuam no fim (menos o desta resposta, que já veio de verdade).
  const envio = e.detail.requestConfig?.elt?.id === 'envios'
  colocarEnviando(envio ? emEnvio : null)
  // Quem mandou a mensagem vai ao fim; quem lia mais acima continua onde estava.
  const enviou = envio || ['escrever', 'form-localizacao', 'form-contato', 'form-gif'].includes(e.detail.requestConfig?.elt?.id)
  // Quem estava no fim (as que faltavam ao abrir chegaram acima) continua no fim.
  const ancora = rolagem.ancora && document.getElementById(rolagem.ancora.id)
  if (enviou || rolagem.noFim) rolarAteOFim()
  else if (ancora) mensagens.scrollTop = ancora.getBoundingClientRect().top - rolagem.ancora.topo
  else if (mensagens) mensagens.scrollTop = rolagem.mensagens
  rolagem.ancora = null
  atualizarBotaoDoFim()
  carregarAnteriores()

  seguirAsFotos(mensagens)
  observarMensagens()
})

// Enviada: o campo e os arquivos ficam limpos (no erro, continuam lá).
document.addEventListener('htmx:afterRequest', (e) => {
  const form = e.detail.elt
  if (form?.id !== 'escrever') return
  const progresso = document.getElementById('progresso')
  if (progresso) progresso.hidden = true
  // O áudio gravado sai do formulário também no erro (que aparece na conversa): senão iria de
  // novo com o próximo texto.
  const gravado = form.querySelector('[data-gravacao]')
  if (gravado) gravado.value = ''
  if (!e.detail.successful) return
  // A edição enviada devolve o rascunho ao campo; o texto enviado era o rascunho.
  const editou = editando()
  form.reset()
  limparResposta()
  limparEdicao()
  // Quem foi marcado saiu com o texto (na edição, continua com o rascunho que volta ao campo).
  const mencoes = form.querySelector('[data-mencoes]')
  if (mencoes && !editou) mencoes.value = ''

  const entrada = form.querySelector('[data-anexos-entrada]')
  if (entrada) mostrarAnexos(entrada)
  const campo = form.querySelector('[data-envia-com-enter]')
  if (campo) {
    if (editou) campo.value = lerRascunho(form)
    else guardarRascunho(campo)
    ajustarAltura(campo)
    campo.focus()
  }
})

// Na abertura, as fotos também empurram a conversa: fica no fim depois que carregam.
window.addEventListener('load', seguirOFim)

// A busca na conversa aberta (chat_search, no topo dela: whatsapp/_macros.html). A lupa abre o
// campo; o X e o Esc fecham e limpam. Os resultados (#achadas-conversa) somem ao clicar fora ou
// numa mensagem achada e voltam ao clicar no campo. A mensagem achada que está na tela é levada
// ao meio dela e pisca; a que não está faz a conversa mostrar desde um pouco antes dela
// (data-carregar: o `anteriores`, como subir até o topo) e depois vai até ela.
function fecharBusca (caixa) {
  if (!caixa) return
  const abre = caixa.querySelector('[data-abre-busca]')
  caixa.querySelector('#busca-conversa').value = ''
  caixa.querySelector('#achadas-conversa').replaceChildren()
  caixa.querySelector('[data-campo-busca]').hidden = true
  caixa.querySelector('[data-fecha-busca]').hidden = true
  abre.hidden = false
  abre.setAttribute('aria-expanded', 'false')
  abre.focus()
}

function destacarMensagem (balao) {
  balao.scrollIntoView({ block: 'center' })
  balao.classList.add('ring-2', 'ring-primary')
  setTimeout(() => balao.classList.remove('ring-2', 'ring-primary'), 2000)
}

function irParaMensagem (link) {
  document.getElementById('achadas-conversa').hidden = true
  const id = link.dataset.irMensagem
  const balao = document.getElementById(id)
  if (balao?.closest('#mensagens')) {
    destacarMensagem(balao)
    return
  }
  htmx.ajax('GET', link.dataset.carregar, { target: '#mensagens', select: '#mensagens', swap: 'outerHTML' }).then(() => {
    const achado = document.getElementById(id)
    if (achado) destacarMensagem(achado)
  })
}

document.addEventListener('click', (e) => {
  const caixa = document.querySelector('[data-busca-conversa]')
  if (!caixa) return
  const abre = e.target.closest('[data-abre-busca]')
  if (abre) {
    abre.hidden = true
    abre.setAttribute('aria-expanded', 'true')
    caixa.querySelector('[data-campo-busca]').hidden = false
    caixa.querySelector('[data-fecha-busca]').hidden = false
    caixa.querySelector('#busca-conversa').focus()
    return
  }
  if (e.target.closest('[data-fecha-busca]')) {
    fecharBusca(caixa)
    return
  }
  const achada = e.target.closest('[data-ir-mensagem]')
  if (achada) {
    e.preventDefault()
    irParaMensagem(achada)
    return
  }
  if (caixa.contains(e.target)) return
  // Fora da busca: os resultados somem; com o campo vazio, a busca fecha (volta a ser a lupa).
  caixa.querySelector('#achadas-conversa').hidden = true
  if (!caixa.querySelector('[data-campo-busca]').hidden && !caixa.querySelector('#busca-conversa').value) fecharBusca(caixa)
})

document.addEventListener('focusin', (e) => {
  if (e.target.id === 'busca-conversa') document.getElementById('achadas-conversa').hidden = false
})

// A resposta que chega com a busca já fechada (o X logo depois de digitar) não aparece.
document.addEventListener('htmx:afterSwap', (e) => {
  const achadas = e.detail.target
  if (achadas?.id !== 'achadas-conversa') return
  if (achadas.closest('[data-busca-conversa]').querySelector('[data-campo-busca]').hidden) achadas.replaceChildren()
  else achadas.hidden = false
})

// Na captura: o Esc da busca não chega aos outros (fechar o painel lateral, desistir da resposta).
document.addEventListener('keydown', (e) => {
  if (e.key !== 'Escape' || e.target.id !== 'busca-conversa') return
  e.preventDefault()
  e.stopPropagation()
  fecharBusca(e.target.closest('[data-busca-conversa]'))
}, true)

// Áudio: continua tocando ao enviar, ao chegar mensagem e ao trocar de conversa. Antes de cada troca
// (no fim do arquivo: depois dos outros htmx:beforeSwap, que decidem se ela acontece; e a troca da
// pré-carga), o que está tocando vai para o #audio-tocando (audio_dock(), fora do que se troca), e
// os pausados no meio ficam guardados (audiosGuardados). Logo depois da troca (htmx:afterSwap,
// antes de a tela se redesenhar), o que vem com o mesmo id (audio-<mensagem>) no #mensagens novo dá
// lugar ao guardado: o mesmo elemento, tocando ou onde parou. Sem ele (outra conversa), o que toca
// continua no #audio-tocando, que só aparece com um áudio dentro. Não pelo hx-preserve: o htmx o
// move com o moveBefore, e o Chrome deixa os controles do áudio em branco.
// Um áudio ou vídeo por vez (abaixo). A velocidade (data-velocidade: 1×, 1,5×, 2× e
// 0,5×) vale para todos e fica guardada no navegador.
const VELOCIDADES = [1, 1.5, 2, 0.5]
let velocidade = 1
try { velocidade = Number(localStorage.getItem('audio-velocidade')) || 1 } catch {}
let audiosGuardados = []

function guardarAudio (alvo) {
  const tocando = document.getElementById('audio-tocando')
  if (!alvo || !tocando) return
  for (const caixa of alvo.querySelectorAll('[data-audio]')) {
    const audio = caixa.querySelector('audio')
    if (audio.paused) {
      if (audio.currentTime > 0) audiosGuardados.push(caixa)
      continue
    }
    tocando.querySelector('[data-audio]')?.remove()
    tocando.querySelector('[data-audio-de]').textContent = document.getElementById('conversa-titulo')?.textContent ?? ''
    tocando.append(caixa)
  }
}
document.addEventListener('htmx:beforeSwap', (e) => {
  if (e.detail.shouldSwap) guardarAudio(e.detail.target)
})

function devolverAudios () {
  const mensagens = document.getElementById('mensagens')
  for (const caixa of [...audiosGuardados, document.querySelector('#audio-tocando [data-audio]')]) {
    const lugar = caixa && mensagens?.querySelector(`#${caixa.id}`)
    if (lugar && lugar !== caixa) lugar.replaceWith(caixa)
  }
  audiosGuardados = []
}
document.addEventListener('htmx:afterSwap', devolverAudios)

function mostrarVelocidade () {
  const texto = `${velocidade.toLocaleString(document.documentElement.lang || undefined)}×`
  for (const botao of document.querySelectorAll('[data-velocidade]')) botao.textContent = texto
}
document.addEventListener('DOMContentLoaded', mostrarVelocidade)
document.addEventListener('htmx:afterSettle', mostrarVelocidade)

document.addEventListener('click', (e) => {
  if (e.target.closest('[data-velocidade]')) {
    velocidade = VELOCIDADES[(VELOCIDADES.indexOf(velocidade) + 1) % VELOCIDADES.length]
    try { localStorage.setItem('audio-velocidade', velocidade) } catch {}
    for (const audio of document.querySelectorAll('audio')) audio.playbackRate = velocidade
    mostrarVelocidade()
  } else if (e.target.closest('[data-audio-fecha]')) {
    const guardado = document.querySelector('#audio-tocando [data-audio]')
    guardado?.querySelector('audio').pause()
    guardado?.remove()
  }
})

// play e ended não sobem: na captura. Um áudio ou vídeo por vez: o que começa pausa os outros. Os
// GIFs (o <video> mudo, em loop e sem controles) ficam de fora: nem pausam nem são pausados.
const TOCAVEIS = 'audio, video[controls]'
document.addEventListener('play', (e) => {
  if (!e.target.matches?.(TOCAVEIS)) return
  if (e.target.tagName === 'AUDIO') e.target.playbackRate = velocidade
  for (const outro of document.querySelectorAll(TOCAVEIS)) if (outro !== e.target) outro.pause()
}, true)
document.addEventListener('ended', (e) => {
  if (e.target.closest?.('#audio-tocando')) e.target.closest('[data-audio]').remove()
}, true)

// --- chamado novo por cima do chat (tickets/_novo_janela.html) -------------------------------

// O "Novo chamado" do topo (app.html) abre a janela em vez de sair da conversa. Na primeira vez,
// carrega o editor e o chamado.js (data-scripts, um depois do outro: o chamado.js usa o Tiptap) e
// pede o formulário; fechar sem registrar guarda o que foi escrito. Com Ctrl, Shift ou o botão do
// meio, o link segue o caminho normal (a página do chamado novo).
let scriptsDoChamado
function carregarScriptsDoChamado (janela) {
  scriptsDoChamado ??= janela.dataset.scripts.split(' ').reduce((antes, src) => antes.then(() =>
    new Promise((pronto, falhou) => {
      const script = document.createElement('script')
      script.src = src
      script.onload = pronto
      script.onerror = falhou
      document.head.append(script)
    })), Promise.resolve())
  return scriptsDoChamado
}

async function abrirNovoChamado (janela) {
  janela.showModal()
  const corpo = janela.querySelector('#novo-chamado-corpo')
  // No WhatsApp, o formulário traz o cliente da conversa aberta: de outra conversa, um novo.
  const conversa = 'conversaWhatsapp' in janela.dataset
    ? document.getElementById('conversa')?.dataset.conversa ?? ''
    : ''
  if (!corpo.dataset.carregando && (corpo.dataset.conversa ?? conversa) !== conversa) {
    corpo.replaceChildren(janela.querySelector('template[data-novo-vazio]').content.cloneNode(true))
  }
  if (!corpo.querySelector('[data-novo-carregando]') || corpo.dataset.carregando) return
  corpo.dataset.carregando = ''
  corpo.dataset.conversa = conversa
  try {
    await carregarScriptsDoChamado(janela)
    const endereco = janela.dataset.formulario + (conversa ? '&conversa=' + encodeURIComponent(conversa) : '')
    await htmx.ajax('GET', endereco, { target: corpo, swap: 'innerHTML' })
  } catch {
    scriptsDoChamado = undefined
  } finally {
    delete corpo.dataset.carregando
  }
  // Sem o formulário (o script ou o pedido falhou), o aviso; o próximo clique tenta de novo.
  if (corpo.querySelector('[data-novo-carregando]')) {
    janela.close()
    avisar(janela.dataset.erro, { erro: true })
  }
}

document.addEventListener('click', (e) => {
  const link = e.target.closest('a[data-novo-chamado]')
  const janela = document.querySelector('[data-novo-chamado-janela]')
  if (!link || !janela || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return
  e.preventDefault()
  abrirNovoChamado(janela)
})

// Fechar a janela sem registrar descarta o cronômetro do formulário (ele só existe com o chamado);
// o resto do que foi escrito fica. O close não sobe: na captura.
document.addEventListener('close', (e) => {
  if (e.target.matches?.('[data-novo-chamado-janela]')) {
    e.target.querySelector('[data-cronometro-descarta]:not([hidden])')?.click()
  }
}, true)

// O erro do formulário (422) volta para a janela, como na página.
document.addEventListener('htmx:beforeSwap', (e) => {
  if (e.detail.target?.id === 'novo-chamado-corpo' && e.detail.xhr.status === 422) {
    e.detail.shouldSwap = true
    e.detail.isError = false
  }
})

// Registrado (o HX-Trigger do POST): a janela fecha e volta vazia (a próxima pede o formulário de
// novo), e o aviso traz o link do chamado, numa aba nova (a conversa continua aqui).
document.addEventListener('chamado-registrado', (e) => {
  const janela = document.querySelector('[data-novo-chamado-janela]')
  const corpo = janela.querySelector('#novo-chamado-corpo')
  corpo.replaceChildren(janela.querySelector('template[data-novo-vazio]').content.cloneNode(true))
  janela.close()
  htmx.trigger(document.body, 'cronometro') // o cronômetro ligado no formulário aparece no topo
  const aviso = avisar(e.detail.texto, { erro: e.detail.erro })
  const link = document.createElement('a')
  link.href = e.detail.endereco
  link.target = '_blank'
  link.className = 'ml-auto shrink-0 font-medium text-primary hover:underline'
  link.textContent = janela.dataset.abrir
  aviso.querySelector('[data-aviso-texto]').after(link)
})
