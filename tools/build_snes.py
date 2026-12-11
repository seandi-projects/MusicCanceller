"""Build a course's FLACs from standing-still captures ("Record what the canceller hears" _in.flac):
crowd removed (remove_crowd.py), song start from GO (+0.749 s) or the final-lap jingle (+3.92 s),
loop length + loop start found by self-similarity, then build_rip_from_capture.build.
usage: python tools/build_snes.py "<Course>" --course rec1 [rec2 ...] --final rec [...] [--out DIR]
(rec = recording stem in data/recordings, e.g. 2026-10-10_16-47-31)"""
import argparse, importlib.util, os, sys
import numpy as np, soundfile as sf, soxr
from scipy.signal import fftconvolve
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import remove_crowd as rc
spec = importlib.util.spec_from_file_location("b", os.path.join(os.path.dirname(os.path.abspath(__file__)), "build_rip_from_capture.py"))
b = importlib.util.module_from_spec(spec); spec.loader.exec_module(b)
SR = 48000
GO_DELAY, JINGLE_DELAY = 0.749, 3.92


def find(x, tpl_path, n_s):
    t, sr = sf.read(tpl_path, dtype="float64", always_2d=True)
    if sr != SR: t = soxr.resample(t, sr, SR)
    tpl = t[:int(n_s * SR)].mean(1); m = x.mean(1)
    c = fftconvolve(m, tpl[::-1], mode="valid"); e = fftconvolve(m ** 2, np.ones(len(tpl)), mode="valid")
    nc = c / np.sqrt(e * np.dot(tpl, tpl) + 1e-20); k = int(np.argmax(nc))
    return k / SR, nc[k], len(t) / SR


def song_start(x, final):
    if final:
        t, s, _ = find(x, "game-jingles/Final Lap Jingle.wav", 1.3)
        return t + JINGLE_DELAY, f"final lap jingle at {t:.3f}s ({s:.2f})"
    # race start: the engine's own countdown detector (the same timing the live app uses)
    import re
    sys.path.insert(0, os.getcwd())
    from musiccancel.engine import Engine
    from musiccancel.refs import load_library
    logs = []; eng = Engine(_lib(load_library), log=logs.append, tune_dir=None)
    xf = x.astype(np.float32)
    for k in range(0, min(len(xf), 30 * SR) - 479, 480):
        eng.process(xf[k:k + 480])
    go = [l for l in logs if "race start" in l]
    best = max(go, key=lambda l: float(re.search(r"score ([\d.]+)", l).group(1)))
    t = float(re.search(r"\[\s*([\d.]+)s\]", best).group(1)); d = float(re.search(r"start in (-?[\d.]+)s", best).group(1))
    return t + d, f"GO found ({best.split('(GO, ')[1].split(')')[0]})"


_LIB = []
def _lib(load_library):
    if not _LIB:
        _LIB.extend(load_library(log=None))
    return _LIB


def sim(m, a, p, L):
    x, y = m[a:a + L], m[a + p:a + p + L]
    return np.dot(x, y) / np.sqrt(np.dot(x, x) * np.dot(y, y) + 1e-20)


def loop_of(x, st):
    m = x.mean(1); avail = len(m) / SR - st
    a0 = int((st + min(15, avail / 4)) * SR); tpl = m[a0:a0 + 3 * SR]
    c = fftconvolve(m, tpl[::-1], mode="valid"); e = fftconvolve(m ** 2, np.ones(len(tpl)), mode="valid")
    nc = c / np.sqrt(e * np.dot(tpl, tpl) + 1e-20)
    lo = a0 + 8 * SR; k = lo + int(np.argmax(nc[lo:]))
    p = k - a0
    L = int(min(30, (len(m) - a0 - p) / SR - 1) * SR)
    p = max(range(p - 200, p + 201), key=lambda q: sim(m, a0, q, L))
    score = sim(m, a0, p, L)
    start = next((q for q in np.arange(0, 60, 0.25) if sim(m, int((st + q) * SR), p, SR // 2) > 0.9), 0.0)
    return p, score, float(np.ceil(start + 0.25))


def build(course, recs, final, out_dir):
    name = f"{course} (Final Lap)" if final else course
    takes = []
    for r in recs:
        x, _ = sf.read(f"data/recordings/{r}_in.flac", dtype="float64", always_2d=True)
        x = rc.remove_crowd(x, r)
        st, how = song_start(x, final)
        print(f"  {r}: {how} -> song at {st:.3f}s")
        takes.append((x, st))
    p, score, loop_pos = loop_of(*takes[0])
    print(f"  {name}: loop {p / SR:.5f}s (similarity {score:.3f}), loop starts ~{loop_pos:.2f}s into the song")
    x0, st0 = takes[0]
    al = [takes[0]] + [b.align_take(x0, st0, x, st) for x, st in takes[1:]]
    b.build(al, loop_pos, p / SR, os.path.join(out_dir, f"{name}.flac"))
    return p / SR


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("course"); ap.add_argument("--course", dest="recs", nargs="+", default=[])
    ap.add_argument("--final", nargs="+", default=[]); ap.add_argument("--out", default=os.path.join("game-music", "tracks"))
    a = ap.parse_args()
    pc = build(a.course, a.recs, False, a.out) if a.recs else None
    pf = build(a.course, a.final, True, a.out) if a.final else None
    if pc and pf:
        print(f"final-lap speed-up: {(pc / pf - 1) * 100:.1f} %")
