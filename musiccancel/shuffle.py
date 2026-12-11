"""Shuffle player: random songs from a folder, for music that has no custom song of its own
(Custom Free Roam Music, and optionally tracks without custom music).

Songs are decoded on a background thread (ffmpeg for mp3 etc. takes ~1 s), one ahead, so the audio
thread only ever copies samples. Each song is levelled to the same loudness (RMS) so a quiet and a
loud file sit at the same place under the engine's level matching. Plays in shuffled order without
repeats until every song has played once.
"""
import glob
import os
import random
import threading

import numpy as np

from .swap import AUDIO_EXT, load_audio

TARGET_RMS = 0.1          # every song is scaled to this RMS before the engine's level matching
FADE = 0.5                # s crossfade between two songs


def list_songs(folder):
    """Audio files in folder and its subfolders, sorted."""
    if not folder or not os.path.isdir(folder):
        return []
    return sorted(p for p in glob.glob(os.path.join(folder, "**", "*"), recursive=True)
                  if p.lower().endswith(AUDIO_EXT) and os.path.isfile(p))


class ShufflePlayer:
    def __init__(self, folder, sr=48000, log=print):
        self.folder = folder
        self.sr = sr
        self.log = log
        self.files = list_songs(folder)
        self._order = []
        self.cur = None           # (path, samples)
        self.pos = 0
        self._next = None         # decoded next song, ready to switch to
        self._fade = None         # (samples of the outgoing song, position) during a crossfade
        self._lock = threading.Lock()
        self._loading = False
        self._skip = False
        if self.files:
            self._prepare()

    @property
    def current_name(self):
        cur = self.cur
        return os.path.splitext(os.path.basename(cur[0]))[0] if cur else None

    @property
    def position(self):
        """(seconds into the current song, its length in seconds) or None."""
        cur = self.cur
        return (self.pos / self.sr, len(cur[1]) / self.sr) if cur else None

    def _pick(self):
        if not self._order:
            self._order = self.files[:]
            random.shuffle(self._order)
            if self.cur and len(self._order) > 1 and self._order[-1] == self.cur[0]:
                self._order[0], self._order[-1] = self._order[-1], self._order[0]
        return self._order.pop()

    def _prepare(self):
        """Decode the next song in the background."""
        with self._lock:
            if self._loading or self._next is not None:
                return
            self._loading = True

        def work():
            for _ in range(5):                     # a few tries: skip files that won't decode
                path = self._pick()
                try:
                    x = load_audio(path)
                    rms = float(np.sqrt(np.mean(x ** 2))) if len(x) else 0.0
                    if rms > 1e-5 and len(x) > self.sr:
                        x = (x * (TARGET_RMS / rms)).astype(np.float32)
                        with self._lock:
                            self._next = (path, x)
                        break
                except Exception as e:             # noqa: BLE001 - a bad file shouldn't stop playback
                    if self.log:
                        self.log(f"shuffle: couldn't play '{os.path.basename(path)}': {e}")
            with self._lock:
                self._loading = False

        threading.Thread(target=work, daemon=True).start()

    def skip(self):
        """Move on to the next song (with a crossfade) as soon as it's decoded."""
        self._skip = True

    def read(self, n):
        """n samples (n, 2), levelled to TARGET_RMS. Silence until the first song is decoded."""
        out = np.zeros((n, 2), np.float32)
        if not self.files:
            return out
        if self.cur is None or self._skip or self.pos + n >= len(self.cur[1]):
            with self._lock:
                nxt, self._next = self._next, None
            if nxt is not None:
                if self.cur is not None and self.pos < len(self.cur[1]):
                    self._fade = (self.cur[1], self.pos)        # crossfade out of the old song
                self.cur, self.pos, self._skip = nxt, 0, False
                self._prepare()
            elif self.cur is None or self.pos >= len(self.cur[1]):
                self._prepare()
                return out
        x = self.cur[1]
        m = min(n, len(x) - self.pos)
        seg = x[self.pos:self.pos + m].copy()
        if self._fade is not None:
            old, p = self._fade
            fl = FADE * self.sr
            ramp = np.clip((self.pos + np.arange(m)) / fl, 0.0, 1.0)[:, None].astype(np.float32)
            seg *= ramp
            k = min(m, len(old) - p)
            if k > 0:
                seg[:k] += old[p:p + k] * (1.0 - ramp[:k])
            p += max(k, 0)
            self._fade = (old, p) if self.pos + m < fl and p < len(old) else None
        out[:m] = seg
        self.pos += m
        return out
