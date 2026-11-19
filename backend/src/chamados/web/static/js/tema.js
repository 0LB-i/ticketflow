// Aplica o tema antes da primeira pintura, para não piscar (docs/17 §17.4). Fica em arquivo
// próprio para a Content-Security-Policy não precisar liberar scripts embutidos. A chave é a
// mesma da antiga SPA: quem já tinha escolhido o tema continua com ele.
try {
  var t = localStorage.getItem('tf-tema') || 'automatico'
  var dark =
    t === 'escuro' || (t === 'automatico' && matchMedia('(prefers-color-scheme: dark)').matches)
  if (dark) document.documentElement.classList.add('dark')
  // O fundo das mensagens do WhatsApp, escolhido no menu do usuário (static/js/app.js).
  var fundo = localStorage.getItem('tf-fundo-whatsapp')
  if (fundo) document.documentElement.dataset.fundoWhatsapp = fundo
} catch (e) {}
