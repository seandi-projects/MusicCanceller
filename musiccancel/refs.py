"""Reference cue library: load FLACs, find loop periods, map positions into the valid range."""
import glob
import hashlib
import json
import os
import re

import numpy as np
import soundfile as sf
import soxr
from scipy.signal import fftconvolve

from .folders import FREE_ROAM, GAME_MUSIC, TRACKS

SR = 48000
SR_LOW = 2000     # coarse search rate
SR_LOOP = 4000    # loop analysis rate

# songs (exact names) that are NOT cancelled (treated like sound effects). Exact, not "contains":
# "Jump Up, Super Star! (Super Mario Odyssey)" (free roam) must still load
IGNORE = ["Super Star"]

# game-music/<FREE_ROAM>/: free-roam music. Searched less often than track music (searchcfg "free_cycle"),
# and every free-roam song is its own group (not part of a course, whatever its name).

# Analysis results are cached per audio file and reused while the file's size and
# modification time are unchanged. Bump CACHE_VERSION when the analysis changes.
CACHE_DIR = os.path.join("data", "cache")
CACHE_VERSION = 1


def _frac_table(taps, n):
    """Kaiser-windowed sinc fractional-delay filters; row f reads position i0 + f/n."""
    k = np.arange(taps)
    f = np.arange(n)[:, None] / n
    t = f + taps // 2 - 1 - k
    win = np.i0(8.0 * np.sqrt(np.clip(1 - (t / (taps / 2)) ** 2, 0, 1))) / np.i0(8.0)
    return (np.sinc(t) * win).astype(np.float32)


FRAC_TAPS, FRAC_N = 32, 1024
RATE_EXACT = 5e-5   # below this, a block is read at one fractional offset (drift < 0.03 samples)
FRAC_TABLE = _frac_table(FRAC_TAPS, FRAC_N)


def group_of(name):
    """'DK Spaceport (Lap 2)' -> 'DK Spaceport' (cues of one course share a group)."""
    return re.sub(r"\s*\(.*\)\s*$", "", name)


