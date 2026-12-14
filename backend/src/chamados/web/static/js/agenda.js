// Agenda (templates/agenda/index.html). JavaScript puro, sem build (ADR 0011).
//
// - A grade de horas abre rolada até a hora marcada com data-rolar-ate (7h ou o primeiro
//   compromisso do dia).
// - No dia, arrastar a borda de cima (data-alca="inicio") ou a de baixo ("fim") de um compromisso
//   muda o início ou o fim, de 15 em 15 minutos; ao soltar, o #form-horario envia o novo horário
//   e a página volta atualizada. Sem JavaScript, o horário muda pela janela do compromisso.
// - A linha da hora atual (data-hora-atual) anda a cada minuto.
// - Na janela, mudar o início leva o fim junto, com a mesma duração.

const PASSO = 15
const dois = (n) => String(n).padStart(2, '0')
const hora = (minutos) => `${dois(Math.floor(minutos / 60) % 24)}:${dois(minutos % 60)}`

const grade = document.querySelector('[data-grade]')
const alvo = grade?.querySelector('[data-rolar-ate]')
// A hora fica na altura da linha, um pouco acima da faixa dela: a rolagem a deixa à vista.
if (alvo) grade.scrollTop = Math.max(0, alvo.offsetTop - 8)

let arrasto = null

function desenhar({ item, inicio, fim, de, ate }) {
  item.style.top = `${((inicio - de) / (ate - de)) * 100}%`
  item.style.height = `${((fim - inicio) / (ate - de)) * 100}%`
  item.querySelector('[data-horario]').textContent = `${hora(inicio)} – ${hora(fim)}`
}

document.addEventListener('pointerdown', (e) => {
  const alca = e.target.closest?.('[data-alca]')
  if (!alca || e.button !== 0) return
  e.preventDefault()
  const item = alca.closest('[data-compromisso]')
  const coluna = item.closest('[data-dia]')
  arrasto = {
    borda: alca.dataset.alca,
    item,
    coluna,
    inicio: Number(item.dataset.inicio),
    fim: Number(item.dataset.fim),
    de: Number(coluna.dataset.de) * 60,
    ate: Number(coluna.dataset.ate) * 60,
    mudou: false,
  }
  alca.setPointerCapture(e.pointerId)
  document.body.classList.add('cursor-ns-resize', 'select-none')
})

document.addEventListener('pointermove', (e) => {
  if (!arrasto) return
  const { coluna, de, ate } = arrasto
  const caixa = coluna.getBoundingClientRect()
  const minutos = de + Math.round((((e.clientY - caixa.top) / caixa.height) * (ate - de)) / PASSO) * PASSO
  const limitado = Math.max(de, Math.min(ate, minutos))
  // Pelo menos 15 minutos: uma borda não passa da outra.
  if (arrasto.borda === 'inicio') arrasto.inicio = Math.min(limitado, arrasto.fim - PASSO)
  else arrasto.fim = Math.max(limitado, arrasto.inicio + PASSO)
  arrasto.mudou = arrasto.inicio !== Number(arrasto.item.dataset.inicio) || arrasto.fim !== Number(arrasto.item.dataset.fim)
  desenhar(arrasto)
})

function soltar(e) {
  if (!arrasto) return
  const { item, inicio, fim, mudou } = arrasto
  // Cancelado pelo navegador: volta ao horário de antes, sem gravar.
  if (e.type === 'pointercancel') {
    desenhar({ ...arrasto, inicio: Number(item.dataset.inicio), fim: Number(item.dataset.fim) })
    arrasto = null
    document.body.classList.remove('cursor-ns-resize', 'select-none')
    return
  }
  arrasto = null
  document.body.classList.remove('cursor-ns-resize', 'select-none')
  // O clique que o navegador manda logo depois de soltar não abre a janela do compromisso.
  const engolir = (clique) => {
    clique.preventDefault()
    clique.stopImmediatePropagation()
  }
  addEventListener('click', engolir, { capture: true, once: true })
  setTimeout(() => removeEventListener('click', engolir, { capture: true }))
  if (!mudou) return
  const form = document.getElementById('form-horario')
  form.action = `/agenda/${item.dataset.compromisso}/horario`
  form.elements.inicio.value = inicio
  form.elements.fim.value = fim
  form.requestSubmit()
}
document.addEventListener('pointerup', soltar)
document.addEventListener('pointercancel', soltar)

// A linha da hora atual, no fuso da empresa (o mesmo da grade); fora do trecho da grade, some.
{
  const fuso = document.querySelector('meta[name=fuso]')?.content || 'UTC'
  const relogio = new Intl.DateTimeFormat('en-GB', { timeZone: fuso, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
  setInterval(() => {
    const linha = document.querySelector('[data-hora-atual]')
    if (!linha) return
    const coluna = linha.closest('[data-dia]')
    const [h, m] = relogio.format(new Date()).split(':').map(Number)
    const de = Number(coluna.dataset.de) * 60
    const ate = Number(coluna.dataset.ate) * 60
    const minutos = h * 60 + m
    linha.hidden = minutos < de || minutos > ate
    linha.style.top = `${((minutos - de) / (ate - de)) * 100}%`
  }, 60_000)
}

// O fim acompanha o início. A duração é a da janela ao abrir (os valores do HTML) e passa a ser a
// que a pessoa escolher ao mexer no fim. As contas são em UTC: a data e a hora valem como estão.
{
  const instante = (form, lado, inicial = false) => {
    const valor = (campo) => (inicial ? campo.defaultValue : campo.value)
    return Date.parse(`${valor(form.elements[`${lado}_data`])}T${valor(form.elements[`${lado}_hora`]) || '00:00'}Z`)
  }
  const duracoes = new WeakMap()
  document.addEventListener('change', (e) => {
    const form = e.target.form
    if (form?.id !== 'form-compromisso') return
    if (e.target.name === 'fim_data' || e.target.name === 'fim_hora') {
      duracoes.set(form, instante(form, 'fim') - instante(form, 'inicio'))
      return
    }
    if (e.target.name !== 'inicio_data' && e.target.name !== 'inicio_hora') return
    const duracao = duracoes.get(form) ?? instante(form, 'fim', true) - instante(form, 'inicio', true)
    const inicio = instante(form, 'inicio')
    if (Number.isNaN(inicio) || Number.isNaN(duracao)) return
    const fim = new Date(inicio + Math.max(duracao, 0)).toISOString()
    form.elements.fim_data.value = fim.slice(0, 10)
    form.elements.fim_hora.value = fim.slice(11, 16)
  })
}
