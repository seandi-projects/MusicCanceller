"""Swap-outs: replacement songs (e.g. parodies) played in place of a cancelled cue.

A file in custom-music/ belongs to the cue whose name its file name contains
("Mario Bros. Circuit (Final Lap) - parody.mp3" -> cue "Mario Bros. Circuit (Final Lap)";
the longest matching cue name wins). Optionally the swap is aligned to the original
by chroma (harmony) cross-correlation, so it follows the game's position in the song.
"""
import glob
import json
import os
import re
import shutil
import subprocess

import numpy as np
import soundfile as sf
import soxr
from scipy.signal import correlate

from .folders import CUSTOM_MUSIC
from .refs import FRAC_TAPS, SR, cache_stem, file_key, load_cue

AUDIO_EXT = (".flac", ".wav", ".mp3", ".ogg", ".opus", ".m4a", ".aac", ".webm")
HOP = 2048          # chroma frame hop (~43 ms)
FINE_HOP = 256      # onset envelope hop for refining (~5 ms)
ALIGN_MIN = 0.3     # below this chroma match: play at the same timestamp as the original


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def ffmpeg_exe():
    """ffmpeg on PATH, else the one bundled with the imageio-ffmpeg package (pip; it has the
    rubberband filter render() needs), else plain "ffmpeg" (fails with OSError)."""
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:                                  # noqa: BLE001 - not installed / no binary
        return "ffmpeg"


