"""Rework dispatch domain model: commissions, playlists, batches, cancellation.

Identity rules that the rest of the system relies on:

* An actor is addressed by an opaque ``actor_id``, never by display name.
  Display names may repeat; two actors called 林悦 are different principals.
* A commission binds one actor to one corpus recording and one annotated
  syllable *sample range*.  Lookups never search by name, label or audio
  similarity, so a long silence before the target syllable cannot redirect
  a playlist entry to someone else's take.
* Every playable clip is cut from the original recording at the committed
  sample coordinates and carries a token tied to the order revision.  A
  cancelled order increments that revision, so clips handed out before the
  cancellation can never be claimed again.
"""

import hashlib
import hmac
import secrets
import threading
import time

from .media import Corpus


class ApiError(Exception):
    def __init__(self, status, code, message, details=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}

    def body(self):
        out = {'error': self.code, 'message': self.message}
        if self.details:
            out['details'] = self.details
        return out


def _now_ms():
    return int(time.time() * 1000)


class Store:
    def __init__(self, corpus_root, actors, ownership, secret=None):
        self.corpus = Corpus(corpus_root)
        self.secret = secret or secrets.token_bytes(32)
        self._lock = threading.RLock()
        self._actors = {}
        self._ownership = {}
        for actor in actors:
            aid = str(actor['id'])
            if aid in self._actors:
                raise ValueError('duplicate actor id %r' % aid)
            self._actors[aid] = {
                'id': aid,
                'name': str(actor['name']),
                'team': str(actor.get('team', '')),
            }
        for aid, names in ownership.items():
            if aid not in self._actors:
                raise ValueError('ownership names unknown actor %r' % aid)
            for name in names:
                self.corpus.annotation(name)
            self._ownership[aid] = list(names)
        owner_of = {}
        for aid, names in self._ownership.items():
            for name in names:
                if name in owner_of:
                    raise ValueError('recording %r owned by two actors' % name)
                owner_of[name] = aid
        self._owner_of = owner_of
        self._orders = {}
        self._order_seq = 0
        self._batches = {}
        self._dispatch_seq = 0

    # -- roster ---------------------------------------------------------
    def actors(self):
        return [dict(self._actors[a]) for a in sorted(self._actors)]

    def find_actors_by_name(self, name):
        return [dict(self._actors[a]) for a in sorted(self._actors)
                if self._actors[a]['name'] == name]

    def actor(self, actor_id):
        actor = self._actors.get(actor_id)
        if actor is None:
            raise ApiError(404, 'actor_not_found', 'unknown actor id')
        return dict(actor)

    def recordings(self, actor_id=None):
        actor = self.actor(actor_id) if actor_id else None
        names = sorted(self._owner_of) if actor is None else self._ownership[actor_id]
        out = []
        for name in names:
            ann = self.corpus.annotation(name)
            out.append({
                'name': name,
                'owner_id': self._owner_of.get(name),
                'owner_name': self._actors[self._owner_of[name]]['name']
                              if name in self._owner_of else None,
                'pad_ms': ann.get('pad_ms', 0),
                'syllables': len(ann.get('annotations', [])),
                'duration_ms': round(self.corpus.duration_ms(name), 3),
                'sample_rate': self.corpus.sample_rate(name),
            })
        return out

    def recording(self, name):
        if name not in self._owner_of:
            raise ApiError(404, 'recording_not_found', 'unknown recording')
        ann = self.corpus.annotation(name)
        out = {
            'name': name,
            'owner_id': self._owner_of[name],
            'owner_name': self._actors[self._owner_of[name]]['name'],
            'sample_rate': self.corpus.sample_rate(name),
            'duration_ms': round(self.corpus.duration_ms(name), 3),
            'pad_ms': ann.get('pad_ms', 0),
            'syllables': self.corpus.syllables(name),
        }
        return out

    def waveform(self, name, bins=1200):
        if name not in self._owner_of:
            raise ApiError(404, 'recording_not_found', 'unknown recording')
        return self.corpus.waveform(name, bins)

    # -- order helpers --------------------------------------------------
    def _resolve_span(self, actor_id, recording, syllable_index, start_ms, end_ms):
        actor = self.actor(actor_id)
        if recording not in self._ownership.get(actor_id, ()):
            raise ApiError(403, 'not_owner',
                           'recording does not belong to this actor',
                           {'actor_id': actor_id, 'recording': recording})
        syls = self.corpus.syllables(recording)
        if syllable_index is not None:
            try:
                idx = int(syllable_index)
            except (TypeError, ValueError):
                raise ApiError(400, 'bad_syllable', 'syllable_index must be an integer')
            if not 0 <= idx < len(syls):
                raise ApiError(400, 'bad_syllable', 'syllable_index out of range')
            syl = syls[idx]
        elif start_ms is not None and end_ms is not None:
            syl = self.corpus.snap_syllable(recording, float(start_ms), float(end_ms))
        else:
            raise ApiError(400, 'missing_target',
                           'provide syllable_index or start_ms/end_ms')
        return actor, syl

    def _active_duplicate(self, actor_id, recording, syllable_index):
        for order in self._orders.values():
            if (order['actor_id'] == actor_id
                    and order['recording'] == recording
                    and order['syllable_index'] == syllable_index
                    and order['status'] != 'cancelled'):
                return order
        return None

    def _serialize(self, order, actor_id=None):
        out = dict(order)
        if actor_id is not None and order['status'] != 'cancelled':
            out['clip_url'] = self._clip_url(
                order, actor_id, order['start_sample'], order['end_sample'])
        return out

    def _clip_url(self, order, actor_id, start_sample, end_sample):
        token = self._sign(order['order_id'], order['revision'], actor_id,
                           start_sample, end_sample)
        return ('/api/orders/%s/clip.wav?actor=%s&s=%d&e=%d&t=%s'
                % (order['order_id'], actor_id, start_sample, end_sample, token))

    def _sign(self, order_id, revision, actor_id, start_sample, end_sample):
        msg = ('%s:%d:%s:%d:%d' % (order_id, revision, actor_id,
                                   start_sample, end_sample)).encode('utf-8')
        return hmac.new(self.secret, msg, hashlib.sha256).hexdigest()

    # -- commission creation -------------------------------------------
    def create_commissions(self, items, engineer='', dispatch_batch=None):
        """Validate all requested commissions, then commit them atomically."""
        if not items:
            raise ApiError(400, 'empty_request', 'no commissions supplied')
        staged = []
        seen = set()
        with self._lock:
            for item in items:
                actor_id = str(item.get('actor_id', ''))
                recording = str(item.get('recording', ''))
                if not actor_id or not recording:
                    raise ApiError(400, 'bad_commission',
                                   'actor_id and recording are required')
                actor, syl = self._resolve_span(
                    actor_id, recording,
                    item.get('syllable_index'),
                    item.get('start_ms'), item.get('end_ms'))
                if self._active_duplicate(actor_id, recording, syl['index']):
                    raise ApiError(409, 'duplicate_commission',
                                   'an active commission already covers this syllable',
                                   {'ordering': syl['index']})
                key = (actor_id, recording, syl['index'])
                if key in seen:
                    raise ApiError(409, 'duplicate_commission',
                                   'the request commissions this syllable twice',
                                   {'ordering': syl['index']})
                seen.add(key)
                staged.append((actor, syl, item))
            if dispatch_batch is None:
                self._dispatch_seq += 1
                dispatch_batch = 'dispatch-%04d' % self._dispatch_seq
            created = _now_ms()
            out = []
            for actor, syl, item in staged:
                self._order_seq += 1
                order_id = 'WO-%06d' % self._order_seq
                order = {
                    'order_id': order_id,
                    'actor_id': actor['id'],
                    'actor_name': actor['name'],
                    'recording': str(item['recording']),
                    'syllable_index': syl['index'],
                    'label': syl['label'],
                    'start_ms': syl['start_ms'],
                    'end_ms': syl['end_ms'],
                    'start_sample': syl['start_sample'],
                    'end_sample': syl['end_sample'],
                    'duration_ms': syl['duration_ms'],
                    'lead_silence_ms': round(self.corpus.lead_silence_ms(
                        item['recording'], syl['index']), 3),
                    'status': 'open',
                    'revision': 0,
                    'engineer': str(engineer),
                    'dispatch_batch': str(dispatch_batch),
                    'created_ms': created,
                    'updated_ms': created,
                    'signed_ms': None,
                    'returned_ms': None,
                    'cancelled_ms': None,
                    'return_batch': None,
                    'mark': None,
                }
                self._orders[order_id] = order
                out.append(self._serialize(order, actor['id']))
        return out

    # -- playlists ------------------------------------------------------
    def playlist(self, actor_id, statuses=('open',), include_clip=True):
        self.actor(actor_id)
        with self._lock:
            rows = [o for o in self._orders.values()
                    if o['actor_id'] == actor_id and o['status'] in statuses]
            rows.sort(key=lambda o: (o['created_ms'], o['order_id']))
            return [self._serialize(o, actor_id if include_clip else None)
                    for o in rows]

    def rework_playlist(self, actor_id):
        """Returned commissions, keyed to the syllable the actor marked."""
        self.actor(actor_id)
        with self._lock:
            rows = [o for o in self._orders.values()
                    if o['actor_id'] == actor_id and o['status'] == 'returned']
            rows.sort(key=lambda o: (o['returned_ms'] or 0, o['order_id']))
            out = []
            for order in rows:
                item = self._serialize(order, actor_id)
                mark = order['mark'] or {}
                item['rework_span'] = dict(mark)
                item['clip_url'] = self._clip_url(
                    order, actor_id,
                    mark.get('start_sample', order['start_sample']),
                    mark.get('end_sample', order['end_sample']))
                item['start_ms'] = mark.get('start_ms', order['start_ms'])
                item['end_ms'] = mark.get('end_ms', order['end_ms'])
                item['start_sample'] = mark.get('start_sample', order['start_sample'])
                item['end_sample'] = mark.get('end_sample', order['end_sample'])
                out.append(item)
            return out

    # -- actor actions --------------------------------------------------
    def sign(self, order_id, actor_id):
        with self._lock:
            order = self._get(order_id)
            self._require_owner(order, actor_id)
            if order['status'] == 'cancelled':
                raise ApiError(410, 'order_cancelled',
                               'commission was withdrawn and can no longer be claimed')
            if order['status'] == 'signed':
                return self._serialize(order, actor_id)
            if order['status'] == 'returned':
                raise ApiError(409, 'already_returned',
                               'returned commission cannot be signed')
            order['status'] = 'signed'
            order['signed_ms'] = _now_ms()
            order['updated_ms'] = order['signed_ms']
            return self._serialize(order, actor_id)

    def _resolve_mark(self, order, mark):
        if mark is None:
            return self.corpus.syllables(order['recording'])[order['syllable_index']]
        if mark.get('syllable_index') is not None:
            idx = int(mark['syllable_index'])
            syls = self.corpus.syllables(order['recording'])
            if not 0 <= idx < len(syls):
                raise ApiError(400, 'bad_mark', 'marked syllable index out of range')
            return syls[idx]
        if mark.get('start_ms') is not None and mark.get('end_ms') is not None:
            return self.corpus.snap_syllable(order['recording'],
                                             float(mark['start_ms']),
                                             float(mark['end_ms']))
        raise ApiError(400, 'bad_mark', 'mark needs syllable_index or span')

    def _apply_return(self, order, actor_id, mark):
        self._require_owner(order, actor_id)
        if order['status'] == 'cancelled':
            raise ApiError(410, 'order_cancelled',
                           'commission was withdrawn and can no longer be returned')
        if order['status'] == 'returned':
            return order, False
        if order['status'] == 'signed':
            raise ApiError(409, 'already_signed',
                           'signed commission cannot be returned')
        # An actor may mark any syllable of their own take: the rework target
        # is what they heard, not necessarily what was originally dispatched.
        syl = self._resolve_mark(order, mark)
        order['mark'] = {
            'syllable_index': syl['index'],
            'label': syl['label'],
            'start_ms': syl['start_ms'],
            'end_ms': syl['end_ms'],
            'start_sample': syl['start_sample'],
            'end_sample': syl['end_sample'],
            'lead_silence_ms': round(self.corpus.lead_silence_ms(
                order['recording'], syl['index']), 3),
            'marked_ms': _now_ms(),
        }
        order['status'] = 'returned'
        order['returned_ms'] = order['mark']['marked_ms']
        order['updated_ms'] = order['returned_ms']
        return order, True

    def return_order(self, order_id, actor_id, mark=None):
        with self._lock:
            order = self._get(order_id)
            order, _changed = self._apply_return(order, actor_id, mark)
            return self._serialize(order, actor_id)

    def batch_return(self, batch_id, items, actor_id=None):
        """Return a batch atomically; item order has no semantic effect.

        Each item is ``{order_id, actor_id?, mark?}``.  Replaying the same
        batch is idempotent.  Batches may arrive in any sequence and may be
        interleaved across actors, matching out-of-order return hand-off.
        """
        if not batch_id:
            raise ApiError(400, 'bad_batch', 'batch_id is required')
        if not items:
            raise ApiError(400, 'empty_batch', 'batch has no items')
        with self._lock:
            staged = []
            for item in items:
                oid = str(item.get('order_id', ''))
                aid = str(item.get('actor_id') or actor_id or '')
                if not oid or not aid:
                    raise ApiError(400, 'bad_batch_item',
                                   'order_id and actor_id are required')
                order = self._get(oid)
                self._require_owner(order, aid)
                if order['status'] == 'cancelled':
                    raise ApiError(410, 'order_cancelled',
                                   'withdrawn commission cannot be returned',
                                   {'order_id': oid})
                if order['status'] == 'signed':
                    raise ApiError(409, 'already_signed',
                                   'signed commission cannot be returned',
                                   {'order_id': oid})
                staged.append((order, aid, item.get('mark')))
            # Validate every mark before changing anything, so a bad item can
            # never half-apply a batch.
            for order, _aid, mark in staged:
                if mark is not None and order['status'] != 'returned':
                    self._resolve_mark(order, mark)
            changed = []
            for order, aid, mark in staged:
                order, did = self._apply_return(order, aid, mark)
                if did:
                    changed.append(order['order_id'])
            batch = self._batches.setdefault(batch_id, {
                'batch_id': batch_id,
                'order_ids': [],
                'actor_ids': [],
                'first_ms': _now_ms(),
                'last_ms': _now_ms(),
            })
            batch['last_ms'] = _now_ms()
            for order, _aid, _mark in staged:
                if order['order_id'] not in batch['order_ids']:
                    batch['order_ids'].append(order['order_id'])
            for _order, aid, _mark in staged:
                if aid not in batch['actor_ids']:
                    batch['actor_ids'].append(aid)
            return {
                'batch_id': batch_id,
                'accepted': len(staged),
                'changed': len(changed),
                'changed_order_ids': changed,
                'orders': [self._serialize(o, aid) for o, aid, _m in staged],
            }

    def batches(self):
        with self._lock:
            return [dict(self._batches[b]) for b in sorted(self._batches)]

    # -- withdrawal -----------------------------------------------------
    def cancel(self, order_id, actor_id=None, reason=''):
        with self._lock:
            order = self._get(order_id)
            if actor_id is not None:
                self._require_owner(order, actor_id)
            if order['status'] == 'cancelled':
                return self._serialize(order)
            order['status'] = 'cancelled'
            order['cancelled_ms'] = _now_ms()
            order['updated_ms'] = order['cancelled_ms']
            order['cancel_reason'] = str(reason)
            # A new revision makes every previously issued clip token stale.
            order['revision'] += 1
            return self._serialize(order)

    # -- clip access ----------------------------------------------------
    def play(self, order_id, actor_id):
        with self._lock:
            order = self._get(order_id)
            self._require_owner(order, actor_id)
            if order['status'] == 'cancelled':
                raise ApiError(410, 'order_cancelled',
                               'withdrawn commission has no playable clip')
            return {
                'order_id': order_id,
                'clip_url': self._clip_url(order, actor_id,
                                           order['start_sample'], order['end_sample']),
                'start_ms': order['start_ms'],
                'end_ms': order['end_ms'],
                'start_sample': order['start_sample'],
                'end_sample': order['end_sample'],
            }

    def resolve_clip(self, order_id, actor_id, token, start_sample=None, end_sample=None):
        with self._lock:
            order = self._get(order_id)
            if order['status'] == 'cancelled':
                raise ApiError(410, 'order_cancelled',
                               'withdrawn commission clip is no longer available')
            if start_sample is not None and end_sample is not None:
                expected = self._sign(order_id, order['revision'], actor_id,
                                      int(start_sample), int(end_sample))
            else:
                expected = self._sign(order_id, order['revision'], actor_id,
                                      order['start_sample'], order['end_sample'])
            if not hmac.compare_digest(expected, token):
                raise ApiError(403, 'stale_clip',
                               'clip token no longer matches the order revision')
            return order

    def clip(self, order_id, actor_id, token, start_ms=None, end_ms=None,
             start_sample=None, end_sample=None):
        order = self.resolve_clip(order_id, actor_id, token,
                                  start_sample, end_sample)
        if start_ms is not None and end_ms is not None:
            return self.corpus.segment(order['recording'], start_ms, end_ms)
        if start_sample is not None and end_sample is not None:
            return self.corpus.segment_bytes(order['recording'],
                                             int(start_sample), int(end_sample))
        return self.corpus.segment(order['recording'],
                                   order['start_ms'], order['end_ms'])

    # -- internals ------------------------------------------------------
    def _get(self, order_id):
        order = self._orders.get(order_id)
        if order is None:
            raise ApiError(404, 'order_not_found', 'unknown work order')
        return order

    def _require_owner(self, order, actor_id):
        if order['actor_id'] != actor_id:
            raise ApiError(403, 'not_owner',
                           'work order belongs to a different actor',
                           {'actor_id': order['actor_id']})

    def stats(self):
        with self._lock:
            by_status = {}
            for order in self._orders.values():
                by_status[order['status']] = by_status.get(order['status'], 0) + 1
            return {'orders': len(self._orders), 'by_status': by_status,
                    'batches': len(self._batches)}
