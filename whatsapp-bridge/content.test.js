import assert from 'node:assert/strict';
import { createCipheriv, hkdfSync, randomBytes } from 'node:crypto';
import { test } from 'node:test';

import { proto } from '@whiskeysockets/baileys';

import { addInvite, authorJids, mentionJids, messageEvent, messageSecretOf, notMember, openSecretEdit, ownKey, pinContent, reactContent, receiptOf, sendContent, sendOptions, vcardPhone } from './content.js';

const key = (extra = {}) => ({ remoteJid: '5511999990000@s.whatsapp.net', id: 'ABC', fromMe: false, ...extra });

test('texto de uma conversa individual', () => {
  const event = messageEvent('c1', {
    key: key(),
    message: { conversation: 'Bom dia' },
    pushName: 'Maria',
    messageTimestamp: 1763460000,
  });
  assert.deepEqual(event, {
    type: 'message',
    channel: 'c1',
    id: 'ABC',
    jid: '5511999990000@s.whatsapp.net',
    from_me: false,
    sender: '5511999990000@s.whatsapp.net',
    push_name: 'Maria',
    ts: 1763460000,
    history: false,
    file_name: null,
    mime: null,
    size: null,
    latitude: null,
    longitude: null,
    phone: null,
    status: null,
    reply_to: null,
    forwarded: false,
    mentions: null,
    kind: 'text',
    text: 'Bom dia',
  });
});

test('no grupo, quem mandou é o participante (pelo número, quando há o LID)', () => {
  const event = messageEvent('c1', {
    key: key({ remoteJid: '1203630@g.us', participant: '123@lid', participantAlt: '5511888880000@s.whatsapp.net' }),
    message: { extendedTextMessage: { text: 'Oi, grupo' } },
  });
  assert.equal(event.jid, '1203630@g.us');
  assert.equal(event.sender, '5511888880000@s.whatsapp.net');
  assert.equal(event.text, 'Oi, grupo');
});

test('conversa pelo LID vira a do número', () => {
  const event = messageEvent('c1', {
    key: key({ remoteJid: '999@lid', remoteJidAlt: '5511777770000@s.whatsapp.net' }),
    message: { conversation: 'x' },
  });
  assert.equal(event.jid, '5511777770000@s.whatsapp.net');
});

test('mensagem nossa (mandada pelo celular ou por aqui) não tem remetente', () => {
  const event = messageEvent('c1', { key: key({ fromMe: true }), message: { conversation: 'x' } }, { history: true });
  assert.equal(event.from_me, true);
  assert.equal(event.sender, null);
  assert.equal(event.history, true);
});

test('mídia: o tipo e a legenda', () => {
  const kinds = [
    [{ imageMessage: { caption: 'foto' } }, 'image', 'foto'],
    [{ videoMessage: {} }, 'video', null],
    [{ audioMessage: { ptt: true } }, 'voice', null],
    [{ audioMessage: {} }, 'audio', null],
    [{ stickerMessage: {} }, 'sticker', null],
  ];
  for (const [message, kind, text] of kinds) {
    const event = messageEvent('c1', { key: key(), message });
    assert.equal(event.kind, kind);
    assert.equal(event.text, text);
  }
  const doc = messageEvent('c1', {
    key: key(),
    message: { documentWithCaptionMessage: { message: { documentMessage: { fileName: 'nota.pdf', caption: 'segue' } } } },
  });
  assert.equal(doc.kind, 'document');
  assert.equal(doc.file_name, 'nota.pdf');
  assert.equal(doc.text, 'segue');
});

test('ignora status, canais e avisos do protocolo', () => {
  assert.equal(messageEvent('c1', { key: key({ remoteJid: 'status@broadcast' }), message: { conversation: 'x' } }), null);
  assert.equal(messageEvent('c1', { key: key({ remoteJid: '1@newsletter' }), message: { conversation: 'x' } }), null);
  assert.equal(messageEvent('c1', { key: key(), message: { protocolMessage: {} } }), null);
  assert.equal(messageEvent('c1', { key: key(), message: { pollUpdateMessage: { vote: {} } } }), null);
  assert.equal(messageEvent('c1', { key: key(), message: null }), null);
});

