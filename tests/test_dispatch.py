"""Acceptance tests for the rework dispatch workbench (stdlib unittest only).

Run from the repository root:

    python3 -m unittest discover -s tests -p 'test_*.py' -v
"""

import io
import json
import math
import os
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.server import build_store, _ACTORS, _OWNERSHIP  # noqa: E402
from app.seed import seed_demo  # noqa: E402
from app.store import ApiError  # noqa: E402

CORPUS = os.path.join(ROOT, 'data', 'corpus')


def read_wav_bytes(data):
    with wave.open(io.BytesIO(data), 'rb') as w:
        frames = w.getnframes()
        rate = w.getframerate()
        samples = w.readframes(frames)
    import array
    values = array.array('h')
    values.frombytes(samples)
    return rate, frames, values


class DispatchAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = build_store(CORPUS)
        cls.seed = seed_demo(cls.store)

    def fresh_store(self):
        store = build_store(CORPUS)
        seed_demo(store)
        return store

    # -- 96 commissions in four out-of-order batches --------------------
    def test_01_ninety_six_commissions_four_batches(self):
        self.assertEqual(self.seed['orders'], 96)
        self.assertEqual(self.seed['returns'], 96)
        self.assertEqual(self.seed['batches'], ['batch_01', 'batch_02', 'batch_03', 'batch_04'])
        batches = self.store.batches()
        self.assertEqual(len(batches), 4)
        all_ids = []
        for b in batches:
            all_ids.extend(b['order_ids'])
        self.assertEqual(len(all_ids), 96)
        self.assertEqual(len(set(all_ids)), 96)

        per_actor = {a['id']: len(self.store.playlist(a['id'], ('returned',)))
                     for a in self.store.actors()}
        self.assertEqual(per_actor, {'a1': 24, 'a2': 24, 'a3': 24, 'a4': 24})

    def test_02_batches_are_out_of_order_and_atomic(self):
        store = self.fresh_store()
        open_orders = store.playlist('a1', ('open',))[:4]
        # Replaying a batch with an invalid mark changes nothing.
        before = store.stats()['by_status'].copy()
        with self.assertRaises(ApiError) as ctx:
            store.batch_return('atomic-check', [
                {'order_id': open_orders[0]['order_id'], 'actor_id': 'a1',
                 'mark': {'syllable_index': 999}},
                {'order_id': open_orders[1]['order_id'], 'actor_id': 'a1'},
            ])
        self.assertEqual(ctx.exception.status, 400)
        after = store.stats()['by_status']
        self.assertEqual(before, after)
        # neither order was consumed
        self.assertEqual(store.playlist('a1', ('open',))[0]['status'], 'open')
        self.assertEqual(store.playlist('a1', ('open',))[1]['status'], 'open')

    # -- same-name actors, long lead silence ---------------------------
    def test_03_same_named_actors_are_distinct(self):
        linyue = [a for a in self.store.actors() if a['name'] == '林悦']
        self.assertEqual(len(linyue), 2)
        self.assertEqual({a['id'] for a in linyue}, {'a1', 'a2'})
        # identical display name, disjoint recordings
        r1 = {o['recording'] for o in self.store.playlist('a1', ('returned',))}
        r2 = {o['recording'] for o in self.store.playlist('a2', ('returned',))}
        self.assertEqual(len(r1), 4)
        self.assertEqual(len(r2), 4)
        self.assertTrue(r1.isdisjoint(r2))
        # an actor can never be served another actor's order or clip
        victim = self.store.playlist('a1', ('open',))[0]
        with self.assertRaises(ApiError) as ctx:
            self.store.sign(victim['order_id'], 'a2')
        self.assertEqual(ctx.exception.status, 403)
        with self.assertRaises(ApiError) as ctx:
            self.store.play(victim['order_id'], 'a2')
        self.assertEqual(ctx.exception.status, 403)

    def test_04_long_silence_still_points_at_own_take(self):
        """Each playlist entry resolves to the actor's own recording and samples."""
        store = self.fresh_store()
        for actor in store.actors():
            rows = store.playlist(actor['id'], ('open',))
            for order in rows:
                meta = store.recording(order['recording'])
                self.assertEqual(meta['owner_id'], actor['id'])
                syl = meta['syllables'][order['syllable_index']]
                self.assertEqual(order['start_sample'], syl['start_sample'])
                self.assertEqual(order['end_sample'], syl['end_sample'])
        # find a target behind a long lead silence and confirm it stays on-take
        longest = max(store.playlist('a1', ('open',)),
                      key=lambda o: o['lead_silence_ms'])
        self.assertGreater(longest['lead_silence_ms'], 80)
        meta = store.recording(longest['recording'])
        self.assertEqual(meta['owner_id'], 'a1')
        played = store.play(longest['order_id'], 'a1')
        token = played['clip_url'].split('t=')[1]
        seg = store.clip(longest['order_id'], 'a1', token,
                         start_sample=played['start_sample'],
                         end_sample=played['end_sample'])
        self.assertEqual(seg['start_sample'], longest['start_sample'])
        self.assertEqual(seg['end_sample'], longest['end_sample'])

    def test_05_rework_playlist_matches_marked_syllables(self):
        store = self.fresh_store()
        # independently mark one syllable per open order, then return it
        expected = {}
        for actor in store.actors():
            rows = store.playlist(actor['id'], ('open',))[:6]
            for offset, order in enumerate(rows):
                idx = (order['syllable_index'] + 1 + offset) % len(
                    store.recording(order['recording'])['syllables'])
                store.return_order(order['order_id'], actor['id'],
                                   {'syllable_index': idx})
                expected[order['order_id']] = (actor['id'], order['recording'], idx)
        for order_id, (actor_id, recording, idx) in expected.items():
            rework = {o['order_id']: o for o in store.rework_playlist(actor_id)}
            self.assertIn(order_id, rework)
            entry = rework[order_id]
            self.assertEqual(entry['recording'], recording)
            self.assertEqual(entry['rework_span']['syllable_index'], idx)
            syl = store.recording(recording)['syllables'][idx]
            self.assertEqual(entry['start_sample'], syl['start_sample'])
            self.assertEqual(entry['end_sample'], syl['end_sample'])

    def test_06_clip_is_exact_original_take(self):
        store = self.fresh_store()
        order = store.playlist('a1', ('open',))[0]
        played = store.play(order['order_id'], 'a1')
        token = played['clip_url'].split('t=')[1]
        seg = store.clip(order['order_id'], 'a1', token,
                         start_sample=played['start_sample'],
                         end_sample=played['end_sample'])
        rate, frames, values = read_wav_bytes(seg['wav'])
        self.assertEqual(rate, 16000)
        self.assertEqual(frames, order['end_sample'] - order['start_sample'])
        original = store.corpus.pcm(order['recording'])[
            order['start_sample']:order['end_sample']]
        self.assertEqual(list(values), [int(v) for v in original])
        # content of the clip starts and ends with voiced material within 20 ms
        onset_ms = _first_voiced_ms(values, rate)
        tail_ms = _trailing_silence_ms(values, rate)
        self.assertLess(onset_ms, 20.0)
        self.assertLess(tail_ms, 20.0)

    def test_07_annotation_accuracy_within_20ms(self):
        """Energy onset inside every clip matches the annotated boundary."""
        store = self.fresh_store()
        worst_onset = 0.0
        worst_tail = 0.0
        checked = 0
        for actor in store.actors():
            for order in store.playlist(actor['id'], ('open',))[:8]:
                played = store.play(order['order_id'], actor['id'])
                token = played['clip_url'].split('t=')[1]
                seg = store.clip(order['order_id'], actor['id'], token,
                                 start_sample=played['start_sample'],
                                 end_sample=played['end_sample'])
                rate, _frames, values = read_wav_bytes(seg['wav'])
                worst_onset = max(worst_onset, _first_voiced_ms(values, rate))
                worst_tail = max(worst_tail, _trailing_silence_ms(values, rate))
                checked += 1
        self.assertGreaterEqual(checked, 32)
        self.assertLessEqual(worst_onset, 20.0)
        self.assertLessEqual(worst_tail, 20.0)

    # -- sign / return semantics ---------------------------------------
    def test_08_sign_and_return_are_exclusive(self):
        store = self.fresh_store()
        order = store.playlist('a1', ('open',))[0]
        store.sign(order['order_id'], 'a1')
        with self.assertRaises(ApiError) as ctx:
            store.return_order(order['order_id'], 'a1', {'syllable_index': 0})
        self.assertEqual(ctx.exception.status, 409)
        other = store.playlist('a1', ('open',))[0]
        store.return_order(other['order_id'], 'a1')
        with self.assertRaises(ApiError) as ctx:
            store.sign(other['order_id'], 'a1')
        self.assertEqual(ctx.exception.status, 409)

    # -- cancellation invalidates issued clips -------------------------
    def test_09_cancelled_order_cannot_be_claimed_again(self):
        store = self.fresh_store()
        order = store.playlist('a1', ('open',))[0]
        played = store.play(order['order_id'], 'a1')
        token = played['clip_url'].split('t=')[1]
        # clip works before cancellation
        store.clip(order['order_id'], 'a1', token,
                   start_sample=played['start_sample'],
                   end_sample=played['end_sample'])
        store.cancel(order['order_id'], 'a1', '校音师撤回')
        for action in ('clip', 'sign', 'play'):
            with self.assertRaises(ApiError) as ctx:
                if action == 'clip':
                    store.clip(order['order_id'], 'a1', token,
                               start_sample=played['start_sample'],
                               end_sample=played['end_sample'])
                elif action == 'sign':
                    store.sign(order['order_id'], 'a1')
                else:
                    store.play(order['order_id'], 'a1')
            self.assertEqual(ctx.exception.status, 410)
        # signed-out of every actor playlist
        self.assertFalse(any(o['order_id'] == order['order_id']
                             for o in store.playlist('a1', ('open', 'returned', 'signed'))))

    # -- concurrent signing latency ------------------------------------
    def test_10_four_actors_sign_in_parallel_p95_under_120ms(self):
        store = build_store(CORPUS)
        seed_demo(store)
        latencies = []
        errors = []
        lock = threading.Lock()
        lists = {a['id']: store.playlist(a['id'], ('open',))[:24]
                 for a in store.actors()}

        def worker(actor_id):
            for order in lists[actor_id]:
                t0 = time.perf_counter()
                try:
                    played = store.play(order['order_id'], actor_id)
                    token = played['clip_url'].split('t=')[1]
                    store.clip(order['order_id'], actor_id, token,
                               start_sample=played['start_sample'],
                               end_sample=played['end_sample'])
                    store.sign(order['order_id'], actor_id)
                except ApiError as exc:
                    with lock:
                        errors.append((order['order_id'], exc.status))
                    continue
                with lock:
                    latencies.append((time.perf_counter() - t0) * 1000.0)

        threads = [threading.Thread(target=worker, args=(a['id'],))
                   for a in store.actors()]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        self.assertEqual(len(latencies), 96)
        ordered = sorted(latencies)
        p95 = ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]
        self.assertLess(p95, 120.0)
        # every order ended up signed by its own actor
        self.assertEqual(store.stats()['by_status']['signed'], 96)


def _first_voiced_ms(values, rate):
    peak = max((abs(v) for v in values), default=0)
    if peak == 0:
        return 0.0
    threshold = max(1.0, peak * 0.004)
    for i, v in enumerate(values):
        if abs(v) > threshold:
            return i / float(rate) * 1000.0
    return len(values) / float(rate) * 1000.0


def _trailing_silence_ms(values, rate):
    peak = max((abs(v) for v in values), default=0)
    if peak == 0:
        return 0.0
    threshold = max(1.0, peak * 0.004)
    for i in range(len(values) - 1, -1, -1):
        if abs(values[i]) > threshold:
            return (len(values) - 1 - i) / float(rate) * 1000.0
    return len(values) / float(rate) * 1000.0


if __name__ == '__main__':
    unittest.main()
