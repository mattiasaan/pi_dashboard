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
const TABS = ['panoramica', 'storico', 'processi', 'container', 'aggiornamenti', 'porte', 'monitor', 'sicurezza', 'dischi', 'sistema', 'eventi', 'schermo'];
const MORE_TABS = ['aggiornamenti', 'porte', 'monitor', 'sicurezza', 'dischi', 'sistema', 'eventi', 'schermo'];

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

// Sistema è divisa in parti: #sistema/avvisi apre direttamente quella giusta, senza indirizzo si torna all'ultima vista
const SYS_TABS = ['raspberry', 'avvisi', 'backup', 'accesso'];
function setSysTab(key, updateHash = true) {
  if (!SYS_TABS.includes(key)) key = 'raspberry';
  store.set('systab', key);
  $$('#sys-tabs button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.st === key)));
  $$('.sys-pane').forEach((p) => { p.hidden = p.dataset.pane !== key; });
  if (updateHash) history.replaceState(null, '', '#sistema/' + key);
}

function route() {
  const [h, sub] = location.hash.slice(1).split('/');
  const t = TABS.includes(h) ? h : 'panoramica';
  const was = S.tab;
  S.tab = t;
  if (t === 'sistema') setSysTab(SYS_TABS.includes(sub) ? sub : store.get('systab', 'raspberry'), false);
  TABS.forEach((n) => { $('#tab-' + n).hidden = n !== t; });
  $$('[data-tab]').forEach((a) => (a.dataset.tab === t ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current')));
  $('#tb-more').classList.toggle('on', MORE_TABS.includes(t));
  if ($('#dlg-more').open) $('#dlg-more').close();
  closeMenu();
  if (LAY.editing && LAY.editing !== t) layEdit(LAY.editing, false);
  document.body.classList.toggle('kiosk', t === 'schermo');
  if (t === 'schermo' && was !== 'schermo') kioskStart(); else if (was === 'schermo' && t !== 'schermo') kioskStop();
  tasks.forEach((x) => { if (!x.tabs || x.tabs.includes(t)) x.last = 0; });
  if (TABS.includes(t) && typeof enter[t] === 'function') enter[t]();
  if (S.last) renderLive(S.last);
  fillAll();                                  // le griglie nascoste non hanno colonne: si ricalcolano quando si vedono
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
    root.classList.toggle('many', d.cores.length > 8);     // tanti core: etichette corte, se no si sovrappongono
    root.innerHTML = d.cores.map((_, i) => `<div class="core"><div class="track"><div class="fill"></div></div><div class="pct"></div><div class="idx"><span class="w">Core </span>${i}</div></div>`).join('');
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
    ${c.is_self ? '' : `<button class="btn sm" data-ov-start="${esc(c.name)}" ${CT.busy.has(c.name) ? 'disabled' : ''}>Avvia</button>`}</div>`);
  // nello spazio che resta, quelli che stanno usando di più il Raspberry
  const busy = l.filter((c) => c.status === 'running').sort((a, b) => (b.cpu ?? -1) - (a.cpu ?? -1) || (b.mem_used ?? 0) - (a.mem_used ?? 0));
  for (const c of busy.slice(0, Math.max(0, max - rows.length))) {
    const right = c.health === 'unhealthy' ? status('crit', 'Non sano') : c.cpu != null || c.mem_used != null
      ? `${c.cpu == null ? '-' : n1.format(c.cpu) + '%'} <span class="sub">${c.mem_used == null ? '' : (c.mem_est ? '~' : '') + bytes(c.mem_used, 0)}</span>`
      : `<span class="sub">da ${esc(ctrSince(c))}</span>`;
    rows.push(`<div class="row-item"><span class="nm">${esc(c.name)}</span><span>${right}</span></div>`);
  }
  root.innerHTML = head + rows.join('') + (stopped.length > max ? `<div class="muted">e altri ${stopped.length - max} fermi…</div>` : '');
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
  const grid = $('#hist-grid');
  grid.innerHTML = HIST.map((h) => `
    <div class="panel lay-block" id="hp-${h.id}" data-block="${h.id}"><div class="panel-head"><h2>${h.title}</h2><div class="legend" id="lg-${h.id}"></div>
      <button class="icon-btn" type="button" data-big="${h.id}" aria-label="${h.title} a tutto schermo, con altre misure sovrapposte" title="A tutto schermo e sovrapponi"><svg class="ic"><use href="#i-expand"/></svg></button></div>
    <div class="muted" id="sum-${h.id}" style="font-size:12.5px;margin:-6px 0 8px;min-height:19px"></div>
    <div class="chart-box tall"><canvas id="h-${h.id}" role="img" aria-label="${h.title}"></canvas></div></div>`).join('');
  // episodi e grafici dei container fanno parte della stessa griglia: si spostano e si allargano come gli altri
  grid.prepend($('#ep-panel'));
  grid.append(...$('#ctr-hist').children);
  for (const h of HIST) {
    HCH[h.id] = makeChart($('#h-' + h.id), { series: h.series, yMax: h.yMax, yMin: h.yMin, yFmt: FMT[h.fmt], xFmt: (v) => xFmtRange(v), tipTitle: (v) => fmtTime(v, true) });
    if (h.series.length > 1) legend($('#lg-' + h.id), h.series);
  }
  applyLayout('storico');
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
  $('[data-block="ccpu"]').hidden = $('[data-block="cmem"]').hidden = !ctr;
  if (ctr) renderCtrHistory(ctr);
  fillRows($('#hist-grid'));
  if ($('#dlg-big').open) drawBig();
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
  // media dei valori noti; null se nell'intervallo non ce n'è nessuno (per esempio memoria non fornita da Docker)
  const avg = (a) => { const v = a.filter((x) => x != null); return v.length ? v.reduce((x, y) => x + y, 0) / v.length : null; };
  for (const [key, ch, id, fmt] of [['cpu', CCH.cpu, 'ccpu', (v) => `${n0.format(v)}% di un core`], ['mem', CCH.mem, 'cmem', (v) => bytes(v, 0)]]) {
    const top = names.map((n) => [n, avg(d.series[n][key])]).filter(([, v]) => v != null).sort((a, b) => b[1] - a[1]).slice(0, CPAL.length);
    const series = top.map(([n], i) => ({ label: n, color: CPAL[i] }));
    ch.data.datasets = series.map((sr) => ({ ...dataset(sr), data: withGaps(d.t, d.series[sr.label][key], d.bucket) }));
    ch.options.scales.x.min = now - RANGE_S[histRange]; ch.options.scales.x.max = now;
    ch.update('none');
    legend($('#lg-' + id), series);
    $('#sum-' + id).textContent = top.length
      ? `In media: ${top.slice(0, 3).map(([n, v]) => `${n} ${fmt(v)}`).join(', ')}${names.length > top.length ? ` (i ${top.length} più attivi su ${names.length})` : ''}`
      : names.length && key === 'mem' ? 'Memoria non disponibile in questo intervallo: Docker non la forniva. Ora la dashboard la stima dai processi di ogni container.'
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
  if (s && !s.episodes) { $('#ep-list').innerHTML = '<p class="muted" style="margin:0">La registrazione degli episodi è spenta: la riattivi in <a class="link" href="#sistema/avvisi">Sistema → Avvisi</a>.</p>'; return; }
  if (!l.length) {
    $('#ep-list').innerHTML = `<p class="muted" style="margin:0">Nessun episodio in questo intervallo. Viene registrato quando ${rule ? esc(rule) : 'CPU o memoria restano alte a lungo'}, con i processi che lo causavano. Soglie in <a class="link" href="#sistema/avvisi">Sistema → Avvisi</a>.</p>`;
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
const CT = { busy: new Set(), data: [], filter: store.get('cfilter', 'all'), q: '', loaded: false, error: null,
  view: store.get('cview', 'cards'), collapsed: new Set(store.get('ccollapsed', [])) };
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

// un container con qualcosa che non va: fermo con errore, non sano, in riavvio continuo
const ctrProblem = (c) => c.health === 'unhealthy' || c.status === 'restarting' || (isStopped(c) && (c.exit_code || c.oom_killed));
const ctrSince = (c) => {
  const started = parseISO(c.started_at), finished = parseISO(c.finished_at);
  return !isStopped(c) ? (started ? dur(Date.now() / 1000 - started) : '') : (finished ? dur(Date.now() / 1000 - finished) : 'mai avviato');
};
const ctrMenuBtn = (c) => `<button type="button" class="icon-btn" aria-haspopup="menu" aria-expanded="false" data-cmenu="${esc(c.name)}" aria-label="Altre azioni per ${esc(c.name)}" title="Altre azioni"><svg class="ic"><use href="#i-dots"/></svg></button>`;

// azioni a vista: una sola principale (Avvia se è fermo, Riavvia se gira), il log, e il resto nel menu «⋯»
function ctrMainActs(c) {
  const busy = CT.busy.has(c.name), n = esc(c.name);
  const main = c.is_self ? '' : isStopped(c)
    ? `<button class="btn sm primary" data-ca="start" data-n="${n}" ${busy ? 'disabled' : ''}>${busy ? 'Avvio…' : 'Avvia'}</button>`
    : `<button class="btn sm" data-ca="restart" data-n="${n}" ${busy ? 'disabled' : ''}>${busy ? 'Riavvio…' : 'Riavvia'}</button>`;
  return `${main}<button class="btn sm" data-ca="logs" data-n="${n}">Log</button>`;
}

function ctrTags(c) {
  const t = [];
  if (UPD.images.get(c.name)?.update) t.push('<span class="tag warn" title="Nel registro c\'è una versione più nuova di questa immagine">Immagine nuova</span>');
  if (c.autorestart) t.push('<span class="tag" title="Se si ferma senza che l\'abbia fermato la dashboard, riparte da solo">Riavvio automatico</span>');
  if (c.is_self) t.push('<span class="tag">Questa dashboard</span>');
  return t.join('');
}

// memoria di un container; «~» quando è stimata dai suoi processi perché Docker non la fornisce
const MEM_EST_TIP = 'Stima: somma della memoria dei processi del container. Docker non la fornisce: sul Raspberry succede '
  + 'quando il controller cgroup della memoria è spento (si accende con cgroup_enable=memory cgroup_memory=1 in /boot/firmware/cmdline.txt e un riavvio).';
function ctrMem(c, tag = 'span') {
  if (c.mem_used == null) return `<${tag}>-</${tag}>`;
  return c.mem_est ? `<${tag} title="${esc(MEM_EST_TIP)}">~${bytes(c.mem_used, 0)}</${tag}>` : `<${tag}>${bytes(c.mem_used, 0)}</${tag}>`;
}

function ctrCard(c) {
  const run = !isStopped(c), bad = ctrProblem(c);
  const since = ctrSince(c);
  const meta = [run ? (since ? `In esecuzione da ${since}` : 'In esecuzione') : since === 'mai avviato' ? 'Mai avviato' : `Fermo da ${since}`];
  if (c.ports.length) meta.push(`Porte: ${c.ports.map(ctrPortHTML).join(', ')}`);
  const lim = c.mem_limit || S.info?.mem_total;           // senza limite (o senza cgroup della memoria): la RAM del Raspberry
  const memPct = lim && c.mem_used != null ? Math.min(100, c.mem_used / lim * 100) : 0;
  const res = run ? `<div class="ctr-res">
      <div><div class="k"><span>CPU</span><b>${c.cpu == null ? '-' : n1.format(c.cpu) + '%'}</b></div><div class="bar"><span style="width:${Math.min(100, c.cpu || 0)}%;background:var(--s1)"></span></div></div>
      <div><div class="k"><span>Memoria</span>${ctrMem(c, 'b')}</div><div class="bar"><span style="width:${memPct}%"></span></div></div></div>` : '';
  const tags = ctrTags(c);
  return `<article class="panel ctr ${run ? '' : 'stopped'} ${bad ? 'down-bad' : ''}">
    <div class="ctr-top"><div><div class="ctr-name">${esc(c.name)}</div><div class="ctr-img">${esc(c.image)}</div></div>${ctrStatus(c)}</div>
    ${tags ? `<div class="tags">${tags}</div>` : ''}
    <div class="ctr-meta">${meta.map((m) => `<span>${m}</span>`).join('')}</div>${res}
    <div class="ctr-act">${ctrMainActs(c)}<span class="grow"></span>${ctrMenuBtn(c)}</div>
  </article>`;
}

function ctrRow(c) {
  const run = !isStopped(c);
  return `<tr class="${ctrProblem(c) ? 'bad' : ''} ${run ? '' : 'stopped'}">
    <td><div class="ctr-name">${esc(c.name)}</div><div class="ctr-img">${esc(c.image)}</div>
      <div class="show-sm">${ctrStatus(c)}${run && (c.cpu != null || c.mem_used != null) ? ` <span class="muted small">· CPU ${c.cpu == null ? '-' : n1.format(c.cpu) + '%'} · ${ctrMem(c)}</span>` : ''}</div>${ctrTags(c) ? `<div class="tags">${ctrTags(c)}</div>` : ''}</td>
    <td class="hide-sm">${ctrStatus(c)}</td>
    <td class="num hide-sm">${run && c.cpu != null ? n1.format(c.cpu) + '%' : '-'}</td>
    <td class="num hide-sm">${run ? ctrMem(c) : '-'}</td>
    <td class="hide-md muted">${ctrSince(c)}</td>
    <td class="hide-md">${c.ports.map(ctrPortHTML).join(', ') || '<span class="muted">-</span>'}</td>
    <td class="row-acts"><div>${ctrMainActs(c)}${ctrMenuBtn(c)}</div></td></tr>`;
}

function ctrGroupHead(k, items, showName = true) {
  const run = items.filter((c) => !isStopped(c)), gs = items.filter((c) => isStopped(c) && !c.is_self).length;
  const cpu = run.reduce((a, c) => a + (c.cpu || 0), 0), mem = run.reduce((a, c) => a + (c.mem_used || 0), 0);
  const probs = items.filter(ctrProblem).length, open = !CT.collapsed.has(k);
  return `<div class="group-head ctr-ghead">
    <button type="button" class="grp-toggle" data-gtoggle="${esc(k)}" aria-expanded="${open}"><svg class="ic chev"><use href="#i-chev"/></svg><h2>${showName ? (k ? esc(k) : 'Altri container') : 'Container'}</h2></button>
    <span class="sub">${run.length}/${items.length} in esecuzione${run.length ? ` · CPU ${n1.format(cpu)}% · RAM ${bytes(mem, 0)}` : ''}</span>
    ${probs ? status('crit', probs === 1 ? '1 con problemi' : `${probs} con problemi`) : ''}${k ? updTag(k) : ''}
    <div class="gact">${gs ? `<button class="btn sm" data-ga="start" data-g="${esc(k)}">Avvia i fermi (${gs})</button>` : ''}
      <button type="button" class="icon-btn" aria-haspopup="menu" aria-expanded="false" data-gmenu="${esc(k)}" aria-label="Altre azioni per ${k ? esc(k) : 'gli altri container'}" title="Altre azioni"><svg class="ic"><use href="#i-dots"/></svg></button></div>
  </div>`;
}

function renderContainers() {
  const all = CT.data, run = all.filter((c) => !isStopped(c)).length, stopped = all.length - run;
  $('#n-all').textContent = all.length; $('#n-run').textContent = run; $('#n-stop').textContent = stopped;
  $$('#ctr-filter button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.f === CT.filter)));
  $$('#c-view button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.v === CT.view)));
  const q = CT.q.toLowerCase();
  const list = all.filter((c) => (CT.filter === 'all' || (CT.filter === 'running') === !isStopped(c)) && (!q || `${c.name} ${c.image} ${c.project || ''}`.toLowerCase().includes(q)));
  const startable = all.filter((c) => isStopped(c) && !c.is_self);
  $('#c-startall').hidden = !startable.length; $('#c-startall').textContent = `Avvia tutti i fermi (${startable.length})`;
  const badge = all.length ? `${run}/${all.length}` : '';
  for (const el of [$('#nav-ctr')]) { el.textContent = badge; el.classList.toggle('bad', stopped > 0); }
  $('#tb-ctr').hidden = !stopped;
  $('#upd-bar').innerHTML = UPD.data?.count || UPD.data?.running?.length ? updBar() : '';
  if (!list.length) {
    $('#c-list').innerHTML = `<div class="panel empty">${all.length ? 'Nessun container corrisponde ai filtri.' : 'Nessun container trovato su questo Docker.'}</div>`;
    return;
  }
  const groups = new Map();
  for (const c of list) { const k = c.project || ''; if (!groups.has(k)) groups.set(k, []); groups.get(k).push(c); }
  const keys = [...groups.keys()].sort((a, b) => (a === '' ? 1 : b === '' ? -1 : a.localeCompare(b)));
  const showNames = keys.length > 1 || keys[0] !== '';
  if (CT.view === 'list') {
    $('#c-list').innerHTML = `<div class="panel flush ctr-table"><div class="tbl-wrap"><table>
      <thead><tr><th>Container</th><th class="hide-sm">Stato</th><th class="num hide-sm">CPU</th><th class="num hide-sm">Memoria</th><th class="hide-md">Da</th><th class="hide-md">Porte</th><th><span class="sr">Azioni</span></th></tr></thead>
      ${keys.map((k) => {
        const items = groups.get(k), open = !CT.collapsed.has(k);
        return `<tbody class="ctr-tb"><tr class="grp-row"><td colspan="7">${ctrGroupHead(k, items, showNames)}</td></tr>${open ? items.map(ctrRow).join('') : ''}</tbody>`;
      }).join('')}</table></div></div>`;
    return;
  }
  $('#c-list').innerHTML = keys.map((k) => {
    const items = groups.get(k), open = !CT.collapsed.has(k);
    return `<section class="ctr-group${open ? '' : ' collapsed'}">${ctrGroupHead(k, items, showNames)}${open ? `<div class="ctr-grid">${items.map(ctrCard).join('')}</div>` : ''}</section>`;
  }).join('');
}

function ctrMenu(btn, name) {
  const c = CT.data.find((x) => x.name === name);
  if (!c) return;
  const items = [{ label: 'Dettagli', act: 'details' }];
  if (!c.is_self) {
    items.push({ label: 'Riavvio automatico se si ferma', act: 'auto', checked: !!c.autorestart });
    items.push({ sep: true });
    if (!isStopped(c)) items.push({ label: 'Ferma', act: 'stop', danger: true });
    else items.push({ label: 'Rimuovi da Docker', act: 'remove', danger: true });
  }
  openMenu(btn, items, (act) => {
    if (act === 'details') openCtrDetails(name);
    else if (act === 'auto') setAutoRestart(name, !c.autorestart).then(renderContainers);
    else ctrAction(name, act);
  });
}

function groupMenu(btn, k) {
  const items = CT.data.filter((c) => (c.project || '') === k && !c.is_self);
  const gs = items.filter(isStopped).length, gr = items.length - gs;
  const menu = [];
  if (k) {
    menu.push({ label: 'Riavvia tutti', act: 'restart', disabled: !gr }, { label: `Avvia i fermi${gs ? ` (${gs})` : ''}`, act: 'start', disabled: !gs });
    if (UPD.data?.projects?.[k]) menu.push({ label: 'Aggiornamenti del progetto…', act: 'updates' });
    menu.push({ sep: true }, { label: 'Ferma tutti', act: 'stop', danger: true, disabled: !gr }, { label: 'Rimuovi i fermi', act: 'remove', danger: true, disabled: !gs });
  }
  menu.push({ sep: true }, { label: CT.collapsed.has(k) ? 'Espandi' : 'Comprimi', act: 'toggle' });
  openMenu(btn, menu.filter((m, i, a) => !(m.sep && (i === 0 || a[i - 1].sep))), (act) => {
    if (act === 'toggle') toggleGroup(k);
    else if (act === 'updates') { location.hash = '#aggiornamenti'; }
    else groupAction(k, act);
  });
}

function toggleGroup(k) {
  if (CT.collapsed.has(k)) CT.collapsed.delete(k); else CT.collapsed.add(k);
  store.set('ccollapsed', [...CT.collapsed]);
  renderContainers();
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

async function setAutoRestart(name, enabled, input = null) {
  try {
    await api(`/api/containers/${encodeURIComponent(name)}/autorestart`, { method: 'PUT', body: { enabled } });
    const c = CT.data.find((x) => x.name === name); if (c) c.autorestart = enabled;
    toast(enabled ? `${name}: ripartirà da solo se si ferma (fino a 3 volte in 10 minuti)` : `${name}: riavvio automatico disattivato`);
  } catch (e) { toast(e.message, true); if (input) input.checked = !enabled; }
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
const UPD = { data: null, loaded: false, images: new Map(), project: null, job: null, timer: null, follow: true };

async function loadUpdates() {
  try {
    UPD.data = await api('/api/updates');
    UPD.images = new Map(Object.values(UPD.data.projects).flatMap((p) => p.images.map((i) => [i.container, i])));
  } catch { UPD.data = null; UPD.images = new Map(); }
  UPD.loaded = true;
  const n = UPD.data ? UPD.data.count : 0;
  for (const el of [$('#nav-upd'), $('#more-upd')]) { el.textContent = n ? String(n) : ''; el.classList.toggle('bad', n > 0); }
  if (S.tab === 'container' && CT.loaded) renderContainers();
  if (S.tab === 'aggiornamenti') renderUpdatesPage();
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
function updBar(onPage = false) {
  const d = UPD.data;
  if (!d || d.error) return '';
  const run = d.running.length, n = d.count, sc = d.scan;
  const st = run ? status('warn', `Aggiornamento in corso: ${d.running.map((j) => j.target).join(', ')}`)
    : n ? status('warn', `${n} ${n === 1 ? 'progetto ha' : 'progetti hanno'} aggiornamenti: ${Object.values(d.projects).filter((p) => p.status?.available).map((p) => p.name).join(', ')}`)
      : sc.ts ? status('good', 'Progetti aggiornati') : status('off', 'Aggiornamenti non ancora controllati');
  const when = sc.running ? 'Controllo in corso…' : sc.ts ? `Ultimo controllo ${ago(sc.ts)}` : '';
  return `<div class="panel upd-bar">${st}<span class="muted small">${when}${sc.error ? ` · ${esc(sc.error)}` : ''}</span>
    <span class="grow"></span>${onPage ? `<button class="btn sm" type="button" data-upd-scan ${sc.running ? 'disabled' : ''}>Controlla ora</button>`
      : '<a class="btn sm" href="#aggiornamenti">Apri Aggiornamenti</a>'}</div>`;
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
  // il digest @sha256:… è lunghissimo: se ne mostrano i primi caratteri, il riferimento intero resta nel suggerimento
  const ref = String(i.ref || '').replace(/@sha256:([0-9a-f]{10})[0-9a-f]+/, '@sha256:$1…');
  return `<div class="img-row"><div class="img-top"><b>${esc(i.service || i.container)}</b><span>${st}</span></div>
    <div class="img-ref" title="${esc(i.ref)}">${esc(ref)}</div></div>`;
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

function chkCard(c, editing = false) {
  const o = c.opts || {}, live = chkActive(c), id = `c:${c.id}`;
  const tags = [certTag(c), o.slow_ms ? `<span class="tag" title="Diventa «Lento» oltre questa soglia">Lento oltre ${n0.format(o.slow_ms)} ms</span>` : '',
    o.notify === false ? '<span class="tag" title="I suoi avvisi restano negli Eventi ma non vanno su Telegram né al webhook">Avvisi silenziati</span>' : '',
    o.public ? '<span class="tag">Nella pagina di stato</span>' : ''].join('');
  const lay = ` lay-block${laySize('monitor', id) === 2 ? ' span2' : ''}${layHidden('monitor', id) ? ' lay-off' : ''}`;
  return `<article class="panel chk${c.paused ? ' paused' : ''}${lay}" data-block="${id}" ${editing ? 'draggable="true"' : ''}>${editing ? layCtl('monitor', id) : ''}
    <div class="top"><div><button type="button" class="nm lnk" data-chk-open="${c.id}">${esc(c.name)}</button><div class="tg" title="${esc(c.target)}">${esc(c.target)}</div><div class="tg2">${KIND_LABEL[kindOf(c)]}, ogni ${everyText(c.interval)}</div></div>${chkStatus(c)}</div>
    <div class="vals"><div><b>${c.ok && live && c.ms != null ? n0.format(c.ms) + ' ms' : '-'}</b><span>Risposta</span></div>
      <div><b>${c.uptime24h == null ? '-' : n1.format(c.uptime24h) + '%'}</b><span>Raggiungibile, 24 ore</span></div>
      <div><b>${c.uptime7d == null ? '-' : n1.format(c.uptime7d) + '%'}</b><span>Raggiungibile, 7 giorni</span></div></div>
    ${c.paused ? `<div class="muted">Fino alle ${untilText(c.paused_until)}: niente controlli né avvisi</div>` : ''}
    ${c.ok === false && c.err && !c.paused ? `<button type="button" class="chk-err" data-chk-open="${c.id}" title="Errore completo e diagnosi">
      <span>${esc(c.err)}</span><span class="link">Perché?</span></button>` : ''}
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
  if (LAY.drag) return;                     // mentre si trascina una scheda non si ridisegna niente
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
  // per progetto, nell'ordine scelto in «Personalizza» (all'inizio alfabetico, quelli senza progetto in fondo)
  const editing = LAY.editing === 'monitor', pf = layOf('monitor').options.problems_first !== false;
  const groups = new Map();
  for (const c of shown) { const g = chkGroup(c); if (!groups.has(g)) groups.set(g, []); groups.get(g).push(c); }
  const names = layOrder('monitor', [...groups.keys()].sort((a, b) => (!a) - (!b) || a.localeCompare(b, 'it')).map((g) => `g:${g}`)).map((x) => x.slice(2));
  const grouped = names.length > 1 || names[0] !== '';
  $('#chk-list').innerHTML = head + `<div class="grid lay-grid ${grouped ? 'lay3' : ''} chk-grid">${names.map((g) => {
    const byName = groups.get(g).sort((a, b) => a.name.localeCompare(b.name, 'it'));
    const ids = layOrder('monitor', byName.map((c) => `c:${c.id}`));
    let list = ids.map((id) => byName.find((c) => `c:${c.id}` === id));
    if (pf && !editing) list = list.sort((a, b) => chkRank(a) - chkRank(b));   // ordinamento stabile: i problemi salgono
    const gid = `g:${g}`, big = !grouped || laySize('monitor', gid) === 2;
    const cls = `chk-group lay-block${!grouped ? ' span-all' : big ? ' span2' : ''}${layHidden('monitor', gid) ? ' lay-off' : ''}`;
    return `<section class="${cls}" data-block="${esc(gid)}" ${editing && grouped ? 'draggable="true"' : ''}>${editing && grouped ? layCtl('monitor', gid) : ''}
      ${grouped ? chkGroupHead(g, list) : ''}<div class="grid ${!grouped ? 'g-cards' : big ? 'chk-stack two' : 'chk-stack'}">${list.map((c) => chkCard(c, editing)).join('')}</div></section>`;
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
  $('#cdt-err').innerHTML = errBoxHTML(c);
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
// la risposta del servizio, leggibile: il JSON viene indentato
function prettyBody(t) {
  try { return JSON.stringify(JSON.parse(t), null, 2); } catch { return t; }
}
function detailHTML(d) {
  if (!d) return '';
  const rows = [];
  if (d.status) rows.push(['Risposta', `HTTP ${d.status}${d.content_type ? `, ${d.content_type}` : ''}${d.server ? `, server ${d.server}` : ''}`]);
  if (d.redirects) rows.push(['Indirizzo finale', `${d.url} (dopo ${d.redirects} reindirizzamenti)`]);
  if (d.type && !d.status) rows.push(['Tipo di errore', `${d.type}${d.errno != null ? `, errno ${d.errno}` : ''}`]);
  return (rows.length ? `<dl class="kv err-kv">${rows.map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join('')}</dl>` : '')
    + (d.body ? `<details class="adv" open><summary>Cosa ha risposto il servizio</summary><pre class="err-body">${esc(prettyBody(d.body))}</pre></details>` : '');
}
function errBoxHTML(c) {
  if (c.ok === false && c.err && !c.paused) {
    return `<div class="err-box"><div class="err-title">${status(c.down ? 'crit' : 'warn', c.down ? 'Non raggiungibile' : 'Nessuna risposta')}
      <span class="muted small">${c.last ? `ultimo controllo ${ago(c.last)}` : ''}</span></div>
      <pre class="err-text">${esc(c.err)}</pre>
      ${c.hint ? `<p class="err-hint"><b>Cosa può essere.</b> ${esc(c.hint)}</p>` : ''}${detailHTML(c.detail)}</div>`;
  }
  if (c.slow && chkActive(c)) {
    return `<div class="err-box warn"><div class="err-title">${status('warn', 'Lento')}</div>
      <p class="err-hint">Risponde in ${n0.format(c.ms || 0)} ms, oltre la soglia di ${n0.format(c.opts?.slow_ms || 0)} ms. Guarda il grafico qui sotto per capire da quando.</p></div>`;
  }
  return '';
}

function diagHTML(d) {
  return `<div class="diag-sum ${d.ok ? 'ok' : 'bad'}">${d.ok ? status('good', 'Adesso funziona') : status('crit', 'Si ferma qui')}<p>${esc(d.summary)}</p></div>
    <ol class="diag-steps">${d.steps.map((x) => `<li class="${x.ok ? 'ok' : 'bad'}">
      <span class="diag-ic">${x.ok ? status('good', '') : status('crit', '')}</span>
      <div><b>${esc(x.name)}</b>${x.ms != null ? ` <span class="muted small">${n0.format(x.ms)} ms</span>` : ''}<div class="diag-text">${esc(x.text)}</div>
      ${!x.ok && x.hint && x.hint !== d.summary ? `<div class="muted small">${esc(x.hint)}</div>` : ''}
      ${x.data?.body ? `<details class="adv"><summary>Risposta del servizio</summary><pre class="err-body">${esc(prettyBody(x.data.body))}</pre></details>` : ''}</div></li>`).join('')}</ol>
    <p class="muted small" style="margin:6px 0 0">Diagnosi fatta dal Raspberry alle ${hhmm(d.ts, true)}.</p>`;
}

async function runDiagnosis() {
  const b = $('#cdt-diag'), out = $('#cdt-diag-out');
  b.disabled = true; b.textContent = 'Diagnosi in corso…';
  out.innerHTML = '<p class="muted small" style="margin:0">Controllo nome, connessione, certificato e risposta…</p>';
  try { out.innerHTML = diagHTML(await api(`/api/checks/${CHK.detailId}/diagnose`, { method: 'POST' })); }
  catch (e) { out.innerHTML = `<p class="err">${esc(e.message)}</p>`; }
  b.disabled = false; b.textContent = 'Rifai la diagnosi';
}

function openCheckDetail(id) {
  $('#cdt-diag-out').innerHTML = '<p class="muted small" style="margin:0">Controlla passo per passo nome, connessione, certificato e risposta, per capire dove si ferma.</p>';
  $('#cdt-diag').textContent = 'Fai la diagnosi';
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
  ['power_alerts', 'Sotto-tensione e throttling'], ['container_alerts', 'Un container si ferma'],
  ['monitor_alerts', 'Un controllo del Monitor non risponde'],
];
const ALERT_CHANNELS = [['telegram', 'Su Telegram'], ['webhook', 'Al webhook']];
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
  const num = ([k, l]) => `<div class="field"><label for="a-${k}">${l}</label><input type="number" inputmode="numeric" id="a-${k}" name="${k}" value="${a[k]}" step="1" required></div>`;
  const flag = ([k, l]) => {
    const off = (k === 'telegram' && !st.telegram_configured) || (k === 'webhook' && !st.webhook_configured);
    return `<label class="switch"><input type="checkbox" name="${k}" ${a[k] ? 'checked' : ''} ${off ? 'disabled' : ''}><span class="track"></span><span>${l}${off ? ' <span class="muted small">(non configurato)</span>' : ''}</span></label>`;
  };
  if (!$('#alert-form').contains(document.activeElement)) {
    $('#alert-fields').innerHTML = `<div class="form-grid keep2">${ALERT_FIELDS.map(num).join('')}</div>
      <h3 class="sub-h">Avvisa anche quando</h3><div class="switches">${ALERT_FLAGS.map(flag).join('')}</div>
      <h3 class="sub-h">Oltre che negli Eventi, gli avvisi arrivano</h3><div class="switches">${ALERT_CHANNELS.map(flag).join('')}</div>`;
  }
  if (!$('#ep-form').contains(document.activeElement)) {
    $('#ep-fields').innerHTML = `<p class="muted small" style="margin:0 0 12px">CPU o memoria alte a lungo, con i processi che le causavano: si vedono nello <a class="link" href="#storico">Storico</a> e negli Eventi, senza avvisi.</p>
      <div class="form-grid three">${EP_FIELDS.map(num).join('')}</div><div class="switches">${flag(['episodes', 'Registra gli episodi di carico'])}</div>`;
  }
  $('#tg-note').textContent = st.telegram_configured ? 'Telegram collegato' : 'Telegram non configurato';
  $('#tg-test').disabled = !st.telegram_configured;
  $('#wh-test').hidden = !st.webhook_configured;
}

// soglie e canali, oppure episodi di carico: ogni modulo salva solo i suoi campi
async function saveAlerts(e) {
  e.preventDefault();
  const body = {};
  $$('input', e.target).forEach((i) => { if (i.disabled) return; body[i.name] = i.type === 'checkbox' ? i.checked : Number(i.value); });
  try { const d = await api('/api/settings', { method: 'PUT', body }); S.thresholds = d.alerts; toast('Salvato'); document.activeElement?.blur(); }
  catch (err) { toast(err.message, true); }
}

async function loadDockerUsage() {
  const body = $('#dk-body'); $('#dk-calc').disabled = true; body.innerHTML = '<p class="muted" style="margin:0">Calcolo in corso…</p>';
  try {
    const u = await api('/api/docker/usage');
    const box = (k, v, sub) => `<div class="mini"><span>${k}</span><b>${v}</b><span class="sub">${sub}</span></div>`;
    const prunable = u.images.dangling_count || u.build_cache.reclaimable;
    body.innerHTML = `<div class="minis">${box('Immagini', bytes(u.images.size), `${u.images.count}, inutilizzate ${bytes(u.images.unused_size)}`)
      + box('Container', bytes(u.containers.size), `${u.containers.count}, file scritti dentro`) + box('Volumi', bytes(u.volumes.size), `${u.volumes.count}`)
      + box('Cache di build', bytes(u.build_cache.size), `recuperabile ${bytes(u.build_cache.reclaimable)}`)}</div>
      <div class="actions-row">
        ${u.images.dangling_count ? `<button class="btn sm" data-prune="images">Rimuovi immagini senza nome (${bytes(u.images.dangling_size)})</button>` : ''}
        ${u.build_cache.reclaimable ? `<button class="btn sm" data-prune="build_cache">Svuota cache di build (${bytes(u.build_cache.reclaimable)})</button>` : ''}
        <span class="muted small">${prunable ? 'La pulizia non tocca container né volumi.' : 'Niente da pulire: nessuna immagine senza nome né cache recuperabile.'}</span></div>`;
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
    $('#sched-fields').innerHTML = `<div class="form-grid three">
        <div class="field"><label for="sc-summary">Riepilogo su Telegram</label><select id="sc-summary" name="summary">${opt('off', 'Spento', s.summary)}${opt('daily', 'Ogni giorno', s.summary)}${opt('weekly', 'Ogni settimana', s.summary)}</select></div>
        <div class="field"><label for="sc-day">Giorno</label><select id="sc-day" name="summary_day">${DAYS.map((n, i) => opt(i, n, s.summary_day)).join('')}</select></div>
        <div class="field"><label for="sc-time">Alle</label><input type="time" id="sc-time" name="summary_time" value="${esc(s.summary_time)}" required></div>
      </div>
      <p class="muted small field-note">Il giorno vale per il riepilogo settimanale e per il backup, che parte 5 minuti prima.</p>
      <div class="switches"><label class="switch"><input type="checkbox" name="quiet" id="sc-quiet" ${s.quiet ? 'checked' : ''}><span class="track"></span><span>Ore silenziose: passano solo gli avvisi critici, gli altri arrivano tutti insieme alla fine</span></label></div>
      <div class="form-grid keep2" data-quiet>
        <div class="field"><label for="sc-qs">Dalle</label><input type="time" id="sc-qs" name="quiet_start" value="${esc(s.quiet_start)}"></div>
        <div class="field"><label for="sc-qe">Alle</label><input type="time" id="sc-qe" name="quiet_end" value="${esc(s.quiet_end)}"></div>
      </div>`;
    syncSched();
  }
  const info = [s.summary === 'off' ? 'Riepilogo spento.' : `Prossimo riepilogo: ${fmtWhen(d.next.summary)}.${d.telegram || d.webhook ? '' : ' Telegram non è configurato: il riepilogo resta qui sotto e negli Eventi.'}`];
  if (d.quiet_now) info.push('Ore silenziose in corso.');
  const sl = d.summary_last;
  $('#sum-info').innerHTML = `<p class="muted small" style="margin:0">${info.map(esc).join(' ')}</p>
    ${sl ? `<details class="adv"><summary>Ultimo riepilogo (${fmtPi(sl.local)}${sl.sent.length ? `, inviato su ${esc(sl.sent.join(' e '))}` : ', non inviato'})</summary><pre class="sum-pre">${esc(sl.text)}</pre></details>` : ''}`;

  $('#bk-set').innerHTML = `<div class="switches"><label class="switch"><input type="checkbox" id="bk-on" ${s.backup ? 'checked' : ''}><span class="track"></span><span>Backup automatico ogni settimana (si tengono per un anno)</span></label></div>
    <p class="muted small" style="margin:2px 0 12px">${s.backup ? `Prossimo: ${esc(fmtWhen(d.next.backup))}, 5 minuti prima del riepilogo, così il riepilogo ne riporta l'esito. Giorno e ora si scelgono in <a class="link" href="#sistema/avvisi">Avvisi</a>.` : 'Spento: si fanno solo a mano, con il pulsante qui sotto.'}</p>`;
  const bl = d.backup_last;
  const last = !bl ? '<span class="muted">Nessun backup ancora.</span>'
    : bl.ok ? status('good', `Ultimo backup ${fmtPi(bl.local)}, ${bytes(bl.size)}`) : status('crit', `Ultimo backup non riuscito (${fmtPi(bl.local)}): ${bl.error || 'errore'}`);
  const row = (b) => `<div class="row-item"><span class="nm">${fmtPi(b.local)} <span class="sub">${bytes(b.size)}</span></span><a class="btn sm" href="/api/backups/${encodeURIComponent(b.name)}" download>Scarica</a></div>`;
  const bk = d.backups;
  $('#bk-list').innerHTML = `<p style="margin:0 0 8px">${last}</p>
    ${bk.length ? `<div class="rows">${bk.slice(0, 3).map(row).join('')}</div>
      ${bk.length > 3 ? `<details class="adv"><summary>Tutti i backup (${bk.length})</summary><div class="rows">${bk.slice(3).map(row).join('')}</div></details>` : ''}` : ''}
    <details class="adv"><summary>Dove sono e come si ripristinano</summary><p class="muted small" style="margin:4px 0 0">Cartella: <code>${esc(d.backup_dir)}</code> (sul Raspberry <code>./data/backups</code>, se non l'hai cambiata). Per ripristinarne uno: ferma la dashboard, scompattalo con <code>gunzip</code> e mettilo al posto di <code>data/metrics.db</code>.</p></details>`;
}

async function setBackup(on) {
  try { await api('/api/settings', { method: 'PUT', body: { backup: on } }); toast(on ? 'Backup settimanale attivo' : 'Backup settimanale spento'); }
  catch (e) { toast(e.message, true); }
  loadSchedule();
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

// ---- accesso: verifica in due passaggi con Telegram e dispositivi ricordati
async function loadDevices() {
  let d;
  try { d = await api('/api/devices'); } catch (e) { $('#dev-body').innerHTML = `<p class="muted">${esc(e.message)}</p>`; return; }
  const st = !d.env ? status('off', 'Spenta dal file .env (TWOFA=false)') : !d.telegram ? status('off', 'Non disponibile: Telegram non è configurato')
    : d.active ? status('good', 'Verifica in due passaggi attiva') : status('warn', 'Verifica in due passaggi spenta');
  const row = (x) => `<div class="row-line"><div class="top"><span>${esc(x.name)}${x.current ? ' <span class="tag">questo dispositivo</span>' : ''}</span>
      <button class="btn sm danger" type="button" data-dev="${esc(x.id)}" data-n="${esc(x.name)}" data-cur="${x.current ? 1 : ''}">Revoca</button></div>
      <div class="muted small">IP ${esc(x.ip || '-')} · ultimo accesso ${ago(x.last_seen)} · ricordato fino al ${fmtTime(x.expires)}</div></div>`;
  $('#dev-body').innerHTML = `${d.weak_password ? `<div class="alert warn" style="margin-bottom:10px">${status('warn', 'Password corta')}<span>Chi è nella tua rete può provare a indovinarla. Usane una di almeno 12 caratteri: DASH_PASSWORD nel .env, poi docker compose up -d (chiude anche tutte le sessioni aperte).</span></div>` : ''}
    <p style="margin:0 0 6px">${st}</p>
    <p class="muted small" style="margin:0 0 10px">La prima volta che entri da un dispositivo nuovo, dopo la password arriva un codice sul Telegram della dashboard. Poi quel dispositivo resta ricordato per ${d.days} giorni (si cambia con TWOFA_REMEMBER_DAYS nel .env). Revocandolo esce subito.</p>
    ${d.available ? `<label class="switch"><input type="checkbox" id="dev-twofa" ${d.setting ? 'checked' : ''}><span class="track"></span><span>Chiedi il codice ai dispositivi nuovi</span></label>` : ''}
    <h3 class="sub-h">Dispositivi ricordati (${d.devices.length})</h3>
    ${d.devices.length ? `<div class="rows">${d.devices.map(row).join('')}</div>` : '<p class="muted small" style="margin:0">Nessuno, per ora.</p>'}`;
}

async function revokeSessions() {
  const ok = await confirmDialog({ title: 'Chiudere tutte le altre sessioni?', text: 'Tutti gli altri browser e dispositivi escono subito e devono rimettere la password. Questa sessione resta aperta.', danger: true, okLabel: 'Chiudi le altre' });
  if (!ok) return;
  try { await api('/api/sessions/revoke', { method: 'POST' }); toast('Tutte le altre sessioni sono state chiuse'); } catch (e) { toast(e.message, true); }
}

async function revokeDevice(b) {
  const cur = !!b.dataset.cur;
  const ok = await confirmDialog({ title: `Revocare «${b.dataset.n}»?`, text: cur ? 'È il dispositivo che stai usando: uscirai subito, e al prossimo accesso servirà di nuovo il codice Telegram.'
    : 'Esce subito dalla dashboard; al prossimo accesso servirà di nuovo il codice Telegram.', danger: true, okLabel: 'Revoca' });
  if (!ok) return;
  try { await api(`/api/devices/${encodeURIComponent(b.dataset.dev)}`, { method: 'DELETE' }); } catch (e) { toast(e.message, true); return; }
  if (cur) { location.href = '/login'; return; }
  toast('Dispositivo revocato'); loadDevices();
}

// ------------------------------------------------------------------ eventi
let evLevel = '';
async function loadEvents() {
  const kind = $('#ev-kind').value;
  const d = await api(`/api/events?limit=300${evLevel ? '&level=' + evLevel : ''}${kind ? '&kind=' + kind : ''}`);
  const L = { crit: ['crit', 'Critico'], warn: ['warn', 'Avviso'], info: ['off', 'Info'] };
  const K = { alert: 'Soglie', container: 'Container', process: 'Processi', power: 'Alimentazione', auth: 'Accessi', system: 'Sistema', monitor: 'Monitor', load: 'Carico', update: 'Aggiornamenti', summary: 'Riepilogo', security: 'Sicurezza', disk: 'Dischi', telegram: 'Telegram' };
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

// ------------------------------------------------------------------ menu «⋯» (azioni meno usate)
// items: [{ label, act, danger, checked, disabled, sep }]; onPick(act) quando ne scegli una
const MENU = { onPick: null, btn: null };
function openMenu(btn, items, onPick) {
  const m = $('#menu');
  if (!m.hidden && MENU.btn === btn) { closeMenu(); return; }
  MENU.onPick = onPick; MENU.btn = btn;
  m.innerHTML = items.map((it, i) => (it.sep ? '<div class="menu-sep" role="separator"></div>'
    : `<button type="button" role="menuitem${it.checked !== undefined ? 'checkbox' : ''}" ${it.checked !== undefined ? `aria-checked="${it.checked}"` : ''}
        class="menu-it${it.danger ? ' danger' : ''}" data-i="${i}" ${it.disabled ? 'disabled' : ''}>${it.checked !== undefined ? `<span class="menu-check">${it.checked ? '✓' : ''}</span>` : ''}${esc(it.label)}</button>`)).join('');
  m.hidden = false;
  btn.setAttribute('aria-expanded', 'true');
  const r = btn.getBoundingClientRect(), mw = m.offsetWidth, mh = m.offsetHeight;
  const left = Math.min(Math.max(8, r.right - mw), window.innerWidth - mw - 8);
  const top = r.bottom + mh + 8 > window.innerHeight && r.top - mh - 6 > 0 ? r.top - mh - 6 : r.bottom + 6;
  m.style.left = `${left + window.scrollX}px`; m.style.top = `${top + window.scrollY}px`;
  m.$items = items;
  m.querySelector('button:not([disabled])')?.focus();
}
function closeMenu() {
  const m = $('#menu');
  if (m.hidden) return;
  m.hidden = true;
  MENU.btn?.setAttribute('aria-expanded', 'false');
  MENU.btn?.focus?.({ preventScroll: true });
  MENU.btn = null;
}

// ------------------------------------------------------------------ personalizzazione delle pagine
// Ogni scheda ha un data-block: ordine, grandezza (1 = normale, 2 = larga) e schede nascoste sono salvati sul Raspberry,
// uguali su ogni dispositivo. Sul telefono c'è una colonna sola: lì conta solo l'ordine.
const LAY = { data: {}, editing: null, saveT: null, drag: null };
const LAY_DEFAULT_SIZE = { panoramica: { cores: 2, 'live-cpu': 2 }, storico: { episodes: 2 }, monitor: {} };
const LAY_FIXED = new Set(['tiles']);
const LAY_INFO = {
  panoramica: 'Trascina le schede (o usa le frecce) per cambiare l\'ordine, scegli 1x1 o 2x1 e nascondi quelle che non ti servono.',
  storico: 'Trascina i grafici (o usa le frecce), allarga a 2x1 quelli che vuoi vedere meglio, nascondi quelli che non ti servono.',
  monitor: 'Sposta progetti e controlli (trascinali o usa le frecce), allargali a 2x1, nascondi quelli che non ti servono.',
};

async function loadLayout() { try { LAY.data = await api('/api/layout'); } catch { LAY.data = {}; } }
const layOf = (page) => ({ order: [], size: {}, hidden: [], options: {}, ...(LAY.data[page] || {}) });
const laySize = (page, id) => layOf(page).size[id] ?? LAY_DEFAULT_SIZE[page]?.[id] ?? 1;
const layHidden = (page, id) => layOf(page).hidden.includes(id);
function layOrder(page, ids) {
  const pos = new Map(layOf(page).order.map((id, i) => [id, i]));
  return [...ids.filter((id) => pos.has(id)).sort((a, b) => pos.get(a) - pos.get(b)), ...ids.filter((id) => !pos.has(id))];
}

function layCtl(page, id, canSize = true) {
  const big = laySize(page, id) === 2, hid = layHidden(page, id);
  return `<div class="lay-ctl" data-lay-page="${page}" data-lay-id="${esc(id)}">
    <span class="lay-grip" title="Trascina per spostare" aria-hidden="true"><svg class="ic"><use href="#i-grip"/></svg></span>
    <button type="button" class="icon-btn" data-lay="up" aria-label="Sposta prima" title="Sposta prima">↑</button>
    <button type="button" class="icon-btn" data-lay="down" aria-label="Sposta dopo" title="Sposta dopo">↓</button>
    ${canSize ? `<button type="button" class="btn sm" data-lay="size" aria-label="Grandezza: ${big ? 'larga' : 'normale'}" title="Grandezza della scheda">${big ? '2x1' : '1x1'}</button>` : ''}
    <button type="button" class="btn sm" data-lay="hide">${hid ? 'Mostra' : 'Nascondi'}</button></div>`;
}

// pagine con le schede scritte nell'HTML (panoramica, storico)
function applyLayout(page) {
  const root = $(`[data-lay-root="${page}"]`);
  if (!root) return;
  const editing = LAY.editing === page;
  const blocks = new Map([...root.children].filter((el) => el.dataset.block).map((el) => [el.dataset.block, el]));
  for (const id of layOrder(page, [...blocks.keys()])) {
    const el = blocks.get(id);
    root.append(el);
    el.classList.toggle('span2', laySize(page, id) === 2 && !LAY_FIXED.has(id));
    el.classList.toggle('lay-off', layHidden(page, id));
    el.querySelector(':scope > .lay-ctl')?.remove();
    el.draggable = editing;
    if (editing) el.insertAdjacentHTML('afterbegin', layCtl(page, id, !LAY_FIXED.has(id)));
  }
  fillRows(root);
}

// Righe rimaste a metà (schede nascoste, numero dispari, una 2x1 che non entra): la scheda prima del vuoto si allarga
// fino al bordo, così non restano buchi. Simula il posizionamento del CSS (grid-auto-flow: row dense) con le colonne
// di adesso, quindi va ricalcolato quando cambia la larghezza. In «Personalizza» si vedono le grandezze vere.
function fillRows(root) {
  if (!root) return;
  const blocks = [...root.children].filter((el) => el.dataset.block);
  blocks.forEach((el) => { el.style.gridColumn = ''; });
  if (LAY.editing) return;
  const cols = getComputedStyle(root).gridTemplateColumns.split(' ').filter(Boolean).length;
  if (cols < 2) return;                       // telefono (una colonna) o sezione nascosta
  const grid = [], placed = [];
  for (const el of blocks) {
    if (el.hidden || getComputedStyle(el).display === 'none') continue;
    const span = el.classList.contains('span-all') ? cols : Math.min(cols, el.classList.contains('span2') ? 2 : 1);
    let r = 0, c = 0;
    for (;; r++) {
      grid[r] ||= Array(cols).fill(null);
      for (c = 0; c + span <= cols && grid[r].slice(c, c + span).some(Boolean); c++);
      if (c + span <= cols) break;
    }
    const it = { el, span, base: span };
    for (let i = 0; i < span; i++) grid[r][c + i] = it;
    placed.push(it);
  }
  for (const row of grid) for (let c = 1; c < cols; c++) if (!row[c] && row[c - 1]) { row[c - 1].span++; row[c] = row[c - 1]; }
  for (const it of placed) if (it.span !== it.base) it.el.style.gridColumn = `span ${it.span}`;
}
const fillAll = () => { fillRows($('#ov-grid')); fillRows($('#hist-grid')); };

function layRefresh(page) { if (page === 'monitor') renderChecks(); else applyLayout(page); }

function layEdit(page, on) {
  LAY.editing = on ? page : null;
  document.body.classList.toggle('lay-editing', !!on);
  for (const b of $$('[data-lay-bar]')) { b.hidden = !(on && b.dataset.layBar === page); if (b.hidden) b.innerHTML = ''; }
  $$('[data-lay-edit]').forEach((b) => b.setAttribute('aria-pressed', String(!!on && b.dataset.layEdit === page)));
  if (on) {
    const pf = layOf('monitor').options.problems_first !== false;
    $(`[data-lay-bar="${page}"]`).innerHTML = `<span>${LAY_INFO[page]}</span>
      ${page === 'monitor' ? `<label class="switch"><input type="checkbox" data-lay-opt="problems_first" ${pf ? 'checked' : ''}><span class="track"></span><span>Fuori da qui, problemi sempre in cima</span></label>` : ''}
      <span class="grow"></span><button class="btn sm" type="button" data-lay-reset="${page}">Ripristina</button><button class="btn sm primary" type="button" data-lay-done>Fine</button>`;
  }
  layRefresh(page);
}

function layMutate(page, fn) {
  const L = layOf(page);
  fn(L);
  LAY.data[page] = L;
  clearTimeout(LAY.saveT);
  LAY.saveT = setTimeout(() => api('/api/layout', { method: 'PUT', body: { page, ...L } }).catch((e) => toast(e.message, true)), 400);
}
function layCapture(page) {
  const root = page === 'monitor' ? $('#chk-list') : $(`[data-lay-root="${page}"]`);
  return [...root.querySelectorAll('[data-block]')].map((el) => el.dataset.block);
}

function bindLayout() {
  document.addEventListener('click', async (e) => {
    const ed = e.target.closest('[data-lay-edit]');
    if (ed) { layEdit(ed.dataset.layEdit, LAY.editing !== ed.dataset.layEdit); return; }
    if (e.target.closest('[data-lay-done]')) { layEdit(LAY.editing, false); toast('Disposizione salvata'); return; }
    const rs = e.target.closest('[data-lay-reset]');
    if (rs) {
      const page = rs.dataset.layReset;
      const ok = await confirmDialog({ title: 'Ripristinare la disposizione?', text: 'Ordine, grandezze e schede nascoste tornano come all\'inizio, su tutti i dispositivi.', okLabel: 'Ripristina' });
      if (!ok) return;
      try { LAY.data = await api(`/api/layout/${page}`, { method: 'DELETE' }); } catch (err) { toast(err.message, true); }
      layEdit(page, true);
      return;
    }
    const b = e.target.closest('[data-lay]');
    if (!b) return;
    const ctl = b.closest('.lay-ctl'), page = ctl.dataset.layPage, id = ctl.dataset.layId, block = ctl.closest('[data-block]');
    const act = b.dataset.lay;
    if (act === 'up' || act === 'down') {
      const sib = [...block.parentElement.children].filter((el) => el.dataset.block);
      const t = sib[sib.indexOf(block) + (act === 'up' ? -1 : 1)];
      if (!t) return;
      if (act === 'up') t.before(block); else t.after(block);
      layMutate(page, (L) => { L.order = layCapture(page); });
    } else if (act === 'size') {
      layMutate(page, (L) => { L.size = { ...L.size, [id]: laySize(page, id) === 2 ? 1 : 2 }; });
    } else if (act === 'hide') {
      layMutate(page, (L) => { L.hidden = L.hidden.includes(id) ? L.hidden.filter((x) => x !== id) : [...L.hidden, id]; });
    }
    layRefresh(page);
    $(`.lay-ctl[data-lay-id="${CSS.escape(id)}"] [data-lay="${act}"]`)?.focus();
  });
  document.addEventListener('change', (e) => {
    const o = e.target.closest('[data-lay-opt]');
    if (o) { layMutate('monitor', (L) => { L.options = { ...L.options, [o.dataset.layOpt]: o.checked }; }); }
  });
  // trascinamento (mouse): solo tra schede dello stesso contenitore
  document.addEventListener('dragstart', (e) => {
    if (!LAY.editing) return;
    const b = e.target.closest?.('[data-block]');
    if (!b || !b.draggable) return;
    LAY.drag = b; b.classList.add('dragging');
    e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', b.dataset.block);
  });
  document.addEventListener('dragover', (e) => {
    const d = LAY.drag;
    if (!d) return;
    const t = e.target.closest?.('[data-block]');
    if (!t || t === d || t.parentElement !== d.parentElement) return;
    e.preventDefault();
    const r = t.getBoundingClientRect();
    const after = e.clientY > r.top + r.height * 0.6 || (e.clientY > r.top + r.height * 0.4 && e.clientX > r.left + r.width / 2);
    if (after) { if (t.nextElementSibling !== d) t.after(d); } else if (t.previousElementSibling !== d) t.before(d);
  });
  document.addEventListener('drop', (e) => { if (LAY.drag) e.preventDefault(); });
  document.addEventListener('dragend', () => {
    const d = LAY.drag;
    if (!d) return;
    d.classList.remove('dragging'); LAY.drag = null;
    const page = LAY.editing;
    layMutate(page, (L) => { L.order = layCapture(page); });
    layRefresh(page);
  });
}

// ------------------------------------------------------------------ storico: grafico grande con misure sovrapposte
const METRICS = [
  { k: 'cpu', label: 'CPU', unit: 'pct', color: C.s1 }, { k: 'mem', label: 'RAM', unit: 'pct', color: C.s3 },
  { k: 'swap', label: 'Swap', unit: 'pct', color: C.s4 }, { k: 'disk', label: 'Disco usato', unit: 'pct', color: '#a3a29a' },
  { k: 'temp', label: 'Temperatura', unit: 'temp', color: C.s2 }, { k: 'fan_rpm', label: 'Ventola', unit: 'rpm', color: '#4fb3c8' },
  { k: 'net_rx', label: 'Rete in ingresso', unit: 'rate', color: '#8b7cf6' }, { k: 'net_tx', label: 'Rete in uscita', unit: 'rate', color: '#d0609b' },
  { k: 'disk_r', label: 'Lettura disco', unit: 'rate', color: '#6fd0ab' }, { k: 'disk_w', label: 'Scrittura disco', unit: 'rate', color: '#f08a5d' },
  { k: 'load1', label: 'Carico', unit: 'num', color: C.s7 }, { k: 'freq', label: 'Frequenza', unit: 'mhz', color: '#c9b458' },
];
const UNIT_NAME = { pct: '%', temp: '°C', rpm: 'giri/min', rate: 'byte/s', num: 'carico', mhz: 'MHz' };
const BIG = { sel: [], chart: null };

function openBig(id) {
  const h = HIST.find((x) => x.id === id);
  if (!h) return;
  BIG.sel = h.series.map((s) => s.k);
  $('#big-title').textContent = h.title;
  renderBigChips();
  $('#dlg-big').showModal();
  drawBig();
}
function renderBigChips() {
  $$('#big-range button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.r === histRange)));
  $('#big-chips').innerHTML = '<span class="muted small">Sovrapponi:</span>' + METRICS.map((m) => `<button type="button" class="chip big-chip" data-mk="${m.k}" aria-pressed="${BIG.sel.includes(m.k)}"><i style="background:${m.color}"></i>${m.label}</button>`).join('');
}
function drawBig() {
  if (!histData) return;
  const s = histData.series, now = Date.now() / 1000;
  const sel = METRICS.filter((m) => BIG.sel.includes(m.k));
  const units = [...new Set(sel.map((m) => m.unit))];
  const scales = { x: { type: 'linear', min: now - RANGE_S[histRange], max: now, grid: { display: false }, border: { color: C.axis },
    ticks: { color: C.muted, maxTicksLimit: isPhone() ? 4 : 9, maxRotation: 0, callback: (v) => xFmtRange(v) } } };
  // una scala per unità: le prime due si vedono (sinistra e destra), le altre restano invisibili ma corrette
  units.forEach((u, i) => {
    scales['y_' + u] = { position: i % 2 ? 'right' : 'left', display: i < 2, beginAtZero: u !== 'temp', suggestedMax: u === 'pct' ? 100 : undefined,
      grid: { color: C.grid, drawOnChartArea: i === 0 }, border: { display: false }, ticks: { color: C.muted, maxTicksLimit: 6, callback: (v) => FMT[u](v) } };
  });
  const datasets = sel.map((m) => ({ ...dataset({ label: m.label, color: m.color }), yAxisID: 'y_' + m.unit, $unit: m.unit,
    data: withGaps(s.t, s[m.k] || [], histData.bucket) }));
  if (BIG.chart) BIG.chart.destroy();
  BIG.chart = new Chart($('#big-canvas'), {
    type: 'line', plugins: [crosshair, bands], data: { datasets },
    options: { animation: false, responsive: true, maintainAspectRatio: false, interaction: { mode: 'index', intersect: false }, scales,
      plugins: { legend: { display: false }, tooltip: { backgroundColor: '#222221', borderColor: 'rgba(255,255,255,.12)', borderWidth: 1, padding: 10, boxPadding: 4,
        titleColor: C.muted, bodyColor: '#f0efec', usePointStyle: true,
        callbacks: { title: (it) => (it.length ? fmtTime(it[0].parsed.x, true) : ''), label: (c) => ` ${c.dataset.label}: ${FMT[c.dataset.$unit](c.parsed.y, true)}`,
          labelColor: (c) => ({ borderColor: c.dataset.borderColor, backgroundColor: c.dataset.borderColor, borderRadius: 5 }) } } } },
  });
  BIG.chart.$bands = EP.data.filter((e) => BIG.sel.includes(e.kind)).map((e) => ({ from: e.start, to: e.end ?? now }));
  BIG.chart.update('none');
  $('#big-note').textContent = !sel.length ? 'Scegli almeno una misura qui sopra.'
    : units.length > 2 ? `Scale a sinistra e a destra: ${units.slice(0, 2).map((u) => UNIT_NAME[u]).join(' e ')}. Le altre misure hanno una scala propria non disegnata: passa sopra al grafico per leggere i valori veri.`
      : 'Passa sopra al grafico per leggere i valori. Le fasce arancioni sono gli episodi di carico.';
}

// ------------------------------------------------------------------ pagina Aggiornamenti: azioni precise e il loro log
const UPP = { job: null, timer: null, filter: '', follow: true, wasRunning: false, imgsOpen: new Set() };   // imgsOpen: elenchi aperti, restano aperti agli aggiornamenti
const ACT_SHORT = { fetch: 'Novità', pull: 'git pull', images: 'Scarica immagini', build: 'Ricostruisci', up: 'Applica e riavvia', restart: 'Riavvia', full: 'Aggiorna tutto' };
const ACT_HELP = {
  fetch: 'Scarica le informazioni dal repository e mostra i commit in arrivo, senza cambiare niente.',
  pull: 'Porta il codice all\'ultima versione (git pull). I container non cambiano finché non applichi.',
  images: 'Scarica le versioni nuove delle immagini (docker compose pull). I container non cambiano finché non applichi.',
  build: 'Ricostruisce le immagini del progetto dal codice (docker compose build --pull).',
  up: 'Ricrea i container che hanno immagini o configurazione nuove (docker compose up -d).',
  restart: 'Riavvia tutti i container del progetto così come sono (docker compose restart).',
  full: 'git pull, poi docker compose pull, poi docker compose up -d --build.',
};

function renderUpdatesPage() {
  const d = UPD.data;
  $('#up-bar').innerHTML = updBar(true);
  if (!UPD.loaded) return;
  if (!d) { $('#up-projects').innerHTML = '<div class="panel empty">Per gli aggiornamenti serve Docker (DOCKER_ENABLED=true).</div>'; renderApt(); return; }
  if (d.error) { $('#up-projects').innerHTML = `<div class="panel empty">${esc(d.error)}</div>`; renderApt(); return; }
  const projs = Object.values(d.projects).filter((p) => p.name)
    .sort((a, b) => (b.status?.available ? 1 : 0) - (a.status?.available ? 1 : 0) || a.name.localeCompare(b.name, 'it'));
  const loose = d.projects[''];
  $('#up-projects').innerHTML = (projs.map(upCard).join('') || '<div class="panel empty">Nessun progetto Docker Compose trovato.</div>')
    + (loose ? `<p class="muted small up-loose">Container senza Docker Compose (${loose.containers.map(esc).join(', ')}): ${loose.images.filter((i) => i.update).length ? 'ci sono immagini nuove, ma ' : ''}si aggiornano solo a mano.</p>` : '');
  const sel = $('#up-filter'), cur = UPP.filter;
  sel.innerHTML = '<option value="">Tutti i progetti</option>' + projs.map((p) => `<option value="${esc(p.name)}" ${p.name === cur ? 'selected' : ''}>${esc(p.name)}</option>`).join('');
  renderJobs();
  renderApt();
}

function upCard(p) {
  const run = updRunning(p.name), st = p.status || {}, g = st.git;
  const code = !p.git ? 'non è un repository git' : !g ? 'da controllare' : g.error ? `non verificabile (${g.error})` : g.behind ? `ramo ${g.branch}, ci sono commit nuovi` : `ramo ${g.branch}, aggiornato`;
  const newImgs = p.images.filter((i) => i.update).length;
  const acts = Object.keys(d_actions()).filter((a) => p.git || !['fetch', 'pull'].includes(a));
  const head = run ? status('warn', `${ACT_SHORT[run.action] || 'Azione'} in corso…`) : st.available ? status('warn', 'Aggiornamento disponibile') : g || p.images.length ? status('good', 'Aggiornato') : status('off', 'Da controllare');
  return `<article class="panel up-card${st.available ? ' has-upd' : ''}" id="up-${esc(p.name)}">
    <div class="up-top"><div class="up-name"><h2>${esc(p.name)}</h2><div class="muted small" title="${esc(p.config_files.join(', '))}">${esc(p.working_dir)}</div></div>${head}</div>
    <dl class="up-facts"><dt>Codice</dt><dd>${g?.behind ? status('warn', code) : esc(code)}</dd>
      <dt>Immagini</dt><dd>${!p.images.length ? '-' : `<details class="imgs"${UPP.imgsOpen.has(p.name) ? ' open' : ''} data-imgs="${esc(p.name)}">
        <summary>${newImgs ? status('warn', newImgs === 1 ? '1 immagine nuova' : `${newImgs} immagini nuove`) : '<span>nessuna novità</span>'}
          <span class="imgs-more">${p.images.length === 1 ? '1 immagine' : `${p.images.length} immagini`}<svg class="ic"><use href="#i-chev"/></svg></span></summary>
        <div class="img-list">${p.images.map(imgLine).join('')}</div></details>`}</dd>
      ${p.last ? `<dt>Ultima azione</dt><dd><button type="button" class="linkbtn" data-job="${esc(p.last.name)}">${esc(ACT_SHORT[p.last.action] || p.last.action)}, ${fmtTime(p.last.ended || p.last.started)}</button> ${p.last.ok ? status('good', 'riuscita') : status('crit', 'fallita')}</dd>` : ''}</dl>
    ${p.updatable ? `<div class="up-acts">${acts.map((a) => `<button type="button" class="btn sm${a === 'full' && st.available ? ' primary' : ''}" data-up-act="${a}" data-up-p="${esc(p.name)}" ${run ? 'disabled' : ''} title="${esc(ACT_HELP[a])}">${ACT_SHORT[a]}</button>`).join('')}</div>`
      : `<p class="muted small" style="margin:8px 0 0">${esc(p.why || '')}</p>`}
    ${p.has_self ? '<p class="muted small" style="margin:8px 0 0">Comprende questa dashboard: «Applica e riavvia», «Riavvia» e «Aggiorna tutto» la riavviano; la pagina torna da sola dopo qualche istante.</p>' : ''}
  </article>`;
}
const d_actions = () => UPD.data?.actions || ACT_SHORT;

function renderJobs() {
  const jobs = (UPD.data?.jobs || []).filter((j) => !UPP.filter || j.project === UPP.filter);
  $('#up-jobs').innerHTML = jobs.length ? jobs.slice(0, 60).map((j) => `<button type="button" class="up-job${j.name === UPP.job ? ' on' : ''}" data-job="${esc(j.name)}">
      <span class="up-job-st">${j.ended == null ? status('warn', 'In corso') : j.ok ? status('good', 'Riuscita') : status('crit', 'Fallita')}</span>
      <span class="up-job-main"><b>${esc(ACT_SHORT[j.action] || j.action)}</b> <span class="muted">· ${esc(j.project)}</span></span>
      <span class="muted small">${fmtTime(j.started)}${j.ended ? `, ${dur(j.ended - j.started)}` : ''}</span></button>`).join('')
    : '<p class="muted" style="margin:0">Nessuna azione ancora. Quelle che lanci compaiono qui, con il loro log.</p>';
}

async function showJob(name) {
  UPP.job = name; UPP.follow = true; UPP.wasRunning = false;
  $('#up-logbox').hidden = false; $('#up-log').textContent = 'Caricamento…';
  renderJobs();
  clearInterval(UPP.timer); UPP.timer = setInterval(pollJob, 1500);
  await pollJob();
  if (isPhone()) $('#up-logbox').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

async function pollJob() {
  if (!UPP.job || S.tab !== 'aggiornamenti') { clearInterval(UPP.timer); UPP.timer = null; return; }
  const pre = $('#up-log');
  try {
    const d = await api(`/api/updates/jobs/${encodeURIComponent(UPP.job)}`);
    $('#up-log-title').textContent = `${ACT_SHORT[d.action] || d.action || 'Azione'} · ${d.project}`;
    $('#up-log-st').innerHTML = d.running ? status('warn', 'In corso…') : d.ok ? status('good', 'Riuscita') : status('crit', `Fallita${d.exit_code != null ? ` (codice ${d.exit_code})` : ''}`);
    const atEnd = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 30;
    pre.textContent = d.log || '…';
    if (atEnd || UPP.follow) { pre.scrollTop = pre.scrollHeight; UPP.follow = false; }
    if (!d.running) {
      clearInterval(UPP.timer); UPP.timer = null;
      if (UPP.wasRunning) { toast(d.ok ? 'Azione riuscita' : 'Azione fallita: guarda il log', !d.ok); loadUpdates(); }
    }
    UPP.wasRunning = d.running;
  } catch {
    $('#up-log-st').innerHTML = status('warn', 'La dashboard non risponde (forse si sta riavviando): riprovo…');
  }
}

async function runAction(name, action) {
  const p = UPD.data?.projects?.[name];
  if (['up', 'restart', 'full'].includes(action)) {
    const ok = await confirmDialog({ title: `${ACT_SHORT[action]}: «${name}»?`, text: ACT_HELP[action] + (p?.has_self ? ' La dashboard si riavvierà.' : ' I container del progetto si riavviano: per qualche istante non rispondono.'), okLabel: ACT_SHORT[action] });
    if (!ok) return;
  }
  try {
    const r = await api(`/api/updates/projects/${encodeURIComponent(name)}`, { method: 'POST', body: { action } });
    await loadUpdates();
    showJob(r.job);
  } catch (e) { toast(e.message, true); }
}

// ------------------------------------------------------------------ sicurezza della rete di casa
const SEC = { data: null, allPorts: false };
const scopeName = (sc) => (sc.includes('all') ? 'tutte le reti' : sc.map((x) => ({ lan: 'rete di casa', tailscale: 'Tailscale' }[x] || x)).join(' e '));

async function loadSecurity() {
  try { SEC.data = await api('/api/security'); } catch (e) { $('#ssh-body').innerHTML = `<p class="muted">${esc(e.message)}</p>`; return; }
  renderSecurity();
}

function secBadge() {
  const d = SEC.data; if (!d) return;
  const n = d.devices.filter((x) => !x.known).length + d.ports.filter((p) => p.new).length;
  for (const el of [$('#nav-sec'), $('#more-sec')]) { el.textContent = n ? String(n) : ''; el.classList.toggle('bad', n > 0); }
}

function renderSecurity() {
  const d = SEC.data; secBadge();
  if (S.tab !== 'sicurezza' || !d) return;
  const newDev = d.devices.filter((x) => !x.known), online = d.devices.filter((x) => x.online).length, newPorts = d.ports.filter((p) => p.new);
  const last = d.ssh.ok[0];
  const tile = (lab, val, sub, st = '') => `<div class="panel tile"><div class="lab"><span>${lab}</span>${st}</div><div class="val">${val}</div><div class="sub">${sub}</div></div>`;
  $('#sec-sum').innerHTML = tile('SSH falliti, 24 ore', n0.format(d.ssh.failed_24h), `${n0.format(d.ssh.failed_7d)} negli ultimi 7 giorni`, d.ssh.failed_24h >= 10 ? status('warn', '') : '')
    + tile('Ultimo accesso SSH', last ? esc(last.user) : '-', last ? `da ${esc(last.ip)}, ${ago(last.ts)}` : 'nessuno negli ultimi 30 giorni')
    + tile('Porte verso la rete', String(d.ports.length), newPorts.length ? `${newPorts.length} nuove da controllare` : 'nessuna novità', newPorts.length ? status('warn', '') : '')
    + tile('Dispositivi in rete', String(online), newDev.length ? `${newDev.length} da controllare, ${d.devices.length} visti` : `accesi ora, ${d.devices.length} visti`, newDev.length ? status('warn', '') : '');

  $('#ssh-src').textContent = d.ssh.source ? `da ${d.ssh.source}` : '';
  $('#ssh-body').innerHTML = (!d.ssh.source ? '<p class="muted small" style="margin:0 0 10px">Non trovo i registri degli accessi del Raspberry (/var/log/auth.log, btmp, wtmp o wtmpdb).</p>' : '')
    + `<h3 class="sub-h" style="margin-top:0">Accessi riusciti</h3>`
    + (d.ssh.ok.length ? `<div class="rows">${d.ssh.ok.slice(0, 5).map((e) => `<div class="row-item"><span class="nm">${esc(e.user)} <span class="sub">da ${esc(e.ip)}${e.how ? `, ${esc(e.how)}` : ''}</span></span><span class="sub">${fmtTime(e.ts)}</span></div>`).join('')}</div>`
      : '<p class="muted small" style="margin:0">Nessuno negli ultimi 30 giorni.</p>')
    + `<h3 class="sub-h">Tentativi falliti nelle ultime 24 ore</h3>`
    + (d.ssh.top.length ? `<div class="rows">${d.ssh.top.map((x) => `<div class="row-line"><div class="top"><span>${esc(x.ip)}</span><span>${n0.format(x.count)} <span class="sub">tentativi, l'ultimo ${ago(x.last)}</span></span></div>
        ${x.users.length ? `<div class="muted small ssh-users">utenti provati: ${esc(x.users.join(', '))}</div>` : ''}</div>`).join('')}</div>`
      : '<p class="muted small" style="margin:0">Nessuno.</p>')
    + `<p class="muted small" style="margin:10px 0 0">Accessi falliti alla dashboard nelle ultime 24 ore: ${n0.format(d.dashboard_failed_24h)}.</p>`;

  // le nuove in cima; le altre in una tabella compatta, accorciata se sono tante
  const ports = [...d.ports].sort((a, b) => b.new - a.new), MAXP = 8;
  const shown = SEC.allPorts ? ports : ports.slice(0, Math.max(MAXP, newPorts.length));
  const day = (ts) => new Date(ts * 1000).toLocaleDateString('it-IT', { day: '2-digit', month: 'short' });
  $('#sp-body').innerHTML = ports.length ? `<div class="tbl-wrap"><table class="sp-tbl"><tbody>${shown.map((p) => `<tr class="${p.new ? 'bad' : ''}">
      <td class="sp-key"><b>${esc(p.key)}</b>${p.new ? ' <span class="tag warn">nuova</span>' : ''}</td>
      <td class="wrap">${esc(p.owner)}${p.project && p.project !== p.owner && p.project !== 'Sistema' ? ` <span class="muted">· ${esc(p.project)}</span>` : ''}</td>
      <td class="muted hide-sm">${esc(scopeName(p.scope))}</td>
      <td class="num">${p.new ? `<button class="btn sm" type="button" data-port-ok="${esc(p.key)}">Va bene</button>` : `<span class="muted small">${p.first ? `dal ${day(p.first)}` : ''}</span>`}</td></tr>`).join('')}</tbody></table></div>
    ${ports.length > shown.length || SEC.allPorts ? `<button type="button" class="linkbtn sp-more" data-sp-all>${SEC.allPorts ? 'Mostra meno' : `Mostra tutte (${ports.length})`}</button>` : ''}`
    : '<p class="muted" style="margin:0">Nessuna porta aperta verso la rete.</p>';

  $('#lan-sub').textContent = d.lan.running ? 'ricerca in corso…' : d.lan.last ? `ultima ricerca ${ago(d.lan.last)}${d.lan.nets.length ? ` in ${d.lan.nets.join(', ')}` : ''}` : 'mai cercato';
  $('#lan-scan').disabled = d.lan.running;
  const devs = [...d.devices].sort((a, b) => a.known - b.known || b.online - a.online || a.ip.localeCompare(b.ip, undefined, { numeric: true }));
  $('#lan-body').innerHTML = devs.length ? `<div class="tbl-wrap"><table class="lan-tbl"><thead><tr><th>Dispositivo</th><th>IP</th><th class="hide-sm">MAC</th><th class="hide-md">Visto la prima volta</th><th class="hide-sm">Ultima volta</th><th><span class="sr">Azioni</span></th></tr></thead><tbody>
      ${devs.map((x) => `<tr class="${x.known ? '' : 'bad'}"><td>${x.online ? status('good', '') : status('off', '')} <b>${esc(x.label || x.host || 'senza nome')}</b>${x.label && x.host ? ` <span class="sub">${esc(x.host)}</span>` : ''}
          ${x.known ? '' : ' <span class="tag warn">nuovo</span>'}${x.randomized ? ' <span class="tag" title="Indirizzo MAC casuale: di solito telefoni e PC moderni">MAC casuale</span>' : ''}</td>
        <td>${esc(x.ip)}</td><td class="hide-sm mono">${esc(x.mac)}</td><td class="hide-md">${fmtTime(x.first_seen)}</td><td class="hide-sm">${x.online ? 'adesso' : ago(x.last_seen)}</td>
        <td class="row-acts"><div>${x.known ? '' : `<button class="btn sm" type="button" data-dev-ok="${esc(x.mac)}">Lo conosco</button>`}
          <button type="button" class="icon-btn" aria-haspopup="menu" aria-expanded="false" data-dev-menu="${esc(x.mac)}" aria-label="Altre azioni" title="Altre azioni"><svg class="ic"><use href="#i-dots"/></svg></button></div></td></tr>`).join('')}
      </tbody></table></div>` : '<p class="muted" style="margin:0">Nessun dispositivo trovato per ora: la prima ricerca parte un minuto dopo l\'avvio, poi ogni 15 minuti.</p>';

  const set = d.settings;
  const sw = (k, l) => `<label class="switch"><input type="checkbox" data-sec="${k}" ${set[k] ? 'checked' : ''}><span class="track"></span><span>${l}</span></label>`;
  $('#sec-set').innerHTML = sw('sec_ssh', 'Accesso SSH riuscito da un indirizzo mai visto, e raffiche di tentativi falliti (10 in 15 minuti)')
    + sw('sec_ports', 'Nuova porta aperta verso la rete sul Raspberry')
    + sw('sec_devices', 'Nuovo dispositivo nella rete di casa')
    + '<p class="muted small" style="margin:6px 0 0">Gli avvisi arrivano negli Eventi e su Telegram, con i pulsanti per segnare come noto quello che riconosci.</p>';
}

async function devMenu(btn, mac) {
  const x = SEC.data.devices.find((d) => d.mac === mac);
  if (!x) return;
  openMenu(btn, [{ label: 'Dai un nome…', act: 'name' }, { label: x.known ? 'Segna come da controllare' : 'Lo conosco', act: 'known' }, { sep: true }, { label: 'Dimentica', act: 'forget', danger: true }], async (act) => {
    try {
      if (act === 'name') {
        const label = window.prompt(`Nome per ${x.host || x.ip} (${x.mac})`, x.label || '');
        if (label === null) return;
        await api(`/api/security/devices/${encodeURIComponent(mac)}`, { method: 'PUT', body: { label: label.slice(0, 40) } });
      } else if (act === 'known') {
        await api(`/api/security/devices/${encodeURIComponent(mac)}`, { method: 'PUT', body: { known: !x.known } });
      } else if (act === 'forget') {
        const ok = await confirmDialog({ title: `Dimenticare ${x.label || x.host || x.ip}?`, text: 'Sparisce dall\'elenco; se torna in rete viene segnalato come nuovo.', danger: true, okLabel: 'Dimentica' });
        if (!ok) return;
        await api(`/api/security/devices/${encodeURIComponent(mac)}`, { method: 'DELETE' });
      }
    } catch (e) { toast(e.message, true); }
    loadSecurity();
  });
}

// ------------------------------------------------------------------ dischi: salute e spazio
const DSK = { data: null, open: new Set() };
const LEVEL = { ok: ['good', 'In salute'], attenzione: ['warn', 'Da tenere d\'occhio'], grave: ['crit', 'A rischio'] };

async function loadDisks() {
  try { DSK.data = await api('/api/disks'); } catch (e) { $('#dsk-list').innerHTML = `<div class="panel empty">${esc(e.message)}</div>`; return; }
  renderDisks();
}

function dskBadge() {
  const d = DSK.data; if (!d) return;
  const bad = d.disks.filter((x) => x.level === 'attenzione' || x.level === 'grave').length + (d.fs.ro || []).length;
  for (const el of [$('#nav-dsk'), $('#more-dsk')]) { el.textContent = bad ? '!' : ''; el.classList.toggle('bad', bad > 0); }
}

function diskCard(x) {
  const sm = x.smart || {}, lv = LEVEL[x.level];
  const st = lv ? status(lv[0], lv[1]) : sm.standby ? status('off', 'A riposo') : x.name.startsWith('mmcblk') ? status('off', 'Niente SMART') : status('off', 'Salute non letta');
  const facts = [];
  if (sm.temp != null) facts.push(['Temperatura', `${sm.temp} °C`]);
  if (sm.hours != null) facts.push(['Acceso per', `${n0.format(sm.hours)} ore (${n1.format(sm.hours / 8766)} anni)`]);
  if (sm.wear_used != null) facts.push(['Usura', `${sm.wear_used}%`]);
  if (sm.reallocated != null) facts.push(['Settori sostituiti', n0.format(sm.reallocated)]);
  if (sm.pending) facts.push(['Settori illeggibili', n0.format(sm.pending)]);
  const io = x.io;
  if (io) facts.push(['Scritti', `oggi ${bytes(io.today_write)}${io.avg_write != null ? `, in media ${bytes(io.avg_write)} al giorno` : ''}`]);
  if (x.sd?.date) facts.push(['Scheda prodotta', x.sd.date]);
  if (x.sd?.life_time) facts.push(['Vita stimata (eMMC)', x.sd.life_time]);
  const note = x.name.startsWith('mmcblk') ? '<p class="muted small" style="margin:8px 0 0">Le schede SD non danno dati SMART: contano le scritture al giorno (meno sono, più dura) e il passaggio in sola lettura, che qui viene segnalato.</p>'
    : sm.error ? `<p class="muted small" style="margin:8px 0 0">${esc(sm.error)}</p>` : sm.standby_now ? '<p class="muted small" style="margin:8px 0 0">Il disco era a riposo: non l\'ho svegliato, questi sono i dati dell\'ultima lettura.</p>' : '';
  return `<article class="panel dsk"><div class="dsk-top"><div><h2>${esc(x.name)} <span class="sub">${esc(x.kind)}, ${bytes(x.size, 0)}</span></h2>
      <div class="muted small">${esc(sm.model || x.model || '')}</div></div>${st}</div>
    ${(sm.issues || []).length ? `<ul class="dsk-issues">${sm.issues.map((i) => `<li>${esc(i)}</li>`).join('')}</ul>` : ''}
    ${facts.length ? `<dl class="kv dsk-kv">${facts.map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join('')}</dl>` : ''}
    ${x.partitions.map((p) => `<div class="row-line"><div class="top"><span>${esc(p.mount)} <span class="muted">${esc(p.fstype)}</span></span><span>${bytes(p.used)} di ${bytes(p.total)}, ${n0.format(p.percent)}%</span></div>
      <div class="bar ${barCls(p.percent)}"><span style="width:${p.percent}%"></span></div>
      ${p.mount === '/' ? `<div class="muted small">${esc(forecastText(DSK.data?.forecast))}</div>` : ''}</div>`).join('')}${note}</article>`;
}

function renderDisks() {
  const d = DSK.data; dskBadge();
  if (S.tab !== 'dischi' || !d) return;
  const alertsHtml = (d.fs.ro || []).map((r) => `<div class="alert crit" role="alert">${status('crit', 'Sola lettura')}<span>${esc(r.mount)} (${esc(r.device)}) è passato in sola lettura: di solito vuol dire che il disco si sta guastando. Copia subito i dati importanti.</span></div>`)
    .concat(Object.entries(d.fs.ext4 || {}).map(([p, e]) => `<div class="alert warn">${status('warn', 'Errori del filesystem')}<span>${esc(p)}: ${e.count} errori registrati${e.last ? `, l'ultimo ${fmtTime(e.last)}` : ''}. Conviene un controllo (fsck) e uno sguardo alla salute del disco.</span></div>`));
  $('#dsk-alerts').innerHTML = alertsHtml.length ? `<div class="pt-msgs">${alertsHtml.join('')}</div>` : '';
  $('#smart-sub').textContent = d.smart.running ? 'Controllo della salute in corso…' : d.smart.ts ? `Salute controllata ${ago(d.smart.ts)} (ogni giorno di notte)` : 'Salute non ancora controllata';
  $('#smart-run').disabled = d.smart.running;
  $('#dsk-list').innerHTML = (d.smart.error ? `<div class="panel empty">${esc(d.smart.error)}</div>` : '') + (d.disks.map(diskCard).join('') || '<div class="panel empty">Nessun disco trovato.</div>');

  const sp = d.space;
  $('#space-sub').textContent = sp.running ? 'calcolo in corso…' : sp.ts ? `calcolato ${ago(sp.ts)}${sp.partial ? ' (alcune cartelle troppo grandi: misura parziale)' : ''}` : 'mai calcolato';
  $('#space-run').disabled = sp.running;
  if (sp.error && !sp.projects.length) { $('#space-body').innerHTML = `<p class="muted" style="margin:0">${esc(sp.error)}</p>`; return; }
  if (!sp.projects.length) { $('#space-body').innerHTML = '<p class="muted" style="margin:0">Non ancora calcolato: parte da solo di notte, oppure premi «Ricalcola» (con molti file può volerci qualche minuto).</p>'; return; }
  const growth = (g) => (g == null ? '<span class="muted">-</span>' : g > 0 ? `<span class="grow-up">+${bytes(g)}</span>` : g < 0 ? `<span class="muted">${bytes(g)}</span>` : '<span class="muted">=</span>');
  const row = (p) => {
    const open = DSK.open.has(p.name);
    const detail = open ? `<tr class="sp-detail"><td colspan="5"><div class="rows">
        ${p.containers.map((c) => `<div class="row-item"><span class="nm">container ${esc(c.name)} <span class="sub">file scritti dentro il container</span></span><span>${bytes(c.rw || 0)}</span></div>`).join('')}
        ${p.volumes.map((v) => `<div class="row-item"><span class="nm">volume ${esc(v.name)}</span><span>${v.size == null ? '-' : bytes(v.size)} ${growth(v.growth)}</span></div>`).join('')}
        ${p.dirs.map((x) => `<div class="row-item"><span class="nm">cartella ${esc(x.path)}${x.complete ? '' : ' <span class="sub">(misura parziale)</span>'}</span><span>${bytes(x.size)} ${growth(x.growth)}</span></div>`).join('')}
        <div class="row-item"><span class="nm muted">immagini usate</span><span class="muted">${bytes(p.images)}</span></div></div></td></tr>` : '';
    return `<tr class="click" data-sp="${esc(p.name)}" tabindex="0" aria-expanded="${open}"><td><b>${esc(p.name || 'Altri container')}</b></td><td class="num">${bytes(p.total)}</td>
      <td class="num hide-sm">${bytes(p.data)}</td><td class="num hide-sm">${bytes(p.images)}</td><td class="num">${growth(p.growth)}</td></tr>${detail}`;
  };
  $('#space-body').innerHTML = `<div class="tbl-wrap"><table><thead><tr><th>Progetto</th><th class="num">Totale</th><th class="num hide-sm">Dati</th><th class="num hide-sm">Immagini</th><th class="num">In 7 giorni</th></tr></thead>
      <tbody>${sp.projects.map(row).join('')}</tbody></table></div>
    <p class="muted small" style="margin:8px 0 0">Tocca un progetto per vedere container, volumi e cartelle. «Dati» sono i file scritti dai container, i volumi e le cartelle montate; le immagini sono condivise tra i progetti che le usano.${sp.build_cache ? ` Cache di build: ${bytes(sp.build_cache)} (si svuota qui sotto, in «Spazio usato da Docker»).` : ''}</p>
    ${sp.orphans.length ? `<h3 class="sub-h">Volumi che nessun container usa</h3><div class="rows">${sp.orphans.map((v) => `<div class="row-item"><span class="nm">${esc(v.name)}</span><span>${v.size == null ? '-' : bytes(v.size)}</span></div>`).join('')}</div>
      <p class="muted small" style="margin:6px 0 0">Se non ti servono più si eliminano con <code>docker volume rm nome</code> (i dati si perdono).</p>` : ''}`;
}

// ------------------------------------------------------------------ bot Telegram (pannello in Sistema)
async function loadTgBot() {
  let d;
  try { d = await api('/api/telegram'); } catch { return; }
  const st = !d.configured ? status('off', 'Telegram non configurato') : !d.env ? status('off', 'Spento dal .env (TELEGRAM_COMMANDS=false)')
    : !d.setting ? status('off', 'Comandi spenti') : d.error ? status('warn', 'Non risponde') : d.running ? status('good', 'Attivo: risponde ai comandi') : status('off', 'In avvio');
  $('#tgb-body').innerHTML = `<p style="margin:0 0 6px">${st}</p>${d.error ? `<p class="muted small" style="margin:0 0 8px">${esc(d.error)}</p>` : ''}
    <p class="muted small" style="margin:0 0 10px">Scrivi al bot /stato, /container, /monitor, /aggiornamenti, /sicurezza, /dischi, /log nome, /riepilogo. Sotto gli avvisi trovi i pulsanti per agire subito (avvia, riavvia, diagnosi, manutenzione…); quelli che fermano o aggiornano chiedono conferma. Riavvio e spegnimento del Raspberry restano solo qui. Risponde solo alla tua chat${d.group ? `; in un gruppo solo alle persone in TELEGRAM_ADMINS (ora ${d.admins})` : ''}.</p>
    ${d.configured && d.env ? `<label class="switch"><input type="checkbox" id="tgb-on" ${d.setting ? 'checked' : ''}><span class="track"></span><span>Comandi e pulsanti da Telegram</span></label>` : ''}`;
}

// ------------------------------------------------------------------ collegamenti agli elementi
async function logout() { await api('/api/logout', { method: 'POST' }).catch(() => {}); location.href = '/login'; }

function bind() {
  $('#logout').onclick = logout; $('#logout2').onclick = logout;
  $('#tb-more').onclick = () => $('#dlg-more').showModal(); $('#more-close').onclick = () => $('#dlg-more').close();
  $('#more-logout').onclick = logout;
  $$('#sys-tabs button').forEach((b) => (b.onclick = () => setSysTab(b.dataset.st)));
  let rt; window.addEventListener('resize', () => { clearTimeout(rt); rt = setTimeout(fillAll, 150); });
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
    const b = e.target.closest('[data-ca]'), g = e.target.closest('[data-ga]'), cm = e.target.closest('[data-cmenu]');
    const gm = e.target.closest('[data-gmenu]'), gt = e.target.closest('[data-gtoggle]');
    if (b) { const a = b.dataset.ca; a === 'logs' ? openLogs(b.dataset.n) : a === 'details' ? openCtrDetails(b.dataset.n) : ctrAction(b.dataset.n, a); }
    else if (g) groupAction(g.dataset.g, g.dataset.ga);
    else if (cm) ctrMenu(cm, cm.dataset.cmenu);
    else if (gm) groupMenu(gm, gm.dataset.gmenu);
    else if (gt) toggleGroup(gt.dataset.gtoggle);
  };
  $$('#c-view button').forEach((b) => (b.onclick = () => { CT.view = b.dataset.v; store.set('cview', CT.view); renderContainers(); }));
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
  $('#cdt-diag').onclick = runDiagnosis;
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
  $('#alert-form').onsubmit = saveAlerts; $('#ep-form').onsubmit = saveAlerts;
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
  // pagina Aggiornamenti
  $('#up-projects').addEventListener('click', (e) => { const b = e.target.closest('[data-up-act]'); if (b) runAction(b.dataset.upP, b.dataset.upAct); });
  $('#tab-aggiornamenti').addEventListener('click', (e) => { const j = e.target.closest('[data-job]'); if (j) showJob(j.dataset.job); });
  $('#up-filter').onchange = (e) => { UPP.filter = e.target.value; renderJobs(); };
  // grafico grande dello storico
  $('#hist-grid').addEventListener('click', (e) => { const b = e.target.closest('[data-big]'); if (b) openBig(b.dataset.big); });
  $('#big-chips').onclick = (e) => {
    const c = e.target.closest('[data-mk]'); if (!c) return;
    BIG.sel = BIG.sel.includes(c.dataset.mk) ? BIG.sel.filter((k) => k !== c.dataset.mk) : [...BIG.sel, c.dataset.mk];
    renderBigChips(); drawBig();
  };
  $('#big-range').onclick = (e) => {
    const b = e.target.closest('[data-r]'); if (!b) return;
    $(`#range [data-r="${b.dataset.r}"]`).click(); renderBigChips();
  };
  $('#big-close').onclick = () => $('#dlg-big').close();
  $('#big-full').onclick = () => (document.fullscreenElement ? document.exitFullscreen() : $('#dlg-big').requestFullscreen?.().catch(() => {}));
  $('#dlg-big').addEventListener('close', () => { if (document.fullscreenElement) document.exitFullscreen().catch(() => {}); BIG.chart?.destroy(); BIG.chart = null; });
  // menu «⋯»
  $('#menu').addEventListener('click', (e) => {
    const b = e.target.closest('[data-i]'); if (!b) return;
    const it = $('#menu').$items[+b.dataset.i], fn = MENU.onPick;
    closeMenu(); if (fn && it) fn(it.act);
  });
  document.addEventListener('click', (e) => { if (!$('#menu').hidden && !e.target.closest('#menu') && e.target.closest('[aria-haspopup="menu"]') !== MENU.btn) closeMenu(); }, true);
  document.addEventListener('keydown', (e) => {
    const m = $('#menu'); if (m.hidden) return;
    if (e.key === 'Escape') { e.preventDefault(); closeMenu(); return; }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const items = [...m.querySelectorAll('button:not([disabled])')], i = items.indexOf(document.activeElement);
      items[(i + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length]?.focus();
    }
  });
  window.addEventListener('resize', closeMenu);
  bindLayout();
  // riepilogo, ore silenziose e backup
  $('#sched-form').onsubmit = saveSchedule;
  $('#sched-form').onchange = syncSched;
  $('#sum-send').onclick = sendSummary; $('#bk-now').onclick = backupNow;
  $('#bk-set').onchange = (e) => { if (e.target.id === 'bk-on') setBackup(e.target.checked); };
  $('#sess-revoke').onclick = revokeSessions;
  // elenchi delle immagini aperti: restano aperti quando la pagina si aggiorna ('toggle' non risale: in cattura)
  $('#up-projects').addEventListener('toggle', (e) => {
    const d = e.target.closest?.('details[data-imgs]');
    if (d) { if (d.open) UPP.imgsOpen.add(d.dataset.imgs); else UPP.imgsOpen.delete(d.dataset.imgs); }
  }, true);
  // sicurezza e dischi
  $('#tab-sicurezza').addEventListener('click', async (e) => {
    const po = e.target.closest('[data-port-ok]'), dv = e.target.closest('[data-dev-ok]'), dm = e.target.closest('[data-dev-menu]');
    try {
      if (po) { await api('/api/security/ports/ack', { method: 'POST', body: { key: po.dataset.portOk } }); loadSecurity(); }
      if (dv) { await api(`/api/security/devices/${encodeURIComponent(dv.dataset.devOk)}`, { method: 'PUT', body: { known: true } }); loadSecurity(); }
    } catch (err) { toast(err.message, true); }
    if (dm) devMenu(dm, dm.dataset.devMenu);
    if (e.target.closest('[data-sp-all]')) { SEC.allPorts = !SEC.allPorts; renderSecurity(); }
    if (e.target.closest('#lan-scan')) { await api('/api/security/scan', { method: 'POST' }).catch((x) => toast(x.message, true)); toast('Ricerca dei dispositivi avviata'); setTimeout(loadSecurity, 1500); setTimeout(loadSecurity, 12000); }
  });
  $('#sec-set').onchange = async (e) => {
    const i = e.target.closest('[data-sec]'); if (!i) return;
    try { await api('/api/settings', { method: 'PUT', body: { [i.dataset.sec]: i.checked } }); toast('Salvato'); } catch (err) { toast(err.message, true); }
  };
  $('#smart-run').onclick = async () => { await api('/api/disks/smart', { method: 'POST' }).catch((x) => toast(x.message, true)); toast('Controllo della salute avviato'); setTimeout(loadDisks, 1500); setTimeout(loadDisks, 20000); };
  $('#space-run').onclick = async () => { await api('/api/disks/space', { method: 'POST' }).catch((x) => toast(x.message, true)); toast('Calcolo dello spazio avviato: con molti file ci vuole qualche minuto'); setTimeout(loadDisks, 3000); };
  const spToggle = (e) => {
    const r = e.target.closest('tr[data-sp]'); if (!r) return;
    if (e.type === 'keydown' && e.key !== 'Enter' && e.key !== ' ') return;
    e.preventDefault?.();
    const k = r.dataset.sp; if (DSK.open.has(k)) DSK.open.delete(k); else DSK.open.add(k); renderDisks();
  };
  $('#space-body').onclick = spToggle; $('#space-body').onkeydown = spToggle;
  $('#tgb-body').onchange = async (e) => {
    if (e.target.id !== 'tgb-on') return;
    try { await api('/api/settings', { method: 'PUT', body: { tg_commands: e.target.checked } }); toast(e.target.checked ? 'Comandi da Telegram attivi' : 'Comandi da Telegram spenti'); } catch (err) { toast(err.message, true); }
    setTimeout(loadTgBot, 800);
  };
  $('#dev-body').onclick = (e) => { const b = e.target.closest('[data-dev]'); if (b) revokeDevice(b); };
  $('#dev-body').onchange = async (e) => {
    if (e.target.id !== 'dev-twofa') return;
    try { await api('/api/settings', { method: 'PUT', body: { twofa: e.target.checked } }); toast(e.target.checked ? 'Verifica in due passaggi attiva' : 'Verifica in due passaggi spenta'); }
    catch (err) { toast(err.message, true); }
    loadDevices();
  };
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
  enter.sistema = () => { loadSystem().catch((e) => toast(e.message, true)); loadSchedule(); loadDevices(); loadTgBot(); };
  enter.sicurezza = () => { renderSecurity(); loadSecurity(); };
  enter.dischi = () => { renderDisks(); loadDisks(); };
  enter.aggiornamenti = () => { renderUpdatesPage(); loadUpdates(); };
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
  every(15000, ['container', 'aggiornamenti'], loadUpdates);
  every(20000, 'sicurezza', loadSecurity);
  every(20000, 'dischi', loadDisks);
  every(300000, '*', () => { if (S.tab !== 'sicurezza') loadSecurity(); if (S.tab !== 'dischi') loadDisks(); });
  every(120000, '*', () => { if (S.tab !== 'container' && S.tab !== 'aggiornamenti') loadUpdates(); });
  every(10000, 'eventi', loadEvents);
  every(5000, ['panoramica', 'schermo'], loadTop);
  every(15000, ['panoramica', 'schermo'], () => loadContainers());
  every(15000, ['panoramica', 'schermo'], loadChecks);
  every(30000, '*', () => { if (!['container', 'panoramica', 'schermo'].includes(S.tab)) loadContainers(false); if (S.tab !== 'monitor') loadChecks(); });
  api('/api/settings').then((d) => { S.thresholds = d.alerts; }).catch(() => {});
  api('/api/system').then((d) => { S.info = d; $('#host').textContent = d.hostname; $('#model').textContent = d.model; $('#ret-days').textContent = d.retention_days; $('#k-host').textContent = d.hostname; }).catch(() => {});
  await Promise.all([seedLive(), loadLayout()]);
  applyLayout('panoramica');
  route();
  setInterval(loop, 500); loop();
}
boot();
