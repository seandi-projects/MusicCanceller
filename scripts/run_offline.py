"""Run the streaming engine over a recording, block by block, exactly as live.

usage: python scripts/run_offline.py data/star_hq.wav [--calibrate] [--swap [--no-align]]
  --calibrate   first pass fits the FIR from this recording and saves data/fir.npy
  --swap        also mix in swap-out songs from custom-music/ (writes <name>_swap.wav)
Writes data/out/<name>_auto.wav.
"""
import argparse
import os
import sys
import time

import numpy as np
import soundfile as sf

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from musiccancel.canceller import calibrate  # noqa: E402
from musiccancel.engine import Engine  # noqa: E402
from musiccancel.refs import SR, load_library  # noqa: E402
from musiccancel.swap import load_swaps  # noqa: E402


def run(d, cues, h=None, record=False, log=print, swaps=None, tune_dir=None):
    eng = Engine(cues, h=h, log=log, tune_dir=tune_dir)
    if swaps:
        eng.swaps, eng.swap_on = swaps, True
    if record:
        eng.record_x = []
    B = eng.block
    out = np.zeros_like(d)
    t = time.perf_counter()
    for k in range(0, len(d) - B + 1, B):
        out[k:k + B] = eng.process(d[k:k + B])
    rtf = (time.perf_counter() - t) / (len(d) / SR)
    eng.save_tuning()
    x = np.concatenate(eng.record_x) if record else None
    return out, x, rtf


def music_estimate(sig, x, taps=16):
    """Energy of the part of sig explained by reference x (1 s windows, short LS FIR)."""
    tot = 0.0
    for a in range(0, len(x) - SR, SR):
        xs = x[a:a + SR]
        if np.sum(xs ** 2) < 1e-6:
            continue
        for ch in range(2):
            A = np.stack([np.roll(xs[:, ch], k - taps // 2) for k in range(taps)], axis=1)
            s = sig[a:a + SR, ch]
            tot += np.sum((A @ np.linalg.lstsq(A, s, rcond=None)[0]) ** 2)
    return tot


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("rec")
    ap.add_argument("--calibrate", action="store_true")
    ap.add_argument("--swap", action="store_true")
    ap.add_argument("--swaps-dir", default="custom-music")
    ap.add_argument("--no-align", action="store_true")
    ap.add_argument("--tune-dir", default=None,
                    help="enable per-song fine-tuning, reading/writing its data in this folder")
    args = ap.parse_args()

    d, sr = sf.read(args.rec, dtype="float32", always_2d=True)
    assert sr == SR, f"recording must be {SR} Hz"
    cues = load_library()
    for c in cues:
        print(c)

    h = None
    if args.calibrate:
        print("calibration pass...")
        _, x, _ = run(d, cues, record=True, log=lambda *_: None)
        n = len(x)
        mask = np.abs(x).sum(axis=1) > 0
        h = calibrate(x.astype(np.float64), d[:n].astype(np.float64), mask)
        os.makedirs("data", exist_ok=True)
        np.save("data/fir.npy", h)
        print(f"saved data/fir.npy (gain L/R {h[0].sum():.3f}/{h[1].sum():.3f})")

    out, x, rtf = run(d, cues, h=h, record=True, tune_dir=args.tune_dir)
    n = len(x)
    before, after = music_estimate(d[:n], x), music_estimate(out[:n], x)
    print(f"music reduction {10 * np.log10(before / after):.1f} dB; "
          f"processing {rtf * 100:.1f}% of real time")
    os.makedirs("data/out", exist_ok=True)
    name = os.path.splitext(os.path.basename(args.rec))[0]
    sf.write(f"data/out/{name}_auto.wav", out, SR, subtype="PCM_24")
    print(f"wrote data/out/{name}_auto.wav")

    if args.swap:
        swaps = load_swaps(cues, args.swaps_dir, do_align=not args.no_align)
        out, _, _ = run(d, cues, h=h, log=lambda *_: None, swaps=swaps)
        sf.write(f"data/out/{name}_swap.wav", out, SR, subtype="PCM_24")
        print(f"wrote data/out/{name}_swap.wav")


if __name__ == "__main__":
    main()
