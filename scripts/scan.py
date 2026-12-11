"""Scan a recording against every reference cue and report which cue plays where.

Slides a window over the recording, cross-correlates each window with each
reference (mono, downsampled), and prints the best cue, its offset in the
reference, and a normalized match score (0..1).

usage: python scripts/scan.py data/star_hq.wav [--win 2.0] [--hop 1.0]
"""
import argparse
import glob
import os

import numpy as np
import soundfile as sf
import soxr
from scipy.signal import fftconvolve

SR_LOW = 8000


def load_mono_low(path):
    x, sr = sf.read(path, dtype="float32", always_2d=True)
    return soxr.resample(x.mean(axis=1), sr, SR_LOW)


def normalized_xcorr(ref, win):
    """Score of `win` matched at every offset in `ref`, in [-1, 1]."""
    num = fftconvolve(ref, win[::-1], mode="valid")
    csum = np.concatenate(([0.0], np.cumsum(ref.astype(np.float64) ** 2)))
    energy = csum[len(win):] - csum[:-len(win)]
    return num / (np.sqrt(energy * np.dot(win, win)) + 1e-9)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("recording")
    ap.add_argument("--refs", default="game-music")
    ap.add_argument("--win", type=float, default=2.0)
    ap.add_argument("--hop", type=float, default=1.0)
    args = ap.parse_args()

    rec = load_mono_low(args.recording)
    refs = {os.path.basename(p): load_mono_low(p)
            for p in sorted(glob.glob(os.path.join(args.refs, "*.flac")))}

    w, h = int(args.win * SR_LOW), int(args.hop * SR_LOW)
    print(f"{'time':>6}  {'score':>5}  {'ref offset':>10}  cue")
    for start in range(0, len(rec) - w, h):
        win = rec[start:start + w]
        if np.dot(win, win) < 1e-6:
            print(f"{start / SR_LOW:6.1f}  silent")
            continue
        best = max(
            ((name, *_peak(normalized_xcorr(ref, win))) for name, ref in refs.items()),
            key=lambda t: t[1],
        )
        name, score, off = best
        print(f"{start / SR_LOW:6.1f}  {score:5.2f}  {off / SR_LOW:10.3f}  {name}")


def _peak(c):
    i = int(np.argmax(c))
    return float(c[i]), i


if __name__ == "__main__":
    main()