test('mídia: o tipo e o tamanho do arquivo para baixar', () => {
  const event = messageEvent('c1', {
    key: key(),
    message: { imageMessage: { mimetype: 'image/jpeg', fileLength: { toNumber: () => 2048 } } },
  });
  assert.equal(event.mime, 'image/jpeg');
  assert.equal(event.size, 2048);
});

test('ticks no histórico: pelas confirmações de quem recebeu', () => {
  const lida = messageEvent('c1', {
    key: key({ fromMe: true }),
    message: { conversation: 'x' },
    userReceipt: [{ userJid: 'a', receiptTimestamp: 10, readTimestamp: 12 }],
  }, { history: true });
  assert.equal(lida.status, 'read');
  const semNada = messageEvent('c1', { key: key({ fromMe: true }), message: { conversation: 'x' } });
  assert.equal(semNada.status, null);
});

test('confirmações: só as de outra pessoa contam', () => {
  const eu = ['5511000000000:12@s.whatsapp.net', '999000@lid'];
  const contato = '5511999990000@s.whatsapp.net';
  assert.deepEqual(receiptOf({ attrs: { from: contato, id: 'A' } }, eu), {
    jid: contato, group: false, reader: contato, status: 'delivered', ids: ['A'],
  });
  const lida = receiptOf({
    attrs: { from: contato, id: 'A', type: 'read' },
    content: [{ tag: 'list', content: [{ tag: 'item', attrs: { id: 'B' } }] }],
  }, eu);
  assert.deepEqual([lida.status, lida.ids], ['read', ['A', 'B']]);
  // Os nossos aparelhos lendo (o celular sincronizando): não é o destinatário.
  assert.equal(receiptOf({ attrs: { from: contato, id: 'A', type: 'read-self' } }, eu), null);
  assert.equal(receiptOf({ attrs: { from: '5511000000000:3@s.whatsapp.net', id: 'A', type: 'read' } }, eu), null);
  assert.equal(receiptOf({ attrs: { from: '1203@g.us', participant: '999000:2@lid', id: 'A', type: 'read' } }, eu), null);
  // No grupo, quem leu é o participante.
  const grupo = receiptOf({ attrs: { from: '1203@g.us', participant: contato, id: 'A', type: 'read' } }, eu);
  assert.deepEqual([grupo.group, grupo.reader, grupo.status], [true, contato, 'read']);
  assert.equal(receiptOf({ attrs: { from: contato, id: 'A', type: 'retry' } }, eu), null);
});

test('a nossa mandada pelo celular chega com o estado', () => {
  const doCelular = messageEvent('c1', { key: key({ fromMe: true }), message: { conversation: 'x' }, status: 2 });
  assert.equal(doCelular.status, 'sent');
});

test('resposta e encaminhada: o id da respondida e a marca', () => {
  const event = messageEvent('c1', {
    key: key(),
    message: { extendedTextMessage: { text: 'Isso', contextInfo: { stanzaId: 'M0', isForwarded: true } } },
  });
  assert.equal(event.reply_to, 'M0');
  assert.equal(event.forwarded, true);
  const foto = messageEvent('c1', {
    key: key(),
    message: { imageMessage: { mimetype: 'image/jpeg', contextInfo: { stanzaId: 'M1' } } },
  });
  assert.equal(foto.reply_to, 'M1');
  assert.equal(foto.forwarded, false);
});

test('menções: o que aparece depois do @ no texto → o jid', () => {
  const event = messageEvent('c1', {
    key: key({ remoteJid: '1203630@g.us', participant: '5511888880000@s.whatsapp.net' }),
    message: { extendedTextMessage: { text: 'oi @123 e @5511777770000', contextInfo: { mentionedJid: ['123@lid', '5511777770000:2@s.whatsapp.net'] } } },
  });
  assert.deepEqual(event.mentions, { 123: '123@lid', 5511777770000: '5511777770000@s.whatsapp.net' });
  const semMencao = messageEvent('c1', { key: key(), message: { extendedTextMessage: { text: 'x', contextInfo: { mentionedJid: [] } } } });
  assert.equal(semMencao.mentions, null);
});

