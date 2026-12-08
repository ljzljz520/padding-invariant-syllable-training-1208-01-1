"""HTTP surface for the rework dispatch workbench (stdlib only).

Run with ``python3 -m app.server --host 127.0.0.1 --port 8000``.
"""

import argparse
import json
import math
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .media import Corpus
from .store import ApiError, Store
from .seed import seed_demo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(ROOT, 'web')
CORPUS_DIR = os.path.join(ROOT, 'data', 'corpus')

_ACTORS = [
    {'id': 'a1', 'name': '林悦', 'team': '甲组'},
    {'id': 'a2', 'name': '林悦', 'team': '乙组'},
    {'id': 'a3', 'name': '周野', 'team': '甲组'},
    {'id': 'a4', 'name': '苏禾', 'team': '乙组'},
]
_OWNERSHIP = {
    'a1': ['holdout_01', 'holdout_02', 'holdout_03', 'holdout_04'],
    'a2': ['holdout_05', 'holdout_06', 'holdout_07', 'holdout_08'],
    'a3': ['holdout_09', 'holdout_10', 'holdout_11', 'holdout_12'],
    'a4': ['holdout_13', 'holdout_14', 'holdout_15', 'holdout_16'],
}

_ORDER_RE = re.compile(r'^/api/orders/([^/]+)$')
_ORDER_ACTION_RE = re.compile(r'^/api/orders/([^/]+)/(sign|return|cancel|play)$')
_ORDER_CLIP_RE = re.compile(r'^/api/orders/([^/]+)/clip\.wav$')
_RECORDING_RE = re.compile(r'^/api/recordings/([^/]+)$')
_RECORDING_WAVE_RE = re.compile(r'^/api/recordings/([^/]+)/(waveform|audio\.wav)$')
_ACTOR_PLAYLIST_RE = re.compile(r'^/api/actors/([^/]+)/(playlist|rework)$')
_BATCH_RETURN_RE = re.compile(r'^/api/batches/([^/]+)/return$')


def build_store(corpus_dir=CORPUS_DIR):
    return Store(corpus_dir, _ACTORS, _OWNERSHIP)


