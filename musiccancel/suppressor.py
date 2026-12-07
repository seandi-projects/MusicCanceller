"""Leftover-music suppressor: a second stage after the subtraction (like the residual-echo
suppressor of a phone's echo canceller).

The subtraction needs the music's exact waveform and timing; whatever it misses (timing
wobble, rip/game mix differences, moments the gate is shut) is left in the output. This stage
only needs the music's rough loudness per frequency, which we know from the reference, so it
still works when the waveform match doesn't: per 20 ms frame and frequency bin it turns the
output down by the share that is (estimated) leftover music, never below GAIN_MIN.

Leftover music estimate per bin:
    |unsubtracted music|^2               (gate shut / faded / muted: the music wasn't removed)
  + beta * |subtracted music|^2          (what the subtraction typically misses, learned per bin
                                          from the output's correlation with the music, ~1 s)
STFT: 2 x block frame, sqrt-Hann, 50 % overlap -> one block (10 ms) of extra latency. With all
gains at 1 the output is the input, delayed by one block.
"""
import numpy as np

GAIN_MIN = 0.18        # never turn a bin down more than this (-15 dB): limits sound-effect damage
OVERSUB = 2.0          # leftover estimate scale (> 1 suppresses harder; 2: +1 dB vs 1, sound effects -0.2 dB)
BETA_MIN = 0.003       # assume at least this much of the subtracted music is left (-25 dB)
LEARN_TAU = 1.0        # s, averaging of the per-bin leak estimate
GAIN_SMOOTH = 0.5      # per-frame smoothing of the gains (less "musical noise")


class Suppressor:
    def __init__(self, block, ch=2, sr=48000):
        self.n = block
        k = np.arange(2 * block)
        self.win = np.sqrt(0.5 - 0.5 * np.cos(2 * np.pi * k / (2 * block)))[:, None]  # periodic
        self.prev = np.zeros((3, block, ch))      # last block of e, unsubtracted, subtracted
        self.tail = np.zeros((block, ch))
        nb = block + 1
        self.syy = np.zeros(nb)
        self.sey = np.zeros(nb, dtype=complex)
        self.a = np.exp(-block / (LEARN_TAU * sr))
        self.g = np.ones(nb)
        self.on = True
        self.last_gain_db = 0.0                    # debug: mean gain applied in the last frame

    def process(self, e, u, ys):
        """e: output after subtraction, u: music NOT subtracted (estimate), ys: music subtracted;
        all (block, ch). Returns the cleaned output, delayed by one block."""
        cur = np.stack((e, u, ys))
        frames = np.concatenate((self.prev, cur), axis=1) * self.win[None]
        self.prev = cur
        E, U, Y = np.fft.rfft(frames, axis=1)              # (bins, ch) each
        pu = np.sum(np.abs(U) ** 2, axis=1)
        py = np.sum(np.abs(Y) ** 2, axis=1)
        pe = np.sum(np.abs(E) ** 2, axis=1)
        if py.sum() > 1e-9:
            self.syy = self.a * self.syy + (1 - self.a) * py
            self.sey = self.a * self.sey + (1 - self.a) * np.sum(E * np.conj(Y), axis=1)
        if self.on and (pu.sum() > 1e-12 or py.sum() > 1e-12):
            beta = np.clip(np.abs(self.sey) ** 2 / np.maximum(self.syy, 1e-20) ** 2, BETA_MIN, 1.0)
            left = OVERSUB * (pu + beta * py)
            g = np.clip(1.0 - left / np.maximum(pe, 1e-20), GAIN_MIN, 1.0)
            g = np.minimum(g, np.convolve(g, [1 / 3, 1 / 3, 1 / 3], mode="same") + 0.05)
            self.g = GAIN_SMOOTH * self.g + (1 - GAIN_SMOOTH) * g
        else:
            self.g = GAIN_SMOOTH * self.g + (1 - GAIN_SMOOTH)
            if self.g.min() > 0.999:
                self.g[:] = 1.0
        self.last_gain_db = float(10 * np.log10(np.mean(self.g ** 2)))
        out = np.fft.irfft(E * self.g[:, None], n=2 * self.n, axis=0) * self.win
        res = self.tail + out[:self.n]
        self.tail = out[self.n:]
        return res
