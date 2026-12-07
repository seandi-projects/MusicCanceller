"""Remove a looping background sound from captures before building a rip from them
(build_rip_from_capture.py / build_snes.py).
Default loop: the race-start crowd (cut from a Whistlestop Summit standing-still capture with its
music cancelled: one 25.50346 s loop, data/crowd_loop_whistlestop.npy, the same on every course).
Course ambience (e.g. Vanilla Lake's ~2.62 s loop) is folded out of a music-cancelled capture with
fold_loop() and removed with remove_loop(..., loop=that).
usage: python tools/remove_crowd.py <in.flac> <out.flac> [...more pairs]"""
import sys, numpy as np, soundfile as sf
from scipy.signal import fftconvolve
CROWD = np.load("data/crowd_loop_whistlestop.npy"); SR = 48000
TAPS = 48


def loop_at(loop, phase, rate, n):
    """the loop for n samples, starting at loop phase `phase` (samples), played `rate`x."""
    P = len(loop)
    reps = int(np.ceil((phase % P + n * rate) / P)) + 2
    t = np.concatenate([loop] * reps)
    i = np.arange(n) * rate + phase % P
    out = np.empty((n, 2))
    for ch in range(2):
        out[:, ch] = np.interp(i, np.arange(len(t)), t[:, ch])
    return out


def offset_at(loop, d, t0, win, phase, rate, search):
    """fine loop offset (samples) in d around sample t0 vs the prediction"""
    seg = d[t0:t0 + win].mean(1)
    ref = loop_at(loop, phase + t0 * rate - search, rate, win + 2 * search).mean(1)
    cc = fftconvolve(ref, seg[::-1], mode="valid")
    e = fftconvolve(ref ** 2, np.ones(win), mode="valid")
    nc = cc / np.sqrt(e * np.dot(seg, seg) + 1e-20)
    k = int(np.argmax(nc))
    if 0 < k < len(nc) - 1:
        y0, y1, y2 = nc[k - 1], nc[k], nc[k + 1]; kk = k + 0.5 * (y0 - y2) / (y0 - 2 * y1 + y2)
    else: kk = k
    return kk - search, nc[k]


def remove_loop(d, name, loop=CROWD, what="crowd", min_score=0.06):
    P = len(loop)
    # coarse phase from 30 s (or what there is) after 10 s
    a0 = min(10 * SR, len(d) // 4); seg = d[a0:a0 + min(30 * SR, len(d) - a0 - SR)].mean(1)
    t = np.concatenate([loop] * (len(seg) // P + 3)).mean(1)[: P + len(seg)]
    cc = fftconvolve(t, seg[::-1], mode="valid")[:P]
    phase0 = (int(np.argmax(cc)) - a0) % P           # loop phase at sample 0
    # offsets every 10 s (20 s windows), fit drift
    pts = []
    for t0 in range(2 * SR, len(d) - 20 * SR, 10 * SR):
        o, sc = offset_at(loop, d, t0, 20 * SR, phase0, 1.0, min(int(0.01 * SR), P // 4))
        pts.append((t0, o, sc))
    a = np.array(pts)
    good = a[a[:, 2] > min_score]
    if len(good) < 3:
        print(f"{name}: no {what} found (best match {a[:, 2].max():.3f}) - left as is")
        return d
    slope, icpt = np.polyfit(good[:, 0], good[:, 1], 1)
    resid = good[:, 1] - (slope * good[:, 0] + icpt)
    rate = 1 + slope; phase = phase0 + icpt
    print(f"{name}: {what} speed {slope*1e6:+.1f} ppm vs capture, timing spread {np.ptp(resid)/SR*1e6:.0f} us over {len(good)} points, scores {good[:,2].min():.2f}-{good[:,2].max():.2f}")
    c = loop_at(loop, phase, rate, len(d))
    # MISO LS: each output channel from both loop channels, TAPS taps centred
    half = TAPS // 2
    out = d.copy()
    for ch in range(2):
        cols = []
        for src in range(2):
            for k in range(-half, half):
                cols.append(np.roll(c[:, src], k))
        A = np.stack(cols, 1)
        rows = slice(SR, len(d) - SR)
        h = np.linalg.lstsq(A[rows][::2], d[rows, ch][::2], rcond=None)[0]
        out[:, ch] = d[:, ch] - A @ h
    def score(x):
        s = x[a0:a0 + len(seg)].mean(1)
        r = loop_at(loop, phase + a0 * rate, rate, len(s)).mean(1)
        return np.dot(s, r) / np.sqrt(np.dot(s, s) * np.dot(r, r))
    print(f"   {what} match before {score(d):+.3f}, after {score(out):+.3f}; audio energy removed "
          f"{10*np.log10(np.sum(d**2)/np.sum(out**2)):.2f} dB")
    return out


def remove_crowd(d, name):
    return remove_loop(d, name)


def fold_loop(r, period_s, a=0, b=None):
    """Average r[a:b] (music already cancelled) over its repeats of a (fractional) period: a clean
    copy of a looping background sound, round(period * SR) samples long."""
    b = len(r) if b is None else b
    n = int(round(period_s * SR)); Pf = period_s * SR
    k_max = int((b - a - n) // Pf)
    acc = np.zeros((n, 2))
    for k in range(k_max):
        i = a + k * Pf + np.arange(n)
        for ch in range(2):
            acc[:, ch] += np.interp(i, np.arange(len(r)), r[:, ch])
    return acc / max(k_max, 1), k_max


if __name__ == "__main__":
    args = sys.argv[1:]
    for src, dst in zip(args[::2], args[1::2]):
        d, _ = sf.read(src, dtype="float64", always_2d=True)
        sf.write(dst, remove_crowd(d, src), SR, subtype="PCM_24")
