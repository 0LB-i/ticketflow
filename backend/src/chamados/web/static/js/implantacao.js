// Grade da lista de implantação (/implantacoes/<id>, web/implementations.py).
//
// - A célula que o servidor recusa (a sessão vencida, um status que outra pessoa apagou) não é
//   trocada pelo HTMX: o aviso de erro do canto mostra o motivo (o texto da resposta) e a célula
//   fica como a pessoa deixou até recarregar a página.
// - A célula de texto cresce com o que se escreve: o <span data-medida> por trás da caixa repete o
//   texto e dá o tamanho dela. Enter salva (sai da caixa, e o HTMX envia no change); Shift+Enter
//   quebra a linha.
// - Na janela de linhas, "Todos os clientes" marca e desmarca todos de uma vez.
// - Ordem das colunas e dos status (nas janelas): a alça (data-alca-ordem) deixa a linha
//   arrastável; ela anda na lista enquanto se arrasta e, ao soltar, o formulário da lista
//   (data-ordenavel: o id dele) vai com os ids na ordem nova, pelo HTMX, sem fechar a janela.
// - Clicar no título de uma coluna ou de uma linha (data-menu-titulo) abre o menu de remover
//   (#menu-grade) logo abaixo dele, com o texto e o endereço daquele; o da coluna também traz o
//   nome para renomear (Enter ou Salvar grava).
// - Largura da coluna, como no Excel: arrastar a borda direita do cabeçalho (data-redimensiona)
//   muda a largura na hora e, ao soltar, a grava (/colunas/<id>/largura); o duplo clique na borda
//   volta a coluna a acompanhar o conteúdo. A coluna com largura leva data-fixa no cabeçalho e nas
//   células: o texto quebra na largura em vez de esticar a célula.
function avisarErroDaCelula(e) {
  const grade = e.detail.elt.closest?.('[data-grade]')
  if (!grade) return
  const xhr = e.detail.xhr
  const texto = xhr && xhr.status < 500 && xhr.responseText ? xhr.responseText : grade.dataset.erro
  avisar(texto, { erro: true })
}
document.addEventListener('htmx:responseError', avisarErroDaCelula)
document.addEventListener('htmx:sendError', avisarErroDaCelula)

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
  const larguraInicial = th.getBoundingClientRect().width
  let largura = null // só grava se a borda se mexeu (um clique solto não muda nada)
  alca.setPointerCapture(e.pointerId)
  const mover = (ev) => {
    const nova = larguraInicial + ev.clientX - inicio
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

document.addEventListener('click', (e) => {
  const titulo = e.target.closest('[data-menu-titulo]')
  if (!titulo) return
  const menu = document.getElementById('menu-grade')
  const renomear = menu.querySelector('[data-menu-renomear]')
  renomear.hidden = !titulo.dataset.renomear
  if (titulo.dataset.renomear) {
    renomear.action = titulo.dataset.renomear
    renomear.elements.nome.value = titulo.dataset.nome
  }
  menu.querySelector('[data-menu-remover]').action = titulo.dataset.acao
  menu.querySelector('[data-menu-texto]').textContent = titulo.dataset.confirma
  menu.querySelector('[data-menu-botao]').textContent = titulo.dataset.botao
  menu.showPopover()
  // Abaixo do título, sem passar da borda direita da janela.
  const caixa = titulo.getBoundingClientRect()
  const esquerda = Math.min(caixa.left, window.innerWidth - menu.offsetWidth - 8)
  menu.style.left = `${Math.max(8, esquerda)}px`
  menu.style.top = `${caixa.bottom + 4}px`
  if (titulo.dataset.renomear) {
    renomear.elements.nome.focus()
    renomear.elements.nome.select()
  } else {
    menu.querySelector('[data-menu-botao]').focus()
  }
})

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
