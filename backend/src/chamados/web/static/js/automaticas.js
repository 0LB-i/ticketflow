// Mensagens automáticas (templates/admin/whatsapp_automaticas.html): ao lado de cada formulário
// (form[data-previa]), a prévia de como o cliente vê a mensagem no WhatsApp, refeita a cada mudança
// no texto ou no arquivo. Só mostra, nunca é enviada: vai o que está no campo Mensagem e o arquivo.
// Como no envio (modules/whatsapp/service._outgoing): o texto sozinho; a foto ou o vídeo com o texto
// de legenda; o áudio, que não tem legenda, depois do texto, num balão só dele. Com a assinatura
// ligada, a mensagem para os grupos leva em cima o nome de quem envia (data-assinatura). Sem texto
// e sem arquivo, o exemplo (o placeholder do campo). A formatação do texto (*negrito*, _itálico_…)
// vem do servidor, a mesma do chat (web/whatsapp_text.py).
// Embaixo, a data ou a hora escolhida para o envio marca o Agendar para.

const ESPERA = 200 // ms entre a última tecla e o pedido do texto formatado

function tipoDoArquivo (mime) {
  const familia = (mime || '').split('/')[0]
  return ['image', 'video', 'audio'].includes(familia) ? familia : null
}

function copia (id) {
  return document.getElementById(id).content.firstElementChild.cloneNode(true)
}

function balao (html, midia, primeiro) {
  const balao = copia('previa-balao')
  if (!primeiro) balao.classList.remove('mt-1.5', 'rounded-tr-none', 'cauda-direita')
  if (midia?.tipo === 'image') {
    const foto = document.createElement('img')
    foto.src = midia.url
    foto.alt = midia.nome
    foto.className = 'max-h-72 w-64 max-w-full rounded-md object-cover'
    balao.querySelector('[data-midia]').append(foto)
  } else if (midia) {
    const peca = copia(`previa-${midia.tipo}`)
    peca.querySelector('[data-nome]').textContent = midia.nome
    balao.querySelector('[data-midia]').append(peca)
  }
  const texto = balao.querySelector('[data-texto]')
  if (html) texto.innerHTML = html // do servidor, com o texto da pessoa já escapado
  else texto.remove()
  balao.querySelector('[data-hora]').textContent = new Date().toLocaleTimeString(
    document.documentElement.lang, { hour: '2-digit', minute: '2-digit' })
  return balao
}

function iniciar (form) {
  const caixa = document.getElementById(form.dataset.previa)
  const campo = form.querySelector('textarea[name="texto"]')
  const arquivo = form.querySelector('input[name="arquivo"]')
  const tirar = form.querySelector('input[name="tirar_arquivo"]')
  let midia = null
  let miniatura = null
  let pedido = 0
  let espera = null

  // O arquivo escolhido agora ou, sem ele, o já guardado (se não for para tirar). A foto nova
  // aparece pelo próprio arquivo (URL.createObjectURL), liberado na troca.
  function lerArquivo () {
    if (miniatura) URL.revokeObjectURL(miniatura)
    miniatura = null
    const escolhido = arquivo.files[0]
    const tipo = escolhido && tipoDoArquivo(escolhido.type)
    if (tipo) {
      if (tipo === 'image') miniatura = URL.createObjectURL(escolhido)
      midia = { tipo, nome: escolhido.name, url: miniatura }
    } else if (!escolhido && form.dataset.arquivoTipo && !tirar?.checked) {
      const { arquivoTipo: tipo, arquivoNome: nome, arquivoUrl: url } = form.dataset
      midia = tipoDoArquivo(`${tipo}/`) ? { tipo, nome, url } : null
    } else {
      midia = null
    }
  }

  async function atualizar () {
    const vez = ++pedido
    const exemplo = !campo.value.trim() && !midia
    const texto = exemplo ? campo.placeholder : campo.value.trim()
    const baloes = !midia
      ? [{ texto }]
      : midia.tipo === 'audio' && texto ? [{ texto }, { midia }] : [{ texto, midia }]
    const nome = form.dataset.assinatura
    for (const b of baloes) {
      if (nome && b.midia?.tipo !== 'audio') b.texto = `*${nome}:*\n${b.texto || ''}`.trimEnd()
    }
    const comTexto = baloes.find((b) => b.texto)
    let html = ''
    if (comTexto) {
      const dados = new FormData()
      dados.append('csrf_token', form.querySelector('input[name="csrf_token"]').value)
      dados.append('texto', comTexto.texto)
      try {
        const resposta = await fetch(caixa.dataset.url, { method: 'POST', body: dados })
        if (!resposta.ok) return
        html = await resposta.text()
      } catch {
        return
      }
    }
    if (vez !== pedido) return // chegou uma mudança depois deste pedido
    caixa.replaceChildren(
      ...(exemplo ? [copia('previa-exemplo')] : []),
      ...baloes.map((b, i) => balao(b === comTexto ? html : '', b.midia, i === 0)),
    )
  }

  campo.addEventListener('input', () => {
    clearTimeout(espera)
    espera = setTimeout(atualizar, ESPERA)
  })
  for (const mudou of [arquivo, tirar]) {
    mudou?.addEventListener('change', () => {
      lerArquivo()
      atualizar()
    })
  }
  lerArquivo()
  atualizar()
}

document.querySelectorAll('form[data-previa]').forEach(iniciar)

// Escolher a data ou a hora do envio (no calendário, na lista de horários ou digitando) marca o
// Agendar para.
document.addEventListener('change', (e) => {
  if (!e.target.matches('[data-marca-agendar]')) return
  e.target.form.querySelector('input[name="quando"][value="agendar"]').checked = true
})
