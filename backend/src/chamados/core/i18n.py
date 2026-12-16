"""Idiomas da API (português e inglês).

As mensagens são escritas em português no código; o tratamento de erros (core/errors.py)
traduz o `detail` pelo catálogo abaixo quando a requisição pede inglês. A interface envia o
idioma escolhido no header Accept-Language. Um teste confere que toda mensagem de erro da API
tem tradução.
"""

from typing import Literal

from fastapi import Request

Locale = Literal["pt-BR", "en"]
LOCALES: tuple[Locale, ...] = ("pt-BR", "en")
DEFAULT_LOCALE: Locale = "pt-BR"


def request_locale(request: Request) -> Locale:
    """Primeiro idioma do Accept-Language que o sistema conhece; senão, português."""
    for part in request.headers.get("accept-language", "").split(","):
        tag = part.split(";")[0].strip().lower()
        if tag.startswith("en"):
            return "en"
        if tag.startswith("pt"):
            return "pt-BR"
    return DEFAULT_LOCALE


def translate(text: str, locale: str) -> str:
    return EN.get(text, text) if locale == "en" else text


EN: dict[str, str] = {
    # Títulos dos erros (RFC 9457)
    "Requisição inválida": "Bad request",
    "Não autenticado": "Unauthenticated",
    "Acesso negado": "Forbidden",
    "Não encontrado": "Not found",
    "Método não permitido": "Method not allowed",
    "Conflito": "Conflict",
    "Pré-condição falhou": "Precondition failed",
    "Dados inválidos": "Invalid data",
    "Muitas requisições": "Too many requests",
    "Erro interno": "Internal error",
    "Serviço indisponível": "Service unavailable",
    "Erro": "Error",
    "Banco de dados indisponível": "Database unavailable",
    # Login, sessão e senha
    "E-mail ou senha inválidos.": "Invalid email or password.",
    "Muitas tentativas. Tente de novo mais tarde.": "Too many attempts. Try again later.",
    "Sessão expirada ou inexistente. Entre novamente.": "Session expired. Please sign in again.",
    "Token CSRF ausente ou inválido.": "Missing or invalid CSRF token.",
    "Token de API inválido, expirado ou revogado.": "Invalid, expired or revoked API token.",
    "Este token de API não tem permissão para esta ação.": (
        "This API token does not have permission for this action."
    ),
    "Marque ao menos uma permissão.": "Select at least one permission.",
    "Esta ação só pode ser feita pela interface.": "This action is only available in the app.",
    # Verificação em duas etapas
    "Código inválido.": "Invalid code.",
    "O tempo para digitar o código acabou. Entre de novo.": (
        "The time to enter the code is over. Sign in again."
    ),
    "A verificação em duas etapas já está ligada.": "Two-step verification is already on.",
    "A verificação em duas etapas está desligada.": "Two-step verification is off.",
    "Comece de novo: clique em Ligar.": "Start over: click Turn on.",
    "Código inválido. Confira se o horário do celular está certo.": (
        "Invalid code. Check that your phone's clock is right."
    ),
    "Dê um nome ao token.": "Give the token a name.",
    "Escolha ao menos um grupo ativo para a integração.": (
        "Choose at least one active group for the integration."
    ),
    "Marque só as áreas que a integração pode usar: o papel e os grupos dela decidem.": (
        "Select only the areas the integration can use: its role and groups decide."
    ),
    "Para cancelar o chamado, use cancel_ticket.": "To cancel the ticket, use cancel_ticket.",
    "Uma chamada com este request_id ainda está em andamento.": (
        "A call with this request_id is still in progress."
    ),
    "Este request_id já foi usado com outros dados.": (
        "This request_id was already used with different data."
    ),
    "Token não encontrado.": "Token not found.",
    "Idempotency-Key: de 1 a 255 caracteres.": "Idempotency-Key: 1 to 255 characters.",
    "Uma requisição com esta Idempotency-Key ainda está em andamento.": (
        "A request with this Idempotency-Key is still in progress."
    ),
    "Esta Idempotency-Key já foi usada com outra requisição.": (
        "This Idempotency-Key was already used with a different request."
    ),
    "Troque a senha provisória antes de continuar.": (
        "Change the temporary password before continuing."
    ),
    "Link inválido ou expirado.": "Invalid or expired link.",
    "A senha atual não confere.": "The current password is incorrect.",
    "A senha nova precisa ser diferente da atual.": (
        "The new password must be different from the current one."
    ),
    "A senha precisa ter pelo menos 8 caracteres.": "The password must have at least 8 characters.",
    "A senha pode ter no máximo 256 caracteres.": "The password can have at most 256 characters.",
    "Essa senha é muito comum ou fácil de adivinhar. Escolha outra.": (
        "This password is too common or easy to guess. Choose another one."
    ),
    # Usuários e grupos
    "Usuário não encontrado.": "User not found.",
    "Você não pode excluir o próprio usuário.": "You cannot delete your own user.",
    "Já existe um usuário com este e-mail.": "A user with this email already exists.",
    "Já existe um usuário com este nome de usuário.": "A user with this username already exists.",
    "O usuário precisa ter de 2 a 50 caracteres: letras sem acento, números, ponto, hífen ou "
    "sublinhado.": "The username needs 2 to 50 characters: unaccented letters, digits, dot, "
    "hyphen or underscore.",
    "Papel inválido.": "Invalid role.",
    "O sistema precisa de pelo menos um administrador ativo.": (
        "The system needs at least one active administrator."
    ),
    "Usuário inativo. Reative antes de enviar o link.": (
        "Inactive user. Reactivate before sending the link."
    ),
    "Cadastre um e-mail para este usuário antes de enviar o link.": (
        "Add an email address for this user before sending the link."
    ),
    "Grupo não encontrado.": "Team not found.",
    "Já existe um grupo com este nome.": "A team with this name already exists.",
    "Este usuário não é membro do grupo.": "This user is not a member of the team.",
    # Categorias
    "Categoria não encontrada.": "Category not found.",
    "Grupo padrão não encontrado.": "Default team not found.",
    "Já existe uma categoria com este nome no mesmo nível.": (
        "A category with this name already exists at this level."
    ),
    "As categorias têm no máximo 3 níveis.": "Categories can have at most 3 levels.",
    "Uma categoria não pode ficar abaixo dela mesma.": "A category cannot be placed under itself.",
    # Chamados
    "Você não tem permissão para esta ação.": "You are not allowed to do this.",
    "Você não tem acesso a este chamado.": "You don't have access to this ticket.",
    "Chamado não encontrado.": "Ticket not found.",
    "Cursor inválido.": "Invalid cursor.",
    "IP ou faixa inválida.": "Invalid IP or range.",
    'Responsável: use "me" ou o id.': 'Assignee: use "me" or the id.',
    "Categoria não encontrada ou inativa.": "Category not found or inactive.",
    "Grupo não encontrado ou inativo.": "Team not found or inactive.",
    "Escolha a empresa do usuário com o papel Cliente.": (
        "Choose the company of the user with the Client role."
    ),
    "Quem tem o papel Cliente não entra em grupos.": (
        "Users with the Client role cannot join teams."
    ),
    "Tire a pessoa dos grupos antes de mudar o papel para Cliente.": (
        "Remove the person from their teams before changing the role to Client."
    ),
    "Cliente não encontrado ou inativo.": "Client not found or inactive.",
    "O chamado precisa de um cliente.": "The ticket needs a client.",
    # Anexos
    "Tipo de arquivo não permitido.": "File type not allowed.",
    "O arquivo está vazio.": "The file is empty.",
    "O arquivo passa do limite de 25 MB.": "The file exceeds the 25 MB limit.",
    "Você tem anexos enviados e não salvos demais (limite de 2 GB). Salve ou descarte os"
    " pendentes e tente de novo.": (
        "You have too many uploaded attachments that were not saved (2 GB limit). Save or"
        " discard the pending ones and try again."
    ),
    "O conteúdo do arquivo não corresponde à extensão.": (
        "The file content does not match its extension."
    ),
    "Anexo não encontrado.": "Attachment not found.",
    "Anexo não encontrado ou já usado.": "Attachment not found or already used.",
    "Os anexos deste chamado passariam do limite de 200 MB.": (
        "This ticket's attachments would exceed the 200 MB limit."
    ),
    "O responsável precisa ser um membro ativo do grupo.": (
        "The assignee must be an active member of the team."
    ),
    "Escolha o grupo: a categoria não tem um grupo padrão ativo.": (
        "Choose the team: the category has no active default team."
    ),
    "Escolha o grupo do chamado.": "Choose the ticket's team.",
    "Status não encontrado.": "Status not found.",
    "Informe a cidade.": "Enter the city.",
    "Informe o nome completo.": "Enter the full name.",
    "Informe a razão social.": "Enter the legal name.",
    "Informe o nome fantasia.": "Enter the trade name.",
    "Informe o CPF.": "Enter the CPF.",
    "Informe o CNPJ.": "Enter the CNPJ.",
    "CPF inválido.": "Invalid CPF.",
    "CNPJ inválido.": "Invalid CNPJ.",
    "Já existe um cliente com este CPF/CNPJ.": "A client with this CPF/CNPJ already exists.",
    "Já existe um cliente com este nome.": "A client with this name already exists.",
    "A data de nascimento não pode ficar no futuro.": "The date of birth cannot be in the future.",
    "Telefone inválido: informe o DDD e o número.": (
        "Invalid phone: enter the area code and the number."
    ),
    "RG inválido: só números, até 14.": "Invalid ID (RG): digits only, up to 14.",
    "CEP inválido: são 8 números.": "Invalid postal code (CEP): it has 8 digits.",
    "UF inválida.": "Invalid state.",
    "Informe as horas do contrato.": "Enter the contract hours.",
    "Cliente não encontrado.": "Client not found.",
    "O fim do expediente precisa ser depois do início.": "Working hours must end after they start.",
    "Informe o início e o fim do intervalo, ou nenhum dos dois.": (
        "Enter both the start and the end of the break, or neither."
    ),
    "O intervalo precisa ficar dentro do expediente.": "The break must be within working hours.",
    "O período precisa terminar depois de começar.": "The period must end after it starts.",
    "Data inválida.": "Invalid date.",
    "O período pode ter no máximo 366 dias.": "The period can have at most 366 days.",
    "Não foi possível gerar o PDF com estes filtros.": (
        "The PDF could not be generated with these filters."
    ),
    "Não foi possível gerar os PDFs com estes filtros.": (
        "The PDFs could not be generated with these filters."
    ),
    "Não foi possível gerar o CSV com estes filtros.": (
        "The CSV could not be generated with these filters."
    ),
    "Você só pode ver os seus próprios números.": "You can only see your own numbers.",
    "Informe o nome do status.": "Enter the status name.",
    "Já existe um status com este nome.": "A status with this name already exists.",
    "Envie todos os status, cada um uma vez.": "Send every status, each one once.",
    "Este é o único status com este comportamento. Crie outro antes de remover.": (
        "This is the only status with this behavior. Create another one before removing it."
    ),
    "O início não pode ficar no futuro.": "The start cannot be in the future.",
    "Você só registra chamados nos grupos de que é membro.": (
        "You can only create tickets in teams you are a member of."
    ),
    "Só o supervisor do grupo registra um chamado já concluído.": (
        "Only the team supervisor can create an already closed ticket."
    ),
    "Escreva o comentário.": "Write the comment.",
    "Comentário não encontrado.": "Comment not found.",
    "A data da tarefa não pode ficar no futuro.": "The task date cannot be in the future.",
    "A data de conclusão não pode ficar no futuro.": "The completion date cannot be in the future.",
    "A data de conclusão só vale num status concluído ou cancelado.": (
        "The completion date only applies to a closed or canceled status."
    ),
    "Só o autor altera a tarefa.": "Only the author can change the task.",
    "O chamado já está neste grupo.": "The ticket is already in this team.",
    "O chamado foi alterado por outra pessoa. Recarregue e tente de novo.": (
        "The ticket was changed by someone else. Reload and try again."
    ),
    "Informe o motivo da transferência.": "Give a reason for the transfer.",
    "Escreva o comentário: ele é obrigatório nesta mudança.": (
        "Write the comment: it is required for this change."
    ),
    "Escreva o comentário do tempo gasto.": "Write a comment for the time spent.",
    "Escolha o código de resolução.": "Choose the resolution code.",
    # Configurações
    "Logotipo inválido: envie uma imagem PNG, JPEG ou WebP.": (
        "Invalid logo: upload a PNG, JPEG or WebP image."
    ),
    "O logotipo pode ter no máximo 256 KB.": "The logo can be at most 256 KB.",
    "Nenhum logotipo cadastrado.": "No logo uploaded.",
    # Meu perfil
    "Foto inválida: envie uma imagem PNG, JPEG ou WebP.": (
        "Invalid photo: upload a PNG, JPEG or WebP image."
    ),
    "A foto pode ter no máximo 5 MB.": "The photo can be at most 5 MB.",
    "Nenhuma foto cadastrada.": "No photo uploaded.",
    # Agenda
    "Compromisso não encontrado.": "Event not found.",
    "Participante inválido.": "Invalid guest.",
    "Informe o título do compromisso.": "Enter the event title.",
    "O título pode ter até 200 caracteres.": "The title can have up to 200 characters.",
    "O fim do compromisso precisa ser depois do início.": "The event must end after it starts.",
    "Só quem criou o compromisso pode alterá-lo.": "Only the creator can change this event.",
    "Só quem criou o compromisso pode removê-lo.": "Only the creator can delete this event.",
    # Implantações: o grupo dono e a cor do status
    "Grupo inválido.": "Invalid group.",
    "Cor inválida.": "Invalid color.",
    # Chat interno
    "Pessoa não encontrada.": "Person not found.",
    "Mensagem não encontrada.": "Message not found.",
    "Só quem mandou a mensagem pode apagá-la.": "Only the sender can delete this message.",
    "Só quem mandou a mensagem pode reenviá-la.": "Only the sender can resend this message.",
    "Escolha para quem encaminhar.": "Choose who to forward to.",
    "Esta pessoa não tem telefone no cadastro.": "This person has no phone number on file.",
    "Só dá para editar até 24 horas depois do envio.": (
        "You can only edit up to 24 hours after sending."
    ),
    # Conexões externas: o assistente de IA no chat interno
    "O assistente não respondeu: confira o endereço e se o servidor de API dele está ligado.": (
        "The assistant did not answer: check the address and whether its API server is running."
    ),
    "O assistente recusou a chave.": "The assistant refused the key.",
    "O assistente recusou o pedido.": "The assistant refused the request.",
    "O assistente respondeu sem texto.": "The assistant answered without text.",
    "Não consegui responder agora. Tente de novo daqui a pouco.": (
        "I couldn't answer right now. Please try again in a moment."
    ),
    "Escreva o endereço do assistente, com http:// ou https://.": (
        "Enter the assistant's address, with http:// or https://."
    ),
    "Escreva a chave do assistente.": "Enter the assistant's key.",
    "Com o endereço novo, escreva a chave de novo.": "With the new address, enter the key again.",
    "Conexão não encontrada.": "Connection not found.",
    "Dê um nome à conexão.": "Give the connection a name.",
    "Escolha a integração em nome de quem o assistente responde.": (
        "Choose the integration the assistant answers as."
    ),
    # Implantações
    "Lista não encontrada.": "List not found.",
    "Informe o nome da lista.": "Enter the list name.",
    "O nome da lista pode ter até 120 caracteres.": "The list name can have up to 120 characters.",
    "Só quem criou a lista ou o supervisor do grupo muda o dono.": (
        "Only whoever created the list or the group supervisor can change the owner."
    ),
    "Só quem criou a lista ou o supervisor do grupo a apaga.": (
        "Only whoever created the list or the group supervisor can delete it."
    ),
    "Linha não encontrada.": "Row not found.",
    "Coluna não encontrada.": "Column not found.",
    "O texto da célula pode ter até 200 caracteres.": "A cell can have up to 200 characters.",
    "Informe o nome da coluna.": "Enter the column name.",
    "O nome da coluna pode ter até 60 caracteres.": (
        "The column name can have up to 60 characters."
    ),
    "Tipo de coluna inválido.": "Invalid column type.",
    "Largura inválida.": "Invalid width.",
    "A lista mudou enquanto você arrastava. Tente de novo.": (
        "The list changed while you were dragging. Try again."
    ),
    "O nome do status pode ter até 40 caracteres.": "The status name can have up to 40 characters.",
    "Cliente inválido.": "Invalid client.",
    "Informe o nome da linha.": "Enter the row name.",
    "O nome da linha pode ter até 120 caracteres.": "The row name can have up to 120 characters.",
    "Escolha um cliente ou escreva um nome.": "Choose a client or type a name.",
    "A linha de um cliente leva o nome do cadastro.": (
        "A client row takes its name from the client record."
    ),
    "Já há uma linha com esse nome.": "There is already a row with that name.",
    "Escolha o arquivo da planilha.": "Choose the spreadsheet file.",
    "A planilha pode ter até 256 KB.": "The spreadsheet can have up to 256 KB.",
    "A prévia veio grande demais. Envie a planilha de novo.": (
        "The preview is too large. Upload the spreadsheet again."
    ),
    "Não foi possível ler a planilha. Envie um arquivo CSV.": (
        "The spreadsheet could not be read. Send a CSV file."
    ),
    "A planilha precisa do cabeçalho e de pelo menos uma linha.": (
        "The spreadsheet needs the header and at least one row."
    ),
    "A planilha pode ter até 1000 linhas.": "The spreadsheet can have up to 1000 rows.",
    "A planilha pode ter até 100 colunas.": "The spreadsheet can have up to 100 columns.",
    "Escolha ao menos uma coluna ou uma linha para importar.": (
        "Choose at least one column or row to import."
    ),
    "O mesmo cliente foi escolhido em duas linhas.": "The same client was chosen for two rows.",
    "Uma célula da planilha passa de 200 caracteres.": (
        "A spreadsheet cell has more than 200 characters."
    ),
    # Mensagens rápidas
    "Mensagem rápida não encontrada.": "Quick reply not found.",
    "O atalho pode ter até 30 letras, números, - ou _ (sem espaços).": (
        "The shortcut can have up to 30 letters, numbers, - or _ (no spaces)."
    ),
    "Você já tem uma mensagem rápida com este atalho.": (
        "You already have a quick reply with this shortcut."
    ),
    # Ferramentas
    "Link não encontrado.": "Link not found.",
    "Escreva o nome do link (até 80 caracteres).": "Enter the link name (up to 80 characters).",
    "Endereço inválido: use um link http:// ou https://.": (
        "Invalid address: use an http:// or https:// link."
    ),
    "A categoria vai até 40 caracteres e a descrição até 200.": (
        "The category takes up to 40 characters and the description up to 200."
    ),
    # Chat do WhatsApp
    "A ponte do WhatsApp não está rodando.": "The WhatsApp bridge is not running.",
    "O número está desconectado do WhatsApp.": "The number is disconnected from WhatsApp.",
    "A ponte do WhatsApp recusou o pedido.": "The WhatsApp bridge refused the request.",
    "Conversa não encontrada.": "Conversation not found.",
    "A descrição passou do limite de 2048 caracteres.": (
        "The description is over the 2048-character limit."
    ),
    "Participante ou ação inválidos.": "Invalid participant or action.",
    "O WhatsApp não fez a mudança: confira se a pessoa ainda está no grupo.": (
        "WhatsApp didn't make the change: check that the person is still in the group."
    ),
    "Convite inválido.": "Invalid invite.",
    "Informe o telefone com o código do país e o DDD.": (
        "Enter the phone number with the country and area codes."
    ),
    "Este número não tem WhatsApp.": "This number doesn't have WhatsApp.",
    "Nenhum dos números tem WhatsApp.": "None of the numbers have WhatsApp.",
    "A conversa com este número foi bloqueada por um responsável pelo número.": (
        "The conversation with this number was blocked by one of the number's managers."
    ),
    "Só os responsáveis pelo número tiram o número de um grupo.": (
        "Only the number's managers can make it leave a group."
    ),
    "Sem permissão para editar clientes.": "You don't have permission to edit clients.",
    "Só o telefone do Brasil, com o DDD, entra no cadastro do cliente.": (
        "Only a Brazilian phone, with the area code, goes into the client record."
    ),
    "O cliente já tem 20 telefones.": "The client already has 20 phones.",
    "Só os responsáveis pelo número escolhem o cliente da conversa.": (
        "Only the number's managers choose the conversation's client."
    ),
    "Só os responsáveis pelo número criam, editam e apagam etiquetas.": (
        "Only the number's managers create, edit and delete labels."
    ),
    "Informe o nome da etiqueta.": "Enter the label name.",
    "O nome da etiqueta passou do limite de 40 caracteres.": (
        "The label name is over the 40-character limit."
    ),
    "Já existe uma etiqueta com este nome.": "A label with this name already exists.",
    "Escolha uma das cores.": "Choose one of the colors.",
    "Etiqueta não encontrada.": "Label not found.",
    "A mensagem não saiu: ela cita o que não é do cliente desta conversa. Tire e mande de novo:": (
        "The message was not sent: it mentions what doesn't belong to this conversation's client. "
        "Remove it and send again:"
    ),
    "Escolha ao menos um grupo do WhatsApp.": "Choose at least one WhatsApp group.",
    "O grupo escolhido não é de um dos números do token.": (
        "The chosen group isn't from one of the token's numbers."
    ),
    "Muitas mensagens por este número do WhatsApp em pouco tempo. Espere um minuto.": (
        "Too many messages from this WhatsApp number in a short time. Wait a minute."
    ),
    "Muitas mensagens nesta conversa em pouco tempo. Espere um minuto.": (
        "Too many messages in this conversation in a short time. Wait a minute."
    ),
    "Você não tem acesso a este número do WhatsApp.": (
        "You don't have access to this WhatsApp number."
    ),
    "Escreva a mensagem.": "Write the message.",
    "O arquivo desta mensagem ainda não foi baixado; ela não pode ser encaminhada.": (
        "This message's file hasn't been downloaded yet, so it can't be forwarded."
    ),
    "Não foi possível obter a localização.": "Could not get the location.",
    "Escreva a resposta automática para ligá-la.": "Write the automatic reply to turn it on.",
    "A pausa precisa ser de 1 a 1440 minutos.": "The pause must be from 1 to 1440 minutes.",
    "O intervalo máximo entre os grupos precisa ser de 5 a 600 segundos.": (
        "The maximum interval between groups must be from 5 to 600 seconds."
    ),
    "Escolha uma data e hora no futuro para o envio.": "Choose a future date and time to send.",
    "Este número ainda não tem grupos para receber a mensagem.": (
        "This number has no groups to receive the message yet."
    ),
    "Envio não encontrado.": "Send not found.",
    "Escolha uma foto, um vídeo ou um áudio.": "Choose a photo, a video or an audio file.",
    "Não foi possível preparar o áudio gravado.": "The recorded audio could not be prepared.",
    "Este envio já saiu ou foi cancelado.": "This send has already gone out or was canceled.",
    "A mensagem ainda não foi enviada ao WhatsApp.": (
        "The message hasn't been sent to WhatsApp yet."
    ),
    "Só dá para editar o texto de uma mensagem que você mandou.": (
        "You can only edit the text of a message you sent."
    ),
    "O WhatsApp só deixa editar até 15 minutos depois do envio.": (
        "WhatsApp only allows editing up to 15 minutes after sending."
    ),
    "Escolha um emoji para reagir.": "Choose an emoji to react.",
    "Escolha por quanto tempo fixar.": "Choose how long to pin.",
    "Escolha por quanto tempo silenciar.": "Choose how long to mute.",
    "GIF não encontrado.": "GIF not found.",
    "O WhatsApp só deixa apagar para todos até 2 dias depois do envio.": (
        "WhatsApp only allows deleting for everyone up to 2 days after sending."
    ),
    "Escolha um contato ou informe o nome e o telefone.": (
        "Choose a contact or enter the name and phone number."
    ),
    "Informe o telefone do contato com o código do país e o DDD.": (
        "Enter the contact's phone number with the country and area codes."
    ),
    "A mensagem passou do limite de 4096 caracteres.": (
        "The message is over the 4096-character limit."
    ),
    "Número do WhatsApp não encontrado.": "WhatsApp number not found.",
    "Informe o nome do número.": "Enter the number's name.",
    "Os responsáveis precisam ser membros do grupo.": "Managers must be members of the group.",
    "Espaço em disco insuficiente para guardar o arquivo. Avise quem administra o servidor.": (
        "Not enough disk space to store the file. Let the server administrator know."
    ),
    "Arquivo não encontrado.": "File not found.",
    "O WhatsApp não deixou: o número precisa ser administrador do grupo.": (
        "WhatsApp refused: the number must be a group admin."
    ),
    "O nome passou do limite de 100 caracteres.": "The name is over the 100-character limit.",
    "Esta conversa não é um grupo.": "This chat is not a group.",
    "Informe o nome do grupo.": "Enter the group name.",
    "O nome do grupo passou do limite de 100 caracteres.": (
        "The group name is over the 100-character limit."
    ),
    "Informe os números com o código do país e o DDD.": (
        "Enter the numbers with the country and area codes."
    ),
    "Escolha uma foto (JPG, PNG ou WebP).": "Choose a photo (JPG, PNG or WebP).",
    "Só os responsáveis pelo número bloqueiam conversas.": (
        "Only the number's managers can block chats."
    ),
}
