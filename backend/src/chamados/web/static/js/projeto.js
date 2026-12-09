// Quadro do projeto (/projetos/<id>, web/projects.py): as etapas (caixas) e as setas entre elas.
//
// - Arrastar o fundo move a vista; a roda do mouse aproxima e afasta, em volta do ponteiro.
// - Duplo clique no fundo (ou "Nova etapa") cria uma etapa; duplo clique numa etapa edita o título
//   (Enter grava, Esc desiste).
// - Arrastar a etapa a move; arrastar uma das bolinhas dos quatro lados até outra etapa cria a
//   seta, que sai daquele lado e chega no lado da outra mais perto de onde ela foi solta.
// - Clique escolhe a etapa ou a seta; Delete (ou Backspace) a apaga (a etapa, com confirmação).
// - A etapa escolhida mostra acima dela a barra da forma (retângulo, quadrado ou círculo) e da cor.
//
// Cada mudança vai na hora para o servidor, uma de cada vez e na ordem (a fila em salvar()); as
// respostas são JSON. Criar, ligar e apagar só aparecem depois do sim do servidor; mover e
// renomear aparecem na hora e voltam atrás se ele recusar.
const quadro = document.querySelector('[data-quadro]')
if (quadro) iniciarQuadro(quadro)

function iniciarQuadro (quadro) {
  const mundo = quadro.querySelector('[data-mundo]')
  const camadaEtapas = quadro.querySelector('[data-etapas]')
  const linhas = quadro.querySelector('[data-linhas]')
  const provisoria = quadro.querySelector('[data-provisoria]')
  const vazio = quadro.querySelector('[data-vazio]')
  const estado = document.querySelector('[data-estado]')
  const zoomValor = document.querySelector('[data-zoom-valor]')
  const dados = JSON.parse(document.getElementById('dados-projeto').textContent)
  const SVG = 'http://www.w3.org/2000/svg'
  const GRADE = 20 // os pontos do fundo; as etapas param de 10 em 10
  const LARGURA = 200 // a largura do retângulo, em pixels do quadro (a mesma em qualquer monitor)
  const LADO = 160 // o lado do quadrado e o diâmetro do círculo
  // As classes de cada forma e de cada cor (as cores: as das etiquetas do WhatsApp; as bolinhas da
  // barra, no project.html, usam as mesmas). Escritas por inteiro, para o Tailwind achá-las.
  const BASE = 'group absolute cursor-grab border-2 text-sm font-medium text-fg shadow-md transition-shadow hover:shadow-lg data-[escolhida]:ring-2 data-[escolhida]:ring-primary data-[escolhida]:ring-offset-2 data-[escolhida]:ring-offset-bg'
  const FORMAS = {
    rect: 'rounded-lg px-3 py-2.5',
    square: 'flex items-center justify-center rounded-lg p-3 text-center',
    circle: 'flex items-center justify-center rounded-full p-6 text-center'
  }
  const CORES = {
    '': 'bg-surface border-border',
    red: 'bg-red-bg border-red-fg',
    orange: 'bg-orange-bg border-orange-fg',
    amber: 'bg-amber-bg border-amber-fg',
    yellow: 'bg-yellow-bg border-yellow-fg',
    lime: 'bg-lime-bg border-lime-fg',
    green: 'bg-green-bg border-green-fg',
    teal: 'bg-teal-bg border-teal-fg',
    cyan: 'bg-cyan-bg border-cyan-fg',
    blue: 'bg-blue-bg border-blue-fg',
    indigo: 'bg-indigo-bg border-indigo-fg',
    violet: 'bg-violet-bg border-violet-fg',
    fuchsia: 'bg-fuchsia-bg border-fuchsia-fg',
    pink: 'bg-pink-bg border-pink-fg',
    gray: 'bg-gray-bg border-gray-fg'
  }
  const barra = quadro.querySelector('[data-barra]')
  // Onde fica a bolinha de cada lado e para onde ele aponta (a seta sai reta para fora dele).
  const ALCAS = {
    top: 'left-1/2 -top-2.5 -translate-x-1/2',
    right: 'top-1/2 -right-2.5 -translate-y-1/2',
    bottom: 'left-1/2 -bottom-2.5 -translate-x-1/2',
    left: 'top-1/2 -left-2.5 -translate-y-1/2'
  }
  const NORMAIS = { top: [0, -1], right: [1, 0], bottom: [0, 1], left: [-1, 0] }
  const ZOOM_MIN = 0.2
  const ZOOM_MAX = 2.5

  const etapas = new Map() // id → { id, titulo, x, y, forma, cor, el }
  let ligacoes = dados.ligacoes // [{ de, para, ladoDe, ladoPara }] (lados nulos: os de frente)
  const vista = { x: 0, y: 0, z: 1 }
  let escolhida = null // { etapa: id } ou { de, para }
  let editando = null // a etapa com o título em edição

  // Salvar ---------------------------------------------------------------------------------------

  let fila = Promise.resolve()
  let pendentes = 0
  let salvouAlgo = false

  function mostrarEstado () {
    if (pendentes) estado.textContent = estado.dataset.salvando
    else if (salvouAlgo) estado.textContent = estado.dataset.salvo
  }

  // Envia a mudança depois das anteriores; devolve o JSON da resposta ou null se não deu certo
  // (o aviso de erro já apareceu).
  function salvar (caminho, campos) {
    pendentes++
    mostrarEstado()
    fila = fila.then(async () => {
      const corpo = new URLSearchParams({
        csrf_token: document.querySelector('meta[name="csrf"]').content,
        ...campos
      })
      try {
        const resposta = await fetch(quadro.dataset.url + caminho, { method: 'POST', body: corpo })
        // Sessão vencida: o servidor mandou para o login.
        if (resposta.redirected) {
          location.reload()
          return null
        }
        const json = await resposta.json().catch(() => ({}))
        if (!resposta.ok) {
          avisar(json.erro || quadro.dataset.erro, { erro: true })
          return null
        }
        salvouAlgo = true
        return json
      } catch {
        avisar(quadro.dataset.erro, { erro: true })
        return null
      } finally {
        pendentes--
        mostrarEstado()
      }
    })
    return fila
  }

  addEventListener('beforeunload', (e) => {
    if (pendentes) e.preventDefault()
  })

  // Vista ----------------------------------------------------------------------------------------

  function aplicarVista () {
    mundo.style.transform = `translate(${vista.x}px, ${vista.y}px) scale(${vista.z})`
    quadro.style.backgroundSize = `${GRADE * vista.z}px ${GRADE * vista.z}px`
    quadro.style.backgroundPosition = `${vista.x}px ${vista.y}px`
    zoomValor.textContent = `${Math.round(vista.z * 100)}%`
    posicionarBarra()
  }

  // O ponto do quadro sob a posição da tela.
  function noQuadro (clientX, clientY) {
    const r = quadro.getBoundingClientRect()
    return { x: (clientX - r.left - vista.x) / vista.z, y: (clientY - r.top - vista.y) / vista.z }
  }

  // Muda o zoom mantendo parado o ponto da tela (px, py), relativo ao quadro.
  function zoom (novo, px, py) {
    novo = Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, novo))
    vista.x = px - ((px - vista.x) / vista.z) * novo
    vista.y = py - ((py - vista.y) / vista.z) * novo
    vista.z = novo
    aplicarVista()
  }

  // Todas as etapas à vista, sem passar de 100%; sem etapas, a origem no meio.
  function ajustar () {
    const r = quadro.getBoundingClientRect()
    if (!etapas.size) {
      Object.assign(vista, { x: r.width / 2, y: r.height / 2, z: 1 })
      aplicarVista()
      return
    }
    let x1 = Infinity; let y1 = Infinity; let x2 = -Infinity; let y2 = -Infinity
    for (const e of etapas.values()) {
      x1 = Math.min(x1, e.x)
      y1 = Math.min(y1, e.y)
      x2 = Math.max(x2, e.x + e.el.offsetWidth)
      y2 = Math.max(y2, e.y + e.el.offsetHeight)
    }
    const margem = 60
    const z = Math.min(1, (r.width - 2 * margem) / (x2 - x1), (r.height - 2 * margem) / (y2 - y1))
    vista.z = Math.max(ZOOM_MIN, z)
    vista.x = r.width / 2 - ((x1 + x2) / 2) * vista.z
    vista.y = r.height / 2 - ((y1 + y2) / 2) * vista.z
    aplicarVista()
  }

  // Etapas ---------------------------------------------------------------------------------------

  function desenharEtapa (dado) {
    const el = document.createElement('div')
    el.dataset.etapa = dado.id
    const titulo = document.createElement('div')
    titulo.dataset.titulo = ''
    titulo.textContent = dado.titulo
    el.append(titulo)
    // As bolinhas de ligar, uma em cada lado: arrastada até outra etapa, cria a seta.
    for (const [lado, lugar] of Object.entries(ALCAS)) {
      const alca = document.createElement('span')
      alca.dataset.alca = lado
      alca.title = quadro.dataset.ligar
      alca.className = `absolute ${lugar} size-4 cursor-crosshair rounded-full border-2 border-primary bg-surface opacity-0 transition-opacity group-hover:opacity-100 group-data-[escolhida]:opacity-100 hover:bg-primary`
      el.append(alca)
    }
    camadaEtapas.append(el)
    const etapa = { ...dado, el }
    etapas.set(dado.id, etapa)
    aplicarEstilo(etapa)
    posicionar(etapa)
    vazio.classList.toggle('hidden', etapas.size > 0)
    return etapa
  }

  // A forma e a cor nas classes e no tamanho. No quadrado e no círculo, o título que não cabe é
  // cortado com reticências (inteiro na edição).
  function aplicarEstilo (etapa) {
    etapa.el.className = `${BASE} ${FORMAS[etapa.forma] || FORMAS.rect} ${CORES[etapa.cor || '']}`
    const fixa = etapa.forma === 'square' || etapa.forma === 'circle'
    etapa.el.style.width = `${fixa ? LADO : LARGURA}px`
    etapa.el.style.height = fixa ? `${LADO}px` : ''
    const titulo = etapa.el.querySelector('[data-titulo]')
    titulo.className = 'min-w-0 break-words whitespace-pre-wrap outline-none'
    titulo.classList.toggle('line-clamp-5', fixa && editando !== etapa)
  }

  function posicionar (etapa) {
    etapa.el.style.left = `${etapa.x}px`
    etapa.el.style.top = `${etapa.y}px`
  }

  // Cria a etapa com o canto em (x, y) e já abre o título para editar.
  async function novaEtapa (x, y) {
    const titulo = quadro.dataset.tituloNovo
    x = Math.round(x / 10) * 10
    y = Math.round(y / 10) * 10
    const json = await salvar('/etapas', { titulo, x, y })
    if (!json) return
    const etapa = desenharEtapa({ id: json.id, titulo, x, y, forma: 'rect', cor: null })
    escolher({ etapa: etapa.id })
    editarTitulo(etapa)
  }

  function editarTitulo (etapa) {
    const el = etapa.el.querySelector('[data-titulo]')
    const antes = etapa.titulo
    editando = etapa
    el.contentEditable = 'plaintext-only'
    el.classList.remove('line-clamp-5')
    el.classList.add('cursor-text', 'select-text')
    el.focus()
    const faixa = document.createRange()
    faixa.selectNodeContents(el)
    getSelection().removeAllRanges()
    getSelection().addRange(faixa)

    // Ao terminar pelo teclado, o foco volta ao quadro (Delete e Esc seguem valendo); saindo pelo
    // clique, fica onde a pessoa clicou.
    function terminar (gravar, focar = false) {
      el.removeEventListener('keydown', teclas)
      el.removeEventListener('blur', sair)
      el.removeEventListener('input', desenharLigacoes)
      el.contentEditable = 'false'
      editando = null
      aplicarEstilo(etapa)
      const novo = el.textContent.replace(/\s+/g, ' ').trim().slice(0, 200)
      if (!gravar || !novo || novo === antes) {
        el.textContent = antes
      } else {
        etapa.titulo = el.textContent = novo
        salvar(`/etapas/${etapa.id}`, { titulo: novo }).then((json) => {
          if (json) return
          etapa.titulo = el.textContent = antes
          desenharLigacoes()
        })
      }
      desenharLigacoes()
      if (focar) quadro.focus()
    }
    function teclas (e) {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault()
        terminar(true, true)
      } else if (e.key === 'Escape') {
        e.stopPropagation()
        terminar(false, true)
      }
    }
    function sair () { terminar(true) }
    el.addEventListener('keydown', teclas)
    el.addEventListener('blur', sair)
    el.addEventListener('input', desenharLigacoes) // o título que quebra a linha muda a altura
  }

  async function removerEtapa (etapa) {
    if (!confirm(quadro.dataset.confirmaRemover.replace('{titulo}', etapa.titulo))) return
    if (!await salvar(`/etapas/${etapa.id}/remover`, {})) return
    etapa.el.remove()
    etapas.delete(etapa.id)
    ligacoes = ligacoes.filter((l) => l.de !== etapa.id && l.para !== etapa.id)
    escolhida = null
    vazio.classList.toggle('hidden', etapas.size > 0)
    desenharLigacoes()
  }

  // Setas ----------------------------------------------------------------------------------------

  function centro (etapa) {
    return { x: etapa.x + etapa.el.offsetWidth / 2, y: etapa.y + etapa.el.offsetHeight / 2 }
  }

  // O meio do lado da etapa, um pouco para fora (no círculo, o ponto da borda naquela direção).
  function noLado (etapa, lado) {
    const c = centro(etapa)
    const [nx, ny] = NORMAIS[lado]
    return {
      x: c.x + nx * (etapa.el.offsetWidth / 2 + 3),
      y: c.y + ny * (etapa.el.offsetHeight / 2 + 3)
    }
  }

  // O lado da etapa voltado para o ponto: o da direção em que ele está mais longe, proporcional
  // ao tamanho da etapa.
  function ladoDeFrente (etapa, ponto) {
    const c = centro(etapa)
    const dx = (ponto.x - c.x) / etapa.el.offsetWidth
    const dy = (ponto.y - c.y) / etapa.el.offsetHeight
    if (Math.abs(dx) >= Math.abs(dy)) return dx >= 0 ? 'right' : 'left'
    return dy >= 0 ? 'bottom' : 'top'
  }

  // A curva que sai de `a` reta na direção do lado dela e chega em `b` pela direção do lado de
  // lá (sem `ladoB`, direto no ponto: a seta que ainda está sendo puxada).
  function curva (a, ladoA, b, ladoB) {
    const dist = Math.hypot(b.x - a.x, b.y - a.y)
    const d = Math.max(30, Math.min(150, dist * 0.4))
    const [ax, ay] = NORMAIS[ladoA]
    const [bx, by] = ladoB ? NORMAIS[ladoB] : [0, 0]
    return `M ${a.x} ${a.y} C ${a.x + ax * d} ${a.y + ay * d}, ${b.x + bx * d} ${b.y + by * d}, ${b.x} ${b.y}`
  }

  function caminho (d, classe) {
    const c = document.createElementNS(SVG, 'path')
    c.setAttribute('d', d)
    c.setAttribute('fill', 'none')
    c.setAttribute('class', classe)
    return c
  }

  function desenharLigacoes () {
    linhas.replaceChildren()
    for (const l of ligacoes) {
      const de = etapas.get(l.de)
      const para = etapas.get(l.para)
      if (!de || !para) continue
      const ladoDe = l.ladoDe || ladoDeFrente(de, centro(para))
      const ladoPara = l.ladoPara || ladoDeFrente(para, centro(de))
      const d = curva(noLado(de, ladoDe), ladoDe, noLado(para, ladoPara), ladoPara)
      const marcada = escolhida && escolhida.de === l.de && escolhida.para === l.para
      const g = document.createElementNS(SVG, 'g')
      g.dataset.de = l.de
      g.dataset.para = l.para
      g.setAttribute('class', 'group cursor-pointer')
      // Um traço largo e invisível por baixo: fica fácil acertar o clique.
      const alvo = caminho(d, 'stroke-transparent')
      alvo.setAttribute('stroke-width', 14)
      alvo.setAttribute('pointer-events', 'stroke')
      const visivel = caminho(d, marcada ? 'stroke-primary' : 'stroke-muted group-hover:stroke-fg')
      visivel.setAttribute('stroke-width', marcada ? 2.5 : 2)
      visivel.setAttribute('marker-end', `url(#${marcada ? 'seta-escolhida' : 'seta'})`)
      visivel.setAttribute('pointer-events', 'none')
      g.append(alvo, visivel)
      linhas.append(g)
    }
    posicionarBarra()
  }

  // Barra da forma e da cor ----------------------------------------------------------------------

  // Acima da etapa escolhida (abaixo, se não couber), com a forma e a cor dela marcadas.
  function posicionarBarra () {
    const etapa = escolhida?.etapa && etapas.get(escolhida.etapa)
    barra.hidden = !etapa
    if (!etapa) return
    for (const b of barra.querySelectorAll('[data-forma]')) b.setAttribute('aria-pressed', b.dataset.forma === etapa.forma)
    for (const b of barra.querySelectorAll('[data-cor]')) b.setAttribute('aria-pressed', b.dataset.cor === (etapa.cor || ''))
    const q = quadro.getBoundingClientRect()
    const r = etapa.el.getBoundingClientRect()
    const left = r.left - q.left + r.width / 2 - barra.offsetWidth / 2
    let top = r.top - q.top - barra.offsetHeight - 12
    if (top < 8) top = r.bottom - q.top + 12
    barra.style.left = `${Math.min(Math.max(8, left), q.width - barra.offsetWidth - 8)}px`
    barra.style.top = `${top}px`
  }

  barra.addEventListener('click', async (e) => {
    const botao = e.target.closest('button')
    const etapa = botao && escolhida?.etapa && etapas.get(escolhida.etapa)
    if (!etapa) return
    const antes = { forma: etapa.forma, cor: etapa.cor }
    if ('forma' in botao.dataset) etapa.forma = botao.dataset.forma
    else etapa.cor = botao.dataset.cor || null
    if (etapa.forma === antes.forma && etapa.cor === antes.cor) return
    aplicarEstilo(etapa)
    desenharLigacoes()
    const json = await salvar(`/etapas/${etapa.id}/estilo`, { forma: etapa.forma, cor: etapa.cor || '' })
    if (json) return
    Object.assign(etapa, antes)
    aplicarEstilo(etapa)
    desenharLigacoes()
  })

  // Escolha --------------------------------------------------------------------------------------

  function escolher (algo) {
    escolhida = algo
    for (const e of etapas.values()) e.el.toggleAttribute('data-escolhida', algo?.etapa === e.id)
    desenharLigacoes()
  }

  async function apagarEscolhida () {
    if (!escolhida) return
    if (escolhida.etapa) {
      const etapa = etapas.get(escolhida.etapa)
      if (etapa) await removerEtapa(etapa)
      return
    }
    const { de, para } = escolhida
    if (!await salvar('/ligacoes/remover', { de, para })) return
    ligacoes = ligacoes.filter((l) => l.de !== de || l.para !== para)
    escolher(null)
  }

  // Ponteiro -------------------------------------------------------------------------------------

  let gesto = null // { tipo: 'vista' | 'etapa' | 'ligar', ... }

  quadro.addEventListener('pointerdown', (e) => {
    if (e.button !== 0 && e.button !== 1) return
    const el = e.target
    if (editando && editando.el.contains(el)) return // clique dentro do título em edição
    if (el.closest('[data-barra]')) return // os botões da barra cuidam do clique
    quadro.focus({ preventScroll: true })
    const alca = el.closest('[data-alca]')
    const etapaEl = el.closest('[data-etapa]')
    const seta = el.closest('g[data-de]')
    if (e.button === 0 && alca && etapaEl) {
      const de = etapas.get(Number(etapaEl.dataset.etapa))
      gesto = { tipo: 'ligar', de, lado: alca.dataset.alca }
      escolher({ etapa: de.id })
    } else if (e.button === 0 && etapaEl) {
      const etapa = etapas.get(Number(etapaEl.dataset.etapa))
      const p = noQuadro(e.clientX, e.clientY)
      gesto = { tipo: 'etapa', etapa, dx: p.x - etapa.x, dy: p.y - etapa.y, x: etapa.x, y: etapa.y, moveu: false }
      escolher({ etapa: etapa.id })
    } else if (e.button === 0 && seta) {
      escolher({ de: Number(seta.dataset.de), para: Number(seta.dataset.para) })
      return
    } else {
      if (e.button === 0) escolher(null)
      gesto = { tipo: 'vista', x: e.clientX - vista.x, y: e.clientY - vista.y }
      quadro.toggleAttribute('data-movendo', true)
    }
    e.preventDefault()
    quadro.setPointerCapture(e.pointerId)
  })

  quadro.addEventListener('pointermove', (e) => {
    if (!gesto) return
    if (gesto.tipo === 'vista') {
      vista.x = e.clientX - gesto.x
      vista.y = e.clientY - gesto.y
      aplicarVista()
    } else if (gesto.tipo === 'etapa') {
      const p = noQuadro(e.clientX, e.clientY)
      const x = Math.round((p.x - gesto.dx) / 10) * 10
      const y = Math.round((p.y - gesto.dy) / 10) * 10
      if (x === gesto.etapa.x && y === gesto.etapa.y) return
      gesto.moveu = true
      gesto.etapa.x = x
      gesto.etapa.y = y
      posicionar(gesto.etapa)
      desenharLigacoes()
    } else {
      const p = noQuadro(e.clientX, e.clientY)
      provisoria.setAttribute('d', curva(noLado(gesto.de, gesto.lado), gesto.lado, p))
      provisoria.classList.remove('hidden')
    }
  })

  async function soltar (e) {
    if (!gesto) return
    const g = gesto
    gesto = null
    quadro.removeAttribute('data-movendo')
    provisoria.classList.add('hidden')
    if (g.tipo === 'etapa' && g.moveu) {
      const { etapa } = g
      const json = await salvar(`/etapas/${etapa.id}/posicao`, { x: etapa.x, y: etapa.y })
      if (!json) {
        etapa.x = g.x
        etapa.y = g.y
        posicionar(etapa)
        desenharLigacoes()
      }
    } else if (g.tipo === 'ligar' && e.type === 'pointerup') {
      const alvo = document.elementFromPoint(e.clientX, e.clientY)?.closest('[data-etapa]')
      const para = alvo && etapas.get(Number(alvo.dataset.etapa))
      if (!para || para === g.de) return
      // Chega no lado da outra etapa mais perto de onde foi solta.
      const p = noQuadro(e.clientX, e.clientY)
      const ladoPara = Object.keys(NORMAIS).reduce((melhor, lado) => {
        const a = noLado(para, lado)
        const b = noLado(para, melhor)
        return Math.hypot(a.x - p.x, a.y - p.y) < Math.hypot(b.x - p.x, b.y - p.y) ? lado : melhor
      })
      const nova = { de: g.de.id, para: para.id, ladoDe: g.lado, ladoPara }
      if (!await salvar('/ligacoes', { de: nova.de, para: nova.para, lado_de: nova.ladoDe, lado_para: ladoPara })) return
      // A mesma seta de novo só muda os lados.
      ligacoes = ligacoes.filter((l) => l.de !== nova.de || l.para !== nova.para)
      ligacoes.push(nova)
      escolher({ de: nova.de, para: nova.para })
    }
  }
  quadro.addEventListener('pointerup', soltar)
  quadro.addEventListener('pointercancel', soltar)

  // O alvo pelo ponto, não pelo e.target: com o ponteiro preso ao quadro (setPointerCapture), o
  // duplo clique chega com o próprio quadro como alvo.
  quadro.addEventListener('dblclick', (e) => {
    const alvo = document.elementFromPoint(e.clientX, e.clientY)
    if (alvo?.closest('[data-barra]')) return
    const etapaEl = alvo?.closest('[data-etapa]')
    if (etapaEl) {
      if (!editando) editarTitulo(etapas.get(Number(etapaEl.dataset.etapa)))
      return
    }
    if (alvo?.closest('g[data-de]')) return
    const p = noQuadro(e.clientX, e.clientY)
    novaEtapa(p.x - LARGURA / 2, p.y - 20)
  })

  quadro.addEventListener('wheel', (e) => {
    e.preventDefault()
    const r = quadro.getBoundingClientRect()
    zoom(vista.z * Math.exp(-e.deltaY * 0.0015), e.clientX - r.left, e.clientY - r.top)
  }, { passive: false })

  // Teclado e botões ----------------------------------------------------------------------------

  quadro.addEventListener('keydown', (e) => {
    if (editando) return
    if (e.key === 'Delete' || e.key === 'Backspace') {
      e.preventDefault()
      apagarEscolhida()
    } else if (e.key === 'Escape') {
      escolher(null)
    }
  })

  document.querySelector('[data-nova-etapa]').addEventListener('click', () => {
    const r = quadro.getBoundingClientRect()
    const p = noQuadro(r.left + r.width / 2, r.top + r.height / 2)
    // Um pouco deslocada a cada nova, para não cair uma em cima da outra.
    const passo = (etapas.size % 5) * 30
    novaEtapa(p.x - LARGURA / 2 + passo, p.y - 20 + passo)
  })
  for (const botao of document.querySelectorAll('[data-zoom]')) {
    botao.addEventListener('click', () => {
      const r = quadro.getBoundingClientRect()
      zoom(vista.z * (Number(botao.dataset.zoom) > 0 ? 1.2 : 1 / 1.2), r.width / 2, r.height / 2)
    })
  }
  document.querySelector('[data-ajustar]').addEventListener('click', ajustar)

  // Início ---------------------------------------------------------------------------------------

  for (const dado of dados.etapas) desenharEtapa(dado)
  vazio.classList.toggle('hidden', etapas.size > 0)
  ajustar()
  desenharLigacoes()
}
