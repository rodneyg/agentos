#!/usr/bin/env python3
"""Route contract test for check_safedose_ping. Usage: test_prod_smoke_ping.py [runner]
Loads only the runner's functions and serves fixtures on loopback. No live requests."""
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

runner = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name('prod_smoke.sh')
source = runner.read_text()
functions, found, _ = source.partition('\nsafedose=https://')
assert found, 'runner layout changed'
ROOT = '{"ok":true,"service":"safedose"}'
PONG = '{"ok":true,"message":"pong"}'
APP = '<meta name="apple-mobile-web-app-title" content="SafeDose">'
J = 'application/json; charset=utf-8'
state = {}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        code, kind, body = state['reply']
        self.send_response(code)
        self.send_header('Content-Type', kind)
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *args):
        pass


server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{server.server_port}'
cases = [
    ('root healthy', '/ping', (200, J, ROOT), 'PASS'),
    ('api healthy', '/api/ping', (200, J, PONG), 'PASS'),
    ('root gets pong body', '/ping', (200, J, PONG), 'FAIL'),
    ('api gets root body', '/api/ping', (200, J, ROOT), 'FAIL'),
    ('root not ok', '/ping', (200, J, '{"ok":false,"service":"safedose"}'), 'FAIL'),
    ('root server error', '/ping', (503, J, ROOT), 'FAIL'),
    ('root app fallback', '/ping', (200, 'text/html', APP), 'SKIP'),
    ('api app fallback', '/api/ping', (200, 'text/html', APP), 'FAIL'),
]
bad = 0
for name, path, reply, want in cases:
    state['reply'] = reply
    optional = 'if-deployed' if path == '/ping' else ''
    script = functions + f"\nsafedose_marker='name=\"apple-mobile-web-app-title\" content=\"SafeDose\"'\ncheck_safedose_ping '{base}{path}' {optional}\n"
    out = subprocess.run(['/bin/bash', '-c', script], capture_output=True, text=True, timeout=30).stdout
    got = out.rstrip('\n').split('\t')[-1]
    bad += got != want
    print(f"{'ok' if got == want else 'NOT OK'}\t{name}\twant={want}\tgot={got}")
server.shutdown()
print(f'{len(cases) - bad} of {len(cases)} passed')
sys.exit(1 if bad else 0)
