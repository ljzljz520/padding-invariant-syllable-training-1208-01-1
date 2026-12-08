"""HTTP-level tests: spin the real server on an ephemeral port and exercise it.

    python3 -m unittest discover -s tests -p 'test_*.py' -v
"""

import io
import json
import math
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
import wave
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import server  # noqa: E402


def _start(seed=True):
    server.Handler.store = server.build_store(os.path.join(ROOT, 'data', 'corpus'))
    if seed:
        server.seed_demo(server.Handler.store)
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, 'http://127.0.0.1:%d' % httpd.server_address[1]


class HttpAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd, cls.base = _start(True)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def get(self, path):
        with urllib.request.urlopen(self.base + path) as r:
            return r.status, r.read(), dict(r.headers)

    def get_json(self, path):
        return json.loads(self.get(path)[1])

    def post(self, path, obj, headers=None):
        req = urllib.request.Request(
            self.base + path, data=json.dumps(obj).encode('utf-8'),
            headers={'Content-Type': 'application/json', **(headers or {})},
            method='POST')
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_actors_and_recordings(self):
        payload = self.get_json('/api/actors')
        names = [a['name'] for a in payload['actors']]
        self.assertEqual(names.count('林悦'), 2)
        recs = self.get_json('/api/recordings?actor=a1')['recordings']
        self.assertEqual(len(recs), 4)

    def test_playlist_and_clip_headers(self):
        orders = self.get_json('/api/actors/a1/playlist?status=open')['orders']
        self.assertTrue(orders)
        order = orders[0]
        status, body, headers = self.get(order['clip_url'])
        self.assertEqual(status, 200)
        self.assertEqual(headers['Content-Type'], 'audio/wav')
        with wave.open(io.BytesIO(body), 'rb') as w:
            self.assertEqual(w.getnframes(),
                             order['end_sample'] - order['start_sample'])
        self.assertEqual(int(headers['X-Segment-Start-Sample']), order['start_sample'])
        self.assertEqual(int(headers['X-Segment-End-Sample']), order['end_sample'])

    def test_static_page_served(self):
        status, body, headers = self.get('/')
        self.assertEqual(status, 200)
        self.assertIn('text/html', headers['Content-Type'])
        self.assertIn('返工派单'.encode('utf-8'), body)
        status, body, _ = self.get('/app.js')
        self.assertEqual(status, 200)

    def test_wrong_actor_is_rejected(self):
        order = self.get_json('/api/actors/a1/playlist?status=open')['orders'][0]
        code, body = self.post('/api/orders/%s/sign' % order['order_id'],
                               {'actor_id': 'a2'})
        self.assertEqual(code, 403)
        self.assertEqual(body['error'], 'not_owner')

    def test_cancel_invalidates_clip_over_http(self):
        order = self.get_json('/api/actors/a3/playlist?status=open')['orders'][0]
        url = order['clip_url']
        self.assertEqual(self.get(url)[0], 200)
        code, body = self.post('/api/orders/%s/cancel' % order['order_id'],
                               {'actor_id': 'a3', 'reason': '撤单'})
        self.assertEqual(code, 200)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.get(url)
        self.assertEqual(ctx.exception.code, 410)
        code, body = self.post('/api/orders/%s/sign' % order['order_id'],
                               {'actor_id': 'a3'})
        self.assertEqual(code, 410)

    def test_batch_return_mixed_actors(self):
        store_open = self.get_json('/api/actors/a2/playlist?status=open')['orders'][:3]
        store_open2 = self.get_json('/api/actors/a4/playlist?status=open')['orders'][:3]
        items = []
        for order in store_open:
            items.append({'order_id': order['order_id'], 'actor_id': 'a2'})
        for order in store_open2:
            items.append({'order_id': order['order_id'], 'actor_id': 'a4'})
        code, body = self.post('/api/batches/edge_batch/return', {'items': items})
        self.assertEqual(code, 200)
        self.assertEqual(body['changed'], len(items))
        self.assertEqual(set(body['batch_id'].split('_')), {'edge', 'batch'})
        rework = self.get_json('/api/actors/a2/rework')['orders']
        ids = {o['order_id'] for o in rework}
        self.assertTrue({o['order_id'] for o in store_open}.issubset(ids))

    def test_signing_drill_p95(self):
        code, body = self.post('/api/drill/sign', {
            'actors': ['a1', 'a2', 'a3', 'a4'], 'orders_per_actor': 20, 'rounds': 2})
        self.assertEqual(code, 200)
        self.assertTrue(body['passed'], body)
        self.assertEqual(body['errors'], 0)
        self.assertGreater(body['samples'], 0)
        self.assertLessEqual(body['p95_ms'], 120.0)


if __name__ == '__main__':
    unittest.main()
