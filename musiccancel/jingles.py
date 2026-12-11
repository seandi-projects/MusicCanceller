"""Jingle triggers: fixed game sounds that announce what the music is about to do.

Jingles are never cancelled; they only tell the engine what's coming.

Final lap jingles: the course's final-lap song starts from its beginning a fixed delay after
the jingle starts. Detecting the jingle from its first DETECT_LEN seconds leaves time to line
the song up, so cancelling can begin ~0.3 s into the song instead of after a full search.

game-jingles/Final Lap Jingle.wav              - the normal one (all courses without their own)
game-jingles/<Course> (Final Lap Jingle).*     - a course's own final lap jingle (e.g. Rainbow Road)
game-jingles/New Lap Jingle.wav                - lap change: courses with per-lap songs switch song
game-jingles/<Course> (New Lap Jingle).*       - a course's own new lap jingle, if it has one
game-jingles/Countdown 3-2-1-Go.wav            - race start: "3","2","1" beeps (identical) + "GO"

Delays (jingle -> song position 0) are learned per jingle and course: the first time a song
lined up by a jingle is confirmed, the measured delay is saved in data/jingle_delays.json and
used from then on. Defaults measured on 4 Mario Bros. Circuit races: final lap 3.917 s after
the jingle starts (+-5 ms), course song 0.743 s after "GO" (+-22 ms).
"""
import glob
import json
import os
import re
from dataclasses import dataclass

import numpy as np
import soundfile as sf
import soxr
from scipy import fft
from scipy.signal import lfilter

from .folders import GAME_JINGLES
from .refs import SR

JINGLE_DIR = GAME_JINGLES
GENERIC_FILE = "Final Lap Jingle.wav"
NEW_LAP_FILE = "New Lap Jingle.wav"
COUNTDOWN_FILE = "Countdown 3-2-1-Go.wav"
DELAYS_FILE = os.path.join("data", "jingle_delays.json")
KNOWN_DELAYS = {GENERIC_FILE: 3.917,     # measured: 3.912-3.922 s on 4 races
                COUNTDOWN_FILE: 0.743}   # from "GO": 0.715-0.759 s on 4 races
DETECT_LEN = 1.3           # s of the jingle's start used to detect it
THRESHOLDS = {"final_lap": 0.20,         # real 0.26+, anything else <= 0.13
              "new_lap": 0.18}           # real 0.25+, anything else <= 0.08
FS = 8000                  # detection rate
SEARCH = 0.6               # s of extra input searched each run (> matcher hop)
UNKNOWN_SEARCH = 2.5       # s: +- search around the jingle's end while its delay is unknown


@dataclass
class JingleEvent:
    kind: str
    t: int          # input sample index where the jingle started
    score: float
    course: str     # course this jingle belongs to, or None for the normal one
    key: str        # jingle file name (delay bookkeeping)


def _prep(x):
    y = lfilter([1.0, -0.9], [1.0], x)          # pre-emphasis, as in the song matcher
    return y - y.mean()


class JingleDetector:
    def __init__(self, path, course=None, kind="final_lap"):
        self.kind, self.course = kind, course
        self.threshold = THRESHOLDS[kind]
        self.key = os.path.basename(path)
        audio, sr = sf.read(path, dtype="float32", always_2d=True)
        mono = audio.mean(axis=1)
        onset = int(np.argmax(np.abs(mono) > 10 ** (-50 / 20)))   # skip leading silence
        mono = mono[onset:]
        self.length = len(mono) / sr                               # s, from the first sound
        self.tmpl = _prep(soxr.resample(mono[: int(DETECT_LEN * sr)], sr, FS).astype(np.float64))
        self.tnorm = np.sqrt(np.dot(self.tmpl, self.tmpl))
        self.need = int((DETECT_LEN + SEARCH) * SR)   # input samples looked at per run

    def detect(self, mono, t_end):
        """mono: recent input at SR ending at sample t_end. Returns JingleEvent or None."""
        x = _prep(soxr.resample(mono[-self.need:].astype(np.float64), SR, FS))
        n = len(self.tmpl)
        if len(x) < n:
            return None
        nfft = fft.next_fast_len(len(x) + n)
        c = fft.irfft(fft.rfft(x, nfft) * np.conj(fft.rfft(self.tmpl, nfft)), nfft)[: len(x) - n + 1]
        cs = np.concatenate(([0.0], np.cumsum(x * x)))
        s = c / (np.sqrt(np.maximum(cs[n:] - cs[:-n], 0)) * self.tnorm + 1e-12)
        i = int(np.argmax(s))
        if s[i] < self.threshold:
            return None
        t_start = t_end - self.need + int(round(i * SR / FS))
        return JingleEvent(self.kind, t_start, float(s[i]), self.course, self.key)


