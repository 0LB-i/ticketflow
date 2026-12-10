import assert from 'node:assert/strict';
import { test } from 'node:test';

import { PassThrough, Readable, Writable } from 'node:stream';
import { pipeline } from 'node:stream/promises';

import { avatarPath, diskOk, idleGuard, incomingPath, makeDownloadLanes, makeLimitedQueue, mediaContent, resolveInside, SMALL_AT_ONCE, SMALL_MAX } from './media.js';

test('caminhos vindos do TicketFlow ficam dentro da pasta de mídia', () => {
  assert.equal(resolveInside('/m', 'out/c1/a.pdf'), '/m/out/c1/a.pdf');
  assert.equal(resolveInside('/m', '../sessions/x/creds.json'), null);
  assert.equal(resolveInside('/m', '/etc/passwd'), null);
  assert.equal(resolveInside('/m', ''), null);
  assert.equal(resolveInside('/m', 'out/../../x'), null);
});

test('o arquivo que chega: a conversa, quem mandou e o id, sem caracteres estranhos', () => {
  const jid = '5511999990000@s.whatsapp.net';
  assert.equal(
    incomingPath('c1', { jid, sender: jid, from_me: false, id: '3EB0/../X' }),
    'in/c1/5511999990000_s_whatsapp_net/5511999990000_s_whatsapp_net/3EB0____X',
  );
  assert.equal(incomingPath('c1', { jid, sender: null, from_me: true, id: 'A' }), 'in/c1/5511999990000_s_whatsapp_net/me/A');
  // O mesmo id mandado por outra pessoa (no grupo ou em outra conversa) não cai no mesmo arquivo.
  const grupo = { jid: '1203@g.us', from_me: false, id: 'A' };
  assert.notEqual(
    incomingPath('c1', { ...grupo, sender: '5511888880000@s.whatsapp.net' }),
    incomingPath('c1', { ...grupo, sender: '5511777770000@s.whatsapp.net' }),
  );
});

test('reserva de disco: abaixo de 10% livre, não baixa', () => {
  assert.equal(diskOk('/', () => ({ bavail: 20, blocks: 100 })), true);
  assert.equal(diskOk('/', () => ({ bavail: 5, blocks: 100 })), false);
  assert.equal(diskOk('/', () => { throw new Error('x'); }), false);
});

test('o conteúdo de envio de cada tipo', () => {
  const base = { file: '/m/a', fileName: 'a', caption: '*Ana:*' };
  assert.deepEqual(mediaContent({ ...base, kind: 'image', mime: 'image/png' }), {
    image: { url: '/m/a' },
    mimetype: 'image/png',
    caption: '*Ana:*',
  });
  assert.ok(mediaContent({ ...base, kind: 'image', mime: 'image/gif' }).document);
  assert.ok(mediaContent({ ...base, kind: 'video', mime: 'video/mp4' }).video);
  assert.deepEqual(mediaContent({ ...base, kind: 'gif', mime: 'video/mp4' }), {
    video: { url: '/m/a' },
    mimetype: 'video/mp4',
    gifPlayback: true,
    caption: '*Ana:*',
  });
  assert.deepEqual(mediaContent({ ...base, kind: 'audio', mime: 'audio/mpeg' }), {
    audio: { url: '/m/a' },
    mimetype: 'audio/mpeg',
  });
  assert.deepEqual(mediaContent({ ...base, kind: 'voice', mime: 'audio/ogg; codecs=opus' }), {
    audio: { url: '/m/a' },
    mimetype: 'audio/ogg; codecs=opus',
    ptt: true,
  });
  const doc = mediaContent({ ...base, kind: 'document', mime: null, fileName: 'nota.pdf' });
  assert.equal(doc.fileName, 'nota.pdf');
  assert.equal(doc.mimetype, 'application/octet-stream');
});

test('a foto do contato fica numa pasta por número, com o jid sem caracteres estranhos', () => {
  assert.equal(avatarPath('c1', '5511999990000@s.whatsapp.net'), 'avatars/c1/5511999990000_s_whatsapp_net.jpg');
  assert.equal(avatarPath('c1', '../x@g.us'), 'avatars/c1/___x_g_us.jpg');
});

const sink = () => new Writable({ write: (_chunk, _enc, done) => done() });

test('download parado no meio: desiste no prazo, em vez de prender a fila', async () => {
  const guard = idleGuard(50);
  const source = new PassThrough();
  source.write('um pedaço'); // e depois mais nada, sem fechar
  await assert.rejects(pipeline(source, guard.watch, sink(), { signal: guard.signal }), { name: 'AbortError' });
  guard.done();
});

test('download que não começa: desiste no prazo', async () => {
  const guard = idleGuard(50);
  await assert.rejects(guard.until(new Promise(() => {})), /download parado/);
});

test('download que continua chegando passa do prazo sem desistir', async () => {
  const guard = idleGuard(80);
  async function* devagar() {
    for (let i = 0; i < 5; i++) {
      await new Promise((resolve) => setTimeout(resolve, 40)); // 200 ms no total, 40 por pedaço
      yield Buffer.from('x');
    }
  }
  const stream = await guard.until(Promise.resolve(Readable.from(devagar())));
  await pipeline(stream, guard.watch, sink(), { signal: guard.signal });
  guard.done();
});

// Uma tarefa que só termina quando o teste manda (`finish`), e anota quando começou.
function controlled(started, name) {
  let finish;
  const done = new Promise((resolve) => { finish = resolve; });
  return { finish, job: () => { started.push(name); return done; } };
}
const tick = () => new Promise((resolve) => setImmediate(resolve));

test('a fila roda até o limite ao mesmo tempo, na ordem, e segue depois de um erro', async () => {
  const started = [];
  const errors = [];
  const run = makeLimitedQueue(2, (error) => errors.push(error.message));
  const [a, b, c] = ['a', 'b', 'c'].map((name) => controlled(started, name));
  run(a.job);
  run(b.job);
  const third = run(c.job);
  run(() => { started.push('falha'); throw new Error('quebrou'); });
  await tick();
  assert.deepEqual(started, ['a', 'b']); // a terceira espera uma vaga
  a.finish();
  await tick();
  assert.deepEqual(started, ['a', 'b', 'c']);
  b.finish();
  c.finish();
  await third;
  await tick();
  assert.deepEqual(started, ['a', 'b', 'c', 'falha']);
  assert.deepEqual(errors, ['quebrou']);
});

test('o arquivo pequeno não espera o grande, e o de tamanho desconhecido vai com os grandes', async () => {
  const started = [];
  const download = makeDownloadLanes(() => {});
  const video = controlled(started, 'video');
  const semTamanho = controlled(started, 'sem tamanho');
  download(SMALL_MAX + 1, video.job);
  download(null, semTamanho.job);
  const fotos = Array.from({ length: SMALL_AT_ONCE + 1 }, (_, i) => controlled(started, `foto${i}`));
  for (const foto of fotos) download(1000, foto.job);
  await tick();
  // O vídeo baixando segura só o de tamanho desconhecido; as fotos, SMALL_AT_ONCE de cada vez.
  assert.deepEqual(started, ['video', ...fotos.slice(0, SMALL_AT_ONCE).map((_, i) => `foto${i}`)]);
  fotos[0].finish();
  await tick();
  assert.ok(started.includes(`foto${SMALL_AT_ONCE}`) && !started.includes('sem tamanho'));
  video.finish();
  await tick();
  assert.ok(started.includes('sem tamanho'));
  for (const foto of fotos) foto.finish();
  semTamanho.finish();
});