test('grupo: a chave do remetente que chega junto não esconde a mensagem', () => {
  // A Baileys junta as partes cifradas na ordem em que chegam: a da chave (pkmsg) vem antes da
  // mensagem (skmsg), e a chave "fast ratchet" ficava no lugar do tipo ("não suportada").
  const decoded = (message) => proto.Message.decode(proto.Message.encode(message).finish());
  const skdm = { groupId: '1203@g.us', axolotlSenderKeyDistributionMessage: new Uint8Array([1]) };
  const message = decoded({ senderKeyDistributionMessage: skdm, fastRatchetKeySenderKeyDistributionMessage: skdm });
  Object.assign(message, decoded({ extendedTextMessage: { text: 'Isso', contextInfo: { stanzaId: 'M0' } }, messageContextInfo: {} }));
  const event = messageEvent('c1', {
    key: key({ remoteJid: '1203@g.us', participant: '5511888880000@s.whatsapp.net' }),
    message,
  });
  assert.deepEqual([event.kind, event.text, event.reply_to], ['text', 'Isso', 'M0']);
});

test('envio: o id gerado e a mensagem respondida', () => {
  const jid = '5511999990000@s.whatsapp.net';
  assert.deepEqual(sendOptions(jid, { id: 'X1' }), { messageId: 'X1' });
  assert.deepEqual(sendOptions(jid, { id: 'X1', quoted: { id: 'M0', from_me: false, participant: null, text: 'Oi' } }), {
    messageId: 'X1',
    quoted: { key: { remoteJid: jid, id: 'M0', fromMe: false, participant: undefined }, message: { conversation: 'Oi' } },
  });
});

test('contato e localização que chegam: o telefone do vCard e as coordenadas', () => {
  const contato = messageEvent('c1', {
    key: key(),
    message: { contactMessage: { displayName: 'João', vcard: 'BEGIN:VCARD\nFN:João\nTEL;type=CELL;waid=5511988887777:+55 11 98888-7777\nEND:VCARD' } },
  });
  assert.deepEqual([contato.kind, contato.text, contato.phone], ['contact', 'João', '5511988887777']);
  assert.equal(vcardPhone('BEGIN:VCARD\nTEL;TYPE=WORK:+55 (11) 3333-4444\nEND:VCARD'), '551133334444');
  assert.equal(vcardPhone('BEGIN:VCARD\nEND:VCARD'), null);
  const lugar = messageEvent('c1', {
    key: key(),
    message: { locationMessage: { degreesLatitude: -23.5, degreesLongitude: -46.6, name: 'Escritório' } },
  });
  assert.deepEqual([lugar.kind, lugar.text, lugar.latitude, lugar.longitude], ['location', 'Escritório', -23.5, -46.6]);
});

test('envio: localização, contato (com o vCard) ou texto, e a marca de encaminhada', () => {
  assert.deepEqual(sendContent({ location: { latitude: -23.5, longitude: -46.6 } }), {
    location: { degreesLatitude: -23.5, degreesLongitude: -46.6, name: undefined },
  });
  const contato = sendContent({ contact: { name: 'Ana; Lima', phone: '5511988887777' }, forwarded: true });
  assert.equal(contato.contacts.displayName, 'Ana; Lima');
  assert.equal(
    contato.contacts.contacts[0].vcard,
    'BEGIN:VCARD\nVERSION:3.0\nFN:Ana\\; Lima\nTEL;type=CELL;type=VOICE;waid=5511988887777:+5511988887777\nEND:VCARD',
  );
  assert.equal(contato.contextInfo.isForwarded, true);
  assert.deepEqual(sendContent({ text: 'Oi' }), { text: 'Oi' });
  assert.equal(sendContent({}), null);
});

test('envio: o texto marca com @ só os jids de pessoa, sem repetir', () => {
  assert.deepEqual(sendContent({ text: 'oi @5511988887777 e @123', mentions: ['5511988887777@s.whatsapp.net', '123@lid', '123@lid', 'x@g.us', 7] }), {
    text: 'oi @5511988887777 e @123',
    mentions: ['5511988887777@s.whatsapp.net', '123@lid'],
  });
  assert.deepEqual(sendContent({ text: 'oi', mentions: [] }), { text: 'oi' });
  assert.deepEqual(mentionJids(null), []);
});

