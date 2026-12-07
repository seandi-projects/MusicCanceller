"""Streaming engine: input block in, music-free block out.

The same code runs offline (matcher called inline) and live (matcher in its own
thread via MatcherThread). Per block:
  1. store input for the matcher
  2. apply any finished matcher measurements to the trackers
  3. for each locked cue, read the aligned reference (advanced by PRE), fade by gate
  4. subtract gain-tracked, FIR-shaped reference
"""
import math
import os
import queue
import re
import threading
import time

import numpy as np
from scipy.signal import lfilter

from .canceller import PRE, TAPS, GainTrackingCanceller
from .jingles import DETECT_LEN, SEARCH, UNKNOWN_SEARCH, JingleDelays, JingleEvent, load_jingles
from .matcher import COARSE_WIN, SEARCH_ARMED, Matcher, Tracker
from .refs import FREE_ROAM, SR
from .suppressor import Suppressor
from .tuning import TUNE_DIR, Tuner

HOP = 0.25          # s between matcher runs
ACTIVE = 20.0       # s: a course counts as "playing" this long after its last good match
OTHERS_PER_HOP = 4  # while a course plays, other cues are searched round-robin, N per hop
IDLE_PER_HOP = 24   # while nothing plays, at most this many cues per hop (round-robin)
# Free-roam songs (FlacFiles/FreeRoam, 200+) have their own, slower round-robin so they don't
# slow down finding track / intro music:
FREE_CYCLE = 4.0        # s: every free-roam song searched once per this (nothing or free roam playing)
FREE_PER_HOP_RACE = 2   # ... while a race course plays: only this many per hop
ROAM_TRACK_CYCLE = 2.0  # s: while free roam plays, every track / intro song once per this
                        # (driving into a track's intro zone)
GATE_FADE = 0.03    # s
SWAP_FADE = 0.10    # s, fade for swap-out songs
HISTORY = max(COARSE_WIN, DETECT_LEN + SEARCH, 4.2) + 0.5   # 4.2 s: countdown beeps + GO
JINGLE_REFIRE = 5.0     # s: one jingle is detected on several hops; act on it once
COUNTDOWN_SEARCH = 0.10 # s: course songs start 0.715-0.759 s after "GO"
SWITCH_MARGIN = 0.8     # another open song must score > current / 0.8 to take over
TUNE_MIN_SCORE = 0.40   # only learn from confident matches
TUNE_EVERY = 2.0        # s between per-song FIR updates
SAVE_EVERY = 60.0       # s between saves of the learned tuning
DLL_TAU = 0.05          # s: fine-timing loop reaction time. While racing the game's music speed
                        # can wobble by 0.1+ ms within a second, faster than the matcher can follow
FINE_MAX = 0.001        # s: the loop only trims the matcher's timing by up to this much
FINE_CHECK = 0.00015     # s: reset the trim when the matcher shows it's this far off
FINE_CHECK_GAIN = 0.7    # ... and our copy has stopped lining up (tracked gain drops below this;
                         # when the trim is right the gain stays ~1)
INJECT_BLOCKS = 3        # ~30 ms of blocks compared
INJECT_RATIO = 1.2       # mute when the output is this much louder than the input (+0.8 dB)
UNMUTE_RATIO = 1.0       # un-mute as soon as subtracting would make it quieter at all (0.8 = "20 % quieter"
                         # never happened while driving: the music is a small part of the audio -> stuck muted)
FINAL_HOLD = 3.0         # (_blocked_finals) s without a good match of the course song before its final-lap song may start
FOLLOW_HOLD = 1.5       # s: "followed" = the song being cancelled, good match within this long
                        # (the leftover-music suppressor keeps turning it down while followed)


def fade_step(g, target, step):
    """Move g towards target by at most step (and stay put once there)."""
    return min(target, g + step) if target > g else max(target, g - step)


def default_fir():
    if os.path.exists("data/fir.npy"):
        return np.load("data/fir.npy")
    h = np.zeros((2, TAPS))
    h[:, PRE] = 0.185
    return h


