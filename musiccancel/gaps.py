"""Notice capture audio that never arrived, so the engine's timeline stays in step with the game.

The engine finds its place in a song by counting input samples. When the PC is busy (streaming,
encoding) the capture callback can run too late and Windows throws a block away. Every later
sample is then counted ~10 ms early: the canceller subtracts the song out of step (which ADDS
music) until the matcher notices and relocks, ~1-2 s per lost block.

Lost audio shows up in the arrival times: samples received vs time passed. A late callback
also looks like a shortfall, but it catches up (the queued audio arrives in a burst) and lost
audio doesn't. So we watch the floor (minimum) of the shortfall over the last `confirm`
callbacks: lateness never moves the floor, a loss raises it for good. The floor also follows
the slow clock drift between the capture card and the PC.
"""
from collections import deque

from .refs import SR

CONFIRM = 10        # callbacks (~0.1 s at 10 ms blocks) a shortfall must persist to count as lost
MIN_GAP = 0.5       # blocks: smaller steps are timing noise / clock drift


class GapDetector:
    def __init__(self, block, sr=SR, confirm=CONFIRM, min_gap=MIN_GAP):
        self.sr = sr
        self.min_gap = min_gap * block
        self.recent = deque(maxlen=confirm)
        self.t0 = None
        self.received = 0
        self.base = None        # floor of the shortfall (samples) when nothing was lost
        self.gaps = 0           # stats: gaps found, samples filled
        self.filled = 0

    def feed(self, n, now):
        """n samples arrived in a callback at time `now` (s, any monotonic clock).
        Returns (lost, ago): `lost` samples went missing `ago` samples back from the newest one
        received; (0, 0) almost always. The loss is only noticed ~`confirm` callbacks later."""
        if self.t0 is None:
            self.t0 = now
        r_before = self.received
        self.received += n
        self.recent.append(((now - self.t0) * self.sr - self.received, r_before))
        if len(self.recent) < self.recent.maxlen:
            return 0, 0
        floor = min(s for s, _ in self.recent)
        if self.base is None:
            self.base = floor
            return 0, 0
        if floor - self.base < self.min_gap:
            self.base = floor   # drift, or a late stretch catching up
            return 0, 0
        gap = int(round(floor - self.base))
        # where it went missing: before the first callback that arrived on time after it (the
        # audio queued up during a stall arrives late, so its shortfall sits above the floor)
        r_loss = next(r for s, r in self.recent if s <= floor + self.min_gap / 2)
        ago = self.received - r_loss
        # count the filled-in samples as received from now on
        self.received += gap
        self.recent = deque(((s - gap, r) for s, r in self.recent), maxlen=self.recent.maxlen)
        self.base = floor - gap
        self.gaps += 1
        self.filled += gap
        return gap, ago
