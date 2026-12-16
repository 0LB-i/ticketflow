// Converte uma mensagem da Baileys no evento simples que o TicketFlow grava. Puro (sem socket),
// para os testes (content.test.js).

import { createDecipheriv, hkdfSync } from 'node:crypto';

import { areJidsSameUser, jidNormalizedUser, normalizeMessageContent, proto } from '@whiskeysockets/baileys';

// Conversas que não são de ninguém: status, canais e listas de transmissão.
function ignoredJid(jid) {
  return jid === 'status@broadcast' || jid.endsWith('@newsletter') || jid.endsWith('@broadcast');
}

// O número de telefone quando a Baileys o conhece: com os LIDs (identificadores sem o número), o
// mesmo contato pode chegar de um jeito ou de outro, e a conversa precisa ser uma só.
export function preferPhone(jid, alt) {
  if (!jid) return null;
  if (jid.endsWith('@lid') && alt) return jidNormalizedUser(alt);
  return jidNormalizedUser(jid);
}

function timestamp(value) {
  if (value && typeof value === 'object' && typeof value.toNumber === 'function') return value.toNumber();
  const number = Number(value);
  return Number.isFinite(number) && number > 0 ? number : Math.floor(Date.now() / 1000);
}

// O tipo e o tamanho do arquivo, nas mensagens com mídia (a ponte baixa depois).
function media(inner) {
  const size = Number(inner?.fileLength?.toNumber?.() ?? inner?.fileLength);
  return { mime: inner?.mimetype || null, size: Number.isFinite(size) && size > 0 ? size : null };
}

// O telefone do contato (só os dígitos): o `waid` do WhatsApp ou, sem ele, o primeiro TEL do vCard.
export function vcardPhone(vcard) {
  if (typeof vcard !== 'string') return null;
  const waid = vcard.match(/waid=(\d+)/i);
  const tel = waid ? waid[1] : vcard.match(/^TEL[^:\n]*:([^\n]+)$/im)?.[1];
  const digits = String(tel || '').replace(/\D/g, '');
  return digits.length >= 8 ? digits : null;
}

// O vCard de um contato mandado daqui: o nome e o telefone (com o `waid`, o WhatsApp mostra o botão
// de conversar com ele).
export function vcard(name, phone) {
  const fn = String(name).replace(/[\r\n]+/g, ' ').replace(/([\\,;])/g, '\\$1');
  const digits = String(phone).replace(/\D/g, '');
  return ['BEGIN:VCARD', 'VERSION:3.0', `FN:${fn}`, `TEL;type=CELL;type=VOICE;waid=${digits}:+${digits}`, 'END:VCARD'].join('\n');
}

// A chave de uma mensagem nossa, para apagar para todos (sendMessage com { delete }) ou editar
// (com { text, edit }).
export function ownKey(jid, id) {
  return { remoteJid: jid, fromMe: true, id: String(id) };
}

// O conteúdo do sendMessage do que não é arquivo: a localização, um contato ou o texto; null sem
// nenhum deles. Encaminhado, com a marca do WhatsApp.
// Quem o envio marca com @ (o TicketFlow manda os jids escolhidos na lista do @): só os jids de
// pessoa, sem repetir. No texto, o @ com os dígitos de cada um (o WhatsApp mostra o nome).
export function mentionJids(list) {
  const valid = (Array.isArray(list) ? list : []).filter((jid) => typeof jid === 'string' && /^\d+@(s\.whatsapp\.net|lid)$/.test(jid));
  return [...new Set(valid)];
}

export function sendContent({ text, location, contact, forwarded, mentions } = {}) {
  let content = null;
  if (location && Number.isFinite(Number(location.latitude)) && Number.isFinite(Number(location.longitude))) {
    content = {
      location: {
        degreesLatitude: Number(location.latitude),
        degreesLongitude: Number(location.longitude),
        name: location.name || undefined,
      },
    };
  } else if (contact?.name && contact?.phone) {
    content = { contacts: { displayName: contact.name, contacts: [{ displayName: contact.name, vcard: vcard(contact.name, contact.phone) }] } };
  } else if (text) {
    content = { text };
    const jids = mentionJids(mentions);
    if (jids.length) content.mentions = jids;
  }
  if (content && forwarded) content.contextInfo = FORWARDED;
  return content;
}

