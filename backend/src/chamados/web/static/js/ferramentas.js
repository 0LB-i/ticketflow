// Tela Ferramentas (web/tools.py). Os diagnósticos que rodam no servidor (ping, traceroute, MTR):
// o formulário [data-executa] vai por fetch e a saída chega aos poucos no <pre data-saida>, como
// num terminal; Parar cancela o pedido, e o servidor encerra o comando (modules/tools/network.py).
let rodando = null

document.addEventListener('submit', async (e) => {
  const form = e.target.closest?.('form[data-executa]')
  if (!form) return
  e.preventDefault()
  if (rodando) return
  const saida = document.querySelector('[data-saida]')
  const copiar = document.querySelector('[data-copia-saida]')
  const iniciar = form.querySelector('[data-executa-iniciar]')
  const parar = form.querySelector('[data-executa-parar]')
  rodando = new AbortController()
  saida.hidden = false
  saida.textContent = ''
  saida.classList.remove('text-danger')
  copiar.hidden = true
  iniciar.disabled = true
  parar.hidden = false
  try {
    const resposta = await fetch(form.action, {
      method: 'POST',
      body: new FormData(form),
      signal: rodando.signal,
    })
    // Sem sessão, a rota leva ao login: a página inteira vai junto.
    if (resposta.redirected) {
      location.href = resposta.url
      return
    }
    if (!resposta.headers.get('content-type')?.startsWith('text/plain')) {
      throw new Error(String(resposta.status))
    }
    if (!resposta.ok) saida.classList.add('text-danger')
    const leitor = resposta.body.pipeThrough(new TextDecoderStream()).getReader()
    for (;;) {
      const { value, done } = await leitor.read()
      if (done) break
      // Rola junto só se a pessoa estava no fim (não puxa quem subiu para ler).
      const noFim = saida.scrollTop + saida.clientHeight >= saida.scrollHeight - 4
      saida.textContent += value
      if (noFim) saida.scrollTop = saida.scrollHeight
    }
  } catch (erro) {
    saida.textContent += `\n${erro.name === 'AbortError' ? form.dataset.parado : form.dataset.erro}\n`
  } finally {
    rodando = null
    iniciar.disabled = false
    parar.hidden = true
    copiar.hidden = !saida.textContent
  }
})

document.addEventListener('click', async (e) => {
  if (e.target.closest('[data-executa-parar]')) rodando?.abort()
  const botao = e.target.closest('[data-copia-saida]')
  if (!botao) return
  const saida = document.querySelector('[data-saida]')
  try {
    await navigator.clipboard.writeText(saida.textContent)
  } catch {
    // Sem permissão (ou sem HTTPS): o texto fica selecionado para o Ctrl+C.
    getSelection().selectAllChildren(saida)
    return
  }
  const texto = botao.textContent
  botao.textContent = botao.dataset.copiado
  setTimeout(() => (botao.textContent = texto), 2000)
})

// As ferramentas que o HTMX atualiza (calculadoras, consultas, testes): uma resposta de erro (a
// sessão vencida, um erro do servidor) ou a rede fora não trocam o #resultado no HTMX, e o
// resultado anterior ficaria na tela como se fosse o novo. No lugar dele, o aviso.
function avisarErro(e) {
  const form = e.detail.elt.closest?.('form[data-erro]')
  const resultado = document.getElementById('resultado')
  if (!form || !resultado) return
  const status = e.detail.xhr?.status
  const aviso = document.createElement('p')
  aviso.setAttribute('role', 'alert')
  aviso.className = 'rounded-md bg-red-bg p-3 text-red-fg'
  aviso.textContent = status === 403 ? form.dataset.erroSessao : form.dataset.erro
  resultado.replaceChildren(aviso)
}
document.addEventListener('htmx:responseError', avisarErro)
document.addEventListener('htmx:sendError', avisarErro)