class Engine:
    def __init__(self, cues, h=None, block=480, tau=0.1, log=print, tune_dir=TUNE_DIR):
        self.cues = cues
        self.roam = {c.name for c in cues if getattr(c, "category", None) == FREE_ROAM}
        self.block = block
        self.log = log
        h0 = h if h is not None else default_fir()
        self.trackers = {c.name: Tracker(c) for c in cues}
        self.cancellers = {c.name: GainTrackingCanceller(h0, SR, tau) for c in cues}
        # per-song fine-tuning (tune_dir=None disables it)
        self.tuners = {c.name: Tuner(c, h0, tune_dir) for c in cues} if tune_dir is not None else {}
        self.tuned_songs = 0
        for name, tu in self.tuners.items():
            h_song = tu.solve()
            if h_song is not None:
                self.cancellers[name].h = h_song
                tu.applied = True
                self.tuned_songs += 1
        self._next_tune = int(TUNE_EVERY * SR)
        self._next_save = int(SAVE_EVERY * SR)
        self.gain = {c.name: 0.0 for c in cues}     # current gate fade level
        self.fine = {c.name: 0.0 for c in cues}     # fine-timing trim on top of the tracker (samples)
        self._fine_bad = {}                          # consecutive matcher checks that disagree
        self._inj_hist = {c.name: [] for c in cues}  # recent (in, out, subtracted) block energies
        self._muted = {c.name: False for c in cues}  # subtraction muted by the inject guard
        self.mute_gain = {c.name: 1.0 for c in cues}
        self.hist = np.zeros(int(HISTORY * SR), dtype=np.float32)
        self.t = 0                                   # input samples consumed
        self.epoch = 0                               # +1 whenever skip() fills in lost input
        jingles = load_jingles()
        self.matcher = Matcher(cues, jingles)
        self.jingle_len = {j.key: j.length for j in jingles}
        self.jingle_courses = {}                     # kind -> courses with their own jingle
        for j in jingles:
            if j.course:
                self.jingle_courses.setdefault(j.kind, set()).add(j.course)
        self.delays = JingleDelays()
        self.current = None                          # name of the cue most recently cancelled
        self._last_jingle = {}                       # kind -> (t, score) of the last one acted on
        self.results = queue.Queue()
        self.hop = int(HOP * SR)
        self._next_hop = self.hop
        self._hops = 0                               # matcher runs so far (round-robin position)
        self.record_x = None                         # set to a list to keep the reference (calibration)
        self.dispatch = None                         # live: MatcherThread.submit; offline: run inline
        self.swaps = {}                              # cue name -> swap.Swap
        self.swap_on = False
        self.disabled = set()                        # songs whose music is kept (per-track switch)
        self.swap_volume = 1.5625
        self.swap_gain = {c.name: 0.0 for c in cues}
        self.suppressor = Suppressor(block, sr=SR)   # leftover-music suppressor (+1 block latency)
        self.suppress_on = True                      # UI "Extra cleanup"; False = gains 1, still +1 block
        self._full_zi = np.zeros((2, TAPS - 1))      # FIR state of the full music estimate
        self._full_name = None
        self._add_prev = None                        # swap songs delayed by the suppressor's block

    # --- matcher plumbing -------------------------------------------------
    def snapshot(self):
        """Input history + current predictions, for a matcher run ending now."""
        t_fine = self.t - self.matcher.n_fine
        preds = {n: (tr.locked, tr.gate, tr.armed, tr.arm_search, tr.arm_group, tr.rate,
                     tr.predict(t_fine)) for n, tr in self.trackers.items()}
        watch = {}
        cur = self.trackers.get(self.current)
        if cur is not None and cur.locked:
            nxt = self._successor(cur)
            if nxt is not None and (not self._is_final(nxt.cue.name)
                                    or self.t - cur.last_good > FINAL_HOLD * SR):
                watch[cur.cue.name] = nxt.cue.name
        return self.hist.copy(), self.t, preds, watch, self.epoch

    def _rotate(self, names, k):
        """k of names this hop, round-robin (all of them every len(names) / k hops)."""
        k = min(k, len(names))
        if k <= 0:
            return set()
        i = (self._hops * k) % len(names)
        return set((names + names)[i:i + k])

    @staticmethod
    def _per_hop(n, cycle):
        """Songs per hop so that n songs are all searched once per `cycle` seconds."""
        return math.ceil(n * HOP / cycle)

    def _search_set(self):
        """Which cues get a full search this hop. Two round-robins: track songs (incl. intros)
        and the slower free-roam one. While nothing plays: tracks ~every 1 s, free roam every
        FREE_CYCLE. While a song plays: its course's cues every hop, plus a rotating few others
        (racing: OTHERS_PER_HOP tracks + FREE_PER_HOP_RACE free roam; free roam: all tracks
        every ROAM_TRACK_CYCLE, other free roam every FREE_CYCLE)."""
        active = {tr.cue.group for tr in self.trackers.values()
                  if tr.locked and self.t - tr.last_good < ACTIVE * SR}
        track = [c.name for c in self.cues if c.group not in active and c.name not in self.roam]
        roam = [c.name for c in self.cues if c.group not in active and c.name in self.roam]
        if not active:
            return (self._rotate(track, IDLE_PER_HOP)
                    | self._rotate(roam, self._per_hop(len(roam), FREE_CYCLE)))
        own = {c.name for c in self.cues if c.group in active}
        if own - self.roam:                              # a race course (or intro) is playing
            sel = self._rotate(track, OTHERS_PER_HOP) | self._rotate(roam, FREE_PER_HOP_RACE)
        else:                                            # only free-roam music is playing
            sel = (self._rotate(track, self._per_hop(len(track), ROAM_TRACK_CYCLE))
                   | self._rotate(roam, self._per_hop(len(roam), FREE_CYCLE)))
        return (own | sel) - self._blocked_finals()

    def run_matcher(self, snap, search):
        mono, t_end, preds, watch, epoch = snap
        for m in self.matcher.step(mono, t_end, preds, search, watch):
            self.results.put((epoch, m))

    def _apply_results(self):
        while True:
            try:
                epoch, m = self.results.get_nowait()
            except queue.Empty:
                break
            if epoch != self.epoch:
                continue        # measured before a gap was filled in: times are off by the gap
            if isinstance(m, JingleEvent):
                self._on_jingle(m)
                continue
            tr = self.trackers[m.cue]
            if tr.locked and tr.gate and not m.relock and m.score >= 0.4:
                self._check_fine(tr, m)
            ev = tr.apply(m)
            # (a new song does NOT inherit the previous song's speed: the game changes the
            # music's speed mid-race, so the old song's speed is often wrong for the new one)
            if ev:
                self.log(f"[{self.t / SR:8.2f}s] {m.cue:7s} {ev:12s} score={m.score:.2f}")
                if ev != "gate closed":
                    self.fine[m.cue] = 0.0      # new position from the matcher: trim from scratch
            if ev == "confirmed":
                if tr.arm_info:
                    self._learn_delay(tr, m)
                if tr.arm_group is not None:        # the other guesses were wrong
                    for other in self.trackers.values():
                        if other is not tr and other.arm_group == tr.arm_group:
                            other.locked = other.gate = other.armed = False
                            other.hist, other.arm_group = [], None
                    tr.arm_group = None
        # only one cue plays at a time: if several look open, keep the best match
        open_ = [tr for tr in self.trackers.values() if tr.gate]
        if len(open_) > 1:
            best = max(open_, key=lambda tr: tr.score)
            cur = self.trackers.get(self.current)
            # stick with the song already being cancelled unless another clearly beats it:
            # songs of one course can share melodies (Rainbow Road Lap 1 vs Lap 4) and a
            # flip-flop would cancel the wrong one for a moment
            if cur in open_ and cur.score >= SWITCH_MARGIN * best.score:
                best = cur
            for tr in open_:
                if tr is not best:
                    tr.gate = False
            open_ = [best]
        if open_:
            if open_[0].cue.name != self.current:
                self.log(f"[{self.t / SR:8.2f}s] now cancelling: {open_[0].cue.name}")
            self.current = open_[0].cue.name
        for name in self._blocked_finals():
            tr = self.trackers[name]
            if tr.locked and not tr.armed:
                tr.locked = tr.gate = False
                tr.hist = []

    def _check_fine(self, tr, m):
        """Sanity check of the fine-timing loop against the matcher. The loop only judges small
        errors correctly (within ~1/4 period of the music's upper mids); after a bigger timing
        change it can settle on a wrong spot that looks right to it (Bowser's Castle: -0.4 ms for
        9 s at ~2 dB). The matcher measures the true position independently, so when the trim
        makes our timing clearly worse than the tracker alone, twice in a row, take the matcher's."""
        name = m.cue
        dev = tr.cue.wrap_diff(m.pos, tr.predict(m.t))      # true position vs tracker (samples)
        off = dev - self.fine[name]                         # true position vs what we play
        c = self.cancellers[name]
        gain = c.num.mean() / max(c.den.mean(), 1e-12)          # ~1 while the copy lines up
        self._last_check = (self.t, name, off / SR * 1e3, dev / SR * 1e3, gain)
        if (abs(off) > FINE_CHECK * SR and abs(off) > abs(dev) + 0.05e-3 * SR
                and gain < FINE_CHECK_GAIN):
            self._fine_bad[name] = self._fine_bad.get(name, 0) + 1
            if self._fine_bad[name] >= 2:
                lim = FINE_MAX * SR
                self.log(f"[{self.t / SR:8.2f}s] {name}: timing trim {self.fine[name] / SR * 1e3:+.2f}ms "
                         f"was off by {off / SR * 1e3:+.2f}ms - reset to {dev / SR * 1e3:+.2f}ms")
                self.fine[name] = float(np.clip(dev, -lim, lim))
                self._fine_bad[name] = 0
        else:
            self._fine_bad[name] = 0

    def _is_final(self, name):
        group = self.trackers[name].cue.group
        return any(tr.cue.name == name for tr in self._final_songs(
            [t for t in self.trackers.values() if t.cue.group == group], None))

    def _blocked_finals(self):
        """While a course's normal song is being cancelled, its final-lap song may only start via
        the final-lap jingle (armed) or once the normal song fails: it often shares the melody
        (Ghost Valley: fine scores up to 0.74 during normal laps) and would otherwise win
        whenever the real song's check dips -> the wrong song subtracted mid-race."""
        cur = self.trackers.get(self.current)
        # keyed on the song still being FOLLOWED (a good match within FINAL_HOLD s), not on its
        # gate: live, the course song's gate closes on a dipped check, and then the final-lap
        # song - gate open on the shared melody - was the only open gate and took over
        if (cur is None or not cur.locked or self._is_final(cur.cue.name)
                or self.t - cur.last_good > FINAL_HOLD * SR):
            return set()
        return {tr.cue.name for tr in self._final_songs(
            [t for t in self.trackers.values() if t.cue.group == cur.cue.group], None)
            if tr.cue.name != cur.cue.name and not tr.armed}

    def _on_jingle(self, ev):
        last_t, last_s = self._last_jingle.get(ev.kind, (-np.inf, 0.0))
        if ev.t - last_t < JINGLE_REFIRE * SR:
            # the same jingle seen again on a later hop; the countdown re-aims if the new
            # sighting is a clearly better match (GO fully in view)
            if not (ev.kind == "countdown" and ev.score > last_s + 0.05
                    and abs(ev.t - last_t) > 0.02 * SR):
                return
        self._last_jingle[ev.kind] = (ev.t, ev.score)
        {"final_lap": self._on_final_lap, "new_lap": self._on_new_lap,
         "countdown": self._on_countdown}[ev.kind](ev)

    def _jingle_course(self, ev):
        """(course, current tracker) for a jingle; course None if unknown or not ours."""
        cur = self.trackers.get(self.current)
        if ev.course:
            return ev.course, cur                       # a course's own jingle names the course
        if cur is None:
            return None, None
        if cur.cue.group in self.jingle_courses.get(ev.kind, ()):
            return None, cur                            # this course has its own jingle
        return cur.cue.group, cur

    def _switch_to(self, ev, course, cur, targets, label):
        """The course's song stops at the jingle; line up `targets` from their beginning."""
        group = [tr for tr in self.trackers.values() if tr.cue.group == course]
        for tr in group:
            if tr not in targets:
                tr.locked = tr.gate = tr.armed = False
                tr.hist = []
        delay = self.delays.get(ev.key, course)
        if delay is not None:
            start, search = ev.t + int(delay * SR), SEARCH_ARMED
            how = f"to start in {(start - self.t) / SR:.2f}s"
        else:
            # delay not learned yet: expect the song around the end of the jingle
            start = ev.t + int(self.jingle_len.get(ev.key, 4.0) * SR)
            search = UNKNOWN_SEARCH
            how = f"(start time not learned yet, searching +-{search:.1f}s around the jingle's end)"
        for tr in targets:
            tr.arm(start, 0.0, None, search)
            tr.arm_info = (ev.key, ev.t, course)
        self.log(f"[{self.t / SR:8.2f}s] {label} (score {ev.score:.2f}): lined up "
                 f"{', '.join(tr.cue.name for tr in targets)} {how}")

    def _on_final_lap(self, ev):
        """Final lap jingle: stop the course song now, line up its final-lap song."""
        course, cur = self._jingle_course(ev)
        if course is None:
            if cur is None:
                self.log(f"[{self.t / SR:8.2f}s] final lap jingle: no course song known, "
                         f"using the normal search")
            return
        group = [tr for tr in self.trackers.values() if tr.cue.group == course]
        finals = self._final_songs(group, cur)
        if not finals or (cur is not None and cur in finals):
            return                                      # nothing to switch to / already there
        self._switch_to(ev, course, cur, finals, "final lap jingle")

    def _on_new_lap(self, ev):
        """New lap jingle. The game keeps playing the current song until a bar line and only
        then bridges into the next lap's song, so nothing changes here: the current song
        stays cancelled and the matcher's successor watch catches the switch."""
        course, cur = self._jingle_course(ev)
        if course is not None and cur is not None and self._successor(cur) is not None:
            self.log(f"[{self.t / SR:8.2f}s] new lap jingle (score {ev.score:.2f}): "
                     f"watching for {self._successor(cur).cue.name}")

    def _successor(self, cur):
        """The song that follows `cur`: its next lap song, else its course's final-lap song."""
        nxt = self._next_lap_song(cur)
        if nxt is not None:
            return nxt
        if cur.cue.name.endswith("(Intro)"):
            # the track intro (free roam) hands over to the course's first song, from its start
            return next((tr for tr in self.trackers.values() if tr.cue.group == cur.cue.group
                         and (tr.cue.name == tr.cue.group or tr.cue.name.endswith("(Lap 1)"))), None)
        if cur.cue.name.endswith("(Final Lap)"):
            return None
        group = [tr for tr in self.trackers.values() if tr.cue.group == cur.cue.group]
        finals = self._final_songs(group, cur)
        return finals[0] if finals and finals[0] is not cur else None

    def _next_lap_song(self, cur):
        """'X' -> 'X (Lap 2)', 'X (Lap N)' -> 'X (Lap N+1)'; None if there's no such song."""
        name, group = cur.cue.name, cur.cue.group
        m = re.search(r"\(Lap (\d+)\)$", name)
        if m:
            nxt = f"{group} (Lap {int(m.group(1)) + 1})"
        elif name == group:
            nxt = f"{group} (Lap 2)"
        else:
            return None
        return self.trackers.get(nxt)

    def _on_countdown(self, ev):
        """Race start: the course's first song starts from its beginning just after "GO".
        The course isn't known yet, so every course's first song is lined up and the
        verification keeps the one that clearly matches."""
        firsts = [tr for tr in self.trackers.values() if tr.cue.name not in self.roam
                  and (tr.cue.name == tr.cue.group or tr.cue.name.endswith("(Lap 1)"))]
        for tr in self.trackers.values():               # a new race: forget the old one
            tr.locked = tr.gate = tr.armed = False
            tr.hist, tr.arm_group = [], None
        self.current = None
        for tr in firsts:
            delay = self.delays.get(ev.key, tr.cue.group)
            tr.arm(ev.t + int(delay * SR), 0.0, None, COUNTDOWN_SEARCH, group=ev.t)
            tr.arm_info = (ev.key, ev.t, tr.cue.group)
        default = self.delays.get(ev.key, None)
        self.log(f"[{self.t / SR:8.2f}s] race start (GO, score {ev.score:.2f}): lined up "
                 f"{len(firsts)} course songs to start in "
                 f"{(ev.t + int(default * SR) - self.t) / SR:.2f}s")

    @staticmethod
    def _final_songs(group, cur):
        """The (Final Lap) song(s) of a course, else its highest-numbered (Lap N) song."""
        if cur is not None:
            exact = [tr for tr in group if tr.cue.name == cur.cue.name + " (Final Lap)"]
            if exact:
                return exact
        finals = [tr for tr in group if tr.cue.name.endswith("(Final Lap)")]
        if finals:
            return finals
        laps = [(int(m.group(1)), tr) for tr in group
                for m in [re.search(r"\(Lap (\d+)\)$", tr.cue.name)] if m]
        return [max(laps, key=lambda x: x[0])[1]] if laps else []

    def _learn_delay(self, tr, m):
        """An armed song was confirmed: remember how long after its jingle it started."""
        key, t_jingle, course = tr.arm_info
        tr.arm_info = None
        song_zero = m.t - m.pos / tr.rate               # input sample of song position 0
        delay = (song_zero - t_jingle) / SR
        if not 0.0 < delay < 15.0:
            return
        new = self.delays.learn(key, course, delay)
        self.log(f"[{self.t / SR:8.2f}s] learned: {tr.cue.name} starts {delay:.3f}s after "
                 f"'{key}' (average {new:.3f}s)")

    # --- audio ---------------------------------------------------------------
    def skip(self, n, ago=0):
        """n input samples were lost (capture glitch, see gaps.py) `ago` samples before the
        newest input: put silence there in the matcher's history and move the timeline on, so
        the trackers keep predicting where the game really is. (The audio since the loss has
        already been played; it was cancelled slightly out of step.)"""
        if n <= 0:
            return
        size = len(self.hist)
        ago = min(ago, size)
        if n + ago >= size:
            tail = self.hist[size - ago:].copy()
            self.hist[:] = 0.0
        else:
            tail = self.hist[size - ago:].copy()
            self.hist = np.roll(self.hist, -n)
            self.hist[size - ago - n: size - ago] = 0.0
        if ago:
            self.hist[size - ago:] = tail
        self.t += n
        self.epoch += 1
        while self._next_hop <= self.t:
            self._next_hop += self.hop

    def process(self, d):
        """d: (B, 2) float input block. Returns (B, 2) output block."""
        n = len(d)
        self.hist = np.roll(self.hist, -n)
        self.hist[-n:] = d.mean(axis=1)
        self.t += n
        if self.t >= self._next_hop:
            self._next_hop += self.hop
            if self.t >= COARSE_WIN * SR:
                # the round-robins only move on when the hop really runs (live, a busy matcher
                # skips hops: otherwise the songs planned for it would wait a whole extra cycle)
                if (self.dispatch or self.run_matcher)(self.snapshot(), self._search_set()) is not False:
                    self._hops += 1
        self._apply_results()

        t_start = self.t - n
        disabled = self.disabled      # (the UI replaces the whole set)
        followed = self._followed()
        if followed in disabled:
            followed = None           # kept on purpose: don't suppress it either
        ys = None                     # the followed song's subtracted music this block
        y = np.zeros_like(d)          # music being removed
        add = np.zeros_like(d)        # swap-out songs being mixed in
        xs = []
        step = n / (GATE_FADE * SR)
        swaps = self.swaps          # (the UI replaces the whole dict when a swap changes)
        for name, tr in self.trackers.items():
            # a song whose track has cancelling switched off is still recognised (so nothing else
            # gets mistaken for it), just never subtracted or swapped
            on = tr.locked and tr.gate and name not in disabled
            target = 1.0 if on else 0.0
            g0 = self.gain[name]
            g1 = fade_step(g0, target, step)
            self.gain[name] = g1
            if g0 == 0.0 and g1 == 0.0:
                # not playing: skip the filtering (matters with dozens of songs loaded)
                self.cancellers[name].idle(n)
            else:
                x = tr.cue.read(tr.predict(t_start) + PRE * tr.rate + self.fine[name], n, tr.rate) \
                    * np.linspace(g0, g1, n)[:, None]
                xs.append(x)
                c = self.cancellers[name]
                yk, _ = c.process(x, d)
                yk = self._inject_guard(name, d, yk)
                y += yk
                if name == followed:
                    ys = yk
                if g0 == 1.0 and g1 == 1.0 and tr.gate and self.mute_gain[name] == 1.0:
                    lim = FINE_MAX * SR
                    self.fine[name] = float(np.clip(
                        self.fine[name] + c.timing_err * n / (DLL_TAU * SR), -lim, lim))
                if (g0 == 1.0 and g1 == 1.0 and tr.gate and tr.score >= TUNE_MIN_SCORE
                        and self.mute_gain[name] == 1.0 and name in self.tuners):
                    self.tuners[name].add(x, d)
            sw = swaps.get(name)
            if sw is not None:
                add += self._swap_block(sw, name, tr, t_start, n, 1.0 if on else 0.0)
        if self.record_x is not None:
            self.record_x.append(sum(xs) if xs else np.zeros_like(d))
        if self.tuners and self.t >= self._next_tune:
            self._next_tune += int(TUNE_EVERY * SR)
            self._update_tuning()
        if self.tuners and self.t >= self._next_save:
            self._next_save += int(SAVE_EVERY * SR)
            self.save_tuning()
        if n != self.suppressor.n:
            return d - y + add
        full = self._full_music(followed, t_start, n)
        if ys is None:
            ys = np.zeros_like(d)
        self.suppressor.on = self.suppress_on
        out = self.suppressor.process(d - y, full - ys, ys)
        prev, self._add_prev = self._add_prev, add      # swaps: same one-block delay as the output
        return out + (prev if prev is not None else 0.0)

    def _followed(self):
        """The song being cancelled, while it is still followed (good match within FOLLOW_HOLD)."""
        tr = self.trackers.get(self.current)
        if (tr is not None and tr.locked and not tr.armed
                and self.t - tr.last_good < FOLLOW_HOLD * SR):
            return self.current
        return None

    def _full_music(self, name, t_start, n):
        """Estimate of that song's music in the input at full level (whatever the gate does)."""
        if name is None:
            self._full_name = None
            return np.zeros((n, 2))
        tr, c = self.trackers[name], self.cancellers[name]
        if name != self._full_name:
            self._full_name = name
            self._full_zi[:] = 0.0
        x = tr.cue.read(tr.predict(t_start) + PRE * tr.rate + self.fine[name], n, tr.rate)
        g = np.where(c.den > 1e-12, c.num / np.maximum(c.den, 1e-12), 1.0).clip(0.0, c.g_max)
        out = np.empty((n, 2))
        for ch in range(2):
            out[:, ch], self._full_zi[ch] = lfilter(c.h[ch], [1.0], x[:, ch], zi=self._full_zi[ch])
            out[:, ch] *= g[ch]
        return out

    def _inject_guard(self, name, d, yk):
        """Mute a song's subtraction within ~30 ms when it makes the audio LOUDER: subtracting
        music that is really there always lowers the energy, so a rise means the music has
        stopped (final-lap jingle, finish line - the matcher's 1 s checks notice ~0.5-1 s late,
        and meanwhile the inverted song is added) or the timing slipped. Un-mutes once
        subtracting would lower the energy again. Fades over one block (no clicks)."""
        hist = self._inj_hist[name]
        hist.append((float(np.sum(d * d)), float(np.sum((d - yk) ** 2)), float(np.sum(yk * yk))))
        if len(hist) > INJECT_BLOCKS:
            hist.pop(0)
        e_in = sum(h[0] for h in hist); e_out = sum(h[1] for h in hist); e_y = sum(h[2] for h in hist)
        muted = self._muted[name]
        if not muted and len(hist) == INJECT_BLOCKS and e_y > 1e-9 and e_out > INJECT_RATIO * e_in:
            muted = True
            self.log(f"[{self.t / SR:8.2f}s] {name}: subtracting made it louder - muted")
        elif muted and e_out < UNMUTE_RATIO * e_in:
            muted = False
            self.log(f"[{self.t / SR:8.2f}s] {name}: un-muted")
        self._muted[name] = muted
        m0 = self.mute_gain[name]; m1 = 0.0 if muted else 1.0
        self.mute_gain[name] = m1
        if m0 == 1.0 and m1 == 1.0:
            return yk
        return yk * np.linspace(m0, m1, len(yk))[:, None]

    def _update_tuning(self):
        """Swap in the latest per-song FIR for songs that learned something since last time."""
        for name, tu in self.tuners.items():
            if not tu.changed:
                continue
            tu.changed = False
            h_song = tu.solve()
            if h_song is None:
                continue
            self.cancellers[name].h = h_song
            if not tu.applied:
                tu.applied = True
                self.log(f"[{self.t / SR:8.2f}s] {name}: fine-tuning active "
                         f"({tu.seconds:.0f}s learned)")

    def save_tuning(self):
        for tu in self.tuners.values():
            tu.save()

    def _swap_block(self, sw, name, tr, t_start, n, target):
        """Replacement song for this block, at the level the game's music is playing."""
        if not tr.locked:
            sw.start_ref = None                  # next detection starts the swap over
        target = target if self.swap_on else 0.0
        g0 = self.swap_gain[name]
        step = n / (SWAP_FADE * SR)
        g1 = fade_step(g0, target, step)
        self.swap_gain[name] = g1
        if g0 == 0.0 and g1 == 0.0:
            return 0.0
        c = self.cancellers[name]
        # music level right now: calibrated FIR gain x tracked gain (follows ducking)
        g = np.where(c.den > 1e-12, c.num / np.maximum(c.den, 1e-12), 1.0).clip(0, c.g_max)
        level = c.h.sum(axis=1) * g * sw.level * sw.volume * self.swap_volume
        s = sw.read(tr.predict(t_start), n, tr.rate)
        return s * level[None, :] * np.linspace(g0, g1, n)[:, None]


class MatcherThread(threading.Thread):
    """Live mode: runs the matcher on snapshots handed over from the audio side."""

    def __init__(self, engine):
        super().__init__(daemon=True)
        self.engine = engine
        self.jobs = queue.Queue(maxsize=1)
        self.busy_ms = 0.0

    def submit(self, snap, search):
        try:
            self.jobs.put_nowait((snap, search))
            return True
        except queue.Full:
            return False  # still busy with the previous one; skip this hop

    def run(self):
        while True:
            snap, search = self.jobs.get()
            t = time.perf_counter()
            self.engine.run_matcher(snap, search)
            self.busy_ms = (time.perf_counter() - t) * 1000
