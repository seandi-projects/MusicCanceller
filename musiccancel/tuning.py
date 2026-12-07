"""Per-song fine-tuning of the canceller FIR, learned while playing and saved between sessions.

Some rips differ slightly from the game's audio (EQ / mastering, sub-sample timing), and one
global FIR can't match them all: the leftover sounds like quiet music through a telephone.
While a song is being cancelled with a confident match, we accumulate least-squares statistics
between its (aligned) reference and the game audio:
    acf[k]   = sum x[n] x[n-k]        (reference autocorrelation, Toeplitz approximation)
    cross[k] = sum d[n] x[n-k]        (game audio vs reference)
Sound effects are uncorrelated with the music, so they average out. The per-song FIR is the
LS solution, pulled towards the global FIR while little data has been collected.
"""
import hashlib
import os
import re

import numpy as np
from scipy.linalg import solve_toeplitz

from .refs import SR

TUNE_DIR = os.path.join("data", "tuning")
PRIOR_S = 10.0         # the global FIR counts as this many seconds of data
MIN_S = 5.0            # don't touch the FIR before this much data
MEMORY_S = 600.0       # older data fades out beyond ~10 min of play (tracks game updates etc.)


def _path(cue, folder):
    base = re.sub(r"[^A-Za-z0-9]+", "_", cue.name)[:48]
    key = hashlib.sha1(getattr(cue, "path", cue.name).encode()).hexdigest()[:8]
    return os.path.join(folder, f"{base}-{key}.npz")


class Tuner:
    def __init__(self, cue, h0, folder=TUNE_DIR):
        self.h0 = np.asarray(h0, dtype=np.float64)       # global FIR, (ch, taps)
        n_ch, self.taps = self.h0.shape
        self.path = _path(cue, folder) if folder else None
        self.acf = np.zeros((n_ch, self.taps))
        self.cross = np.zeros((n_ch, self.taps))
        self.count = 0.0                                 # samples accumulated
        self.xprev = np.zeros((self.taps - 1, n_ch))
        self.dirty = False      # unsaved data
        self.changed = False    # new data since the FIR was last re-solved
        self.applied = False    # a per-song FIR is in use
        if self.path and os.path.exists(self.path):
            try:
                with np.load(self.path) as z:          # closes the file (Windows locks it)
                    if z["acf"].shape == self.acf.shape:
                        self.acf, self.cross, self.count = z["acf"], z["cross"], float(z["count"])
            except (OSError, ValueError, KeyError):
                pass

    @property
    def seconds(self):
        return self.count / SR

    def add(self, x, d):
        """x: (B, ch) reference as fed to the FIR, d: (B, ch) game audio."""
        n = len(x)
        xe = np.concatenate((self.xprev, x))             # history for the lags
        T = self.taps
        decay = np.exp(-n / (MEMORY_S * SR))
        self.acf *= decay
        self.cross *= decay
        self.count = self.count * decay + n
        for ch in range(x.shape[1]):
            for k in range(T):
                seg = xe[T - 1 - k: T - 1 - k + n, ch]
                self.acf[ch, k] += np.dot(x[:, ch], seg)
                self.cross[ch, k] += np.dot(d[:, ch], seg)
        self.xprev = xe[-(T - 1):]
        self.dirty = self.changed = True

    def solve(self):
        """Per-song FIR (ch, taps), or None if there isn't enough data yet."""
        if self.seconds < MIN_S:
            return None
        h = np.empty_like(self.h0)
        for ch in range(self.h0.shape[0]):
            a = self.acf[ch] / self.count
            c = self.cross[ch] / self.count
            lam = a[0] * PRIOR_S * SR / self.count       # prior weight shrinks as data grows
            col = a.copy()
            col[0] += lam
            try:
                h[ch] = solve_toeplitz(col, c + lam * self.h0[ch])
            except (np.linalg.LinAlgError, ValueError):
                return None
        if not np.all(np.isfinite(h)):
            return None
        return h

    def save(self):
        if not (self.path and self.dirty):
            return
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            np.savez(self.path, acf=self.acf, cross=self.cross, count=self.count)
            self.dirty = False
        except OSError:
            pass
