"""Packed real FFT (radix-2) for 512-point analysis; pure Python."""

import math

NFFT = 512
_H = NFFT // 2


def _make_twiddles(n):
    return [(math.cos(-2.0 * math.pi * k / n), math.sin(-2.0 * math.pi * k / n))
            for k in range(n // 2)]


_TW_H = _make_twiddles(_H)


def _make_twiddles_full(n):
    return [(math.cos(-2.0 * math.pi * k / n), math.sin(-2.0 * math.pi * k / n))
            for k in range(n // 2 + 1)]


_TW_N = _make_twiddles_full(NFFT)


def _fft_complex_inplace(re, im, n, tw):
    """In-place iterative radix-2 FFT on real/imag lists."""
    j = 0
    for i in range(1, n):
        bit = n >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j ^= bit
        if i < j:
            re[i], re[j] = re[j], re[i]
            im[i], im[j] = im[j], im[i]
    size = 2
    while size <= n:
        half = size >> 1
        step = n // size
        for start in range(0, n, size):
            k = 0
            for p in range(start, start + half):
                q = p + half
                wr, wi = tw[k]
                tr = wr * re[q] - wi * im[q]
                ti = wr * im[q] + wi * re[q]
                re[q] = re[p] - tr
                im[q] = im[p] - ti
                re[p] += tr
                im[p] += ti
                k += step
        size <<= 1


def power_spectrum(x):
    """Return |X[k]|^2 for k in 0..NFFT//2 of a real signal of len NFFT."""
    re = [x[2 * i] for i in range(_H)]
    im = [x[2 * i + 1] for i in range(_H)]
    _fft_complex_inplace(re, im, _H, _TW_H)
    out = [0.0] * (_H + 1)
    for k in range(_H + 1):
        a = k % _H
        b = (_H - k) % _H
        # Z[k] and conj(Z[N/2-k]) -> even/odd split
        zr, zi = re[a], im[a]
        yr, yi = re[b], -im[b]
        er, ei = (zr + yr) * 0.5, (zi + yi) * 0.5
        # O[k] = -i (Z[k] - conj(Z[H-k])) / 2
        orr, oi = (zi - yi) * 0.5, -(zr - yr) * 0.5
        wr, wi = _TW_N[k]
        xr = er + wr * orr - wi * oi
        xi = ei + wr * oi + wi * orr
        out[k] = xr * xr + xi * xi
    return out