test('apagada para todos: o aviso vira o evento com o id da mensagem', () => {
  const event = messageEvent('c1', {
    key: key({ id: 'AVISO' }),
    message: { protocolMessage: { type: 0, key: { remoteJid: '5511999990000@s.whatsapp.net', id: 'M1' } } },
  });
  assert.deepEqual(event, {
    type: 'revoke',
    channel: 'c1',
    id: 'M1',
    jid: '5511999990000@s.whatsapp.net',
    from_me: false,
    sender: '5511999990000@s.whatsapp.net',
  });
  // Outros avisos do protocolo continuam ignorados (a edição sem texto também).
  assert.equal(messageEvent('c1', { key: key(), message: { protocolMessage: { type: 3, key: { id: 'M1' } } } }), null);
  assert.equal(messageEvent('c1', { key: key(), message: { protocolMessage: { type: 14, key: { id: 'M1' } } } }), null);
  assert.deepEqual(ownKey('5511999990000@s.whatsapp.net', 'M1'), { remoteJid: '5511999990000@s.whatsapp.net', fromMe: true, id: 'M1' });
});

test('editada: o aviso vira o evento com o id e o texto novo', () => {
  const event = messageEvent('c1', {
    key: key({ id: 'AVISO' }),
    message: {
      protocolMessage: {
        type: 14,
        key: { remoteJid: '5511999990000@s.whatsapp.net', id: 'M1' },
        editedMessage: { conversation: 'Texto novo' },
      },
    },
  });
  assert.deepEqual(event, {
    type: 'edit',
    channel: 'c1',
    id: 'M1',
    jid: '5511999990000@s.whatsapp.net',
    from_me: false,
    sender: '5511999990000@s.whatsapp.net',
    text: 'Texto novo',
  });
});

// A edição cifrada como o WhatsApp a manda (secretEncryptedMessage, MESSAGE_EDIT), com a chave
// de quem escreveu (`original`) e de quem editou (`editor`).
function secretEdit(secret, id, original, editor, message) {
  const key = Buffer.from(hkdfSync('sha256', secret, Buffer.alloc(0), `${id}${original}${editor}Message Edit`, 32));
  const encIv = randomBytes(12);
  const cipher = createCipheriv('aes-256-gcm', key, encIv);
  const body = Buffer.concat([cipher.update(proto.Message.encode(message).finish()), cipher.final()]);
  return { targetMessageKey: { id }, encPayload: Buffer.concat([body, cipher.getAuthTag()]), encIv, secretEncType: 2 };
}

test('editada cifrada (secretEncryptedMessage): abre com o messageSecret da original e vira a edição', () => {
  const secret = randomBytes(32);
  const original = { key: key({ id: 'M1' }), message: { conversation: 'Texto', messageContextInfo: { messageSecret: secret } } };
  assert.deepEqual(messageSecretOf(original), secret);
  // A original pelo LID, a edição pelo número: tenta os dois jeitos.
  const jids = ['5511999990000@s.whatsapp.net', '182364311425240@lid'];
  const encrypted = secretEdit(secret, 'M1', '182364311425240@lid', '5511999990000@s.whatsapp.net', { conversation: 'Texto novo' });
  const event = messageEvent('c1', { key: key({ id: 'AVISO' }), message: { secretEncryptedMessage: encrypted } }, {
    openEdit: (msg, enc) => openSecretEdit(enc, secret, jids),
  });
  assert.deepEqual(event, {
    type: 'edit',
    channel: 'c1',
    id: 'M1',
    jid: '5511999990000@s.whatsapp.net',
    from_me: false,
    sender: '5511999990000@s.whatsapp.net',
    text: 'Texto novo',
  });
  // No grupo, o participante.
  const grupo = secretEdit(secret, 'M2', '5511888880000@s.whatsapp.net', '5511888880000@s.whatsapp.net', { extendedTextMessage: { text: 'Corrigido' } });
  const groupKey = key({ remoteJid: '1203@g.us', participant: '5511888880000@s.whatsapp.net' });
  const evento = messageEvent('c1', { key: groupKey, message: { secretEncryptedMessage: grupo } }, {
    openEdit: (msg, enc) => openSecretEdit(enc, secret, authorJids(msg.key)),
  });
  assert.equal(evento.type, 'edit');
  assert.equal(evento.id, 'M2');
  assert.equal(evento.sender, '5511888880000@s.whatsapp.net');
  assert.equal(evento.text, 'Corrigido');
});

