"""Find and follow which cue is playing, and where.

Matcher (runs off the audio thread) looks at the recent input and produces
timestamped measurements: "sample t of the input corresponds to position pos of
cue X, with match score s". Tracker (one per cue, owned by the audio thread)
turns those into a continuous position estimate and a gate.

Times are absolute input sample indices; positions are unwrapped reference
samples (Cue.read / Cue.wrap_diff handle the loop).
"""
from dataclasses import dataclass

import time

import numpy as np
import soxr
from scipy import fft
from scipy.signal import lfilter

from .refs import RATE_EXACT, SR, SR_LOW

DRIFT = 20.5e-6          # prior: reference advances (1 + DRIFT) samples per input sample
COARSE_WIN = 1.0         # s of input used for a full search
COARSE_OK = 0.30         # coarse score (pre-emphasized) needed to (re)lock ...
COARSE_MARGIN = 1.5      # ... and it must beat the best cue of any other course by this factor
FP_MARGIN = 1.0          # on hops with a first pass, a new lock must ALSO be ahead of every other
                         # course in the first pass (which sees every song; the exact search only a
                         # few, so its 1.5x rival may be missing). 8 race recordings, 1233 moments:
                         # locks on songs NOT playing - random 40 songs (like "in turns") 4.1 %,
                         # first-pass top 5 0.9 %, top 5 + this rule 0 of 763 (all 314 songs: 0.4 %)
PRE_EMPH = 0.9           # coarse search compares pre-emphasized audio: bass-heavy rumble
                         # otherwise matches every bassy song
FINE_WIN = 1.0           # s of input used to verify a lock
FINE_OPEN, FINE_CLOSE = 0.30, 0.20
CONSISTENT_ERR = 0.0003   # s: a measurement this close to the prediction counts even when weak:
CONSISTENT_OPEN = 0.18    # ... reopens the gate from this score
FORGIVE_AFTER = 3.0      # s: ... only once the gate has been open this long (a fresh lock may be wrong)
FINE_DROP = 0.08         # while cancelling, ONE check between this and FINE_CLOSE is forgiven
                         # (loud sound effects; Ghost Valley dipped to 0.11-0.19 1-3x per race ->
                         # ~0.5-0.8 s of music each); a 2nd low check in a row, or a score below
                         # this (music really stopped: 0.01-0.06), closes the gate
SEARCH_LOCKED = 0.005    # s: fine search range while the gate is open
SEARCH_LOST = 0.060      # s: ... while closed (the lag once jumped ~29 ms after Starman)
SLIP_WIN = 0.35          # s: while cancelling, also check just the most recent part ...
SLIP_SEARCH = 0.060      # ... over a wider range: lost input audio shifts the song by 10+ ms,
SLIP_MARGIN = 1.3        # and a shifted match must beat the predicted spot by this factor
SEARCH_ARMED = 0.015    # s: fine search for a song lined up by a jingle (timing known to ~5 ms)
ARMED_MIN = 0.20         # s of an armed song that must have played before verifying it
ARMED_TIMEOUT = 3.0      # s after the expected start: give up on the jingle's prediction
PLAYED_MAX = 0.25        # s: arms at least this precise verify only the part played so far
GROUP_MARGIN = 1.5       # songs armed together (race start): the best must beat the rest by this
UNLOCK_AFTER = 30.0      # s without a good match -> forget the cue
FIT_SPAN = 6.0           # s of good measurements used to fit position + rate
FIT_MIN_SPAN = 0.5       # s: shortest stretch a speed is fitted from
BREAK_ERR = 0.00008      # s: measurements are good to ~0.02 ms; this many in a row off the fit ...
BREAK_N = 3              # ... in the same direction means the game changed the music's speed
                         # (DK Pass switches between +0.002 %, +0.05 % and +0.21 % mid-race)
MAX_SPEED = 0.01         # the game can play a song this much off-speed (DK Spaceport ~0.2 %; also
                         # slow: Whistlestop ~0.075 % after the start, so no tighter floor)
WATCH_SEARCH = 0.5       # s: the next song's start is looked for in the last ~1 s
WATCH_MIN = 0.35         # next song's start must score this ...
WATCH_MARGIN = 1.3       # ... and beat the current song's own score by this factor


@dataclass
class Measurement:
    cue: str
    t: int          # input sample index (middle of the measured window)
    pos: float      # matching (unwrapped-compatible) reference position
    score: float
    relock: bool    # from a full search (position may be anywhere)