class Cue:
    def __init__(self, name, audio, sr=SR):
        self.name = name
        self.group = group_of(name)
        mono = audio.mean(axis=1)
        period, start, end = find_loop(soxr.resample(mono, sr, SR_LOOP))
        scale = sr // SR_LOOP
        self._set_audio(audio)
        self.period, self.valid_end, self.exact = 0, len(audio), False
        if period:
            self.period = refine_period(mono, period * scale, (end - SR_LOOP) * scale)
            self.valid_end = end * scale
            self.exact = self._loop_is_exact(mono, start * scale)
            if self.exact:
                # later loops are identical: wrap right after the first, drop the rest
                self.valid_end = start * scale + 4 * sr
                keep = self.valid_end + 2 * sr   # tail so reads/searches across the wrap work
                self._set_audio(audio[:keep])
            # else: loops differ a little, so use as much of the rip as possible
        self.low = soxr.resample(mono[:self.length], sr, SR_LOW).astype(np.float32)

    @classmethod
    def from_cache(cls, name, meta, padded, low):
        cue = cls.__new__(cls)
        cue.name, cue.group = name, group_of(name)
        cue.period, cue.valid_end = float(meta["period"]), int(meta["valid_end"])
        cue.exact, cue.length = bool(meta["exact"]), int(meta["length"])
        cue._padded, cue.low = padded, low
        return cue

    def _set_audio(self, audio):
        self.length = len(audio)
        # int16 is exact for 16-bit rips and halves memory
        pad = np.zeros((FRAC_TAPS, 2), dtype=np.int16)
        pcm = np.clip(np.round(audio * 32768), -32768, 32767).astype(np.int16)
        self._padded = np.concatenate((pad, pcm, pad))

    def _loop_is_exact(self, mono, start, n=SR // 2):
        """Does every checked spot in [start, valid_end) equal the audio one period earlier?"""
        for a in np.linspace(start + 3 * SR, self.valid_end - n - SR, 4).astype(int):
            s1 = mono[a:a + n]
            s0 = self.read(a - self.period, n).mean(axis=1)
            if np.dot(s1, s0) / np.sqrt(np.dot(s1, s1) * np.dot(s0, s0) + 1e-12) < 0.999:
                return False
        return True

    def wrap(self, pos):
        """Map a reference position (samples) past the loop end back into [.., valid_end)."""
        if self.period and pos >= self.valid_end:
            pos -= self.period * (np.floor((pos - self.valid_end) / self.period) + 1)
        return pos

    def wrap_diff(self, a, b):
        """a - b, taking the loop into account (positions one period apart are equal)."""
        d = a - b
        if self.period:
            d -= self.period * np.round(d / self.period)
        return d

    def read(self, pos, n, rate=1.0):
        """n stereo samples starting at fractional position `pos` (unwrapped), (n, 2),
        advancing `rate` reference samples per output sample (the game may play a song
        slightly fast, e.g. DK Spaceport ~+0.2 %)."""
        if abs(rate - 1.0) > RATE_EXACT:
            return self._read_rate(pos, n, rate)
        p = self.wrap(pos)
        if self.period and p + n > self.valid_end:
            m = int(np.ceil(self.valid_end - p))
            if m < n:      # (m == n: the loop point is inside the last sample, nothing to split)
                return np.concatenate((self._read(p, m), self._read(p + m - self.period, n - m)))
        return self._read(p, n)

    def _read(self, p, n):
        if n <= 0:     # np.correlate would swap its inputs and return 2 samples
            return np.zeros((0, 2), dtype=np.float32)
        i0 = int(np.floor(p))
        h = FRAC_TABLE[int((p - i0) * FRAC_N) % FRAC_N]
        a = i0 - FRAC_TAPS // 2 + 1 + FRAC_TAPS    # index into the zero-padded audio
        m = n + FRAC_TAPS - 1
        if a < 0 or a + m > len(self._padded):
            # partly before the start / after the end: silence there, audio where it exists
            seg = np.zeros((m, 2), dtype=np.float32)
            lo, hi = max(a, 0), min(a + m, len(self._padded))
            if hi > lo:
                seg[lo - a: hi - a] = self._padded[lo:hi].astype(np.float32) * (1 / 32768)
        else:
            seg = self._padded[a: a + m].astype(np.float32) * (1 / 32768)
        return np.stack([np.correlate(seg[:, c], h, mode="valid") for c in range(2)], axis=1)

    def _read_rate(self, pos, n, rate):
        """Per-sample sinc interpolation at an arbitrary rate (with loop wrapping)."""
        p = pos + rate * np.arange(n)
        if self.period:
            over = p >= self.valid_end
            p[over] -= self.period * (np.floor((p[over] - self.valid_end) / self.period) + 1)
        i0 = np.floor(p).astype(np.int64)
        taps = FRAC_TABLE[((p - i0) * FRAC_N).astype(np.int64) % FRAC_N]        # (n, T)
        idx = (i0 - FRAC_TAPS // 2 + 1 + FRAC_TAPS)[:, None] + np.arange(FRAC_TAPS)[None, :]
        ok = (idx >= 0) & (idx < len(self._padded))
        seg = self._padded[np.clip(idx, 0, len(self._padded) - 1)].astype(np.float32)  # (n,T,2)
        seg *= ok[:, :, None] * (1 / 32768)
        return np.einsum("nt,ntc->nc", taps, seg)

    def __repr__(self):
        loop = (f"loops every {self.period / SR:.3f}s after {self.valid_end / SR:.1f}s"
                f"{' (exact)' if self.exact else ''}" if self.period else "no loop")
        return f"Cue({self.name}, {loop}, {self.length / SR:.1f}s kept)"


def find_loop(x, win_s=8.0, min_period_s=20.0):
    """Find the loop period of a rip (intro + N loops + fade) by self-similarity.

    Returns (period, start, end) in SR_LOOP samples: over [start, end) the rip
    resembles itself one period earlier; after `end` comes the fade. period is 0 if
    no clear loop was found.
    """
    w, n = int(win_s * SR_LOOP), len(x)
    probe = x[n // 2 - w: n // 2]           # a window from the middle of the rip
    probe = probe - probe.mean()
    num = fftconvolve(x, probe[::-1], mode="valid")
    csum = np.concatenate(([0.0], np.cumsum(x.astype(np.float64) ** 2)))
    energy = csum[w:] - csum[:-w]
    score = num / np.sqrt(energy * np.dot(probe, probe) + 1e-12)
    own = n // 2 - w
    far = np.abs(np.arange(len(score)) - own) >= int(min_period_s * SR_LOOP)
    best = int(np.argmax(np.where(far, score, -1)))
    if score[best] < 0.8:
        return 0, n, n
    period = abs(best - own)

    seg = SR_LOOP

    def repeats(a):
        """Does the second at `a` resemble the one a period earlier? (+/-3 samples of
        slack, since the true period is fractional at this rate)"""
        if a - period - 3 < 0:
            return False
        s1, s0 = x[a:a + seg], x[a - period:a - period + seg]
        best = max(np.dot(s1, x[a - period + k:a - period + k + seg]) for k in range(-3, 4))
        c = best / np.sqrt(np.dot(s1, s1) * np.dot(s0, s0) + 1e-12)
        r = np.sqrt(np.dot(s1, s1) / (np.dot(s0, s0) + 1e-12))
        return c > 0.6 and 0.9 < r < 1.1

    # last repeating second before the fade, then walk back to where repeating starts
    end = next((a for a in range(n - seg, period, -seg) if repeats(a)), None)
    if end is None:
        return 0, n, n
    start = end
    while repeats(start - seg):
        start -= seg
    if end - start < 4 * seg:            # too short a stretch to trust
        return 0, n, n
    return period, start, end + seg


def refine_period(x, period, at, win=2 * SR, search=64):
    """Refine a coarse loop period to sub-sample precision at the full rate."""
    a = x[at - win: at]
    b = x[at - win - period - search: at - period + search]
    c = fftconvolve(b, a[::-1], mode="valid")
    k = int(np.argmax(c))
    if 0 < k < len(c) - 1:
        y0, y1, y2 = c[k - 1], c[k], c[k + 1]
        k = k + 0.5 * (y0 - y2) / (y0 - 2 * y1 + y2)
    return period + search - k


def cue_name(path):
    """'game-music/tracks/1-18. DK Spaceport (Lap 2).flac' -> 'DK Spaceport (Lap 2)'."""
    return re.sub(r"^[\d-]+\.\s*", "", os.path.splitext(os.path.basename(path))[0])


def file_key(path):
    """Identity of a file's contents for caching: path, size, modification time."""
    st = os.stat(path)
    return f"{os.path.abspath(path)}|{st.st_size}|{st.st_mtime_ns}|v{CACHE_VERSION}"


def cache_prefix(path):
    """Readable part of a file's cache names (from its file name; no "-" in it)."""
    return re.sub(r"[^A-Za-z0-9]+", "_", os.path.splitext(os.path.basename(path))[0])[:48]


def cache_stem(path, extra=""):
    """data/cache/<readable name>-<hash of file key>; stale entries share the readable prefix."""
    base = cache_prefix(path)
    digest = hashlib.sha1((file_key(path) + extra).encode()).hexdigest()[:12]
    return os.path.join(CACHE_DIR, f"{base}-{digest}")


def _drop_stale(stem):
    """Remove older cache entries for the same file (different hash)."""
    prefix = os.path.basename(stem).rsplit("-", 1)[0] + "-"
    for f in glob.glob(os.path.join(CACHE_DIR, prefix + "*")):
        if not os.path.basename(f).startswith(os.path.basename(stem)):
            try:
                os.remove(f)
            except OSError:
                pass


def load_cue(path, name, loader):
    """Cue for an audio file, from the cache if the file is unchanged, else analyzed + cached.

    loader(path) -> (n, 2) float32 audio at SR; only called on a cache miss.
    """
    stem = cache_stem(path)
    try:
        with open(stem + ".json") as f:
            meta = json.load(f)
        padded = np.load(stem + ".npy", mmap_mode="r")      # read from disk on demand
        low = np.load(stem + ".low.npy")
        return Cue.from_cache(name, meta, padded, low), True
    except (OSError, ValueError, KeyError):
        pass
    cue = Cue(name, loader(path))
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        _drop_stale(stem)
        np.save(stem + ".npy", cue._padded)
        np.save(stem + ".low.npy", cue.low)
        with open(stem + ".json", "w") as f:      # written last: marks the entry complete
            json.dump({"period": float(cue.period), "valid_end": int(cue.valid_end),
                       "exact": bool(cue.exact), "length": int(cue.length)}, f)
    except OSError as e:
        print(f"(couldn't write cache for {name}: {e})")
    return cue, False


def _read_flac(path):
    audio, sr = sf.read(path, dtype="float32", always_2d=True)
    return soxr.resample(audio, sr, SR) if sr != SR else audio


def is_cached(path, extra=""):
    """Whether load_cue (or a swap's alignment, with its extra key) will come from the cache."""
    try:
        return os.path.exists(cache_stem(path, extra) + ".json")
    except OSError:
        return False


def song_cached(path):
    """Whether a library song loads entirely from the cache (analysis + first-pass features)."""
    from .firstpass import CACHE_SUFFIX
    try:
        return is_cached(path) and os.path.exists(cache_stem(path) + CACHE_SUFFIX)
    except OSError:
        return False


def load_features(cue, path):
    """The song's first-pass features (firstpass.py), from the cache or computed (~0.3 s) and
    cached as data/cache/<name>-<hash>.fp<N>.npy."""
    from .firstpass import CACHE_SUFFIX, song_features
    fn = cache_stem(path) + CACHE_SUFFIX
    try:
        return np.load(fn), True
    except (OSError, ValueError):
        pass
    f = song_features(cue)
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        np.save(fn, f)
    except OSError as e:
        print(f"(couldn't write first-pass cache for {cue.name}: {e})")
    return f, False


def list_library(folder=GAME_MUSIC, skip=()):
    """[(category, path, name)] of the songs load_library would load, without loading anything.
    Songs live in folder/<category>/ (tracks, intros, free-roam); files directly in folder count as tracks."""
    skip = {s.lower() for s in skip}
    paths = [(TRACKS, p) for p in glob.glob(os.path.join(folder, "*.flac"))]
    paths += [(os.path.basename(os.path.dirname(p)), p) for p in glob.glob(os.path.join(folder, "*", "*.flac"))]
    out = []
    for category, path in sorted(paths, key=lambda cp: cp[1]):
        name = cue_name(path)
        if category.lower() in skip or name.lower() in {ig.lower() for ig in IGNORE}:
            continue
        out.append((category, path, name))
    return out


def load_library(folder=GAME_MUSIC, log=print, skip=(), progress=None):
    """Every song from list_library. skip: categories not to load (e.g. ("intros",) - less memory
    and searching). progress(i, n, name, cached) is called before each song."""
    items = list_library(folder, skip)
    lib, fresh = [], 0
    for i, (category, path, name) in enumerate(items):
        if progress:
            progress(i, len(items), name, song_cached(path))
        cue, cached = load_cue(path, name, _read_flac)
        cue.fp, fp_cached = load_features(cue, path)
        cached = cached and fp_cached
        cue.path, cue.category = path, category
        if category == FREE_ROAM:
            cue.group = name
        lib.append(cue)
        fresh += not cached
        if log and not cached:
            log(f"analyzed {cue}")
    if log:
        log(f"{len(lib)} songs loaded ({len(lib) - fresh} from cache, {fresh} analyzed)")
    return lib


if __name__ == "__main__":
    load_library()
