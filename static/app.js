'use strict';
const $ = id => document.getElementById(id);
const numeric = n => typeof n === 'number' && Number.isFinite(n);
const text = (id, value) => { $(id).textContent = value; };
function bytes(n) {
  if (!numeric(n)) return ['—', ''];
  let i = 0; const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  while (n >= 1000 && i < units.length - 1) { n /= 1000; i++; }
  return [n >= 100 ? n.toFixed(0) : n.toFixed(1), units[i]];
}
const formatted = n => bytes(n).join(' ');
const percent = n => numeric(n) ? n.toFixed(1) : '—';
// Keep every tile and its contents inside the available viewport. Each tile
// measures its natural layout before scaling, so quota text and process rows
// cannot silently push later tiles below the fold.
let fitFrame = 0;
function fitCards() {
  fitFrame = 0;
  const cards = [...document.querySelectorAll('.card')];
  const layouts = cards.map(card => {
    const content = card.querySelector('.card-content');
    const width = Math.max(1, card.clientWidth);
    const height = Math.max(1, card.clientHeight);
    const designWidth = Math.max(270, width);
    content.style.transform = 'none';
    content.style.width = `${designWidth}px`;
    content.style.minHeight = '0';
    return { content, width, height, designWidth };
  });
  const measurements = layouts.map(item => ({ ...item,
    naturalWidth: Math.max(item.designWidth, item.content.scrollWidth),
    naturalHeight: item.content.scrollHeight
  }));
  for (const item of measurements) {
    const scale = Math.min(1, item.width / item.naturalWidth, item.height / Math.max(1, item.naturalHeight));
    item.content.style.minHeight = `${item.height / scale}px`;
    item.content.style.transform = `scale(${scale})`;
  }
}
function scheduleFit() {
  if (!fitFrame) fitFrame = requestAnimationFrame(fitCards);
}
window.addEventListener('resize', scheduleFit);
if (window.visualViewport) window.visualViewport.addEventListener('resize', scheduleFit);
if (window.ResizeObserver) new ResizeObserver(scheduleFit).observe(document.querySelector('.grid'));
// Text updates, including speed-test errors, can change a tile's natural height.
new MutationObserver(scheduleFit).observe(document.querySelector('.grid'), { childList: true, characterData: true, subtree: true });
if (document.fonts) document.fonts.ready.then(scheduleFit);
scheduleFit();

