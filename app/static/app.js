/* Pi Dashboard - frontend senza dipendenze oltre a Chart.js (servito in locale). */
'use strict';

// ------------------------------------------------------------------ utilità
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const nf = (d = 0) => new Intl.NumberFormat('it-IT', { minimumFractionDigits: d, maximumFractionDigits: d });
const n0 = nf(0), n1 = nf(1), n2 = nf(2);

const store = {
  get(k, d) { try { const v = localStorage.getItem('pidash.' + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem('pidash.' + k, JSON.stringify(v)); } catch { /* ignora */ } },
};

function bytes(b, d = 1) {
  if (b == null) return 'n/d';
  const u = ['B', 'KB', 'MB', 'GB', 'TB']; let i = 0; let v = Math.abs(b);
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return `${nf(i === 0 ? 0 : d).format(Math.sign(b) * v)} ${u[i]}`;
}
const rate = (b) => `${bytes(b)}/s`;
function dur(s) {
  s = Math.max(0, Math.round(s));
  const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
  return d ? `${d} g ${h} h` : h ? `${h} h ${m} min` : m ? `${m} min` : `${s} s`;
}
const fmtTime = (ts, withSec = false) => new Date(ts * 1000).toLocaleString('it-IT',
  { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', ...(withSec ? { second: '2-digit' } : {}) });
const hhmm = (ts, sec = false) => new Date(ts * 1000).toLocaleTimeString('it-IT', { hour: '2-digit', minute: '2-digit', ...(sec ? { second: '2-digit' } : {}) });
const ago = (ts) => (ts ? `${dur(Date.now() / 1000 - ts)} fa` : 'mai');
function parseISO(s) { const t = Date.parse(s || ''); return Number.isNaN(t) || t < 946684800000 ? null : t / 1000; }
const isPhone = () => window.matchMedia('(max-width: 699px)').matches;

const ICON = {
  good: '<svg viewBox="0 0 12 12" aria-hidden="true"><circle cx="6" cy="6" r="5" fill="currentColor"/></svg>',
  warn: '<svg viewBox="0 0 12 12" aria-hidden="true"><path d="M6 1 11.5 11H.5z" fill="currentColor"/></svg>',
  crit: '<svg viewBox="0 0 12 12" aria-hidden="true"><path d="M6 .5 11.5 6 6 11.5.5 6z" fill="currentColor"/></svg>',
  off: '<svg viewBox="0 0 12 12" aria-hidden="true"><circle cx="6" cy="6" r="4.2" fill="none" stroke="currentColor" stroke-width="1.6"/></svg>',
};
const status = (kind, text) => `<span class="st ${kind}">${ICON[kind] || ''}${esc(text)}</span>`;

function toast(msg, err = false) {
  const el = document.createElement('div');
  el.className = 'toast' + (err ? ' err' : '');
  el.textContent = msg;
  el.title = 'Tocca per chiudere';
  el.onclick = () => el.remove();
  $('#toasts').append(el);
  setTimeout(() => el.remove(), err ? 7000 : 3500);
}

// copia negli appunti; senza HTTPS il browser non offre navigator.clipboard e si usa il vecchio metodo
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const ta = document.createElement('textarea');
    ta.value = text; ta.setAttribute('readonly', ''); ta.style.cssText = 'position:fixed;top:0;left:0;opacity:0';
    ($('dialog[open]') || document.body).append(ta);     // fuori da una finestra aperta non si può selezionare
    ta.select();
    try { document.execCommand('copy'); } finally { ta.remove(); }
  }
  toast(`Copiato: ${text}`);
}
const copyBtn = (text) => `<button type="button" class="icon-btn" data-copy="${esc(text)}" aria-label="Copia ${esc(text)}" title="Copia"><svg class="ic"><use href="#i-copy"/></svg></button>`;

async function api(path, opts = {}) {
  const r = await fetch(path, {
    method: opts.method || 'GET', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pi-dashboard' },
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
  });
  if (r.status === 401 && !path.includes('/login')) { location.href = '/login'; throw new Error('Sessione scaduta'); }
  if (!r.ok) {
    let m = r.statusText;
    try { const j = await r.json(); m = typeof j.detail === 'string' ? j.detail : m; } catch { /* ignora */ }
    throw new Error(m);
  }
  return r.json();
}

function confirmDialog({ title, text, danger = false, okLabel = 'Conferma', password = false }) {
  return new Promise((resolve) => {
    const dlg = $('#dlg-confirm');
    $('#cf-title').textContent = title; $('#cf-text').textContent = text;
    const ok = $('#cf-ok'); ok.textContent = okLabel;
    ok.className = 'btn ' + (danger ? 'danger' : 'primary');
    $('#cf-pw-wrap').hidden = !password; $('#cf-pw').value = '';
    dlg.addEventListener('close', () => resolve(dlg.returnValue === 'ok' ? (password ? $('#cf-pw').value : true) : null), { once: true });
    dlg.returnValue = 'cancel';
    dlg.showModal();
    (password ? $('#cf-pw') : $('#dlg-confirm button[value=cancel]')).focus();
  });
}

// ------------------------------------------------------------------ stato globale
const S = {
  live: [], last: null, thresholds: { temp_warn: 75, temp_crit: 82, cpu_high: 90, mem_high: 90, disk_high: 90 },
  info: null, failures: 0, tab: null, top: [],
};
const WINDOW = 300; // secondi mostrati nei grafici live e nelle sparkline
const MAX_LIVE = 400;
const TABS = ['panoramica', 'storico', 'processi', 'container', 'porte', 'monitor', 'sistema', 'eventi', 'schermo'];
const MORE_TABS = ['porte', 'monitor', 'sistema', 'eventi', 'schermo'];

// ------------------------------------------------------------------ grafici
const C = { s1: '#3987e5', s2: '#d95926', s3: '#199e70', s4: '#c98500', s7: '#9085e9', grid: '#2c2c2a', axis: '#383835', muted: '#94938a' };

const crosshair = {
  id: 'crosshair',
  afterDatasetsDraw(chart) {
    const a = chart.tooltip?.getActiveElements?.();
    if (!a || !a.length) return;
    const x = a[0].element.x, { top, bottom } = chart.chartArea, ctx = chart.ctx;
    ctx.save(); ctx.strokeStyle = C.axis; ctx.lineWidth = 1; ctx.beginPath(); ctx.moveTo(x, top); ctx.lineTo(x, bottom); ctx.stroke(); ctx.restore();
  },
};

// fasce sullo sfondo (chart.$bands = [{ from, to }]): gli episodi di carico nei grafici dello Storico
const bands = {
  id: 'bands',
  beforeDatasetsDraw(chart) {
    const list = chart.$bands, a = chart.chartArea, x = chart.scales.x;
    if (!list || !list.length || !a) return;
    const ctx = chart.ctx;
    ctx.save(); ctx.fillStyle = 'rgba(250,178,25,.2)';
    for (const b of list) {
      const x0 = Math.max(a.left, x.getPixelForValue(b.from)), x1 = Math.min(a.right, x.getPixelForValue(b.to));
      if (x1 > x0) ctx.fillRect(x0, a.top, Math.max(2, x1 - x0), a.bottom - a.top);
    }
    ctx.restore();
  },
};

const dataset = (s) => ({
  label: s.label, data: [], borderColor: s.color, borderWidth: 2, pointRadius: 0, pointHoverRadius: 5,
  pointHitRadius: 14, pointHoverBackgroundColor: s.color, pointHoverBorderColor: '#1a1a19', pointHoverBorderWidth: 2,
  tension: 0.25, spanGaps: false, fill: !!s.fill, backgroundColor: s.fill ? s.color + '22' : 'transparent',
});

function makeChart(canvas, o) {
  return new Chart(canvas, {
    type: 'line',
    plugins: [crosshair, bands],
    data: { datasets: o.series.map(dataset) },
    options: {
      animation: false, responsive: true, maintainAspectRatio: false,
      interaction: { mode: 'index', intersect: false },
      layout: { padding: { right: 6 } },
      scales: {
        x: { type: 'linear', grid: { display: false }, border: { color: C.axis }, ticks: { color: C.muted, maxTicksLimit: isPhone() ? 4 : 6, maxRotation: 0, callback: (v) => o.xFmt(v) } },
        y: { beginAtZero: o.yMin === undefined, min: o.yMin, suggestedMax: o.yMax, grid: { color: C.grid }, border: { display: false },
          ticks: { color: C.muted, maxTicksLimit: 5, callback: (v) => o.yFmt(v) } },
      },
      plugins: {
        legend: { display: false },
        tooltip: {
          backgroundColor: '#222221', borderColor: 'rgba(255,255,255,.12)', borderWidth: 1, padding: 10, boxPadding: 4,
          titleColor: C.muted, bodyColor: '#f0efec', usePointStyle: true,
          callbacks: {
            title: (it) => (it.length ? o.tipTitle(it[0].parsed.x) : ''),
            label: (c) => ` ${c.dataset.label}: ${o.yFmt(c.parsed.y, true)}`,
            labelColor: (c) => ({ borderColor: c.dataset.borderColor, backgroundColor: c.dataset.borderColor, borderRadius: 5 }),
          },
        },
      },
    },
  });
}

function legend(el, series) {
  el.innerHTML = series.map((s) => `<span><i style="background:${s.color}"></i>${esc(s.label)}</span>`).join('');
}

// ------------------------------------------------------------------ router e aggiornamenti periodici
const tasks = [];
const enter = Object.create(null);          // senza prototipo: un nome come "constructor" non è una funzione di entrata
function every(ms, tabs, fn) { tasks.push({ ms, tabs: tabs === '*' ? null : [].concat(tabs), fn, last: 0, busy: false }); }
function loop() {
  const now = Date.now();
  for (const t of tasks) {
    if (document.hidden || now - t.last < t.ms || t.busy) continue;
    if (t.tabs && !t.tabs.includes(S.tab)) continue;
    t.last = now; t.busy = true;
    Promise.resolve().then(t.fn).catch(() => {}).finally(() => { t.busy = false; });
  }
}

function route() {
  const t = TABS.includes(location.hash.slice(1)) ? location.hash.slice(1) : 'panoramica';
  const was = S.tab;
  S.tab = t;
  TABS.forEach((n) => { $('#tab-' + n).hidden = n !== t; });
  $$('[data-tab]').forEach((a) => (a.dataset.tab === t ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current')));
  $('#tb-more').classList.toggle('on', MORE_TABS.includes(t));
  if ($('#dlg-more').open) $('#dlg-more').close();
  document.body.classList.toggle('kiosk', t === 'schermo');
  if (t === 'schermo' && was !== 'schermo') kioskStart(); else if (was === 'schermo' && t !== 'schermo') kioskStop();
  tasks.forEach((x) => { if (!x.tabs || x.tabs.includes(t)) x.last = 0; });
  if (TABS.includes(t) && typeof enter[t] === 'function') enter[t]();
  if (S.last) renderLive(S.last);
  window.scrollTo(0, 0);
}

// ------------------------------------------------------------------ banner
function renderBanner() {
  const items = [];
  if (S.failures >= 3) items.push(`<div class="alert crit" role="alert">${status('crit', 'Dashboard non raggiungibile')}<span class="muted">Sto riprovando… Il Raspberry potrebbe essere in riavvio.</span></div>`);
  for (const a of (S.last?.alerts || [])) {
    items.push(`<div class="alert ${a.level}" role="alert">${status(a.level, a.level === 'crit' ? 'Critico' : 'Avviso')}<span>${esc(a.message)}</span></div>`);
  }
  $('#banner').innerHTML = items.join('');
}

// ------------------------------------------------------------------ tessere, core, riepiloghi live
function sparkSVG(points, lo, hi, color) {
  if (points.length < 2) return '<div class="spark"></div>';
  const W = 300, H = 38, t1 = points.at(-1).ts, t0 = t1 - WINDOW;
  const pts = points.map((p) => [(p.ts - t0) / WINDOW * W, H - 3 - (Math.min(Math.max(p.v ?? lo, lo), hi) - lo) / (hi - lo) * (H - 6)]);
  const line = pts.map((p, i) => `${i ? 'L' : 'M'}${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join('');
  const area = `${line}L${pts.at(-1)[0].toFixed(1)} ${H}L${pts[0][0].toFixed(1)} ${H}Z`;
  return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true"><path d="${area}" fill="${color}" opacity=".13"/><path d="${line}" fill="none" stroke="${color}" stroke-width="1.75" vector-effect="non-scaling-stroke" stroke-linejoin="round"/></svg>`;
}

function level(v, warn, crit) { return v == null ? 'off' : crit != null && v >= crit ? 'crit' : v >= warn ? 'warn' : null; }

function renderTiles(root, d) {
  const T = S.thresholds, hist = (k) => S.live.filter((s) => s[k] != null).map((s) => ({ ts: s.ts, v: s[k] }));
  const tiles = [
    { k: 'cpu', lab: 'CPU', val: n0.format(d.cpu), unit: '%', sub: `${d.cores.length} core${d.freq ? ', ' + n0.format(d.freq) + ' MHz' : ''}`,
      lv: level(d.cpu, T.cpu_high), lvt: 'Alta', spark: [0, 100, C.s1] },
    { k: 'mem', lab: 'Memoria', val: n0.format(d.mem), unit: '%', sub: `${bytes(d.mem_used)} di ${bytes(d.mem_total)}`,
      lv: level(d.mem, T.mem_high), lvt: 'Alta', spark: [0, 100, C.s3] },
    { k: 'temp', lab: 'Temperatura', val: d.temp == null ? 'n/d' : n1.format(d.temp), unit: d.temp == null ? '' : '°C',
      sub: d.temp == null ? 'Sensore non disponibile' : `Avviso da ${T.temp_warn} °C`, lv: d.temp == null ? null : level(d.temp, T.temp_warn, T.temp_crit),
      lvt: d.temp >= T.temp_crit ? 'Critica' : 'Alta', spark: [30, 90, C.s2] },
    { k: 'disk', lab: 'Disco', val: n0.format(d.disk), unit: '%', sub: d.swap_total ? `Swap ${n0.format(d.swap)}%` : 'Swap non attivo',
      lv: level(d.disk, T.disk_high), lvt: 'Quasi pieno' },
  ];
  if (!root.children.length) root.innerHTML = tiles.map((t) => `<div class="panel tile" data-k="${t.k}"></div>`).join('');
  for (const t of tiles) {
    const bad = t.lv && t.lv !== 'off';
    $(`[data-k=${t.k}]`, root).innerHTML = `
      <div class="lab"><span>${t.lab}</span>${bad ? status(t.lv, t.lvt) : ''}</div>
      <div class="val">${t.val}<small>${t.unit}</small></div>
      <div class="sub">${esc(t.sub)}</div>
      ${t.spark ? sparkSVG(hist(t.k), t.spark[0], t.spark[1], t.spark[2]) : `<div class="bar ${d.disk >= T.disk_high ? 'crit' : d.disk >= T.disk_high - 10 ? 'hot' : ''}" style="margin-top:20px"><span style="width:${d.disk}%"></span></div>`}`;
  }
}

function renderCores(root, d) {
  if (root.children.length !== d.cores.length) {
    root.innerHTML = d.cores.map((_, i) => `<div class="core"><div class="track"><div class="fill"></div></div><div class="pct"></div><div class="idx">Core ${i}</div></div>`).join('');
  }
  d.cores.forEach((v, i) => {
    const c = root.children[i];
    $('.fill', c).style.height = Math.max(v, 1.5) + '%';
    $('.pct', c).textContent = n0.format(v) + '%';
  });
}

function renderQuick(d) {
  $('#quick').innerHTML = `
    <dt>Carico medio</dt><dd>${n2.format(d.load1)}, ${n2.format(d.load5)}, ${n2.format(d.load15)}</dd>
    <dt>Rete in ingresso</dt><dd>${rate(d.net_rx)}</dd>
    <dt>Rete in uscita</dt><dd>${rate(d.net_tx)}</dd>
    <dt>Lettura disco</dt><dd>${rate(d.disk_r)}</dd>
    <dt>Scrittura disco</dt><dd>${rate(d.disk_w)}</dd>
    <dt>Swap</dt><dd>${d.swap_total ? `${bytes(d.swap_used)} di ${bytes(d.swap_total)}` : 'Non attivo'}</dd>
    <dt>Acceso da</dt><dd>${dur(d.uptime)}</dd>`;
  $('#uptime').textContent = `Acceso da ${dur(d.uptime)}`;
}

let liveCpu, liveNet;
function initLiveCharts() {
  const xFmt = (v) => hhmm(v, true), tipTitle = (v) => hhmm(v, true);
  liveCpu = makeChart($('#c-live-cpu'), { series: [{ label: 'CPU', color: C.s1, fill: true }], yMax: 100, yFmt: (v, t) => `${t ? n1.format(v) : n0.format(v)}%`, xFmt, tipTitle });
  const net = [{ label: 'In ingresso', color: C.s1 }, { label: 'In uscita', color: C.s2 }];
  liveNet = makeChart($('#c-live-net'), { series: net, yFmt: (v) => rate(v), xFmt, tipTitle });
  legend($('#lg-live-net'), net);
}

function updateLiveCharts() {
  const pts = (k) => S.live.map((s) => ({ x: s.ts, y: s[k] }));
  liveCpu.data.datasets[0].data = pts('cpu');
  liveNet.data.datasets[0].data = pts('net_rx');
  liveNet.data.datasets[1].data = pts('net_tx');
  const t1 = S.live.at(-1)?.ts;
  for (const ch of [liveCpu, liveNet]) { if (t1) { ch.options.scales.x.min = t1 - WINDOW; ch.options.scales.x.max = t1; } ch.update('none'); }
}

// ---- riepiloghi di container, processi e controlli (panoramica e modalità schermo)
const ctrCounts = () => { const l = CT.data; return { total: l.length, run: l.filter((c) => c.status === 'running').length }; };

function renderCtrSummary(root, max) {
  const l = CT.data;
  if (!CT.loaded) { root.innerHTML = '<div class="muted">Caricamento…</div>'; return; }
  if (CT.error) { root.innerHTML = `<div class="muted">Docker non disponibile</div>`; return; }
  if (!l.length) { root.innerHTML = '<div class="muted">Nessun container.</div>'; return; }
  const { total, run } = ctrCounts();
  const stopped = l.filter((c) => c.status !== 'running');
  const head = `<div class="row-item"><span>${run} di ${total} in esecuzione</span>${stopped.length ? status('warn', `${stopped.length} fermi`) : status('good', 'Tutti attivi')}</div>`;
  const rows = stopped.slice(0, max).map((c) => `<div class="row-item"><span class="nm">${esc(c.name)}</span>
    ${c.is_self ? '' : `<button class="btn sm" data-ov-start="${esc(c.name)}" ${CT.busy.has(c.name) ? 'disabled' : ''}>Avvia</button>`}</div>`).join('');
  root.innerHTML = head + rows + (stopped.length > max ? `<div class="muted">e altri ${stopped.length - max}…</div>` : '');
}

function renderTopProcs(root, n) {
  root.innerHTML = S.top.slice(0, n).map((p) => `<div class="row-item"><span class="nm">${esc(p.name)} <span class="sub">${p.pid}</span></span><span>${n1.format(p.cpu)}% <span class="sub">${bytes(p.rss, 0)}</span></span></div>`).join('') || '<div class="muted">Caricamento…</div>';
}

// fino a quando dura la manutenzione: l'ora, con il giorno se non è oggi
function untilText(ts) {
  return new Date(ts * 1000).toDateString() === new Date().toDateString() ? hhmm(ts) : fmtTime(ts);
}
function chkStatus(c) {
  if (!c.enabled) return status('off', 'In pausa');
  if (c.paused) return status('off', 'In manutenzione');
  if (c.ok === null || c.ok === undefined) return status('off', 'In attesa');
  if (!c.ok) return c.down ? status('crit', 'Non raggiungibile') : status('warn', 'Nessuna risposta');
  return c.slow ? status('warn', 'Lento') : status('good', 'Raggiungibile');
}
// un problema da guardare: giù, senza risposta o lento (non se è in pausa o in manutenzione)
const chkActive = (c) => c.enabled && !c.paused;
const chkDown = (c) => chkActive(c) && c.ok === false;
const chkProblem = (c) => chkActive(c) && (c.ok === false || c.slow);
const chkRank = (c) => (!chkActive(c) ? 5 : c.ok === false ? (c.down ? 0 : 1) : c.slow ? 2 : c.ok == null ? 3 : 4);
function renderMonSummary(root, max) {
  const l = CHK.data;
  if (!CHK.loaded) { root.innerHTML = '<div class="muted">Caricamento…</div>'; return; }
  if (!l.length) { root.innerHTML = '<div class="muted">Nessun controllo. <a class="link" href="#monitor" style="text-decoration:underline">Aggiungine uno</a>.</div>'; return; }
  root.innerHTML = [...l].sort((a, b) => chkRank(a) - chkRank(b)).slice(0, max).map((c) => `<div class="row-item"><span class="nm">${esc(c.name)}</span><span>${chkStatus(c)}${c.ok && chkActive(c) && c.ms != null ? ` <span class="sub">${n0.format(c.ms)} ms</span>` : ''}</span></div>`).join('')
    + (l.length > max ? `<div class="muted">e altri ${l.length - max}…</div>` : '');
}

function renderLive(d) {
  if (S.tab === 'panoramica') {
    renderTiles($('#tiles'), d); renderCores($('#cores'), d); renderQuick(d); updateLiveCharts();
    $('#cpu-sub').textContent = d.freq ? `${n0.format(d.freq)} MHz` : '';
    renderCtrSummary($('#ov-ctr'), 4); renderTopProcs($('#ov-top'), 5); renderMonSummary($('#ov-mon'), 5);
  } else if (S.tab === 'schermo') {
    renderTiles($('#k-tiles'), d); renderCores($('#k-cores'), d);
    $('#k-net').innerHTML = `<div><b>${rate(d.net_rx)}</b><span>In ingresso</span></div><div><b>${rate(d.net_tx)}</b><span>In uscita</span></div>
      <div><b>${rate(d.disk_r)}</b><span>Lettura disco</span></div><div><b>${rate(d.disk_w)}</b><span>Scrittura disco</span></div>`;
    renderCtrSummary($('#k-ctr'), 5); renderTopProcs($('#k-top'), 5); renderMonSummary($('#k-mon'), 6);
  }
  if (S.tab !== 'panoramica') $('#uptime').textContent = `Acceso da ${dur(d.uptime)}`;
}

function trimLive() {
  const t1 = S.live.at(-1).ts;
  while (S.live.length > MAX_LIVE || (S.live.length > 1 && S.live[0].ts < t1 - WINDOW)) S.live.shift();
}

// all'avvio riempie il buffer con gli ultimi minuti già salvati, così i grafici non partono vuoti
async function seedLive() {
  try {
    const h = (await api('/api/history?range=15m')).series;
    S.live = h.t.map((t, i) => ({ ts: t, cpu: h.cpu[i], mem: h.mem[i], temp: h.temp[i], net_rx: h.net_rx[i], net_tx: h.net_tx[i] }));
    if (S.live.length) trimLive();
  } catch { /* la dashboard parte comunque */ }
}

async function pollLive() {
  try {
    const d = await api('/api/live');
    S.failures = 0; S.last = d;
    if (!S.live.length || S.live.at(-1).ts !== d.ts) { S.live.push(d); trimLive(); }
    renderLive(d);
  } catch (e) { S.failures++; }
  renderBanner();
}

async function loadTop() {
  const d = await api('/api/processes?sort=cpu&limit=6');
  S.top = d.processes;
  if (S.last) renderLive(S.last);
}

// ------------------------------------------------------------------ modalità schermo
let clockTimer = null, wake = null;
function kioskTick() {
  const n = new Date();
  $('#k-time').textContent = n.toLocaleTimeString('it-IT', { hour: '2-digit', minute: '2-digit' });
  $('#k-date').textContent = n.toLocaleDateString('it-IT', { weekday: 'long', day: 'numeric', month: 'long' });
}
async function requestWake() {
  try { if ('wakeLock' in navigator && !wake) { wake = await navigator.wakeLock.request('screen'); wake.addEventListener('release', () => { wake = null; }); } } catch { /* non supportato */ }
}
function kioskStart() {
  kioskTick(); clockTimer = setInterval(kioskTick, 1000); requestWake();
  $('#k-host').textContent = S.info ? `${S.info.hostname}` : '';
  $('#k-full').hidden = !document.documentElement.requestFullscreen;
}
function kioskStop() {
  clearInterval(clockTimer); clockTimer = null;
  try { wake?.release(); } catch { /* ignora */ }
  wake = null;
  if (document.fullscreenElement) document.exitFullscreen?.().catch(() => {});
}
function toggleFullscreen() {
  if (document.fullscreenElement) document.exitFullscreen(); else document.documentElement.requestFullscreen?.().catch(() => {});
}

// ------------------------------------------------------------------ storico
const HIST = [
  { id: 'cpu', title: 'CPU', series: [{ k: 'cpu', label: 'Utilizzo medio', color: C.s1, fill: true }], yMax: 100, fmt: 'pct' },
  { id: 'mem', title: 'Memoria', series: [{ k: 'mem', label: 'RAM', color: C.s3 }, { k: 'swap', label: 'Swap', color: C.s4 }], yMax: 100, fmt: 'pct' },
  { id: 'temp', title: 'Temperatura', series: [{ k: 'temp', label: 'CPU', color: C.s2 }], yMin: 30, fmt: 'temp' },
  { id: 'fan', title: 'Ventola', series: [{ k: 'fan_rpm', label: 'Velocità', color: C.s1, fill: true }], fmt: 'rpm' },
  { id: 'net', title: 'Rete', series: [{ k: 'net_rx', label: 'In ingresso', color: C.s1 }, { k: 'net_tx', label: 'In uscita', color: C.s2 }], fmt: 'rate' },
  { id: 'dio', title: 'Disco, lettura e scrittura', series: [{ k: 'disk_r', label: 'Lettura', color: C.s1 }, { k: 'disk_w', label: 'Scrittura', color: C.s2 }], fmt: 'rate' },
  { id: 'load', title: 'Carico medio (1 minuto)', series: [{ k: 'load1', label: 'Carico', color: C.s7 }], fmt: 'num' },
  { id: 'freq', title: 'Frequenza CPU', series: [{ k: 'freq', label: 'Frequenza', color: C.s3 }], fmt: 'mhz' },
  { id: 'disk', title: 'Spazio disco usato', series: [{ k: 'disk', label: 'Disco', color: C.s4 }], yMax: 100, fmt: 'pct' },
];
const FMT = {
  pct: (v, t) => `${t ? n1.format(v) : n0.format(v)}%`, temp: (v) => `${n1.format(v)} °C`,
  rate: (v) => rate(v), num: (v) => n2.format(v), mhz: (v) => `${n0.format(v)} MHz`, rpm: (v) => `${n0.format(v)} giri/min`,
};
const HCH = {}; let histRange = '1h', histData = null;
const RANGE_S = { '1h': 3600, '6h': 21600, '24h': 86400, '7d': 604800, '30d': 2592000 };

function initHistory() {
  if (Object.keys(HCH).length) return;
  $('#hist-grid').innerHTML = HIST.map((h) => `
    <div class="panel" id="hp-${h.id}"><div class="panel-head"><h2>${h.title}</h2><div class="legend" id="lg-${h.id}"></div></div>
    <div class="muted" id="sum-${h.id}" style="font-size:12.5px;margin:-6px 0 8px;min-height:19px"></div>
    <div class="chart-box tall"><canvas id="h-${h.id}" role="img" aria-label="${h.title}"></canvas></div></div>`).join('');
  for (const h of HIST) {
    HCH[h.id] = makeChart($('#h-' + h.id), { series: h.series, yMax: h.yMax, yMin: h.yMin, yFmt: FMT[h.fmt], xFmt: (v) => xFmtRange(v), tipTitle: (v) => fmtTime(v, true) });
    if (h.series.length > 1) legend($('#lg-' + h.id), h.series);
  }
}
const xFmtRange = (v) => (histRange === '1h' || histRange === '6h' || histRange === '24h' ? hhmm(v) : fmtTime(v).replace(',', ''));

function withGaps(t, y, bucket) {
  const out = [];
  for (let i = 0; i < t.length; i++) {
    if (i && t[i] - t[i - 1] > bucket * 2.5) out.push({ x: t[i - 1] + bucket, y: null });
    out.push({ x: t[i], y: y[i] });
  }
  return out;
}

function summarize(vals, f) {
  const v = vals.filter((x) => x != null);
  if (!v.length) return 'Nessun dato in questo intervallo';
  const avg = v.reduce((a, b) => a + b, 0) / v.length;
  return `Media ${f(avg)}, minimo ${f(Math.min(...v))}, massimo ${f(Math.max(...v))}`;
}

async function loadHistory() {
  initHistory();
  const [d, ep, ctr] = await Promise.all([api('/api/history?range=' + histRange), api('/api/episodes?range=' + histRange).catch(() => null),
    api('/api/history/containers?range=' + histRange).catch(() => null)]);
  histData = d;
  if (ep) { EP.data = ep.episodes; EP.settings = ep.settings; }
  const s = d.series, now = Date.now() / 1000;
  const band = (kind) => EP.data.filter((e) => e.kind === kind).map((e) => ({ from: e.start, to: e.end ?? now }));
  HCH.cpu.$bands = band('cpu'); HCH.mem.$bands = band('mem');
  for (const h of HIST) {
    const ch = HCH[h.id];
    h.series.forEach((sr, i) => { ch.data.datasets[i].data = withGaps(s.t, s[sr.k] || [], d.bucket); });
    ch.options.scales.x.min = now - RANGE_S[histRange]; ch.options.scales.x.max = now;
    ch.update('none');
    const vals = s[h.series[0].k] || [];
    $('#sum-' + h.id).textContent = vals.some((v) => v != null) ? summarize(vals, FMT[h.fmt]) : 'Nessun dato in questo intervallo';
  }
  // niente ventola su questo Raspberry (né ora né nell'intervallo): il grafico non serve
  const noFan = !(s.fan_rpm || []).some((v) => v != null);
  $('#hp-fan').hidden = noFan && !!S.info && !S.info.pi?.fan;
  renderEpisodes();
  $('#ctr-hist').hidden = !ctr;
  if (ctr) renderCtrHistory(ctr);
}

// ---- CPU e memoria per container: i più attivi dell'intervallo
const CPAL = [C.s1, C.s2, C.s3, C.s4, C.s7, '#4fb3c8', '#d0609b'];
const CCH = {};
function renderCtrHistory(d) {
  const opts = { series: [], xFmt: (v) => xFmtRange(v), tipTitle: (v) => fmtTime(v, true) };
  if (!CCH.cpu) {
    CCH.cpu = makeChart($('#h-ccpu'), { ...opts, yFmt: (v, t) => `${t ? n1.format(v) : n0.format(v)}%` });
    CCH.mem = makeChart($('#h-cmem'), { ...opts, yFmt: (v) => bytes(v, v < 1024 ** 3 ? 0 : 1) });
  }
  const now = Date.now() / 1000, names = Object.keys(d.series);
  const avg = (a) => { const v = a.filter((x) => x != null); return v.length ? v.reduce((x, y) => x + y, 0) / v.length : 0; };
  for (const [key, ch, id, fmt] of [['cpu', CCH.cpu, 'ccpu', (v) => `${n0.format(v)}% di un core`], ['mem', CCH.mem, 'cmem', (v) => bytes(v, 0)]]) {
    const top = names.map((n) => [n, avg(d.series[n][key])]).sort((a, b) => b[1] - a[1]).slice(0, CPAL.length);
    const series = top.map(([n], i) => ({ label: n, color: CPAL[i] }));
    ch.data.datasets = series.map((sr) => ({ ...dataset(sr), data: withGaps(d.t, d.series[sr.label][key], d.bucket) }));
    ch.options.scales.x.min = now - RANGE_S[histRange]; ch.options.scales.x.max = now;
    ch.update('none');
    legend($('#lg-' + id), series);
    $('#sum-' + id).textContent = top.length
      ? `In media: ${top.slice(0, 3).map(([n, v]) => `${n} ${fmt(v)}`).join(', ')}${names.length > top.length ? ` (i ${top.length} più attivi su ${names.length})` : ''}`
      : 'Nessun dato in questo intervallo: lo storico dei container si raccoglie ogni minuto da quando la dashboard è aggiornata.';
  }
}

// ---- episodi di carico (CPU o memoria alte a lungo) con i processi responsabili
const EP = { data: [], settings: null, all: false, open: new Set() };    // open: episodi aperti, restano aperti agli aggiornamenti
const EP_KIND = { cpu: 'CPU', mem: 'Memoria' };

function epProc(e, p) {
  const amount = e.kind === 'cpu' ? `${n1.format(p.cores)} core <span class="muted">(${n0.format(p.cpu)}% del totale)</span>` : `fino a ${bytes(p.rss)}`;
  const where = p.container ? `container ${p.container}` : p.unit ? `servizio ${p.unit}` : p.user ? `utente ${p.user}` : '';
  return `<li><div class="ep-p"><span><b>${esc(p.name)}</b> <span class="muted">PID ${p.pid}${where ? ', ' + esc(where) : ''}</span></span><span class="ep-amt">${amount}</span></div>
    ${p.cmd ? `<div class="ep-cmd" title="${esc(p.cmd)}">${esc(p.cmd)}</div>` : ''}</li>`;
}

function epRow(e) {
  const now = Date.now() / 1000, live = e.end == null, end = live ? now : e.end;
  const sameDay = new Date(e.start * 1000).toDateString() === new Date(end * 1000).toDateString();
  const until = live ? 'adesso' : sameDay ? hhmm(end) : fmtTime(end);
  const st = live ? status('warn', 'In corso') : e.interrupted ? status('off', 'Interrotto da un riavvio') : '';
  const who = e.procs[0] ? `${esc(e.procs[0].name)}${e.procs[0].container ? ` <span class="muted">(${esc(e.procs[0].container)})</span>` : ''}` : '<span class="muted">processo non rilevato</span>';
  return `<details class="ep" data-ep="${e.id}" ${EP.open.has(e.id) ? 'open' : ''}><summary>
      <span class="ep-kind ${e.kind}">${EP_KIND[e.kind] || esc(e.kind)}</span>
      <span class="ep-main"><span class="ep-when">${fmtTime(e.start)} → ${until}, <b>${dur(end - e.start)}</b></span>
        <span class="ep-who">Soprattutto ${who}</span></span>
      <span class="ep-val"><b>${e.avg == null ? '-' : n0.format(e.avg) + '%'}</b> <span class="muted">media, picco ${e.peak == null ? '-' : n0.format(e.peak) + '%'}</span>${st ? `<br>${st}` : ''}</span>
    </summary>
    <ul class="ep-procs">${e.procs.map((p) => epProc(e, p)).join('') || '<li class="muted">Nessun processo rilevato: la lettura dei processi non era disponibile.</li>'}</ul>
  </details>`;
}

function renderEpisodes() {
  const s = EP.settings, l = EP.data;
  const rule = !s ? '' : (s.ep_cpu === s.ep_mem ? `CPU o memoria oltre ${s.ep_cpu}%` : `CPU oltre ${s.ep_cpu}% o memoria oltre ${s.ep_mem}%`)
    + ` per almeno ${s.ep_minutes} ${s.ep_minutes === 1 ? 'minuto' : 'minuti'}`;
  $('#ep-sub').textContent = l.length ? `${l.length} in questo intervallo` : '';
  if (s && !s.episodes) { $('#ep-list').innerHTML = '<p class="muted" style="margin:0">La registrazione degli episodi è spenta: la riattivi in <a class="link" href="#sistema">Sistema</a>.</p>'; return; }
  if (!l.length) {
    $('#ep-list').innerHTML = `<p class="muted" style="margin:0">Nessun episodio in questo intervallo. Viene registrato quando ${rule ? esc(rule) : 'CPU o memoria restano alte a lungo'}, con i processi che lo causavano. Soglie in <a class="link" href="#sistema">Sistema</a>.</p>`;
    return;
  }
  const shown = EP.all ? l : l.slice(0, 5);
  $('#ep-list').innerHTML = `<p class="muted small ep-note">${esc(rule)}. Le fasce arancioni nei grafici di CPU e memoria li segnano nel tempo. Tocca un episodio per i processi.</p>
    <div class="ep-list">${shown.map(epRow).join('')}</div>
    ${l.length > 5 ? `<button type="button" class="linkbtn" id="ep-more">${EP.all ? 'Mostra solo i più recenti' : `Mostra tutti (${l.length})`}</button>` : ''}`;
}

function downloadCsv() {
  if (!histData) return;
  const s = histData.series, cols = Object.keys(s);
  const rows = [cols.join(',')];
  s.t.forEach((t, i) => rows.push(cols.map((c) => (c === 't' ? new Date(t * 1000).toISOString() : s[c][i] ?? '')).join(',')));
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([rows.join('\n')], { type: 'text/csv' }));
  a.download = `raspberry-${histRange}.csv`; a.click(); URL.revokeObjectURL(a.href);
}

// ------------------------------------------------------------------ processi
const P = { sort: 'cpu', q: '', group: store.get('pgroup', false), rows: [] };

function renderProcesses() {
  let rows = P.rows;
  if (P.group) {
    const g = new Map();
    for (const p of rows) {
      const e = g.get(p.name) || { name: p.name, count: 0, cpu: 0, rss: 0, mem: 0, pid: p.pid };
      e.count++; e.cpu += p.cpu; e.rss += p.rss; e.mem += p.mem; g.set(p.name, e);
    }
    const key = { cpu: 'cpu', mem: 'rss', pid: 'count', name: 'name' }[P.sort];
    const list = [...g.values()].sort((a, b) => (key === 'name' ? a.name.localeCompare(b.name) : b[key] - a[key]));
    $('#p-count').textContent = `${list.length} gruppi, ${rows.length} processi`;
    $('#p-body').innerHTML = list.map((e) => `<tr class="click" tabindex="0" data-group="${esc(e.name)}">
      <td class="num hide-sm">${e.count}×</td><td class="name">${esc(e.name)}${e.count > 1 ? ` <span class="muted">(${e.count})</span>` : ''}</td><td class="hide-sm"></td>
      <td class="num">${n1.format(e.cpu)}</td><td class="num">${bytes(e.rss)} <span class="muted">(${n1.format(e.mem)}%)</span></td><td class="hide-sm"></td><td class="hide-md"></td></tr>`).join('')
      || '<tr><td colspan="7" class="empty">Nessun processo corrisponde alla ricerca.</td></tr>';
    return;
  }
  $('#p-count').textContent = `${rows.length} processi`;
  $('#p-body').innerHTML = rows.length ? rows.map((p) => `
    <tr class="click" tabindex="0" data-pid="${p.pid}"><td class="num hide-sm">${p.pid}</td><td class="name">${esc(p.name)}</td><td class="hide-sm">${esc(p.user)}</td>
    <td class="num">${n1.format(p.cpu)}</td><td class="num">${bytes(p.rss)} <span class="muted">(${n1.format(p.mem)}%)</span></td>
    <td class="hide-sm">${esc(p.status)}</td><td class="cmd hide-md" title="${esc(p.cmd)}">${esc(p.cmd)}</td></tr>`).join('')
    : '<tr><td colspan="7" class="empty">Nessun processo corrisponde alla ricerca.</td></tr>';
}

async function loadProcesses() {
  const d = await api(`/api/processes?sort=${P.group && P.sort === 'pid' ? 'cpu' : P.sort}&limit=${P.group ? 300 : 100}&q=${encodeURIComponent(P.q)}`);
  P.rows = d.processes; renderProcesses();
}

async function openProc(pid) {
  const dlg = $('#dlg-proc');
  $('#pd-title').textContent = 'Processo ' + pid; $('#pd-body').innerHTML = '<dt>Caricamento</dt><dd>…</dd>'; $('#pd-actions').innerHTML = '';
  dlg.showModal();
  try {
    const p = await api('/api/processes/' + pid);
    $('#pd-title').textContent = `${p.name || 'Processo'} (${p.pid})`;
    const row = (k, v) => (v == null || v === '' ? '' : `<dt>${k}</dt><dd>${v}</dd>`);
    $('#pd-body').innerHTML = row('Comando', p.cmdline ? `<div class="cmdbox">${esc(p.cmdline)}</div>` : '') + row('Eseguibile', esc(p.exe)) + row('Utente', esc(p.user)) + row('Stato', esc(p.status))
      + row('Avviato', p.started ? `${fmtTime(p.started)} (${ago(p.started)})` : '') + row('Memoria', p.rss != null ? `${bytes(p.rss)} reale, ${bytes(p.vms)} virtuale` : '')
      + row('Thread', p.threads) + row('File aperti', p.fds) + row('Priorità (nice)', p.nice) + row('Cartella', esc(p.cwd))
      + row('Processo padre', p.parent ? `${esc(p.parent.name)} (${p.parent.pid})` : '') + row('Processi figli', p.children || '')
      + row('Porte in ascolto', p.listening.length ? esc(p.listening.join(', ')) : '');
    const stopped = p.status === 'stopped';
    $('#pd-actions').innerHTML = p.protected ? '<span class="muted">Questo processo è protetto e non si può fermare dalla dashboard.</span>'
      : `<button class="btn" data-sig="TERM">Termina</button><button class="btn danger" data-sig="KILL">Forza arresto</button>
         ${stopped ? '<button class="btn" data-sig="CONT">Riprendi</button>' : '<button class="btn" data-sig="STOP">Metti in pausa</button>'}`;
    $('#pd-actions').dataset.pid = p.pid; $('#pd-actions').dataset.name = p.name || '';
  } catch (e) { $('#pd-body').innerHTML = `<dt>Errore</dt><dd>${esc(e.message)}</dd>`; }
}

async function procSignal(pid, name, sig) {
  if (sig === 'TERM' || sig === 'KILL') {
    const ok = await confirmDialog({
      title: sig === 'KILL' ? `Forzare l'arresto di ${name}?` : `Terminare ${name}?`,
      text: sig === 'KILL' ? `Il processo ${pid} verrà chiuso subito, senza salvare nulla.` : `Il processo ${pid} riceverà una richiesta di chiusura ordinata.`,
      danger: true, okLabel: sig === 'KILL' ? 'Forza arresto' : 'Termina',
    });
    if (!ok) return;
  }
  try {
    await api(`/api/processes/${pid}/signal`, { method: 'POST', body: { signal: sig } });
    toast(`${name} (${pid}): ${{ TERM: 'richiesta di chiusura inviata', KILL: 'arrestato', STOP: 'messo in pausa', CONT: 'ripreso' }[sig]}`);
    $('#dlg-proc').close(); loadProcesses();
  } catch (e) { toast(e.message, true); }
}

// ------------------------------------------------------------------ container
const CT = { busy: new Set(), data: [], filter: store.get('cfilter', 'all'), q: '', loaded: false, error: null };
const isStopped = (c) => c.status !== 'running';

function ctrStatus(c) {
  if (c.status === 'running') return c.health === 'unhealthy' ? status('crit', 'Non sano') : c.health === 'starting' ? status('warn', 'In avvio') : status('good', 'In esecuzione');
  if (c.status === 'restarting') return status('warn', 'In riavvio');
  if (c.status === 'paused') return status('warn', 'In pausa');
  if (c.status === 'exited' && (c.exit_code || c.oom_killed)) return status('crit', c.oom_killed ? 'Fermato (memoria esaurita)' : `Fermato (codice ${c.exit_code})`);
  return status('off', c.status === 'created' ? 'Creato' : 'Fermo');
}

// "8080→80/tcp": la porta dell'host diventa un collegamento se è probabilmente una pagina web
function ctrPortHTML(p) {
  const m = /^(\d+)→(\d+)\/(\w+)$/.exec(p);
  if (!m || m[3] !== 'tcp' || NON_HTTP.has(+m[1])) return esc(p);
  return `<a class="link" href="${esc(webUrl(location.hostname, +m[1]))}" target="_blank" rel="noopener noreferrer" title="Apri in una nuova scheda">${m[1]}</a>→${m[2]}/${m[3]}`;
}

function ctrCard(c) {
  const run = c.status === 'running', busy = CT.busy.has(c.name), n = esc(c.name);
  const bad = !run && (c.exit_code || c.oom_killed);
  const started = parseISO(c.started_at), finished = parseISO(c.finished_at);
  const meta = [];
  meta.push(run ? (started ? `In esecuzione da ${dur(Date.now() / 1000 - started)}` : 'In esecuzione') : (finished ? `Fermo da ${dur(Date.now() / 1000 - finished)}` : 'Mai avviato'));
  if (c.ports.length) meta.push(`Porte: ${c.ports.map(ctrPortHTML).join(', ')}`);
  meta.push(`Riavvio Docker: ${esc(c.restart_policy)}`);
  const memPct = c.mem_limit && c.mem_used != null ? Math.min(100, c.mem_used / c.mem_limit * 100) : 0;
  const res = run ? `<div class="ctr-res">
      <div><div class="k"><span>CPU</span><b>${c.cpu == null ? '-' : n1.format(c.cpu) + '%'}</b></div><div class="bar"><span style="width:${Math.min(100, c.cpu || 0)}%;background:var(--s1)"></span></div></div>
      <div><div class="k"><span>Memoria</span><b>${c.mem_used == null ? '-' : bytes(c.mem_used, 0)}</b></div><div class="bar"><span style="width:${memPct}%"></span></div></div></div>` : '';
  const acts = c.is_self ? '<span class="muted">Questa dashboard</span><span class="grow"></span>'
    : (run ? `<button class="btn sm" data-ca="restart" data-n="${n}" ${busy ? 'disabled' : ''}>Riavvia</button><button class="btn sm danger" data-ca="stop" data-n="${n}" ${busy ? 'disabled' : ''}>Ferma</button>`
      : `<button class="btn sm primary" data-ca="start" data-n="${n}" ${busy ? 'disabled' : ''}>${busy ? 'Avvio…' : 'Avvia'}</button><button class="btn sm danger" data-ca="remove" data-n="${n}" ${busy ? 'disabled' : ''} title="Elimina il container da Docker (volumi e immagine restano)">Rimuovi</button>`);
  return `<article class="panel ctr ${run ? '' : 'stopped'} ${bad ? 'down-bad' : ''}">
    <div class="ctr-top"><div><div class="ctr-name">${n}</div><div class="ctr-img">${esc(c.image)}</div></div>${ctrStatus(c)}</div>
    ${UPD.images.get(c.name)?.update ? '<div><span class="tag warn" title="Nel registro c\'è una versione più nuova di questa immagine">Immagine nuova disponibile</span></div>' : ''}
    <div class="ctr-meta">${meta.map((m) => `<span>${m}</span>`).join('')}</div>${res}
    <div class="ctr-act">${acts}<button class="btn sm" data-ca="logs" data-n="${n}">Log</button><button class="btn sm" data-ca="details" data-n="${n}">Dettagli</button></div>
    ${c.is_self ? '' : `<label class="ctr-auto switch"><span>Riavvia da solo se si ferma</span><input type="checkbox" data-ar="${n}" ${c.autorestart ? 'checked' : ''}><span class="track"></span></label>`}
  </article>`;
}

function renderContainers() {
  const all = CT.data, run = all.filter((c) => !isStopped(c)).length, stopped = all.length - run;
  $('#n-all').textContent = all.length; $('#n-run').textContent = run; $('#n-stop').textContent = stopped;
  $$('#ctr-filter button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.f === CT.filter)));
  const q = CT.q.toLowerCase();
  let list = all.filter((c) => (CT.filter === 'all' || (CT.filter === 'running') === !isStopped(c)) && (!q || `${c.name} ${c.image} ${c.project || ''}`.toLowerCase().includes(q)));
  const startable = all.filter((c) => isStopped(c) && !c.is_self);
  $('#c-startall').hidden = !startable.length; $('#c-startall').textContent = `Avvia tutti i fermi (${startable.length})`;
  const badge = all.length ? `${run}/${all.length}` : '';
  for (const el of [$('#nav-ctr')]) { el.textContent = badge; el.classList.toggle('bad', stopped > 0); }
  $('#tb-ctr').hidden = !stopped;
  if (!list.length) {
    $('#c-list').innerHTML = `<div class="panel empty">${all.length ? 'Nessun container corrisponde ai filtri.' : 'Nessun container trovato su questo Docker.'}</div>`;
    return;
  }
  $('#upd-bar').innerHTML = updBar();
  const groups = new Map();
  for (const c of list) { const k = c.project || ''; if (!groups.has(k)) groups.set(k, []); groups.get(k).push(c); }
  const keys = [...groups.keys()].sort((a, b) => (a === '' ? 1 : b === '' ? -1 : a.localeCompare(b)));
  const showHeads = keys.length > 1 || keys[0] !== '';
  $('#c-list').innerHTML = keys.map((k) => {
    const items = groups.get(k), gs = items.filter((c) => isStopped(c) && !c.is_self).length, gr = items.filter((c) => !isStopped(c) && !c.is_self).length;
    const head = showHeads ? `<div class="group-head"><h2>${k ? esc(k) : 'Altri container'}</h2><span class="sub">${items.length} container${k ? ', progetto Compose' : ''}</span>${k ? updTag(k) : ''}
      <div class="gact">${k ? updButton(k) : ''}${k && gs ? `<button class="btn sm" data-ga="start" data-g="${esc(k)}">Avvia i fermi (${gs})</button><button class="btn sm danger" data-ga="remove" data-g="${esc(k)}">Rimuovi i fermi</button>` : ''}
      ${k && gr ? `<button class="btn sm" data-ga="restart" data-g="${esc(k)}">Riavvia tutti</button><button class="btn sm danger" data-ga="stop" data-g="${esc(k)}">Ferma tutti</button>` : ''}</div></div>` : '';
    return `<section class="ctr-group">${head}<div class="ctr-grid">${items.map(ctrCard).join('')}</div></section>`;
  }).join('');
}

async function loadContainers(withStats = true) {
  try {
    const d = await api('/api/containers' + (withStats ? '' : '?stats=0'));
    CT.data = d.containers; CT.error = null; CT.loaded = true;
    $('#ctr-msg').innerHTML = ''; $('#ctr-tools').hidden = false; $('#c-list').hidden = false;
    renderContainers();
  } catch (e) {
    CT.error = e.message; CT.loaded = true;
    $('#ctr-msg').innerHTML = `<div class="alert warn" role="alert">${status('warn', 'Docker non disponibile')}<span>${esc(e.message)}</span></div>`;
    $('#ctr-tools').hidden = true; $('#c-list').hidden = true; $('#nav-ctr').textContent = '';
  }
  if (S.last && (S.tab === 'panoramica' || S.tab === 'schermo')) renderLive(S.last);
}

async function ctrAction(name, act) {
  if (act === 'stop') {
    const ok = await confirmDialog({ title: `Fermare ${name}?`, text: 'Il container verrà arrestato. Potrai riavviarlo da questa pagina.', danger: true, okLabel: 'Ferma' });
    if (!ok) return;
  }
  if (act === 'remove') {
    const ok = await confirmDialog({ title: `Rimuovere ${name}?`, text: 'Il container viene eliminato da Docker (come docker rm) e sparisce da questa lista. I volumi con i dati e l\'immagine restano. Se fa parte di un progetto Compose, `docker compose up -d` lo ricrea.', danger: true, okLabel: 'Rimuovi' });
    if (!ok) return;
  }
  CT.busy.add(name); renderContainers();
  try {
    await api(`/api/containers/${encodeURIComponent(name)}/${act}`, { method: 'POST' });
    toast(`${name}: ${{ start: 'avviato', stop: 'fermato', restart: 'riavviato', remove: 'rimosso' }[act]}`);
  } catch (e) { toast(e.message, true); }
  CT.busy.delete(name); await loadContainers();
}

async function bulk(action, names, title) {
  names.forEach((n) => CT.busy.add(n)); renderContainers();
  try {
    const r = (await api('/api/containers-bulk', { method: 'POST', body: { action, names } })).results;
    const bad = r.filter((x) => !x.ok);
    toast(bad.length ? `${title}: ${r.length - bad.length} riusciti, ${bad.length} no (${bad[0].name}: ${bad[0].error})` : `${title}: ${r.length} container`, bad.length > 0);
  } catch (e) { toast(e.message, true); }
  names.forEach((n) => CT.busy.delete(n)); await loadContainers();
}

async function groupAction(project, act) {
  const items = CT.data.filter((c) => c.project === project && !c.is_self);
  const names = items.filter((c) => (act === 'start' || act === 'remove' ? isStopped(c) : !isStopped(c))).map((c) => c.name);
  if (!names.length) return;
  if (act === 'remove') {
    const ok = await confirmDialog({ title: `Rimuovere ${names.length} container fermi di «${project}»?`, text: `${names.join(', ')}. Volumi e immagini restano; \`docker compose up -d\` li ricrea.`, danger: true, okLabel: 'Rimuovi' });
    if (!ok) return;
  } else if (act !== 'start') {
    const ok = await confirmDialog({ title: `${act === 'stop' ? 'Fermare' : 'Riavviare'} ${names.length} container di «${project}»?`, text: names.join(', '), danger: act === 'stop', okLabel: act === 'stop' ? 'Ferma tutti' : 'Riavvia tutti' });
    if (!ok) return;
  }
  await bulk(act, names, { start: 'Avviati', stop: 'Fermati', restart: 'Riavviati', remove: 'Rimossi' }[act]);
}

async function startAllStopped() {
  const names = CT.data.filter((c) => isStopped(c) && !c.is_self).map((c) => c.name);
  if (!names.length) return;
  const ok = await confirmDialog({ title: `Avviare ${names.length} container?`, text: names.join(', '), okLabel: 'Avvia tutti' });
  if (ok) await bulk('start', names, 'Avviati');
}

async function setAutoRestart(name, enabled, input) {
  try {
    await api(`/api/containers/${encodeURIComponent(name)}/autorestart`, { method: 'PUT', body: { enabled } });
    const c = CT.data.find((x) => x.name === name); if (c) c.autorestart = enabled;
    toast(enabled ? `${name}: ripartirà da solo se si ferma (fino a 3 volte in 10 minuti)` : `${name}: riavvio automatico disattivato`);
  } catch (e) { toast(e.message, true); input.checked = !enabled; }
}

async function openCtrDetails(name) {
  $('#cd-title').textContent = name; $('#cd-body').innerHTML = '<dt>Caricamento</dt><dd>…</dd>'; $('#dlg-ctr').showModal();
  try {
    const d = await api(`/api/containers/${encodeURIComponent(name)}/details`);
    const row = (k, v) => (v == null || v === '' ? '' : `<dt>${k}</dt><dd>${v}</dd>`);
    const list = (a) => (a.length ? `<ul class="mono-list">${a.join('')}</ul>` : '');
    $('#cd-body').innerHTML = row('Immagine', esc(d.image)) + row('Identificativo', esc(d.id)) + row('Progetto Compose', esc(d.project))
      + row('Stato', esc(d.status) + (d.exit_code ? ` (codice ${d.exit_code})` : '') + (d.oom_killed ? ', memoria esaurita' : ''))
      + row('Creato', parseISO(d.created) ? fmtTime(parseISO(d.created)) : '') + row('Ultimo avvio', parseISO(d.started_at) ? fmtTime(parseISO(d.started_at)) : '')
      + row('Ultimo arresto', parseISO(d.finished_at) ? fmtTime(parseISO(d.finished_at)) : '') + row('Riavvii di Docker', d.restart_count)
      + row('Politica di riavvio', esc(d.restart_policy)) + row('Comando', d.command ? `<div class="cmdbox">${esc(d.command)}</div>` : '') + row('Utente', esc(d.user)) + row('Cartella di lavoro', esc(d.workdir))
      + row('Limite di memoria', d.memory_limit ? bytes(d.memory_limit, 0) : '') + row('Errore', esc(d.error))
      + row('Reti', list(d.networks.map((n) => `<li>${esc(n.name)}${n.ip ? ` — ${esc(n.ip)}` : ''}</li>`)))
      + row('Cartelle collegate', list(d.mounts.map((m) => `<li>${esc(m.source)} → ${esc(m.target)} ${m.rw ? '' : '(sola lettura)'}</li>`)))
      + row('Variabili d\'ambiente', d.env_names.length ? `${d.env_names.map(esc).join(', ')}<div class="muted" style="font-size:12px">Solo i nomi: i valori non vengono mostrati.</div>` : '');
  } catch (e) { $('#cd-body').innerHTML = `<dt>Errore</dt><dd>${esc(e.message)}</dd>`; }
}

let logName = '', logTimer = null;
async function loadLogs() {
  const pre = $('#lg-pre');
  const atEnd = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 40;
  try {
    const d = await api(`/api/containers/${encodeURIComponent(logName)}/logs?tail=${$('#lg-tail').value}`);
    pre.textContent = d.logs || '(nessun log)'; if (atEnd) pre.scrollTop = pre.scrollHeight;
  } catch (e) { pre.textContent = e.message; }
}
function setLogLive() {
  clearInterval(logTimer); logTimer = null;
  if ($('#lg-live').checked) logTimer = setInterval(() => { if (!document.hidden) loadLogs(); }, 3000);
}
function openLogs(name) {
  logName = name; $('#lg-title').textContent = `Log di ${name}`; $('#lg-pre').textContent = 'Caricamento…';
  $('#lg-live').checked = false; setLogLive(); $('#dlg-logs').showModal(); loadLogs().then(() => { const p = $('#lg-pre'); p.scrollTop = p.scrollHeight; });
}

// ------------------------------------------------------------------ aggiornamenti dei progetti (pagina Container) e del sistema
const UPD = { data: null, images: new Map(), project: null, job: null, timer: null, follow: true };

async function loadUpdates() {
  try {
    UPD.data = await api('/api/updates');
    UPD.images = new Map(Object.values(UPD.data.projects).flatMap((p) => p.images.map((i) => [i.container, i])));
  } catch { UPD.data = null; UPD.images = new Map(); }
  if (S.tab === 'container' && CT.loaded) renderContainers();
  if (S.tab === 'sistema') renderApt();
}

const updRunning = (name) => (UPD.data?.running || []).find((j) => j.target === name);
function updWhy(p) {
  const st = p.status || {}, out = [];
  if (st.git?.behind) out.push('codice nuovo nel repository');
  if (st.images_update) out.push(st.images_update === 1 ? 'un\'immagine nuova' : `${st.images_update} immagini nuove`);
  return out.join(' e ');
}
function updTag(name) {
  const p = UPD.data?.projects?.[name];
  if (!p) return '';
  if (updRunning(name)) return ` <span class="tag warn">Aggiornamento in corso…</span>`;
  if (p.status?.available) return ` <span class="tag warn" title="${esc(updWhy(p))}">Aggiornamento disponibile</span>`;
  if (p.last && p.last.ok === false) return ' <span class="tag warn">Ultimo aggiornamento non riuscito</span>';
  return '';
}
function updButton(name) {
  const p = UPD.data?.projects?.[name];
  if (!p || (!p.updatable && !p.last)) return '';
  return `<button class="btn sm${p.status?.available ? ' primary' : ''}" data-upd="${esc(name)}" type="button">${updRunning(name) ? 'Vedi l\'aggiornamento' : 'Aggiorna…'}</button>`;
}
function updBar() {
  const d = UPD.data;
  if (!d || d.error) return '';
  const run = d.running.length, n = d.count, sc = d.scan;
  const st = run ? status('warn', `Aggiornamento in corso: ${d.running.map((j) => j.target).join(', ')}`)
    : n ? status('warn', `${n} ${n === 1 ? 'progetto ha' : 'progetti hanno'} aggiornamenti: ${Object.values(d.projects).filter((p) => p.status?.available).map((p) => p.name).join(', ')}`)
      : sc.ts ? status('good', 'Progetti aggiornati') : status('off', 'Aggiornamenti non ancora controllati');
  const when = sc.running ? 'Controllo in corso…' : sc.ts ? `Ultimo controllo ${ago(sc.ts)}` : '';
  return `<div class="panel upd-bar">${st}<span class="muted small">${when}${sc.error ? ` · ${esc(sc.error)}` : ''}</span>
    <span class="grow"></span><button class="btn sm" type="button" data-upd-scan ${sc.running ? 'disabled' : ''}>Controlla ora</button></div>`;
}

async function updScan(btn) {
  if (btn) btn.disabled = true;
  try { await api('/api/updates/scan', { method: 'POST' }); toast('Controllo degli aggiornamenti avviato: ci vuole circa un minuto'); }
  catch (e) { toast(e.message, true); }
  await loadUpdates();
  setTimeout(loadUpdates, 30000); setTimeout(loadUpdates, 75000);
}

function imgLine(i) {
  const st = i.update ? status('warn', 'Versione nuova disponibile') : i.local_build ? '<span class="muted">Costruita sul Raspberry: si aggiorna con il codice</span>'
    : i.pinned ? '<span class="muted">Fissata a una versione precisa</span>' : i.error ? `<span class="muted" title="${esc(i.error)}">Non verificabile</span>`
      : i.update === false ? status('good', 'Aggiornata') : '<span class="muted">Da controllare</span>';
  return `<div class="row-item"><span class="nm" title="${esc(i.ref)}">${esc(i.service || i.container)} <span class="sub">${esc(i.ref)}</span></span><span>${st}</span></div>`;
}

function updOpen(name) {
  const p = UPD.data?.projects?.[name];
  if (!p) return;
  UPD.project = name; UPD.follow = true;
  const g = p.status?.git;
  $('#ud-title').textContent = `Aggiorna «${name}»`;
  const code = !p.git ? 'Non è un repository git: si aggiornano solo le immagini'
    : !g ? 'Da controllare' : g.error ? `Non verificabile: ${g.error}` : g.behind ? `Ramo ${g.branch}: ci sono commit nuovi` : `Ramo ${g.branch}: aggiornato`;
  $('#ud-info').innerHTML = `<dt>Cartella</dt><dd>${esc(p.working_dir || '-')}</dd>
    <dt>File</dt><dd>${p.config_files.map((f) => esc(f.split('/').pop())).join(', ') || '-'}</dd>
    <dt>Codice</dt><dd>${g?.behind ? status('warn', code) : esc(code)}</dd>
    <dt>Immagini</dt><dd><div class="rows">${p.images.map(imgLine).join('') || '<span class="muted">Da controllare</span>'}</div></dd>
    ${p.last ? `<dt>Ultimo aggiornamento</dt><dd>${fmtTime(p.last.ended || p.last.started)}, ${p.last.ok ? status('good', 'riuscito') : status('crit', 'non riuscito')}</dd>` : ''}`;
  $('#ud-git').checked = p.git && (g?.behind ?? true); $('#ud-git').disabled = !p.git;
  $('#ud-images').checked = true; $('#ud-build').checked = true;
  $('#ud-note').textContent = !p.updatable ? (p.why || 'Questo progetto non si può aggiornare dalla dashboard.')
    : `Sul Raspberry, nella cartella del progetto: git pull (come ${p.owner}), docker compose pull, docker compose up -d --build. `
      + (p.has_self ? 'Comprende questa dashboard: durante l\'aggiornamento si riavvia e la pagina resta irraggiungibile per qualche istante.' : '');
  $('#ud-opts').hidden = !p.updatable; $('#ud-go').hidden = !p.updatable;
  const run = updRunning(name);
  UPD.job = run ? run.name : null;
  $('#ud-log').hidden = !run; $('#ud-log').textContent = ''; $('#ud-status').innerHTML = '';
  $('#ud-last').hidden = !p.last || !!run;
  $('#ud-go').disabled = !!run;
  $('#dlg-upd').showModal();
  if (run) updFollow();
}

function updFollow() {
  clearInterval(UPD.timer);
  $('#ud-log').hidden = false; $('#ud-go').disabled = true; $('#ud-last').hidden = true;
  UPD.timer = setInterval(updPoll, 1500); updPoll();
}

async function updPoll() {
  if (!UPD.job) return;
  const pre = $('#ud-log');
  try {
    const d = await api(`/api/updates/jobs/${encodeURIComponent(UPD.job)}`);
    const atEnd = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 30;
    pre.textContent = d.log || '…';
    if (atEnd || UPD.follow) { pre.scrollTop = pre.scrollHeight; UPD.follow = false; }
    if (d.running) { $('#ud-status').innerHTML = status('warn', 'Aggiornamento in corso…'); return; }
    clearInterval(UPD.timer); UPD.timer = null;
    $('#ud-status').innerHTML = d.ok ? status('good', 'Aggiornamento completato') : status('crit', 'Aggiornamento non riuscito: guarda il log qui sotto');
    $('#ud-go').disabled = false;
    loadUpdates(); loadContainers();
  } catch (e) {
    $('#ud-status').innerHTML = status('warn', 'La dashboard non risponde (forse si sta riavviando per l\'aggiornamento): riprovo…');
  }
}

async function updStart() {
  const name = UPD.project, body = { git: $('#ud-git').checked, images: $('#ud-images').checked, build: $('#ud-build').checked };
  $('#ud-go').disabled = true;
  try {
    const r = await api(`/api/updates/projects/${encodeURIComponent(name)}`, { method: 'POST', body });
    UPD.job = r.job; UPD.follow = true; updFollow(); loadUpdates();
  } catch (e) { toast(e.message, true); $('#ud-go').disabled = false; }
}

async function updShowLast() {
  const p = UPD.data?.projects?.[UPD.project];
  if (!p?.last) return;
  UPD.job = p.last.name; UPD.follow = true; $('#ud-log').hidden = false; $('#ud-last').hidden = true; updPoll();
}

function renderApt() {
  const a = UPD.data?.apt, el = $('#apt-body');
  if (!el) return;
  const sc = UPD.data?.scan || {};
  $('#apt-sub').textContent = sc.running ? 'Controllo in corso…' : sc.ts ? `Controllato ${ago(sc.ts)}` : '';
  if (!UPD.data) { el.innerHTML = '<p class="muted" style="margin:0">Serve Docker per controllare il Raspberry.</p>'; return; }
  if (!a) { el.innerHTML = `<p class="muted" style="margin:0">Non ancora controllato.</p><div class="actions-row"><button class="btn sm" type="button" data-upd-scan>Controlla ora</button></div>`; return; }
  const cmd = 'sudo apt update && sudo apt full-upgrade';
  const lists = a.lists_ts ? `Elenco dei pacchetti scaricato da apt ${ago(a.lists_ts)}.` : '';
  el.innerHTML = (a.count ? `<p style="margin:0 0 8px">${status('warn', `${a.count} ${a.count === 1 ? 'pacchetto da aggiornare' : 'pacchetti da aggiornare'}`)}</p>
      <details class="adv"><summary>Mostra l'elenco</summary><div class="rows apt-list">${a.packages.map((x) => `<div class="row-item"><span class="nm">${esc(x.name)}</span><span class="sub">${esc(x.from)} → ${esc(x.to)}</span></div>`).join('')}</div></details>`
    : `<p style="margin:0 0 8px">${status('good', 'Il sistema è aggiornato')}</p>`)
    + `<p class="muted small" style="margin:10px 0 0">${lists} La dashboard non li installa: alcuni (kernel, firmware) chiedono un riavvio. Per installarli dal terminale: <code>${cmd}</code> ${copyBtn(cmd)}</p>
      <div class="actions-row"><button class="btn sm" type="button" data-upd-scan ${sc.running ? 'disabled' : ''}>Controlla ora</button></div>`;
}

// ------------------------------------------------------------------ monitor di raggiungibilità
const CHK = { data: [], loaded: false, edit: null, detailId: null, range: 24, filter: store.get('chkfilter', 'all'), q: '' };
const PRESETS = [
  { n: 'Health endpoint', k: 'health', t: 'https://esempio.it/health' }, { n: 'Sito web', k: 'http', t: 'https://example.com' },
  { n: 'Internet', k: 'tcp', t: '1.1.1.1:443' }, { n: 'DNS Google', k: 'tcp', t: '8.8.8.8:53' },
  { n: 'Router', k: 'tcp', t: '192.168.1.1:80' },
];
const KIND_LABEL = { tcp: 'Porta TCP', http: 'Pagina web', health: 'Health endpoint' };
const kindOf = (c) => (c.kind === 'tcp' ? 'tcp' : (c.opts && c.opts.json_path ? 'health' : 'http'));
const everyText = (n) => (n >= 3600 ? `${n / 3600} h` : n >= 60 ? `${n / 60} min` : `${n} s`);

function stripHTML(h, slowMs = 0) {
  const last = h.slice(-40), maxMs = Math.max(50, ...last.filter((r) => r.ms != null).map((r) => r.ms));
  const cells = last.map((r) => (r.ok ? `<i${slowMs && r.ms > slowMs ? ' class="slow"' : ''} style="height:${Math.max(18, Math.min(100, (r.ms || 0) / maxMs * 100))}%" title="${n0.format(r.ms || 0)} ms${slowMs && r.ms > slowMs ? ' (lento)' : ''}, ${fmtTime(r.ts, true)}"></i>`
    : `<i class="bad" title="Nessuna risposta, ${fmtTime(r.ts, true)}"></i>`));
  while (cells.length < 40) cells.unshift('<i class="none"></i>');
  return `<div class="strip" aria-hidden="true">${cells.join('')}</div>`;
}

function certTag(c) {
  if (c.cert_days == null) return '';
  const warn = c.opts && c.opts.ssl_warn_days && c.cert_days <= c.opts.ssl_warn_days;
  return `<span class="tag${warn ? ' warn' : ''}">${c.cert_days < 0 ? 'Certificato scaduto' : `Certificato: ${c.cert_days} giorni`}</span>`;
}

const chkGroup = (c) => (c.opts?.group || '').trim();
const PAUSE_OPTS = [[15, '15 minuti'], [60, '1 ora'], [240, '4 ore'], [1440, '24 ore']];
// menu della manutenzione: un <select> nativo, comodo anche sul telefono
const pauseSelect = (attr, label) => `<select class="sm pause-sel" ${attr} aria-label="${esc(label)}"><option value="">Manutenzione…</option>${PAUSE_OPTS.map(([m, t]) => `<option value="${m}">${t}</option>`).join('')}</select>`;

function chkCard(c) {
  const o = c.opts || {}, live = chkActive(c);
  const tags = [certTag(c), o.slow_ms ? `<span class="tag" title="Diventa «Lento» oltre questa soglia">Lento oltre ${n0.format(o.slow_ms)} ms</span>` : '',
    o.notify === false ? '<span class="tag" title="I suoi avvisi restano negli Eventi ma non vanno su Telegram né al webhook">Avvisi silenziati</span>' : '',
    o.public ? '<span class="tag">Nella pagina di stato</span>' : ''].join('');
  return `<article class="panel chk${c.paused ? ' paused' : ''}">
    <div class="top"><div><button type="button" class="nm lnk" data-chk-open="${c.id}">${esc(c.name)}</button><div class="tg" title="${esc(c.target)}">${esc(c.target)}</div><div class="tg2">${KIND_LABEL[kindOf(c)]}, ogni ${everyText(c.interval)}</div></div>${chkStatus(c)}</div>
    <div class="vals"><div><b>${c.ok && live && c.ms != null ? n0.format(c.ms) + ' ms' : '-'}</b><span>Risposta</span></div>
      <div><b>${c.uptime24h == null ? '-' : n1.format(c.uptime24h) + '%'}</b><span>Raggiungibile, 24 ore</span></div>
      <div><b>${c.uptime7d == null ? '-' : n1.format(c.uptime7d) + '%'}</b><span>Raggiungibile, 7 giorni</span></div></div>
    ${c.paused ? `<div class="muted">Fino alle ${untilText(c.paused_until)}: niente controlli né avvisi</div>` : ''}
    ${c.ok === false && c.err && !c.paused ? `<div class="muted">Ultimo errore: ${esc(c.err)}</div>` : ''}
    ${stripHTML(c.history, o.slow_ms)}
    <div class="tags">${tags}</div>
    <div class="muted" style="font-size:12px">Ultimo controllo: ${c.last ? ago(c.last) : 'mai'}</div>
    <div class="acts"><button class="btn sm" data-chk-open="${c.id}">Dettagli</button>${c.paused
      ? `<button class="btn sm" data-chk-resume="${c.id}">Riprendi</button>` : `<button class="btn sm" data-chk-run="${c.id}">Controlla ora</button>`}
      <label class="switch"><input type="checkbox" data-chk-en="${c.id}" ${c.enabled ? 'checked' : ''}><span class="track"></span><span>Attivo</span></label>
      <button type="button" class="icon-btn danger end" data-chk-del="${c.id}" data-n="${esc(c.name)}" aria-label="Elimina ${esc(c.name)}" title="Elimina"><svg class="ic"><use href="#i-trash"/></svg></button></div>
  </article>`;
}

function chkGroupHead(name, list) {
  const down = list.filter(chkDown).length, slow = list.filter((c) => chkActive(c) && c.ok && c.slow).length;
  const live = list.filter(chkActive), paused = list.filter((c) => c.enabled && c.paused);
  const st = down ? status('crit', `${down} ${down === 1 ? 'non risponde' : 'non rispondono'}`)
    : slow ? status('warn', `${slow} ${slow === 1 ? 'lento' : 'lenti'}`)
      : live.length ? status('good', 'Tutto raggiungibile') : status('off', 'In pausa');
  const act = (paused.length ? `<button class="btn sm" data-gresume="${paused.map((c) => c.id).join(',')}">Riprendi</button>` : '')
    + (live.length ? pauseSelect(`data-gpause="${live.map((c) => c.id).join(',')}"`, `Manutenzione per ${name || 'gli altri controlli'}`) : '');
  return `<div class="grp-head"><div><h2>${name ? esc(name) : 'Altri controlli'}</h2>
    <span class="sub">${list.length} ${list.length === 1 ? 'controllo' : 'controlli'}</span> ${st}</div>${act ? `<div class="gact">${act}</div>` : ''}</div>`;
}

function renderChecks() {
  const l = CHK.data;
  const bad = l.filter(chkDown).length;
  for (const el of [$('#nav-mon'), $('#more-mon')]) { el.textContent = bad ? `${bad} giù` : ''; el.classList.toggle('bad', bad > 0); }
  $('#tb-mon').hidden = !bad;
  if ($('#dlg-chk').open) renderCheckDetail();
  if (S.tab !== 'monitor') return;
  if (document.activeElement?.matches?.('#chk-list select')) return;     // menu della manutenzione aperto: non lo chiudo
  $('#chk-groups').innerHTML = chkGroupNames().map((n) => `<option value="${esc(n)}"></option>`).join('');
  if (!l.length) {
    $('#chk-list').innerHTML = `<div class="panel"><h2>Nessun controllo</h2>
      <p class="muted">Aggiungi un controllo per sapere subito se un sito, una tua API (con il suo health endpoint), il router o Internet smettono di rispondere. Per cominciare:</p>
      <div class="chips">${PRESETS.map((p, i) => `<button class="chip" data-preset="${i}" type="button">${esc(p.n)}</button>`).join('')}</div></div>`;
    return;
  }
  const pausedN = l.filter((c) => !chkActive(c)).length, probN = l.filter(chkProblem).length;
  $('#chk-n-all').textContent = l.length; $('#chk-n-bad').textContent = probN || ''; $('#chk-n-pause').textContent = pausedN || '';
  $$('#chk-filter button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.f === CHK.filter)));
  const up = l.filter((c) => chkActive(c) && c.ok === true).length, on = l.filter(chkActive).length;
  const slowN = l.filter((c) => chkActive(c) && c.ok && c.slow).length;
  const head = `<div class="panel chk-sum">${bad
    ? status('crit', `${bad} ${bad === 1 ? 'servizio non risponde' : 'servizi non rispondono'}`)
    : slowN ? status('warn', `${slowN} ${slowN === 1 ? 'servizio è lento' : 'servizi sono lenti'}`)
      : status('good', on ? 'Tutto raggiungibile' : 'Nessun controllo attivo')} <span class="muted">${up} su ${on} attivi raggiungibili${pausedN ? `, ${pausedN} in pausa o in manutenzione` : ''}</span></div>`;

  const q = CHK.q.trim().toLowerCase();
  const shown = l.filter((c) => (CHK.filter === 'problems' ? chkProblem(c) : CHK.filter === 'paused' ? !chkActive(c) : true)
    && (!q || [c.name, c.target, chkGroup(c)].some((x) => x.toLowerCase().includes(q))));
  if (!shown.length) {
    $('#chk-list').innerHTML = head + `<div class="panel empty">${CHK.filter === 'problems' && !q ? 'Nessun problema: tutto risponde.' : 'Nessun controllo corrisponde.'}</div>`;
    return;
  }
  // per progetto (in ordine alfabetico, quelli senza progetto in fondo); dentro, prima i problemi
  const groups = new Map();
  for (const c of shown) { const g = chkGroup(c); if (!groups.has(g)) groups.set(g, []); groups.get(g).push(c); }
  const names = [...groups.keys()].sort((a, b) => (!a) - (!b) || a.localeCompare(b, 'it'));
  const grouped = names.length > 1 || names[0] !== '';
  // con i progetti: colonne affiancate (un progetto per colonna); senza: la solita griglia di schede
  $('#chk-list').innerHTML = head + `<div class="${grouped ? 'chk-cols' : ''}">${names.map((g) => {
    const list = groups.get(g).sort((a, b) => chkRank(a) - chkRank(b) || a.name.localeCompare(b.name, 'it'));
    return `<section class="chk-group">${grouped ? chkGroupHead(g, list) : ''}<div class="grid ${grouped ? 'chk-stack' : 'g-cards'}">${list.map(chkCard).join('')}</div></section>`;
  }).join('')}</div>`;
}

// progetti già usati nel Monitor e nella sezione Porte: suggerimenti per il campo «Progetto»
function chkGroupNames() {
  const set = new Set(CHK.data.map(chkGroup).filter(Boolean));
  for (const x of [...(PT.data?.ports || []), ...(PT.data?.serves || [])]) if (x.project && x.project !== 'Sistema') set.add(x.project);
  return [...set].sort((a, b) => a.localeCompare(b, 'it'));
}

async function pauseChecks(ids, minutes) {
  try {
    await api('/api/checks-pause', { method: 'POST', body: { ids, minutes } });
    toast(minutes ? `In manutenzione per ${PAUSE_OPTS.find(([m]) => m === minutes)?.[1] || `${minutes} minuti`}: niente controlli né avvisi` : 'Manutenzione finita: si controlla subito');
  } catch (e) { toast(e.message, true); }
  await loadChecks();
}

async function runAllChecks() {
  const b = $('#chk-runall'); b.disabled = true; b.textContent = 'Controllo in corso…';
  try { const r = await api('/api/checks-run', { method: 'POST' }); toast(`Controllati ${r.count}`); } catch (e) { toast(e.message, true); }
  b.disabled = false; b.textContent = 'Controlla tutti ora';
  await loadChecks();
}

async function loadChecks() {
  try { CHK.data = (await api('/api/checks')).checks; CHK.loaded = true; renderChecks(); } catch { /* riprova al ciclo dopo */ }
  if (S.last && (S.tab === 'panoramica' || S.tab === 'schermo')) renderLive(S.last);
}

// ---- dettaglio di un controllo
let cdtChart = null;
function renderCheckDetail() {
  const c = CHK.data.find((x) => x.id === CHK.detailId);
  if (!c) return;
  $('#cdt-title').textContent = c.name;
  $('#cdt-sub').innerHTML = `${esc(c.target)}<br>${chkGroup(c) ? `Progetto ${esc(chkGroup(c))}, ` : ''}${KIND_LABEL[kindOf(c)]}, ogni ${everyText(c.interval)} ${chkStatus(c)}`;
  $('#cdt-pause').innerHTML = !c.enabled ? '<p class="muted" style="margin:0">Il controllo è spento: riattivalo dalla sua scheda.</p>'
    : c.paused ? `<span>${status('off', `Fino alle ${untilText(c.paused_until)}: niente controlli né avvisi`)}</span><button class="btn sm" type="button" data-cdt-pause="0">Riprendi ora</button>`
      : `<span class="muted">Durante un aggiornamento sospendi controlli e avvisi per</span>${PAUSE_OPTS.map(([m, t]) => `<button class="btn sm" type="button" data-cdt-pause="${m}">${t}</button>`).join('')}`;
  $('#cdt-vals').innerHTML = `<div><b>${c.ok && c.ms != null ? n0.format(c.ms) + ' ms' : '-'}</b><span>Ora</span></div>
    <div><b>${c.uptime24h == null ? '-' : n1.format(c.uptime24h) + '%'}</b><span>24 ore</span></div>
    <div><b>${c.uptime7d == null ? '-' : n1.format(c.uptime7d) + '%'}</b><span>7 giorni</span></div>
    ${c.cert_days != null ? `<div><b>${c.cert_days} giorni</b><span>Scadenza certificato</span></div>` : ''}`;
}
async function loadCheckDetail() {
  if (CHK.detailId == null) return;
  let d;
  try { d = await api(`/api/checks/${CHK.detailId}?hours=${CHK.range}`); } catch (e) { toast(e.message, true); return; }
  if (!cdtChart) {
    cdtChart = makeChart($('#cdt-chart'), { series: [{ label: 'Risposta', color: C.s1, fill: true }], yFmt: (v) => `${n0.format(v)} ms`,
      xFmt: (v) => (CHK.range <= 24 ? hhmm(v) : fmtTime(v).replace(',', '')), tipTitle: (v) => fmtTime(v, true) });
  }
  const now = Date.now() / 1000, step = Math.max(60, d.points.length > 1 ? (d.points[1][0] - d.points[0][0]) : 60);
  const pts = [];
  d.points.forEach(([t, ok, ms], i) => {
    if (i && t - d.points[i - 1][0] > step * 3) pts.push({ x: d.points[i - 1][0] + step, y: null });
    pts.push({ x: t, y: ok ? ms : null });
  });
  cdtChart.data.datasets[0].data = pts;
  cdtChart.data.datasets[0].pointRadius = pts.length < 4 ? 3 : 0;
  cdtChart.options.scales.x.min = now - d.hours * 3600; cdtChart.options.scales.x.max = now;
  cdtChart.update('none');
  const st = d.stats;
  $('#cdt-vals').insertAdjacentHTML('beforeend', st.avg == null ? '' : `<div><b>${n0.format(st.avg)} ms</b><span>Media (${CHK.range === 1 ? '1 ora' : CHK.range === 24 ? '24 ore' : '7 giorni'})</span></div><div><b>${n0.format(st.min)} / ${n0.format(st.max)} ms</b><span>Minimo / massimo</span></div>`);
  $('#cdt-inc').innerHTML = d.incidents.length ? d.incidents.map((i) => `<div class="inc"><span>${status(i.end ? 'warn' : 'crit', i.end ? 'Risolta' : 'In corso')} <span class="muted">${esc(i.err || '')}</span></span>
    <span class="muted">${fmtTime(i.start)}, ${i.end ? 'durata ' + dur(i.end - i.start) : 'da ' + dur(now - i.start)}</span></div>`).join('')
    : '<div class="muted">Nessuna interruzione registrata.</div>';
}
function openCheckDetail(id) {
  CHK.detailId = id; CHK.range = 24;
  for (const b of $$('#cdt-range button')) b.setAttribute('aria-pressed', String(+b.dataset.h === 24));
  renderCheckDetail(); $('#dlg-chk').showModal(); loadCheckDetail();
}

// ---- modulo di creazione e modifica
function syncKind() {
  const k = $('#chk-kind').value;
  $('#chk-target-l').textContent = k === 'tcp' ? 'Indirizzo e porta' : k === 'health' ? "Indirizzo dell'health endpoint" : 'Indirizzo della pagina';
  $('#chk-target').placeholder = k === 'tcp' ? '1.1.1.1:443' : k === 'health' ? 'https://api.esempio.it/health' : 'https://esempio.it';
  $('#chk-hint').textContent = k === 'health'
    ? 'Risulta attivo se risponde con un codice accettato e il campo JSON indicato vale ok, up o healthy (o il valore che scegli).'
    : k === 'http' ? 'Risulta attivo se risponde con uno dei codici accettati (200-399 se non cambi nulla).' : '';
  if (k === 'health' && !$('#chk-jpath').value) $('#chk-jpath').value = 'status';
  for (const el of $$('#chk-form [data-for]')) el.hidden = !el.dataset.for.split(' ').includes(k);
}
function fillPreset(p) { $('#chk-name').value = p.n; $('#chk-kind').value = p.k; $('#chk-target').value = p.t; if (p.g) $('#chk-group').value = p.g; syncKind(); }
function parseHeaders(txt) {
  const h = {};
  for (const line of txt.split('\n')) {
    const i = line.indexOf(':'); if (!line.trim()) continue;
    if (i < 1) throw new Error('Intestazione non valida: usa «Nome: valore»');
    h[line.slice(0, i).trim()] = line.slice(i + 1).trim();
  }
  return h;
}
// check: il controllo da modificare; copy: true per «Duplica» (stessi dati, nuovo controllo)
function openCheckForm(preset, check, copy = false) {
  $('#chk-form').reset(); $('#chk-err').textContent = ''; CHK.edit = check && !copy ? check.id : null;
  $('#chk-title').textContent = copy ? 'Duplica controllo' : check ? 'Modifica controllo' : 'Nuovo controllo';
  $('#chk-submit').textContent = check && !copy ? 'Salva' : 'Aggiungi';
  $('#chk-presets').hidden = !!check;
  $('#chk-presets').innerHTML = PRESETS.map((p, i) => `<button class="chip" data-preset="${i}" type="button">${esc(p.n)}</button>`).join('');
  $('#chk-groups').innerHTML = chkGroupNames().map((n) => `<option value="${esc(n)}"></option>`).join('');
  $('#chk-adv').open = false;
  if (check) {
    const o = check.opts || {};
    $('#chk-name').value = copy ? `${check.name} (copia)`.slice(0, 40) : check.name;
    $('#chk-kind').value = kindOf(check); $('#chk-target').value = check.target;
    $('#chk-group').value = o.group || ''; $('#chk-slow').value = o.slow_ms || ''; $('#chk-notify').checked = o.notify !== false;
    $('#chk-int').value = String(check.interval);
    if (![...$('#chk-int').options].some((x) => x.value === String(check.interval))) $('#chk-int').add(new Option(`${check.interval} secondi`, check.interval, true, true));
    $('#chk-jpath').value = o.json_path || ''; $('#chk-jeq').value = o.json_equals || ''; $('#chk-kw').value = o.keyword || '';
    $('#chk-status').value = o.expect_status || '200-499'; $('#chk-method').value = o.method || 'GET';
    $('#chk-timeout').value = o.timeout || 5; $('#chk-retries').value = o.retries || 2; $('#chk-cert').value = o.ssl_warn_days ?? 0;
    $('#chk-headers').value = Object.entries(o.headers || {}).map(([k, v]) => `${k}: ${v}`).join('\n');
    $('#chk-tls').checked = o.verify_tls !== false; $('#chk-public').checked = !!o.public;
  } else if (preset) fillPreset(preset);
  syncKind(); $('#dlg-check').showModal(); $('#chk-name').focus();
}
function collectCheck() {
  const k = $('#chk-kind').value, kind = k === 'tcp' ? 'tcp' : 'http';
  const options = { timeout: Number($('#chk-timeout').value), retries: Number($('#chk-retries').value), public: $('#chk-public').checked,
    group: $('#chk-group').value.trim(), slow_ms: Number($('#chk-slow').value || 0), notify: $('#chk-notify').checked };
  if (kind === 'http') {
    Object.assign(options, { method: $('#chk-method').value, expect_status: $('#chk-status').value.trim(), headers: parseHeaders($('#chk-headers').value),
      verify_tls: $('#chk-tls').checked, ssl_warn_days: Number($('#chk-cert').value || 0) });
    if (k === 'health') Object.assign(options, { json_path: $('#chk-jpath').value.trim(), json_equals: $('#chk-jeq').value.trim(), method: 'GET' });
    else options.keyword = $('#chk-kw').value;
  }
  return { name: $('#chk-name').value, kind, target: $('#chk-target').value, interval: Number($('#chk-int').value), options };
}
async function submitCheck(e) {
  e.preventDefault(); $('#chk-err').textContent = '';
  try {
    const body = collectCheck();
    if (body.kind === 'http' && $('#chk-kind').value === 'health' && !body.options.json_path) throw new Error('Indica il campo JSON da controllare (per esempio status)');
    if (CHK.edit != null) await api(`/api/checks/${CHK.edit}`, { method: 'PUT', body });
    else await api('/api/checks', { method: 'POST', body });
    $('#dlg-check').close(); toast(CHK.edit != null ? 'Controllo salvato' : 'Controllo aggiunto');
    if (CHK.edit == null && CHK.filter !== 'all') { CHK.filter = 'all'; store.set('chkfilter', 'all'); }   // il nuovo deve vedersi
    await loadChecks();
    if ($('#dlg-chk').open) loadCheckDetail();
  } catch (err) { $('#chk-err').textContent = err.message; }
}

// ------------------------------------------------------------------ porte e link (Tailscale Serve e Funnel)
const PT = { data: null, view: store.get('ptview', 'projects'), q: '', sys: store.get('ptsys', false), showHidden: false, form: null };
const SCOPE_LABEL = { all: 'Tutte le reti', lan: 'Solo rete di casa', tailscale: 'Solo Tailscale', local: 'Solo il Raspberry' };
const SCOPE_TIP = {
  all: 'In ascolto su tutte le interfacce: si apre dalla rete di casa e da Tailscale',
  lan: "In ascolto solo sull'indirizzo della rete di casa",
  tailscale: "In ascolto solo sull'indirizzo Tailscale del Raspberry",
  local: 'In ascolto solo su 127.0.0.1: la usano i programmi del Raspberry, dagli altri dispositivi non si apre',
};
// porte che di solito non sono pagine web: niente pulsante «Apri»
const NON_HTTP = new Set([21, 22, 23, 25, 53, 67, 68, 110, 111, 123, 137, 138, 139, 143, 389, 445, 465, 514, 587, 636, 853, 993,
  995, 1883, 1900, 2049, 3306, 3389, 5353, 5355, 5432, 5900, 6379, 8883, 11211, 27017, 41641, 51820]);
const HTTPS_PORTS = new Set([443, 8443, 9443]);
const isHttpUrl = (u) => /^https?:\/\/[^\s"'<>`\\]+$/i.test(u || '');
const urlHost = (h) => (h.includes(':') && !h.startsWith('[') ? `[${h}]` : h);
const isLoop = (a) => /^127\./.test(a) || a === '::1';
function isTsIp(a) {
  const m = /^100\.(\d+)\./.exec(a || '');
  return (m && +m[1] >= 64 && +m[1] <= 127) || /^fd7a:115c:a1e0:/i.test(a || '');
}
function webUrl(host, port) {
  const https = HTTPS_PORTS.has(port);
  return `${https ? 'https' : 'http'}://${urlHost(host)}${port === (https ? 443 : 80) ? '' : ':' + port}`;
}
const shortUrl = (u) => (u || '').replace(/^https:\/\//, '');
const scopeText = (e) => e.scope.map((s) => SCOPE_LABEL[s] || s).join(' e ');

// link per aprire il servizio dal dispositivo da cui si usa la dashboard
function portLink(e) {
  if (e.url && isHttpUrl(e.url)) return e.url;
  if (e.proto !== 'tcp' || e.state !== 'active' || NON_HTTP.has(e.port)) return null;
  let host = null;
  if (e.scope.includes('all')) host = location.hostname;
  else if (e.scope.includes('tailscale')) host = e.addrs.find(isTsIp);
  else if (e.scope.includes('lan')) host = e.addrs.find((a) => !isLoop(a) && !isTsIp(a));
  return host ? webUrl(host, e.port) : null;
}

function ownerHTML(o) {
  const tip = esc(o.cmd || o.detail || '');
  if (o.kind === 'container') return `<span title="${tip}">${esc(o.name)}${o.running ? '' : ' <span class="muted">(fermo)</span>'}</span>`;
  if (o.kind === 'service') return `<span title="${tip}">servizio ${esc(o.name)}</span>`;
  if (o.kind === 'process') return `<span title="${tip}">${esc(o.name)}${o.user ? ` <span class="muted">di ${esc(o.user)}</span>` : ''}</span>`;
  return `<span>${esc(o.name)}${o.guess ? ' <span class="muted">(probabile)</span>' : ''}</span>`;
}
function ownersHTML(e) {
  if (e.state === 'reserved') return '<span class="muted">Riservata, ora non in uso</span>';
  return e.owners.length ? `<span>${e.owners.map(ownerHTML).join(', ')}</span>` : '<span class="muted">Sconosciuto</span>';
}
function ptState(e) {
  if (e.warnings.length) return `<span title="${esc(e.warnings.join('\n'))}">${status('warn', 'Conflitto')}</span>`;
  if (e.state === 'active') return status('good', 'In uso');
  return status('off', e.state === 'stopped' ? 'Container fermo' : 'Riservata');
}
const warnsHTML = (list) => list.map((w) => `<div class="pl-warn">${status('warn', w)}</div>`).join('');

// ---- controlli del Monitor che riguardano una porta o un link
function ptLocalHosts() {
  const h = PT.data?.host || {};
  const own = (PT.data?.nodes || []).filter((n) => n.source === 'host').flatMap((n) => [n.dns, ...n.ips]);
  return new Set(['127.0.0.1', 'localhost', '::1', location.hostname, h.hostname, h.tailscale_ip, ...(h.lan || []), ...own]
    .filter(Boolean).map((x) => String(x).toLowerCase()));
}
function checkFor(item) {
  if (!CHK.loaded) return null;
  if (item.key.startsWith('ts:')) {
    const u = item.url.replace(/\/$/, '');
    return CHK.data.find((c) => c.kind === 'http' && c.target.replace(/\/$/, '') === u) || null;
  }
  if (item.proto !== 'tcp') return null;
  const hosts = ptLocalHosts();
  return CHK.data.find((c) => {
    let host, port;
    if (c.kind === 'tcp') {
      const i = c.target.lastIndexOf(':'); host = c.target.slice(0, i); port = +c.target.slice(i + 1);
    } else {
      try { const u = new URL(c.target); host = u.hostname; port = +(u.port || (u.protocol === 'https:' ? 443 : 80)); } catch { return false; }
    }
    return port === item.port && hosts.has(host.replace(/^\[|\]$/g, '').toLowerCase());
  }) || null;
}
function monTag(item) {
  const c = checkFor(item);
  return c ? `<a class="tag" href="#monitor" title="Controllo «${esc(c.name)}» del Monitor">Monitor ${chkStatus(c)}</a>` : '';
}

// ---- raggruppamento per progetto e filtri
function ptGroups(ports, serves) {
  const g = new Map();
  const get = (name) => {
    const k = (name || '').trim().toLowerCase();
    if (!g.has(k)) g.set(k, { name: name || '', ports: [], serves: [], ctrs: new Set(), kinds: new Set(), active: false, warn: 0, system: true });
    return g.get(k);
  };
  for (const e of ports) {
    const p = get(e.project);
    p.ports.push(e); p.system = p.system && e.system; p.active = p.active || e.state === 'active'; p.warn += e.warnings.length;
    // conta chi usa la porta adesso: un container fermo di un altro progetto che la vorrebbe resta solo un avviso
    const busy = e.owners.some((o) => o.running);
    for (const o of e.owners.filter((x) => x.running || !busy)) { p.kinds.add(o.kind); if (o.kind === 'container') p.ctrs.add(o.name); }
  }
  for (const s of serves) {
    const p = get(s.project);
    p.serves.push(s); p.system = false; p.active = p.active || !s.manual; p.warn += s.warnings.length;
  }
  return [...g.values()].sort((a, b) => (!a.name) - (!b.name) || a.system - b.system || a.name.localeCompare(b.name, 'it'));
}

function ptFilter() {
  const d = PT.data, q = PT.q.trim().toLowerCase();
  const match = (txt) => !q || txt.toLowerCase().includes(q);
  const ports = d.ports.filter((e) => (PT.sys || !e.system) && (PT.showHidden || !e.hidden)
    && match(`${e.port} ${e.proto} ${e.project || ''} ${e.owners.map((o) => o.name).join(' ')} ${e.note} ${e.addrs.join(' ')}`));
  const serves = d.serves.filter((s) => (PT.showHidden || !s.hidden) && match(`${s.url} ${s.target} ${s.project || ''} ${s.note}`));
  const hidden = d.ports.filter((e) => e.hidden && (PT.sys || !e.system)).length + d.serves.filter((s) => s.hidden).length;
  return { ports, serves, hidden };
}

// ---- righe e schede
function ptLine(e) {
  const link = portLink(e);
  return `<div class="pl">
    <button type="button" class="pl-num" data-pk="${esc(e.key)}" title="Modifica la porta ${e.port}"><b>${e.port}</b><span>${e.proto}</span></button>
    <div class="pl-info">
      <div class="pl-line">${e.scope.length ? `<span class="tag" title="${esc(SCOPE_TIP[e.scope[0]] || '')}">${scopeText(e)}</span>` : ''}${ownersHTML(e)}</div>
      ${monTag(e) ? `<div class="pl-tags">${monTag(e)}</div>` : ''}
      ${e.note ? `<div class="pl-note">${esc(e.note)}</div>` : ''}${warnsHTML(e.warnings)}
    </div>
    <div class="pl-act">${link ? `<a class="btn sm" href="${esc(link)}" target="_blank" rel="noopener noreferrer">Apri</a>` : ''}<button type="button" class="btn sm ghost" data-pk="${esc(e.key)}">Modifica</button></div>
  </div>`;
}

function targetText(s) {
  return ({ path: 'cartella ', text: 'testo fisso: ', redirect: 'reindirizza a ' }[s.kind] || '') + s.target;
}
function tsLine(s) {
  const link = isHttpUrl(s.url) ? s.url : null;
  const node = (PT.data.nodes || []).find((n) => n.id === s.node);
  const tags = [];
  if (s.funnel) tags.push('<span class="tag warn" title="Raggiungibile da chiunque su Internet, non solo dai tuoi dispositivi">Funnel: pubblico</span>');
  if (s.foreground) tags.push('<span class="tag" title="Avviato con tailscale serve senza --bg: sparisce quando si chiude il comando">Temporaneo</span>');
  if (s.manual) tags.push('<span class="tag">Inserito a mano</span>');
  if (s.service) tags.push(`<span class="tag">${esc(s.service)}</span>`);
  if (node && node.source === 'container') tags.push(`<span class="tag" title="Tailscale gira nel container ${esc(node.container)}">Container ${esc(node.container)}</span>`);
  if (monTag(s)) tags.push(monTag(s));
  const label = esc(shortUrl(s.url));
  return `<div class="pl ts">
    <div class="pl-num" title="Porta su Tailscale"><b>${s.port ?? ''}</b><span>${esc(s.scheme)}</span></div>
    <div class="pl-info">
      <div class="pl-url">${link ? `<a class="link" href="${esc(link)}" target="_blank" rel="noopener noreferrer" title="${esc(s.url)}">${label}</a>` : `<span title="${esc(s.url)}">${label}</span>`}${copyBtn(s.url)}</div>
      ${s.target ? `<div class="pl-line muted">→ ${esc(targetText(s))}</div>` : ''}
      ${tags.length ? `<div class="pl-tags">${tags.join('')}</div>` : ''}
      ${s.note ? `<div class="pl-note">${esc(s.note)}</div>` : ''}${warnsHTML(s.warnings)}
    </div>
    <div class="pl-act"><button type="button" class="btn sm ghost" data-sk="${esc(s.key)}">Modifica</button></div>
  </div>`;
}

function ptCard(g) {
  const sub = [];
  if (g.ctrs.size) sub.push(`${g.ctrs.size} container`);
  if (g.kinds.has('service')) sub.push('servizio systemd');
  if (g.kinds.has('process')) sub.push('programma');
  if (g.ports.length) sub.push(`${g.ports.length} ${g.ports.length === 1 ? 'porta' : 'porte'}`);
  if (g.serves.length) sub.push(`${g.serves.length} link Tailscale`);
  const st = g.warn ? status('warn', g.warn === 1 ? '1 avviso' : `${g.warn} avvisi`)
    : g.active ? status('good', 'Attivo') : status('off', g.ports.some((e) => e.state === 'stopped') ? 'Fermo' : 'Riservato');
  return `<article class="panel prj${g.warn ? ' warn' : ''}">
    <div class="prj-head"><div><h2 class="prj-name">${esc(g.name || 'Senza progetto')}</h2><div class="prj-sub">${esc(sub.join(' · '))}</div></div>${st}</div>
    ${g.ports.length || g.serves.length ? `<div class="prj-list">${g.ports.map(ptLine).join('')}${g.serves.map(tsLine).join('')}</div>` : ''}
  </article>`;
}

function ptProjects(f) {
  const groups = ptGroups(f.ports, f.serves);
  if (!groups.length) return `<div class="panel empty">${PT.q ? 'Nessuna porta o link corrisponde alla ricerca.' : 'Nessuna porta rilevata.'}</div>`;
  return `<div class="prj-grid">${groups.map(ptCard).join('')}</div>`;
}

function ptTable(f) {
  if (!f.ports.length) return `<div class="panel empty">${PT.q ? 'Nessuna porta corrisponde alla ricerca.' : 'Nessuna porta rilevata.'}</div>`;
  const byKey = new Map(PT.data.serves.map((s) => [s.key, s]));
  const rows = f.ports.map((e) => {
    const link = portLink(e);
    const ts = e.serves.map((k) => byKey.get(k)).filter(Boolean)
      .map((s) => (isHttpUrl(s.url) ? `<a class="link" href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">${esc(shortUrl(s.url))}</a>` : esc(s.url)));
    return `<tr class="click" tabindex="0" data-pk="${esc(e.key)}"><td class="num"><b>${e.port}</b></td><td>${e.proto.toUpperCase()}</td>
      <td class="hide-sm">${e.scope.length ? `<span title="${esc(SCOPE_TIP[e.scope[0]] || '')}">${scopeText(e)}</span>` : '<span class="muted">-</span>'}</td>
      <td class="wrap">${e.project ? esc(e.project) : '<span class="muted">-</span>'}${e.note ? `<div class="muted small">${esc(e.note)}</div>` : ''}</td>
      <td class="hide-sm wrap">${ownersHTML(e)}</td>
      <td class="hide-md wrap">${ts.join('<br>') || '<span class="muted">-</span>'}</td>
      <td>${ptState(e)}</td>
      <td class="num">${link ? `<a class="btn sm" href="${esc(link)}" target="_blank" rel="noopener noreferrer">Apri</a>` : ''}</td></tr>`;
  });
  return `<div class="panel flush"><div class="tbl-wrap"><table><thead><tr><th class="num">Porta</th><th>Prot.</th><th class="hide-sm">Raggiungibile da</th>
    <th>Progetto</th><th class="hide-sm">Usata da</th><th class="hide-md">Tailscale</th><th>Stato</th><th><span class="sr">Apri</span></th></tr></thead>
    <tbody>${rows.join('')}</tbody></table></div></div>`;
}

function ptTailscale(f) {
  const d = PT.data, out = [];
  if (!d.nodes.length) {
    out.push(`<div class="panel"><h2>Tailscale non letto</h2><p class="muted" style="margin-bottom:0">${d.tailscale.host_socket ? '' : 'Non trovo il socket di Tailscale sul Raspberry (<code>/run/tailscale/tailscaled.sock</code>, letto attraverso la cartella <code>/host</code> del container). Controlla che Tailscale sia installato e connesso con <code>tailscale status</code>; se il socket è altrove, indicalo con <code>TAILSCALE_SOCKET</code> nel file <code>.env</code>. '}I container Tailscale (sidecar) si leggono da soli. Intanto puoi aggiungere i link a mano con <b>Aggiungi</b> → <b>Link Tailscale</b>.</p></div>`);
  }
  for (const err of d.tailscale.errors) out.push(`<div class="alert warn" role="alert">${status('warn', 'Tailscale')}<span>${esc(err)}</span></div>`);
  for (const n of d.nodes) {
    const serves = f.serves.filter((s) => s.node === n.id);
    const funnelUsed = new Set(d.serves.filter((s) => s.node === n.id && s.funnel).map((s) => s.port));
    const where = n.source === 'host' ? 'Tailscale sul Raspberry'
      : `Container ${esc(n.container)}${n.project && n.project !== n.container ? `, progetto ${esc(n.project)}` : ''}${n.members.length ? `; rete condivisa con ${esc(n.members.join(', '))}` : ''}`;
    const st = n.error ? status('warn', 'Non leggibile') : n.online ? status('good', 'Connesso') : status('off', n.state || 'Non connesso');
    out.push(`<section class="panel prj">
      <div class="prj-head"><div><h2 class="prj-name">${esc(n.dns || n.container || 'Tailscale')}</h2><div class="prj-sub">${where}</div></div>${st}</div>
      ${n.error ? `<p class="muted" style="margin:0">${esc(n.error)}</p>` : `<dl class="kv">
        <dt>Indirizzi</dt><dd>${n.ips.map((ip) => `<span class="nowrap">${esc(ip)}${copyBtn(ip)}</span>`).join(' ') || '-'}</dd>
        <dt>Porte usate</dt><dd>${n.ports.length ? n.ports.map((p) => `<span class="tag">${p}</span>`).join(' ') : 'Nessuna: Serve non è configurato'}</dd>
        <dt>Funnel</dt><dd>${d.funnel_ports.map((p) => `<span class="tag${funnelUsed.has(p) ? ' warn' : ''}">${p}: ${funnelUsed.has(p) ? 'pubblica' : 'libera'}</span>`).join(' ')}</dd></dl>`}
      ${serves.length ? `<div class="prj-list">${serves.map(tsLine).join('')}</div>` : ''}
    </section>`);
  }
  const manual = f.serves.filter((s) => s.manual);
  if (manual.length) out.push(`<section class="panel prj"><div class="prj-head"><div><h2 class="prj-name">Link inseriti a mano</h2><div class="prj-sub">Altri dispositivi o configurazioni che la dashboard non legge</div></div></div><div class="prj-list">${manual.map(tsLine).join('')}</div></section>`);
  out.push(`<p class="muted small" style="margin:0">Per pubblicare un servizio sulla tua rete Tailscale: <code>sudo tailscale serve --bg --https=8443 http://127.0.0.1:8080</code>. Con <code>tailscale funnel</code> diventa pubblico su Internet, solo sulle porte 443, 8443 e 10000.</p>`);
  return `<div class="ts-grid">${out.join('')}</div>`;
}

function ptSummary() {
  const d = PT.data, ports = d.ports.filter((e) => !e.hidden), serves = d.serves.filter((s) => !s.hidden);
  const act = ports.filter((e) => e.state === 'active' && !e.system);
  const groups = ptGroups(ports.filter((e) => !e.system), serves).filter((g) => g.name);
  const warn = ports.reduce((n, e) => n + e.warnings.length, 0) + serves.reduce((n, s) => n + s.warnings.length, 0);
  const funnel = serves.filter((s) => s.funnel).length;
  const tiles = [
    ['Porte in uso', act.length, `${act.filter((e) => e.proto === 'tcp').length} TCP, ${act.filter((e) => e.proto === 'udp').length} UDP, escluse quelle di sistema`, ''],
    ['Progetti', groups.length, `${groups.filter((g) => g.active).length} attivi`, ''],
    ['Link Tailscale', serves.length, funnel ? `${funnel} ${funnel === 1 ? 'pubblico' : 'pubblici'} con Funnel` : d.nodes.length ? 'Nessuno pubblico su Internet' : 'Tailscale non letto', ''],
    ['Avvisi', warn, warn ? 'Porte contese o link senza servizio' : 'Nessun conflitto', warn ? status('warn', 'Da vedere') : status('good', 'Tutto a posto')],
  ];
  $('#pt-sum').innerHTML = tiles.map(([l, v, s, st]) => `<div class="panel tile"><div class="lab"><span>${l}</span>${st}</div><div class="val">${v}</div><div class="sub">${esc(s)}</div></div>`).join('');
  return warn;
}

function renderPorts() {
  const d = PT.data;
  if (!d) return;
  const warn = ptSummary();
  for (const el of [$('#nav-pt'), $('#more-pt')]) { el.textContent = warn ? `${warn} ${warn === 1 ? 'avviso' : 'avvisi'}` : ''; el.classList.toggle('bad', warn > 0); }
  if (S.tab !== 'porte') return;
  $$('#pt-view button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.v === PT.view)));
  $('#pt-n-ts').textContent = d.serves.length || '';
  const msgs = [];
  if (!d.docker.available) msgs.push(`<div class="alert warn" role="alert">${status('warn', 'Docker non disponibile')}<span>Le porte dei container fermi non compaiono. ${esc(d.docker.error || '')}</span></div>`);
  if (d.unknown_owners) {
    const fix = d.ptrace
      ? 'Il permesso SYS_PTRACE c\'è già: di solito lo blocca AppArmor. Aggiungi <code>security_opt: [apparmor:unconfined]</code> al servizio in <code>docker-compose.yml</code>'
      : 'Aggiungi <code>cap_add: [SYS_PTRACE]</code> al servizio in <code>docker-compose.yml</code>';
    msgs.push(`<div class="alert info">${status('off', 'Processi non visibili')}<span>${d.unknown_owners} ${d.unknown_owners === 1 ? 'porta è usata da un processo' : 'porte sono usate da processi'} che la dashboard non può vedere. ${fix} e ricrea il container (<code>docker compose up -d</code>).</span></div>`);
  }
  $('#pt-msg').innerHTML = msgs.length ? `<div class="pt-msgs">${msgs.join('')}</div>` : '';
  const names = [...new Set([...d.ports, ...d.serves].map((x) => x.project).filter((p) => p && p !== 'Sistema'))].sort((a, b) => a.localeCompare(b, 'it'));
  $('#pt-projects').innerHTML = names.map((n) => `<option value="${esc(n)}"></option>`).join('');
  const f = ptFilter();
  const body = PT.view === 'ports' ? ptTable(f) : PT.view === 'tailscale' ? ptTailscale(f) : ptProjects(f);
  const foot = f.hidden ? `<p class="muted pt-foot">${f.hidden} ${f.hidden === 1 ? 'voce nascosta' : 'voci nascoste'}. <button type="button" class="linkbtn" id="pt-show-hidden">${PT.showHidden ? 'Non mostrarle' : 'Mostrale'}</button></p>` : '';
  $('#pt-body').innerHTML = body + foot;
}

async function loadPorts(force = false) {
  try {
    PT.data = await api('/api/ports' + (force ? '?refresh=1' : ''));
  } catch (e) {
    if (!PT.data) $('#pt-body').innerHTML = `<div class="panel empty">${esc(e.message)}</div>`;
    return;
  }
  renderPorts();
}

// ---- finestra per aggiungere e modificare
const ptItem = (key) => (key.startsWith('ts:') ? PT.data.serves : PT.data.ports).find((x) => x.key === key) || null;

function ptSyncForm() {
  const F = PT.form;
  const tokens = new Set([F.type, F.mode, ...(F.manual ? ['manual'] : [])]);
  for (const el of $$('#pf-form [data-for]')) el.hidden = !el.dataset.for.split(' ').every((t) => tokens.has(t));
  $$('#pf-type button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.t === F.type)));
  $('#pf-type').hidden = F.mode !== 'new';
  if (F.type === 'port' && F.mode === 'new') ptFreeInfo();
}

function ptOpenForm(type, item = null, port = null) {
  $('#pf-form').reset(); $('#pf-err').textContent = '';
  const isTs = type === 'ts';
  PT.form = { type, item, mode: item ? 'edit' : 'new', manual: isTs && (!item || item.manual) };
  const auto = $('#pf-auto');
  auto.hidden = !item;
  if (!item) {
    $('#pf-title').textContent = 'Aggiungi';
    if (port) $('#pf-port').value = port;
  } else if (isTs) {
    $('#pf-title').textContent = shortUrl(item.url);
    auto.innerHTML = item.manual ? '<div>Link inserito a mano.</div>'
      : `<div>Letto da Tailscale${item.node_dns ? ` (${esc(item.node_dns)})` : ''}: porta ${item.port}${item.funnel ? ', pubblico con Funnel' : ''}.</div>${item.target ? `<div class="muted">Porta a ${esc(targetText(item))}</div>` : ''}${item.auto_project ? `<div class="muted">Progetto rilevato: ${esc(item.auto_project)}</div>` : ''}`;
    $('#pf-tsurl').value = item.url; $('#pf-target').value = item.target || ''; $('#pf-funnel').checked = !!item.funnel;
  } else {
    $('#pf-title').textContent = `Porta ${item.port} ${item.proto.toUpperCase()}`;
    auto.innerHTML = `<div>${item.state === 'reserved' ? 'Riservata a mano, ora non è in uso.' : `Usata da ${ownersHTML(item)}${item.scope.length ? `, ${scopeText(item).toLowerCase()}` : ''}.`}</div>`
      + (item.auto_project ? `<div class="muted">Progetto rilevato: ${esc(item.auto_project)}</div>` : '') + warnsHTML(item.warnings);
    $('#pf-link').value = item.url || ''; $('#pf-manual').checked = !!item.manual;
  }
  if (item) {
    $('#pf-project').value = item.project || ''; $('#pf-project').placeholder = item.auto_project || 'Es. Immich';
    $('#pf-note').value = item.note || ''; $('#pf-hidden').checked = !!item.hidden;
    const removable = isTs ? item.manual : item.state === 'reserved' && item.manual;
    $('#pf-del').textContent = removable ? 'Elimina' : 'Ripristina dati automatici';
    $('#pf-del').dataset.removable = removable ? '1' : '';
    $('#pf-copy').disabled = !(isTs || portLink(item));
    $('#pf-monitor').disabled = !!checkFor(item) || (!isTs && item.proto !== 'tcp');
    $('#pf-monitor').textContent = checkFor(item) ? 'Già nel Monitor' : 'Aggiungi al Monitor';
  }
  ptSyncForm();
  if (item && !item.user) $('#pf-del').hidden = true;       // niente di scritto a mano da cancellare
  $('#dlg-port').showModal();
  // sul telefono niente tastiera aperta subito: coprirebbe il riepilogo della porta
  if (matchMedia('(pointer: coarse)').matches) document.activeElement?.blur();
  else (item || type === 'ts' || port ? $('#pf-project') : $('#pf-port')).focus();
}

function ptUsedPorts(proto) {
  const used = new Set(PT.data.ports.filter((e) => e.proto === proto).map((e) => e.port));
  if (proto === 'tcp') PT.data.serves.forEach((s) => s.local_port && used.add(s.local_port));   // destinazioni di Tailscale Serve
  return used;
}
function ptSuggest(from, proto) {
  const used = ptUsedPorts(proto);
  for (let p = Math.max(1024, from || 8000); p <= 65535; p++) if (!used.has(p)) return p;
  return null;
}
function ptFreeInfo() {
  const el = $('#pf-free'), port = Number($('#pf-port').value), proto = $('#pf-proto').value;
  if (!$('#pf-port').value) { el.innerHTML = ''; return; }
  if (!Number.isInteger(port) || port < 1 || port > 65535) { el.innerHTML = status('crit', 'Porta non valida: da 1 a 65535'); return; }
  const e = PT.data.ports.find((x) => x.proto === proto && x.port === port);
  const target = proto === 'tcp' && PT.data.serves.find((s) => s.local_port === port);
  if (e && e.state === 'reserved') el.innerHTML = status('warn', `Già riservata a «${e.project}»`);
  else if (e) {
    const now = e.owners.filter((o) => o.running), names = (list) => list.map((o) => `«${o.name}»`).join(', ');
    el.innerHTML = status('warn', now.length || !e.owners.length ? `Già usata da ${names(now) || 'un processo'}`
      : `Assegnata a ${names(e.owners)}, ora fermo: se riparte la vuole`);
  }
  else if (target) el.innerHTML = status('warn', `Libera, ma ${shortUrl(target.url)} di Tailscale punta qui`);
  else el.innerHTML = status('good', port < 1024 ? 'Libera (sotto la 1024 il programma deve partire come root)' : 'Libera');
}

async function ptSubmit(ev) {
  ev.preventDefault(); $('#pf-err').textContent = '';
  const F = PT.form, it = F.item;
  const project = $('#pf-project').value.trim(), note = $('#pf-note').value.trim();
  // lo stesso nome rilevato in automatico non serve salvarlo: così segue i cambi del progetto
  const named = it && project === (it.auto_project || '') ? '' : project;
  let body;
  try {
    if (F.type === 'port') {
      if (F.mode === 'new') {
        const port = Number($('#pf-port').value);
        if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error('Indica una porta tra 1 e 65535');
        if (!project) throw new Error('Indica il nome del progetto');
        body = { key: `port:${$('#pf-proto').value}/${port}`, project, note, url: $('#pf-link').value.trim(), manual: true };
      } else {
        const manual = $('#pf-manual').checked;
        body = { key: it.key, project: manual ? project : named, note, url: $('#pf-link').value.trim(), manual, hidden: $('#pf-hidden').checked };
        if (manual && !project) throw new Error('Una porta riservata ha bisogno del nome del progetto');
      }
    } else if (F.manual) {
      const url = $('#pf-tsurl').value.trim();
      if (!url) throw new Error("Indica l'indirizzo del link");
      if (!project) throw new Error('Indica il nome del progetto');
      body = { key: 'ts:' + url, project, note, target: $('#pf-target').value.trim(), funnel: $('#pf-funnel').checked, manual: true,
        hidden: F.mode === 'edit' && $('#pf-hidden').checked };
    } else {
      body = { key: it.key, project: named, note, hidden: $('#pf-hidden').checked };
    }
    await api('/api/ports/user', { method: 'PUT', body });
    if (it && it.manual && it.key !== body.key) await api('/api/ports/user?key=' + encodeURIComponent(it.key), { method: 'DELETE' }).catch(() => {});
    $('#dlg-port').close(); toast('Salvato'); await loadPorts();
  } catch (e) { $('#pf-err').textContent = e.message; }
}

async function ptDelete() {
  const it = PT.form?.item;
  if (!it) return;
  const removable = !!$('#pf-del').dataset.removable;
  const ok = await confirmDialog(removable
    ? { title: 'Eliminare questa voce?', text: 'La voce inserita a mano viene cancellata.', danger: true, okLabel: 'Elimina' }
    : { title: 'Ripristinare i dati automatici?', text: 'Nome del progetto, nota e link scritti da te vengono dimenticati.', okLabel: 'Ripristina' });
  if (!ok) return;
  try {
    await api('/api/ports/user?key=' + encodeURIComponent(it.key), { method: 'DELETE' });
    $('#dlg-port').close(); toast(removable ? 'Eliminato' : 'Dati automatici ripristinati'); await loadPorts();
  } catch (e) { $('#pf-err').textContent = e.message; }
}

function ptToMonitor() {
  const it = PT.form?.item;
  if (!it) return;
  let preset;
  const name = (s) => s.slice(0, 40);
  if (it.key.startsWith('ts:')) {
    preset = isHttpUrl(it.url) ? { n: name(it.project || shortUrl(it.url)), k: 'http', t: it.url }
      : { n: name(it.project || 'Tailscale'), k: 'tcp', t: `${it.node_dns}:${it.port}` };
  } else {
    const host = it.scope.includes('all') || it.scope.includes('local') || !it.scope.length ? '127.0.0.1' : (it.addrs.find((a) => !isLoop(a)) || '127.0.0.1');
    const web = portLink(it) && !HTTPS_PORTS.has(it.port);
    preset = { n: name(`${it.project || 'Porta'} ${it.port}`), k: web ? 'http' : 'tcp', t: web ? `http://${urlHost(host)}:${it.port}` : `${urlHost(host)}:${it.port}` };
  }
  if (it.project && it.project !== 'Sistema') preset.g = it.project.slice(0, 40);    // stesso progetto anche nel Monitor
  $('#dlg-port').close();
  openCheckForm(preset);
}

function bindPorts() {
  $$('#pt-view button').forEach((b) => (b.onclick = () => { PT.view = b.dataset.v; store.set('ptview', PT.view); renderPorts(); }));
  let qt; $('#pt-q').oninput = (e) => { clearTimeout(qt); qt = setTimeout(() => { PT.q = e.target.value; renderPorts(); }, 150); };
  $('#pt-sys').checked = PT.sys;
  $('#pt-sys').onchange = (e) => { PT.sys = e.target.checked; store.set('ptsys', PT.sys); renderPorts(); };
  $('#pt-add').onclick = () => PT.data && ptOpenForm(PT.view === 'tailscale' ? 'ts' : 'port');
  $('#pt-free').onclick = () => PT.data && ptOpenForm('port', null, ptSuggest(8000, 'tcp'));
  const open = (e) => {
    if (e.target.closest('a, [data-copy]')) return;
    if (e.target.closest('#pt-show-hidden')) { PT.showHidden = !PT.showHidden; renderPorts(); return; }
    const el = e.target.closest('[data-pk], [data-sk]');
    const it = el && ptItem(el.dataset.pk || el.dataset.sk);
    if (it) ptOpenForm(it.key.startsWith('ts:') ? 'ts' : 'port', it);
  };
  $('#pt-body').onclick = open;
  $('#pt-body').onkeydown = (e) => { if ((e.key === 'Enter' || e.key === ' ') && e.target.matches('tr[data-pk]')) { e.preventDefault(); open(e); } };
  $$('#pf-type button').forEach((b) => (b.onclick = () => { PT.form.type = b.dataset.t; PT.form.manual = b.dataset.t === 'ts'; ptSyncForm(); }));
  $('#pf-port').oninput = ptFreeInfo; $('#pf-proto').onchange = ptFreeInfo;
  $('#pf-suggest').onclick = () => {
    const p = ptSuggest(Number($('#pf-port').value) || 8000, $('#pf-proto').value);
    if (p) { $('#pf-port').value = p; ptFreeInfo(); }
  };
  $('#pf-form').onsubmit = ptSubmit;
  $('#pf-cancel').onclick = () => $('#dlg-port').close();
  $('#pf-del').onclick = ptDelete;
  $('#pf-monitor').onclick = ptToMonitor;
  $('#pf-copy').onclick = () => { const it = PT.form?.item; if (it) copyText(it.key.startsWith('ts:') ? it.url : portLink(it)); };
  document.addEventListener('click', (e) => { const b = e.target.closest('[data-copy]'); if (b) copyText(b.dataset.copy); });
}

// ------------------------------------------------------------------ sistema
const ALERT_FIELDS = [
  ['temp_warn', 'Temperatura: avviso (°C)'], ['temp_crit', 'Temperatura: critica (°C)'],
  ['cpu_high', 'CPU alta (%)'], ['cpu_secs', 'CPU alta da almeno (secondi)'],
  ['mem_high', 'Memoria alta (%)'], ['disk_high', 'Disco quasi pieno (%)'],
];
const ALERT_FLAGS = [
  ['power_alerts', 'Avvisa su sotto-tensione e throttling'], ['container_alerts', 'Avvisa se un container si ferma'],
  ['monitor_alerts', 'Avvisa se un controllo del Monitor non risponde'], ['telegram', 'Invia gli avvisi anche su Telegram'], ['webhook', 'Invia gli avvisi anche al webhook'],
];
// episodi di carico dello Storico: soglie a parte, perché registrano senza avvisare
const EP_FIELDS = [['ep_cpu', 'CPU oltre (%)'], ['ep_mem', 'Memoria oltre (%)'], ['ep_minutes', 'Per almeno (minuti)']];

function fanRow(pi) {
  if (!pi.fan) return '';
  const f = pi.fan;
  return `<div class="row-line"><div class="top"><span>Ventola</span><span>${f.rpm ? `${n0.format(f.rpm)} giri/min` : status('good', 'Ferma')}${f.percent != null ? ` <span class="muted">${f.percent}%</span>` : ''}</span></div>${f.percent != null ? `<div class="bar"><span style="width:${f.percent}%;background:var(--s1)"></span></div>` : ''}</div>`;
}
function piRows(pi) {
  if (!pi.available) {
    return `<div class="muted">Stato di alimentazione non disponibile: il kernel non espone <code>get_throttled</code> su questo dispositivo.</div>${freqRow(pi)}${fanRow(pi)}`;
  }
  const f = pi.flags, line = (label, st) => `<div class="row-line"><div class="top"><span>${label}</span>${st}</div></div>`;
  const now = f.undervoltage ? status('crit', 'Sotto-tensione') : status('good', 'Regolare');
  if (pi.partial) return line('Tensione ora', now) + '<div class="muted">Throttling e storico dall\'avvio non sono disponibili su questo dispositivo.</div>' + freqRow(pi) + fanRow(pi);
  const past = f.undervoltage_past ? status('warn', 'Rilevata dall\'avvio') : status('good', 'Mai rilevata');
  const thr = f.throttled || f.freq_capped ? status('warn', 'Attivo') : status('good', 'Assente');
  const thrPast = f.throttled_past || f.freq_capped_past || f.temp_limit_past ? status('warn', 'Rilevato dall\'avvio') : status('good', 'Mai rilevato');
  return line('Tensione ora', now) + line('Tensione dall\'avvio', past) + line('Throttling ora', thr) + line('Throttling dall\'avvio', thrPast) + freqRow(pi) + fanRow(pi);
}
function freqRow(pi) {
  if (!pi.freq_mhz) return '';
  const pct = pi.freq_max_mhz ? pi.freq_mhz / pi.freq_max_mhz * 100 : 0;
  return `<div class="row-line"><div class="top"><span>Frequenza CPU</span><span>${n0.format(pi.freq_mhz)} MHz${pi.freq_max_mhz ? ` <span class="muted">su ${n0.format(pi.freq_max_mhz)}</span>` : ''}</span></div>
    ${pi.freq_max_mhz ? `<div class="bar"><span style="width:${pct}%;background:var(--s1)"></span></div>` : ''}</div>`;
}
const barCls = (p) => (p >= 90 ? 'crit' : p >= 80 ? 'hot' : '');

function forecastText(f) {
  if (!f) return 'Previsione disponibile dopo almeno 2 giorni di dati.';
  if (f.days_to_full == null) return `Lo spazio occupato è stabile (${n1.format(f.current)}%): al ritmo attuale il disco non si riempie.`;
  const when = f.days_to_full > 365 ? 'oltre un anno' : f.days_to_full > 60 ? `circa ${Math.round(f.days_to_full / 30)} mesi` : `${f.days_to_full} giorni`;
  return `Il disco cresce di circa ${n2.format(f.slope_per_day)}% al giorno: al ritmo attuale si riempie tra ${when}.`;
}

async function loadSystem() {
  const [d, st] = await Promise.all([api('/api/system'), api('/api/settings')]);
  S.info = d;
  $('#sys-info').innerHTML = `
    <dt>Modello</dt><dd>${esc(d.model)}</dd><dt>Nome host</dt><dd>${esc(d.hostname)}</dd><dt>Sistema</dt><dd>${esc(d.os)}</dd>
    <dt>Kernel</dt><dd>${esc(d.kernel)} (${esc(d.arch)})</dd><dt>Core</dt><dd>${d.cores}</dd><dt>Memoria</dt><dd>${bytes(d.mem_total)}</dd>
    <dt>Ultimo avvio</dt><dd>${fmtTime(d.boot_time)}</dd><dt>Versione dashboard</dt><dd>${esc(d.version)}</dd>`;
  $('#sys-pi').innerHTML = piRows(d.pi);
  $('#sys-disks').innerHTML = d.disks.map((x) => `<div class="row-line"><div class="top"><span>${esc(x.mount)} <span class="muted">${esc(x.device)}, ${esc(x.fstype)}</span></span><span>${bytes(x.used)} di ${bytes(x.total)}, ${n0.format(x.percent)}%</span></div>
    <div class="bar ${barCls(x.percent)}"><span style="width:${x.percent}%"></span></div></div>`).join('') || '<div class="muted">Nessun disco rilevato.</div>';
  $('#sys-forecast').textContent = forecastText(d.disk_forecast);
  $('#sys-net').innerHTML = d.interfaces.map((i) => `<div class="row-line"><div class="top"><span>${esc(i.name)}</span>${i.up ? status('good', 'Attiva') : status('off', 'Non attiva')}</div>
    <div class="muted">${i.ipv4.map(esc).join(', ') || 'Nessun indirizzo IPv4'}${i.mac ? `, ${esc(i.mac)}` : ''}${i.speed ? `, ${i.speed} Mbit/s` : ''}</div></div>`).join('') || '<div class="muted">Nessuna interfaccia.</div>';
  $('#sys-db').innerHTML = `<dt>Campioni recenti</dt><dd>${n0.format(d.db.metrics_raw)} (ogni 10 s, ultime ore)</dd>
    <dt>Campioni al minuto</dt><dd>${n0.format(d.db.metrics_1m)}</dd><dt>Eventi</dt><dd>${n0.format(d.db.events)}</dd>
    <dt>Dimensione database</dt><dd>${bytes(d.db.db_bytes)}</dd><dt>Conservazione</dt><dd>${d.retention_days} giorni</dd>`;
  $('#ret-days').textContent = d.retention_days;
  $('#btn-reboot').disabled = $('#btn-shutdown').disabled = !d.features.power || !d.features.docker;
  $('#dk-calc').disabled = !d.features.docker;
  $('#host').textContent = d.hostname; $('#model').textContent = d.model;

  const a = st.alerts; S.thresholds = a;
  if (!$('#alert-form').contains(document.activeElement)) {
    const num = ([k, l]) => `<div class="field"><label for="a-${k}">${l}</label><input type="number" inputmode="numeric" id="a-${k}" name="${k}" value="${a[k]}" step="1" required></div>`;
    const flag = ([k, l]) => `<label class="check switch"><input type="checkbox" name="${k}" ${a[k] ? 'checked' : ''} ${(k === 'telegram' && !st.telegram_configured) || (k === 'webhook' && !st.webhook_configured) ? 'disabled' : ''}><span class="track"></span><span>${l}</span></label>`;
    $('#alert-fields').innerHTML = ALERT_FIELDS.map(num).join('') + `<div style="grid-column:1/-1">${ALERT_FLAGS.map(flag).join('')}</div>`
      + `<div class="form-sub"><h3>Episodi di carico</h3><p class="muted small">Nello <a class="link" href="#storico">Storico</a>: CPU o memoria alte a lungo, con i processi che le causavano. Si registrano negli Eventi, senza avvisi.</p></div>`
      + EP_FIELDS.map(num).join('') + `<div style="grid-column:1/-1">${flag(['episodes', 'Registra gli episodi di carico'])}</div>`;
  }
  $('#tg-note').textContent = st.telegram_configured ? 'Telegram collegato' : 'Telegram non configurato';
  $('#tg-test').disabled = !st.telegram_configured;
  $('#wh-test').hidden = !st.webhook_configured;
}

async function saveAlerts(e) {
  e.preventDefault();
  const body = {};
  $$('#alert-form input').forEach((i) => { if (i.disabled) return; body[i.name] = i.type === 'checkbox' ? i.checked : Number(i.value); });
  try { const d = await api('/api/settings', { method: 'PUT', body }); S.thresholds = d.alerts; toast('Soglie salvate'); }
  catch (err) { toast(err.message, true); }
}

async function loadDockerUsage() {
  const body = $('#dk-body'); $('#dk-calc').disabled = true; body.innerHTML = '<p class="muted" style="margin:0">Calcolo in corso…</p>';
  try {
    const u = await api('/api/docker/usage');
    const line = (k, v, extra = '') => `<div class="row-item"><span>${k}</span><span>${v}${extra ? ` <span class="sub">${extra}</span>` : ''}</span></div>`;
    body.innerHTML = line('Immagini', bytes(u.images.size), `${u.images.count}, inutilizzate ${bytes(u.images.unused_size)}`)
      + line('Container', bytes(u.containers.size), `${u.containers.count}`) + line('Volumi', bytes(u.volumes.size), `${u.volumes.count}`)
      + line('Cache di build', bytes(u.build_cache.size), `recuperabile ${bytes(u.build_cache.reclaimable)}`)
      + `<div class="actions-row" style="margin-top:4px">
        ${u.images.dangling_count ? `<button class="btn sm" data-prune="images">Rimuovi immagini senza nome (${bytes(u.images.dangling_size)})</button>` : ''}
        ${u.build_cache.reclaimable ? `<button class="btn sm" data-prune="build_cache">Svuota cache di build (${bytes(u.build_cache.reclaimable)})</button>` : ''}</div>
        <p class="muted" style="margin:6px 0 0;font-size:12.5px">La pulizia non tocca container né volumi.</p>`;
  } catch (e) { body.innerHTML = `<p class="muted" style="margin:0">${esc(e.message)}</p>`; }
  $('#dk-calc').disabled = false;
}

async function prune(what) {
  const label = what === 'images' ? 'le immagini senza nome' : 'la cache di build';
  const ok = await confirmDialog({ title: `Rimuovere ${label}?`, text: 'Libera spazio sul disco. Non tocca container né volumi.', okLabel: 'Rimuovi' });
  if (!ok) return;
  try { const r = await api('/api/docker/prune', { method: 'POST', body: { what } }); toast(`Liberati ${bytes(r.reclaimed)}`); loadDockerUsage(); }
  catch (e) { toast(e.message, true); }
}

async function power(action) {
  const label = action === 'reboot' ? 'Riavviare' : 'Spegnere';
  const pw = await confirmDialog({ title: `${label} il Raspberry?`, text: action === 'reboot' ? 'La dashboard sarà irraggiungibile per un minuto circa.' : 'Per riaccenderlo servirà staccare e riattaccare l\'alimentazione.', danger: true, okLabel: label, password: true });
  if (pw === null) return;
  try { await api('/api/power', { method: 'POST', body: { action, password: pw } }); toast(action === 'reboot' ? 'Riavvio in corso…' : 'Spegnimento in corso…'); }
  catch (e) { toast(e.message, true); }
}

// ---- riepilogo su Telegram, ore silenziose e backup settimanale
const DAYS = ['Lunedì', 'Martedì', 'Mercoledì', 'Giovedì', 'Venerdì', 'Sabato', 'Domenica'];
const SCH = { data: null };
const MONTHS = ['gen', 'feb', 'mar', 'apr', 'mag', 'giu', 'lug', 'ago', 'set', 'ott', 'nov', 'dic'];
// orari già nell'ora del Raspberry (calcolati dal server): uguali anche se il browser è in un altro fuso
const fmtWhen = (x) => (x ? `${DAYS[x.wd].toLowerCase()} ${x.d} ${MONTHS[x.m - 1]} alle ${x.hm}` : '-');
const fmtPi = (x) => (x ? `${x.d} ${MONTHS[x.m - 1]} ${x.y}, ${x.hm}` : '-');

async function loadSchedule() {
  try { SCH.data = await api('/api/schedule'); renderSchedule(); } catch (e) { $('#bk-list').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
}

function syncSched() {
  const q = $('#sc-quiet');
  if (q) $$('#sched-form [data-quiet] input').forEach((i) => { i.disabled = !q.checked; });
}

function renderSchedule() {
  const d = SCH.data, s = d.settings;
  $('#sched-sub').textContent = `Ora del Raspberry ${d.local_time}, ${d.tz}`;
  if (!$('#sched-form').contains(document.activeElement)) {
    const opt = (v, l, cur) => `<option value="${v}" ${String(cur) === String(v) ? 'selected' : ''}>${l}</option>`;
    $('#sched-fields').innerHTML = `<div class="form-grid">
        <div class="field"><label for="sc-summary">Riepilogo su Telegram</label><select id="sc-summary" name="summary">${opt('off', 'Spento', s.summary)}${opt('daily', 'Ogni giorno', s.summary)}${opt('weekly', 'Ogni settimana', s.summary)}</select></div>
        <div class="field"><label for="sc-time">Alle</label><input type="time" id="sc-time" name="summary_time" value="${esc(s.summary_time)}" required></div>
        <div class="field"><label for="sc-day">Giorno del riepilogo settimanale e del backup</label><select id="sc-day" name="summary_day">${DAYS.map((n, i) => opt(i, n, s.summary_day)).join('')}</select></div>
      </div>
      <label class="switch"><input type="checkbox" name="backup" ${s.backup ? 'checked' : ''}><span class="track"></span><span>Backup settimanale del database, 5 minuti prima del riepilogo (si tengono per un anno)</span></label>
      <label class="switch"><input type="checkbox" name="quiet" id="sc-quiet" ${s.quiet ? 'checked' : ''}><span class="track"></span><span>Ore silenziose: passano solo gli avvisi critici, gli altri arrivano tutti insieme alla fine</span></label>
      <div class="form-grid" data-quiet>
        <div class="field"><label for="sc-qs">Dalle</label><input type="time" id="sc-qs" name="quiet_start" value="${esc(s.quiet_start)}"></div>
        <div class="field"><label for="sc-qe">Alle</label><input type="time" id="sc-qe" name="quiet_end" value="${esc(s.quiet_end)}"></div>
      </div>`;
    syncSched();
  }
  const info = [];
  info.push(s.summary === 'off' ? 'Riepilogo spento.' : `Prossimo riepilogo: ${fmtWhen(d.next.summary)}.${d.telegram || d.webhook ? '' : ' Telegram non è configurato: il riepilogo resta qui sotto e negli Eventi.'}`);
  info.push(s.backup ? `Prossimo backup: ${fmtWhen(d.next.backup)}.` : 'Backup automatico spento.');
  if (d.quiet_now) info.push('Ore silenziose in corso.');
  const bl = d.backup_last;
  const last = !bl ? '<span class="muted">Nessun backup ancora.</span>'
    : bl.ok ? status('good', `Ultimo backup ${fmtPi(bl.local)}, ${bytes(bl.size)}`) : status('crit', `Ultimo backup non riuscito (${fmtPi(bl.local)}): ${bl.error || 'errore'}`);
  const row = (b) => `<div class="row-item"><span class="nm">${fmtPi(b.local)} <span class="sub">${bytes(b.size)}</span></span><a class="btn sm" href="/api/backups/${encodeURIComponent(b.name)}" download>Scarica</a></div>`;
  const bk = d.backups;
  const sl = d.summary_last;
  $('#bk-list').innerHTML = `<p class="muted small" style="margin:0 0 10px">${info.map(esc).join(' ')}</p>
    <p style="margin:0 0 8px">${last}</p>
    ${bk.length ? `<div class="rows">${bk.slice(0, 3).map(row).join('')}</div>
      ${bk.length > 3 ? `<details class="adv"><summary>Tutti i backup (${bk.length})</summary><div class="rows">${bk.slice(3).map(row).join('')}</div></details>` : ''}` : ''}
    <p class="muted small" style="margin:10px 0 0">Cartella: <code>${esc(d.backup_dir)}</code> (sul Raspberry <code>./data/backups</code>, se non l'hai cambiata). Per ripristinarne uno: ferma la dashboard, scompattalo con <code>gunzip</code> e mettilo al posto di <code>data/metrics.db</code>.</p>
    ${sl ? `<details class="adv"><summary>Ultimo riepilogo (${fmtPi(sl.local)}${sl.sent.length ? `, inviato su ${esc(sl.sent.join(' e '))}` : ', non inviato'})</summary><pre class="sum-pre">${esc(sl.text)}</pre></details>` : ''}`;
}

async function saveSchedule(e) {
  e.preventDefault();
  const body = {};
  $$('#sched-form [name]').forEach((i) => { body[i.name] = i.type === 'checkbox' ? i.checked : i.name === 'summary_day' ? Number(i.value) : i.value; });
  try { await api('/api/settings', { method: 'PUT', body }); toast('Impostazioni salvate'); document.activeElement?.blur(); await loadSchedule(); }
  catch (err) { toast(err.message, true); }
}

async function sendSummary() {
  const b = $('#sum-send'); b.disabled = true;
  try {
    const r = await api('/api/summary/send', { method: 'POST' });
    toast(r.sent.length ? `Riepilogo inviato su ${r.sent.join(' e ')}` : 'Riepilogo pronto: Telegram non è configurato, lo trovi qui sotto');
  } catch (e) { toast(e.message, true); }
  b.disabled = false; loadSchedule();
}

async function backupNow() {
  const b = $('#bk-now'); b.disabled = true; b.textContent = 'Backup in corso…';
  try { const r = await api('/api/backups', { method: 'POST' }); toast(`Backup fatto: ${bytes(r.size)}, ${r.kept} conservati`); } catch (e) { toast(e.message, true); }
  b.disabled = false; b.textContent = 'Fai un backup ora'; loadSchedule();
}

// ------------------------------------------------------------------ eventi
let evLevel = '';
async function loadEvents() {
  const kind = $('#ev-kind').value;
  const d = await api(`/api/events?limit=300${evLevel ? '&level=' + evLevel : ''}${kind ? '&kind=' + kind : ''}`);
  const L = { crit: ['crit', 'Critico'], warn: ['warn', 'Avviso'], info: ['off', 'Info'] };
  const K = { alert: 'Soglie', container: 'Container', process: 'Processi', power: 'Alimentazione', auth: 'Accessi', system: 'Sistema', monitor: 'Monitor', load: 'Carico', update: 'Aggiornamenti', summary: 'Riepilogo' };
  $('#ev-body').innerHTML = d.events.length ? d.events.map((e) => `<tr><td>${fmtTime(e.ts, true)}</td><td>${status(...(L[e.level] || ['off', e.level]))}</td><td class="hide-sm">${esc(K[e.kind] || e.kind)}</td><td class="wrap">${esc(e.message)}</td></tr>`).join('')
    : `<tr><td colspan="4" class="empty">${evLevel || kind ? 'Nessun evento con questo filtro.' : 'Nessun evento registrato.'}</td></tr>`;
}

async function clearEvents() {
  const kind = $('#ev-kind').value;
  const filter = [evLevel && $(`#ev-filter [data-l="${evLevel}"]`).textContent, kind && `origine ${$('#ev-kind').selectedOptions[0].textContent}`].filter(Boolean);
  const ok = await confirmDialog({
    title: filter.length ? 'Cancellare gli eventi del filtro?' : 'Cancellare tutti gli eventi?',
    text: filter.length ? `Cancello solo gli eventi del filtro attuale (${filter.join(', ')}); gli altri restano.`
      : 'Il registro viene svuotato. Resta solo una riga che dice quando è stato svuotato. Gli episodi di carico dello Storico non vengono toccati.',
    danger: true, okLabel: 'Cancella',
  });
  if (!ok) return;
  const qs = new URLSearchParams();
  if (evLevel) qs.set('level', evLevel);
  if (kind) qs.set('kind', kind);
  try {
    const r = await api('/api/events' + (qs.toString() ? '?' + qs.toString() : ''), { method: 'DELETE' });
    toast(r.deleted === 1 ? 'Cancellato 1 evento' : `Cancellati ${r.deleted} eventi`);
  } catch (e) { toast(e.message, true); }
  loadEvents().catch(() => {});
}

// ------------------------------------------------------------------ collegamenti agli elementi
async function logout() { await api('/api/logout', { method: 'POST' }).catch(() => {}); location.href = '/login'; }

function bind() {
  $('#logout').onclick = logout; $('#logout2').onclick = logout;
  $('#tb-more').onclick = () => $('#dlg-more').showModal(); $('#more-close').onclick = () => $('#dlg-more').close();
  // chiude le finestre toccando lo sfondo
  $$('dialog.sheet').forEach((dlg) => dlg.addEventListener('click', (e) => {
    if (e.target !== dlg || dlg.id === 'dlg-confirm') return;
    const r = dlg.getBoundingClientRect();         // solo i tocchi fuori dal riquadro chiudono
    if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) dlg.close();
  }));
  $('#dlg-more').addEventListener('click', (e) => { if (e.target.closest('a')) $('#dlg-more').close(); });

  $$('#range button').forEach((b) => (b.onclick = () => {
    histRange = b.dataset.r; $$('#range button').forEach((x) => x.setAttribute('aria-pressed', String(x === b))); loadHistory().catch((e) => toast(e.message, true));
  }));
  $('#csv').onclick = downloadCsv;
  // 'toggle' non risale il DOM: si ascolta in cattura
  $('#ep-list').addEventListener('toggle', (e) => {
    const d = e.target.closest?.('details[data-ep]');
    if (d) { if (d.open) EP.open.add(+d.dataset.ep); else EP.open.delete(+d.dataset.ep); }
  }, true);
  $('#ep-list').onclick = (e) => { if (e.target.closest('#ep-more')) { EP.all = !EP.all; renderEpisodes(); } };

  $$('th [data-s]').forEach((b) => (b.onclick = () => { P.sort = b.dataset.s; $$('th [data-s]').forEach((x) => x.setAttribute('aria-pressed', String(x === b))); loadProcesses(); }));
  let qt; $('#p-q').oninput = (e) => { clearTimeout(qt); qt = setTimeout(() => { P.q = e.target.value; loadProcesses(); }, 250); };
  $('#p-group').checked = P.group;
  $('#p-group').onchange = (e) => { P.group = e.target.checked; store.set('pgroup', P.group); loadProcesses(); };
  const rowOpen = (e) => {
    const tr = e.target.closest('tr[data-pid], tr[data-group]'); if (!tr) return;
    if (tr.dataset.group) { P.group = false; $('#p-group').checked = false; store.set('pgroup', false); P.q = tr.dataset.group; $('#p-q').value = P.q; loadProcesses(); } else openProc(+tr.dataset.pid);
  };
  $('#p-body').onclick = rowOpen;
  $('#p-body').onkeydown = (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); rowOpen(e); } };
  $('#pd-close').onclick = () => $('#dlg-proc').close();
  $('#pd-actions').onclick = (e) => { const b = e.target.closest('[data-sig]'); if (b) procSignal(+$('#pd-actions').dataset.pid, $('#pd-actions').dataset.name, b.dataset.sig); };

  $$('#ctr-filter button').forEach((b) => (b.onclick = () => { CT.filter = b.dataset.f; store.set('cfilter', CT.filter); renderContainers(); }));
  $('#c-q').oninput = (e) => { CT.q = e.target.value; renderContainers(); };
  $('#c-startall').onclick = startAllStopped;
  $('#c-list').onclick = (e) => {
    const b = e.target.closest('[data-ca]'), g = e.target.closest('[data-ga]');
    if (b) { const a = b.dataset.ca; a === 'logs' ? openLogs(b.dataset.n) : a === 'details' ? openCtrDetails(b.dataset.n) : ctrAction(b.dataset.n, a); }
    else if (g) groupAction(g.dataset.g, g.dataset.ga);
  };
  $('#c-list').onchange = (e) => { const i = e.target.closest('[data-ar]'); if (i) setAutoRestart(i.dataset.ar, i.checked, i); };
  $('#cd-close').onclick = () => $('#dlg-ctr').close();
  for (const id of ['ov-ctr', 'k-ctr']) $('#' + id).onclick = (e) => { const b = e.target.closest('[data-ov-start]'); if (b) ctrAction(b.dataset.ovStart, 'start'); };
  $('#lg-refresh').onclick = loadLogs; $('#lg-tail').onchange = loadLogs; $('#lg-live').onchange = setLogLive;
  $('#lg-close').onclick = () => $('#dlg-logs').close();
  $('#dlg-logs').addEventListener('close', () => { clearInterval(logTimer); logTimer = null; });

  $('#chk-add').onclick = () => openCheckForm(); $('#chk-form').onsubmit = submitCheck; $('#chk-kind').onchange = syncKind;
  $('#chk-cancel').onclick = () => $('#dlg-check').close();
  document.addEventListener('click', (e) => {
    const p = e.target.closest('[data-preset]'); if (!p) return;
    const preset = PRESETS[+p.dataset.preset];
    if ($('#dlg-check').open) fillPreset(preset); else openCheckForm(preset);
  });
  $('#cdt-close').onclick = () => $('#dlg-chk').close();
  $('#dlg-chk').addEventListener('close', () => { if (cdtChart) { cdtChart.destroy(); cdtChart = null; } CHK.detailId = null; });
  $('#cdt-range').onclick = (e) => {
    const b = e.target.closest('button[data-h]'); if (!b) return;
    CHK.range = +b.dataset.h; for (const x of $$('#cdt-range button')) x.setAttribute('aria-pressed', String(x === b));
    renderCheckDetail(); loadCheckDetail();
  };
  $('#cdt-edit').onclick = () => { const c = CHK.data.find((x) => x.id === CHK.detailId); if (c) openCheckForm(null, c); };
  $('#cdt-dup').onclick = () => { const c = CHK.data.find((x) => x.id === CHK.detailId); if (c) { $('#dlg-chk').close(); openCheckForm(null, c, true); } };
  $('#cdt-pause').onclick = (e) => { const b = e.target.closest('[data-cdt-pause]'); if (b && CHK.detailId != null) pauseChecks([CHK.detailId], +b.dataset.cdtPause); };
  $$('#chk-filter button').forEach((b) => (b.onclick = () => { CHK.filter = b.dataset.f; store.set('chkfilter', CHK.filter); renderChecks(); }));
  $('#chk-q').oninput = (e) => { CHK.q = e.target.value; renderChecks(); };
  $('#chk-runall').onclick = runAllChecks;
  const idsOf = (s) => s.split(',').map(Number).filter(Boolean);
  $('#cdt-run').onclick = async () => { const b = $('#cdt-run'); b.disabled = true; await api(`/api/checks/${CHK.detailId}/run`, { method: 'POST' }).catch((x) => toast(x.message, true)); b.disabled = false; await loadChecks(); loadCheckDetail(); };
  $('#chk-list').onclick = async (e) => {
    const run = e.target.closest('[data-chk-run]'), del = e.target.closest('[data-chk-del]'), open = e.target.closest('[data-chk-open]');
    const resume = e.target.closest('[data-chk-resume]'), gresume = e.target.closest('[data-gresume]');
    if (resume) pauseChecks([+resume.dataset.chkResume], 0);
    if (gresume) pauseChecks(idsOf(gresume.dataset.gresume), 0);
    if (open) openCheckDetail(+open.dataset.chkOpen);
    if (run) { run.disabled = true; await api(`/api/checks/${run.dataset.chkRun}/run`, { method: 'POST' }).catch((x) => toast(x.message, true)); loadChecks(); }
    if (del) {
      const ok = await confirmDialog({ title: `Eliminare «${del.dataset.n}»?`, text: 'Il controllo e il suo storico verranno cancellati.', danger: true, okLabel: 'Elimina' });
      if (ok) { await api(`/api/checks/${del.dataset.chkDel}`, { method: 'DELETE' }).catch((x) => toast(x.message, true)); loadChecks(); }
    }
  };
  $('#chk-list').onchange = async (e) => {
    const sel = e.target.closest('[data-gpause]');
    if (sel) { const m = +sel.value; sel.value = ''; sel.blur(); if (m) pauseChecks(idsOf(sel.dataset.gpause), m); return; }
    const i = e.target.closest('[data-chk-en]'); if (!i) return;
    await api(`/api/checks/${i.dataset.chkEn}/enabled`, { method: 'POST', body: { enabled: i.checked } }).catch((x) => toast(x.message, true)); loadChecks();
  };

  bindPorts();
  $('#alert-form').onsubmit = saveAlerts;
  $('#wh-test').onclick = () => api('/api/settings/test-webhook', { method: 'POST' }).then(() => toast('Messaggio inviato')).catch((e) => toast(e.message, true));
  $('#tg-test').onclick = () => api('/api/settings/test-telegram', { method: 'POST' }).then(() => toast('Messaggio inviato')).catch((e) => toast(e.message, true));
  $('#btn-reboot').onclick = () => power('reboot'); $('#btn-shutdown').onclick = () => power('shutdown');
  $('#dk-calc').onclick = loadDockerUsage;
  $('#dk-body').onclick = (e) => { const b = e.target.closest('[data-prune]'); if (b) prune(b.dataset.prune); };

  $$('#ev-filter button').forEach((b) => (b.onclick = () => { evLevel = b.dataset.l; $$('#ev-filter button').forEach((x) => x.setAttribute('aria-pressed', String(x === b))); loadEvents(); }));
  $('#ev-kind').onchange = loadEvents;
  $('#ev-clear').onclick = clearEvents;

  // aggiornamenti dei progetti e di sistema
  document.addEventListener('click', (e) => { const b = e.target.closest('[data-upd-scan]'); if (b) updScan(b); });
  $('#c-list').addEventListener('click', (e) => { const b = e.target.closest('[data-upd]'); if (b) updOpen(b.dataset.upd); });
  $('#ud-go').onclick = updStart; $('#ud-last').onclick = updShowLast;
  $('#ud-close').onclick = () => $('#dlg-upd').close();
  $('#dlg-upd').addEventListener('close', () => { clearInterval(UPD.timer); UPD.timer = null; UPD.job = null; });
  // riepilogo, ore silenziose e backup
  $('#sched-form').onsubmit = saveSchedule;
  $('#sched-form').onchange = syncSched;
  $('#sum-send').onclick = sendSummary; $('#bk-now').onclick = backupNow;
  $('#k-full').onclick = toggleFullscreen;
  document.addEventListener('visibilitychange', () => { if (S.tab === 'schermo' && !document.hidden) requestWake(); });
  window.addEventListener('hashchange', route);
}

async function boot() {
  bind(); initLiveCharts();
  enter.storico = () => loadHistory().catch((e) => toast(e.message, true));
  enter.processi = () => loadProcesses().catch((e) => toast(e.message, true));
  enter.container = () => { loadContainers(); loadUpdates(); };
  enter.monitor = () => loadChecks();
  // i dati arrivano dal ciclo periodico (parte subito entrando nella sezione)
  enter.porte = () => { if (PT.data) renderPorts(); if (!CHK.loaded) loadChecks().then(renderPorts); };
  enter.sistema = () => { loadSystem().catch((e) => toast(e.message, true)); loadSchedule(); loadUpdates(); };
  enter.eventi = () => loadEvents().catch((e) => toast(e.message, true));
  enter.panoramica = () => { updateLiveCharts(); loadTop().catch(() => {}); };
  enter.schermo = () => { loadTop().catch(() => {}); };
  every(2000, '*', pollLive);
  every(60000, 'storico', loadHistory);
  every(3000, 'processi', loadProcesses);
  every(5000, 'container', () => loadContainers());
  every(10000, 'monitor', loadChecks);
  every(15000, 'porte', loadPorts);
  every(15000, 'sistema', loadSystem);
  every(30000, 'sistema', loadSchedule);
  every(30000, ['container', 'sistema'], loadUpdates);
  every(10000, 'eventi', loadEvents);
  every(5000, ['panoramica', 'schermo'], loadTop);
  every(15000, ['panoramica', 'schermo'], () => loadContainers(false));
  every(15000, ['panoramica', 'schermo'], loadChecks);
  every(30000, '*', () => { if (S.tab !== 'container') loadContainers(false); if (S.tab !== 'monitor') loadChecks(); });
  api('/api/settings').then((d) => { S.thresholds = d.alerts; }).catch(() => {});
  api('/api/system').then((d) => { S.info = d; $('#host').textContent = d.hostname; $('#model').textContent = d.model; $('#ret-days').textContent = d.retention_days; $('#k-host').textContent = d.hostname; }).catch(() => {});
  await seedLive();
  route();
  setInterval(loop, 500); loop();
}
boot();
