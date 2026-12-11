"""Phase 1: offline cancellation with a hand-written cue timeline.

For each cue segment the reference is drift-corrected (resampled by the measured
clock ratio), placed on the recording's timeline, gated by a local match score,
passed through a calibrated FIR, scaled by a tracked gain and subtracted.

usage: python scripts/offline_cancel.py [--rec data/star_hq.wav] [--tau 0.1]
Writes data/out/<name>_cancelled.wav and <name>_music.wav (what was removed).
"""
import argparse
import os
import sys

import numpy as np
import soundfile as sf
import soxr

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from musiccancel.canceller import PRE, GainTrackingCanceller, calibrate  # noqa: E402

REFS = {
    "course": "game-music/tracks/1-04. Mario Bros. Circuit.flac",
    "final": "game-music/tracks/1-05. Mario Bros. Circuit (Final Lap).flac",
}
DRIFT = 20.5e-6  # reference advances (1 + DRIFT) s per recording second

# Measured with scripts/scan.py + fine alignment. lag = rec_time - ref_time (s),
# measured at t_meas; segments span [t0, t1] of the recording.
TIMELINE = {
    "data/star_hq.wav": [
        dict(cue="course", t0=13.5, t1=34.0, t_meas=15.0, lag=14.117828),
        dict(cue="course", t0=34.0, t1=101.0, t_meas=39.0, lag=14.147341),
        dict(cue="final", t0=99.5, t1=136.0, t_meas=105.0, lag=100.070337),
    ],
}

LOOKAHEAD = PRE   # samples the reference is advanced so the FIR can model +/- delay
GATE_WIN = 0.5    # s, window for the local match score
GATE_ON, GATE_OFF = 0.30, 0.15
GATE_FADE = 0.03  # s


def place_segment(ref, sr, seg, n_total):
    """Return the reference resampled + shifted onto the recording timeline (stereo)."""
    out = np.zeros((n_total, ref.shape[1]))
    rs = soxr.resample(ref, sr * (1 + DRIFT), sr)
    # recording sample n <-> resampled ref index n - shift
    shift = (seg["lag"] + DRIFT * seg["t_meas"]) * sr / (1 + DRIFT)
    shift = int(round(shift)) - LOOKAHEAD
    a, b = int(seg["t0"] * sr), min(int(seg["t1"] * sr), n_total)
    lo, hi = max(a, shift), min(b, shift + len(rs))
    out[lo:hi] = rs[lo - shift: hi - shift]
    return out


def match_score(d, x, sr, hop):
    """Per-hop normalized correlation between recording and aligned reference (mono)."""
    d, x = d.mean(1), np.roll(x.mean(1), LOOKAHEAD)
    w = int(GATE_WIN * sr)
    c = lambda s: np.concatenate(([0.0], np.cumsum(s)))
    dx, dd, xx = c(d * x), c(d * d), c(x * x)
    idx = np.arange(0, len(d), hop)
    lo, hi = np.maximum(idx - w // 2, 0), np.minimum(idx + w // 2, len(d))
    return (dx[hi] - dx[lo]) / np.sqrt((dd[hi] - dd[lo]) * (xx[hi] - xx[lo]) + 1e-12)


def gate_from_score(score, hop, sr):
    g, state = np.zeros(len(score)), 0.0
    step = hop / (GATE_FADE * sr)
    on = False
    for i, s in enumerate(score):
        on = s > GATE_ON if not on else s > GATE_OFF
        state = min(1.0, state + step) if on else max(0.0, state - step)
        g[i] = state
    return g


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rec", default="data/star_hq.wav")
    ap.add_argument("--tau", type=float, default=0.1, help="gain tracker time constant (s)")
    ap.add_argument("--block", type=int, default=512)
    args = ap.parse_args()

    d, sr = sf.read(args.rec, dtype="float64", always_2d=True)
    n, B = len(d), args.block
    segs = TIMELINE[args.rec]
    cues = sorted({s["cue"] for s in segs})

    # one stereo reference stream per cue, gated by its local match score
    streams, gates = [], []
    for cue in cues:
        ref, rsr = sf.read(REFS[cue], dtype="float64", always_2d=True)
        assert rsr == sr
        x = sum(place_segment(ref, sr, s, n) for s in segs if s["cue"] == cue)
        score = match_score(d, x, sr, B)
        gate = np.repeat(gate_from_score(score, B, sr), B)[:n]
        print(f"{cue:7s} gate open {gate.mean() * n / sr:6.1f}s of {n / sr:.1f}s")
        streams.append(x * gate[:, None])
        gates.append(gate)

    # the game's music path is the same for every cue: calibrate one FIR on all of them
    x_sum = sum(streams)
    h = calibrate(x_sum, d, np.max(gates, axis=0) > 0.99)
    print(f"calibrated FIR: gain L/R = {h[0].sum():.3f}/{h[1].sum():.3f}")

    cancellers = [GainTrackingCanceller(h, sr, tau=args.tau) for _ in cues]
    e, y = np.zeros_like(d), np.zeros_like(d)
    for k in range(0, n, B):
        blk = d[k:k + B]
        yk = sum(c.process(x[k:k + B], blk)[0] for c, x in zip(cancellers, streams))
        y[k:k + B], e[k:k + B] = yk, blk - yk

    report(d, e, x_sum.T, sr)
    os.makedirs("data/out", exist_ok=True)
    name = os.path.splitext(os.path.basename(args.rec))[0]
    sf.write(f"data/out/{name}_cancelled.wav", e, sr, subtype="PCM_24")
    sf.write(f"data/out/{name}_music.wav", y, sr, subtype="PCM_24")
    np.save("data/out/fir.npy", h)
    print(f"wrote data/out/{name}_cancelled.wav and {name}_music.wav")


def report(d, e, x_all, sr, taps=16):
    """Estimate reference-coherent (music) energy per second, before vs after.

    Fits a short least-squares FIR from the reference to each 1 s window; the
    energy of that projection approximates how much music is left.
    """
    x = np.roll(x_all.T, LOOKAHEAD, axis=0)
    before = after = 0.0
    for a in range(0, len(d) - sr, sr):
        xs = x[a:a + sr]
        if np.sum(xs**2) < 1e-6:
            continue
        cols = [np.roll(xs[:, i], k - taps // 2) for i in range(xs.shape[1]) for k in range(taps)]
        A = np.stack(cols, axis=1)
        for sig, acc in ((d, "b"), (e, "a")):
            s = sig[a:a + sr]
            proj = A @ np.linalg.lstsq(A, s, rcond=None)[0]
            if acc == "b":
                before += np.sum(proj**2)
            else:
                after += np.sum(proj**2)
    print(f"music energy estimate: before {10 * np.log10(before):.1f} dB, "
          f"after {10 * np.log10(after):.1f} dB -> reduction {10 * np.log10(before / after):.1f} dB")
    print(f"total energy reduction {10 * np.log10(np.sum(d**2) / np.sum(e**2)):.1f} dB")


if __name__ == "__main__":
    main()
