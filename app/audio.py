"""WAV decoding and frame-level acoustic features (stdlib only)."""
import array
import math
import struct

from .fastfft import power_spectrum

SR = 16000
FRAME = 256          # 16 ms window
HOP = 160            # 10 ms
NFFT = 512
N_MELS = 26
N_CEPS = 13
PREEMPH = 0.97


def _read_wav(path):
    with open(path, 'rb') as f:
        buf = f.read()
    if len(buf) < 12 or buf[:4] != b'RIFF' or buf[8:12] != b'WAVE':
        raise ValueError('not a RIFF/WAVE file')
    pos = 12
    fmt = None
    pcm = None
    while pos + 8 <= len(buf):
        cid = buf[pos:pos + 4]
        size = struct.unpack_from('<I', buf, pos + 4)[0]
        chunk = buf[pos + 8:pos + 8 + size]
        if cid == b'fmt ':
            fmt = chunk
        elif cid == b'data':
            pcm = chunk
        pos += 8 + size + (size & 1)
    if fmt is None or pcm is None:
        raise ValueError('WAV missing fmt or data chunk')
    audio_format, channels, rate, _byte_rate, block_align, bits = struct.unpack_from('<HHIIHH', fmt, 0)
    if audio_format not in (1, 0xFFFE):
        raise ValueError('only integer PCM WAV is supported')
    if bits not in (16,):
        raise ValueError('only 16-bit WAV is supported')
    if channels < 1:
        raise ValueError('invalid channel count')
    n = len(pcm) // 2
    samples = array.array('h')
    samples.frombytes(pcm[:n * 2])
    if channels > 1:
        mono = []
        for i in range(0, len(samples) - channels + 1, channels):
            mono.append(int(sum(samples[i:i + channels]) / channels))
        samples = array.array('h', mono)
    if rate != SR:
        samples = array.array('h', _resample(samples, rate, SR))
    return samples


def _resample(samples, src, dst):
    if src <= 0:
        raise ValueError('invalid sample rate')
    n_out = int(round(len(samples) * dst / src))
    if n_out == 0:
        return []
    ratio = src / dst
    out = [0.0] * n_out
    for i in range(n_out):
        x = i * ratio
        j = int(x)
        frac = x - j
        a = samples[j] if j < len(samples) else 0
        b = samples[j + 1] if j + 1 < len(samples) else a
        out[i] = a + (b - a) * frac
    return out


def read_pcm(path):
    """Raw 16-bit PCM samples, without gain normalisation.

    Used where absolute sample positions must be preserved (segment playback).
    """
    return _read_wav(path)


def load_audio(path):
    samples, _scale = normalise(_read_wav(path))
    return samples


def normalise(samples):
    peak = 0
    for v in samples:
        av = v if v >= 0 else -v
        if av > peak:
            peak = av
    if peak <= 1:
        return list(samples), 1.0
    scale = 32767.0 / peak
    return [v * scale for v in samples], scale


def _mel_filterbank():
    def hz_to_mel(f):
        return 2595.0 * math.log10(1.0 + f / 700.0)

    def mel_to_hz(m):
        return 700.0 * (10.0 ** (m / 2595.0) - 1.0)

    lo, hi = hz_to_mel(60.0), hz_to_mel(SR / 2.0)
    pts = [mel_to_hz(lo + (hi - lo) * i / (N_MELS + 1)) for i in range(N_MELS + 2)]
    bins = [int(round(p * NFFT / SR)) for p in pts]
    fb = []
    for m in range(N_MELS):
        left, center, right = bins[m], bins[m + 1], bins[m + 2]
        weights = [0.0] * (NFFT // 2 + 1)
        width = NFFT // 2 + 1
        if center <= left:
            center = min(left + 1, width - 1)
        if right <= center:
            right = min(center + 1, width - 1)
        for k in range(left, min(center, width - 1) + 1):
            weights[k] = (k - left) / float(center - left)
        for k in range(center, min(right, width - 1) + 1):
            weights[k] = (right - k) / float(right - center)
        fb.append((left, right, weights))
    return fb


_FB = _mel_filterbank()
_WINDOW = [0.54 - 0.46 * math.cos(2.0 * math.pi * i / (FRAME - 1)) for i in range(FRAME)]
_NBINS = NFFT // 2 + 1
_FB_SPAN = [(left, min(right, _NBINS - 1)) for left, right, _w in _FB]
_DCT = [[math.cos(math.pi / N_MELS * c * (m + 0.5)) / N_MELS for m in range(N_MELS)]
        for c in range(1, N_CEPS)]
_FB_W = [(_FB_SPAN[i][0], _FB_SPAN[i][1], _FB[i][2]) for i in range(N_MELS)]


def _fft_power(x):
    return power_spectrum(x)


def frame_features(samples):
    """Return (times_seconds, feature_vectors) at HOP spacing."""
    if len(samples) < FRAME:
        return [], []
    x = [samples[i] - PREEMPH * (samples[i - 1] if i else 0) for i in range(len(samples))]
    n_frames = 1 + (len(x) - FRAME) // HOP
    times = []
    feats = []
    prev = [0.0] * (N_CEPS - 1)
    pad = [0.0] * (NFFT - FRAME)
    for fi in range(n_frames):
        start = fi * HOP
        seg = x[start:start + FRAME]
        windowed = [seg[i] * _WINDOW[i] for i in range(FRAME)]
        power = _fft_power(windowed + pad)
        logmel = []
        for left, right, weights in _FB_W:
            acc = 0.0
            for k in range(left, right + 1):
                acc += power[k] * weights[k]
            logmel.append(math.log(acc + 1e-10))
        # DCT-II on log-mel, cepstra 1..N_CEPS-1 (c0 dropped)
        ceps = [sum(logmel[m] * _DCT[c][m] for m in range(N_MELS)) for c in range(N_CEPS - 1)]
        # delta features
        delta = [ceps[i] - prev[i] for i in range(N_CEPS - 1)]
        prev = ceps
        vec = ceps + delta
        # per-frame standardisation keeps features independent of gain and
        # of the number of trailing frames the audio happens to contain
        mean = sum(vec) / len(vec)
        fmean = sum(v * v for v in vec) / len(vec)
        sd = math.sqrt(fmean - mean * mean) + 1e-6
        feats.append([(v - mean) / sd for v in vec])
        times.append((start + FRAME / 2.0) / SR)
    return times, feats


def trim_for_features(samples):
    """Cut everything after the last voiced sample.

    Any amount of trailing silence appended to a recording is discarded here,
    before a single frame is analysed, so it cannot alter features or scores
    and it costs no processing time.
    """
    if not samples:
        return samples
    peak = 0
    for v in samples:
        av = v if v >= 0 else -v
        if av > peak:
            peak = av
    if peak <= 0:
        return []
    threshold = max(1.0, peak * 0.005)
    for i in range(len(samples) - 1, -1, -1):
        v = samples[i]
        if (v if v >= 0 else -v) > threshold:
            return samples[:i + 1]
    return []