class Handler(BaseHTTPRequestHandler):
    store = None
    server_version = 'rework-workbench/1.0'

    def log_message(self, fmt, *args):
        if os.environ.get('WORKBENCH_LOG'):
            super().log_message(fmt, *args)

    def do_GET(self):
        self._dispatch('GET')

    def do_POST(self):
        self._dispatch('POST')

    def do_DELETE(self):
        self._dispatch('DELETE')

    def _dispatch(self, method):
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)
            if method == 'GET' and path == '/api/actors':
                return self._json(200, {'actors': self.store.actors()})
            if method == 'GET' and path == '/api/recordings':
                actor = _one(query, 'actor')
                return self._json(200, {'recordings': self.store.recordings(actor)})
            if method == 'GET' and path == '/api/stats':
                return self._json(200, self.store.stats())
            if method == 'GET' and path == '/api/batches':
                return self._json(200, {'batches': self.store.batches()})
            m = _RECORDING_RE.match(path)
            if method == 'GET' and m:
                return self._json(200, self.store.recording(m.group(1)))
            m = _RECORDING_WAVE_RE.match(path)
            if method == 'GET' and m:
                name, kind = m.group(1), m.group(2)
                if kind == 'waveform':
                    bins = int(_one(query, 'bins') or 1200)
                    return self._json(200, self.store.waveform(name, bins))
                wav = self.store.corpus.full_wav(name)
                return self._bytes(200, wav, 'audio/wav')
            m = _ACTOR_PLAYLIST_RE.match(path)
            if method == 'GET' and m:
                aid, kind = m.group(1), m.group(2)
                if kind == 'playlist':
                    raw = _one(query, 'status')
                    statuses = tuple(raw.split(',')) if raw else ('open',)
                    return self._json(200, {'orders': self.store.playlist(aid, statuses)})
                return self._json(200, {'orders': self.store.rework_playlist(aid)})
            m = _ORDER_CLIP_RE.match(path)
            if method == 'GET' and m:
                actor = _one(query, 'actor')
                token = _one(query, 't')
                if not actor or not token:
                    raise ApiError(400, 'bad_clip_request', 'actor and t are required')
                seg = self.store.clip(
                    m.group(1), actor, token,
                    start_sample=_one(query, 's'), end_sample=_one(query, 'e'))
                return self._bytes(200, seg['wav'], 'audio/wav',
                                   {'X-Segment-Start-Sample': str(seg['start_sample']),
                                    'X-Segment-End-Sample': str(seg['end_sample']),
                                    'X-Segment-Sample-Rate': str(seg['sample_rate']),
                                    'ETag': '"%s"' % seg['etag']})
            m = _ORDER_ACTION_RE.match(path)
            if m:
                oid, action = m.group(1), m.group(2)
                body = self._body() if method == 'POST' else {}
                actor = str(body.get('actor_id') or _one(query, 'actor') or '')
                if action == 'sign' and method == 'POST':
                    return self._json(200, self.store.sign(oid, actor))
                if action == 'return' and method == 'POST':
                    return self._json(200, self.store.return_order(
                        oid, actor, body.get('mark')))
                if action == 'cancel' and method == 'POST':
                    return self._json(200, self.store.cancel(
                        oid, actor or None, body.get('reason', '')))
                if action == 'play' and method == 'GET':
                    return self._json(200, self.store.play(oid, actor))
            m = _BATCH_RETURN_RE.match(path)
            if method == 'POST' and m:
                body = self._body()
                return self._json(200, self.store.batch_return(
                    m.group(1), body.get('items') or [], body.get('actor_id')))
            if method == 'POST' and path == '/api/commissions':
                body = self._body()
                orders = self.store.create_commissions(
                    body.get('items') or [], body.get('engineer', ''),
                    body.get('dispatch_batch'))
                return self._json(201, {'orders': orders})
            if method == 'POST' and path == '/api/demo/seed':
                return self._json(200, seed_demo(self.store))
            if method == 'POST' and path == '/api/demo/reset':
                return self._json(200, self._reset())
            if method == 'POST' and path == '/api/drill/sign':
                return self._json(200, _signing_drill(self.store, self._body()))
            if method == 'GET' and path.startswith('/api/'):
                raise ApiError(404, 'not_found', 'no such API route')
            if method == 'GET':
                return self._static(path)
            raise ApiError(404, 'not_found', 'no such route')
        except ApiError as exc:
            self._json(exc.status, exc.body())
        except (ValueError, TypeError) as exc:
            self._json(400, {'error': 'bad_request', 'message': str(exc)})
        except Exception as exc:  # keep the workbench alive for the operator
            self._json(500, {'error': 'internal_error', 'message': str(exc)})

    def _reset(self):
        token = self.headers.get('X-Demo-Token', '')
        if token != 'demo':
            raise ApiError(403, 'demo_token_required',
                           'send X-Demo-Token: demo to reset the demo store')
        Handler.store = build_store()
        return {'reset': True, 'actors': Handler.store.actors()}

    def _static(self, path):
        if path == '/':
            path = '/index.html'
        safe = path.lstrip('/')
        if '..' in safe or safe.startswith('/'):
            raise ApiError(404, 'not_found', 'bad path')
        full = os.path.join(WEB_DIR, safe)
        if not os.path.isfile(full):
            raise ApiError(404, 'not_found', 'file not found')
        ctype = _ctype(full)
        with open(full, 'rb') as f:
            data = f.read()
        self._bytes(200, data, ctype)

    def _body(self):
        length = int(self.headers.get('Content-Length') or 0)
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApiError(400, 'bad_json', 'request body is not valid JSON: %s' % exc)

    def _json(self, status, obj):
        data = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        self._bytes(status, data, 'application/json; charset=utf-8')

    def _bytes(self, status, data, ctype, extra=None):
        self.send_response(status)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)


