#!/usr/bin/env node
// Ponte entre o TicketFlow e o WhatsApp (ticketflow-whatsapp.service). Cada número ligado é um
// "canal" (o public_id do whatsapp_channels), com a sessão da Baileys em sessions/<id>. A ponte
// atende só num socket Unix dentro de WHATSAPP_DIR: quem fala com ela é o próprio TicketFlow,
// com o mesmo usuário do sistema (sem porta e sem senha). Rotas:
//
//   GET  /channels               estado de cada canal (e o QR code em SVG, durante o pareamento)
//   POST /channels/:id/start     conecta (sem sessão salva, gera o QR code)
//   POST /channels/:id/logout    desconecta o aparelho e apaga a sessão
//   POST /channels/:id/send      { jid, text | location | contact, id, quoted, forwarded, mentions }
//                                envia um texto (marcando com @ os jids de `mentions`), a
//                                localização ({ latitude, longitude, name }) ou um contato
//                                ({ name, phone }) com o id que o TicketFlow gerou (respondendo a
//                                `quoted`, ou marcado como encaminhado)
//   POST /channels/:id/revoke    { jid, id } apaga para todos uma mensagem nossa
//   POST /channels/:id/edit      { jid, id, text } edita o texto de uma mensagem nossa
//   POST /channels/:id/react     { jid, target, emoji, id } reage à mensagem `target` ({ id,
//                                from_me, participant }) com o emoji (vazio: tira a reação)
//   POST /channels/:id/pin       { jid, target, seconds, id } fixa a mensagem `target` (como no
//                                react) para todos por `seconds` (0: desafixa)
//   POST /channels/:id/avatars   { jids } busca as fotos desses contatos e grupos (evento `avatar`)
//   POST /channels/:id/avatar-full { jid } baixa a foto do contato ou grupo em tamanho original
//                                (a do evento `avatar` é a miniatura) e responde o caminho
//   POST /channels/:id/info      { jid } o recado do contato, ou o grupo com os participantes
//   POST /channels/:id/group-subject { jid, subject } renomeia o grupo (para todos)
//   POST /channels/:id/group-add { jid, phones } adiciona participantes ao grupo (quem a
//                                privacidade barra volta com o `invite`, o convite para mandar)
//   POST /channels/:id/group-picture { jid, path } troca a foto do grupo (arquivo da pasta media)
//   POST /channels/:id/group-participants { jid, participants, action } remove, promove a admin
//                                ou tira de admin (action: remove, promote, demote)
//   POST /channels/:id/group-description { jid, description } muda a descrição (vazia: apaga)
//   POST /channels/:id/group-invite { jid, reset } o código do link de convite (reset: um novo,
//                                e o antigo para de funcionar)
//   POST /channels/:id/group-invite-send { jid, phone, code, expiration } manda à pessoa o
//                                convite que o group-add devolveu
//   POST /channels/:id/group-leave { jid } o número sai do grupo
//   POST /channels/:id/lookup    { phone } o jid do número no WhatsApp (null: não tem WhatsApp)
//   POST /channels/:id/group-create { subject, phones } cria o grupo; cada número volta com o
//                                status (404: sem WhatsApp; 403: a privacidade barrou, com o
//                                `invite` para mandar)
//   POST /channels/:id/send-media { jid, path, kind, mime, file_name, caption, id, quoted, forwarded,
//                                mentions } envia um arquivo da pasta media (o caminho é relativo
//                                a ela), a legenda marcando com @ os jids de `mentions`
//   GET  /events?after=N&wait=S  eventos depois de N (espera até S segundos se não houver)
//   POST /events/ack             { upto } o TicketFlow guardou até este evento
//
// A estrutura segue a ponte do Hermes Agent (NousResearch, licença MIT), com a fila em disco.