// As mensagens de empresas (botões, listas, modelos e as interativas) viram texto: o título em
// negrito, o corpo, o rodapé em itálico e os botões e as opções da lista como itens (o botão de
// link com o endereço, o de ligar com o número, o Pix com a chave ou o código). O arquivo do
// cabeçalho vem como arquivo quando a Baileys sabe baixá-lo (botões e modelo); senão, um aviso.
const OPEN_ON_PHONE = '(abra no celular para ver)';
const FILE_ON_PHONE = `📎 Esta mensagem tem um arquivo ${OPEN_ON_PHONE}`;

function lines(...parts) {
  const text = parts.flat(Infinity).filter((part) => typeof part === 'string' && part.trim()).join('\n\n').trim();
  return text || null;
}

// O marcador em cada linha (o da formatação não passa de uma linha), e não na que já o tem.
function mark(marker, text) {
  if (typeof text !== 'string' || !text.trim()) return null;
  return text
    .trim()
    .split('\n')
    .map((line) => (line.trim() && !line.includes(marker) ? `${marker}${line.trim()}${marker}` : line))
    .join('\n');
}

const bold = (text) => mark('*', text);
const italic = (text) => mark('_', text);

function items(labels) {
  const list = labels
    .flat()
    .filter((label) => typeof label === 'string' && label.trim())
    .map((label) => `• ${label.trim()}`);
  return list.length ? list.join('\n') : null;
}

const labelled = (label, value) => (label && value ? `${label}: ${value}` : label || value || null);

// A opção da lista: o título e a descrição ("Plus — R$ 99/mês"), ou só um deles.
const row = (r) => [r?.title, r?.description].filter((part) => part?.trim()).join(' — ') || null;

function sections(list) {
  return (list || []).map((section) => lines(bold(section?.title), items((section?.rows || []).map(row))));
}

function templateButton(button) {
  if (button?.urlButton) return labelled(button.urlButton.displayText, button.urlButton.url);
  if (button?.callButton) return labelled(button.callButton.displayText, button.callButton.phoneNumber);
  return button?.quickReplyButton?.displayText;
}

function money(amount, currency) {
  const value = Number(amount?.value) / (Number(amount?.offset) || 100);
  if (!Number.isFinite(value)) return null;
  const text = value.toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return currency && currency !== 'BRL' ? `${currency} ${text}` : `R$ ${text}`;
}

// O Pix das faturas: a chave (Pix estático) ou o código copia e cola (dinâmico), com o valor.
function pix(params) {
  return (params.payment_settings || []).flatMap((setting) => {
    const fixed = setting?.pix_static_code;
    const dynamic = setting?.pix_dynamic_code;
    if (dynamic?.code) return [`Pix copia e cola: ${dynamic.code}`];
    if (fixed?.key) return [`Pix (${fixed.key_type || 'chave'}): ${fixed.key}${fixed.merchant_name ? ` — ${fixed.merchant_name}` : ''}`];
    return [];
  });
}

function nativeFlowButtons(buttons) {
  const labels = [];
  const lists = [];
  for (const button of buttons || []) {
    let params = {};
    try {
      params = JSON.parse(button?.buttonParamsJson || '{}') || {};
    } catch {
      params = {};
    }
    if (Array.isArray(params.sections)) {
      lists.push(lines(bold(params.title), sections(params.sections)));
      continue;
    }
    const total = params.total_amount ? money(params.total_amount, params.currency) : null;
    const payment = pix(params);
    if (payment.length || total) {
      labels.push(total ? `Valor: ${total}` : null, ...payment);
      continue;
    }
    const label = params.display_text || params.title;
    const target = params.url || params.phone_number || params.copy_code;
    labels.push(label || target ? labelled(label, target) : `Botão ${OPEN_ON_PHONE}`);
  }
  return [items(labels), lists];
}

