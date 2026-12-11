#!/usr/bin/env python3
"""Desk Monitor: dependency-free, read-only macOS monitoring over a local network."""
import argparse
import datetime as dt
import hashlib
import hmac
import html
import http.cookies
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent


def command(args, timeout=4):
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return result.stdout.strip() if result.returncode == 0 else ''
    except (OSError, subprocess.TimeoutExpired):
        return ''


def number(text, pattern):
    match = re.search(pattern, text)
    return float(match.group(1)) if match else None


def parse_cpu(output):
    idle = number(output, r'([\d.]+)% idle')
    return round(100 - idle, 1) if idle is not None else None


def parse_memory(output, total):
    page_size = number(output, r'page size of (\d+) bytes')
    if not page_size or not total:
        return None
    pages = {key: int(value) for key, value in re.findall(r'^([^:\n]+):\s+(\d+)\.', output, re.M)}
    # Activity Monitor-style physical usage: active + wired + compressed.
    used = sum(pages.get(key, 0) for key in ('Pages active', 'Pages wired down', 'Pages occupied by compressor')) * page_size
    return {'used': used, 'total': total, 'percent': round(min(100, used / total * 100), 1),
            'compressed': pages.get('Pages occupied by compressor', 0) * page_size}


def parse_network(output):
    counters = {}
    for line in output.splitlines()[1:]:
        fields = line.split()
        if len(fields) >= 11 and fields[0] != 'lo0' and fields[2].startswith('<Link#'):
            try:
                counters[fields[0]] = (int(fields[6]), int(fields[9]))
            except ValueError:
                pass
    return counters


def parse_processes(output):
    processes = []
    for line in output.splitlines():
        fields = line.strip().split(None, 3)
        if len(fields) == 4:
            try:
                processes.append({'pid': int(fields[0]), 'cpu': float(fields[1]),
                                  'memory': int(fields[2]) * 1024, 'name': Path(fields[3]).name})
            except ValueError:
                continue
    return sorted(processes, key=lambda item: item['cpu'], reverse=True)[:5]


class CodexUsage:
    """Parse only usage events; never expose conversations, prompts, or credentials."""
    def __init__(self, home):
        self.home = home
        self.cache = {}
        self.last_scan = 0
        self.result = {}

    def read(self):
        if time.monotonic() - self.last_scan < 30:
            return self.result
        self.last_scan = time.monotonic()
        today = dt.datetime.now().astimezone().date()
        # Include yesterday for sessions spanning midnight. Cap work on large installations.
        folders = [self.home / 'sessions' / (today - dt.timedelta(days=i)).strftime('%Y/%m/%d') for i in range(2)]
        paths = set()
        for folder in folders:
            if folder.exists():
                paths.update(folder.glob('*.jsonl'))
        # Sessions created earlier can still be active today.
        if self.home.joinpath('sessions').exists():
            paths.update(p for p in self.home.joinpath('sessions').glob('*/*/*/*.jsonl') if p.stat().st_mtime >= time.time() - 86400)
        paths = sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)[:200]
        tokens = 0
        sessions = 0
        latest_limit = None
        latest_time = ''
        for path in paths:
            try:
                stat = path.stat()
                signature = (stat.st_mtime_ns, stat.st_size)
                cached = self.cache.get(str(path))
                if cached and cached[0] == signature and cached[1] == today:
                    info = cached[2]
                else:
                    info = self.parse_file(path, today)
                    self.cache[str(path)] = (signature, today, info)
                tokens += info['tokens']
                sessions += bool(info['events'])
                if info['limit_time'] > latest_time:
                    latest_time, latest_limit = info['limit_time'], info['limits']
            except (OSError, ValueError):
                continue
        self.result = {'tokens_today': tokens, 'sessions_today': sessions, 'limits': latest_limit,
                       'updated_at': latest_time or None, 'available': bool(paths),
                       'scope': 'Local session usage; up to 200 recently modified sessions. Quotas are last reported snapshots.'}
        return self.result

    @staticmethod
    def parse_file(path, today):
        info = {'tokens': 0, 'events': 0, 'limits': None, 'limit_time': ''}
        previous = 0
        with path.open(errors='replace') as handle:
            for line in handle:
                # Avoid decoding prompt/response content.
                if '"token_count"' not in line:
                    continue
                try:
                    event = json.loads(line)
                    payload = event.get('payload', {})
                    if payload.get('type') != 'token_count':
                        continue
                    timestamp = event.get('timestamp', '')
                    event_date = dt.datetime.fromisoformat(timestamp.replace('Z', '+00:00')).astimezone().date()
                    usage = payload.get('info') or {}
                    total = (usage.get('total_token_usage') or {}).get('total_tokens')
                    if isinstance(total, (int, float)):
                        delta = max(0, total - previous)
                        previous = total
                    else:
                        delta = (usage.get('last_token_usage') or {}).get('total_tokens', 0)
                    if event_date == today and delta:
                        info['tokens'] += delta
                        info['events'] += 1
                    limits = payload.get('rate_limits')
                    if limits and timestamp > info['limit_time']:
                        # Explicit allowlist: no account details or transcript fields.
                        info['limits'] = {key: {field: value.get(field) for field in ('used_percent', 'window_minutes', 'resets_at')}
                                          for key in ('primary', 'secondary') if isinstance((value := limits.get(key)), dict)}
                        info['limit_time'] = timestamp
                except (ValueError, TypeError, AttributeError):
                    continue
        return info