def load_audio(path):
    """Any audio file -> (n, 2) float32 at SR. Uses ffmpeg for formats libsndfile can't read."""
    try:
        x, sr = sf.read(path, dtype="float32", always_2d=True)
    except Exception:
        raw = subprocess.run(
            [ffmpeg_exe(), "-v", "error", "-i", path, "-f", "f32le", "-ac", "2", "-ar", str(SR), "-"],
            capture_output=True, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return np.frombuffer(raw, dtype=np.float32).reshape(-1, 2).copy()
    if x.shape[1] == 1:
        x = np.repeat(x, 2, axis=1)
    x = x[:, :2]
    return soxr.resample(x, sr, SR).astype(np.float32) if sr != SR else x


def _frames(x, hop, n_fft):
    n = 1 + max(0, (len(x) - n_fft) // hop)
    idx = np.arange(n_fft)[None, :] + hop * np.arange(n)[:, None]
    return x[idx] * np.hanning(n_fft)


def chroma(x, hop=HOP, n_fft=8192):
    """(frames, 12) pitch-class energy, each frame normalized."""
    mag = np.abs(np.fft.rfft(_frames(x, hop, n_fft), axis=1)) ** 2
    f = np.fft.rfftfreq(n_fft, 1 / SR)
    keep = (f > 60) & (f < 4000)
    pc = np.round(12 * np.log2(f[keep] / 440.0)).astype(int) % 12
    C = np.zeros((len(mag), 12))
    for k in range(12):
        C[:, k] = mag[:, keep][:, pc == k].sum(axis=1)
    C = np.log1p(C / (C.mean() + 1e-12))
    C -= C.mean(axis=0)
    return C / (np.linalg.norm(C, axis=1, keepdims=True) + 1e-9)


def onset_env(x, hop=FINE_HOP, n_fft=1024):
    mag = np.log1p(np.abs(np.fft.rfft(_frames(x, hop, n_fft), axis=1)))
    flux = np.maximum(np.diff(mag, axis=0), 0).sum(axis=1)
    flux -= flux.mean()
    return flux / (np.linalg.norm(flux) + 1e-9)


def align(ref, swap):
    """Offset (samples) such that swap[t + offset] lines up with ref[t], plus a score 0..1."""
    Cr, Cs = chroma(ref), chroma(swap)
    # sum of per-pitch-class cross-correlations; lag L means swap frame i+L ~ ref frame i
    c = sum(correlate(Cs[:, k], Cr[:, k], mode="full", method="fft") for k in range(12))
    lags = np.arange(-len(Cr) + 1, len(Cs))
    overlap = np.minimum(len(Cs), len(Cr) + lags) - np.maximum(0, lags)
    ok = overlap >= min(len(Cr), len(Cs)) // 3              # ignore tiny overlaps
    score = np.where(ok, c / np.maximum(overlap, 1), -1)
    L = int(lags[np.argmax(score)])
    coarse = L * HOP
    # refine with onsets (rhythm) within +/- 2 chroma frames
    Er, Es = onset_env(ref), onset_env(swap)
    r = 2 * HOP // FINE_HOP
    base = coarse // FINE_HOP
    best, fine = -np.inf, base
    for k in range(base - r, base + r + 1):
        a, b = max(0, -k), min(len(Er), len(Es) - k)
        if b - a > 10:
            v = np.dot(Er[a:b], Es[a + k:b + k])
            if v > best:
                best, fine = v, k
    return fine * FINE_HOP, float(score.max())


def mono_of(cue):
    return cue._padded[FRAC_TAPS:FRAC_TAPS + cue.length].astype(np.float32).mean(axis=1) / 32768


class Swap:
    def __init__(self, cue, path, do_align=True, log=print, volume=1.0, sync=None):
        """sync: True = a parody that follows the original's position and loop, False = a
        different song that plays straight through (from the original's timestamp), None =
        decide from the alignment score. volume: this swap's own volume (x the global one)."""
        self.cue_name = cue.name
        self.cue = cue
        self.path = path
        self.volume = volume
        self.track, _ = load_cue(path, os.path.basename(path), load_audio)
        if not self.track.period:                     # no loop found: loop the whole file
            self.track.period = self.track.valid_end = self.track.length
        info = self._analysis(cue, do_align)
        self.level, self.offset, self.score = info["level"], info["offset"], info["score"]
        if cue.period:
            # the original repeats every period, so offsets a whole loop apart are equivalent:
            # use the one nearest zero (e.g. -62.65 s on a 62.67 s loop -> +0.02 s), otherwise
            # the swap would stay silent until the song reached that point
            self.offset -= cue.period * round(self.offset / cue.period)
        # do_align: follow the original's position (at the found offset, or - if the swap
        # doesn't really match - at the same timestamp). --no-align: start from the top.
        self.aligned = do_align
        self.follow = (self.score >= ALIGN_MIN) if sync is None else bool(sync)
        if do_align and (self.score < ALIGN_MIN or not self.follow):
            self.offset = 0
        self.start_ref = None                          # unaligned mode: ref pos where playback began
        if log:
            if not do_align:
                how = "starts from the top when detected"
            elif not self.follow:
                how = "different song - plays through from the original's timestamp"
            elif self.score >= ALIGN_MIN:
                how = f"parody, aligned at {self.offset / SR:+.2f}s (match {self.score:.2f})"
            else:
                how = (f"parody, but doesn't line up automatically (match {self.score:.2f}) - "
                       f"follows the original from the same timestamp")
            log(f"swap: {cue.name}  <-  {os.path.basename(path)}  [{how}]")

    def _analysis(self, cue, do_align):
        """Level match + alignment, cached per (swap file, original FLAC) pair."""
        stem = cache_stem(self.path, "|align|" + file_key(cue.path) + f"|{do_align}")
        try:
            with open(stem + ".json") as f:
                return json.load(f)
        except (OSError, ValueError):
            pass
        ref = mono_of(cue)
        sw = mono_of(self.track)
        info = {"level": float(np.sqrt(np.mean(ref ** 2)) / (np.sqrt(np.mean(sw ** 2)) + 1e-9)),
                "offset": 0, "score": 0.0}
        if do_align:
            off, score = align(ref, sw)
            info.update(offset=int(off), score=float(score))
        try:
            with open(stem + ".json", "w") as f:
                json.dump(info, f)
        except OSError:
            pass
        return info

    def position(self, ref_pos):
        """Swap position for a (unwrapped) reference position."""
        if self.aligned:
            return ref_pos + self.offset
        if self.start_ref is None:
            self.start_ref = ref_pos
        return ref_pos - self.start_ref

    def read(self, ref_pos, n, rate):
        """n samples of the swap for the original at (unwrapped) position ref_pos.

        Aligned swaps follow the ORIGINAL's loop: the position is wrapped into the stretch of
        the original FLAC the swap was lined up against, and the swap's own loop is never used.
        (A swap edited to match the FLAC can repeat on a different cycle past the FLAC's loop -
        e.g. Boo Cinema (Inside the Screen): 52.15 s vs the game's 50.29 s - and playing it
        straight through would put it ~1.9 s behind on every loop.)
        A swap that doesn't match the original's music (an entirely different song, score below
        ALIGN_MIN) plays straight through instead, looping on its own: wrapping it with the
        original's loop would cut the song off and jump back mid-song."""
        if not self.aligned or not self.follow:
            return self.track.read(self.position(ref_pos), n, rate)
        c = self.cue
        if not c.period:
            return self.track.read(ref_pos + self.offset, n, rate)
        p = c.wrap(ref_pos)
        m = int(np.ceil((c.valid_end - p) / rate))     # samples until the original loops back
        if m >= n:
            return self.track.read(p + self.offset, n, rate)
        return np.concatenate((self.track.read(p + self.offset, m, rate),
                               self.track.read(p + m * rate - c.period + self.offset, n - m, rate)))


def load_swaps(cues, folder=CUSTOM_MUSIC, do_align=True, log=print):
    swaps = {}
    names = sorted(cues, key=lambda c: -len(_norm(c.name)))     # longest name first
    for path in sorted(glob.glob(os.path.join(folder, "*"))):
        if not path.lower().endswith(AUDIO_EXT):
            continue
        fname = _norm(os.path.splitext(os.path.basename(path))[0])
        cue = next((c for c in names if _norm(c.name) in fname), None)
        if cue is None:
            log(f"swap: '{os.path.basename(path)}' doesn't contain any song name - skipped")
            continue
        if cue.name in swaps:
            log(f"swap: '{os.path.basename(path)}' - {cue.name} already has a swap, skipped")
            continue
        try:
            swaps[cue.name] = Swap(cue, path, do_align, log)
        except Exception as e:                         # noqa: BLE001 - keep going with the rest
            log(f"swap: couldn't load '{os.path.basename(path)}': {e}")
    return swaps
