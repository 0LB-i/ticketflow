// Grade da lista de implantação (/implantacoes/<id>, web/implementations.py).
//
// - A célula que o servidor recusa (a sessão vencida, um status que outra pessoa apagou) não é
//   trocada pelo HTMX: o aviso de erro do canto mostra o motivo (o texto da resposta) e a célula
//   fica como a pessoa deixou até recarregar a página.
// - A célula de texto cresce com o que se escreve: o <span data-medida> por trás da caixa repete o
//   texto e dá o tamanho dela. Enter salva (sai da caixa, e o HTMX envia no change); Shift+Enter
//   quebra a linha.
// - Na janela de linhas, "Todos os clientes" marca e desmarca todos de uma vez.
// - Na janela de status, a cor livre (a última bolinha) abre a tela de cor do navegador; a cor
//   escolhida vai para o rádio e para a bolinha. O status que já existe (data-salva-sozinho) grava
//   sozinho ao mudar a cor (a livre, ao fechar a tela de cor) ou o nome.
// - Ordem das colunas e dos status (nas janelas): a alça (data-alca-ordem) deixa a linha
//   arrastável; ela anda na lista enquanto se arrasta e, ao soltar, o formulário da lista
//   (data-ordenavel: o id dele) vai com os ids na ordem nova, pelo HTMX, sem fechar a janela.
// - O título de uma coluna ou de uma linha (data-titulo), como no Excel: o clique seleciona
//   (data-selecionada no cabeçalho); o duplo clique troca o nome por uma caixa (Enter ou sair dela
//   grava, Esc desiste); segurar e arrastar (data-mover, só a coluna) a leva para outro lugar, com
//   as células junto, e ao soltar grava a ordem; o botão direito, ou o Delete com ele selecionado,
//   abre o remover (#menu-grade). Tudo vai pelo HTMX e troca só a #grade, sem recarregar a página
//   e sem perder a rolagem; o erro aparece no aviso do canto, como o da célula.
// - Largura da coluna, como no Excel: arrastar a borda direita do cabeçalho (data-redimensiona)
//   muda a largura na hora e, ao soltar, a grava (/colunas/<id>/largura); o duplo clique na borda
//   volta a coluna a acompanhar o conteúdo. A coluna com largura leva data-fixa no cabeçalho e nas
//   células: o texto quebra na largura em vez de esticar a célula.
// - Tamanho da grade, como o zoom do Excel: o − e o + da barra (data-zoom-passo) diminuem e
//   aumentam a tabela, de 50% a 200%, e o número volta a 100%. Vai na variável --zoom-grade da
//   página (a grade troca inteira pelo HTMX e continua do mesmo tamanho) e fica guardado neste
//   navegador, para todas as listas.
function avisarErroDaCelula(e) {
  const grade = e.detail.elt.closest?.('[data-grade]')
  if (!grade) return
  const xhr = e.detail.xhr
  const texto = xhr && xhr.status < 500 && xhr.responseText ? xhr.responseText : grade.dataset.erro
  avisar(texto, { erro: true })
}
document.addEventListener('htmx:responseError', avisarErroDaCelula)
document.addEventListener('htmx:sendError', avisarErroDaCelula)

// A cor livre do status: a cor escolhida na tela de cor vai para o rádio (o valor enviado) e para
// a bolinha, e o rádio fica marcado.
document.addEventListener('input', (e) => {
  if (!e.target.matches('input[data-cor-livre]')) return
  const radio = e.target.parentElement.querySelector('input[type="radio"]')
  radio.value = e.target.value
  radio.checked = true
  e.target.parentElement.querySelector('[data-cor-livre-amostra]').style.background = e.target.value
})

document.addEventListener('change', (e) => {
  const form = e.target.matches('input[data-cor-livre]')
    ? e.target.parentElement.querySelector('input[type="radio"]').form
    : e.target.form
  if (form?.matches('[data-salva-sozinho]')) form.requestSubmit()
})

document.addEventListener('change', (e) => {
  if (!e.target.matches('[data-marca-todos]')) return
  const form = e.target.closest('form')
  for (const caixa of form.querySelectorAll('input[name=clientes]')) caixa.checked = e.target.checked
})

document.addEventListener('input', (e) => {
  if (!e.target.matches('textarea[data-celula-texto]')) return
  e.target.previousElementSibling.textContent = e.target.value + ' '
})

document.addEventListener('keydown', (e) => {
  if (e.key !== 'Enter' || e.shiftKey || e.isComposing) return
  if (!e.target.matches('textarea[data-celula-texto]')) return
  e.preventDefault()
  e.target.blur()
})

