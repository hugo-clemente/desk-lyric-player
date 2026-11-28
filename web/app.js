'use strict';

const CFG = Object.assign({ rotation: 0, lyricOffsetMs: 0, demo: false }, window.LYRICPI);
// Lines settle over ~0.8 s, so start moving a touch before the timestamp.
const LEAD_MS = 220;
const HUD_MS = 1500;

const $ = (sel, root = document) => root.querySelector(sel);
const stage = $('#stage');
const playerEl = $('#player');
const pane = $('#lyrics-pane');
const syncedEl = $('#synced');
const plainEl = $('#plain');
const plainInner = $('.plain-inner');
const msgEl = $('#lyric-msg');
const hud = $('#hud');

if (new URLSearchParams(location.search).has('kiosk')) document.body.classList.add('kiosk');

// ---------- stage fit + rotation ----------

function fit() {
  const turned = CFG.rotation !== 0;
  const w = turned ? 720 : 1560, h = turned ? 1560 : 720;
  const s = Math.min(innerWidth / w, innerHeight / h);
  stage.style.transform = `translate(-50%, -50%) rotate(${CFG.rotation}deg) scale(${s})`;
}
addEventListener('resize', fit);
fit();

function screenToStage(dx, dy) {
  const m = new DOMMatrix(getComputedStyle(stage).transform).inverse();
  return { x: m.a * dx + m.c * dy, y: m.b * dx + m.d * dy };
}

// ---------- state from the server ----------

let snap = null;
let clockOffset = 0; // server clock minus ours
let lyrics = null;
let connected = false;

function serverNow() { return Date.now() + clockOffset; }

// A network blip doesn't stop the speaker, so keep the lyrics moving while offline.
let lastKnownPlaying = false;

function position() {
  if (!snap || !snap.track) return 0;
  let p = snap.progress_ms;
  if (snap.status === 'playing' || (snap.status === 'offline' && lastKnownPlaying)) p += serverNow() - snap.sampled_at_ms;
  return Math.max(0, Math.min(p, snap.track.duration_ms));
}

// ---------- socket ----------

let ws = null;
let backoff = 500;