let history = [], lastData = null, lastSuccess = 0, busy = false;
let preferences = {};
try { preferences = JSON.parse(localStorage.getItem('desk-monitor') || '{}'); } catch (_) {}
function save() { try { localStorage.setItem('desk-monitor', JSON.stringify(preferences)); } catch (_) {} }
function applyPreferences() {
  document.body.classList.toggle('inverted', !!preferences.inverted);
  document.body.classList.toggle('desk', !!preferences.desk);
  $('desk').setAttribute('aria-pressed', String(!!preferences.desk));
  scheduleFit();
}
applyPreferences();
$('theme').onclick = () => { preferences.inverted = !preferences.inverted; save(); applyPreferences(); };
let wakeLock;
$('desk').onclick = async () => {
  preferences.desk = !preferences.desk; save(); applyPreferences();
  if (preferences.desk && navigator.wakeLock) {
    try { wakeLock = await navigator.wakeLock.request('screen'); } catch (_) {}
  } else if (wakeLock) { await wakeLock.release(); wakeLock = null; }
};
document.addEventListener('visibilitychange', async () => {
  if (!document.hidden) {
    poll();
    if (preferences.desk && navigator.wakeLock) { try { wakeLock = await navigator.wakeLock.request('screen'); } catch (_) {} }
  }
});
function draw(id, key, ceiling) {
  const points = history.filter(p => numeric(p[key]));
  const root = $(id); root.replaceChildren();
  if (points.length < 2) {
    const note = document.createElement('span'); note.className = 'footnote'; note.textContent = 'History builds as the monitor runs.'; root.append(note); return;
  }
  const max = ceiling || Math.max(...points.map(p => p[key]), 1);
  const end = Date.now() / 1000, start = end - 3600;
  const coords = points.map(p => `${Math.max(0, Math.min(400, (p.time - start) / 3600 * 400)).toFixed(1)},${(60 - Math.min(1, p[key] / max) * 56).toFixed(1)}`).join(' ');
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 400 64'); svg.setAttribute('preserveAspectRatio', 'none'); svg.setAttribute('aria-hidden', 'true');
  const line = document.createElementNS(svg.namespaceURI, 'polyline');
  line.setAttribute('points', coords); line.setAttribute('fill', 'none'); line.setAttribute('stroke', 'currentColor'); line.setAttribute('stroke-width', '1.3'); line.setAttribute('vector-effect', 'non-scaling-stroke');
  svg.append(line); root.append(svg);
}
function render(data) {
  lastData = data;
  text('hostname', data.hostname || 'Your Mac');
  text('cpu', percent(data.cpu));
  text('cores', data.cores ? `${data.cores} LOGICAL CORES` : 'UNAVAILABLE');
  const mem = data.memory || {};
  text('memory', percent(mem.percent));
  text('memory-detail', `${formatted(mem.used)} used / ${formatted(mem.total)} total`);
  text('swap', `SWAP ${numeric(data.swap_mb) ? formatted(data.swap_mb * 1e6) : '—'}`);
  text('compressed', `COMPRESSED ${formatted(mem.compressed)}`);
  const network = data.network || {};
  for (const key of ['down', 'up']) {
    const value = bytes(network[key]); text(key, value[0]); text(key + '-unit', (value[1] || 'B') + '/s');
  }
  text('network-total', `↓ ${formatted(network.downloaded)} · ↑ ${formatted(network.uploaded)} since startup · Not a speed test`);
  const speed = data.speed_test || {};
  $('speed-test').disabled = speed.state === 'running';
  text('speed-test', speed.state === 'running' ? 'Testing…' : 'Test internet speed ↗');
  text('speed-result', speed.state === 'done' ? `↓ ${speed.download_mbps} · ↑ ${speed.upload_mbps} Mbps · HTTPS ${speed.latency_ms} ms · ${new Date(speed.timestamp * 1000).toLocaleTimeString()}` : speed.state === 'running' ? 'Measuring through Cloudflare…' : speed.state === 'error' ? speed.error : 'Cloudflare · ~11 MB per test');
  const codex = data.codex || {};
  text('tokens', numeric(codex.tokens_today) ? codex.tokens_today.toLocaleString() : '—');
  text('sessions', codex.available ? `${codex.sessions_today} local sessions active today` : 'No local Codex usage records found');
  text('codex-status', codex.available ? 'LOCAL USAGE' : 'NO RECORDS');
  const quotas = $('quotas'); quotas.replaceChildren();
  for (const [key, quota] of Object.entries(codex.limits || {})) {
    if (!numeric(quota.used_percent)) continue;
    const section = document.createElement('div'); section.className = 'quota';
    const line = document.createElement('div'); line.className = 'quota-line';
    const label = document.createElement('span');
    const mins = quota.window_minutes;
    const name = numeric(mins) ? (mins >= 1440 ? `${(mins / 1440).toFixed(0)}-day` : `${mins / 60}-hour`) : key;
    label.textContent = `${name} · ${quota.used_percent.toFixed(0)}% used`;
    const reset = document.createElement('span');
    if (numeric(quota.resets_at)) {
      const seconds = quota.resets_at - Date.now() / 1000;
      reset.textContent = seconds <= 0 ? 'Reset due · snapshot' : `Resets in ${Math.floor(seconds / 3600)}h ${Math.floor(seconds % 3600 / 60)}m`;
    } else reset.textContent = 'Reset unknown';
    line.append(label, reset);
    const meter = document.createElement('div'); meter.className = 'meter';
    const fill = document.createElement('span'); fill.style.width = `${Math.max(0, Math.min(100, quota.used_percent))}%`; meter.append(fill);
    section.append(line, meter); quotas.append(section);
  }
  if (!quotas.children.length) { const p = document.createElement('p'); p.className = 'empty'; p.textContent = 'Quota snapshot unavailable.'; quotas.append(p); }
  text('codex-updated', codex.updated_at ? `Quota last reported ${new Date(codex.updated_at).toLocaleString()} · Local token counts, not billing.` : 'Local token counts only. Cloud activity may be missing.');
  const tbody = $('processes'); tbody.replaceChildren();
  for (const p of data.processes || []) {
    const row = document.createElement('tr');
    for (const value of [p.name, `${p.cpu.toFixed(1)}%`, formatted(p.memory)]) {
      const cell = document.createElement('td'); cell.textContent = value; cell.title = value; row.append(cell);
    }
    tbody.append(row);
  }
  if (!tbody.children.length) { const row = tbody.insertRow(); const cell = row.insertCell(); cell.colSpan = 3; cell.textContent = 'Process metrics unavailable'; }
  const battery = data.battery || {}, disk = data.disk || {};
  text('battery', numeric(battery.percent) ? `${battery.percent}%` : 'Unavailable');
  text('battery-state', (battery.state || 'UNKNOWN').toUpperCase());
  $('battery-meter').firstElementChild.style.width = `${battery.percent || 0}%`;
  text('disk', `${formatted(disk.free)} free`);
  $('disk-meter').firstElementChild.style.width = `${disk.total ? disk.free / disk.total * 100 : 0}%`;
  const uptime = data.boot_time ? Math.max(0, Date.now() / 1000 - data.boot_time) : null;
  text('uptime', uptime === null ? '—' : `${Math.floor(uptime / 86400)}d ${Math.floor(uptime % 86400 / 3600)}h ${Math.floor(uptime % 3600 / 60)}m`);
  text('battery-time', battery.remaining ? `${battery.remaining} estimated battery time remaining` : 'Read-only. Nothing to manage.');
  const notices = [...(data.errors || [])];
  if (numeric(data.cpu) && data.cpu >= 90) notices.push('CPU utilization is above 90%.');
  if (disk.total && disk.free / disk.total < .1) notices.push('Less than 10% disk space remains.');
  if (numeric(battery.percent) && battery.percent < 15 && battery.state === 'On battery') notices.push('Battery is below 15%.');
  if (Date.now() / 1000 - data.timestamp > 20) notices.push('Metrics are stale. The collector may have stopped.');
  $('notice').hidden = notices.length === 0; text('notice', notices.join(' '));
  text('summary', notices.length ? 'Some readings need your attention.' : 'A quiet overview of what’s happening under the lid.');
  text('connection', data.status === 'starting' ? 'Starting' : notices.length ? 'Check readings' : 'Connected');
  text('updated', `LAST READING ${new Date(data.timestamp * 1000).toLocaleTimeString()}`);
  draw('cpu-chart', 'cpu', 100); draw('memory-chart', 'memory', 100); draw('network-chart', 'down');
}
async function fetchJSON(url) {
  const controller = new AbortController(); const timeout = setTimeout(() => controller.abort(), 7000);
  try {
    const response = await fetch(url, { cache: 'no-store', signal: controller.signal });
    if (response.status === 401) { location.reload(); throw new Error('Pairing required'); }
    if (!response.ok) throw new Error('Request failed');
    return await response.json();
  } finally { clearTimeout(timeout); }
}
let lastHistory = 0;
async function poll() {
  if (busy || document.hidden) return;
  busy = true;
  try {
    const data = await fetchJSON('/api/metrics');
    lastSuccess = Date.now();
    if (Date.now() - lastHistory > 15000) {
      try { history = await fetchJSON('/api/history?hours=1'); lastHistory = Date.now(); } catch (_) {}
    }
    render(data);
  } catch (_) {
    text('connection', 'Offline');
    $('notice').hidden = false;
    text('notice', `Cannot reach your Mac. Last successful connection: ${lastSuccess ? new Date(lastSuccess).toLocaleTimeString() : 'none yet'}. Reconnecting automatically.`);
  } finally { busy = false; }
}
$('refresh').onclick = poll;
setInterval(() => { text('clock', new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })); }, 1000);
poll(); setInterval(poll, 3000);

$('speed-test').onclick = async () => {
  $('speed-test').disabled = true;
  text('speed-result', 'Starting test…');
  try {
    const response = await fetch('/api/speed-test', { method: 'POST', headers: { 'X-Desk-Request': '1' } });
    if (response.status === 429) text('speed-result', 'Please wait one minute between tests.');
    else if (!response.ok) throw new Error('Request failed');
    else await poll();
  } catch (_) { text('speed-result', 'Could not start test. Reconnect and try again.'); }
  finally { $('speed-test').disabled = false; }
};