const hasMedia = (part) => Boolean(part?.imageMessage || part?.documentMessage || part?.videoMessage);

function interactiveText(inner) {
  if (!inner) return null;
  const header = inner.header;
  return lines(
    bold(header?.title),
    header?.subtitle,
    inner.body?.text,
    italic(inner.footer?.text),
    nativeFlowButtons(inner.nativeFlowMessage?.buttons),
    (inner.carouselMessage?.cards || []).map(interactiveText),
    header?.hasMediaAttachment || hasMedia(header) ? FILE_ON_PHONE : null,
  );
}

function templateText(inner) {
  const hydrated = inner?.hydratedTemplate || inner?.hydratedFourRowTemplate;
  if (!hydrated) return interactiveText(inner?.interactiveMessageTemplate);
  return lines(
    bold(hydrated.hydratedTitleText),
    hydrated.hydratedContentText,
    italic(hydrated.hydratedFooterText),
    items((hydrated.hydratedButtons || []).map(templateButton)),
    // O arquivo do modelo só baixa no hydratedFourRowTemplate (headerMedia); no outro, o aviso.
    hasMedia(hydrated) && !inner?.hydratedFourRowTemplate ? FILE_ON_PHONE : null,
  );
}

function businessText(type, inner) {
  switch (type) {
    case 'buttonsMessage':
      return lines(
        bold(inner.text),
        inner.contentText,
        italic(inner.footerText),
        items((inner.buttons || []).map((button) => button?.buttonText?.displayText)),
      );
    case 'listMessage':
      return lines(bold(inner.title), inner.description, italic(inner.footerText), sections(inner.sections));
    case 'templateMessage':
      return templateText(inner);
    case 'highlyStructuredMessage':
      return templateText(inner.hydratedHsm);
    case 'interactiveMessage':
      return interactiveText(inner);
    // A resposta do cliente a uma delas: o botão ou a opção que ele escolheu.
    case 'buttonsResponseMessage':
    case 'templateButtonReplyMessage':
      return inner.selectedDisplayText || null;
    case 'listResponseMessage':
      return inner.title || inner.description || null;
    case 'interactiveResponseMessage': {
      if (inner.body?.text) return inner.body.text;
      try {
        const params = JSON.parse(inner.nativeFlowResponseMessage?.paramsJson || '{}') || {};
        return params.description || params.title || null;
      } catch {
        return null;
      }
    }
    default:
      return undefined;
  }
}

// O arquivo do cabeçalho que a Baileys baixa (o extractMessageContent dela): o dos botões e o do
// modelo hydratedFourRowTemplate.
function headerMedia(type, inner) {
  const holder = type === 'buttonsMessage' ? inner : type === 'templateMessage' ? inner.hydratedFourRowTemplate : null;
  if (holder?.imageMessage) return { kind: 'image', ...media(holder.imageMessage) };
  if (holder?.videoMessage) return { kind: 'video', ...media(holder.videoMessage) };
  if (holder?.documentMessage) {
    return { kind: 'document', file_name: holder.documentMessage.fileName || null, ...media(holder.documentMessage) };
  }
  return null;
}

// O tipo do conteúdo, como o getContentType da Baileys, mas sem as chaves do grupo: ela junta as
// partes cifradas na ordem em que chegam, e a chave "fast ratchet" (que o getContentType não pula)
// vinha antes da mensagem e virava o tipo ("não suportada").
const KEYS = new Set(['senderKeyDistributionMessage', 'fastRatchetKeySenderKeyDistributionMessage']);

export function contentType(content) {
  return Object.keys(content || {}).find((k) => (k === 'conversation' || k.includes('Message')) && !KEYS.has(k) && content[k] != null);
}