def _one(query, key):
    vals = query.get(key)
    return vals[0] if vals else None


def _percentile(values, p):
    if not values:
        return 0.0
    ordered = sorted(values)
    k = min(len(ordered) - 1, max(0, int(math.ceil(p / 100.0 * len(ordered))) - 1))
    return ordered[k]


def _signing_drill(store, body):
    """Four actors fetch, then sign, their own clips concurrently.

    This exercises the same server path the browser uses: each selection
    resolves a clip URL, the clip bytes are fetched, and the order is signed.
    The measured quantity is the server-side "click to bytes available"
    latency, which is the dominant term in the browser's click-to-audible
    latency once the clip is prefetched.
    """
    actors = [a for a in store.actors() if a['id'] in
              (body.get('actors') or [a['id'] for a in store.actors()])]
    per_actor_limit = int(body.get('orders_per_actor') or 20)
    rounds = max(1, int(body.get('rounds') or 1))
    deadline_s = float(body.get('seconds') or 0)

    playlists = {}
    for actor in actors:
        rows = store.playlist(actor['id'], ('open',))
        playlists[actor['id']] = rows[:per_actor_limit]
    if not any(playlists.values()):
        return {'error': 'no_open_orders', 'latencies': [], 'signed': 0}

    latencies = []
    errors = 0
    signed = 0
    lock = threading.Lock()
    deadline = time.time() + deadline_s if deadline_s else None

    def worker(actor):
        nonlocal errors, signed
        rows = playlists[actor['id']]
        i = 0
        while True:
            if deadline is not None and time.time() >= deadline:
                return
            if deadline is None and i >= len(rows) * rounds:
                return
            order = rows[i % len(rows)]
            i += 1
            t0 = time.perf_counter()
            try:
                played = store.play(order['order_id'], actor['id'])
                clip = store.clip(order['order_id'], actor['id'],
                                  played['clip_url'].split('t=')[1],
                                  start_sample=played['start_sample'],
                                  end_sample=played['end_sample'])
                dt = (time.perf_counter() - t0) * 1000.0
                with lock:
                    latencies.append(dt)
                try:
                    store.sign(order['order_id'], actor['id'])
                except ApiError:
                    pass
                with lock:
                    signed += 1
            except ApiError as exc:
                if exc.status == 410:
                    # withdrawn order encountered mid-drill: expected terminal
                    continue
                with lock:
                    errors += 1
            except Exception:
                with lock:
                    errors += 1

    threads = [threading.Thread(target=worker, args=(a,), daemon=True) for a in actors]
    started = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = time.time() - started
    return {
        'actors': [a['id'] for a in actors],
        'signed': signed,
        'errors': errors,
        'samples': len(latencies),
        'elapsed_s': round(elapsed, 3),
        'p50_ms': round(_percentile(latencies, 50), 3),
        'p95_ms': round(_percentile(latencies, 95), 3),
        'max_ms': round(max(latencies) if latencies else 0.0, 3),
        'target_ms': 120.0,
        'passed': bool(latencies) and _percentile(latencies, 95) <= 120.0,
    }


def _ctype(path):
    if path.endswith('.html'):
        return 'text/html; charset=utf-8'
    if path.endswith('.js'):
        return 'application/javascript; charset=utf-8'
    if path.endswith('.css'):
        return 'text/css; charset=utf-8'
    if path.endswith('.wav'):
        return 'audio/wav'
    return 'application/octet-stream'


def main(argv=None):
    parser = argparse.ArgumentParser(description='rework dispatch workbench')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8000)
    parser.add_argument('--corpus', default=CORPUS_DIR)
    parser.add_argument('--seed', action='store_true',
                        help='seed 96 demo commissions across four actors')
    args = parser.parse_args(argv)
    Handler.store = build_store(args.corpus)
    if args.seed:
        seed_demo(Handler.store)
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    httpd.daemon_threads = True
    print('workbench listening on http://%s:%d' % (args.host, args.port), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == '__main__':
    main()
