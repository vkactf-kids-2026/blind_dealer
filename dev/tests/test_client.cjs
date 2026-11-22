const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const {webcrypto} = require('node:crypto');

const source = readFileSync(join(__dirname, '../static/app.js'), 'utf8');
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const response = (status, data) => ({status, ok: status >= 200 && status < 300, json: async () => data});

function harness(fetch, full = false) {
  const elements = new Map();
  function element() {
    return {disabled: false, hidden: false, textContent: '',
      append() {}, replaceChildren() {}, setAttribute() {}};
  }
  const document = {
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, element());
      return elements.get(id);
    },
    createElement: element,
    createTextNode: text => text,
  };
  const context = vm.createContext({document, fetch, crypto: webcrypto,
    AbortController, DOMException, setTimeout, clearTimeout});
  vm.runInContext(full ? source : source.slice(0, source.lastIndexOf('(async () => {')), context);
  return {run: code => vm.runInContext(code, context), elements};
}

function stalled(signal) {
  return new Promise((_, reject) => signal.addEventListener('abort', () =>
    reject(new DOMException('Cancelled', 'AbortError')), {once: true}));
}

test('a stalled start is retried quickly with the same identifier', async () => {
  const messages = [];
  const client = harness(async (_path, options) => {
    messages.push(JSON.parse(options.body));
    if (messages.length === 1) return stalled(options.signal);
    return response(200, {status: 'playing', round: 1});
  });
  const start = Date.now();
  const game = await client.run('request("/api/new", {})');
  assert.equal(game.round, 1);
  assert.ok(Date.now() - start < 2000);
  assert.equal(messages.length, 2);
  assert.match(messages[0].request_id, /^[0-9a-f]{32}$/);
  assert.equal(messages[0].request_id, messages[1].request_id);
  await sleep(900);
  assert.equal(messages.length, 2, 'unused third attempt should be cancelled');
});

test('a lost move response is recovered through state after a replay conflict', async () => {
  let posts = 0;
  const client = harness(async (path, options) => {
    if (path === '/api/state') return response(200, {wins: 1, round: 2, status: 'playing'});
    posts++;
    if (posts === 1) return stalled(options.signal);
    return response(409, {error: 'Round already played'});
  });
  const game = await client.run('request("/api/guess", {round: 1, cards: ["JC","QC","KC","AC","JD"]})');
  assert.equal(game.wins, 1);
  assert.equal(game.round, 2);
  assert.equal(posts, 2);
});

test('fast responses do not cause extra requests', async () => {
  let calls = 0;
  const client = harness(async () => { calls++; return response(200, {wins: 0}); });
  await client.run('request("/api/state")');
  await sleep(1700);
  assert.equal(calls, 1);
});

test('background restoration does not disable start or overwrite a newly started game', async () => {
  let stateCalls = 0;
  const client = harness(async path => {
    if (path === '/api/state') {
      stateCalls++;
      await sleep(1000);
      return response(404, {error: 'No old session'});
    }
    return response(200, {practice: [], wins: 0, round: 1, rounds: 10, status: 'playing'});
  }, true);
  assert.equal(client.elements.get('new').disabled, false);
  await client.run('act("/api/new", {})');
  await sleep(2800);
  assert.equal(client.elements.get('score').textContent, '0 / 10 побед');
  assert.equal(client.elements.get('new').disabled, false);
  assert.equal(client.elements.get('message').textContent, 'Три колоды открыты. Следующий ход за вами.');
  assert.ok(stateCalls >= 1);
});