// Tipo e texto de cada conteúdo; nas mídias, a legenda e o tipo e o tamanho do arquivo.
function describe(content) {
  const type = contentType(content);
  const inner = type ? content[type] : null;
  switch (type) {
    case 'conversation':
      return { kind: 'text', text: content.conversation };
    case 'extendedTextMessage':
      return { kind: 'text', text: inner.text };
    case 'imageMessage':
      return { kind: 'image', text: inner.caption || null, ...media(inner) };
    case 'videoMessage':
      return { kind: inner.gifPlayback ? 'gif' : 'video', text: inner.caption || null, ...media(inner) };
    case 'audioMessage':
      return { kind: inner.ptt ? 'voice' : 'audio', text: null, ...media(inner) };
    case 'documentMessage':
      return { kind: 'document', text: inner.caption || null, file_name: inner.fileName || null, ...media(inner) };
    // Os envelopes: o conteúdo de dentro (a enquete com imagens chega no V4).
    case 'documentWithCaptionMessage':
    case 'botInvokeMessage':
    case 'pollCreationMessageV4':
      return describe(inner.message || {});
    case 'stickerMessage':
      return { kind: 'sticker', text: null, ...media(inner) };
    case 'locationMessage':
    case 'liveLocationMessage':
      return {
        kind: 'location',
        text: inner.name || inner.address || null,
        latitude: Number.isFinite(inner.degreesLatitude) ? inner.degreesLatitude : null,
        longitude: Number.isFinite(inner.degreesLongitude) ? inner.degreesLongitude : null,
      };
    // O convite para um grupo (o que mandamos a quem a privacidade não deixa adicionar, ou o que
    // chega): o nome do grupo e o recado.
    case 'groupInviteMessage':
      return { kind: 'text', text: lines(bold(`Convite para o grupo ${inner.groupName || ''}`.trim()), inner.caption) };
    case 'contactMessage':
      return { kind: 'contact', text: inner.displayName || null, phone: vcardPhone(inner.vcard) };
    case 'contactsArrayMessage': {
      // Vários contatos: o primeiro (o nome dele, ou o resumo que o WhatsApp manda).
      const first = inner.contacts?.[0];
      return { kind: 'contact', text: first?.displayName || inner.displayName || null, phone: vcardPhone(first?.vcard) };
    }
    // A enquete: a pergunta em negrito e as opções; quando vale mais de uma (0 é sem limite), o
    // aviso. Os votos não aparecem (chegam cifrados, nos pollUpdateMessage).
    case 'pollCreationMessage':
    case 'pollCreationMessageV2':
    case 'pollCreationMessageV3':
    case 'pollCreationMessageV5': {
      const options = (inner.options || []).map((option) => option?.optionName).filter((name) => name?.trim());
      return {
        kind: 'poll',
        text: lines(
          bold(inner.name),
          options.map((name) => `○ ${name.trim()}`).join('\n'),
          options.length && inner.selectableOptionsCount !== 1 ? italic('Pode escolher mais de uma opção') : null,
        ),
      };
    }
    // Avisos internos do protocolo (chaves, os votos das enquetes; o apagar, o editar e as reações
    // saem antes).
    case 'protocolMessage':
    case 'pollUpdateMessage':
    case 'senderKeyDistributionMessage':
    case 'messageContextInfo':
    case undefined:
      return null;
    default: {
      if (!inner || typeof inner !== 'object') return { kind: 'other', text: null };
      const text = businessText(type, inner);
      const file = headerMedia(type, inner);
      if (file) return { ...file, text: text || null };
      return text ? { kind: 'text', text } : { kind: 'other', text: null };
    }
  }
}

// O contexto da mensagem (a respondida e se veio encaminhada); o texto simples não tem.
function contextOf(content) {
  const type = contentType(content);
  const inner = type ? content[type] : null;
  if (type === 'documentWithCaptionMessage') return contextOf(inner?.message || {});
  return inner && typeof inner === 'object' ? inner.contextInfo || null : null;
}

// Quem a mensagem marca (@): o que aparece no texto depois do @ (o número ou o LID) → o jid. A
// ponte troca o LID pelo número quando a Baileys o sabe (withPhones); null sem nenhum.
function mentionsOf(context) {
  const mentions = {};
  for (const jid of context?.mentionedJid || []) {
    if (typeof jid !== 'string' || !jid.includes('@')) continue;
    const normalized = jidNormalizedUser(jid);
    mentions[normalized.split('@')[0]] = normalized;
  }
  return Object.keys(mentions).length ? mentions : null;
}

