// Arquivos do chat, na pasta `media` da ponte (WHATSAPP_DIR/media), que o TicketFlow também lê e
// grava: `in/<canal>/<conversa>/<remetente>/<id>` o que chega, `out/<conversa>/…` o que os
// funcionários enviam. Os caminhos trocados com o TicketFlow são relativos a ela.

import { statfsSync } from 'node:fs';
import path from 'node:path';

// Abaixo disto de espaço livre, a ponte não baixa mais nada: disco cheio derruba o PostgreSQL, e os
// chamados param junto. A mensagem fica com "mídia não baixada".
export const MIN_FREE = 0.1;
// No histórico do pareamento, só as mídias pequenas (o resto ficaria baixando por horas).
export const HISTORY_MAX = 5 * 1024 * 1024;

export function diskOk(dir, statfs = statfsSync) {
  try {
    const { bavail, blocks } = statfs(dir);
    return blocks > 0 && bavail / blocks >= MIN_FREE;
  } catch {
    return false;
  }
}

// Caminho relativo vindo do TicketFlow: só dentro da pasta de mídia.
export function resolveInside(root, relative) {
  if (typeof relative !== 'string' || !relative || path.isAbsolute(relative)) return null;
  const full = path.resolve(root, relative);
  return full.startsWith(path.resolve(root) + path.sep) ? full : null;
}

// O arquivo de uma mensagem que chega: uma pasta por conversa e por quem mandou (`me`, as nossas),
// e o id do WhatsApp, só com letras e números. O id é escolhido por quem manda: sem a conversa e o
// remetente no caminho, outra pessoa mandaria um arquivo com o id de uma mensagem alheia e tomaria
// o lugar do arquivo dela.
export function incomingPath(channel, { jid, sender, from_me: fromMe, id }) {
  const clean = (value) => String(value).replace(/[^A-Za-z0-9]/g, '_');
  return path.join('in', channel, clean(jid), fromMe ? 'me' : clean(sender), clean(id));
}

// A foto de um contato ou grupo: uma por conversa, trocada quando muda.
export function avatarPath(channel, jid) {
  return path.join('avatars', channel, `${String(jid).replace(/[^A-Za-z0-9]/g, '_')}.jpg`);
}

// O conteúdo do sendMessage da Baileys para cada tipo. O GIF do WhatsApp (o MP4 da biblioteca do
// número, ou um recebido e encaminhado) vai como vídeo que toca em loop (`gifPlayback`); o arquivo
// .gif e o SVG vão como documento (o WhatsApp não mostra GIF como foto), o áudio não leva legenda e
// a voz (gravada na tela, ou uma recebida e encaminhada) vai como mensagem de voz, a do microfone
// no WhatsApp.
export function mediaContent({ file, kind, mime, fileName, caption }) {
  const media = { url: file };
  const text = caption || undefined;
  if (kind === 'image' && mime !== 'image/gif' && mime !== 'image/svg+xml') {
    return { image: media, mimetype: mime, caption: text };
  }
  if (kind === 'video') return { video: media, mimetype: mime, caption: text };
  if (kind === 'gif') return { video: media, mimetype: mime, gifPlayback: true, caption: text };
  if (kind === 'audio') return { audio: media, mimetype: mime };
  if (kind === 'voice') return { audio: media, mimetype: mime, ptt: true };
  return { document: media, mimetype: mime || 'application/octet-stream', fileName, caption: text };
}

// O prazo de um download que parou (a conexão com o servidor de arquivos do WhatsApp para de mandar
// dados sem fechar): sem ele, a fila dos downloads, um de cada vez, ficaria presa para sempre.
// `until` espera o começo do download (a Baileys não aceita um signal) e `watch`, no meio do
// pipeline, renova o prazo a cada pedaço que chega: um arquivo grande pode levar o tempo que for.
export function idleGuard(ms) {
  const controller = new AbortController();
  let timer;
  const touch = () => {
    clearTimeout(timer);
    timer = setTimeout(() => controller.abort(new Error(`download parado há ${ms / 1000} s`)), ms);
  };
  touch();
  const aborted = new Promise((_, reject) => {
    controller.signal.addEventListener('abort', () => reject(controller.signal.reason), { once: true });
  });
  aborted.catch(() => {});
  return {
    signal: controller.signal,
    until(promise) {
      // O stream que chegar depois do prazo é fechado (senão a conexão ficaria aberta).
      promise.then((value) => controller.signal.aborted && value?.destroy?.(), () => {});
      return Promise.race([promise, aborted]);
    },
    async *watch(source) {
      for await (const chunk of source) {
        touch();
        yield chunk;
      }
    },
    done() {
      clearTimeout(timer);
    },
  };
}

// Uma fila que roda até `limit` tarefas ao mesmo tempo, na ordem em que entraram, sem segurar as
// mensagens. O erro de uma vai para `onError` e a fila continua.
export function makeLimitedQueue(limit, onError) {
  let running = 0;
  const waiting = [];
  const next = () => {
    while (running < limit && waiting.length) {
      const { job, resolve } = waiting.shift();
      running += 1;
      Promise.resolve()
        .then(job)
        .catch(onError)
        .finally(() => {
          running -= 1;
          resolve();
          next();
        });
    }
  };
  return (job) =>
    new Promise((resolve) => {
      waiting.push({ job, resolve });
      next();
    });
}

// Uma de cada vez (as fotos dos contatos).
export function makeSerialQueue(onError) {
  return makeLimitedQueue(1, onError);
}

// Os downloads da mídia que chega, em duas filas: um vídeo grande leva minutos para baixar, e as
// fotos, os áudios e as figurinhas (até SMALL_MAX) não esperam por ele. Os pequenos vão
// SMALL_AT_ONCE de cada vez (o histórico do pareamento traz centenas); os grandes, e os de tamanho
// desconhecido, um de cada vez.
export const SMALL_MAX = 5 * 1024 * 1024;
export const SMALL_AT_ONCE = 2;

export function makeDownloadLanes(onError) {
  const small = makeLimitedQueue(SMALL_AT_ONCE, onError);
  const large = makeLimitedQueue(1, onError);
  return (size, job) => (size > 0 && size <= SMALL_MAX ? small : large)(job);
}
