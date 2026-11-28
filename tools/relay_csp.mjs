// Pins relay/index.html's inline <script> and <style> by hash, in its meta CSP and in
// relay/vercel.json's headers. Run after editing the relay page: node tools/relay_csp.mjs
// (tests/relay.test.mjs fails while either copy is stale.)
import { createHash } from 'node:crypto';
import { readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

export const RELAY_DIR = fileURLToPath(new URL('../relay/', import.meta.url));

const inline = (html, tag) => {
  const m = html.match(new RegExp(`<${tag}>([\\s\\S]*?)</${tag}>`));
  if (!m) throw new Error(`no inline <${tag}> in relay/index.html`);
  return m[1];
};
const sha = (text) => `'sha256-${createHash('sha256').update(text, 'utf8').digest('base64')}'`;

export function relayCsp(html) {
  const meta = [
    "default-src 'none'",
    `script-src ${sha(inline(html, 'script'))}`,
    `style-src ${sha(inline(html, 'style'))}`,
    "base-uri 'none'",
    "form-action 'none'",
  ].join('; ');
  // frame-ancestors only works as a header; a meta CSP ignores it.
  return { meta, header: `${meta}; frame-ancestors 'none'` };
}

export function relayScript(html) {
  return inline(html, 'script');
}

const NO_STORE = [{ key: 'Cache-Control', value: 'no-store' }];

export function vercelConfig(headerCsp) {
  return {
    $schema: 'https://openapi.vercel.sh/vercel.json',
    framework: null,
    headers: [
      {
        source: '/(.*)',
        headers: [
          { key: 'Content-Security-Policy', value: headerCsp },
          { key: 'Referrer-Policy', value: 'no-referrer' },
          { key: 'X-Frame-Options', value: 'DENY' },
          { key: 'X-Content-Type-Options', value: 'nosniff' },
        ],
      },
      { source: '/', headers: NO_STORE },
      { source: '/index.html', headers: NO_STORE },
    ],
  };
}

export const META_RE = /(<meta http-equiv="Content-Security-Policy" content=")[^"]*(">)/;

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const path = RELAY_DIR + 'index.html';
  const html = readFileSync(path, 'utf8');
  const { meta, header } = relayCsp(html);
  writeFileSync(path, html.replace(META_RE, `$1${meta}$2`));
  writeFileSync(RELAY_DIR + 'vercel.json', JSON.stringify(vercelConfig(header), null, 2) + '\n');
  console.log(meta);
}