// O texto novo da mensagem editada; aceita também o aviso de edição inteiro (o protocolMessage).
function editedText(message) {
  const content = normalizeMessageContent(message);
  const protocol = content?.protocolMessage;
  if (protocol) return Number(protocol.type) === 14 ? editedText(protocol.editedMessage) : null;
  return content ? describe(content)?.text || null : null;
}

const SECRET_MESSAGE_EDIT = 2; // proto.Message.SecretEncryptedMessage.SecretEncType.MESSAGE_EDIT

// O messageSecret da mensagem (a chave dela que abre a edição cifrada); null sem ele.
export function messageSecretOf(msg) {
  const value = msg?.message?.messageContextInfo?.messageSecret ?? normalizeMessageContent(msg?.message)?.messageContextInfo?.messageSecret;
  if (!value?.length) return null;
  return typeof value === 'string' ? Buffer.from(value, 'base64') : Buffer.from(value);
}

// Quem escreveu a mensagem, de todos os jeitos que ele pode aparecer (o número e o LID, sem o
// aparelho): no grupo, o participante; na individual, o contato ou nós (`me`).
export function authorJids(key, me = []) {
  const jids = key?.fromMe ? me : key?.participant ? [key.participant, key.participantAlt] : [key?.remoteJid, key?.remoteJidAlt];
  return [...new Set(jids.filter(Boolean).map((jid) => jidNormalizedUser(jid)))];
}

// Abre a edição cifrada (como a whatsmeow, msgsecret.go): a chave é o HKDF-SHA256 do messageSecret
// da original com o id dela, quem a escreveu, quem editou e "Message Edit"; o conteúdo, AES-256-GCM
// (o selo nos últimos 16 bytes). Quem escreveu e quem editou são a mesma pessoa, mas pode estar
// pelo número ou pelo LID: tenta cada par (o selo do GCM só confere com o certo). Devolve a
// mensagem com o texto novo, ou null.
export function openSecretEdit(encrypted, secret, jids) {
  const id = encrypted?.targetMessageKey?.id;
  const iv = encrypted?.encIv;
  const payload = Buffer.from(encrypted?.encPayload || []);
  if (!id || !secret?.length || !iv?.length || payload.length <= 16) return null;
  for (const original of jids) {
    for (const editor of jids) {
      const key = Buffer.from(hkdfSync('sha256', secret, Buffer.alloc(0), `${id}${original}${editor}Message Edit`, 32));
      try {
        const decipher = createDecipheriv('aes-256-gcm', key, Buffer.from(iv));
        decipher.setAuthTag(payload.subarray(-16));
        const plain = Buffer.concat([decipher.update(payload.subarray(0, -16)), decipher.final()]);
        return proto.Message.decode(plain);
      } catch {
        // não é este par
      }
    }
  }
  return null;
}

