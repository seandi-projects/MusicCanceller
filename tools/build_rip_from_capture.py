"""Clean song 'rip' from several standing-still captures of the same song.
takes: [(wav, song_start_s)], all lined up on one song timeline (sub-sample), the intro
combined across takes, the loop across all repeats of all takes."""
import os, numpy as np, soundfile as sf, soxr
from scipy.signal import stft, istft, fftconvolve
S = os.path.dirname(os.path.abspath(__file__))
SR, NFFT, HOP = 48000, 2048, 512
FIR_GAIN, DRIFT = 0.207, 20.5e-6

def frac_shift(a, d):
    n = len(a); f = np.fft.rfftfreq(n)
    return np.fft.irfft(np.fft.rfft(a, axis=0) * np.exp(-2j * np.pi * f * d)[:, None], n, axis=0)
def spec(a): return np.stack([stft(a[:, c], nperseg=NFFT, noverlap=NFFT - HOP)[2] for c in range(2)])
def ispec(Z, n): return np.stack([istft(Z[c], nperseg=NFFT, noverlap=NFFT - HOP)[1] for c in range(2)], 1)[:n]

def refine_start(ref, ref_start, x, guess, at=3.0, win=3.0, search=0.03):
    """exact song start in x (seconds) by matching ref's song at position `at`"""
    a = ref[int((ref_start + at) * SR):int((ref_start + at + win) * SR)].mean(1)
    s = int(search * SR); b0 = int((guess + at) * SR) - s
    b = x[b0:b0 + len(a) + 2 * s].mean(1)
    c = fftconvolve(b, a[::-1], mode="valid"); k = int(np.argmax(c))
    if 0 < k < len(c) - 1:
        y0, y1, y2 = c[k - 1], c[k], c[k + 1]; k = k + 0.5 * (y0 - y2) / (y0 - 2 * y1 + y2)
    na = np.sqrt(np.sum(a * a) * np.sum(b[int(k):int(k) + len(a)] ** 2))
    return (b0 + k) / SR - at, c[int(round(k))] / na

def segment(x, start_s, pos_s, n):
    """n samples of take x from song position pos_s (fractional alignment); returns (seg, valid)"""
    t = (start_s + pos_s) * SR; i0 = int(np.floor(t))
    seg = x[i0:i0 + n + 1]
    valid = max(0, min(n, len(x) - i0))
    seg = np.pad(seg, ((0, n + 1 - len(seg)), (0, 0)))
    return frac_shift(seg, -(t - i0))[:n], valid

def local_align(ref, seg, valid, step=0.75, win=1.5, search=0.0004):
    """Warp seg onto ref with a slowly varying fractional delay: the game shifts its timing by
    tens of microseconds at different song positions in different races. Offsets are measured
    every  s (1.5 s windows, +-0.4 ms), smoothed, and applied per chunk (Hann overlap-add)."""
    n = min(len(ref), valid); W = int(win * SR); H = int(step * SR); sr_ = int(search * SR)
    centers, offs = [], []
    for c0 in range(0, n - W, H):
        a = ref[c0:c0 + W].mean(1); b0 = max(0, c0 - sr_); b = seg[b0:c0 + W + sr_].mean(1)
        if len(b) < len(a) + 2: continue
        cc = fftconvolve(b, a[::-1], mode="valid"); k = int(np.argmax(cc))
        if 0 < k < len(cc) - 1:
            y0, y1, y2 = cc[k - 1], cc[k], cc[k + 1]; k = k + 0.5 * (y0 - y2) / (y0 - 2 * y1 + y2)
        na = np.sqrt(np.sum(a * a) * np.sum(b[int(k):int(k) + len(a)] ** 2)) + 1e-12
        if cc[int(round(k))] / na > 0.5:
            centers.append(c0 + W / 2); offs.append(b0 + k - c0)
    if len(offs) < 2:
        return seg, 0.0
    offs = np.array(offs); sm = np.array([np.median(offs[max(0, i - 1):i + 2]) for i in range(len(offs))])
    out = np.zeros_like(seg); wsum = np.zeros((len(seg), 1))
    L = 2 * H; win_ = np.hanning(L)[:, None]
    for s0 in range(-H, len(seg), H):
        mid = s0 + L / 2
        d = float(np.interp(mid, centers, sm))
        a0, a1 = max(0, s0), min(len(seg), s0 + L)
        if a1 - a0 < 16: continue
        lo = max(0, a0 - 64); hi = min(len(seg), a1 + 64)
        ch = frac_shift(seg[lo:hi], -d)[a0 - lo:a1 - lo]
        ww = win_[a0 - s0:a1 - s0]
        out[a0:a1] += ch * ww; wsum[a0:a1] += ww
    return out / np.maximum(wsum, 1e-9), float(np.ptp(sm) / SR * 1e6)

