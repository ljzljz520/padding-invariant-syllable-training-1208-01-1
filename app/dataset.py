"""Synthetic annotated speech corpus generator (stdlib only).

Produces 64 example recordings (256 annotated syllables) plus 16 held-out
recordings, each stored as 16-bit 16 kHz mono WAV with a JSON annotation file.
Voiced content is synthesised from per-syllable-class formant tracks plus a
noise component, so a syllable classifier has real structure to learn while
the final-silence padding remains pure silence.
"""

import json
import math
import os
import random
import struct
import wave

SR = 16000
CLASS_NAMES = ["ka", "ki", "ku", "ke", "ko", "ga", "gi", "go"]
N_TRAIN_RECORDINGS = 64
TRAIN_SYLLABLES = 256
N_HOLDOUT_RECORDINGS = 16
HOLDOUT_SYLLABLES = 64           # 4 per held-out recording
HOLDOUT_FINAL_PAD_MS = 3000      # deliberately long tail on the largest file
SEED = 20241208


def _class_params(cls, rng):
    """Steady acoustic parameters unique to each syllable class."""
    f0 = 110.0 + 14.0 * cls + rng.uniform(-3.0, 3.0)
    formants = [
        (450.0 + 90.0 * cls + rng.uniform(-25.0, 25.0), 90.0 + 8.0 * cls),
        (1150.0 + 190.0 * (cls % 4) + rng.uniform(-40.0, 40.0), 110.0 + 10.0 * cls),
        (2450.0 + 210.0 * (cls // 4) + rng.uniform(-60.0, 60.0), 160.0 + 12.0 * cls),
    ]
    return {'f0': f0, 'formants': formants,
            'noise': 0.10 + 0.03 * cls, 'rate': rng.uniform(0.85, 1.15)}


def _syllable(full, cls, params, rng):
    dur = int(full * (0.18 + 0.05 * (cls % 3)) * params['rate'] * SR)
    n = max(int(0.09 * SR), dur)
    amp = rng.uniform(0.55, 0.9)
    attack = int(0.012 * SR)
    release = int(0.030 * SR)
    out = [0.0] * n
    vib = rng.uniform(0.0, 1.0)
    for i in range(n):
        t = i / SR
        if i < attack:
            env = i / attack
        elif i > n - release:
            env = (n - i) / release
        else:
            env = 1.0
        f0 = params['f0'] * (1.0 + 0.015 * vib * math.sin(2 * math.pi * 4.5 * t))
        ph = 2.0 * math.pi * f0 * t + vib * 0.25 * math.sin(2 * math.pi * 4.5 * t)
        val = 0.0
        for fi, (ff, bw) in enumerate(params['formants']):
            val += math.sin(ph * (fi + 1)) / (1.0 + ((fi + 1) * f0 - ff) ** 2 / bw ** 2)
        val += params['noise'] * rng.gauss(0.0, 1.0)
        out[i] = amp * env * val / 2.1
    return out


def _silence(ms, rng):
    n = int(SR * ms / 1000.0)
    return [rng.gauss(0.0, 0.0008) for _ in range(n)]


def _build(rng, n_seconds, rng_label_fn):
    samples = []
    anns = []
    while len(anns) < n_seconds:
        cls = rng_label_fn()
        params = _class_params(cls, rng)
        pre = _silence(rng.uniform(40.0, 110.0), rng)
        syl = _syllable(rng.uniform(0.5, 1.3), cls, params, rng)
        start = len(samples) + len(pre)
        samples.extend(pre)
        samples.extend(syl)
        anns.append({'label': CLASS_NAMES[cls],
                     'start_ms': start / SR * 1000.0,
                     'end_ms': (start + len(syl)) / SR * 1000.0})
    return samples, anns


def _write_wav(path, samples):
    pcm = bytearray(len(samples) * 2)
    for i, v in enumerate(samples):
        q = int(round(v * 32767.0))
        q = max(-32768, min(32767, q))
        struct.pack_into('<h', pcm, i * 2, q)
    with wave.open(path, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(bytes(pcm))


def generate(out_dir):
    os.makedirs(out_dir, exist_ok=True)
    manifest = {'seeds': SEED, 'classes': CLASS_NAMES,
                'train': [], 'holdout': []}
    rng = random.Random(SEED)
    train_total = 0
    for r in range(N_TRAIN_RECORDINGS):
        per = TRAIN_SYLLABLES // N_TRAIN_RECORDINGS
        pad_ms = rng.choice([60, 120, 250, 400, 800, 1500, 2500, 4000])
        pad_ms = int(pad_ms * (1 + r % 3))
        local = []
        samples = _silence(rng.uniform(30.0, 120.0), rng)
        for _ in range(per):
            cls = rng.randrange(len(CLASS_NAMES))
            params = _class_params(cls, rng)
            gap = _silence(rng.uniform(30.0, 140.0), rng)
            syl = _syllable(rng.uniform(0.5, 1.3), cls, params, rng)
            start = len(samples) + len(gap)
            samples.extend(gap)
            samples.extend(syl)
            local.append({'label': CLASS_NAMES[cls],
                          'start_ms': round(start / SR * 1000.0, 2),
                          'end_ms': round((start + len(syl)) / SR * 1000.0, 2)})
        samples.extend(_silence(pad_ms, rng))
        name = 'example_%02d' % (r + 1)
        wav_path = os.path.join(out_dir, name + '.wav')
        _write_wav(wav_path, samples)
        ann_path = os.path.join(out_dir, name + '.json')
        with open(ann_path, 'w') as f:
            json.dump({'name': name, 'audio': name + '.wav',
                       'sample_rate': SR, 'pad_ms': pad_ms,
                       'annotations': local}, f, indent=1)
        train_total += len(local)
        manifest['train'].append({'name': name, 'pad_ms': pad_ms,
                                  'syllables': len(local),
                                  'duration_ms': round(len(samples) / SR * 1000.0)})
    assert train_total == TRAIN_SYLLABLES, train_total

    longest_pad = 0
    for h in range(N_HOLDOUT_RECORDINGS):
        samples = _silence(rng.uniform(30.0, 120.0), rng)
        local = []
        for k in range(HOLDOUT_SYLLABLES):
            cls = rng.randrange(len(CLASS_NAMES))
            params = _class_params(cls, rng)
            gap = _silence(rng.uniform(30.0, 140.0), rng)
            syl = _syllable(rng.uniform(0.5, 1.3), cls, params, rng)
            start = len(samples) + len(gap)
            samples.extend(gap)
            samples.extend(syl)
            local.append({'label': CLASS_NAMES[cls],
                          'start_ms': round(start / SR * 1000.0, 2),
                          'end_ms': round((start + len(syl)) / SR * 1000.0, 2)})
        if h == N_HOLDOUT_RECORDINGS - 1:
            pad_ms = HOLDOUT_FINAL_PAD_MS
        else:
            pad_ms = rng.choice([80, 200, 500, 1200])
        samples.extend(_silence(pad_ms, rng))
        longest_pad = max(longest_pad, len(samples))
        name = 'holdout_%02d' % (h + 1)
        wav_path = os.path.join(out_dir, name + '.wav')
        _write_wav(wav_path, samples)
        ann_path = os.path.join(out_dir, name + '.json')
        with open(ann_path, 'w') as f:
            json.dump({'name': name, 'audio': name + '.wav',
                       'sample_rate': SR, 'pad_ms': pad_ms,
                       'annotations': local}, f, indent=1)
        manifest['holdout'].append({'name': name, 'pad_ms': pad_ms,
                                    'syllables': len(local),
                                    'duration_ms': round(len(samples) / SR * 1000.0)})
    manifest['longest_file_samples'] = longest_pad
    with open(os.path.join(out_dir, 'manifest.json'), 'w') as f:
        json.dump(manifest, f, indent=1)
    return manifest
