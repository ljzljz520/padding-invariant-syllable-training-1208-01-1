"""Read-only access to the annotated corpus, with exact-sample segment cuts.

Every clip is sliced straight out of the original recording's PCM by sample
index.  No trimming, re-normalisation or resampling happens on the way out,
so a rework order's start/end coordinates are the same coordinates a reviewer
sees on the waveform and hears in the clip.
"""

import hashlib
import io
import json
import os
import threading
import wave

from . import audio


def _wav_bytes(pcm):
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(audio.SR)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


class Corpus:
    def __init__(self, root):
        self.root = root
        self._lock = threading.RLock()
        self._annotations = {}
        self._pcm = {}
        self._segments = {}
        self._full = {}
        self._waves = {}
        self._syllables = {}

    def annotation(self, name):
        with self._lock:
            if name not in self._annotations:
                path = os.path.join(self.root, name + '.json')
                with open(path, 'r', encoding='utf-8') as f:
                    self._annotations[name] = json.load(f)
            return self._annotations[name]

    def pcm(self, name):
        with self._lock:
            if name not in self._pcm:
                path = os.path.join(self.root, name + '.wav')
                self._pcm[name] = audio.read_pcm(path)
            return self._pcm[name]

    def sample_rate(self, name):
        return int(self.annotation(name).get('sample_rate', audio.SR))

    def duration_ms(self, name):
        return len(self.pcm(name)) / float(audio.SR) * 1000.0

    def syllable_cache(self, name):
        with self._lock:
            if name not in self._syllables:
                self._syllables[name] = self._build_syllables(name)
            return self._syllables[name]

    def syllables(self, name):
        """Annotated syllables with both display-ms and exact sample positions."""
        return self.syllable_cache(name)

    def _build_syllables(self, name):
        anns = self.annotation(name).get('annotations', [])
        out = []
        for i, ann in enumerate(anns):
            start_ms = float(ann.get('start_ms', 0.0))
            end_ms = float(ann.get('end_ms', 0.0))
            lo = int(round(start_ms * audio.SR / 1000.0))
            hi = int(round(end_ms * audio.SR / 1000.0))
            out.append({
                'index': i,
                'label': str(ann.get('label', '')),
                'start_ms': start_ms,
                'end_ms': end_ms,
                'start_sample': lo,
                'end_sample': hi,
                'duration_ms': round(end_ms - start_ms, 3),
            })
        return out

    def snap_syllable(self, name, start_ms, end_ms):
        """Syllable with the largest overlap with [start_ms, end_ms]."""
        best = None
        best_overlap = 0.0
        for syl in self.syllables(name):
            lo = max(start_ms, syl['start_ms'])
            hi = min(end_ms, syl['end_ms'])
            overlap = max(0.0, hi - lo)
            if overlap > best_overlap:
                best, best_overlap = syl, overlap
        if best is None:
            raise ValueError('selection does not overlap an annotated syllable')
        return best

    def segment_bytes(self, name, lo, hi):
        """WAV bytes for an exact sample range, keyed for caching."""
        n = len(self.pcm(name))
        lo = max(0, min(n, int(lo)))
        hi1 = max(lo, min(n, int(hi)))
        key = (name, lo, hi1)
        with self._lock:
            if key in self._segments:
                return self._segments[key]
        pcm = self.pcm(name)[lo:hi1]
        body = _wav_bytes(pcm)
        digest = hashlib.sha256(body).hexdigest()
        out = {
            'wav': body,
            'etag': digest,
            'start_sample': lo,
            'end_sample': hi1,
            'sample_rate': audio.SR,
        }
        with self._lock:
            self._segments[key] = out
        return out

    def segment(self, name, start_ms, end_ms):
        return self.segment_bytes(name,
                                  int(round(start_ms * audio.SR / 1000.0)),
                                  int(round(end_ms * audio.SR / 1000.0)))

    def full_wav(self, name):
        with self._lock:
            if name not in self._full:
                self._full[name] = _wav_bytes(self.pcm(name))
            return self._full[name]

    def waveform(self, name, bins=1200):
        """Min/max pairs per horizontal bin, for canvas rendering."""
        bins = max(1, min(int(bins), 6000))
        key = (name, bins)
        with self._lock:
            if key in self._waves:
                return self._waves[key]
        pcm = self.pcm(name)
        n = len(pcm)
        if n == 0:
            return {'name': name, 'bins': bins, 'duration_ms': self.duration_ms(name),
                    'sample_rate': audio.SR, 'peaks': [[0.0, 0.0] for _ in range(bins)]}
        step = n / float(bins)
        peaks = []
        for b in range(bins):
            lo = min(n - 1, int(b * step))
            hi = max(lo + 1, min(n, int((b + 1) * step)))
            seg = pcm[lo:hi]
            if seg:
                peaks.append([min(seg) / 32768.0, max(seg) / 32768.0])
            else:
                peaks.append([0.0, 0.0])
        out = {'name': name, 'bins': bins, 'duration_ms': self.duration_ms(name),
               'sample_rate': audio.SR, 'peaks': peaks}
        with self._lock:
            self._waves[key] = out
        return out

    def lead_silence_ms(self, name, syllable_index):
        """Silence immediately before a syllable (from previous offset or file start)."""
        syls = self.syllables(name)
        if not 0 <= syllable_index < len(syls):
            raise ValueError('syllable index out of range')
        syl = syls[syllable_index]
        prev_end = syls[syllable_index - 1]['end_ms'] if syllable_index else 0.0
        return max(0.0, syl['start_ms'] - prev_end)