export function messageEvent(channel, msg, { history = false, openEdit = null } = {}) {
  const key = msg?.key;
  if (!key?.remoteJid || !key.id || ignoredJid(key.remoteJid)) return null;
  const content = normalizeMessageContent(msg.message);
  if (!content) return null;
  const jid = preferPhone(key.remoteJid, key.remoteJidAlt);
  const group = jid.endsWith('@g.us');
  const fromMe = Boolean(key.fromMe);
  // Quem mandou no grupo; na conversa individual, o próprio contato (ou nós).
  const sender = group ? preferPhone(key.participant, key.participantAlt) : fromMe ? null : jid;
  // Apagada para todos ou editada: o aviso aponta a mensagem pelo id, com a conversa e quem o
  // mandou. O id não basta: qualquer um pode mandar um aviso com o id de outra mensagem, e o
  // TicketFlow só aplica o de quem escreveu a mensagem, na conversa dela.
  const protocol = content.protocolMessage;
  if (protocol?.key?.id) {
    const target = { channel, id: protocol.key.id, jid, from_me: fromMe, sender };
    if (Number(protocol.type) === 0) return { type: 'revoke', ...target };
    if (Number(protocol.type) === 14) {
      const text = editedText(protocol.editedMessage);
      return text ? { type: 'edit', ...target, text } : null;
    }
  }
  // A edição cifrada (secretEncryptedMessage): o WhatsApp mais novo manda a edição assim, e a
  // Baileys não a abre. Quem abre é a ponte (`openEdit`, com o messageSecret da original); sem
  // conseguir, a edição se perde, mas não vira uma mensagem "não suportada". As outras (edição de
  // evento e de enquete) são ignoradas.
  const secret = content.secretEncryptedMessage;
  if (secret) {
    const id = secret.targetMessageKey?.id;
    if (Number(secret.secretEncType) !== SECRET_MESSAGE_EDIT || !id) return null;
    const text = editedText(openEdit?.(msg, secret));
    return text ? { type: 'edit', channel, id, jid, from_me: fromMe, sender, text } : null;
  }
  // A reação: o emoji de quem reagiu (vazio: tirou a reação), apontando a mensagem pelo id, na
  // conversa do aviso (como o apagar). `from_me`: quem reagiu foi o número (pelo celular).
  const reaction = content.reactionMessage;
  if (reaction) {
    const id = reaction.key?.id;
    return id ? { type: 'reaction', channel, id, jid, from_me: fromMe, sender, emoji: reaction.text || '' } : null;
  }
  // Fixar ou desafixar: aponta a mensagem pelo id, na conversa do aviso (como a reação), com o
  // prazo em segundos (24 horas, 7 dias ou 30 dias) e quando foi (`ts`). `from_me`: quem fixou
  // foi o número (pelo celular).
  const pin = content.pinInChatMessage;
  if (pin) {
    const id = pin.key?.id;
    if (!id) return null;
    const pinned = Number(pin.type) === PIN_FOR_ALL;
    const seconds = pinned ? Number(content.messageContextInfo?.messageAddOnDurationInSecs) || 0 : 0;
    return { type: 'pin', channel, id, jid, from_me: fromMe, sender, pinned, seconds, ts: timestamp(msg.messageTimestamp) };
  }
  const described = describe(content);
  if (!described) return null;
  const context = contextOf(content);
  return {
    type: 'message',
    channel,
    id: key.id,
    jid,
    from_me: fromMe,
    sender,
    push_name: msg.pushName || null,
    ts: timestamp(msg.messageTimestamp),
    history,
    file_name: null,
    mime: null,
    size: null,
    latitude: null,
    longitude: null,
    phone: null,
    // A nossa mandada pelo celular (ou do histórico) já chega com o estado (os ticks); no
    // histórico, às vezes só nas confirmações de quem recebeu (userReceipt).
    status: fromMe ? statusName(msg.status) ?? receiptsStatus(msg.userReceipt) : null,
    reply_to: context?.stanzaId || null,
    forwarded: Boolean(context?.isForwarded),
    mentions: mentionsOf(context),
    ...described,
  };
}

// As opções do sendMessage: o id que o TicketFlow gerou e a mensagem respondida (`quoted`, que o
// TicketFlow manda como { id, from_me, participant, text }). A Baileys só precisa da chave e de um
// conteúdo para a prévia da citação: vai o texto (ou o tipo, "📷 Foto"), não o arquivo.
export function sendOptions(jid, { id, quoted } = {}) {
  const options = {};
  if (id) options.messageId = id;
  if (quoted?.id) {
    options.quoted = {
      key: { remoteJid: jid, id: String(quoted.id), fromMe: Boolean(quoted.from_me), participant: quoted.participant || undefined },
      message: { conversation: String(quoted.text || '') },
    };
  }
  return options;
}

// O conteúdo do sendMessage que reage à mensagem `target` (como o TicketFlow manda: { id,
// from_me, participant }, este no grupo, de quem a escreveu); o emoji vazio tira a reação.
export function reactContent(jid, target, emoji) {
  const key = { remoteJid: jid, id: String(target.id), fromMe: Boolean(target.from_me), participant: target.participant || undefined };
  return { react: { text: String(emoji || ''), key } };
}

// proto.Message.PinInChatMessage.Type: fixar e desafixar para todos.
const PIN_FOR_ALL = 1;
const UNPIN_FOR_ALL = 2;

