"""Syllable-level feature aggregation from annotated spans.

Only frames whose centres fall inside an annotated syllable are analysed.
Trailing silence (padding) carries no annotation and therefore never enters
the feature stream: the loaded audio's tail padding cannot influence a score.
"""

import math

from . import audio

D_FRAME = 2 * (audio.N_CEPS - 1)   # cepstra (without c0) + deltas
D_SYLLABLE = 2 * D_FRAME + 3       # mean, std, log-duration, log-energy stats

VALID_MIN_MS = 80
VALID_MIN_FRAMES = 3
# labels that denote explicit silence; they train nothing and count nothing
SILENCE_LABELS = {'sil', 'sp', 'spn', '_', 'silence', 'pau', 'pause'}


def _span_frames(start_ms, end_ms, n_frames):
    """Frame indices whose centre lies inside [start_ms, end_ms]."""
    lo = int(math.ceil((start_ms / 1000.0 * audio.SR - audio.FRAME / 2.0) / audio.HOP))
    hi = int(math.floor((end_ms / 1000.0 * audio.SR - audio.FRAME / 2.0) / audio.HOP))
    lo = max(0, lo)
    hi = min(n_frames - 1, hi)
    if hi < lo:
        return []
    return list(range(lo, hi + 1))


def _rms(samples, lo, hi):
    if hi <= lo:
        return 0.0
    acc = 0.0
    for i in range(lo, hi):
        v = samples[i]
        acc += v * v
    return math.sqrt(acc / (hi - lo))


def syllable_features(samples, annotations):
    """Return annotated syllables with vectors for the valid ones.

    Invalid spans (too short, unvoiced, silence-labelled) carry vector=None so
    callers can report them without training on them.
    """
    trimmed = audio.trim_for_features(samples)
    times, feats = audio.frame_features(trimmed)
    n_frames = len(feats)
    peak = 0.0
    for v in samples:
        av = v if v >= 0 else -v
        if av > peak:
            peak = av
    floor = peak * 0.004

    out = []
    for ann in annotations:
        label = str(ann.get('label', '')).strip()
        start_ms = float(ann.get('start_ms', 0.0))
        end_ms = float(ann.get('end_ms', 0.0))
        duration_ms = end_ms - start_ms
        frame_ids = _span_frames(start_ms, end_ms, n_frames)
        energy = _rms(trimmed, int(start_ms / 1000.0 * audio.SR),
                      min(len(trimmed), int(end_ms / 1000.0 * audio.SR)))
        valid = (
            label not in SILENCE_LABELS
            and duration_ms >= VALID_MIN_MS
            and len(frame_ids) >= VALID_MIN_FRAMES
            and energy > floor
            and peak > 0
        )
        entry = {
            'label': label,
            'start_ms': round(start_ms, 2),
            'end_ms': round(end_ms, 2),
            'duration_ms': round(duration_ms, 2),
            'valid': valid,
            'vector': None,
        }
        if not valid:
            out.append(entry)
            continue
        vecs = [feats[i] for i in frame_ids]
        d = len(vecs[0])
        means = [sum(v[j] for v in vecs) / len(vecs) for j in range(d)]
        stds = []
        for j in range(d):
            m = means[j]
            stds.append(math.sqrt(sum((v[j] - m) ** 2 for v in vecs) / len(vecs)))
        logdur = math.log(duration_ms / 1000.0 + 1e-4)
        logen = []
        for i in frame_ids:
            lo = i * audio.HOP
            hi = lo + audio.FRAME
            e = _rms(trimmed, lo, min(len(trimmed), hi))
            logen.append(math.log(e / max(peak, 1e-9) + 1e-6))
        emean = sum(logen) / len(logen)
        estd = math.sqrt(sum((v - emean) ** 2 for v in logen) / len(logen))
        entry['vector'] = means + stds + [logdur, emean, estd]
        entry['n_frames'] = len(frame_ids)
        out.append(entry)
    return out