const ZOOMS = [50, 67, 75, 80, 90, 100, 110, 125, 150, 175, 200]
const CHAVE_ZOOM = 'tf-implantacao-zoom'
let zoom = 100
try {
  zoom = Number(localStorage.getItem(CHAVE_ZOOM)) || 100
} catch {}
if (!ZOOMS.includes(zoom)) zoom = 100

function aplicarZoom() {
  document.documentElement.style.setProperty('--zoom-grade', String(zoom / 100))
  for (const botao of document.querySelectorAll('[data-zoom-passo]')) {
    const passo = Number(botao.dataset.zoomPasso)
    if (passo === 0) botao.textContent = `${zoom}%`
    else botao.disabled = zoom === ZOOMS[passo < 0 ? 0 : ZOOMS.length - 1]
  }
}
aplicarZoom()

document.addEventListener('click', (e) => {
  const botao = e.target.closest('[data-zoom-passo]')
  if (!botao) return
  const passo = Number(botao.dataset.zoomPasso)
  const i = ZOOMS.indexOf(zoom) + passo
  zoom = passo === 0 ? 100 : ZOOMS[Math.min(ZOOMS.length - 1, Math.max(0, i))]
  try {
    if (zoom === 100) localStorage.removeItem(CHAVE_ZOOM)
    else localStorage.setItem(CHAVE_ZOOM, String(zoom))
  } catch {}
  aplicarZoom()
})

const LARGURA_MIN = 48
const LARGURA_MAX = 800

function fixarColuna(th, largura) {
  const grade = th.closest('[data-grade]')
  const celulas = [th, ...grade.querySelectorAll(`td[data-coluna="${th.dataset.coluna}"]`)]
  for (const el of celulas) el.toggleAttribute('data-fixa', largura !== null)
  th.style.width = th.style.minWidth = largura === null ? '' : `${largura}px`
}

async function gravarLargura(th, largura) {
  const grade = th.closest('[data-grade]')
  const corpo = new FormData()
  corpo.append('csrf_token', document.querySelector('meta[name="csrf"]').content)
  corpo.append('largura', largura === null ? '' : String(largura))
  try {
    const url = `${grade.dataset.url}/colunas/${th.dataset.coluna}/largura`
    const resposta = await fetch(url, { method: 'POST', body: corpo })
    if (!resposta.ok) {
      avisar(resposta.status < 500 ? await resposta.text() : grade.dataset.erro, { erro: true })
    }
  } catch {
    avisar(grade.dataset.erro, { erro: true })
  }
}

document.addEventListener('pointerdown', (e) => {
  const alca = e.target.closest('[data-redimensiona]')
  if (!alca || e.button !== 0) return
  e.preventDefault()
  const th = alca.closest('th')
  const inicio = e.clientX
  const escala = zoom / 100 // a tela mostra a coluna com o zoom; a largura gravada é a sem ele
  const larguraInicial = th.getBoundingClientRect().width / escala
  let largura = null // só grava se a borda se mexeu (um clique solto não muda nada)
  alca.setPointerCapture(e.pointerId)
  const mover = (ev) => {
    const nova = larguraInicial + (ev.clientX - inicio) / escala
    largura = Math.round(Math.min(LARGURA_MAX, Math.max(LARGURA_MIN, nova)))
    fixarColuna(th, largura)
  }
  const soltar = () => {
    alca.removeEventListener('pointermove', mover)
    alca.removeEventListener('pointerup', soltar)
    alca.removeEventListener('pointercancel', soltar)
    if (largura !== null) gravarLargura(th, largura)
  }
  alca.addEventListener('pointermove', mover)
  alca.addEventListener('pointerup', soltar)
  alca.addEventListener('pointercancel', soltar)
})

document.addEventListener('dblclick', (e) => {
  const alca = e.target.closest('[data-redimensiona]')
  if (!alca) return
  const th = alca.closest('th')
  fixarColuna(th, null)
  gravarLargura(th, null)
})

// A grade troca inteira (pelo HTMX) e volta com a mesma rolagem.
let rolagem = null
document.addEventListener('htmx:beforeSwap', () => {
  const area = document.querySelector('[data-rolagem]')
  rolagem = area && { x: area.scrollLeft, y: area.scrollTop }
})
document.addEventListener('htmx:afterSwap', () => {
  const area = document.querySelector('[data-rolagem]')
  if (area && rolagem) area.scrollTo(rolagem.x, rolagem.y)
})

