"""Live audio plumbing shared by scripts/live.py (console) and the UI:
capture device -> Engine -> output device, with the output buffer, gap filling and priority."""
import os
import queue
import threading
import time
import traceback

import numpy as np
import sounddevice as sd
import soundfile as sf

from .gaps import GapDetector
from .refs import SR

BLOCK = 480                 # 10 ms
TARGET_FILL = 3 * BLOCK     # output buffer level we steer towards (~30 ms)
IN_LATENCY = 0.04           # s of capture buffering: room for the callback to run late while
                            # streaming ("low" = ~10 ms; Windows drops what doesn't fit)
MAX_BEHIND = 0.5            # s: if more audio than this is waiting (to be processed or played), jump
                            # to the newest instead of staying that far behind. After a stall the
                            # worker catches up in a burst that sat in the output buffer, which only
                            # drains 1 sample per block (0.5 s would take ~4 min)
JUMP_FADE = 240             # samples (5 ms) crossfade when the output buffer jumps ahead


def raise_priority(log=print):
    """Windows: run at High priority so OBS / the game can't starve the audio threads.
    (PortAudio already gives its own WASAPI threads "Pro Audio" scheduling.)"""
    if os.name != "nt":
        return
    import ctypes
    k32 = ctypes.windll.kernel32
    k32.GetCurrentProcess.restype = ctypes.c_void_p             # pseudo-handle -1, keep 64 bits
    k32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    if k32.SetPriorityClass(k32.GetCurrentProcess(), 0x80):      # HIGH_PRIORITY_CLASS
        log("process priority: High")
    else:
        log("(could not raise the process priority)")


def pro_audio_thread():
    """Windows: register the calling thread with MMCSS as "Pro Audio" (time-critical audio)."""
    if os.name != "nt":
        return
    import ctypes
    try:
        avrt = ctypes.windll.avrt
        avrt.AvSetMmThreadCharacteristicsW.restype = ctypes.c_void_p
        avrt.AvSetMmThreadCharacteristicsW("Pro Audio", ctypes.byref(ctypes.c_ulong(0)))
    except OSError:
        pass


def list_devices(kind):
    """[(index, name)] of stereo WASAPI devices; kind = "input" or "output"."""
    apis = sd.query_hostapis()
    return [(i, d["name"]) for i, d in enumerate(sd.query_devices())
            if apis[d["hostapi"]]["name"] == "Windows WASAPI" and d[f"max_{kind}_channels"] >= 2]


def find_device(name, kind):
    """Index of the first stereo WASAPI device whose name contains `name`, else None."""
    if not name:
        return None
    for i, dev_name in list_devices(kind):
        if name.lower() in dev_name.lower():
            return i
    return None


