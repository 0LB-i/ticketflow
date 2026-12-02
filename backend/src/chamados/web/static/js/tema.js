// Aplica o tema antes da primeira pintura, para não piscar (docs/17 §17.4). Fica em arquivo
// próprio para a Content-Security-Policy não precisar liberar scripts embutidos. A chave é a
// mesma da antiga SPA: quem já tinha escolhido o tema continua com ele.
try {
  var t = localStorage.getItem('tf-tema') || 'automatico'
  var dark =
    t === 'escuro' || (t === 'automatico' && matchMedia('(prefers-color-scheme: dark)').matches)
  if (dark) document.documentElement.classList.add('dark')
  // O menu lateral recolhido (só os ícones), escolhido no botão do cabeçalho (static/js/app.js).
  if (localStorage.getItem('tf-menu') === 'recolhido') document.documentElement.dataset.menu = 'recolhido'
  // O fundo das mensagens do WhatsApp, escolhido no menu do usuário (static/js/app.js); sem
  // escolha, o do tema: Grafite no escuro, Clara no claro.
  var fundo = localStorage.getItem('tf-fundo-whatsapp') || (dark ? 'grafite' : 'clara')
  document.documentElement.dataset.fundoWhatsapp = fundo
} catch (e) {}