class SpeedTest:
    """An explicit, bounded transfer test against Cloudflare; never runs automatically."""
    def __init__(self):
        self.lock = threading.Lock()
        self.result = {'state': 'idle'}
        self.started = 0

    def read(self):
        with self.lock:
            return dict(self.result)

    def start(self):
        with self.lock:
            if self.result['state'] == 'running' or time.monotonic() - self.started < 60:
                return False
            self.started = time.monotonic()
            self.result = {'state': 'running', 'timestamp': time.time()}
        threading.Thread(target=self.run, daemon=True).start()
        return True

    def run(self):
        try:
            # Small fixed-size requests cap data usage and include HTTPS overhead.
            headers = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://speed.cloudflare.com/'}
            started = time.monotonic()
            with urlopen(Request('https://speed.cloudflare.com/__down?bytes=0', headers=headers), timeout=10) as response:
                response.read(1024)
            latency = (time.monotonic() - started) * 1000
            started = time.monotonic()
            with urlopen(Request('https://speed.cloudflare.com/__down?bytes=10000000', headers=headers), timeout=20) as response:
                size = len(response.read(10000001))
            download = size * 8 / max(.001, time.monotonic() - started) / 1e6
            payload = bytes(1000000)
            started = time.monotonic()
            request = Request('https://speed.cloudflare.com/__up', data=payload,
                              headers={**headers, 'Content-Type': 'application/octet-stream'}, method='POST')
            with urlopen(request, timeout=20) as response:
                response.read(4096)
            upload = len(payload) * 8 / max(.001, time.monotonic() - started) / 1e6
            result = {'state': 'done', 'timestamp': time.time(), 'download_mbps': round(download, 1),
                      'upload_mbps': round(upload, 1), 'latency_ms': round(latency)}
        except Exception:
            result = {'state': 'error', 'timestamp': time.time(), 'error': 'Speed test could not finish. Check internet access and try again.'}
        with self.lock:
            self.result = result