function connect() {
  ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`);
  ws.onopen = () => { connected = true; backoff = 500; render(); };
  ws.onmessage = (e) => handle(JSON.parse(e.data));
  ws.onclose = () => {
    connected = false;
    render();
    setTimeout(connect, backoff);
    backoff = Math.min(backoff * 2, 5000);
  };
}

function send(msg) {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(msg));
}

function handle(msg) {
  switch (msg.type) {
    case 'snapshot':
      clockOffset = msg.server_now_ms - Date.now();
      if (msg.status === 'playing' || msg.status === 'paused') lastKnownPlaying = msg.status === 'playing';
      snap = msg;
      render();
      break;
    case 'lyrics':
      lyrics = msg.lyrics;
      renderLyrics();
      break;
    case 'volume':
      showVolume(msg.volume, msg.muted);
      break;
    case 'notice':
      showNotice(msg.text);
      break;
  }
}

// ---------- top-level render ----------

let shownTrackId = null;
// Show nothing until the first snapshot so a normal boot never flashes "Nothing playing".
let bootGraceOver = false;
setTimeout(() => { bootGraceOver = true; render(); }, 2500);

function render() {
  stage.classList.toggle('disconnected', !connected || (snap && snap.status === 'offline'));
  const status = snap ? snap.status : 'idle';
  let view;
  if (!snap) view = connected || !bootGraceOver ? 'none' : 'idle';
  else if (status === 'needs_login') view = 'login';
  else if (snap.track) view = 'player';
  else view = 'idle';
  stage.dataset.view = view;

  const offline = !connected || status === 'offline';
  $('#idle').classList.toggle('offline', offline && view === 'idle');
  $('#idle-caption').textContent = !snap && !connected ? 'Starting' : offline ? 'Offline, reconnecting' : 'Nothing playing';

  if (view === 'login') renderLogin();
  if (view === 'idle') applyTint(null);
  if (view !== 'player') return;

  const t = snap.track;
  playerEl.classList.toggle('paused', status === 'paused' || (status === 'offline' && !lastKnownPlaying));
  playerEl.classList.toggle('muted', !!snap.muted);
  $('#device').textContent = status === 'paused' ? 'Paused' : status === 'offline' ? 'Offline' : (snap.device_name || 'Spotify');

  if (t.id !== shownTrackId) {
    const first = shownTrackId === null;
    shownTrackId = t.id;
    swapMeta(t, first);
    setCover(t.art_url);
    renderLyrics();
  }
}

function swapMeta(t, instant) {
  const meta = $('.meta');
  const apply = () => {
    $('#title').textContent = t.title;
    $('#artist').textContent = t.artists.join(', ');
    meta.classList.remove('swap');
  };
  if (instant) return apply();
  meta.classList.add('swap');
  setTimeout(apply, 300);
}

let shownLoginUrl;
function renderLogin() {
  const url = snap.login_url || null;
  if (url === shownLoginUrl) return;
  shownLoginUrl = url;
  $('#login').classList.toggle('no-network', !url);
  $('#login-title').textContent = url ? 'Scan to connect Spotify' : 'Connect the box to Wi-Fi';
  $('#login-sub').textContent = url ? 'Use a phone on the same Wi-Fi' : 'The code to connect Spotify appears once the box is online';
  $('#qr').innerHTML = url ? qrSvg(url) : '';
  $('#login-url').textContent = url ? url.replace(/^http:\/\//, '') : '';
}

const QR_QUIET = 4; // modules of blank margin; scanners need at least 4
const QR_MAX_PX = 380;

function qrSvg(text) {
  const qr = qrcode(0, 'M');
  qr.addData(text);
  qr.make();
  const n = qr.getModuleCount();
  const size = n + 2 * QR_QUIET;
  // Whole pixels per module keep every edge on the pixel grid, so no module blurs into its neighbour.
  const px = Math.floor(QR_MAX_PX / size) * size;
  let d = '';
  for (let r = 0; r < n; r++) {
    for (let c = 0; c < n; c++) if (qr.isDark(r, c)) d += `M${c + QR_QUIET} ${r + QR_QUIET}h1v1h-1z`;
  }
  return `<svg viewBox="0 0 ${size} ${size}" width="${px}" height="${px}" shape-rendering="crispEdges" role="img" aria-label="QR code for ${text}"><path d="${d}"/></svg>`;
}

// ---------- cover + tint ----------

const cover = $('.cover');
let coverImgs = [document.createElement('img'), document.createElement('img')];
coverImgs.forEach((img) => { img.className = 'art'; img.alt = ''; cover.appendChild(img); });
let coverFront = 0;
let coverSrc = null;
let coverZ = 1;

function artSrc(url) {
  if (!url) return null;
  // Spotify's CDN is proxied so the canvas that reads the tint stays same-origin.
  return /^https?:/.test(url) ? `/art?u=${encodeURIComponent(url)}` : url;
}

function setCover(url) {
  const src = artSrc(url);
  if (src === coverSrc) return;
  coverSrc = src;
  const back = coverImgs[1 - coverFront];
  if (!src) {
    coverImgs.forEach((i) => i.classList.remove('show'));
    applyTint(null);
    return;
  }
  back.onload = () => {
    if (coverSrc !== src) return;
    // Fade the new cover in over the old one, so nothing shows through mid-fade.
    const old = coverImgs[coverFront];
    back.style.zIndex = ++coverZ;
    back.classList.add('show');
    setTimeout(() => { if (coverImgs[coverFront] !== old) old.classList.remove('show'); }, 950);
    coverFront = 1 - coverFront;
    applyTint(paletteFrom(back));
  };
  back.onerror = () => { if (coverSrc === src) applyTint(null); };
  back.src = src;
}

function rgbToHsl(r, g, b) {
  r /= 255; g /= 255; b /= 255;
  const max = Math.max(r, g, b), min = Math.min(r, g, b), l = (max + min) / 2;
  if (max === min) return [0, 0, l];
  const d = max - min;
  const s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
  let h = max === r ? (g - b) / d + (g < b ? 6 : 0) : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
  return [h / 6, s, l];
}

// Weighted hue histogram: saturated mid-tones win, near-black/white pixels are ignored.
function paletteFrom(img) {
  try {
    const N = 36, BINS = 12;
    const c = document.createElement('canvas');
    c.width = c.height = N;
    const g = c.getContext('2d', { willReadFrequently: true });
    g.drawImage(img, 0, 0, N, N);
    const px = g.getImageData(0, 0, N, N).data;
    const bins = Array.from({ length: BINS }, () => ({ w: 0, h: 0, s: 0, l: 0 }));
    let total = 0, avgL = 0;
    for (let i = 0; i < px.length; i += 4) {
      const [h, s, l] = rgbToHsl(px[i], px[i + 1], px[i + 2]);
      avgL += l;
      if (l < 0.07 || l > 0.94) continue;
      const w = s * s * (1 - Math.abs(l - 0.5) * 1.3);
      const b = bins[Math.floor(h * BINS) % BINS];
      b.w += w; b.h += h * w; b.s += s * w; b.l += l * w;
      total += w;
    }
    const ranked = bins.map((b, i) => ({ ...b, i })).filter((b) => b.w > 0).sort((a, b) => b.w - a.w);
    if (!ranked.length || total < (N * N) * 0.01) {
      return { neutral: true, l: avgL / (N * N) };
    }
    const mean = (b) => ({ h: b.h / b.w, s: b.s / b.w, l: b.l / b.w });
    const p = mean(ranked[0]);
    // Runner-up hue, if it is a real colour mass rather than anti-aliasing between two others.
    const second = ranked[1] && ranked[1].w > ranked[0].w * 0.12 ? ranked[1] : null;
    const q = second ? mean(second) : { h: (p.h + 0.08) % 1, s: p.s * 0.8, l: p.l };
    return { neutral: false, p, q };
  } catch (e) {
    return null;
  }
}

const hsl = (h, s, l) => `hsl(${(h * 360).toFixed(1)} ${(s * 100).toFixed(1)}% ${(l * 100).toFixed(1)}%)`;
const clamp = (x, a, b) => Math.max(a, Math.min(b, x));

function applyTint(pal) {
  const st = stage.style;
  if (!pal) {
    st.setProperty('--base', '#141418');
    st.setProperty('--c1', 'hsl(38 34% 30%)');
    st.setProperty('--c2', 'hsl(250 16% 24%)');
  } else if (pal.neutral) {
    st.setProperty('--base', 'hsl(240 6% 9%)');
    st.setProperty('--c1', hsl(0.1, 0.05, clamp(pal.l * 0.6, 0.2, 0.36)));
    st.setProperty('--c2', 'hsl(240 6% 18%)');
  } else {
    const { p, q } = pal;
    st.setProperty('--base', hsl(p.h, clamp(p.s * 0.55, 0.12, 0.45), 0.095));
    st.setProperty('--c1', hsl(p.h, clamp(p.s, 0.3, 0.72), clamp(p.l, 0.34, 0.46)));
    st.setProperty('--c2', hsl(q.h, clamp(q.s, 0.25, 0.68), clamp(q.l * 0.9, 0.26, 0.4)));
  }
}
applyTint(null);

// ---------- lyrics ----------

const LY = { key: null, kind: null, lines: [], els: [], heights: [], active: null };
const SMALL = 0.6;
const GAP = 24;
const ANCHOR_Y = 318; // where the current line's centre sits in the 720 px pane

function renderLyrics() {
  const track = snap && snap.track;
  if (!track) return;
  let kind, lines = [];
  if (track.kind === 'episode') kind = 'episode';
  else if (!lyrics || lyrics.track_id !== track.id) kind = 'loading';
  else { kind = lyrics.kind; lines = lyrics.lines; }
  const key = `${track.id}:${kind}`;
  if (key === LY.key) return;
  const trackChanged = !LY.key || LY.key.split(':')[0] !== track.id;
  LY.key = key;

  const build = () => {
    LY.kind = kind;
    LY.active = null;
    if (kind === 'synced') {
      pane.dataset.kind = 'synced';
      buildSynced(lines);
    } else if (kind === 'plain') {
      pane.dataset.kind = 'plain';
      buildPlain(lines);
    } else {
      pane.dataset.kind = 'msg';
      buildMessage(kind);
    }
    pane.classList.remove('swap');
  };
  // Cached lyrics can land inside the fade-out; a stale timer would then rebuild "loading" over them.
  clearTimeout(LY.pendingBuild);
  if ((trackChanged && pane.dataset.kind) || pane.classList.contains('swap')) {
    pane.classList.add('swap');
    LY.pendingBuild = setTimeout(build, 260);
  } else {
    build();
  }
}

function buildSynced(lines) {
  LY.lines = lines;
  LY.els = lines.map((ln) => {
    const el = document.createElement('div');
    el.className = 'line';
    if (ln.text) el.textContent = ln.text;
    else {
      el.classList.add('break');
      el.innerHTML = '<span class="d">•</span><span class="d">•</span><span class="d">•</span>';
    }
    return el;
  });
  syncedEl.replaceChildren(...LY.els);
  LY.heights = LY.els.map((el) => el.offsetHeight);
  placeLines(currentLine(), true);
}

function currentLine() {
  const t = position() - CFG.lyricOffsetMs + LEAD_MS;
  const L = LY.lines;
  let lo = 0, hi = L.length - 1, ans = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (L[mid].t_ms <= t) { ans = mid; lo = mid + 1; } else hi = mid - 1;
  }
  return ans;
}

function lineStyle(d, lit) {
  if (d === 0 && lit) return { s: 1, o: 1 };
  if (d >= 0) return { s: SMALL, o: [0.5, 0.36, 0.26, 0.2, 0.14][Math.min(d - (lit ? 1 : 0), 4)] };
  return { s: SMALL, o: [0.3, 0.2, 0.13][Math.min(-d - 1, 2)] };
}

function placeLines(active, instant) {
  LY.active = active;
  const n = LY.els.length;
  if (!n) return;
  const lit = active >= 0;
  const a = Math.max(active, 0);
  const H = LY.heights;
  const y = new Array(n);
  const st = new Array(n);
  for (let i = 0; i < n; i++) st[i] = lineStyle(i - a, lit);
  y[a] = ANCHOR_Y - (H[a] * st[a].s) / 2;
  for (let i = a + 1; i < n; i++) y[i] = y[i - 1] + H[i - 1] * st[i - 1].s + GAP * (st[i - 1].s === 1 ? 1.1 : 1);
  for (let i = a - 1; i >= 0; i--) y[i] = y[i + 1] - GAP - H[i] * st[i].s;

  if (instant) syncedEl.classList.add('instant');
  for (let i = 0; i < n; i++) {
    const el = LY.els[i];
    const far = i < a - 4 || i > a + 9;
    el.style.visibility = far ? 'hidden' : 'visible';
    el.style.transform = `translate3d(0, ${y[i].toFixed(1)}px, 0) scale(${st[i].s})`;
    el.style.opacity = far ? 0 : st[i].o;
    el.classList.toggle('active', lit && i === a);
  }
  if (instant) {
    void syncedEl.offsetHeight;
    syncedEl.classList.remove('instant');
  }
}

let plainScroll = 0;
function buildPlain(lines) {
  plainInner.replaceChildren(...lines.map((ln) => {
    const p = document.createElement('p');
    if (ln.text) p.textContent = ln.text; else p.className = 'gap';
    return p;
  }));
  plainScroll = 0;
  plainInner.style.transform = 'translate3d(0, 0, 0)';
}

function buildMessage(kind) {
  msgEl.className = `lyric-msg ${kind}`;
  if (kind === 'loading') {
    msgEl.innerHTML = '<div class="skeleton"><span></span><span></span><span></span></div>';
  } else if (kind === 'instrumental') {
    msgEl.innerHTML = '<div class="eq"><i></i><i></i><i></i><i></i></div><div class="headline">Instrumental</div><div class="sub">No words, just the music</div>';
  } else if (kind === 'episode') {
    msgEl.innerHTML = '<div class="headline">Podcast episode</div><div class="sub">Lyrics show up for songs</div>';
  } else {
    msgEl.innerHTML = '<div class="headline">No lyrics found</div>';
  }
}

// Plain lyrics scroll by drag. Done by hand because the stage is rotated: the drag
// is mapped back into stage coordinates so "up" follows the text, not the panel.
(() => {
  let drag = null, vel = 0, raf = 0;
  const maxScroll = () => Math.max(0, plainInner.offsetHeight - 720);
  const apply = () => {
    plainScroll = clamp(plainScroll, 0, maxScroll());
    plainInner.style.transform = `translate3d(0, ${-plainScroll}px, 0)`;
  };
  plainEl.addEventListener('pointerdown', (e) => {
    cancelAnimationFrame(raf);
    drag = { x: e.clientX, y: e.clientY, t: performance.now() };
    vel = 0;
    plainEl.setPointerCapture(e.pointerId);
  });
  plainEl.addEventListener('pointermove', (e) => {
    if (!drag) return;
    const d = screenToStage(e.clientX - drag.x, e.clientY - drag.y);
    const now = performance.now();
    plainScroll -= d.y;
    vel = -d.y / Math.max(1, now - drag.t);
    drag = { x: e.clientX, y: e.clientY, t: now };
    apply();
  });
  const end = () => {
    if (!drag) return;
    drag = null;
    const glide = () => {
      if (Math.abs(vel) < 0.02) return;
      plainScroll += vel * 16;
      vel *= 0.94;
      apply();
      raf = requestAnimationFrame(glide);
    };
    raf = requestAnimationFrame(glide);
  };
  plainEl.addEventListener('pointerup', end);
  plainEl.addEventListener('pointercancel', end);
})();

// ---------- frame loop ----------

const fmt = (ms) => {
  const s = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
};
const fill = $('.fill');
const elapsedEl = $('#elapsed');
const remainingEl = $('#remaining');
let lastSecond = -1;
let lastFillPx = -1;

// A timer, not requestAnimationFrame: any style write per vsync makes Chromium produce
// 60 frames/s, about 0.4 core on the Pi 4. DOM is touched only when a pixel or a line changes.
function tick() {
  if (stage.dataset.view !== 'player' || !snap || !snap.track) return;
  const pos = position();
  const dur = snap.track.duration_ms || 1;
  const fillPx = Math.round((pos / dur) * fill.offsetWidth);
  if (fillPx !== lastFillPx) {
    lastFillPx = fillPx;
    fill.style.transform = `scaleX(${(pos / dur).toFixed(4)})`;
  }
  const sec = Math.floor(pos / 1000);
  if (sec !== lastSecond) {
    lastSecond = sec;
    elapsedEl.textContent = fmt(pos);
    remainingEl.textContent = '-' + fmt(dur - pos);
  }
  if (LY.kind === 'synced' && LY.els.length) {
    const idx = currentLine();
    if (idx !== LY.active) placeLines(idx, Math.abs(idx - LY.active) > 6);
  }
}
setInterval(tick, 50);

// ---------- clock ----------

const clockFmt = new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
const dateFmt = new Intl.DateTimeFormat(undefined, { weekday: 'long', day: 'numeric', month: 'long' });
function tickClock() {
  const now = new Date();
  $('#clock').textContent = clockFmt.format(now);
  $('#date').textContent = dateFmt.format(now);
  setTimeout(tickClock, 1000 - now.getMilliseconds() + 5);
}
tickClock();

// ---------- HUD (volume + notices) ----------

let hudTimer = 0;
function flashHud() {
  hud.classList.add('show');
  clearTimeout(hudTimer);
  hudTimer = setTimeout(() => hud.classList.remove('show'), HUD_MS);
}

function showVolume(volume, muted) {
  hud.classList.remove('notice');
  hud.classList.toggle('muted', muted);
  $('use', hud).setAttribute('href', muted ? '#i-muted' : '#i-speaker');
  $('.hud-fill', hud).style.transform = `scaleX(${muted ? 0 : volume / 100})`;
  $('.hud-label', hud).textContent = muted ? 'Muted' : `${volume}%`;
  flashHud();
}

function showNotice(text) {
  hud.classList.remove('muted');
  hud.classList.add('notice');
  $('use', hud).setAttribute('href', '#i-info');
  $('.hud-label', hud).textContent = text;
  flashHud();
}

// ---------- input: touch buttons + dev keyboard ----------

document.querySelectorAll('[data-cmd]').forEach((btn) => {
  btn.addEventListener('click', () => send({ cmd: btn.dataset.cmd }));
});
addEventListener('contextmenu', (e) => e.preventDefault());

const KEYS = {
  ' ': { cmd: 'toggle' },
  ArrowLeft: { cmd: 'prev' },
  ArrowRight: { cmd: 'next' },
  ArrowUp: { cmd: 'volume', clicks: 1 },
  ArrowDown: { cmd: 'volume', clicks: -1 },
  m: { cmd: 'mute' },
};
const DEMO_SCENES = { p: 'play', i: 'idle', l: 'login', o: 'offline', f: 'fixed-volume' };

addEventListener('keydown', (e) => {
  if (KEYS[e.key]) {
    e.preventDefault();
    send(KEYS[e.key]);
  } else if (CFG.demo && DEMO_SCENES[e.key]) {
    fetch(`/demo/scene/${DEMO_SCENES[e.key]}`, { method: 'POST' });
  }
});

document.fonts.ready.then(() => {
  // Line heights depend on the real font; re-measure once it has loaded.
  if (LY.kind === 'synced') buildSynced(LY.lines);
});

render();
connect();