test('editada cifrada sem abrir, ou de evento e enquete: ignorada, não vira "não suportada"', () => {
  const secret = randomBytes(32);
  const encrypted = secretEdit(secret, 'M1', '5511999990000@s.whatsapp.net', '5511999990000@s.whatsapp.net', { conversation: 'x' });
  const message = { secretEncryptedMessage: encrypted };
  assert.equal(messageEvent('c1', { key: key(), message }), null);
  assert.equal(openSecretEdit(encrypted, randomBytes(32), ['5511999990000@s.whatsapp.net']), null);
  assert.equal(messageEvent('c1', { key: key(), message }, { openEdit: () => null }), null);
  const evento = { secretEncryptedMessage: { ...encrypted, secretEncType: 1 } };
  assert.equal(messageEvent('c1', { key: key(), message: evento }, { openEdit: () => assert.fail('não abre') }), null);
});

test('quem escreveu: o participante no grupo, o contato na individual, nós na nossa', () => {
  assert.deepEqual(authorJids({ remoteJid: '5511999990000:3@s.whatsapp.net', remoteJidAlt: '1823@lid' }), ['5511999990000@s.whatsapp.net', '1823@lid']);
  assert.deepEqual(authorJids({ remoteJid: '1203@g.us', participant: '1823@lid', participantAlt: '5511888880000@s.whatsapp.net' }), ['1823@lid', '5511888880000@s.whatsapp.net']);
  assert.deepEqual(authorJids({ remoteJid: '1203@g.us', fromMe: true }, ['5511777770000@s.whatsapp.net']), ['5511777770000@s.whatsapp.net']);
});

test('reação: o emoji de quem reagiu, com o id da mensagem (vazio: tirou a reação)', () => {
  const grupo = messageEvent('c1', {
    key: key({ remoteJid: '1203@g.us', participant: '5511888880000@s.whatsapp.net', id: 'R1' }),
    message: { reactionMessage: { key: { remoteJid: '1203@g.us', id: 'M1', fromMe: true }, text: '👍' } },
  });
  assert.deepEqual(grupo, {
    type: 'reaction',
    channel: 'c1',
    id: 'M1',
    jid: '1203@g.us',
    from_me: false,
    sender: '5511888880000@s.whatsapp.net',
    emoji: '👍',
  });
  const tirou = messageEvent('c1', { key: key({ fromMe: true }), message: { reactionMessage: { key: { id: 'M1' }, text: '' } } });
  assert.equal(tirou.emoji, '');
  assert.equal(tirou.from_me, true);
  assert.equal(tirou.sender, null);
  // Sem a mensagem de destino, nada.
  assert.equal(messageEvent('c1', { key: key(), message: { reactionMessage: { text: '👍' } } }), null);
});

test('reagir: a chave da mensagem (no grupo, de quem a escreveu) e o emoji', () => {
  assert.deepEqual(reactContent('1203@g.us', { id: 'M1', from_me: false, participant: '5511888880000@s.whatsapp.net' }, '❤️'), {
    react: { text: '❤️', key: { remoteJid: '1203@g.us', id: 'M1', fromMe: false, participant: '5511888880000@s.whatsapp.net' } },
  });
  assert.deepEqual(reactContent('5511999990000@s.whatsapp.net', { id: 'M2', from_me: true }, ''), {
    react: { text: '', key: { remoteJid: '5511999990000@s.whatsapp.net', id: 'M2', fromMe: true, participant: undefined } },
  });
});

