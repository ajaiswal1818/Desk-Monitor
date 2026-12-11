"""Check an already-running server; run from the project root."""
import hashlib
import json
from pathlib import Path
import urllib.error
import urllib.request

key = Path('.data/pairing-key').read_text().strip()
cookie = hashlib.sha256(('desk-monitor:' + key).encode()).hexdigest()
base = 'http://127.0.0.1:8765'
try:
    urllib.request.urlopen(base + '/api/metrics', timeout=10)
    raise AssertionError('Unauthenticated access should be denied')
except urllib.error.HTTPError as error:
    assert error.code == 401
    print('Unauthenticated API: denied')
for path in ['/api/metrics', '/api/history', '/', '/eink?refresh=0', '/static/style.css', '/static/app.js']:
    request = urllib.request.Request(base + path, headers={'Cookie': 'desk_session=' + cookie})
    with urllib.request.urlopen(request, timeout=10) as response:
        body = response.read()
        assert response.status == 200
        print(path, response.status, len(body), 'bytes')
        if path == '/api/metrics':
            data = json.loads(body)
            print(json.dumps({k: data.get(k) for k in ['status', 'cpu', 'memory', 'network', 'cores', 'errors', 'codex']}, indent=2))
            assert data['cpu'] is not None
            assert data['memory'] is not None
            assert data['network']['down'] is not None
        if path == '/eink?refresh=0':
            assert b'<script' not in body
            assert b'http-equiv="refresh"' not in body
print('Smoke checks passed')
# Pairing via URL must set a cookie and strip the key from the address.
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        return None
try:
    urllib.request.build_opener(NoRedirect).open(base + '/?key=' + key, timeout=10)
    raise AssertionError('Expected pairing redirect')
except urllib.error.HTTPError as error:
    assert error.code == 303
    assert error.headers['Location'] == '/'
    assert 'HttpOnly' in error.headers['Set-Cookie']
print('Pairing redirect: passed')
request = urllib.request.Request(base + '/api/speed-test', data=b'', method='POST', headers={'Cookie': 'desk_session=' + cookie})
try:
    urllib.request.urlopen(request, timeout=10)
    raise AssertionError('Expected cross-origin protection')
except urllib.error.HTTPError as error:
    assert error.code == 403
print('Speed-test request protection: passed')

if '--speed' in __import__('sys').argv:
    import time
    request.add_header('X-Desk-Request', '1')
    with urllib.request.urlopen(request, timeout=10) as response:
        assert response.status == 202
    deadline = time.monotonic() + 55
    while time.monotonic() < deadline:
        time.sleep(1)
        metrics = urllib.request.Request(base + '/api/metrics', headers={'Cookie': 'desk_session=' + cookie})
        with urllib.request.urlopen(metrics, timeout=10) as response:
            result = json.load(response)['speed_test']
        if result['state'] != 'running':
            print('Speed test:', json.dumps(result))
            assert result['state'] == 'done', result
            break
    else:
        raise AssertionError('Speed-test timeout')