import { createServer } from 'node:http';
import { createWriteStream, existsSync, mkdirSync, readFileSync, readdirSync, renameSync, rmSync, statSync, unlinkSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { pipeline } from 'node:stream/promises';

import makeWASocket, {
  DisconnectReason,
  downloadMediaMessage,
  fetchLatestWaWebVersion,
  jidNormalizedUser,
  normalizeMessageContent,
  useMultiFileAuthState,
} from '@whiskeysockets/baileys';
import pino from 'pino';
import QRCode from 'qrcode';

import { addInvite, authorJids, FORWARDED, isGroup, mentionJids, notMember, MEDIA_KINDS, messageEvent, messageSecretOf, openSecretEdit, ownKey, pinContent, reactContent, receiptOf, sendContent, sendOptions } from './content.js';
import { avatarPath, diskOk, HISTORY_MAX, idleGuard, incomingPath, makeDownloadLanes, makeSerialQueue, mediaContent, resolveInside } from './media.js';
import { openQueue } from './queue.js';

const DIR = process.env.WHATSAPP_DIR || '/var/lib/ticketflow/whatsapp';
const SESSIONS = path.join(DIR, 'sessions');
const SOCKET = path.join(DIR, 'bridge.sock');
const MEDIA = path.join(DIR, 'media');
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const MAX_WAIT_S = 30;
const BATCH = 500;

const logger = pino({ level: process.env.WHATSAPP_LOG_LEVEL || 'warn' });
mkdirSync(SESSIONS, { recursive: true, mode: 0o700 });
mkdirSync(MEDIA, { recursive: true, mode: 0o750 });
const queue = openQueue(path.join(DIR, 'queue.sqlite'));
const channels = new Map(); // id → { sock, state, qr, phone, name, stopping, retries }
// Ids das mídias, das reações e das fixadas enviadas daqui: o arquivo já está na pasta media, não
// precisa baixar de novo; a reação e a fixada o TicketFlow já gravou.
const sentHere = new Set();
// Os avisos sobre outra mensagem (o id é o dela): não viram mensagem nova nem têm o que baixar.
const NOTICES = new Set(['revoke', 'edit', 'reaction', 'pin']);

function log(event, fields = {}) {
  console.log(JSON.stringify({ event, ...fields }));
}

// A mensagem que vira "não suportada": os tipos que vieram nela (só os nomes, sem o conteúdo),
// para saber o que falta reconhecer (journalctl -u ticketflow-whatsapp).
function logUnsupported(id, msg, event) {
  if (event.kind !== 'other') return;
  log('mensagem_nao_suportada', { channel: id, id: event.id, tipos: Object.keys(normalizeMessageContent(msg.message) || {}) });
}

// O messageSecret de cada mensagem que chega, com quem a escreveu, para abrir a edição cifrada
// (openSecretEdit). Só em memória: o WhatsApp deixa editar por 15 minutos, e uma ponte reiniciada
// recebe a original e a edição juntas. As mais antigas saem quando passa do limite.
const secrets = new Map(); // id → { secret, jids }
const SECRETS_MAX = 50_000;

function rememberSecret(msg, me) {
  const secret = messageSecretOf(msg);
  if (!secret || !msg.key?.id) return;
  secrets.delete(msg.key.id);
  secrets.set(msg.key.id, { secret, jids: authorJids(msg.key, me) });
  if (secrets.size > SECRETS_MAX) secrets.delete(secrets.keys().next().value);
}

// Abre a edição cifrada com o messageSecret da original. Sem ele, ou sem conseguir abrir, a edição
// se perde: fica o motivo no log.
function openEditWith(id, me) {
  return (msg, encrypted) => {
    const original = secrets.get(encrypted.targetMessageKey.id);
    const jids = [...new Set([...(original?.jids || []), ...authorJids(msg.key, me)])];
    const opened = original ? openSecretEdit(encrypted, original.secret, jids) : null;
    if (!opened) log('edicao_nao_aberta', { channel: id, id: encrypted.targetMessageKey.id, motivo: original ? 'chave_nao_confere' : 'sem_a_original' });
    return opened;
  };
}

function connectionEvent(id, channel) {
  queue.push({ type: 'connection', channel: id, state: channel.state, phone: channel.phone, name: channel.name });
}

// Os LIDs (contatos sem o número à vista) de quem a Baileys já sabe o número: ela guarda o par na
// sessão, em lid-mapping-<lid>_reverse.json. Ao conectar, a ponte manda os que ainda não mandou
// (`sent`, os LIDs já mandados desde que a ponte subiu), para o TicketFlow juntar a conversa
// guardada pelo LID com a do número. Só lê os arquivos dos novos: a cada reconexão, ler e mandar
// todos travaria a ponte e o worker à toa.
function knownLids(dir, sent) {
  const lids = [];
  for (const file of readdirSync(dir)) {
    const match = /^lid-mapping-(\d+)_reverse\.json$/.exec(file);
    if (!match || sent.has(`${match[1]}@lid`)) continue;
    try {
      const pn = JSON.parse(readFileSync(path.join(dir, file), 'utf8'));
      if (typeof pn === 'string' && pn) lids.push({ lid: `${match[1]}@lid`, pn: `${pn}@s.whatsapp.net` });
    } catch {
      // sendo gravado agora: vem com a próxima mensagem do contato
    }
  }
  return lids;
}

// A mensagem que veio só com o LID (sem o número junto, como a enviada por outro aparelho do
// número): o número que a Baileys já guardou na sessão. Sem isso, o mesmo contato abre duas
// conversas. Também os marcados com @ (`mentions`). Devolve o par, para o TicketFlow juntar a
// conversa que já estava pelo LID.
async function withPhones(sock, msg, event) {
  const phone = async (jid) => {
    if (!jid?.endsWith('@lid')) return jid;
    const pn = await sock.signalRepository.lidMapping.getPNForLID(jid).catch(() => null);
    return pn ? jidNormalizedUser(pn) : jid;
  };
  event.jid = await phone(event.jid);
  event.sender = await phone(event.sender);
  for (const [text, jid] of Object.entries(event.mentions || {})) event.mentions[text] = await phone(jid);
  const lid = msg.key?.remoteJid ? jidNormalizedUser(msg.key.remoteJid) : null;
  return lid?.endsWith('@lid') && !event.jid.endsWith('@lid') ? { lid, pn: event.jid } : null;
}

// Downloads da mídia que chega, fora do caminho das mensagens: a mensagem aparece na hora, e o
// arquivo chega depois (evento `media`). Os pequenos numa fila e os grandes noutra
// (makeDownloadLanes): um vídeo grande não segura as fotos e os áudios das outras conversas. Uma
// ponte reiniciada no meio perde os que estavam na fila (a mensagem fica com "mídia não baixada").
// O prazo do idleGuard chega como AbortError, com o motivo na causa.
const downloads = makeDownloadLanes((error) => log('erro_ao_baixar', { error: String(error), cause: error?.cause ? String(error.cause) : undefined }));
// Os arquivos baixando agora: a mesma mensagem que chega de novo no meio (o histórico e a
// mensagem ao vivo) não grava o mesmo .part ao mesmo tempo; o primeiro download manda o evento.
const downloading = new Set();
const DOWNLOAD_IDLE_MS = 60_000; // sem chegar nenhum dado por isto, o download desiste

function download(id, channel, msg, event) {
  if (!MEDIA_KINDS.has(event.kind)) return;
  if (event.history && (!event.size || event.size > HISTORY_MAX)) return;
  downloads(event.size, async () => {
    if (!diskOk(DIR)) {
      log('disco_quase_cheio', { channel: id });
      return;
    }
    const relative = incomingPath(id, event);
    const file = path.join(MEDIA, relative);
    mkdirSync(path.dirname(file), { recursive: true });
    // O arquivo já baixado fica: o mesmo pode vir de novo (o histórico de um novo pareamento), e
    // quem mandou não troca em silêncio o arquivo de uma mensagem antiga repetindo o id dela.
    // Baixa ao lado e só troca no fim: um download que falha não deixa um arquivo cortado.
    if (!existsSync(file)) {
      if (downloading.has(file)) return;
      downloading.add(file);
      const part = `${file}.part`;
      const guard = idleGuard(DOWNLOAD_IDLE_MS);
      try {
        const stream = await guard.until(
          downloadMediaMessage(msg, 'stream', {}, { logger, reuploadRequest: channel.sock?.updateMediaMessage }),
        );
        await pipeline(stream, guard.watch, createWriteStream(part), { signal: guard.signal });
        renameSync(part, file);
      } catch (error) {
        rmSync(part, { force: true });
        throw error;
      } finally {
        guard.done();
        downloading.delete(file);
      }
    }
    queue.push({
      type: 'media',
      channel: id,
      jid: event.jid,
      id: event.id,
      from_me: event.from_me,
      sender: event.sender,
      path: relative,
      mime: event.mime,
      size: statSync(file).size,
    });
  });
}

// As fotos dos contatos e dos grupos (a miniatura do WhatsApp), uma de cada vez e com pausa, para
// não encher o WhatsApp de perguntas: de quem manda mensagem e das conversas que o TicketFlow pede
// (rota avatars). Cada uma no máximo uma vez por dia; o evento `avatar` leva o caminho, ou nulo
// sem foto (ou escondida pela privacidade).
const AVATAR_EVERY_MS = 24 * 60 * 60 * 1000;
const AVATAR_PAUSE_MS = 1000;
const AVATAR_TIMEOUT_MS = 30_000;
const avatarChecked = new Map(); // `${canal}|${jid}` → quando
const avatars = makeSerialQueue((error) => log('erro_na_foto', { error: String(error) }));

function fetchAvatar(id, channel, jid, { force = false } = {}) {
  const key = `${id}|${jid}`;
  if (!jid || (!force && Date.now() - (avatarChecked.get(key) || 0) < AVATAR_EVERY_MS)) return;
  avatarChecked.set(key, Date.now());
  avatars(async () => {
    if (!channel.sock || channel.state !== 'connected') {
      avatarChecked.delete(key); // tenta de novo no próximo pedido
      return;
    }
    let url = null;
    try {
      url = await channel.sock.profilePictureUrl(jid, 'preview');
    } catch (error) {
      if (![401, 403, 404].includes(error?.data)) {
        avatarChecked.delete(key);
        throw error;
      }
    }
    let relative = null;
    if (url && diskOk(DIR)) {
      // Com prazo: uma conexão parada seguraria a fila das fotos para sempre.
      const response = await fetch(url, { signal: AbortSignal.timeout(AVATAR_TIMEOUT_MS) });
      if (!response.ok) throw new Error(`foto: HTTP ${response.status}`);
      relative = avatarPath(id, jid);
      const file = path.join(MEDIA, relative);
      mkdirSync(path.dirname(file), { recursive: true });
      writeFileSync(file, Buffer.from(await response.arrayBuffer()));
    }
    queue.push({ type: 'avatar', channel: id, jid, path: relative });
    await new Promise((resolve) => setTimeout(resolve, AVATAR_PAUSE_MS));
  });
}

// Cache na memória, por número: os dados dos grupos (groupMetadata: assunto, descrição e
// participantes) e o recado dos contatos. Perguntar ao WhatsApp leva ~0,2 s; o painel lateral, o
// nome dos grupos nas mensagens, os ticks do grupo e o envio ao grupo (cachedGroupMetadata, que
// a Baileys usa para saber a quem mandar) leem daqui. Ao conectar, os grupos vêm todos de uma
// vez (groupFetchAllParticipating); os eventos de grupo e as nossas mudanças atualizam ou apagam
// a entrada, e o prazo cobre o que escapar (o recado não tem evento).
const GROUP_TTL_MS = 30 * 60 * 1000;
const ABOUT_TTL_MS = 30 * 60 * 1000;

function cachedGroup(channel, jid) {
  const hit = channel.groupMeta?.get(jid);
  return hit && Date.now() - hit.at < GROUP_TTL_MS ? hit.meta : undefined;
}

function rememberGroup(channel, meta) {
  channel.groupMeta ??= new Map();
  if (meta?.id) channel.groupMeta.set(meta.id, { meta, at: Date.now() });
}

// O grupo mudou (entrou ou saiu alguém, nossas mudanças): pergunta de novo na próxima vez, e a
// pergunta que já estava em andamento não entra no cache (traria os participantes de antes).
function forgetGroup(channel, jid) {
  channel.groupMeta?.delete(jid);
  channel.groupFetching?.delete(jid);
}

// Sem a entrada, uma pergunta só por grupo: as confirmações e as mensagens que chegam juntas (e o
// envio) esperam a mesma resposta. Cada socket tem as suas (open() recomeça o mapa).
async function groupMeta(channel, jid) {
  const hit = cachedGroup(channel, jid);
  if (hit) return hit;
  channel.groupFetching ??= new Map();
  const fetching = channel.groupFetching;
  let pending = fetching.get(jid);
  if (!pending) {
    pending = channel.sock.groupMetadata(jid).then((meta) => {
      if (fetching.get(jid) === pending) rememberGroup(channel, meta); // não esquecida no meio
      return meta;
    });
    pending
      .finally(() => {
        if (fetching.get(jid) === pending) fetching.delete(jid);
      })
      .catch(() => {}); // o erro vai para quem pediu
    fetching.set(jid, pending);
  }
  return pending;
}

// O assunto e o tamanho dos grupos: a mensagem não traz.
async function groupInfo(channel, jid) {
  try {
    const meta = await groupMeta(channel, jid);
    // Os outros participantes (sem o próprio número): quantos precisam ler para o tick ficar azul.
    return { name: meta.subject || null, others: Math.max(1, (meta.participants?.length || 2) - 1) };
  } catch {
    return { name: null, others: null };
  }
}

async function contactAbout(channel, jid) {
  channel.about ??= new Map();
  const hit = channel.about.get(jid);
  if (hit && Date.now() - hit.at < ABOUT_TTL_MS) return hit.about;
  const status = await channel.sock.fetchStatus(jid).catch(() => null);
  const about = status?.[0]?.status?.status ?? null;
  if (status) channel.about.set(jid, { about, at: Date.now() });
  return about;
}

// O número de um participante (que pode vir só pelo LID), para a tela mostrar e achar o nome.
async function participantPhone(sock, participant) {
  if (participant.phoneNumber) return jidNormalizedUser(participant.phoneNumber);
  if (participant.id?.endsWith('@s.whatsapp.net')) return jidNormalizedUser(participant.id);
  const pn = await sock.signalRepository.lidMapping.getPNForLID(participant.id).catch(() => null);
  return pn ? jidNormalizedUser(pn) : null;
}

// Os dados do painel lateral: do contato, o recado; do grupo, a descrição, os participantes (com
// quem é admin) e se o nosso número é admin.
async function chatInfo(channel, jid) {
  const sock = channel.sock;
  if (!isGroup(jid)) return { about: await contactAbout(channel, jid) };
  let meta;
  try {
    meta = await groupMeta(channel, jid);
  } catch (error) {
    // O número saiu (ou foi tirado) do grupo: o WhatsApp não mostra mais os dados dele.
    if (notMember(error)) return { left: true };
    throw error;
  }
  const me = new Set([sock.user?.id, sock.user?.lid].filter(Boolean).map((j) => jidNormalizedUser(j)));
  const participants = [];
  for (const participant of meta.participants || []) {
    const phone = await participantPhone(sock, participant);
    const mine = me.has(jidNormalizedUser(participant.id)) || (phone && me.has(phone));
    participants.push({ jid: jidNormalizedUser(participant.id), phone, admin: participant.admin || null, me: Boolean(mine) });
  }
  return {
    subject: meta.subject || null,
    description: meta.desc || null,
    created: meta.creation || null,
    restrict: Boolean(meta.restrict),
    member_add: Boolean(meta.memberAddMode),
    participants,
  };
}

async function groupName(channel, jid) {
  return (await groupInfo(channel, jid)).name;
}

// No grupo, como no WhatsApp: ✓✓ quando todos receberam, azul quando todos leram. Quem recebeu e
// leu cada mensagem fica na memória (uma ponte reiniciada recomeça a conta; os ticks já gravados
// ficam). Sem saber o tamanho do grupo, fica no entregue.
const groupReceipts = new Map(); // `${canal}|${grupo}|${id}` → { delivered: Set, read: Set }
const GROUP_RECEIPTS_MAX = 5000;

async function groupReceipt(channelId, channel, receipt) {
  const { others } = await groupInfo(channel, receipt.jid);
  const events = [];
  for (const mid of receipt.ids) {
    const key = `${channelId}|${receipt.jid}|${mid}`;
    let seen = groupReceipts.get(key);
    if (!seen) {
      seen = { delivered: new Set(), read: new Set() };
      groupReceipts.set(key, seen);
      if (groupReceipts.size > GROUP_RECEIPTS_MAX) groupReceipts.delete(groupReceipts.keys().next().value);
    }
    const before = { delivered: seen.delivered.size, read: seen.read.size };
    seen.delivered.add(receipt.reader); // quem leu também recebeu
    if (receipt.status === 'read') seen.read.add(receipt.reader);
    const reached = (kind) => others && seen[kind].size >= others && before[kind] < others;
    const status = reached('read') ? 'read' : reached('delivered') ? 'delivered' : null;
    if (status) events.push({ type: 'status', channel: channelId, jid: receipt.jid, id: mid, status });
  }
  queue.push(...events);
}

// Um start por vez para cada número: o timer da reconexão e o Conectar da tela podem chegar juntos,
// e os dois passariam pela checagem do socket antes de ele existir (o await da sessão no meio),
// abrindo dois sockets na mesma sessão.
const starting = new Map(); // id → a promessa do start em andamento

// A versão do WhatsApp Web que a ponte diz ser. A da Baileys vem fixa no pacote e envelhece: velha,
// o WhatsApp recusa a conexão (405), e nem a sessão volta nem o pareamento gera o QR code. A ponte
// pergunta a atual ao WhatsApp Web e guarda; um 405 apaga, e a próxima conexão pergunta de novo.
// Sem resposta, vai a da Baileys (e pergunta de novo na próxima).
let webVersion = null;

async function waVersion() {
  if (webVersion) return webVersion;
  const latest = await fetchLatestWaWebVersion({ signal: AbortSignal.timeout(10_000) });
  if (!latest.isLatest) {
    log('erro_na_versao', { error: String(latest.error?.message || latest.error) });
    return latest.version;
  }
  webVersion = latest.version;
  log('versao_do_whatsapp_web', { version: webVersion.join('.') });
  return webVersion;
}

function start(id) {
  if (!starting.has(id)) starting.set(id, open(id).finally(() => starting.delete(id)));
  return starting.get(id);
}

async function open(id) {
  const existing = channels.get(id);
  // Já tem um socket ativo (conectado, conectando ou mostrando o QR code).
  if (existing?.sock && !existing.stopping) return existing;
  const dir = path.join(SESSIONS, id);
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  const { state, saveCreds } = await useMultiFileAuthState(dir);
  const channel = existing ?? { state: 'connecting', qr: null, phone: null, name: null, retries: 0 };
  // O Conectar da tela no meio de uma queda: a reconexão marcada não abre outro socket depois.
  clearTimeout(channel.retry);
  // groupFetching: as perguntas do socket anterior (morto) não servem a este.
  Object.assign(channel, { state: 'connecting', qr: null, stopping: false, groupFetching: new Map() });
  // Pareamento novo (sessão sem o número): os LIDs da sessão nova vão todos de novo.
  if (!state.creds.me) channel.lidsSent = new Set();
  channels.set(id, channel);

  const sock = makeWASocket({
    auth: state,
    logger,
    version: await waVersion(),
    browser: ['TicketFlow', 'Chrome', '120.0'],
    // O histórico vem uma vez só, no pareamento: pede tudo o que o celular mandar.
    syncFullHistory: true,
    // O celular continua recebendo as notificações.
    markOnlineOnConnect: false,
    // Sem guardar as mensagens enviadas aqui: o suficiente para o reenvio da criptografia.
    getMessage: async () => ({ conversation: '' }),
    // Os participantes do grupo no envio, do cache (sem ele, a Baileys pergunta a cada mensagem).
    // Sem a entrada (ou vencida), busca e guarda: sem isso, a Baileys perguntaria a cada envio.
    cachedGroupMetadata: async (jid) => (isGroup(jid) ? groupMeta(channel, jid) : undefined),
  });
  channel.sock = sock;

  // A pasta pode ter sido apagada (passkey, QR code expirado): a gravação atrasada não derruba a ponte.
  sock.ev.on('creds.update', () => {
    saveCreds().catch((error) => log('erro_ao_gravar_sessao', { channel: id, error: String(error) }));
  });

  // Passkey: depois da leitura do QR code, o WhatsApp pode exigir a passkey da conta para ligar um
  // aparelho novo (o fluxo "Shortcake", desde junho de 2026). A Baileys ainda não sabe responder
  // (Baileys#2672): sem isso, o celular pede outra leitura e a conexão expira. A ponte para e a
  // tela explica. Numa sessão que já conectou, o pedido é ignorado, como no Hermes Agent.
  sock.ws.on('CB:notification', (node) => {
    const { type, from } = node?.attrs || {};
    if (type !== 'passkey_prologue_request' || !['s.whatsapp.net', '@s.whatsapp.net'].includes(from)) return;
    if (channel.sock !== sock || channel.state === 'connected') return;
    log('passkey_exigida', { channel: id });
    channel.stopping = true;
    channel.sock = null;
    channel.state = 'passkey_required';
    channel.qr = null;
    sock.end(undefined);
    rmSync(dir, { recursive: true, force: true });
    connectionEvent(id, channel);
  });

  sock.ev.on('connection.update', (update) => {
    const { connection, lastDisconnect, qr } = update;
    if (qr) {
      channel.qr = qr;
      channel.state = 'pairing';
    }
    if (connection === 'open') {
      channel.qr = null;
      channel.state = 'connected';
      channel.retries = 0;
      channel.phone = sock.user?.id ? jidNormalizedUser(sock.user.id).split('@')[0] : null;
      channel.name = sock.user?.name || sock.user?.verifiedName || null;
      connectionEvent(id, channel);
      sock.groupFetchAllParticipating()
        .then((groups) => Object.values(groups || {}).forEach((meta) => rememberGroup(channel, meta)))
        .catch((error) => log('erro_nos_grupos', { channel: id, error: String(error) }));
      channel.lidsSent ??= new Set();
      const lids = knownLids(dir, channel.lidsSent);
      if (lids.length) {
        queue.push({ type: 'lids', channel: id, lids });
        for (const { lid } of lids) channel.lidsSent.add(lid);
      }
      log('conectado', { channel: id });
    } else if (connection === 'close') {
      const code = lastDisconnect?.error?.output?.statusCode;
      if (channel.stopping || channel.sock !== sock) return;
      channel.sock = null; // este socket acabou; o próximo start() cria outro
      if (channel.state === 'pairing' && code === DisconnectReason.timedOut) {
        // Os QR codes acabaram sem ninguém ler: para aqui, e a tela volta a oferecer o Conectar
        // (sem isso, a ponte geraria QR codes para sempre).
        channel.state = 'new';
        channel.qr = null;
        rmSync(dir, { recursive: true, force: true });
        connectionEvent(id, channel);
        log('qrcode_expirado', { channel: id });
        return;
      }
      if (code === DisconnectReason.loggedOut) {
        // Desconectado pelo celular (Aparelhos conectados → Sair): a sessão não vale mais.
        channel.state = 'logged_out';
        channel.qr = null;
        rmSync(dir, { recursive: true, force: true });
        connectionEvent(id, channel);
        log('desconectado_pelo_celular', { channel: id });
        return;
      }
      // 405: o WhatsApp recusou a versão; a próxima conexão pergunta a atual.
      if (code === 405) webVersion = null;
      channel.state = 'disconnected';
      channel.retries += 1;
      // 515: o WhatsApp pede para reconectar logo depois do pareamento.
      const delay = code === 515 ? 1000 : Math.min(60_000, 2000 * 2 ** Math.min(channel.retries, 5));
      log('reconectando', { channel: id, code, delay });
      clearTimeout(channel.retry);
      channel.retry = setTimeout(() => {
        if (channel.stopping || channel.sock) return;
        start(id).catch((error) => log('erro_ao_reconectar', { channel: id, error: String(error) }));
      }, delay);
      // O 515 do pareamento não é uma queda: não avisa.
      if (code !== 515) connectionEvent(id, channel);
    }
  });

  // Nós, pelo número e pelo LID (sem o aparelho).
  const ownJids = () => [...new Set([sock.user?.id, sock.user?.lid, state.creds.me?.id, state.creds.me?.lid].filter(Boolean).map((j) => jidNormalizedUser(j)))];

  sock.ev.on('messages.upsert', async ({ messages }) => {
    const events = [];
    const media = [];
    const lids = [];
    const me = ownJids();
    const openEdit = openEditWith(id, me);
    for (const msg of messages || []) {
      rememberSecret(msg, me);
      const event = messageEvent(id, msg, { openEdit });
      if (!event) continue;
      const pair = await withPhones(sock, msg, event);
      if (pair) lids.push(pair);
      // Apagada, editada, a reação ou a fixada: só o aviso (a conversa e quem o mandou, pelo
      // número, como a mensagem). A reação e a fixada mandadas daqui o TicketFlow já gravou, com
      // quem fez.
      if (NOTICES.has(event.type)) {
        if (!((event.type === 'reaction' || event.type === 'pin') && sentHere.has(msg.key.id))) events.push(event);
        continue;
      }
      if (isGroup(event.jid)) event.chat_name = await groupName(channel, event.jid);
      logUnsupported(id, msg, event);
      events.push(event);
      // O que enviamos daqui o TicketFlow já tem; o resto (inclusive o do celular), baixa.
      if (!sentHere.has(event.id)) media.push([msg, event]);
      fetchAvatar(id, channel, event.jid);
    }
    if (lids.length) events.unshift({ type: 'lids', channel: id, lids });
    queue.push(...events);
    for (const [msg, event] of media) download(id, channel, msg, event);
  });

  // Os ticks das nossas mensagens: entregue (✓✓) e lida (✓✓ azul), pelas confirmações lidas
  // direto (receiptOf), só as de outra pessoa. A Baileys continua confirmando o recebimento delas.
  sock.ws.on('CB:receipt', (node) => {
    const me = [sock.user?.id, sock.user?.lid, state.creds.me?.id, state.creds.me?.lid];
    const receipt = receiptOf(node, me);
    if (!receipt) return;
    if (!receipt.group) {
      queue.push(...receipt.ids.map((mid) => ({ type: 'status', channel: id, jid: receipt.jid, id: mid, status: receipt.status })));
      return;
    }
    groupReceipt(id, channel, receipt).catch((error) => log('erro_no_tick', { channel: id, error: String(error) }));
  });

  sock.ev.on('messaging-history.set', async ({ chats, contacts, messages }) => {
    const names = [];
    for (const chat of chats || []) {
      if (chat.id && chat.name) names.push({ jid: jidNormalizedUser(chat.id), name: chat.name });
    }
    for (const contact of contacts || []) {
      const name = contact.name || contact.notify || contact.verifiedName;
      const jid = contact.phoneNumber || contact.id;
      if (jid && name) names.push({ jid: jidNormalizedUser(jid), name });
    }
    const events = [];
    const media = [];
    if (names.length) events.push({ type: 'names', channel: id, names });
    const me = ownJids();
    const openEdit = openEditWith(id, me);
    for (const msg of messages || []) {
      rememberSecret(msg, me);
      const event = messageEvent(id, msg, { history: true, openEdit });
      if (!event) continue;
      await withPhones(sock, msg, event);
      events.push(event);
      if (NOTICES.has(event.type)) continue;
      logUnsupported(id, msg, event);
      media.push([msg, event]);
    }
    queue.push(...events);
    for (const [msg, event] of media) download(id, channel, msg, event);
    log('historico_recebido', { channel: id, mensagens: messages?.length || 0 });
  });

  sock.ev.on('groups.update', (updates) => {
    const names = [];
    for (const group of updates || []) {
      // O que mudou (assunto, descrição, regras) entra no que está guardado.
      const hit = group.id && channel.groupMeta?.get(group.id);
      if (hit) Object.assign(hit.meta, group);
      if (group.id && group.subject) names.push({ jid: group.id, name: group.subject });
    }
    if (names.length) queue.push({ type: 'names', channel: id, names });
  });

  sock.ev.on('groups.upsert', (groups) => {
    for (const meta of groups || []) rememberGroup(channel, meta);
  });

  // Entrou ou saiu alguém, ou mudou quem é admin: pergunta de novo na próxima vez.
  sock.ev.on('group-participants.update', ({ id: jid }) => {
    forgetGroup(channel, jid);
  });

  return channel;
}

async function logout(id) {
  const channel = channels.get(id);
  if (channel) {
    channel.stopping = true;
    try {
      await channel.sock?.logout();
    } catch {
      // já estava desconectado: basta apagar a sessão
    }
    channel.sock?.end?.(undefined);
    channels.delete(id);
  }
  rmSync(path.join(SESSIONS, id), { recursive: true, force: true });
}

async function describeChannel(id, channel) {
  const qr_svg = channel.qr ? await QRCode.toString(channel.qr, { type: 'svg', margin: 1 }) : null;
  return { id, state: channel.state, phone: channel.phone, name: channel.name, qr_svg };
}

// HTTP ------------------------------------------------------------------------------------------

// As rotas que pedem o número conectado e uma conversa (todas, menos `info`, de grupo).
const GROUP_ACTIONS = ['info', 'group-subject', 'group-add', 'group-picture', 'group-participants', 'group-description', 'group-invite', 'group-invite-send', 'group-leave'];

function send(res, status, body) {
  const data = JSON.stringify(body);
  res.writeHead(status, { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(data) });
  res.end(data);
}

async function readJson(req) {
  const chunks = [];
  for await (const chunk of req) chunks.push(chunk);
  return chunks.length ? JSON.parse(Buffer.concat(chunks).toString('utf8')) : {};
}

async function handle(req, res) {
  const url = new URL(req.url, 'http://ponte');
  const parts = url.pathname.split('/').filter(Boolean);

  if (req.method === 'GET' && url.pathname === '/channels') {
    const list = await Promise.all([...channels].map(([id, channel]) => describeChannel(id, channel)));
    return send(res, 200, list);
  }
  if (req.method === 'GET' && url.pathname === '/events') {
    const after = Number(url.searchParams.get('after') || 0);
    const wait = Math.min(Number(url.searchParams.get('wait') || 0), MAX_WAIT_S);
    let events = queue.read(after, BATCH);
    if (!events.length && wait > 0) {
      await queue.wait(wait * 1000);
      events = queue.read(after, BATCH);
    }
    return send(res, 200, events);
  }
  if (req.method === 'POST' && url.pathname === '/events/ack') {
    const { upto } = await readJson(req);
    queue.ack(Number(upto) || 0);
    return send(res, 200, { ok: true });
  }
  if (parts[0] === 'channels' && parts.length === 3 && req.method === 'POST') {
    const [, id, action] = parts;
    if (!UUID.test(id)) return send(res, 404, { error: 'canal inválido' });
    if (action === 'start') {
      return send(res, 200, await describeChannel(id, await start(id)));
    }
    if (action === 'logout') {
      await logout(id);
      return send(res, 200, { ok: true });
    }
    if (GROUP_ACTIONS.includes(action)) {
      const channel = channels.get(id);
      if (!channel?.sock || channel.state !== 'connected') return send(res, 503, { error: 'desconectado' });
      const body = await readJson(req);
      const jid = typeof body.jid === 'string' ? body.jid : '';
      if (!jid || (action !== 'info' && !isGroup(jid))) return send(res, 400, { error: 'conversa inválida' });
      if (action === 'info') return send(res, 200, await chatInfo(channel, jid));
      if (action === 'group-subject') {
        if (!body.subject) return send(res, 400, { error: 'nome vazio' });
        await channel.sock.groupUpdateSubject(jid, String(body.subject));
        forgetGroup(channel, jid);
        return send(res, 200, { ok: true });
      }
      if (action === 'group-add') {
        const phones = (Array.isArray(body.phones) ? body.phones : []).map((p) => String(p).replace(/\D/g, '')).filter(Boolean);
        if (!phones.length) return send(res, 400, { error: 'nenhum número' });
        const results = await channel.sock.groupParticipantsUpdate(jid, phones.map((p) => `${p}@s.whatsapp.net`), 'add');
        forgetGroup(channel, jid);
        return send(res, 200, results.map(({ status, jid: who, content }) => ({ status: String(status), jid: who || null, invite: addInvite(content) })));
      }
      if (action === 'group-participants') {
        const participants = (Array.isArray(body.participants) ? body.participants : []).filter((p) => typeof p === 'string' && /@(s\.whatsapp\.net|lid)$/.test(p));
        if (!participants.length || !['remove', 'promote', 'demote'].includes(body.action)) return send(res, 400, { error: 'participantes ou ação inválidos' });
        const results = await channel.sock.groupParticipantsUpdate(jid, participants, body.action);
        forgetGroup(channel, jid);
        return send(res, 200, results.map(({ status, jid: who }) => ({ status: String(status), jid: who || null })));
      }
      if (action === 'group-description') {
        await channel.sock.groupUpdateDescription(jid, body.description ? String(body.description) : undefined);
        forgetGroup(channel, jid);
        return send(res, 200, { ok: true });
      }
      if (action === 'group-invite') {
        const code = body.reset ? await channel.sock.groupRevokeInvite(jid) : await channel.sock.groupInviteCode(jid);
        return send(res, 200, { code: code || null });
      }
      if (action === 'group-invite-send') {
        const phone = String(body.phone || '').replace(/\D/g, '');
        const code = typeof body.code === 'string' ? body.code : '';
        if (!phone || !code) return send(res, 400, { error: 'número e código são obrigatórios' });
        const meta = await groupMeta(channel, jid);
        const invite = { jid, inviteCode: code, inviteExpiration: Number(body.expiration) || 0, subject: meta.subject || '', text: '' };
        await channel.sock.sendMessage(`${phone}@s.whatsapp.net`, { groupInvite: invite });
        return send(res, 200, { ok: true });
      }
      if (action === 'group-leave') {
        await channel.sock.groupLeave(jid);
        forgetGroup(channel, jid);
        return send(res, 200, { ok: true });
      }
      const file = resolveInside(MEDIA, body.path);
      if (!file || !existsSync(file)) return send(res, 400, { error: 'arquivo inválido' });
      await channel.sock.updateProfilePicture(jid, { url: file });
      fetchAvatar(id, channel, jid, { force: true });
      return send(res, 200, { ok: true });
    }
    if (action === 'avatars') {
      const channel = channels.get(id);
      if (!channel?.sock || channel.state !== 'connected') return send(res, 503, { error: 'desconectado' });
      const { jids } = await readJson(req);
      for (const jid of Array.isArray(jids) ? jids : []) {
        if (typeof jid === 'string') fetchAvatar(id, channel, jid);
      }
      return send(res, 200, { ok: true });
    }
    if (action === 'avatar-full') {
      // Quem abre a foto para ver: a original, não a miniatura da lista. Fora da fila das
      // miniaturas (é uma pessoa esperando), mas só uma por vez por pedido.
      const channel = channels.get(id);
      if (!channel?.sock || channel.state !== 'connected') return send(res, 503, { error: 'desconectado' });
      const { jid } = await readJson(req);
      if (typeof jid !== 'string' || !jid) return send(res, 400, { error: 'jid vazio' });
      let url = null;
      try {
        url = await channel.sock.profilePictureUrl(jid, 'image');
      } catch (error) {
        if (![401, 403, 404].includes(error?.data)) throw error;
      }
      if (!url || !diskOk(DIR)) return send(res, 200, { path: null });
      const response = await fetch(url, { signal: AbortSignal.timeout(AVATAR_TIMEOUT_MS) });
      if (!response.ok) throw new Error(`foto: HTTP ${response.status}`);
      const relative = avatarPath(id, jid).replace(/\.jpg$/, '.full.jpg');
      const file = path.join(MEDIA, relative);
      mkdirSync(path.dirname(file), { recursive: true });
      writeFileSync(file, Buffer.from(await response.arrayBuffer()));
      return send(res, 200, { path: relative });
    }
    if (action === 'lookup') {
      const channel = channels.get(id);
      if (!channel?.sock || channel.state !== 'connected') return send(res, 503, { error: 'desconectado' });
      const phone = String((await readJson(req)).phone || '').replace(/\D/g, '');
      if (!phone) return send(res, 400, { error: 'número vazio' });
      const [found] = (await channel.sock.onWhatsApp(phone)) || [];
      return send(res, 200, { jid: found?.exists ? found.jid : null });
    }
    if (action === 'group-create') {
      const channel = channels.get(id);
      if (!channel?.sock || channel.state !== 'connected') return send(res, 503, { error: 'desconectado' });
      const body = await readJson(req);
      const subject = String(body.subject || '');
      const phones = [...new Set((Array.isArray(body.phones) ? body.phones : []).map((p) => String(p).replace(/\D/g, '')).filter(Boolean))];
      if (!subject || !phones.length) return send(res, 400, { error: 'nome e números são obrigatórios' });
      // O jid de cada número pelo WhatsApp (no Brasil, o celular antigo fica sem o 9).
      const jids = new Map();
      for (const phone of phones) {
        const [found] = (await channel.sock.onWhatsApp(phone)) || [];
        if (found?.exists) jids.set(phone, found.jid);
      }
      if (!jids.size) return send(res, 200, { jid: null, results: phones.map((phone) => ({ phone, status: '404', invite: null })) });
      const meta = await channel.sock.groupCreate(subject, [...jids.values()]);
      rememberGroup(channel, meta);
      // A Baileys não devolve o erro de quem não entrou (a privacidade só aceita convite): quem
      // falta vai de novo pelo adicionar, que traz o status e o convite.
      const inside = new Set(meta.participants.flatMap((p) => [p.id, p.phoneNumber]).filter(Boolean));
      const missing = [...jids.values()].filter((jid) => !inside.has(jid));
      const added = new Map();
      if (missing.length) {
        const results = await channel.sock.groupParticipantsUpdate(meta.id, missing, 'add');
        for (const { status, jid: who, content } of results) added.set(who, { status: String(status) === '409' ? '200' : String(status), invite: addInvite(content) });
        forgetGroup(channel, meta.id);
      }
      const results = phones.map((phone) => {
        const jid = jids.get(phone);
        if (!jid) return { phone, status: '404', invite: null };
        return { phone, status: '200', invite: null, ...added.get(jid) };
      });
      return send(res, 200, { jid: meta.id, subject: meta.subject || subject, results });
    }
    if (action === 'send-media') {
      const channel = channels.get(id);
      if (!channel?.sock || channel.state !== 'connected') return send(res, 503, { error: 'desconectado' });
      const { jid, path: relative, kind, mime, file_name: fileName, caption, id: messageId, quoted, forwarded, mentions } = await readJson(req);
      const file = resolveInside(MEDIA, relative);
      if (!jid || !file || !existsSync(file)) return send(res, 400, { error: 'arquivo inválido' });
      if (messageId) {
        sentHere.add(messageId);
        if (sentHere.size > 10_000) sentHere.delete(sentHere.values().next().value);
      }
      const content = mediaContent({ file, kind, mime, fileName, caption });
      const marked = caption ? mentionJids(mentions) : [];
      if (marked.length) content.mentions = marked;
      if (forwarded) content.contextInfo = FORWARDED;
      const sent = await channel.sock.sendMessage(jid, content, sendOptions(jid, { id: messageId, quoted }));
      return send(res, 200, { id: sent?.key?.id ?? messageId });
    }
    if (action === 'revoke') {
      const channel = channels.get(id);
      if (!channel?.sock || channel.state !== 'connected') return send(res, 503, { error: 'desconectado' });
      const { jid, id: messageId } = await readJson(req);
      if (!jid || !messageId) return send(res, 400, { error: 'jid e id são obrigatórios' });
      await channel.sock.sendMessage(jid, { delete: ownKey(jid, messageId) });
      return send(res, 200, { ok: true });
    }
    if (action === 'edit') {
      const channel = channels.get(id);
      if (!channel?.sock || channel.state !== 'connected') return send(res, 503, { error: 'desconectado' });
      const { jid, id: messageId, text } = await readJson(req);
      if (!jid || !messageId || !text) return send(res, 400, { error: 'jid, id e text são obrigatórios' });
      await channel.sock.sendMessage(jid, { text, edit: ownKey(jid, messageId) });
      return send(res, 200, { ok: true });
    }
    if (action === 'react') {
      const channel = channels.get(id);
      if (!channel?.sock || channel.state !== 'connected') return send(res, 503, { error: 'desconectado' });
      const { jid, target, emoji, id: messageId } = await readJson(req);
      if (!jid || !target?.id || typeof emoji !== 'string') return send(res, 400, { error: 'jid, target e emoji são obrigatórios' });
      if (messageId) {
        sentHere.add(messageId);
        if (sentHere.size > 10_000) sentHere.delete(sentHere.values().next().value);
      }
      await channel.sock.sendMessage(jid, reactContent(jid, target, emoji), sendOptions(jid, { id: messageId }));
      return send(res, 200, { ok: true });
    }
    if (action === 'pin') {
      const channel = channels.get(id);
      if (!channel?.sock || channel.state !== 'connected') return send(res, 503, { error: 'desconectado' });
      const { jid, target, seconds, id: messageId } = await readJson(req);
      if (!jid || !target?.id || !Number.isInteger(seconds)) return send(res, 400, { error: 'jid, target e seconds são obrigatórios' });
      if (messageId) {
        sentHere.add(messageId);
        if (sentHere.size > 10_000) sentHere.delete(sentHere.values().next().value);
      }
      await channel.sock.sendMessage(jid, pinContent(jid, target, seconds), sendOptions(jid, { id: messageId }));
      return send(res, 200, { ok: true });
    }
    if (action === 'send') {
      const channel = channels.get(id);
      if (!channel?.sock || channel.state !== 'connected') return send(res, 503, { error: 'desconectado' });
      const { jid, text, location, contact, id: messageId, quoted, forwarded, mentions } = await readJson(req);
      const content = sendContent({ text, location, contact, forwarded, mentions });
      if (!jid || !content) return send(res, 400, { error: 'jid e o texto, o contato ou a localização são obrigatórios' });
      const sent = await channel.sock.sendMessage(jid, content, sendOptions(jid, { id: messageId, quoted }));
      return send(res, 200, { id: sent?.key?.id ?? messageId });
    }
  }
  return send(res, 404, { error: 'não encontrado' });
}

const server = createServer((req, res) => {
  handle(req, res).catch((error) => {
    log('erro', { url: req.url, error: String(error) });
    // O WhatsApp não deixou (o número não é admin do grupo, por exemplo): 403 para a tela explicar.
    const forbidden = [401, 403].includes(error?.data) || [401, 403].includes(error?.output?.statusCode);
    if (!res.headersSent) send(res, forbidden ? 403 : 500, { error: String(error) });
  });
});
// O long-poll segura a resposta por até MAX_WAIT_S.
server.requestTimeout = (MAX_WAIT_S + 10) * 1000;

if (existsSync(SOCKET)) unlinkSync(SOCKET);
server.listen(SOCKET, () => log('ponte_iniciada', { socket: SOCKET }));

// Pareado: a sessão já tem o número (creds.me). Um pareamento abandonado no meio não volta sozinho.
function paired(id) {
  try {
    return Boolean(JSON.parse(readFileSync(path.join(SESSIONS, id, 'creds.json'), 'utf8')).me);
  } catch {
    return false;
  }
}

// Os números já pareados voltam sozinhos.
for (const id of readdirSync(SESSIONS)) {
  if (UUID.test(id) && paired(id)) {
    start(id).catch((error) => log('erro_ao_iniciar', { channel: id, error: String(error) }));
  }
}

process.on('unhandledRejection', (error) => log('erro_nao_tratado', { error: String(error) }));

function shutdown() {
  for (const channel of channels.values()) {
    channel.stopping = true;
    channel.sock?.end?.(undefined);
  }
  server.close();
  queue.close();
  process.exit(0);
}
process.on('SIGTERM', shutdown);
process.on('SIGINT', shutdown);