class Monitor:
    def __init__(self, data_dir, codex_home):
        self.lock = threading.Lock()
        self.snapshot = {'status': 'starting', 'timestamp': time.time()}
        self.stop = threading.Event()
        self.db_path = data_dir / 'history.sqlite3'
        with sqlite3.connect(self.db_path) as db:
            db.execute('CREATE TABLE IF NOT EXISTS samples (time REAL, cpu REAL, memory REAL, down REAL, up REAL)')
            db.execute('CREATE INDEX IF NOT EXISTS samples_time ON samples(time)')
        self.codex = CodexUsage(codex_home)
        self.speed = SpeedTest()
        self.total_memory = int(command(['/usr/sbin/sysctl', '-n', 'hw.memsize']) or 0)
        self.cores = int(command(['/usr/sbin/sysctl', '-n', 'hw.logicalcpu']) or 0)
        self.previous_net = None
        self.previous_time = None
        self.transferred = [0, 0]
        self.slow = {}
        self.last_slow = 0
        self.last_store = 0

    def read(self):
        with self.lock:
            return {**self.snapshot, 'speed_test': self.speed.read()}

    def history(self, hours=1):
        with sqlite3.connect(self.db_path) as db:
            # Bound output to ~240 points for any time range.
            rows = db.execute('SELECT AVG(time), AVG(cpu), AVG(memory), AVG(down), AVG(up) FROM samples WHERE time > ? GROUP BY CAST(time / ? AS INTEGER) ORDER BY AVG(time)',
                              (time.time() - hours * 3600, max(15, hours * 15))).fetchall()
        return [dict(zip(('time', 'cpu', 'memory', 'down', 'up'), row)) for row in rows]

    def collect(self):
        now = time.time()
        cpu = parse_cpu(command(['/usr/bin/top', '-l', '1', '-n', '0']))
        memory = parse_memory(command(['/usr/bin/vm_stat']), self.total_memory)
        counters = parse_network(command(['/usr/sbin/netstat', '-ibn']))
        network = {'down': None, 'up': None, 'downloaded': self.transferred[0], 'uploaded': self.transferred[1]}
        if self.previous_net is not None and counters:
            elapsed = now - self.previous_time
            # Only physical interfaces; do not double-count VPN/tunnel traffic.
            names = [name for name in counters if name.startswith('en') and name in self.previous_net]
            if names:
                delta = [sum(max(0, counters[n][i] - self.previous_net[n][i]) for n in names) for i in range(2)]
                self.transferred = [self.transferred[i] + delta[i] for i in range(2)]
                network = dict(zip(('down', 'up'), [round(value / elapsed) for value in delta]))
                network.update(downloaded=self.transferred[0], uploaded=self.transferred[1])
        self.previous_net, self.previous_time = counters, now
        processes = parse_processes(command(['/bin/ps', '-axo', 'pid=,%cpu=,rss=,comm=']))
        if now - self.last_slow >= 30:
            battery_output = command(['/usr/bin/pmset', '-g', 'batt'])
            battery_percent = number(battery_output, r'(\d+)%;')
            disk = shutil.disk_usage(str(ROOT))
            pressure = command(['/usr/bin/memory_pressure', '-Q'])
            free_percent = number(pressure, r'System-wide memory free percentage:\s*(\d+)%')
            swap_text = command(['/usr/sbin/sysctl', '-n', 'vm.swapusage'])
            self.slow = {'battery': {'percent': battery_percent, 'state': 'Charging' if '; charging;' in battery_output else 'Charged' if '; charged;' in battery_output else 'On battery' if 'Battery Power' in battery_output else 'AC power',
                                     'remaining': (re.search(r'(\d+:\d+) remaining', battery_output).group(1) if re.search(r'(\d+:\d+) remaining', battery_output) else None)},
                         'disk': {'free': disk.free, 'total': disk.total},
                         'memory_free_percent': free_percent,
                         'swap_mb': number(swap_text, r'used\s*=\s*([\d.]+)M'),
                         'boot_time': number(command(['/usr/sbin/sysctl', '-n', 'kern.boottime']), r'sec = (\d+)')}
            self.last_slow = now
        errors = []
        if cpu is None:
            errors.append('CPU metrics unavailable. Run the server from Terminal with macOS process access.')
        if not counters:
            errors.append('Network counters unavailable.')
        if memory is None:
            errors.append('Memory metrics unavailable.')
        snapshot = {'status': 'ok' if not errors else 'partial', 'timestamp': now, 'hostname': socket.gethostname().split('.')[0],
                    'cpu': cpu, 'cores': self.cores, 'memory': memory, 'network': network,
                    'processes': processes, 'codex': self.codex.read(), 'errors': errors, **self.slow}
        with self.lock:
            self.snapshot = snapshot
        if now - self.last_store >= 15:
            with sqlite3.connect(self.db_path) as db:
                db.execute('INSERT INTO samples VALUES (?,?,?,?,?)', (now, cpu, memory['percent'] if memory else None, network['down'], network['up']))
                db.execute('DELETE FROM samples WHERE time < ?', (now - 7 * 86400,))
            self.last_store = now

    def run(self):
        while not self.stop.is_set():
            start = time.monotonic()
            try:
                self.collect()
            except Exception:
                with self.lock:
                    self.snapshot = {**self.snapshot, 'status': 'error', 'errors': ['Collection failed; retrying.']}
            self.stop.wait(max(.2, 3 - (time.monotonic() - start)))


