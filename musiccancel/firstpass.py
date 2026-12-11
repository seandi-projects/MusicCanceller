"""Fast first pass over the whole song library: which few songs could be playing right now?

The exact coarse search (matcher.CoarseIndex) correlates the last 1 s with a whole song and costs
~3-6 ms per song, so with 300+ songs it can only check them in turns. This pass checks EVERY song
every time in one matrix product, then the exact search runs on just the best few candidates.

Feature (picked on 8 labelled race recordings, 1249 moments, 314 songs; "change in loudness"
beat plain loudness 95 % vs 87 % and positive-only change 89 %, top 5 / 2 s window):
  per 50 ms frame (16 kHz, 2048-point Hann FFT), log energy in 24 triangular bands spaced evenly
  on a log scale from 80 Hz to 7.5 kHz, then the change from the previous frame. Steady sounds
  (engines, wind, crowd loops) have almost no change, so they barely disturb it.
Score: normalized correlation of the last `window` s (per-band mean removed) with every position
of every song; a song's score is its best position.
Measured (2 s window): right song first 92 %, in the top 5 95 %, top 10 96 %; ~40 ms per run
for 314 songs (912k frames; cost ~ frames x window). 1 s: top 5 90 %. 3 s: top 5 96 %.
Tried, not used: PCA to 8-16 dims (no faster - the cost is frames x window, not bands - and
top 5 drops to 91-93 %), 40 frames/s (top 5 97 % but 3.5x the cost), positive-only change,
plain loudness, a plain numba loop (slower than numpy here).
"""
import numpy as np
import soxr

FS = 16000                 # feature sample rate
FPS = 20                   # frames per second (50 ms hop)
HOP = FS // FPS
NFFT = 2048
BANDS = 24
FMIN, FMAX = 80.0, 7500.0
VERSION = 1                # bump when the feature changes (cache file suffix .fp<VERSION>.npy)
CACHE_SUFFIX = f".fp{VERSION}.npy"
CHUNK = 32768              # song frames per block in query() (8k: 58 ms, 32k: 40 ms, 128k: 75 ms)


def _band_matrix():
    f = np.fft.rfftfreq(NFFT, 1 / FS)
    edges = np.geomspace(FMIN, FMAX, BANDS + 2)
    m = np.zeros((BANDS, len(f)), np.float32)
    for b in range(BANDS):
        lo, c, hi = edges[b], edges[b + 1], edges[b + 2]
        m[b] = np.clip(np.minimum((f - lo) / (c - lo), (hi - f) / (hi - c)), 0, None)
    return m


_BANDS_T = _band_matrix().T.copy()
_WINDOW = np.hanning(NFFT).astype(np.float32)


def features(mono, sr):
    """(frames, BANDS) float32 band-loudness change of a mono signal at sample rate sr."""
    x = soxr.resample(np.asarray(mono, dtype=np.float32), sr, FS).astype(np.float32)
    if len(x) < NFFT:
        return np.zeros((0, BANDS), np.float32)
    n = 1 + (len(x) - NFFT) // HOP
    frames = np.lib.stride_tricks.as_strided(x, (n, NFFT), (x.strides[0] * HOP, x.strides[0]))
    out = np.empty((n, BANDS), np.float32)
    for a in range(0, n, 2048):                      # in chunks: a whole song at once is ~1 GB
        p = np.abs(np.fft.rfft(frames[a:a + 2048] * _WINDOW, axis=1)) ** 2
        out[a:a + 2048] = np.log(p.astype(np.float32) @ _BANDS_T + 1e-6)
    return np.diff(out, axis=0, prepend=out[:1])


def song_features(cue):
    """Features of a whole cue (from its stored int16 audio)."""
    a = np.asarray(cue._padded, dtype=np.float32)
    return features(a.mean(axis=1) / 32768.0, 48000)


class FirstPass:
    """Library of song features; query() scores every song against the latest audio."""

    def __init__(self, cues, feats, window=2.0):
        self.cues = cues
        self.names = [c.name for c in cues]
        self.groups = np.array([c.group for c in cues], dtype=object)
        self.feats = feats
        self.set_window(window)

    def set_window(self, window):
        """Rebuild for a window of `window` s (the per-position normalization depends on it)."""
        J = max(4, int(round(window * FPS)))
        dims = self.feats[0].shape[1] if self.feats else BANDS
        parts, starts, pos = [], [], 0
        for f in self.feats:
            starts.append(pos)
            parts.append(f)
            parts.append(np.zeros((J, dims), np.float32))      # gap: no patch spans two songs
            pos += len(f) + J
        F = np.concatenate(parts) if parts else np.zeros((J, dims), np.float32)
        T = len(F)
        c1 = np.concatenate((np.zeros((1, dims)), np.cumsum(F, 0, dtype=np.float64)))
        c2 = np.concatenate((np.zeros((1, dims)), np.cumsum(F.astype(np.float64) ** 2, 0)))
        s1, s2 = c1[J:] - c1[:-J], c2[J:] - c2[:-J]
        var = (s2 - s1 ** 2 / J).sum(1)
        inv = np.where(var > 1e-6, 1 / np.sqrt(np.maximum(var, 1e-12)), 0.0).astype(np.float32)
        for st, f in zip(starts, self.feats):                  # patches that run into the gap
            inv[st + max(0, len(f) - J + 1): st + len(f)] = 0
        self.FT = np.ascontiguousarray(F.T)                    # (dims, T)
        self.inv = inv
        self.starts = np.array(starts, dtype=np.int64)
        self.J, self.T, self.window = J, T, J / FPS

    def query(self, mono, sr):
        """Score per song (array aligned with self.cues) for the end of `mono`, or None if
        there's too little audio. Needs window + ~0.15 s of audio."""
        W = features(mono[-int((self.window + 0.2) * sr):], sr)[-self.J:]
        if len(W) < self.J or not len(self.cues):
            return None
        W = W - W.mean(0)
        nrm = np.linalg.norm(W)
        if nrm < 1e-6:
            return np.zeros(len(self.cues), np.float32)     # silence: nothing to compare
        W = (W / nrm).astype(np.float32)
        n = self.T - self.J + 1
        num = np.empty(n, np.float32)
        # num[i] = sum_j W[j] . F[i + j], in chunks so the (J, chunk) product stays in the CPU
        # cache: all at once it's a ~150 MB array per run (68 -> 40 ms for 314 songs)
        for a in range(0, n, CHUNK):
            b = min(n, a + CHUNK)
            G = W @ self.FT[:, a:b + self.J - 1]
            acc = G[0, :b - a].copy()
            for j in range(1, self.J):
                acc += G[j, j:j + b - a]
            num[a:b] = acc
        return np.maximum.reduceat(num * self.inv[:n], self.starts)

    def leaders(self, scores, margin):
        """Groups (courses) whose best song scores >= margin x the best song of any OTHER group.
        With margin >= 1 that's at most the leading group (empty on an exact tie)."""
        i = int(np.argmax(scores))
        g = self.groups[i]
        other = self.groups != g
        rival = float(scores[other].max()) if other.any() else 0.0
        return {g} if scores[i] >= margin * rival else set()

    def top(self, scores, k, allowed):
        """Names of the k best-scoring songs among `allowed` (a set of names)."""
        order = np.argsort(-scores)
        out = []
        for i in order:
            if self.names[i] in allowed:
                out.append(self.names[i])
                if len(out) >= k:
                    break
        return out
