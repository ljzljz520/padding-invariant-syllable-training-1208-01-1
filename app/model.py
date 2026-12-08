"""Single-layer softmax syllable classifier, deterministic in pure Python.

Scoring and training are bit-exact regardless of how training is split
across processes: each model replica starts from the identical seed-derived
initial weights, and no reduction order depends on scheduling.
"""

import math
import random

from .features import D_SYLLABLE

D = D_SYLLABLE
WEIGHT_SCALE = 0.08
PROGRESS_COLUMNS = 6


def init_state(seed, n_classes):
    """Weights flattened as [class][feature] plus bias, deterministic."""
    rng = random.Random(seed)
    w = []
    for _ in range(n_classes):
        w.extend(rng.gauss(0.0, WEIGHT_SCALE) for _ in range(D))
    b = [0.0] * n_classes
    return {'w': w, 'b': b}


def clone_state(state):
    return {'w': list(state['w']), 'b': list(state['b'])}


class Model:
    def __init__(self, labels, state):
        self.labels = list(labels)
        self.index = {l: i for i, l in enumerate(self.labels)}
        self.n = len(self.labels)
        self.w = list(state['w'])
        self.b = list(state['b'])

    def state(self):
        return {'w': list(self.w), 'b': list(self.b)}

    def logits(self, vec):
        w = self.w
        out = []
        for k in range(self.n):
            off = k * D
            acc = self.b[k]
            for j in range(D):
                acc += w[off + j] * vec[j]
            out.append(acc)
        return out

    def probabilities(self, vec):
        z = self.logits(vec)
        m = max(z)
        e = [math.exp(v - m) for v in z]
        s = sum(e)
        return [v / s for v in e]

    def score(self, vec, label):
        """Log-probability of the annotated label."""
        z = self.logits(vec)
        m = max(z)
        lse = m + math.log(sum(math.exp(v - m) for v in z))
        return z[self.index[label]] - lse

    def train_epoch(self, samples, lr, weight_decay=0.0):
        """One pass of SGD over (vector, label) samples.

        Samples are presented in a content-derived order so the update
        sequence is identical for every replica regardless of process split.
        """
        order = sorted(range(len(samples)), key=lambda i: _sample_key(samples[i]))
        total = 0.0
        for i in order:
            total += self._update(samples[i], lr, weight_decay)
        return total

    def _update(self, sample, lr, weight_decay=0.0):
        vec, label = sample
        d = D
        p = self.probabilities(vec)
        tgt = self.index[label]
        loss = -math.log(max(p[tgt], 1e-12))
        w = self.w
        for k in range(self.n):
            g = p[k] - (1.0 if k == tgt else 0.0)
            off = k * d
            if weight_decay:
                for j in range(d):
                    w[off + j] -= lr * (g * vec[j] + weight_decay * w[off + j])
            else:
                step = lr * g
                for j in range(d):
                    w[off + j] -= step * vec[j]
            self.b[k] -= lr * g
        return loss


def _sample_key(sample):
    vec, label = sample
    return (label, round(sum(vec) * 1e6), round(sum(v * v for v in vec) * 1e6))


class FeatureScaler:
    """Z-scores features using training-set statistics only."""

    def __init__(self, dim):
        self.dim = dim
        self.mean = [0.0] * dim
        self.scale = [1.0] * dim

    def fit(self, samples):
        n = len(samples)
        self.mean = [sum(v[j] for v, _ in samples) / n for j in range(self.dim)]
        var = [sum((v[j] - self.mean[j]) ** 2 for v, _ in samples) / n
               for j in range(self.dim)]
        self.scale = [math.sqrt(x) + 1e-6 for x in var]
        return self

    def apply(self, vec):
        return [(vec[j] - self.mean[j]) / self.scale[j] for j in range(self.dim)]

    def to_dict(self):
        return {'mean': self.mean, 'scale': self.scale}

    @classmethod
    def from_dict(cls, d):
        obj = cls(len(d['mean']))
        obj.mean = list(d['mean'])
        obj.scale = list(d['scale'])
        return obj


def accuracy(model, samples):
    if not samples:
        return 0.0
    ok = 0
    for vec, label in samples:
        p = model.probabilities(vec)
        if model.labels[max(range(model.n), key=lambda k: p[k])] == label:
            ok += 1
    return ok / len(samples)