class OutFifo:
    """Output buffer that absorbs the clock difference between input and output devices
    by stretching/squeezing a block by one sample when the fill level drifts."""

    def __init__(self, size=SR, target=TARGET_FILL):
        self.target = target         # output buffer level steered towards (Advanced setting)
        self.buf = np.zeros((size, 2), dtype=np.float32)
        self.r = self.w = 0
        self.lock = threading.Lock()
        self.started = False
        self.underruns = 0
        self.adjusts = 0

    def level(self):
        return self.w - self.r

    def jump(self, keep=None):
        """Too far behind: skip the oldest waiting audio so only `keep` samples are left,
        crossfading from where playback was into where it continues. Returns samples skipped."""
        keep = self.target if keep is None else keep
        with self.lock:
            skip = self.level() - keep
            if skip <= 0:
                return 0
            size = len(self.buf)
            n = min(JUMP_FADE, keep)
            ramp = np.linspace(0.0, 1.0, n, dtype=np.float32)[:, None]
            old = self.buf[(self.r + np.arange(n)) % size]
            new_idx = (self.r + skip + np.arange(n)) % size
            self.buf[new_idx] = old * (1 - ramp) + self.buf[new_idx] * ramp
            self.r += skip
            return skip

    def write(self, x):
        with self.lock:
            n, size = len(x), len(self.buf)
            if self.level() + n > size:          # overflow: drop the oldest audio
                self.r = self.w + n - size
            idx = (self.w + np.arange(n)) % size
            self.buf[idx] = x
            self.w += n

    def read(self, n):
        with self.lock:
            lvl = self.level()
            if not self.started:
                if lvl < self.target:
                    return np.zeros((n, 2), dtype=np.float32)
                self.started = True
            m = n + (1 if lvl > self.target + BLOCK // 2 else -1 if lvl < self.target - BLOCK // 2 else 0)
            if lvl < m:
                self.underruns += 1
                self.started = False
                return np.zeros((n, 2), dtype=np.float32)
            idx = (self.r + np.arange(m)) % len(self.buf)
            x = self.buf[idx]
            self.r += m
        if m != n:
            self.adjusts += 1
            src = np.linspace(0, m - 1, n)
            x = np.stack([np.interp(src, np.arange(m), x[:, c]) for c in range(2)], axis=1)
        return x.astype(np.float32)


class Recorder:
    """Saves what the canceller hears (game audio in) and what it outputs, for debugging a live
    race offline. Blocks are queued by the audio worker and written by a separate thread."""

    def __init__(self, folder=os.path.join("data", "recordings")):
        os.makedirs(folder, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
        self.paths = (os.path.join(folder, f"{stamp}_in.flac"), os.path.join(folder, f"{stamp}_out.flac"))
        self.files = [sf.SoundFile(p, "w", SR, 2, subtype="PCM_24") for p in self.paths]
        self.q = queue.Queue()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def put(self, d_in, d_out):
        self.q.put((d_in.copy(), np.asarray(d_out, dtype=np.float32).copy()))

    def _run(self):
        while True:
            item = self.q.get()
            if item is None:
                break
            for f, a in zip(self.files, item):
                f.write(np.clip(a, -1, 1))
        for f in self.files:
            f.close()

    def close(self):
        self.q.put(None)
        self.thread.join(timeout=5)


class LiveSession:
    """Runs the engine between a capture device and an output device until stop().
    bypass=True passes the game audio through untouched (music not removed)."""

    def __init__(self, eng, fill=True, log=print):
        self.eng = eng
        self.fill = fill
        self.log = log
        self.bypass = False
        self.volume = 1.0            # output volume (UI slider); also applies in bypass
        self.recorder = None         # Recorder while debugging-recording
        self.running = False
        self.errors = 0
        self._streams = []
        self._thread = None
        # Advanced settings (UI Config -> Advanced; take effect when the audio (re)starts)
        self.max_behind = MAX_BEHIND
        self.target_fill = TARGET_FILL
        self.in_latency = IN_LATENCY
        self._tone = None            # test tone still to play: (samples, position)
        self.fifo = OutFifo()
        self.gaps = GapDetector(BLOCK)
        self.overflows = 0
        self.catchups = 0            # times we jumped ahead after falling > max_behind behind
        self.dev_in = self.dev_out = None

    def start(self, dev_in, dev_out):
        self.stop()
        self.fifo = OutFifo(target=self.target_fill)
        self.gaps = GapDetector(BLOCK)
        self.overflows = 0
        self.catchups = 0
        q_in = queue.Queue()

        def in_cb(indata, frames, t, status):
            if status.input_overflow:
                self.overflows += 1
            q_in.put((indata.copy(), time.perf_counter()))

        def out_cb(outdata, frames, t, status):
            x = self.fifo.read(frames)
            vol = self.volume
            x = x if vol == 1.0 else x * vol
            tone = self._tone
            if tone is not None:                     # Tools -> Test output
                t, p = tone
                k = min(frames, len(t) - p)
                x = x.copy()
                x[:k] += t[p:p + k]
                self._tone = (t, p + k) if p + k < len(t) else None
            outdata[:] = x

        self.running = True

        def worker():
            pro_audio_thread()
            while self.running:
                try:
                    item = q_in.get(timeout=0.5)
                except queue.Empty:
                    continue
                self._step(item, q_in)

        self._thread = threading.Thread(target=worker, daemon=True)
        self._thread.start()
        wasapi = sd.WasapiSettings(auto_convert=True)
        try:
            s_in = sd.InputStream(device=dev_in, samplerate=SR, channels=2, dtype="float32",
                                  blocksize=BLOCK, latency=self.in_latency, callback=in_cb)
            s_out = sd.OutputStream(device=dev_out, samplerate=SR, channels=2, dtype="float32",
                                    blocksize=BLOCK, latency="low", callback=out_cb,
                                    extra_settings=wasapi)
            s_in.start()
            s_out.start()
        except Exception:
            self.stop()
            raise
        self._streams = [s_in, s_out]
        self.dev_in, self.dev_out = dev_in, dev_out

    def _step(self, item, q_in):
        """One captured block through the engine into the output buffer (worker thread)."""
        d, t_arrived = item
        if q_in.qsize() * BLOCK > self.max_behind * SR:
            # far behind on processing: skip to the newest block. The engine is told the skipped
            # audio's length (like lost capture audio), so its place in the song stays right
            skipped = [item]
            while True:
                try:
                    skipped.append(q_in.get_nowait())
                except queue.Empty:
                    break
            d, t_arrived = skipped.pop()
            n = 0
            for d_old, t_old in skipped:
                n += len(d_old)
                self._feed_gaps(len(d_old), t_old)
                rec = self.recorder
                if rec is not None:
                    rec.put(d_old, np.zeros_like(d_old))
            self.eng.skip(n)
            self.catchups += 1
            self.log(f"fell {n / SR:.2f} s behind processing: skipped it to catch up")
        try:
            out = self.eng.process(d)
        except Exception:                      # noqa: BLE001 - never go silent mid-race
            self.errors += 1
            if self.errors <= 3:
                self.log("ERROR in the audio engine (passing the game audio through):\n"
                         + traceback.format_exc())
            out = d
        self.fifo.write(d if self.bypass else out)
        if self.fifo.level() > self.max_behind * SR:
            # far behind on playing (a burst after a stall): jump to the newest output
            skip = self.fifo.jump()
            self.catchups += 1
            self.log(f"output fell {(skip + self.fifo.target) / SR:.2f} s behind: skipped {skip / SR:.2f} s "
                     f"to catch up")
        rec = self.recorder
        if rec is not None:
            rec.put(d, out)
        self._feed_gaps(len(d), t_arrived)

    def test_tone(self, seconds=1.2, freq=440.0, level=0.15):
        """Play a short beep on the output (on top of whatever plays), to check the routing."""
        t = np.arange(int(seconds * SR)) / SR
        env = np.minimum(1.0, np.minimum(t, seconds - t) / 0.05)        # 50 ms fade in/out
        x = (level * env * np.sin(2 * np.pi * freq * t)).astype(np.float32)
        self._tone = (np.stack([x, x], axis=1), 0)

    def _feed_gaps(self, n, t_arrived):
        # capture audio Windows threw away (callback ran too late): keep the timeline in step
        lost, ago = self.gaps.feed(n, t_arrived)
        if lost and self.fill:
            self.eng.skip(lost, ago)

    def stop(self):
        self.running = False
        for s in self._streams:
            try:
                s.stop()
                s.close()
            except Exception:                          # noqa: BLE001
                pass
        self._streams = []
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
