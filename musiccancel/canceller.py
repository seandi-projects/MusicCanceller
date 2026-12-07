"""Fixed calibrated FIR + fast gain tracker.

Measurements on star_hq.wav showed the game's music path is linear and stable:
per-channel gain ~0.19, no L/R crosstalk, a ~0.2 sample delay and a slight
high-frequency roll-off. Only the level moves (ducking, a few % to ~30 %).
So the FIR shape is calibrated once and only a scalar gain is tracked live;
an adaptive NLMS instead gets knocked around by the sound effects.
"""
import numpy as np
from scipy.signal import lfilter

TAPS, PRE = 32, 16  # FIR length and its lookahead (samples) around the aligned reference
TIMING_AVG = 0.9    # per-block smoothing of the timing detector's normalization
TIMING_LP = 8       # samples: the detector's slope is smoothed over this many samples (null at
                    # SR/8 = 6 kHz): the highs are where lossy captures and noise mislead it


def calibrate(x, d, mask, taps=TAPS, stride=4):
    """Least-squares FIR per channel so that conv(x, h) ~ d where mask is set.

    x, d: (n, ch) reference (already advanced by PRE samples) and recording.
    Returns h: (ch, taps).
    """
    rows = np.flatnonzero(mask)[::stride]
    rows = rows[rows >= taps]
    h = []
    for ch in range(x.shape[1]):
        A = np.stack([x[rows - k, ch] for k in range(taps)], axis=1)
        h.append(np.linalg.lstsq(A, d[rows, ch], rcond=None)[0])
    return np.array(h)


class GainTrackingCanceller:
    """Streaming canceller: y = g(t) * (h * x), g from one-pole smoothed least squares."""

    def __init__(self, h, sr, tau=0.1, g_max=1.5):
        self.h, self.g_max = h, g_max
        self.a = np.exp(-1.0 / (tau * sr))
        n_ch = h.shape[0]
        self.zi = np.zeros((n_ch, h.shape[1] - 1))
        self.num = np.zeros(n_ch)   # running sum of d * y0
        self.den = np.zeros(n_ch)   # running sum of y0 * y0
        self.tden = 0.0             # smoothed energy of the reference's slope (timing detector)
        self.timing_err = 0.0       # last block's estimate: reference lags the game by this (samples)

    def idle(self, n):
        """Equivalent of process() with an all-zero reference, without the filtering cost."""
        self.num *= self.a ** n
        self.den *= self.a ** n
        self.zi[:] = 0.0
        self.timing_err = 0.0

    def process(self, x, d):
        """x: (B, ch) reference advanced by PRE samples, d: (B, ch). Returns (y, e)."""
        y = np.empty_like(d)
        b, a = [1 - self.a], [1, -self.a]
        num_t = den_t = 0.0
        for ch in range(d.shape[1]):
            y0, self.zi[ch] = lfilter(self.h[ch], [1.0], x[:, ch], zi=self.zi[ch])
            num, _ = lfilter(b, a, d[:, ch] * y0, zi=[self.a * self.num[ch]])
            den, _ = lfilter(b, a, y0 * y0, zi=[self.a * self.den[ch]])
            self.num[ch], self.den[ch] = num[-1], den[-1]
            g = np.where(den > 1e-12, num / np.maximum(den, 1e-12), 1.0)
            y[:, ch] = np.clip(g, 0.0, self.g_max) * y0
            # timing detector: if the reference lags the game by delta samples, what's left after
            # subtracting is ~ delta * (slope of the music), so its correlation with the slope
            # measures delta (sound effects are uncorrelated with it and average out)
            slope = np.gradient(y[:, ch])
            if TIMING_LP > 1:
                slope = np.convolve(slope, np.full(TIMING_LP, 1.0 / TIMING_LP), mode="same")
            e = d[:, ch] - y[:, ch]
            num_t += float(np.dot(e, slope))
            den_t += float(np.dot(slope, slope))
        self.tden = TIMING_AVG * self.tden + (1 - TIMING_AVG) * den_t
        self.timing_err = num_t / self.tden if self.tden > 1e-12 else 0.0
        return y, d - y