// Envia uma mudança do título (o csrf vem da tabela) e troca a grade pela que volta; depois,
// seleciona de novo o título de `manter` (o id do cabeçalho), se ele ainda existir. Recusada (o
// aviso do canto diz por quê), a grade volta a ser a do servidor: desfaz o nome ou a ordem que
// já se via na tela.
function enviarDaGrade(url, valores, manter) {
  const grade = document.querySelector('[data-grade]')
  const trocar = { target: '#grade', select: '#grade', swap: 'outerHTML' }
  const depois = () => {
    if (grade.isConnected) return htmx.ajax('GET', grade.dataset.url, trocar)
    if (manter) selecionar(document.querySelector(`#${manter} [data-titulo]`))
  }
  const valoresComVolta = { ...valores, volta: 'grade' }
  htmx.ajax('POST', url, { ...trocar, source: grade, values: valoresComVolta }).then(depois, depois)
}

const tituloDe = (alvo) => alvo.closest?.('th')?.querySelector(':scope > [data-titulo]')

let selecionado = null

function selecionar(titulo) {
  selecionado?.closest('th').removeAttribute('data-selecionada')
  selecionado = titulo || null
  if (!titulo) return
  titulo.closest('th').setAttribute('data-selecionada', '')
  titulo.focus({ preventScroll: true })
}

function abrirRemover(titulo, x, y) {
  const menu = document.getElementById('menu-grade')
  const form = menu.querySelector('[data-menu-remover]')
  form.action = titulo.dataset.acao
  menu.querySelector('[data-menu-texto]').textContent = titulo.dataset.confirma
  menu.querySelector('[data-menu-botao]').textContent = titulo.dataset.botao
  menu.showPopover()
  // Junto ao clique (ou abaixo do título), sem passar das bordas da janela.
  const caixa = titulo.getBoundingClientRect()
  const esquerda = Math.min(x ?? caixa.left, window.innerWidth - menu.offsetWidth - 8)
  const topo = Math.min(y ?? caixa.bottom + 4, window.innerHeight - menu.offsetHeight - 8)
  menu.style.left = `${Math.max(8, esquerda)}px`
  menu.style.top = `${Math.max(8, topo)}px`
  menu.querySelector('[data-menu-botao]').focus()
}

document.addEventListener('submit', (e) => {
  if (!e.target.matches('[data-menu-remover]')) return
  e.preventDefault()
  document.getElementById('menu-grade').hidePopover()
  selecionar(null)
  enviarDaGrade(e.target.action, {})
})

// Fechado o remover sem remover, o título continua selecionado (o Delete abre de novo).
document.addEventListener(
  'toggle',
  (e) => {
    if (e.target.id === 'menu-grade' && e.newState === 'closed' && selecionado?.isConnected) {
      selecionado.focus({ preventScroll: true })
    }
  },
  true,
)

document.addEventListener('pointerdown', (e) => {
  if (e.target.closest('#menu-grade, [data-redimensiona], [data-titulo-campo]')) return
  const titulo = tituloDe(e.target)
  if (!titulo) {
    selecionar(null)
    return
  }
  if (e.button === 2) return // o menu do botão direito seleciona
  selecionar(titulo)
  if (e.button === 0 && titulo.hasAttribute('data-mover')) comecarArrasto(titulo, e)
})

document.addEventListener('contextmenu', (e) => {
  const titulo = tituloDe(e.target)
  if (!titulo || e.target.closest('[data-titulo-campo]')) return
  e.preventDefault()
  selecionar(titulo)
  abrirRemover(titulo, e.clientX, e.clientY)
})

document.addEventListener('keydown', (e) => {
  if (e.key !== 'Delete' && e.key !== 'Backspace') return
  if (!selecionado || document.activeElement !== selecionado) return
  e.preventDefault()
  abrirRemover(selecionado)
})

document.addEventListener('dblclick', (e) => {
  const titulo = tituloDe(e.target)
  if (!titulo?.dataset.renomear || e.target.closest('[data-redimensiona], [data-titulo-campo]')) {
    return
  }
  const campo = document.createElement('input')
  campo.type = 'text'
  campo.value = titulo.dataset.nome
  campo.maxLength = titulo.dataset.renomear.includes('/colunas/') ? 60 : 120
  campo.setAttribute('aria-label', titulo.dataset.rotulo)
  campo.setAttribute('data-titulo-campo', '')
  campo.className =
    'w-full min-w-24 rounded border border-primary bg-surface px-1 text-fg select-text focus:outline-none'
  titulo.hidden = true
  titulo.after(campo)
  campo.focus()
  campo.select()
  let feito = false
  const terminar = (gravar) => {
    if (feito) return
    feito = true
    const nome = campo.value.trim()
    campo.remove()
    titulo.hidden = false
    if (gravar && nome && nome !== titulo.dataset.nome) {
      titulo.textContent = nome
      enviarDaGrade(titulo.dataset.renomear, { nome }, titulo.closest('th').id)
    } else {
      selecionar(titulo)
    }
  }
  campo.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      ev.preventDefault()
      terminar(true)
    } else if (ev.key === 'Escape') {
      ev.preventDefault()
      terminar(false)
    }
    ev.stopPropagation() // o Delete escrevendo não remove a coluna
  })
  campo.addEventListener('blur', () => terminar(true))
})

