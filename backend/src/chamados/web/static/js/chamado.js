// Campos das telas de chamado (templates/_fields.html): editor, anexos, tempo gasto, data e
// hora, pessoas e cliente. JavaScript puro, sem build (ADR 0011); o Tiptap vem empacotado em
// vendor/ (scripts/vendor-tiptap.sh) e fica no objeto global `Tiptap`.

const FUSO = document.querySelector('meta[name=fuso]')?.content || 'UTC'
const idioma = () => document.documentElement.lang || 'pt-BR'

/** 1ª etapa do envio de um anexo (docs/11 §11.4): o arquivo vai antes do formulário. */
async function enviarArquivo(arquivo) {
  const dados = new FormData()
  dados.append('file', arquivo)
  const resposta = await fetch('/api/v1/uploads', {
    method: 'POST',
    body: dados,
    headers: { 'X-CSRF-Token': document.querySelector('meta[name=csrf]')?.content || '', 'Accept-Language': idioma() },
  })
  const corpo = await resposta.json().catch(() => ({}))
  if (!resposta.ok) throw new Error(corpo.detail || corpo.title || resposta.statusText)
  return corpo
}

function formatarTamanho(bytes) {
  const formato = new Intl.NumberFormat(idioma(), { maximumFractionDigits: 1 })
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${formato.format(bytes / 1024)} KB`
  return `${formato.format(bytes / 1024 / 1024)} MB`
}

// --- editor (Tiptap → Markdown) -------------------------------------------------------------

function criarEditor(caixa) {
  const { Editor, StarterKit, Markdown, Placeholder, Image } = window.Tiptap
  const texto = caixa.querySelector('textarea')
  const area = caixa.querySelector('[data-editor-area]')
  const enviando = caixa.querySelector('[data-editor-enviando]')
  const erro = caixa.querySelector('[data-editor-erro]')
  let imagensSubindo = 0

  const extensoes = [
    StarterKit.configure({ heading: { levels: [2, 3] }, link: { openOnClick: false } }),
    Markdown,
    Placeholder.configure({ placeholder: caixa.dataset.placeholder || '' }),
  ]
  const anexar = 'anexar' in caixa.dataset
  if (anexar) extensoes.push(Image)

  const imagens = (arquivos) => [...(arquivos ?? [])].filter((f) => f.type.startsWith('image/'))

  async function inserirImagens(arquivos) {
    erro.hidden = true
    for (const arquivo of arquivos) {
      imagensSubindo++
      caixa.dataset.subindo = String(imagensSubindo)
      atualizarBotoes(caixa.closest('form'))
      enviando.hidden = false
      try {
        const anexo = await enviarArquivo(arquivo)
        editor
          .chain()
          .focus()
          .setImage({ src: `/api/v1/attachments/${anexo.id}`, alt: anexo.filename })
          .run()
      } catch (e) {
        erro.textContent = e.message
        erro.hidden = false
      } finally {
        imagensSubindo--
        enviando.hidden = imagensSubindo === 0
        caixa.dataset.subindo = String(imagensSubindo)
        atualizarBotoes(caixa.closest('form'))
      }
    }
  }

  const editor = new Editor({
    element: area,
    content: texto.value,
    contentType: 'markdown',
    extensions: extensoes,
    editorProps: {
      attributes: {
        id: caixa.dataset.id,
        class: `texto-formatado ${'alto' in caixa.dataset ? 'min-h-80' : 'min-h-24'} px-3 py-2 outline-none`,
        role: 'textbox',
        'aria-multiline': 'true',
        'aria-labelledby': `${caixa.dataset.id}-rotulo`,
      },
      handlePaste: (_view, evento) => {
        const lista = imagens(evento.clipboardData?.files)
        if (!anexar || !lista.length) return false
        inserirImagens(lista)
        return true
      },
      handleDrop: (view, evento) => {
        const lista = imagens(evento.dataTransfer?.files)
        if (!anexar || !lista.length) return false
        const destino = view.posAtCoords({ left: evento.clientX, top: evento.clientY })
        if (destino) editor.commands.setTextSelection(destino.pos)
        inserirImagens(lista)
        return true
      },
    },
    onUpdate: () => {
      texto.value = editor.isEmpty ? '' : editor.getMarkdown()
      atualizarBotoes(caixa.closest('form'))
    },
    onTransaction: () => {
      for (const botao of caixa.querySelectorAll('[data-comando]')) {
        botao.setAttribute('aria-pressed', String(editor.isActive(botao.dataset.marca)))
      }
    },
  })

  for (const botao of caixa.querySelectorAll('[data-comando]')) {
    botao.addEventListener('click', () => editor.chain().focus()[botao.dataset.comando]().run())
  }
  caixa.querySelector('label').addEventListener('click', (e) => {
    e.preventDefault()
    editor.commands.focus()
  })
  // O editor substitui o <textarea>, que continua levando o texto no formulário.
  caixa.querySelector('[data-editor-caixa]').hidden = false
  texto.hidden = true
  caixa.dataset.pronto = ''
}

/** Arquivo ainda subindo (anexo ou imagem colada): o formulário espera. */
function subindo(form) {
  return (
    !!form.querySelector('[data-item][data-enviando]') ||
    [...form.querySelectorAll('[data-editor]')].some((c) => Number(c.dataset.subindo || 0) > 0)
  )
}

/** Os botões de envio esperam os arquivos; "Adicionar tarefa" e "Salvar", também o texto. */
function atualizarBotoes(form) {
  if (!form) return
  const ocupado = subindo(form)
  const vazio = [...form.querySelectorAll('[data-editor] textarea')].every((t) => !t.value.trim())
  const botoes = [...form.querySelectorAll('button[type=submit]')]
  if (form.id) botoes.push(...document.querySelectorAll(`button[type=submit][form="${form.id}"]`))
  for (const botao of botoes) {
    botao.disabled = ocupado || ('exigeTexto' in botao.dataset && vazio)
  }
}

htmx.onLoad((raiz) => {
  if (!window.Tiptap) return
  for (const caixa of raiz.querySelectorAll('[data-editor]:not([data-pronto])')) criarEditor(caixa)
  for (const form of raiz.querySelectorAll('form')) atualizarBotoes(form)
})

// Com arquivo ainda subindo, o formulário espera.
document.addEventListener('submit', (e) => {
  if (subindo(e.target)) e.preventDefault()
})

// --- anexos ---------------------------------------------------------------------------------

function adicionarArquivos(anexador, arquivos) {
  const aviso = anexador.querySelector('[data-aviso]')
  const lista = anexador.querySelector('[data-lista]')
  const modelo = anexador.querySelector('template[data-modelo]')
  const max = Number(anexador.dataset.max)
  aviso.hidden = true
  for (const arquivo of arquivos) {
    if (lista.querySelectorAll('[data-item]:not([data-falhou])').length >= max) {
      aviso.textContent = anexador.dataset.demais
      aviso.hidden = false
      break
    }
    const item = modelo.content.firstElementChild.cloneNode(true)
    item.dataset.enviando = ''
    item.querySelector('[data-nome]').textContent = arquivo.name
    item.querySelector('[data-tamanho]').textContent = formatarTamanho(arquivo.size)
    const remover = item.querySelector('[data-remove-item]')
    remover.setAttribute('aria-label', remover.dataset.rotulo.replace('{nome}', arquivo.name))
    lista.append(item)
    atualizarBotoes(anexador.closest('form'))
    enviarArquivo(arquivo)
      .then((anexo) => {
        const campo = document.createElement('input')
        Object.assign(campo, { type: 'hidden', name: 'attachment_ids', value: anexo.id })
        item.append(campo)
        item.querySelector('[data-icone-pronto]').hidden = false
      })
      .catch((e) => {
        item.dataset.falhou = ''
        const erro = item.querySelector('[data-erro]')
        erro.textContent = e.message
        erro.hidden = false
        item.querySelector('[data-icone-pronto]').hidden = false
      })
      .finally(() => {
        delete item.dataset.enviando
        item.querySelector('[data-icone-enviando]').hidden = true
        atualizarBotoes(anexador.closest('form'))
      })
  }
}

document.addEventListener('click', (e) => {
  const escolher = e.target.closest('[data-escolhe-arquivo]')
  if (escolher) escolher.closest('[data-anexador]').querySelector('input[type=file]').click()
  const item = e.target.closest('[data-remove-item]')?.closest('[data-item]')
  if (item) {
    const form = item.closest('form')
    item.remove()
    atualizarBotoes(form)
  }
})
document.addEventListener('change', (e) => {
  if (!e.target.matches('[data-anexador] input[type=file]')) return
  adicionarArquivos(e.target.closest('[data-anexador]'), e.target.files)
  e.target.value = ''
})
for (const tipo of ['dragover', 'dragleave', 'drop']) {
  document.addEventListener(tipo, (e) => {
    const anexador = e.target.closest?.('[data-anexador]')
    if (!anexador) return
    e.preventDefault()
    const dentro = tipo === 'dragover'
    anexador.classList.toggle('border-primary', dentro)
    anexador.classList.toggle('bg-primary-subtle', dentro)
    if (tipo === 'drop') adicionarArquivos(anexador, e.dataTransfer.files)
  })
}

// --- tempo gasto (hh:mm) --------------------------------------------------------------------

/** Os números entram pela direita, como numa calculadora ("130" → "01:30"). */
function mascararHoraMinuto(texto) {
  const numeros = texto.replace(/\D/g, '').replace(/^0+/, '').slice(-4)
  if (!numeros) return ''
  const n = numeros.padStart(4, '0')
  return `${n.slice(0, 2)}:${n.slice(2)}`
}

document.addEventListener('input', (e) => {
  if (!e.target.matches('[data-duracao]')) return
  // Um horário escolhido na lista já vem no formato.
  if (/^\d{2}:\d{2}$/.test(e.target.value)) return
  e.target.value = mascararHoraMinuto(e.target.value)
})

// --- data e hora ----------------------------------------------------------------------------

const partes = new Intl.DateTimeFormat('en-CA', {
  timeZone: FUSO,
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
})

function agoraNoFuso() {
  const p = Object.fromEntries(partes.formatToParts(new Date()).map((x) => [x.type, x.value]))
  return { data: `${p.year}-${p.month}-${p.day}`, hora: `${p.hour}:${p.minute}` }
}

/** Sem ajuste à mão, o campo mostra a hora atual, que vai andando. */
function acompanharRelogio() {
  const agora = agoraNoFuso()
  for (const campo of document.querySelectorAll('[data-data-hora]')) {
    campo.querySelector('input[type=date]').max = agora.data
    if (campo.querySelector('input[type=hidden]').value === '1') continue
    campo.querySelector('input[type=date]').value = agora.data
    campo.querySelector('input[type=time]').value = agora.hora
  }
}
acompanharRelogio()
setInterval(acompanharRelogio, 10_000)
document.addEventListener('htmx:afterSettle', acompanharRelogio)

function marcarAjuste(campo, ajustado) {
  campo.querySelector('input[type=hidden]').value = ajustado ? '1' : '0'
  campo.querySelector('[data-agora]').disabled = !ajustado
  campo.querySelector('[data-ajustado]').hidden = !ajustado
}
document.addEventListener('input', (e) => {
  const campo = e.target.closest('[data-data-hora]')
  if (campo && e.target.matches('input[type=date], input[type=time]')) marcarAjuste(campo, true)
})
document.addEventListener('click', (e) => {
  const agora = e.target.closest('[data-agora]')
  if (!agora) return
  marcarAjuste(agora.closest('[data-data-hora]'), false)
  acompanharRelogio()
})

// --- pessoas em etiquetas -------------------------------------------------------------------

function opcoesLivres(select) {
  return [...select.options].filter((o) => o.value && o.value !== '*' && !o.hidden)
}

function atualizarTodos(select) {
  const todos = [...select.options].find((o) => o.value === '*')
  if (todos) todos.hidden = todos.disabled = opcoesLivres(select).length === 0
}

// Num formulário de filtro (relatórios), pôr ou tirar uma etiqueta aplica na hora. O foco fica na
// lista da caixa (o × tirado sai da página), e a tela nova o devolve a ela pelo id.
function aplicarFiltro(caixa) {
  const form = caixa.closest('form[data-envia-ao-mudar]')
  if (!form) return
  caixa.querySelector('[data-chips-adiciona], [role=combobox]').focus()
  form.requestSubmit()
}

function adicionarEtiqueta(caixa, valor, nome) {
  const modelo = caixa.querySelector('template[data-modelo]')
  const etiqueta = modelo.content.firstElementChild.cloneNode(true)
  etiqueta.dataset.valor = valor
  etiqueta.querySelector('[data-rotulo]').textContent = nome
  etiqueta.querySelector('input').value = valor
  const remover = etiqueta.querySelector('[data-chips-remove]')
  remover.setAttribute('aria-label', remover.getAttribute('aria-label').replace('{nome}', nome))
  caixa.querySelector('[data-chips-lista]').append(etiqueta)
}

document.addEventListener('change', (e) => {
  if (!e.target.matches('[data-chips-adiciona]')) return
  const select = e.target
  const caixa = select.closest('[data-chips]')
  const escolhidas =
    select.value === '*' ? opcoesLivres(select) : [select.selectedOptions[0]].filter(Boolean)
  for (const opcao of escolhidas) {
    adicionarEtiqueta(caixa, opcao.value, opcao.textContent.trim())
    opcao.hidden = opcao.disabled = true
  }
  select.value = ''
  atualizarTodos(select)
  aplicarFiltro(caixa)
})
document.addEventListener('click', (e) => {
  const remover = e.target.closest('[data-chips-remove]')
  if (!remover) return
  const etiqueta = remover.closest('[data-valor]')
  const caixa = remover.closest('[data-chips]')
  // Na busca de cliente não há select: as opções vêm de novo do servidor, sem os escolhidos.
  const select = caixa.querySelector('[data-chips-adiciona]')
  const opcao = [...(select?.options ?? [])].find((o) => o.value === etiqueta.dataset.valor)
  if (opcao) opcao.hidden = opcao.disabled = false
  etiqueta.remove()
  if (select) atualizarTodos(select)
  // Na cascata (aba Clientes), tirar o cliente só tira a etiqueta e abre a lista: o relatório
  // vem com o próximo escolhido.
  const busca = caixa.querySelector('[data-cliente] [role=combobox]')
  if (busca && caixa.closest('form')?.querySelector('[name=cascata]:checked')) {
    busca.focus()
    htmx.trigger(busca, 'abrir')
    return
  }
  aplicarFiltro(caixa)
})
htmx.onLoad((raiz) => raiz.querySelectorAll('[data-chips-adiciona]').forEach(atualizarTodos))

// --- relatórios (reports/index.html) --------------------------------------------------------

// O formulário aplica pelo HTMX esperando as escolhas seguidas. Uma resposta que chega depois de
// outra escolha (ainda no intervalo de espera) não troca a tela: apagaria a escolha nova; o
// pedido dela vem em seguida.
document.addEventListener('submit', (e) => {
  e.target.dataset.envios = String(Number(e.target.dataset.envios || 0) + 1)
}, true)
document.addEventListener('htmx:beforeRequest', (e) => {
  if (e.detail.target?.id !== 'relatorio') return
  e.detail.xhr.envios = e.detail.elt.dataset.envios
  e.detail.target.setAttribute('aria-busy', 'true')
})
document.addEventListener('htmx:beforeSwap', (e) => {
  // O `elt` do beforeSwap é o alvo (o #relatorio); quem pediu é o `requestConfig.elt`.
  const { xhr, requestConfig } = e.detail
  if (xhr.envios !== undefined && xhr.envios !== requestConfig.elt.dataset.envios) {
    e.detail.shouldSwap = false
  }
  // Os números ainda a caminho são os dos filtros de antes: o pedido deles é cancelado (o
  // #relatorio novo traz o esqueleto, que pede os novos).
  if (e.detail.shouldSwap && e.detail.target?.id === 'relatorio') {
    const pendentes = document.querySelector('#blocos[aria-busy]')
    if (pendentes) htmx.trigger(pendentes, 'htmx:abort')
  }
})
document.addEventListener('htmx:afterRequest', (e) => {
  if (e.detail.target?.id === 'relatorio') e.detail.target.removeAttribute('aria-busy')
})
// O relatório que não chega (erro do servidor, o prazo do nginx, a rede): o HTMX não troca nada,
// e o esqueleto ficaria piscando para sempre. O aviso (reports/_blocks.html, `load_error`)
// aparece no lugar dele e guarda o que repetir: os números (o #blocos) ou o endereço que falhou
// (os filtros, as abas, o detalhar, o Gerar da Clientes geral).
function relatorioFalhou(e) {
  const { target, xhr, requestConfig, pathInfo } = e.detail
  if (target?.id !== 'relatorio' && target?.id !== 'blocos') return
  // A resposta de antes de outra escolha: o pedido dela vem em seguida.
  if (xhr.envios !== undefined && xhr.envios !== requestConfig.elt.dataset.envios) return
  const erro = document.querySelector('[data-relatorio-erro]')
  if (!erro) return
  const blocos = document.getElementById('blocos')
  if (target.id === 'blocos') {
    blocos.hidden = true
    erro.dataset.repete = ''
  } else {
    erro.dataset.repete = pathInfo.finalRequestPath
  }
  erro.hidden = false
  const texto = erro.querySelector('[role=alert]')
  texto.textContent = texto.dataset.texto
}
// Clientes geral: o PDF de um cliente (ou o ZIP, todos) acabou de chegar: "Baixado hoje".
document.addEventListener('baixa:pronta', (e) => {
  const secoes = e.target.matches('[data-baixa-todos]')
    ? document.querySelectorAll('[data-relatorio-cliente]')
    : [e.target.closest('[data-relatorio-cliente]')].filter(Boolean)
  for (const secao of secoes) secao.querySelector('[data-baixado-hoje]').hidden = false
})
document.addEventListener('htmx:responseError', relatorioFalhou)
document.addEventListener('htmx:sendError', relatorioFalhou)
document.addEventListener('click', (e) => {
  if (!e.target.closest('[data-tentar-de-novo]')) return
  const erro = e.target.closest('[data-relatorio-erro]')
  erro.hidden = true
  erro.querySelector('[role=alert]').textContent = ''
  const blocos = document.getElementById('blocos')
  if (erro.dataset.repete) {
    location.assign(erro.dataset.repete)
  } else if (blocos) {
    blocos.hidden = false
    htmx.trigger(blocos, 'tentar')
  }
})
// Avisa o leitor de tela que o relatório mudou (o aviso some e volta, para ser lido de novo).
// Com os números ainda a caminho (o esqueleto, #blocos com aria-busy), o aviso espera por eles;
// os da primeira abertura da página não avisam.
document.addEventListener('htmx:afterSettle', (e) => {
  const aviso = document.getElementById('relatorio-aviso')
  const id = e.detail.target?.id
  if (!aviso || (id !== 'relatorio' && id !== 'blocos')) return
  if (id === 'relatorio' && document.querySelector('#blocos[aria-busy]')) {
    aviso.dataset.pendente = ''
    return
  }
  if (id === 'blocos' && !('pendente' in aviso.dataset)) return
  delete aviso.dataset.pendente
  aviso.textContent = ''
  setTimeout(() => { aviso.textContent = aviso.dataset.texto }, 100)
})

// --- presença (tickets/_presence.html) ------------------------------------------------------

// Com a aba escondida, o trecho não é pedido: "está vendo" é quem tem o chamado à vista. Sem
// isso, o Chrome espaça as consultas das abas de fundo para uma por minuto, mais que a validade
// da presença (45 s), e a pessoa aparecia e sumia.
document.addEventListener('htmx:beforeRequest', (e) => {
  if (document.hidden && e.detail.elt.id === 'presenca') e.preventDefault()
})

// --- cliente (e o chamado da agenda, pelos mesmos data-*) ---------------------------------

function fecharOpcoes(caixa, restaurar = true) {
  const lista = caixa.querySelector('[data-opcoes]')
  lista.hidden = true
  caixa.querySelector('[role=combobox]').setAttribute('aria-expanded', 'false')
  // Texto digitado sem escolher: volta ao cliente escolhido (nas etiquetas, a busca fica vazia).
  const nome = caixa.querySelector('[data-escolhido-nome]')
  if (restaurar) caixa.querySelector('[role=combobox]').value = nome ? nome.value : ''
}

function escolherCliente(caixa, opcao) {
  // Nas etiquetas (filtro dos relatórios), o cliente vira uma etiqueta e o filtro aplica.
  const etiquetas = caixa.closest('[data-chips]')
  if (etiquetas) {
    adicionarEtiqueta(etiquetas, opcao.dataset.id, opcao.dataset.nome)
    fecharOpcoes(caixa)
    aplicarFiltro(etiquetas)
    return
  }
  caixa.querySelector('[data-escolhido]').value = opcao.dataset.id
  caixa.querySelector('[data-escolhido-nome]').value = opcao.dataset.nome
  caixa.querySelector('[role=combobox]').value = opcao.dataset.nome
  fecharOpcoes(caixa, false)
  if ('enviaAoEscolher' in caixa.dataset) caixa.closest('form').requestSubmit()
}

function mostrarOpcoes(lista) {
  lista.hidden = false
  lista.closest('[data-cliente]').querySelector('[role=combobox]').setAttribute('aria-expanded', 'true')
}

document.addEventListener('htmx:afterSwap', (e) => {
  const lista = e.detail.target
  if (!lista.matches?.('[data-opcoes]')) return
  mostrarOpcoes(lista)
})

// Filtro de cliente (as etiquetas): a lista inicial (busca vazia, sem os já escolhidos) é pedida
// logo depois de a página terminar de carregar, e abrir a lista a mostra sem esperar o servidor.
// O endereço inclui os escolhidos: trocar uma etiqueta pede a lista nova.
const opcoesIniciais = new Map()

function enderecoInicial(campo) {
  const url = new URL(campo.getAttribute('hx-get'), location.href)
  url.searchParams.set('q', '')
  campo.closest('[data-chips]').querySelectorAll('[data-chips-lista] input').forEach((i) => {
    url.searchParams.append(i.name, i.value)
  })
  return url.pathname + url.search
}

function preCarregarClientes(raiz) {
  raiz.querySelectorAll?.('[data-chips] [data-cliente] [role=combobox]').forEach((campo) => {
    const url = enderecoInicial(campo)
    if (opcoesIniciais.has(url)) return
    const pedido = fetch(url, { headers: { 'HX-Request': 'true' } })
      // Sessão expirada (HX-Redirect) ou erro: a abertura vai ao servidor, como antes.
      .then((r) => (r.ok && !r.headers.has('HX-Redirect') ? r.text() : Promise.reject(r.status)))
      .catch(() => { opcoesIniciais.delete(url) })
    opcoesIniciais.set(url, pedido)
  })
}
window.addEventListener('load', () => {
  preCarregarClientes(document)
  // Depois do carregamento, também nos trechos trocados pelo HTMX (os filtros dos relatórios).
  htmx.onLoad(preCarregarClientes)
})
// Com a busca vazia e a lista já pedida, a abertura usa ela em vez de ir ao servidor.
document.addEventListener('htmx:beforeRequest', (e) => {
  const campo = e.detail.elt
  if (!campo.matches?.('[data-chips] [data-cliente] [role=combobox]') || campo.value.trim()) return
  const pedido = opcoesIniciais.get(enderecoInicial(campo))
  if (!pedido) return
  e.preventDefault()
  pedido.then((html) => {
    if (html === undefined) return htmx.trigger(campo, 'abrir')
    const lista = campo.closest('[data-cliente]').querySelector('[data-opcoes]')
    if (document.activeElement !== campo || campo.value.trim()) return
    lista.innerHTML = html
    mostrarOpcoes(lista)
  })
})
// Nas etiquetas, o clique na seta (ou fora do texto, no contorno) abre a lista, ou a fecha se
// já estiver aberta, como nos <select>; o foco fica na busca.
document.addEventListener('mousedown', (e) => {
  const contorno = e.target.closest?.('[data-contorno]')
  if (!contorno || e.target.matches('[role=combobox]')) return
  e.preventDefault()
  const caixa = contorno.closest('[data-cliente]')
  const campo = caixa.querySelector('[role=combobox]')
  campo.focus()
  if (caixa.querySelector('[data-opcoes]').hidden) htmx.trigger(campo, 'abrir')
  else fecharOpcoes(caixa)
})
// O clique na lista (numa opção ou na barra de rolagem) não tira o foco da busca: sem isso, a
// barra de rolagem fechava a lista como um clique fora (focusout).
document.addEventListener('mousedown', (e) => {
  if (!e.target.closest?.('[data-opcoes]')) return
  e.preventDefault()
  const opcao = e.target.closest('[data-id]')
  if (opcao) escolherCliente(opcao.closest('[data-cliente]'), opcao)
})
document.addEventListener('keydown', (e) => {
  const campo = e.target.closest?.('[data-cliente] [role=combobox]')
  if (!campo) return
  const caixa = campo.closest('[data-cliente]')
  const lista = caixa.querySelector('[data-opcoes]')
  const opcoes = [...lista.querySelectorAll('[data-id]')]
  const atual = opcoes.findIndex((o) => o.getAttribute('aria-selected') === 'true')
  if (e.key === 'Escape') {
    fecharOpcoes(caixa)
  } else if (e.key === 'ArrowDown' && lista.hidden && caixa.closest('[data-chips]')) {
    // Nas etiquetas, a lista não abre ao receber o foco (o foco volta a ela depois de cada
    // filtro aplicado): abre com a seta.
    e.preventDefault()
    htmx.trigger(campo, 'abrir')
  } else if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && opcoes.length && !lista.hidden) {
    e.preventDefault()
    const proxima = (atual + (e.key === 'ArrowDown' ? 1 : opcoes.length - 1)) % opcoes.length
    opcoes.forEach((o, i) => o.setAttribute('aria-selected', String(i === proxima)))
    campo.setAttribute('aria-activedescendant', opcoes[proxima].id)
    opcoes[proxima].scrollIntoView({ block: 'nearest' })
  } else if (e.key === 'Enter') {
    // Enter escolhe a opção marcada; nunca envia o formulário (como na SPA).
    e.preventDefault()
    if (atual >= 0 && !lista.hidden) escolherCliente(caixa, opcoes[atual])
  }
})
// Ao receber o foco, a lista abre com todos os clientes (não só o já escolhido) e o texto fica
// selecionado: digitar já começa uma busca nova.
document.addEventListener('focusin', (e) => {
  const campo = e.target.closest?.('[data-cliente] [role=combobox]')
  if (!campo || campo.closest('[data-chips]')) return
  campo.select()
  htmx.ajax('GET', campo.getAttribute('hx-get'), { target: campo.closest('[data-cliente]').querySelector('[data-opcoes]') })
})
document.addEventListener('focusout', (e) => {
  const caixa = e.target.closest?.('[data-cliente]')
  if (caixa && !caixa.contains(e.relatedTarget)) fecharOpcoes(caixa)
})

// --- cronômetro do chamado novo (tickets/_novo_form.html) ----------------------------------

// Conta no navegador (o app.js mostra os segundos, data-cronometro) e, no envio, manda os
// segundos contados (`cronometro`): o chamado registrado liga o cronômetro dele já com eles.
function inicioDoCronometro(caixa) {
  const contados = caixa.querySelector('input[name=cronometro]').value
  caixa.inicio = contados === '' ? undefined : Date.now() - Number(contados) * 1000
}
htmx.onLoad((raiz) => raiz.querySelectorAll('[data-cronometro-novo]').forEach(inicioDoCronometro))
document.addEventListener('click', (e) => {
  const botao = e.target.closest('[data-cronometro-inicia], [data-cronometro-descarta]')
  const caixa = botao?.closest('[data-cronometro-novo]')
  if (!caixa) return
  const ligar = botao.matches('[data-cronometro-inicia]')
  caixa.querySelector('input[name=cronometro]').value = ligar ? '0' : ''
  inicioDoCronometro(caixa)
  const conta = caixa.querySelector('[data-cronometro-rodando] > span:last-child')
  delete conta.cronometroDesde
  if (ligar) conta.dataset.cronometro = '0'
  else delete conta.dataset.cronometro
  conta.textContent = '0:00:00'
  caixa.querySelector('[data-cronometro-inicia]').hidden = ligar
  caixa.querySelector('[data-cronometro-rodando]').hidden = !ligar
  caixa.querySelector('[data-cronometro-descarta]').hidden = !ligar
})
// Na captura: antes de o HTMX (ou o navegador) juntar os campos do formulário.
document.addEventListener('submit', (e) => {
  for (const caixa of e.target.querySelectorAll('[data-cronometro-novo]')) {
    if (caixa.inicio === undefined) continue
    const segundos = Math.floor((Date.now() - caixa.inicio) / 1000)
    caixa.querySelector('input[name=cronometro]').value = String(segundos)
  }
}, true)