class CountdownDetector:
    """Race start. "3", "2", "1" are the same beep, so one template can't tell them apart;
    instead find "GO" and accept it only if beeps came 1, 2 and 3 s before it. The event
    time is the start of "GO"."""
    kind, course = "countdown", None

    def __init__(self, path):
        self.key = os.path.basename(path)
        audio, sr = sf.read(path, dtype="float32", always_2d=True)
        mono = audio.mean(axis=1)
        onset = int(np.argmax(np.abs(mono) > 10 ** (-50 / 20)))
        # the file starts on the "3" beep; beeps are 1 s apart, each ~0.4 s long
        beep = mono[onset + int(0.03 * sr): onset + int(0.43 * sr)]
        go = mono[onset + int(3.03 * sr): onset + int(3.43 * sr)]
        self.beep = _prep(soxr.resample(beep, sr, FS).astype(np.float64))
        self.go = _prep(soxr.resample(go, sr, FS).astype(np.float64))
        self.need = int(4.2 * SR)          # 3 beeps + GO + a hop of slack
        self.length = 3.4

    @staticmethod
    def _scores(x, t):
        n = len(t)
        nfft = fft.next_fast_len(len(x) + n)
        c = fft.irfft(fft.rfft(x, nfft) * np.conj(fft.rfft(t, nfft)), nfft)[: len(x) - n + 1]
        cs = np.concatenate(([0.0], np.cumsum(x * x)))
        return c / (np.sqrt(np.maximum(cs[n:] - cs[:-n], 0)) * np.sqrt(np.dot(t, t)) + 1e-12)

    def detect(self, mono, t_end):
        if len(mono) < self.need:
            return None
        x = _prep(soxr.resample(mono[-self.need:].astype(np.float64), SR, FS))
        s_go = self._scores(x, self.go)
        lo = int(3.0 * FS)                          # GO must have 3 s of room before it
        if len(s_go) <= lo:
            return None
        s_b = self._scores(x, self.beep)
        # a GO candidate must sound more like "GO" than like a beep (the "1" beep resembles GO)
        cand = np.where(s_go[lo:] > s_b[lo:len(s_go)], s_go[lo:], 0.0)
        g = lo + int(np.argmax(cand))
        if cand[g - lo] < 0.30:                     # GO scored 0.46-0.55 in races
            return None
        tol = int(0.03 * FS)
        beeps = [s_b[max(0, g - k * FS - tol): g - k * FS + tol + 1].max() for k in (1, 2, 3)]
        if min(beeps) < 0.40:                       # all 3 beeps (scored 0.73-0.94 in races)
            return None
        t_go = t_end - self.need + int(round(g * SR / FS))
        return JingleEvent(self.kind, t_go, float(s_go[g]), None, self.key)


def load_jingles(folder=JINGLE_DIR):
    out = []
    for path in sorted(glob.glob(os.path.join(folder, "*"))):
        base = os.path.basename(path)
        name = os.path.splitext(base)[0]
        if base == GENERIC_FILE:
            out.append(JingleDetector(path, kind="final_lap"))
        elif base == NEW_LAP_FILE:
            out.append(JingleDetector(path, kind="new_lap"))
        elif base == COUNTDOWN_FILE:
            out.append(CountdownDetector(path))
        else:
            m = re.match(r"^(.*?)\s*\((Final|New) Lap Jingle\)$", name, re.IGNORECASE)
            if m:
                kind = "final_lap" if m.group(2).lower() == "final" else "new_lap"
                out.append(JingleDetector(path, course=m.group(1), kind=kind))
    return out


class JingleDelays:
    """jingle file -> learned delay (s) from jingle start to its song's position 0."""

    def __init__(self, path=DELAYS_FILE):
        self.path = path
        self.data = {}
        try:
            with open(path) as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            pass

    @staticmethod
    def _key(jingle, course):
        return f"{jingle} | {course}"

    def get(self, jingle, course):
        """Delay in seconds for this jingle on this course (learned, else the jingle's
        measured default), or None if unknown."""
        k = self._key(jingle, course)
        if k in self.data:
            return self.data[k]["delay"]
        if jingle in self.data:                  # learned before delays were kept per course
            return self.data[jingle]["delay"]
        return KNOWN_DELAYS.get(jingle)

    def items(self):
        """[(jingle, course, delay s, measurements)] of everything learned (Tools -> Jingle timings)."""
        out = []
        for k, d in sorted(self.data.items()):
            jingle, _, course = k.partition(" | ")
            out.append((jingle, course, float(d["delay"]), int(d.get("n", 0))))
        return out

    def forget(self, jingle, course):
        """Drop a learned delay (the jingle's measured default, or a wider search, is used again)."""
        self.data.pop(self._key(jingle, course) if course else jingle, None)
        self._save()

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, "w") as f:
                json.dump(self.data, f, indent=1)
        except OSError:
            pass

    def learn(self, jingle, course, delay):
        """Fold in one measurement (running mean); returns the updated delay."""
        key = self._key(jingle, course)
        base = KNOWN_DELAYS.get(jingle)
        d = self.data.get(key, {"delay": base if base is not None else delay,
                                "n": 4 if base is not None else 0})
        d["delay"] = (d["delay"] * d["n"] + delay) / (d["n"] + 1)
        d["n"] += 1
        self.data[key] = d
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, "w") as f:
                json.dump(self.data, f, indent=1)
        except OSError:
            pass
        return d["delay"]