// O conteúdo do sendMessage que fixa a mensagem `target` (como na reação) por `seconds` (86400,
// 604800 ou 2592000, os prazos do WhatsApp); 0 desafixa.
export function pinContent(jid, target, seconds) {
  const key = { remoteJid: jid, id: String(target.id), fromMe: Boolean(target.from_me), participant: target.participant || undefined };
  return seconds > 0 ? { pin: key, type: PIN_FOR_ALL, time: seconds } : { pin: key, type: UNPIN_FOR_ALL };
}

// Encaminhada: o WhatsApp mostra "Encaminhada" em cima da mensagem.
export const FORWARDED = { isForwarded: true, forwardingScore: 1 };

// Os tipos que têm arquivo para baixar.
export const MEDIA_KINDS = new Set(['image', 'video', 'gif', 'audio', 'voice', 'document', 'sticker']);

// O estado de uma mensagem nossa (proto.WebMessageInfo.Status) nos nomes do TicketFlow.
export function statusName(value) {
  switch (Number(value)) {
    case 2:
      return 'sent'; // SERVER_ACK: chegou ao servidor (✓)
    case 3:
      return 'delivered'; // DELIVERY_ACK: chegou ao celular (✓✓)
    case 4:
    case 5:
      return 'read'; // READ, PLAYED: lida ou ouvida (✓✓ azul)
    default:
      return null;
  }
}

// Uma confirmação do WhatsApp (o nó <receipt>), lida direto, sem o filtro da Baileys: ela repassa
// como "lida" também as leituras dos nossos próprios aparelhos (o celular sincronizando a mensagem
// mandada daqui), e o tick ficava azul antes de o destinatário ler. Fica só a de outra pessoa:
// sem tipo = entregue; read ou played = lida. Os ids são das mensagens a que ela se refere.
export function receiptOf(node, me = []) {
  const { from, participant, type } = node?.attrs || {};
  if (!from || ignoredJid(from) || !node.attrs.id) return null;
  const status = type === undefined || type === '' ? 'delivered' : ['read', 'played'].includes(type) ? 'read' : null;
  if (!status) return null; // read-self, played-self, sender, retry, inactive…
  const group = from.endsWith('@g.us');
  const reader = group ? participant : from;
  if (!reader || me.some((jid) => jid && areJidsSameUser(reader, jid))) return null;
  const ids = [node.attrs.id];
  const list = Array.isArray(node.content) ? node.content.find((c) => c?.tag === 'list') : null;
  for (const item of Array.isArray(list?.content) ? list.content : []) {
    if (item?.tag === 'item' && item.attrs?.id) ids.push(item.attrs.id);
  }
  return { jid: jidNormalizedUser(from), group, reader: jidNormalizedUser(reader), status, ids };
}

// O estado pelas confirmações de quem recebeu: lida (ou ouvida) por alguém, ou só entregue.
function receiptsStatus(receipts) {
  if (!Array.isArray(receipts) || !receipts.length) return null;
  if (receipts.some((r) => Number(r?.readTimestamp) || Number(r?.playedTimestamp))) return 'read';
  if (receipts.some((r) => Number(r?.receiptTimestamp))) return 'delivered';
  return null;
}

// O convite que o WhatsApp devolve ao adicionar quem a privacidade só deixa entrar por convite
// (o participante com o `add_request`): o código e quando vence, para mandar à pessoa.
export function addInvite(participant) {
  const nodes = Array.isArray(participant?.content) ? participant.content : [];
  const request = nodes.find((node) => node?.tag === 'add_request');
  const code = request?.attrs?.code;
  return code ? { code, expiration: Number(request.attrs.expiration) || 0 } : null;
}

// O erro de quem não está mais no grupo (saiu ou foi tirado): o WhatsApp recusa os dados dele.
export function notMember(error) {
  const status = error?.output?.statusCode ?? error?.data;
  return [401, 403, 404].includes(status);
}

export function isGroup(jid) {
  return typeof jid === 'string' && jid.endsWith('@g.us');
}