def combine(segs, pn=None):
    """robust per-bin combination of aligned instances [(seg, valid)] + Wiener"""
    R = [spec(s) for s, _ in segs]; T = R[0].shape[2]
    n_full = len(segs[0][0])
    cov = [T if v >= n_full else min(T, int(v // HOP)) for _, v in segs]   # full = every frame
    mags = np.stack([np.where(np.arange(T)[None, None, :] < c, np.abs(r), np.inf) for r, c in zip(R, cov)])
    floor = mags.min(axis=0)
    Y = np.zeros_like(R[0]); cnt = np.zeros(R[0].shape)
    for r, mm in zip(R, mags):
        keep = np.isfinite(mm) & (mm <= floor * 2.0)
        Y += np.where(keep, r, 0); cnt += keep
    Y /= np.maximum(cnt, 1)
    if pn is not None:
        g = np.maximum(1 - 1.5 * (pn / np.maximum(cnt, 1)) / np.maximum(np.abs(Y) ** 2, 1e-20), 0.08)
        Y = Y * g
    return Y, cnt

def noise_psd(pairs):
    """noise spectrum from differences of instances of the same music (music cancels)"""
    ds = []
    for (a, va), (b, vb) in pairs:
        n = min(va, vb)
        if n < SR: continue
        D = np.abs(spec(a[:n]) - spec(b[:n])) ** 2 / 2; ds.append(D)
    if not ds:
        return None             # a single instance: nothing to compare, no noise filtering
    return np.median(np.concatenate(ds, axis=2), axis=2, keepdims=True)

def build(takes, loop_pos, period, out_path, use=None, intro_use=None):
    """takes: [(x, song_start_s)]; loop_pos: song position where the loop starts.
    intro_use: takes the intro is taken from (default: all used) - a take recorded mid-song only
    gives loop copies."""
    use = use if use is not None else range(len(takes))
    intro_use = intro_use if intro_use is not None else use
    P = period
    n_intro, n_loop = int(round(loop_pos * SR)), int(np.floor(P * SR))
    xf = int(0.01 * SR)
    # the intro is taken 10 ms LONGER (running into the loop) so the intro->loop seam can be
    # crossfaded without shortening anything: every piece keeps its exact length, otherwise the
    # file's loop spacing is off by the overlap (it was: 10 ms -> a jump at every seam live)
    intro = [segment(takes[i][0], takes[i][1], 0.0, n_intro + xf) for i in intro_use]
    intro = [s for s in intro if s[1] >= SR]
    loop = []
    for i in use:
        x, st = takes[i]; k = 0
        while True:
            seg = segment(x, st, loop_pos + k * P, n_loop)
            if seg[1] < 2 * SR: break
            loop.append(seg); k += 1
    ref_i, ref_l = intro[0][0], loop[0][0]
    intro = [intro[0]] + [(local_align(ref_i, sg, v)[0], v) for sg, v in intro[1:]]
    loop = [loop[0]] + [(local_align(ref_l, sg, v)[0], v) for sg, v in loop[1:]]
    pairs = [(intro[a], intro[b]) for a in range(len(intro)) for b in range(a + 1, len(intro))] +             [(loop[a], loop[b]) for a in range(len(loop)) for b in range(a + 1, len(loop))]
    pn = noise_psd(pairs)
    Yi, ci = combine(intro, pn); Yl, cl = combine(loop, pn)
    intro_a, loop_a = ispec(Yi, n_intro + xf), ispec(Yl, n_loop)
    w = (0.5 - 0.5 * np.cos(np.linspace(0, np.pi, xf)))[:, None]
    seam = intro_a[n_intro:] * (1 - w) + loop_a[:xf] * w       # intro's own continuation -> loop
    song = np.concatenate([intro_a[:n_intro], seam, loop_a[xf:], loop_a]) / FIR_GAIN
    assert len(song) == n_intro + 2 * n_loop
    song = soxr.resample(song, SR, SR * (1 + DRIFT))
    peak = np.abs(song).max()
    if peak > 0.98: song *= 0.98 / peak
    sf.write(out_path, song.astype(np.float32), SR, subtype="PCM_24")
    print(f"  {os.path.basename(out_path)}: intro from {len(intro)} take(s), loop from {len(loop)} repeat(s) "
          f"(copies per moment: intro {np.median(ci):.0f}, loop {np.min(cl):.0f}-{np.max(cl):.0f}); {len(song) / SR:.1f}s")
    return song

def align_take(x0, st0, x, guess, positions=(2, 8, 14, 20, 26, 32, 38)):
    """Resample take x to x0's speed and find its exact song start: offsets measured at several
    song positions, straight-line fit (start + speed)."""
    st, _ = refine_start(x0, st0, x, guess)
    pts = []
    for at in positions:
        if (st + at + 3) * SR > len(x) or (st0 + at + 3) * SR > len(x0): continue
        t, sc = refine_start(x0, st0, x, st, at=at, search=0.003)
        if sc > 0.6: pts.append((at, t))
    a = np.array(pts)
    slope, icpt = np.polyfit(a[:, 0], a[:, 1], 1)      # start estimate drifts by slope per s of song
    rate = 1 + slope                                    # x runs this much slower than x0
    x2 = soxr.resample(x, SR, SR / rate) if abs(slope) > 2e-6 else x
    st2, sc2 = refine_start(x0, st0, x2, icpt / rate)
    resid = []
    for at, _ in pts:
        t, _ = refine_start(x0, st0, x2, st2, at=at, search=0.003); resid.append((t - st2) * 1e6)
    print(f"  speed vs first take {(rate - 1) * 1e6:+.1f} ppm; start {st2:.5f}s; "
          f"left-over timing spread {np.ptp(resid):.1f} us over {len(pts)} points")
    return x2, st2

if __name__ == "__main__":
    rd = lambda n: sf.read(f"{S}/{n}.wav", dtype="float64", always_2d=True)[0]
    x0 = rd("gv_music"); takes = [(x0, 11.72)]
    for n, go in (("gv_still_1", 4.553), ("gv_still_2", 5.413)):
        print(n); takes.append(align_take(x0, 11.72, rd(n), go + 0.755))
    build(takes, 41.25 - 11.72, 34.19351, f"{S}/Ghost Valley v2.flac")
    build([(rd("gv_final_lap"), 5.95)], 19.25 - 5.95, 21.88284, f"{S}/Ghost Valley (Final Lap) v2.flac")
