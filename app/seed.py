"""Deterministic 96-commission demo, 24 per actor, returned in four batch files.

The scenario mirrors the operator's acceptance run: the two actors both named
林悦 each own recordings whose target syllables sit behind long leading
silences, and the 96 returns arrive out of order in four interleaved batch
files.
"""

BATCH_FILES = ['batch_01', 'batch_02', 'batch_03', 'batch_04']


def _commission_plan(store):
    """24 commissions per actor on that actor's own recordings, 96 total."""
    plan = []
    for actor_id, recordings in sorted(store._ownership.items()):
        for k in range(24):
            recording = recordings[k % len(recordings)]
            syls = store.corpus.syllables(recording)
            idx = (k * 7 + int(actor_id[1:])) % len(syls)
            plan.append((actor_id, recording, idx))
    return plan


def _return_batches(plan):
    """Split all 96 returns into four batches, interleaved and out of order.

    Batch membership rotates by actor and by a prime stride so neither the
    creation order nor actor order is preserved when the files are replayed.
    """
    batches = {name: [] for name in BATCH_FILES}
    for position, key in enumerate(plan):
        batch = BATCH_FILES[(position * 3 + position // 24) % len(BATCH_FILES)]
        batches[batch].append(key)
    return {name: rows for name, rows in batches.items()}


def seed_signing_pool(store, per_actor=24):
    """Dispatch fresh open commissions used by the concurrent signing drill.

    Returns are already accounted for by :func:`seed_demo`; these orders are a
    second dispatch round on unused syllables so actors have something to
    listen to and sign.
    """
    items = []
    taken = {(o['actor_id'], o['recording'], o['syllable_index'])
             for o in store._orders.values() if o['status'] != 'cancelled'}
    for actor_id, recordings in sorted(store._ownership.items()):
        count = 0
        for recording in recordings:
            if count >= per_actor:
                break
            syls = store.corpus.syllables(recording)
            for idx in range(len(syls)):
                if count >= per_actor:
                    break
                key = (actor_id, recording, idx)
                if key in taken:
                    continue
                taken.add(key)
                items.append({'actor_id': actor_id, 'recording': recording,
                              'syllable_index': idx})
                count += 1
    orders = store.create_commissions(items, engineer='校音师',
                                      dispatch_batch='signing_pool')
    return {'orders': len(orders), 'actors': len(store._ownership)}


def seed_demo(store):
    existing = store.stats()
    if existing['orders']:
        return {'seeded': False, 'reason': 'store already has orders',
                'stats': existing}

    plan = _commission_plan(store)
    items = [{'actor_id': aid, 'recording': rec, 'syllable_index': idx}
             for aid, rec, idx in plan]
    orders = store.create_commissions(items, engineer='校音师',
                                      dispatch_batch='batch_00')
    by_key = {(o['actor_id'], o['recording'], o['syllable_index']): o
              for o in orders}

    dispatched = []
    for batch_name in BATCH_FILES:
        rows = _return_batches(plan)[batch_name]
        payload = []
        for aid, rec, idx in rows:
            order = by_key[(aid, rec, idx)]
            payload.append({
                'order_id': order['order_id'],
                'actor_id': aid,
                'mark': {'syllable_index': idx},
            })
        dispatched.append(store.batch_return(batch_name, payload))

    pool = seed_signing_pool(store)

    return {
        'seeded': True,
        'orders': len(orders),
        'returns': sum(d['changed'] for d in dispatched),
        'batches': [d['batch_id'] for d in dispatched],
        'signing_pool': pool,
        'stats': store.stats(),
    }