def centered(name, t_start, n, pos_start, score, rate, relock=False):
    """Measurement for a window of n input samples starting at t_start whose start aligned to
    pos_start (song read at `rate`), reported at the window's MIDDLE: if the true speed differs
    a little from `rate`, the alignment still holds at the middle but not at the start."""
    return Measurement(name, t_start + n // 2, pos_start + (n // 2) * rate, score, relock)


def preemph(x):
    return lfilter([1.0, -PRE_EMPH], [1.0], x)


def _norm_peak(c, i):
    """Parabolic sub-sample refinement around index i."""
    if 0 < i < len(c) - 1:
        y0, y1, y2 = c[i - 1], c[i], c[i + 1]
        den = y0 - 2 * y1 + y2
        if den < 0:
            return i + 0.5 * (y0 - y2) / den
    return float(i)


def coarse_len(n):
    """FFT size >= n from a small set (2^k or 3 * 2^k): cues of similar length share a size, so
    the window's FFT is computed once per size and hop instead of once per cue."""
    k = 1 << int(n - 1).bit_length()
    return 3 * k // 4 if 3 * k // 4 >= n else k


class CoarseWindow:
    """The last COARSE_WIN s of input, prepared once per hop for every CoarseIndex.search."""

    def __init__(self, win_low):
        x = win_low - win_low.mean()
        self.dot = float(np.dot(x, x))
        self.x = x.astype(np.float32)
        self._spec = {}

    def spectrum(self, nfft):
        s = self._spec.get(nfft)
        if s is None:
            s = self._spec[nfft] = np.conj(fft.rfft(self.x, nfft))
        return s


class CoarseIndex:
    """Precomputed FFT of a cue at SR_LOW for fast normalized cross-correlation.
    float32 / complex64: half the memory and ~2x faster; plenty for a score of ~0.3."""

    def __init__(self, cue):
        self.cue = cue
        self.w = int(COARSE_WIN * SR_LOW)
        x = preemph(cue.low.astype(np.float64))
        self.nfft = coarse_len(len(x) + self.w)
        self.X = fft.rfft(x.astype(np.float32), self.nfft)
        cs = np.concatenate(([0.0], np.cumsum(x * x)))
        self.energy = cs[self.w:] - cs[:-self.w]          # per start offset

    def search(self, win):
        """Best (score, position in SR samples) of the CoarseWindow (len w) anywhere in the cue."""
        c = fft.irfft(self.X * win.spectrum(self.nfft), self.nfft)[: len(self.energy)]
        score = c / np.sqrt(self.energy * win.dot + 1e-12)
        i = int(np.argmax(score))
        return float(score[i]), i * (SR // SR_LOW)


def fine_align(cue, rec_mono, pos_guess, search, rate=1.0):
    """Refine where rec_mono (at SR) starts in the cue, within +/- search input samples,
    with the song playing at `rate` reference samples per input sample.

    Returns (pos, score) with pos the sub-sample start position.
    """
    n = len(rec_mono)
    m = n + 2 * search
    start = pos_guess - search * rate
    if abs(rate - 1.0) > RATE_EXACT:
        # read at the normal rate, then stretch linearly: accurate enough for alignment and
        # far cheaper than per-sample sinc over a whole second
        raw = cue.read(start, int(np.ceil(m * rate)) + 2).mean(axis=1).astype(np.float64)
        ref = np.interp(np.arange(m) * rate, np.arange(len(raw)), raw)
    else:
        ref = cue.read(start, m).mean(axis=1).astype(np.float64)
    x = rec_mono - rec_mono.mean()
    nfft = fft.next_fast_len(len(ref) + n)
    c = fft.irfft(fft.rfft(ref, nfft) * np.conj(fft.rfft(x, nfft)), nfft)[: 2 * search + 1]
    cs = np.concatenate(([0.0], np.cumsum(ref * ref)))
    energy = cs[n: n + 2 * search + 1] - cs[: 2 * search + 1]
    score = c / np.sqrt(energy * np.dot(x, x) + 1e-12)
    i = int(np.argmax(score))
    return pos_guess + (_norm_peak(score, i) - search) * rate, float(score[i])


class Tracker:
    """Position + gate for one cue. Only the audio thread calls apply()/predict()."""

    def __init__(self, cue):
        self.cue = cue
        self.locked = False
        self.gate = False
        self.hist = []           # (t, unwrapped pos) of good measurements
        self.t0 = 0
        self.pos0 = 0.0
        self.rate = 1.0 + DRIFT
        self.last_good = -np.inf
        self.score = 0.0
        self.last_err = 0.0      # previous measurement's error vs prediction (samples)
        self.low_run = 0         # consecutive low verification scores while the gate is open
        self.gate_since = 0      # input sample where the gate last opened
        self.stable_since = 0    # input sample where the current position was established
                                 # (lock / relock / jump / confirm) - a gate cut-out doesn't reset it,
                                 # else every reopen restarted the 3 s and dips cascaded (GV live)
        self.off_run = 0         # consecutive measurements off the fit in the same direction
        self.off_sign = 0.0
        self.armed = False       # lined up by a jingle, waiting for confirmation
        self.arm_search = SEARCH_ARMED   # s, how sure we are about the armed start time
        self.arm_info = None     # (jingle key, jingle start sample, course) to learn its delay
        self.arm_group = None    # id shared by songs armed together (only one of them is real)

    def arm(self, t_start, pos=0.0, rate=None, search=SEARCH_ARMED, group=None):
        """Expect this cue to start at input sample t_start (+- search s) from position pos
        (e.g. after the final-lap jingle). The gate stays shut until a verification confirms it."""
        self.locked, self.gate, self.armed, self.hist = True, False, True, []
        self.stable_since = int(t_start)
        self.off_run = 0
        self.arm_search = search
        self.arm_group = group
        self.t0, self.pos0 = int(t_start), float(pos)
        self.rate = rate if rate is not None else 1.0 + DRIFT
        self.last_good, self.score = int(t_start), 0.0

    def predict(self, t):
        return self.pos0 + (t - self.t0) * self.rate

    def apply(self, m):
        """Fold a measurement in. Returns a short event string when something changes."""
        event = None
        good = m.score >= (FINE_CLOSE if self.gate else FINE_OPEN)
        if (not good and not self.gate and not m.relock and self.locked
                and not self.armed and len(self.hist) >= 3 and m.t - self.stable_since > FORGIVE_AFTER * SR):
            # weak but IN THE RIGHT PLACE: a noise peak would land anywhere in the +-5 ms search,
            # so a measurement within CONSISTENT_ERR of the prediction means the song is there.
            # Quiet music under loud driving sound (Ghost Valley lap 1: 5-20 % of the audio)
            # scores only ~0.18-0.36, and the 0.20 / 0.30 gate cut out every ~4 s for ~1.3 s.
            err = abs(self.cue.wrap_diff(m.pos, self.predict(m.t)))
            if err < CONSISTENT_ERR * SR and m.score >= CONSISTENT_OPEN:
                good = True                  # reopen quickly (keeping it open on weak scores
                                             # instead cost Whistlestop 2.6 dB, so only reopen)
        if m.relock and m.score >= FINE_OPEN:
            if not self.locked or abs(self.cue.wrap_diff(m.pos, self.predict(m.t))) > 0.002 * SR:
                # new position: track it, but keep the gate shut until the next
                # verification confirms it (filters one-off false matches)
                event = "lock" if not self.locked else "relock"
                self.stable_since = m.t
                self.locked, self.hist, self.gate, self.armed = True, [], False, False
                self.t0, self.pos0, self.rate = m.t, m.pos, 1.0 + DRIFT
                self.off_run = 0
                self.hist.append((m.t, m.pos))
                self.last_good, self.score = m.t, m.score
                return event
        if not self.locked:
            return event
        if (not good and self.gate and not m.relock and m.score >= FINE_DROP and self.low_run == 0
                and m.t - self.stable_since > FORGIVE_AFTER * SR):
            self.low_run = 1                 # one borderline check: keep cancelling, see the next
            return event
        self.low_run = 0 if good else self.low_run + 1
        self.score = m.score
        if good:
            if self.armed:
                self.armed = False
                event = "confirmed"
                self.stable_since = m.t
            err = self.cue.wrap_diff(m.pos, self.predict(m.t))
            # a jump is sudden (e.g. ~29 ms after a Starman); a song playing a bit fast or slow
            # drifts gradually (~0.5 ms per check at 0.2 %) - keep that data to learn the speed
            if abs(err) > 0.002 * SR and abs(err - self.last_err) > 0.0015 * SR:
                self.hist = []
                self.off_run = 0
                event = event or f"jump {err / SR * 1000:+.1f}ms"
                self.stable_since = m.t
            elif abs(err) > BREAK_ERR * SR:
                sign = np.sign(err)
                self.off_run = self.off_run + 1 if sign == self.off_sign else 1
                self.off_sign = sign
            else:
                self.off_run = 0
            self.last_err = err
            self.hist.append((m.t, self.predict(m.t) + err))
            if self.off_run >= BREAK_N:
                # the game changed the music's speed: the older measurements describe the old
                # speed, so fit only the ones since the change (a 6 s fit would lag for seconds)
                self.hist = self.hist[-BREAK_N:]
                self.off_run = 0
            self._fit()
            self.last_good = m.t
            if not self.gate:
                event = event or "gate open"
                self.gate_since = m.t
            self.gate = True
        else:
            if self.gate:
                event = event or "gate closed"
            self.gate = False
            if self.armed and m.t - self.t0 > (ARMED_TIMEOUT + self.arm_search) * SR:
                self.armed = False
                if self.arm_group is not None:     # one of many guesses: just drop it
                    self.locked, self.hist, self.arm_group = False, [], None
                    return None
                event = event or "not confirmed"   # fall back to the normal search
            if m.t - self.last_good > UNLOCK_AFTER * SR:
                self.locked, self.hist = False, []
                event = "unlock"
        return event

    def _fit(self):
        t_last = self.hist[-1][0]
        self.hist = [h for h in self.hist if t_last - h[0] <= FIT_SPAN * SR]
        t = np.array([h[0] for h in self.hist], dtype=np.float64)
        p = np.array([h[1] for h in self.hist])
        self.t0 = int(t[-1])
        span = t[-1] - t[0]
        if len(t) >= 3 and span >= FIT_MIN_SPAN * SR:
            rate, off = np.polyfit(t - self.t0, p, 1)
            if abs(rate - 1) < MAX_SPEED:
                # with 3+ s of data, trust the fit. With less, only if the speed difference
                # clearly exceeds the measurement noise (a lossy capture can fake small ones)
                noise = np.std(p - (rate * (t - self.t0) + off)) + 0.02e-3 * SR
                drift = abs(rate - self.rate) * span
                if span >= 3 * SR or drift > 6 * noise:
                    self.rate, self.pos0 = rate, off
                    return
        self.pos0 = float(np.mean(p + (self.t0 - t) * self.rate))


class Matcher:
    """Produces measurements from a snapshot of recent input. No shared state is mutated."""

    def __init__(self, cues, jingles=(), first=None):
        self.cues = cues
        self.jingles = list(jingles)
        self.first = first                     # firstpass.FirstPass (None = in turns only)
        self.first_ms = 0.0                    # time of the last first pass
        self.candidates = []                   # its picks
        self.index = {c.name: CoarseIndex(c) for c in cues}
        self.n_fine = int(FINE_WIN * SR)
        self.n_coarse = int(COARSE_WIN * SR)

    def _slip_check(self, cue, mono, t_end, pos, rate):
        """A cue being cancelled: has the song jumped (lost input audio) in the last moments?
        The full 1 s check only notices once most of its window is past the jump, so look at
        the most recent SLIP_WIN s. Returns a Measurement at the new spot, or None."""
        n = int(SLIP_WIN * SR)
        x = mono[-n:].astype(np.float64)
        p_at = pos + (self.n_fine - n) * rate          # predicted position at the window start
        _, s_near = fine_align(cue, x, p_at, int(SEARCH_LOCKED * SR), rate)
        p, s = fine_align(cue, x, p_at, int(SLIP_SEARCH * SR), rate)
        if s >= FINE_OPEN and s >= SLIP_MARGIN * max(s_near, 0.0) and abs(p - p_at) > 0.002 * SR:
            return centered(cue.name, t_end - n, n, p, s, rate)
        return None

    def step(self, mono, t_end, predictions, search, watch=None, first=None):
        """mono: last >= COARSE_WIN s of input (SR), ending at sample t_end.

        predictions: {cue name: (locked, gate_open, armed, arm_search s, arm_group, rate,
                                 predicted pos at t_end - n_fine)}.
        watch: {current cue name: name of the song that follows it} - each hop, check
        whether that song has just started (lap songs switch on a bar line, not at a
        fixed time after the lap jingle).
        search: names of cues to run the (more expensive) coarse search for,
        unless they are already locked with the gate open.
        first: (k, excluded names) - also run the coarse search on the first pass's k best songs
        (excluding those, and songs already being followed or armed).
        """
        out = []
        fp = self.first
        fp_scores = None
        if first is not None and fp is not None:
            k, excluded = first
            t0 = time.perf_counter()
            scores = fp.query(mono, SR)
            fp_scores = scores
            if scores is not None:
                allowed = {n for n, p in predictions.items()
                           if not p[2] and not (p[0] and p[1]) and n not in excluded}
                self.candidates = fp.top(scores, k, allowed)
                search = set(search) | set(self.candidates)
            self.first_ms = (time.perf_counter() - t0) * 1000
        t_fine = t_end - self.n_fine
        rec_fine = mono[-self.n_fine:].astype(np.float64)
        for j in self.jingles:
            ev = j.detect(mono, t_end)
            if ev is not None:
                out.append(ev)
        coarse, grouped, own = [], {}, {}
        win = None                                       # CoarseWindow, made on first use
        for cue in self.cues:
            locked, gate, armed, arm_search, arm_group, rate, pos = predictions[cue.name]
            if armed:
                played = int(pos + self.n_fine)            # predicted song position at t_end
                rng = int(arm_search * SR)
                n_before = len(out)
                if arm_search <= PLAYED_MAX:
                    # start time known to a few ms: verify just the part played so far
                    if played >= ARMED_MIN * SR:
                        n = min(played, self.n_fine)
                        p, s = fine_align(cue, mono[-n:].astype(np.float64),
                                          pos + (self.n_fine - n) * rate, rng, rate)
                        out.append(centered(cue.name, t_end - n, n, p, s, rate))
                elif played + rng >= ARMED_MIN * SR:
                    # start time only roughly known: search the window around it
                    p, s = fine_align(cue, rec_fine, pos, rng, rate)
                    out.append(centered(cue.name, t_fine, self.n_fine, p, s, rate))
                if arm_group is not None and len(out) > n_before:
                    grouped.setdefault(arm_group, []).append(out[-1])
                continue
            if locked and gate:
                m = self._slip_check(cue, mono, t_end, pos, rate)
                if m is not None:
                    out.append(m)
                    own[cue.name] = m.score
                    continue
            if locked:
                rng = int((SEARCH_LOCKED if gate else SEARCH_LOST) * SR)
                p, s = fine_align(cue, rec_fine, pos, rng, rate)
                out.append(centered(cue.name, t_fine, self.n_fine, p, s, rate))
                own[cue.name] = s
                if gate:
                    continue
            if cue.name in search:
                idx = self.index[cue.name]
                if win is None:
                    low = preemph(soxr.resample(mono[-self.n_coarse:], SR, SR_LOW).astype(np.float64))
                    win = CoarseWindow(low[: idx.w])
                s, p = idx.search(win)
                coarse.append((s, p, cue))
        by_name = {c.name: c for c in self.cues}
        for cur, nxt in (watch or {}).items():
            c = by_name.get(nxt)
            if c is None or predictions[nxt][0]:
                continue                                 # unknown, or already locked/armed
            rate = predictions[cur][5]
            rng = int(WATCH_SEARCH * SR)
            # song position of the window start if it began inside the window: -1 s .. 0
            p, s = fine_align(c, rec_fine, -rng * rate, rng, rate)
            if s >= WATCH_MIN and s >= WATCH_MARGIN * own.get(cur, 0.0):
                out.append(centered(nxt, t_fine, self.n_fine, p, s, rate, relock=True))
        for ms in grouped.values():
            # songs armed together: only a clear winner counts as a match this time
            ms.sort(key=lambda m: m.score, reverse=True)
            second = ms[1].score if len(ms) > 1 else 0.0
            if ms[0].score < GROUP_MARGIN * max(second, 0.0):
                ms[0].score = 0.0
            for m in ms[1:]:
                m.score = 0.0
        fp_ok = fp.leaders(fp_scores, FP_MARGIN) if fp_scores is not None else None
        for s, p, cue in coarse:
            rival = max((s2 for s2, _, c2 in coarse if c2.group != cue.group), default=0.0)
            if fp_ok is not None and cue.group not in fp_ok:
                continue                     # another course leads the first pass: ambiguous moment
            if s >= COARSE_OK and s >= COARSE_MARGIN * rival:
                # coarse p is where the window starts; refine on the last FINE_WIN s
                guess = p + (self.n_coarse - self.n_fine)
                p, s = fine_align(cue, rec_fine, guess, int(0.004 * SR))
                out.append(centered(cue.name, t_fine, self.n_fine, p, s, 1.0, relock=True))
        return out