// Arrastar a coluna pelo título: depois de andar uns pixels, ela vai para o lado da coluna que
// está sob o ponteiro, com as células de cada linha junto; ao soltar, grava a ordem nova.
function comecarArrasto(titulo, e) {
  const th = titulo.closest('th')
  const cabecalho = th.parentElement
  const grade = th.closest('[data-grade]')
  const inicioX = e.clientX
  const ordemInicial = colunasEm(cabecalho).join(',')
  let movendo = false
  titulo.setPointerCapture(e.pointerId)

  const mover = (ev) => {
    if (!movendo) {
      if (Math.abs(ev.clientX - inicioX) < 5) return
      movendo = true
      th.classList.add('opacity-50')
      titulo.style.cursor = document.body.style.cursor = 'grabbing'
    }
    const alvo = [...cabecalho.querySelectorAll('th[data-coluna]')].find((outro) => {
      const caixa = outro.getBoundingClientRect()
      return ev.clientX >= caixa.left && ev.clientX < caixa.right
    })
    if (!alvo || alvo === th) return
    const caixa = alvo.getBoundingClientRect()
    const depois = ev.clientX > caixa.left + caixa.width / 2
    if ((depois ? alvo.nextElementSibling : alvo.previousElementSibling) === th) return
    alvo[depois ? 'after' : 'before'](th)
    for (const linha of grade.tBodies[0].rows) {
      const celula = linha.querySelector(`td[data-coluna="${th.dataset.coluna}"]`)
      const vizinha = linha.querySelector(`td[data-coluna="${alvo.dataset.coluna}"]`)
      vizinha[depois ? 'after' : 'before'](celula)
    }
  }
  const soltar = () => {
    titulo.removeEventListener('pointermove', mover)
    titulo.removeEventListener('pointerup', soltar)
    titulo.removeEventListener('pointercancel', soltar)
    th.classList.remove('opacity-50')
    titulo.style.cursor = document.body.style.cursor = ''
    const ordem = colunasEm(cabecalho)
    if (ordem.join(',') !== ordemInicial) {
      enviarDaGrade(`${grade.dataset.url}/ordem/colunas`, { ordem }, th.id)
    }
  }
  titulo.addEventListener('pointermove', mover)
  titulo.addEventListener('pointerup', soltar)
  titulo.addEventListener('pointercancel', soltar)
}

const colunasEm = (cabecalho) =>
  [...cabecalho.querySelectorAll('th[data-coluna]')].map((th) => th.dataset.coluna)

let arrastando = null

document.addEventListener('pointerdown', (e) => {
  const alca = e.target.closest('[data-alca-ordem]')
  if (alca) alca.closest('li').draggable = true
})

// Um clique na alça sem arrastar não deixa a linha arrastável (o texto dela continua selecionável).
document.addEventListener('pointerup', () => {
  if (arrastando) return
  for (const item of document.querySelectorAll('[data-ordenavel] > li[draggable="true"]')) {
    item.draggable = false
  }
})

document.addEventListener('dragstart', (e) => {
  const item = e.target.closest?.('[data-ordenavel] > li')
  if (!item?.draggable) return
  arrastando = item
  e.dataTransfer.effectAllowed = 'move'
  item.classList.add('opacity-50')
})

document.addEventListener('dragover', (e) => {
  if (!arrastando) return
  const lista = arrastando.parentElement
  if (!lista.contains(e.target)) return
  e.preventDefault()
  const alvo = e.target.closest('li')
  if (!alvo || alvo === arrastando || alvo.parentElement !== lista) return
  const caixa = alvo.getBoundingClientRect()
  const depois = e.clientY > caixa.top + caixa.height / 2
  lista.insertBefore(arrastando, depois ? alvo.nextSibling : alvo)
})

document.addEventListener('drop', (e) => {
  if (arrastando) e.preventDefault()
})

document.addEventListener('dragend', () => {
  if (!arrastando) return
  const item = arrastando
  arrastando = null
  item.draggable = false
  item.classList.remove('opacity-50')
  const lista = item.parentElement
  const ids = [...lista.children].map((li) => li.dataset.id)
  if (ids.join(',') === lista.dataset.ordem) return
  const form = document.getElementById(lista.dataset.ordenavel)
  for (const campo of form.querySelectorAll('input[name="ordem"]')) campo.remove()
  for (const id of ids) {
    const campo = document.createElement('input')
    campo.type = 'hidden'
    campo.name = 'ordem'
    campo.value = id
    form.append(campo)
  }
  form.requestSubmit()
})
