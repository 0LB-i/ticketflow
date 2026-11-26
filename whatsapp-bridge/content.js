// Converte uma mensagem da Baileys no evento simples que o TicketFlow grava. Puro (sem socket),
// para os testes (content.test.js).

import { areJidsSameUser, getContentType, jidNormalizedUser, normalizeMessageContent } from '@whiskeysockets/baileys';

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
export function sendContent({ text, location, contact, forwarded } = {}) {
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
  }
  if (content && forwarded) content.contextInfo = FORWARDED;
  return content;
}

// As mensagens de empresas (botões, listas, modelos e as interativas) viram texto: o título em
// negrito, o corpo, o rodapé em itálico e os botões e as opções da lista como itens (o botão de
// link com o endereço, o de ligar com o número). A mídia do cabeçalho não vem.
function lines(...parts) {
  const text = parts.flat().filter((part) => typeof part === 'string' && part.trim()).join('\n\n').trim();
  return text || null;
}

const bold = (text) => (text?.trim() ? `*${text.trim()}*` : null);
const italic = (text) => (text?.trim() ? `_${text.trim()}_` : null);

function items(labels) {
  const list = labels.filter((label) => typeof label === 'string' && label.trim()).map((label) => `• ${label.trim()}`);
  return list.length ? list.join('\n') : null;
}

function templateButton(button) {
  const url = button?.urlButton;
  if (url) return url.url ? `${url.displayText || ''}: ${url.url}`.replace(/^: /, '') : url.displayText;
  const call = button?.callButton;
  if (call) return call.phoneNumber ? `${call.displayText || ''}: ${call.phoneNumber}`.replace(/^: /, '') : call.displayText;
  return button?.quickReplyButton?.displayText;
}

function nativeFlowButton(button) {
  try {
    const params = JSON.parse(button?.buttonParamsJson || '{}');
    const label = params.display_text || params.title;
    const target = params.url || params.phone_number || params.copy_code;
    return label && target ? `${label}: ${target}` : label || target;
  } catch {
    return null;
  }
}

function interactiveText(inner) {
  if (!inner) return null;
  const cards = inner.carouselMessage?.cards || [];
  return lines(
    bold(inner.header?.title),
    inner.header?.subtitle,
    inner.body?.text,
    italic(inner.footer?.text),
    items((inner.nativeFlowMessage?.buttons || []).map(nativeFlowButton)),
    cards.map(interactiveText),
  );
}

function templateText(inner) {
  const hydrated = inner?.hydratedTemplate || inner?.hydratedFourRowTemplate;
  if (hydrated) {
    return lines(
      bold(hydrated.hydratedTitleText),
      hydrated.hydratedContentText,
      italic(hydrated.hydratedFooterText),
      items((hydrated.hydratedButtons || []).map(templateButton)),
    );
  }
  return interactiveText(inner?.interactiveMessageTemplate);
}

function businessText(type, inner) {
  switch (type) {
    case 'buttonsMessage':
      return lines(
        bold(inner.text),
        inner.contentText,
        italic(inner.footerText),
        items((inner.buttons || []).map((button) => button.buttonText?.displayText)),
      );
    case 'listMessage':
      return lines(
        bold(inner.title),
        inner.description,
        italic(inner.footerText),
        (inner.sections || []).map((section) =>
          lines(bold(section.title), items((section.rows || []).map((row) => row.title))),
        ),
      );
    case 'templateMessage':
      return templateText(inner);
    case 'interactiveMessage':
      return interactiveText(inner);
    // A resposta do cliente a uma delas: o botão ou a opção que ele escolheu.
    case 'buttonsResponseMessage':
      return inner.selectedDisplayText || null;
    case 'templateButtonReplyMessage':
      return inner.selectedDisplayText || null;
    case 'listResponseMessage':
      return inner.title || inner.description || null;
    case 'interactiveResponseMessage':
      return inner.body?.text || null;
    default:
      return undefined;
  }
}

// Tipo e texto de cada conteúdo; nas mídias, a legenda e o tipo e o tamanho do arquivo.
function describe(content) {
  const type = getContentType(content);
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
    case 'documentWithCaptionMessage':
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
    case 'contactMessage':
      return { kind: 'contact', text: inner.displayName || null, phone: vcardPhone(inner.vcard) };
    case 'contactsArrayMessage': {
      // Vários contatos: o primeiro (o nome dele, ou o resumo que o WhatsApp manda).
      const first = inner.contacts?.[0];
      return { kind: 'contact', text: first?.displayName || inner.displayName || null, phone: vcardPhone(first?.vcard) };
    }
    case 'pollCreationMessage':
    case 'pollCreationMessageV2':
    case 'pollCreationMessageV3':
      return { kind: 'poll', text: inner.name || null };
    // Avisos internos do protocolo (chaves, reações; o apagar e o editar saem antes).
    case 'protocolMessage':
    case 'reactionMessage':
    case 'senderKeyDistributionMessage':
    case 'messageContextInfo':
    case undefined:
      return null;
    default: {
      const text = inner && typeof inner === 'object' ? businessText(type, inner) : undefined;
      return text ? { kind: 'text', text } : { kind: 'other', text: null };
    }
  }
}

// O contexto da mensagem (a respondida e se veio encaminhada); o texto simples não tem.
function contextOf(content) {
  const type = getContentType(content);
  const inner = type ? content[type] : null;
  if (type === 'documentWithCaptionMessage') return contextOf(inner?.message || {});
  return inner && typeof inner === 'object' ? inner.contextInfo || null : null;
}

export function messageEvent(channel, msg, { history = false } = {}) {
  const key = msg?.key;
  if (!key?.remoteJid || !key.id || ignoredJid(key.remoteJid)) return null;
  const content = normalizeMessageContent(msg.message);
  if (!content) return null;
  // Apagada para todos ou editada (por quem mandou): o aviso aponta a mensagem pelo id.
  const protocol = content.protocolMessage;
  if (protocol?.key?.id) {
    const target = { channel, id: protocol.key.id, jid: preferPhone(key.remoteJid, key.remoteJidAlt) };
    if (Number(protocol.type) === 0) return { type: 'revoke', ...target };
    if (Number(protocol.type) === 14) {
      const edited = normalizeMessageContent(protocol.editedMessage);
      const text = edited ? describe(edited)?.text : null;
      return text ? { type: 'edit', ...target, text } : null;
    }
  }
  const described = describe(content);
  if (!described) return null;
  const jid = preferPhone(key.remoteJid, key.remoteJidAlt);
  const group = jid.endsWith('@g.us');
  const fromMe = Boolean(key.fromMe);
  const context = contextOf(content);
  return {
    type: 'message',
    channel,
    id: key.id,
    jid,
    from_me: fromMe,
    // Quem mandou no grupo; na conversa individual, o próprio contato (ou nós).
    sender: group ? preferPhone(key.participant, key.participantAlt) : fromMe ? null : jid,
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

export function isGroup(jid) {
  return typeof jid === 'string' && jid.endsWith('@g.us');
}