test('fixada: a mensagem pelo id, quem fixou, o prazo e quando (desafixar vem sem prazo)', () => {
  const grupo = messageEvent('c1', {
    key: key({ remoteJid: '1203@g.us', participant: '5511888880000@s.whatsapp.net', id: 'P1' }),
    messageTimestamp: 1765000000,
    message: {
      pinInChatMessage: { key: { remoteJid: '1203@g.us', id: 'M1', fromMe: true }, type: 1, senderTimestampMs: 1765000000000 },
      messageContextInfo: { messageAddOnDurationInSecs: 604800 },
    },
  });
  assert.deepEqual(grupo, {
    type: 'pin',
    channel: 'c1',
    id: 'M1',
    jid: '1203@g.us',
    from_me: false,
    sender: '5511888880000@s.whatsapp.net',
    pinned: true,
    seconds: 604800,
    ts: 1765000000,
  });
  const tirou = messageEvent('c1', { key: key({ fromMe: true }), message: { pinInChatMessage: { key: { id: 'M1' }, type: 2 } } });
  assert.equal(tirou.pinned, false);
  assert.equal(tirou.seconds, 0);
  assert.equal(tirou.from_me, true);
  // Sem a mensagem de destino, nada (e não vira uma mensagem "não suportada").
  assert.equal(messageEvent('c1', { key: key(), message: { pinInChatMessage: { type: 1 } } }), null);
});

test('fixar: a chave da mensagem (no grupo, de quem a escreveu) e o prazo; 0 desafixa', () => {
  assert.deepEqual(pinContent('1203@g.us', { id: 'M1', from_me: false, participant: '5511888880000@s.whatsapp.net' }, 86400), {
    pin: { remoteJid: '1203@g.us', id: 'M1', fromMe: false, participant: '5511888880000@s.whatsapp.net' },
    type: 1,
    time: 86400,
  });
  assert.deepEqual(pinContent('5511999990000@s.whatsapp.net', { id: 'M2', from_me: true }, 0), {
    pin: { remoteJid: '5511999990000@s.whatsapp.net', id: 'M2', fromMe: true, participant: undefined },
    type: 2,
  });
});

test('apagada ou editada: o aviso leva quem o mandou (no grupo, o participante; o nosso, from_me)', () => {
  const grupo = messageEvent('c1', {
    key: key({ remoteJid: '1203@g.us', participant: '5511888880000@s.whatsapp.net' }),
    message: { protocolMessage: { type: 0, key: { id: 'M1' } } },
  });
  assert.equal(grupo.jid, '1203@g.us');
  assert.equal(grupo.from_me, false);
  assert.equal(grupo.sender, '5511888880000@s.whatsapp.net');
  const nosso = messageEvent('c1', {
    key: key({ fromMe: true }),
    message: { protocolMessage: { type: 14, key: { id: 'M1' }, editedMessage: { conversation: 'x' } } },
  });
  assert.equal(nosso.from_me, true);
  assert.equal(nosso.sender, null);
});

