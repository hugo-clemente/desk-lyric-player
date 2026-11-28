// The relay page's own inline script, run outside a browser: node --test tests/
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';

import { META_RE, RELAY_DIR, relayCsp, relayScript, vercelConfig } from '../tools/relay_csp.mjs';

const html = readFileSync(RELAY_DIR + 'index.html', 'utf8');
const vectors = JSON.parse(readFileSync(new URL('./host_vectors.json', import.meta.url), 'utf8'));

// No `document` here, so the script only defines its functions.
const relay = vm.createContext({ URLSearchParams, atob });
vm.runInContext(relayScript(html) + '\n;globalThis.api = { isBoxHost, relayTarget };', relay);
const { isBoxHost, relayTarget } = relay.api;

const b64url = (s) => Buffer.from(s, 'utf8').toString('base64url');
const stateFor = (host, nonce = 'n0nce') => b64url(JSON.stringify({ n: nonce, h: host }));

test('accepts every LAN host in the shared vectors', () => {
  for (const host of vectors.accept) {
    assert.equal(isBoxHost(host), true, host);
    const search = `?code=abc&state=${stateFor(host)}`;
    assert.equal(relayTarget(search), `http://${host}/callback${search}`, host);
  }
});

test('refuses every other host, so it is never an open redirect', () => {
  for (const host of vectors.reject) {
    assert.equal(isBoxHost(host), false, JSON.stringify(host));
    assert.equal(relayTarget(`?code=abc&state=${stateFor(host)}`), null, JSON.stringify(host));
  }
});

test('forwards a cancelled login so the box can say so', () => {
  const search = `?error=access_denied&state=${stateFor('192.168.1.49:8888')}`;
  assert.equal(relayTarget(search), `http://192.168.1.49:8888/callback${search}`);
});

test('refuses a missing, malformed or overlong state', () => {
  for (const search of [
    '',
    '?code=abc',
    '?code=abc&state=',
    '?code=abc&state=not*base64',
    `?code=abc&state=${b64url('not json')}`,
    `?code=abc&state=${b64url('["192.168.1.49:8888"]')}`,
    `?code=abc&state=${b64url(JSON.stringify({ n: 'x' }))}`,
    `?code=abc&state=${b64url(JSON.stringify({ n: 1, h: '192.168.1.49' }))}`,
    `?code=abc&state=${stateFor('192.168.1.49', 'x'.repeat(400))}`,
  ]) {
    assert.equal(relayTarget(search), null, search);
  }
});

test('reads the state the box writes', () => {
  // Same bytes as lyricpi.lanlogin.encode_state("abc", "192.168.1.49:8888").
  const fromPython = 'eyJuIjoiYWJjIiwiaCI6IjE5Mi4xNjguMS40OTo4ODg4In0';
  assert.equal(relayTarget(`?code=c&state=${fromPython}`), `http://192.168.1.49:8888/callback?code=c&state=${fromPython}`);
});

test('the pinned CSP hashes match the inline code, in the page and in vercel.json', () => {
  const { meta, header } = relayCsp(html);
  assert.equal(html.match(META_RE)[0].split('content="')[1].slice(0, -2), meta, 'run: node tools/relay_csp.mjs');
  const deployed = JSON.parse(readFileSync(RELAY_DIR + 'vercel.json', 'utf8'));
  assert.deepEqual(deployed, vercelConfig(header), 'run: node tools/relay_csp.mjs');
});

test('the page loads nothing from anywhere', () => {
  assert.doesNotMatch(html, /\s(src|href)="(?!#)/);
  assert.match(html, /<meta name="referrer" content="no-referrer">/);
});