def fmt_bytes(value):
    if value is None:
        return '—'
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if abs(value) < 1000:
            return f'{value:.1f} {unit}'
        value /= 1000
    return f'{value:.1f} PB'


def eink_page(data, interval):
    esc = lambda value: html.escape(str(value))
    mem = data.get('memory') or {}
    network = data.get('network') or {}
    codex = data.get('codex') or {}
    battery = data.get('battery') or {}
    disk = data.get('disk') or {}
    rows = ''.join(f'<tr><td>{esc(p["name"])}</td><td>{p["cpu"]:.1f}%</td><td>{fmt_bytes(p["memory"])}</td></tr>' for p in data.get('processes', [])[:5])
    limits = ''
    for name, quota in (codex.get('limits') or {}).items():
        reset = quota.get('resets_at')
        reset_label = dt.datetime.fromtimestamp(reset).astimezone().strftime('%d %b %H:%M') if isinstance(reset, (int, float)) else 'unknown'
        minutes = quota.get('window_minutes')
        label = f'{minutes / 60:g}-hour' if isinstance(minutes, (int, float)) else name.title()
        limits += f'<p>{esc(label)}: {esc(quota.get("used_percent"))}% used · resets {esc(reset_label)}</p>'
    updated = dt.datetime.fromtimestamp(data['timestamp']).astimezone().strftime('%d %b %H:%M:%S')
    quota_updated = codex.get('updated_at')
    try:
        quota_updated = dt.datetime.fromisoformat(quota_updated.replace('Z', '+00:00')).astimezone().strftime('%d %b %H:%M')
    except (ValueError, AttributeError):
        quota_updated = 'unavailable'
    refresh = f'<meta http-equiv="refresh" content="{interval}">' if interval else ''
    options = ''.join(f'<option value="{v}" {"selected" if interval == v else ""}>{label}</option>' for v, label in [(0, 'Manual'), (30, '30 sec'), (60, '1 min'), (300, '5 min')])
    cpu = data.get('cpu')
    cpu = f'{cpu}%' if cpu is not None else '—'
    memory = f'{mem["percent"]}%' if 'percent' in mem else '—'
    battery_label = f'{battery["percent"]}%' if battery.get('percent') is not None else '—'
    uptime = max(0, int(time.time() - data['boot_time'])) if data.get('boot_time') else None
    uptime_label = f'{uptime // 86400}d {uptime % 86400 // 3600}h' if uptime is not None else '—'
    alerts = ' · '.join(data.get('errors', []))
    if time.time() - data['timestamp'] > 20:
        alerts = 'Readings are stale. ' + alerts
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">{refresh}<title>Desk Monitor · E-ink</title>
<style>
*{{box-sizing:border-box}}html,body{{height:100%;margin:0;overflow:hidden}}body{{padding:1vh 2vw;font:1.8vmin Georgia,serif;color:#000;background:#fff}}header{{height:14%;overflow:hidden}}h1{{font: bold 2.8vmin Arial,sans-serif;margin:0 0 .6vh}}p{{margin:.8vh 0;line-height:1.25}}a,button,select{{color:#000;background:#fff;font:inherit}}a{{margin-right:2vw}}form{{display:inline}}button,select{{border:1px solid #000;padding:.3vh .5vw}}.tiles{{width:100%;height:82%;table-layout:fixed;border-collapse:collapse}}.tiles>tbody>tr{{height:33.333%}}.tiles>tbody>tr>td{{width:50%;vertical-align:top;border:1px solid #000;padding:1.4vh 1.5vw;overflow:hidden}}h2{{font:2vmin 'Courier New',monospace;margin:0 0 1vh;white-space:nowrap}}strong{{font:5.4vmin Arial,sans-serif;display:block;margin:1vh 0;font-variant-numeric:tabular-nums}}.small{{font-size:1.5vmin}}.process-list{{width:100%;table-layout:fixed;border-collapse:collapse;font-size:1.5vmin}}.process-list td,.process-list th{{padding:.7vh 0;text-align:right;border-bottom:1px solid #000;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-weight:normal}}.process-list td:first-child,.process-list th:first-child{{width:48%;text-align:left}}footer{{height:4%;padding-top:.7vh;font-size:1.5vmin;overflow:hidden;white-space:nowrap}}
</style></head><body>
<header><h1>DESK / MONITOR · {esc(data.get('hostname', 'Mac'))}</h1><p>{esc(updated)} · <a href="/eink?refresh={interval}">Refresh now</a><a href="/">Live view</a></p><form method="get" action="/eink"><label>Refresh <select name="refresh">{options}</select></label> <button>Apply</button></form></header>
<table class="tiles" aria-label="System dashboard"><tbody>
<tr><td><h2>01 / CODEX</h2><strong>{codex.get('tokens_today', 0):,}</strong><p>tokens today · {codex.get('sessions_today', 0)} local sessions</p>{limits or '<p>Quota snapshot unavailable</p>'}<p class="small">Quota last reported: {esc(quota_updated)}</p></td>
<td><h2>02 / CPU</h2><strong>{esc(cpu)}</strong><p>Total processor utilization</p><p>{esc(data.get('cores') or '—')} logical cores</p></td></tr>
<tr><td><h2>03 / MEMORY</h2><strong>{esc(memory)}</strong><p>{fmt_bytes(mem.get('used'))} / {fmt_bytes(mem.get('total'))}</p><p class="small">Compressed {fmt_bytes(mem.get('compressed'))}</p></td>
<td><h2>04 / NETWORK</h2><strong>↓ {fmt_bytes(network.get('down'))}/s</strong><p>↑ {fmt_bytes(network.get('up'))}/s</p><p class="small">Traffic, not a speed test</p></td></tr>
<tr><td><h2>05 / TOP PROCESSES</h2><table class="process-list"><tr><th>Process</th><th>CPU</th><th>Memory</th></tr>{rows or '<tr><td colspan="3">Unavailable</td></tr>'}</table></td>
<td><h2>06 / SYSTEM</h2><strong>{esc(battery_label)}</strong><p>{esc(battery.get('state', 'Unknown'))}</p><p>Disk {fmt_bytes(disk.get('free'))} free</p><p>Uptime {esc(uptime_label)}</p></td></tr>
</tbody></table><footer>{esc(alerts) if alerts else 'LOCAL MACHINE. LOCAL DATA. · ' + ('Manual refresh' if not interval else f'Refreshes every {interval} seconds')}</footer></body></html>'''


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # Do not log pairing tokens or query strings.
        pass

    def send(self, body, mime='text/html; charset=utf-8', status=200, cookie=None):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'")
        if cookie:
            self.send_header('Set-Cookie', cookie)
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        cookies = http.cookies.SimpleCookie()
        try:
            cookies.load(self.headers.get('Cookie', ''))
        except http.cookies.CookieError:
            return False
        value = cookies.get('desk_session')
        return bool(value and hmac.compare_digest(value.value, self.server.cookie))

    def do_POST(self):
        # Custom same-origin header prevents cross-origin form requests from starting tests.
        if not self.authorized():
            self.send('Pairing required', 'text/plain', 401)
            return
        if self.headers.get('X-Desk-Request') != '1':
            self.send('Invalid request', 'text/plain', 403)
            return
        if self.path == '/api/speed-test':
            started = self.server.monitor.speed.start()
            self.send(json.dumps({'started': started, **self.server.monitor.speed.read()}), 'application/json', 202 if started else 429)
        else:
            self.send('Not found', 'text/plain', 404)

    def do_GET(self):
        parsed = urlsplit(self.path)
        query = parse_qs(parsed.query)
        provided = query.get('key', [''])[0]
        if provided and hmac.compare_digest(provided, self.server.token):
            self.send_response(303)
            self.send_header('Location', '/eink' if parsed.path == '/eink' else '/')
            self.send_header('Set-Cookie', f'desk_session={self.server.cookie}; HttpOnly; SameSite=Strict; Path=/; Max-Age=31536000')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if not self.authorized():
            self.send('<!doctype html><html><meta name="viewport" content="width=device-width"><title>Pair Desk Monitor</title><body style="font:20px sans-serif;max-width:520px;margin:60px auto;padding:20px;color:black;background:white"><h1>Desk Monitor</h1><p>Enter the pairing key printed in your Mac’s Terminal.</p><form method="get"><label>Pairing key <input name="key" type="password" required></label> <button>Connect</button></form></body></html>', status=401)
            return
        if parsed.path == '/api/metrics':
            self.send(json.dumps(self.server.monitor.read()), 'application/json')
        elif parsed.path == '/api/history':
            try:
                hours = min(168, max(1, int(query.get('hours', ['1'])[0])))
            except ValueError:
                hours = 1
            self.send(json.dumps(self.server.monitor.history(hours)), 'application/json')
        elif parsed.path == '/eink':
            try:
                interval = int(query.get('refresh', ['60'])[0])
            except ValueError:
                interval = 60
            interval = interval if interval in (0, 30, 60, 300) else 60
            self.send(eink_page(self.server.monitor.read(), interval))
        elif parsed.path in ('/', '/static/style.css', '/static/app.js'):
            filename, mime = {'/': ('static/index.html', 'text/html; charset=utf-8'), '/static/style.css': ('static/style.css', 'text/css'), '/static/app.js': ('static/app.js', 'application/javascript')}[parsed.path]
            self.send((ROOT / filename).read_bytes(), mime)
        else:
            self.send('Not found', 'text/plain', 404)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='0.0.0.0', help='Use 127.0.0.1 for Mac-only access')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--data-dir', type=Path, default=ROOT / '.data')
    args = parser.parse_args()
    args.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    token_path = args.data_dir / 'pairing-key'
    if not token_path.exists():
        fd = os.open(token_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as handle:
            handle.write('jaiswal-abhi')
    token = token_path.read_text().strip()
    monitor = Monitor(args.data_dir, Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex'))))
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.monitor, server.token = monitor, token
    server.cookie = hashlib.sha256(('desk-monitor:' + token).encode()).hexdigest()
    worker = threading.Thread(target=monitor.run, daemon=True)
    worker.start()
    lan = command(['/usr/sbin/ipconfig', 'getifaddr', 'en0']) or command(['/usr/sbin/ipconfig', 'getifaddr', 'en1'])
    print(f'\nDesk Monitor\nLocal: http://localhost:{args.port}/?key={token}', flush=True)
    if lan and args.host != '127.0.0.1':
        print(f'Desk device: http://{lan}:{args.port}/?key={token}\nKindle: http://{lan}:{args.port}/eink?key={token}', flush=True)
    print(f'Pairing key: {token}\nKeep this Terminal running. Press Ctrl+C to stop.\n', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        monitor.stop.set()
        server.server_close()


if __name__ == '__main__':
    main()