test('mensagens de empresas (botões, lista, modelo, interativa) viram texto', () => {
  const texto = (message) => {
    const event = messageEvent('c1', { key: key(), message, messageTimestamp: 1763460000 });
    return [event.kind, event.text];
  };
  assert.deepEqual(
    texto({ buttonsMessage: { text: 'Fatura', contentText: 'Sua fatura venceu.', footerText: 'Claro', buttons: [{ buttonText: { displayText: 'Pagar' } }, { buttonText: { displayText: 'Ajuda' } }] } }),
    ['text', '*Fatura*\n\nSua fatura venceu.\n\n_Claro_\n\n• Pagar\n• Ajuda'],
  );
  assert.deepEqual(
    texto({ listMessage: { title: 'Menu', description: 'Escolha', buttonText: 'Ver', sections: [{ title: 'Planos', rows: [{ title: 'Básico' }, { title: 'Plus' }] }] } }),
    ['text', '*Menu*\n\nEscolha\n\n*Planos*\n\n• Básico\n• Plus'],
  );
  assert.deepEqual(
    texto({ templateMessage: { hydratedTemplate: { hydratedTitleText: 'Oi', hydratedContentText: 'Seu pedido saiu.', hydratedButtons: [{ urlButton: { displayText: 'Rastrear', url: 'https://x.com/r' } }, { callButton: { displayText: 'Ligar', phoneNumber: '+551133334444' } }, { quickReplyButton: { displayText: 'Ok' } }] } } }),
    ['text', '*Oi*\n\nSeu pedido saiu.\n\n• Rastrear: https://x.com/r\n• Ligar: +551133334444\n• Ok'],
  );
  assert.deepEqual(
    texto({ interactiveMessage: { header: { title: 'Código' }, body: { text: 'Use o código abaixo' }, footer: { text: 'Banco' }, nativeFlowMessage: { buttons: [{ name: 'cta_copy', buttonParamsJson: '{"display_text":"Copiar","copy_code":"123456"}' }, { name: 'quick_reply', buttonParamsJson: 'inválido' }] } } }),
    ['text', '*Código*\n\nUse o código abaixo\n\n_Banco_\n\n• Copiar: 123456\n• Botão (abra no celular para ver)'],
  );
  // A resposta do cliente: o que ele escolheu.
  assert.deepEqual(texto({ buttonsResponseMessage: { selectedButtonId: 'p', selectedDisplayText: 'Pagar' } }), ['text', 'Pagar']);
  assert.deepEqual(texto({ listResponseMessage: { title: 'Plus', singleSelectReply: { selectedRowId: '2' } } }), ['text', 'Plus']);
  assert.deepEqual(texto({ templateButtonReplyMessage: { selectedId: 'x', selectedDisplayText: 'Ok' } }), ['text', 'Ok']);
  assert.deepEqual(texto({ interactiveResponseMessage: { body: { text: 'Quero o boleto' } } }), ['text', 'Quero o boleto']);
  // Sem nenhum texto, continua "não suportada".
  assert.deepEqual(texto({ buttonsMessage: { buttons: [] } }), ['other', null]);
});

test('empresas: Pix, menu com opções, arquivo do cabeçalho, marcadores e envelopes', () => {
  const evento = (message) => messageEvent('c1', { key: key(), message, messageTimestamp: 1763460000 });
  const texto = (message) => evento(message).text;
  const botao = (name, params) => ({ name, buttonParamsJson: JSON.stringify(params) });

  // Pix da fatura: o valor e o código copia e cola; o Pix estático com a chave.
  assert.equal(
    texto({ interactiveMessage: { body: { text: 'Sua fatura' }, nativeFlowMessage: { buttons: [
      botao('review_and_pay', { currency: 'BRL', total_amount: { value: 12345, offset: 100 }, payment_settings: [{ type: 'pix_dynamic_code', pix_dynamic_code: { code: '000201PIX' } }] }),
      botao('payment_info', { payment_settings: [{ type: 'pix_static_code', pix_static_code: { key: '12345678000199', key_type: 'CNPJ', merchant_name: 'Loja' } }] }),
    ] } } }),
    'Sua fatura\n\n• Valor: R$ 123,45\n• Pix copia e cola: 000201PIX\n• Pix (CNPJ): 12345678000199 — Loja',
  );
  // O menu (single_select) com as opções e a descrição de cada uma.
  assert.equal(
    texto({ interactiveMessage: { body: { text: 'Como posso ajudar?' }, nativeFlowMessage: { buttons: [
      botao('single_select', { title: 'Ver opções', sections: [{ title: 'Planos', rows: [{ title: 'Plus', description: 'R$ 99/mês' }, { description: 'Só descrição' }] }] }),
    ] } } }),
    'Como posso ajudar?\n\n*Ver opções*\n\n*Planos*\n\n• Plus — R$ 99/mês\n• Só descrição',
  );
  // O boleto no cabeçalho dos botões vem como documento (a ponte baixa), com o texto de legenda.
  const boleto = evento({ buttonsMessage: { documentMessage: { fileName: 'boleto.pdf', mimetype: 'application/pdf', fileLength: 2048 }, contentText: 'Segue o boleto', buttons: [{ buttonText: { displayText: 'Pagar' } }] } });
  assert.deepEqual([boleto.kind, boleto.file_name, boleto.mime, boleto.size, boleto.text], ['document', 'boleto.pdf', 'application/pdf', 2048, 'Segue o boleto\n\n• Pagar']);
  // Na interativa, o arquivo não baixa: o aviso.
  assert.match(texto({ interactiveMessage: { header: { hasMediaAttachment: true }, body: { text: 'Boleto' } } }), /📎 Esta mensagem tem um arquivo/);
  // O marcador por linha, e não onde já há o próprio marcador.
  assert.equal(texto({ buttonsMessage: { text: 'Promoção *top*', contentText: 'x', footerText: 'linha 1\nsuporte_bot' } }), 'Promoção *top*\n\nx\n\n_linha 1_\nsuporte_bot');
  // Os envelopes: highlyStructuredMessage, botInvokeMessage; a resposta interativa sem texto.
  assert.equal(texto({ highlyStructuredMessage: { hydratedHsm: { hydratedTemplate: { hydratedContentText: 'Modelo' } } } }), 'Modelo');
  assert.equal(texto({ botInvokeMessage: { message: { interactiveMessage: { body: { text: 'Do robô' } } } } }), 'Do robô');
  assert.equal(texto({ interactiveResponseMessage: { nativeFlowResponseMessage: { paramsJson: '{"description":"Plano Plus"}' } } }), 'Plano Plus');
});

test('empresas: a mensagem como a Baileys entrega (decodificada, dentro do visualização única)', () => {
  const original = { viewOnceMessage: { message: { messageContextInfo: {}, interactiveMessage: { body: { text: 'Código: 4321' }, footer: { text: 'Banco' } } } } };
  const message = proto.Message.decode(proto.Message.encode(original).finish());
  const event = messageEvent('c1', { key: key(), message, messageTimestamp: 1763460000 });
  assert.deepEqual([event.kind, event.text], ['text', 'Código: 4321\n\n_Banco_']);
});

test('enquete: a pergunta, as opções e o aviso de mais de uma', () => {
  const enquete = (inner, tipo = 'pollCreationMessageV3') => {
    const event = messageEvent('c1', { key: key(), message: { [tipo]: inner }, messageTimestamp: 1763460000 });
    return [event.kind, event.text];
  };
  assert.deepEqual(enquete({ name: 'Melhor dia?', options: [{ optionName: 'Seg' }, { optionName: 'Ter' }], selectableOptionsCount: 1 }), [
    'poll',
    '*Melhor dia?*\n\n○ Seg\n○ Ter',
  ]);
  assert.deepEqual(enquete({ name: 'Sabores', options: [{ optionName: 'Uva' }, { optionName: ' ' }], selectableOptionsCount: 0 }, 'pollCreationMessage'), [
    'poll',
    '*Sabores*\n\n○ Uva\n\n_Pode escolher mais de uma opção_',
  ]);
  // A V4 (com imagens) é um envelope com a enquete dentro.
  assert.deepEqual(enquete({ message: { pollCreationMessageV3: { name: 'Cor?', options: [{ optionName: 'Azul' }], selectableOptionsCount: 1 } } }, 'pollCreationMessageV4'), [
    'poll',
    '*Cor?*\n\n○ Azul',
  ]);
});

test('convite de grupo: o que chega e o que o adicionar devolve', () => {
  const convite = messageEvent('c1', {
    key: key(),
    message: { groupInviteMessage: { groupName: 'Equipe', caption: 'Entre aqui', inviteCode: 'X' } },
  });
  assert.equal(convite.kind, 'text');
  assert.equal(convite.text, '*Convite para o grupo Equipe*\n\nEntre aqui');
  const barrado = { tag: 'participant', attrs: { error: '403' }, content: [{ tag: 'add_request', attrs: { code: 'AbC1', expiration: '1767225600' } }] };
  assert.deepEqual(addInvite(barrado), { code: 'AbC1', expiration: 1767225600 });
  assert.equal(addInvite({ tag: 'participant', attrs: {} }), null);
  assert.equal(addInvite(undefined), null);
  assert.equal(notMember({ output: { statusCode: 403 } }), true);
  assert.equal(notMember({ data: 404 }), true);
  assert.equal(notMember({ output: { statusCode: 500 } }), false);
});
