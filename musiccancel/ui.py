"""Desktop UI: a small dashboard (silencer, swap songs, volume, capture devices) and a map of
Mario Kart World where each track opens its swap-song settings. Plain Windows controls (tkinter).

Run with scripts/ui.py (or "Start Music Canceller.bat").
"""
import os
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from . import cachecleanup, overlay
from . import swapconfig as sc
from .audio_io import LiveSession, find_device, list_devices, raise_priority
from .engine import Engine, MatcherThread
from .refs import FREE_ROAM, is_cached, list_library, load_library
from .tuning import TUNE_DIR

ICON_DIR = os.path.join("Icons", "Track_Icons")
BLANK_MAP = os.path.join("Icons", "mkworldmap_blank.jpg")
MAP_SCALE = 1.75            # blank map (447 x 405) shown this much bigger
ICON_SCALE = 0.172          # track icon file -> blank map (see plan.txt)
LOG_PATH = os.path.join("data", "live.log")
AUDIO_TYPES = [("Audio files", "*.mp3 *.flac *.wav *.ogg *.opus *.m4a *.aac *.webm"), ("All files", "*.*")]

# (course name in the music library, shown name, icon file, x, y on the blank map; plan.txt)
TRACKS = [
    ("Acorn Heights", "Acorn Heights", "Acorn_Heights", 222.7, 44.7),
    ("Boo Cinema", "Boo Cinema", "Boo_Cinema", 285.9, 69.4),
    ("Dry Bones Burnout", "Dry Bones Burnout", "Dry_Bones_Burnout", 169.2, 72.1),
    ("Bowser's Castle", "Bowser's Castle", "Bowsers_Castle", 117.5, 74.1),
    ("Starview Peak", "Starview Peak", "Starview_Peak", 332.9, 95.5),
    ("Mario Circuit", "Mario Circuit", "Mario_Circuit", 226.1, 110.4),
    ("Airship Fortress", "Airship Fortress", "Airship_Fortress", 61.7, 128.8),
    ("Sky-High Sundae", "Sky-High Sundae", "Sky-High_Sundae", 384.4, 139.5),
    ("Toad's Factory", "Toad's Factory", "Toads_Factory", 173.0, 140.6),
    ("Dandelion Depths", "Dandelion Depths", "Dandelion_Depths", 278.9, 147.6),
    ("Moo Moo Meadows", "Moo Moo Meadows", "Moo_Moo_Meadows", 223.8, 168.5),
    ("Wario Stadium", "Wario Stadium", "Wario_Stadium", 114.1, 172.8),
    ("DK Pass", "DK Pass", "DK_Pass", 330.6, 173.2),
    ("Shy Guy Bazaar", "Shy Guy Bazaar", "Shy_Guy_Bazaar", 53.5, 201.4),
    ("Choco Mountain", "Choco Mountain", "Choco_Mountain", 167.6, 206.8),
    ("Cheep Cheep Falls", "Cheep Cheep Falls", "Cheep_Cheep_Falls", 282.8, 208.4),
    ("Wario Shipyard", "Wario Shipyard", "Wario_Shipyard", 389.3, 217.2),
    ("Peach Stadium", "Peach Stadium", "Peach_Stadium", 223.8, 230.8),
    ("Mario Bros. Circuit", "Mario Bros. Circuit", "Mario_Bros_Circuit", 100.0, 239.0),
    ("Salty Salty Speedway", "Salty Salty Speedway", "Salty_Salty_Speedway", 335.6, 243.8),
    ("Faraway Oasis", "Faraway Oasis", "Faraway_Oasis", 273.7, 276.0),
    ("Peach Beach", "Peach Beach", "Peach_Beach", 385.7, 276.6),
    ("Desert Hills", "Desert Hills", "Desert_Hills", 49.7, 279.8),
    ("Crown City", "Crown City", "Crown_City", 167.8, 282.8),
    ("Whistlestop Summit", "Whistlestop Summit", "Whistlestop_Summit", 103.2, 320.2),
    ("Koopa Troopa Beach", "Koopa Troopa Beach", "Koopa_Troopa_Beach", 223.4, 320.4),
    ("Great _ Block Ruins", "Great ? Block Ruins", "Great_Question_Block_Ruins", 348.1, 324.0),
    ("DK Spaceport", "DK Spaceport", "DK_Spaceport", 174.6, 337.4),
    ("Dino Dino Jungle", "Dino Dino Jungle", "Dino_Dino_Jungle", 291.6, 346.9),
    ("Rainbow Road", "Rainbow Road", "Rainbow_Road", 223.6, 279.4),
]
MENU_GROUP = "Title Theme"
SMALLER_ICON = {"Rainbow Road": 0.5}      # its icon file is drawn twice as big as the others
HOVER_HELP = "Click a track to choose its music."
# map / menu status dots: swap music set, game music removed (no swap), no game music file yet
STATUS_COLOR = {"swap": "#2bb24c", "silence": "#9a9a9a", "off": "#d93b3b", "none": "#d93b3b"}
STATUS_TEXT = {"swap": "swap music set", "silence": "game music removed, no swap",
               "off": "music cancelling turned off", "none": "no game music file yet"}
# SNES tracks from the update share a map spot (and icon) with a Mario Kart World track:
# clicking that icon offers both. (course name in the music library, shown name)
NOW_PLAYING = os.path.join("SwapOuts", "1_Current Song.txt")

SHARED = {
    "Boo Cinema": [("Ghost Valley", "SNES Ghost Valley")],
    "Mario Circuit": [("SNES Mario Circuit", "SNES Mario Circuit")],
    "Choco Mountain": [("Choco Island", "SNES Choco Island")],
    "Koopa Troopa Beach": [("Koopa Beach", "SNES Koopa Beach")],
    "Sky-High Sundae": [("Vanilla Lake", "SNES Vanilla Lake")],
}


def work_area(x, y):
    """(left, top, right, bottom) of the usable area (without the taskbar) of the monitor
    containing screen point (x, y)."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]
        try:
            u32 = ctypes.windll.user32
            u32.MonitorFromPoint.restype = ctypes.c_void_p
            u32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
            u32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(MONITORINFO)]
            mon = u32.MonitorFromPoint(wintypes.POINT(x, y), 2)          # MONITOR_DEFAULTTONEAREST
            info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
            if u32.GetMonitorInfoW(mon, ctypes.byref(info)):
                r = info.rcWork
                return r.left, r.top, r.right, r.bottom
        except (OSError, AttributeError):
            pass
    return None


def place_near_pointer(win):
    """Show a new window where the mouse is (i.e. at the button that opened it): title bar just
    above the pointer, centered on it, kept inside that monitor's work area."""
    win.update_idletasks()
    w, h = win.winfo_reqwidth(), win.winfo_reqheight()
    px, py = win.winfo_pointerxy()
    area = work_area(px, py) or (0, 0, win.winfo_screenwidth(), win.winfo_screenheight())
    frame_w, frame_h = w + 16, h + 39                  # Windows border + title bar
    x = min(max(area[0], px - frame_w // 2), area[2] - frame_w)
    y = min(max(area[1], py - 15), area[3] - frame_h)
    win.geometry(f"+{max(area[0], x)}+{max(area[1], y)}")
    win.deiconify()


def short_label(group, name):
    """Row label for a song of a course: 'Boo Cinema (Inside the Screen)' -> 'Inside the Screen'."""
    if group == MENU_GROUP:
        return "Menu music"
    rest = name[len(group):].strip()
    if rest.startswith("(") and rest.endswith(")"):
        rest = rest[1:-1]
    return rest or "Track music"


class App:
    def __init__(self, root):
        self.root = root
        root.title("Music Canceller")
        root.resizable(False, False)
        style = ttk.Style()
        if "vista" in style.theme_names():
            style.theme_use("vista")
        os.makedirs("data", exist_ok=True)
        self.log_file = open(LOG_PATH, "a", encoding="utf-8")
        self.msgs = queue.Queue()            # background threads -> UI thread
        self.eng = self.sess = self.mt = None
        self.cues, self.cfg, self.layout = [], dict(sc.DEFAULTS), {}
        self.map_win = None
        self._save_job = None
        self._now_playing = None     # last swap song written to NOW_PLAYING
        self.loading = None          # LoadingWindow while starting up
        self.overlay = None
        self._next_scan = 0.0        # next look for new song files
        self._ignored_new = set()    # new songs the user chose not to restart for
        self._asking = False
        self._build_dashboard()
        self._restore_position()
        root.protocol("WM_DELETE_WINDOW", self.quit)
        threading.Thread(target=self._load, daemon=True).start()
        root.after(200, self._tick)

    # --- background work ------------------------------------------------------
    def log(self, msg):
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        try:
            self.log_file.write(line + "\n")
            self.log_file.flush()
        except (OSError, ValueError):
            pass

    def _load(self):
        try:
            raise_priority(self.log)
            try:                                     # leftovers of removed / renamed files
                cachecleanup.clean(self.log)
            except Exception as e:                   # noqa: BLE001 - never stop the start-up
                self.log(f"cache cleanup failed: {e!r}")
            self.msgs.put(("status", "Loading songs..."))
            skip = self._skip()
            items = list_library(skip=skip)
            try:
                with open(sc.CONFIG_PATH, encoding="utf-8") as f:
                    plan = sc.plan_all(items, __import__("json").load(f))
            except (OSError, ValueError):
                plan = []                            # first run: swaps get set up from scratch
            self.msgs.put(("plan", ([(n, is_cached(p)) for _, p, n in items], plan)))
            cues = load_library(log=self.log, skip=skip,
                                progress=lambda i, n, name, cached: self.msgs.put(("song", (i, name, cached))))
            self.msgs.put(("song", (len(items), "", True)))
            cfg = sc.load_config(cues)
            eng = Engine(cues, log=self.log, tune_dir=TUNE_DIR)
            mt = MatcherThread(eng)
            eng.dispatch = mt.submit
            mt.start()
            self.msgs.put(("status", "Loading swap songs..."))
            eng.swaps = sc.build_all(cues, cfg, self.log,
                                     progress=lambda g, job: self.msgs.put(("swap", (g, job))))
            eng.swap_on = cfg["swap_on"]
            eng.swap_volume = cfg["swap_volume"] / 100
            sess = LiveSession(eng, log=self.log)
            sess.bypass = not cfg["silencer"]
            self.msgs.put(("loaded", (cues, cfg, eng, mt, sess)))
        except Exception as e:                       # noqa: BLE001
            self.log(f"ERROR while loading: {e!r}")
            self.msgs.put(("status", f"Error while loading: {e}"))

    def _tick(self):
        try:
            while True:
                kind, val = self.msgs.get_nowait()
                if kind == "status":
                    self.status.set(val)
                elif kind in ("plan", "song", "swap"):
                    if self.loading is None:
                        self.loading = LoadingWindow(self.root)
                    self.loading.update(kind, val)
                elif kind == "loaded":
                    if self.loading is not None:
                        self.loading.close()
                        self.loading = None
                    self._on_loaded(*val)
                elif kind == "track_ready":
                    group, swaps = val
                    self._install_track(group, swaps)
        except queue.Empty:
            pass
        if self.sess is not None:
            self._update_status()
            if time.time() > self._next_scan:
                self._next_scan = time.time() + 5
                self._check_new_songs()
        self.root.after(500, self._tick)

    def _on_loaded(self, cues, cfg, eng, mt, sess):
        self.cues, self.cfg, self.eng, self.mt, self.sess = cues, cfg, eng, mt, sess
        self.layout = sc.track_layout(cues)
        self.overlay = overlay.start(NOW_PLAYING, self.log)
        self._update_disabled()
        self.v_silencer.set(cfg["silencer"])
        self.v_swap.set(cfg["swap_on"])
        self.v_cleanup.set(cfg.get("extra_cleanup", True))
        self.v_intros.set(cfg.get("intros_on", True))
        self.v_roam.set(cfg.get("freeroam_on", True))
        self._on_cleanup(save=False)
        self.v_volume.set(cfg["swap_volume"])
        for w in self.controls:
            w.state(["!disabled"])
        self.start_audio()

    def start_audio(self):
        dev_in = find_device(self.cfg["input"], "input")
        dev_out = find_device(self.cfg["output"], "output")
        self.devices.set(f"{self.cfg['input'] or '(none)'}  →  {self.cfg['output'] or '(none)'}")
        if dev_in is None or dev_out is None:
            self.sess.stop()
            missing = "capture card" if dev_in is None else "output device"
            self.status.set(f"The {missing} wasn't found - open Capture settings")
            return
        try:
            self.sess.start(dev_in, dev_out)
            self.log(f"audio: {self.cfg['input']} -> {self.cfg['output']}")
        except Exception as e:                       # noqa: BLE001
            self.log(f"ERROR starting audio: {e!r}")
            self.status.set(f"Couldn't start the audio: {e}")

    def _update_status(self):
        eng, sess = self.eng, self.sess
        if not sess.running:
            return
        playing = [n for n, tr in eng.trackers.items() if tr.locked and tr.gate]
        heard = [n for n, tr in eng.trackers.items() if tr.locked and not tr.armed]
        if sess.bypass:
            text = "Silencer off - game music plays"
        elif playing and playing[0] in eng.disabled:
            text = f"Keeping the game music: {playing[0]} (cancelling is off for this track)"
        elif playing:
            text = f"Removing: {playing[0]}"
            if eng.swap_on and playing[0] in eng.swaps:
                text += f"  (playing {os.path.basename(eng.swaps[playing[0]].path)})"
        elif heard:
            text = f"Listening ({heard[0]})"
        else:
            text = "Listening - no game music detected"
        self.status.set(text)
        if playing and eng.swap_on and playing[0] in eng.swaps and playing[0] not in eng.disabled:
            sw = eng.swaps[playing[0]]
            self._write_now_playing(getattr(sw, "source", sw.path))
        self.details.set(f"lost audio {sess.gaps.gaps}x   underruns {sess.fifo.underruns}   "
                         f"matcher {self.mt.busy_ms:.0f} ms"
                         + (f"   errors {sess.errors}" if sess.errors else ""))

    def _write_now_playing(self, path):
        """SwapOuts/1_Current Song.txt = the swap song now playing (e.g. for an OBS text source),
        rewritten only when it changes. In the file name "-" becomes a new line and "_" a "?"
        (Windows file names can't contain "?": "Great _ Block Ruins")."""
        name = os.path.splitext(os.path.basename(path))[0]
        if name == self._now_playing:
            return
        self._now_playing = name
        lines = [part.strip() for part in name.replace("_", "?").split("-")]
        text = "\n".join(line for line in lines if line)
        try:
            tmp = NOW_PLAYING + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, NOW_PLAYING)
        except OSError as e:
            self.log(f"couldn't write {NOW_PLAYING}: {e}")

    # --- dashboard --------------------------------------------------------------
    def _build_dashboard(self):
        f = ttk.Frame(self.root, padding=12)
        f.grid(sticky="nsew")
        self.status = tk.StringVar(value="Starting...")
        self.details = tk.StringVar(value="")
        self.devices = tk.StringVar(value="")
        self.v_silencer = tk.BooleanVar(value=True)
        self.v_swap = tk.BooleanVar(value=False)
        self.v_volume = tk.DoubleVar(value=156)

        ttk.Label(f, textvariable=self.status, width=58).grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Separator(f).grid(row=1, column=0, columnspan=3, sticky="ew", pady=8)
        c1 = ttk.Checkbutton(f, text="Silencer (remove the game music)", variable=self.v_silencer,
                             command=self._on_silencer)
        c1.grid(row=2, column=0, columnspan=3, sticky="w", pady=2)
        c2 = ttk.Checkbutton(f, text="Swap songs", variable=self.v_swap, command=self._on_swap)
        c2.grid(row=3, column=0, sticky="w", pady=2)
        b1 = ttk.Button(f, text="Configure...", command=self.open_map)
        b1.grid(row=3, column=2, sticky="e")
        ttk.Label(f, text="Swap songs volume").grid(row=4, column=0, sticky="w", pady=(6, 2))
        s1 = ttk.Scale(f, from_=0, to=300, variable=self.v_volume, command=self._on_volume, length=220)
        s1.grid(row=4, column=1, sticky="ew", pady=(6, 2))
        self.vol_label = ttk.Label(f, text="156%", width=6)
        self.vol_label.grid(row=4, column=2, sticky="e")
        ttk.Separator(f).grid(row=5, column=0, columnspan=3, sticky="ew", pady=8)
        b2 = ttk.Button(f, text="Capture settings...", command=self.open_capture)
        b2.grid(row=6, column=0, sticky="w")
        ttk.Label(f, textvariable=self.devices).grid(row=6, column=1, columnspan=2, sticky="w", padx=8)
        ttk.Label(f, textvariable=self.details, foreground="#555555").grid(
            row=7, column=0, columnspan=3, sticky="w", pady=(8, 0))
        self.v_record = tk.BooleanVar(value=False)
        c3 = ttk.Checkbutton(f, text="Record what the canceller hears (for troubleshooting)",
                             variable=self.v_record, command=self._on_record)
        c3.grid(row=8, column=0, columnspan=3, sticky="w", pady=(8, 0))
        self.v_cleanup = tk.BooleanVar(value=True)
        c4 = ttk.Checkbutton(f, text="Extra cleanup (new - turns down leftover music)",
                             variable=self.v_cleanup, command=self._on_cleanup)
        c4.grid(row=9, column=0, columnspan=3, sticky="w", pady=(4, 0))
        self.v_intros = tk.BooleanVar(value=True)
        c5 = ttk.Checkbutton(f, text="Intro music (FlacFiles/Intros)",
                             variable=self.v_intros, command=self._on_intros)
        c5.grid(row=10, column=0, columnspan=3, sticky="w", pady=(4, 0))
        self.v_roam = tk.BooleanVar(value=True)
        c6 = ttk.Checkbutton(f, text="Free roam music (FlacFiles/FreeRoam)",
                             variable=self.v_roam, command=self._on_roam)
        c6.grid(row=11, column=0, columnspan=3, sticky="w", pady=(4, 0))
        self.controls = [c1, c2, b1, s1, b2, c3, c4, c5, c6]
        for w in self.controls:
            w.state(["disabled"])

    def _on_silencer(self):
        self.cfg["silencer"] = self.v_silencer.get()
        self.sess.bypass = not self.cfg["silencer"]
        self.save_later()

    def _on_swap(self):
        self.cfg["swap_on"] = self.eng.swap_on = self.v_swap.get()
        self.save_later()

    def _on_cleanup(self, save=True):
        on = self.v_cleanup.get()
        self.cfg["extra_cleanup"] = on
        self.eng.suppress_on = on
        if save:
            self.save_later()

    def _on_intros(self):
        self.cfg["intros_on"] = self.v_intros.get()
        sc.save_config(self.cfg)
        self._ask_restart("Intro music is loaded when the app starts.")

    def _on_roam(self):
        self.cfg["freeroam_on"] = self.v_roam.get()
        sc.save_config(self.cfg)
        self._ask_restart("Free roam music is loaded when the app starts.")

    @staticmethod
    def _skip():
        """Song categories (FlacFiles/<Category>/) switched off in the settings."""
        return tuple(cat for cat, key in (("Intros", "intros_on"), (FREE_ROAM, "freeroam_on"))
                     if not sc.peek(key, True))

    def _check_new_songs(self):
        """New FLACs in FlacFiles while running: they only load at startup, so offer a restart."""
        if self._asking or not self.cues:
            return
        loaded = {c.path for c in self.cues}
        new = {(p, n) for _, p, n in list_library(skip=self._skip())} - self._ignored_new
        new = {(p, n) for p, n in new if p not in loaded}
        if new:
            names = sorted(n for _, n in new)
            shown = "\n".join(names[:8]) + (f"\n... and {len(names) - 8} more" if len(names) > 8 else "")
            if not self._ask_restart(f"New song{'s' if len(names) > 1 else ''} found:\n\n{shown}\n\n"
                                     "Songs are loaded when the app starts."):
                self._ignored_new |= new

    def _ask_restart(self, why):
        self._asking = True
        try:
            if messagebox.askyesno("Restart needed", why + "\n\nRestart the Music Canceller now?",
                                   parent=self.root):
                self.restart()
                return True
            return False
        finally:
            self._asking = False

    def restart(self):
        """Close everything (audio devices, overlay port) and start a fresh copy of the app."""
        self.log("restarting")
        self._shutdown()
        subprocess.Popen([sys.executable, os.path.abspath(sys.argv[0])], cwd=os.getcwd())
        self.root.destroy()

    def _on_volume(self, _=None):
        v = round(self.v_volume.get())
        self.vol_label.config(text=f"{v}%")
        if self.eng is not None:
            self.eng.swap_volume = v / 100
            self.cfg["swap_volume"] = v
            self.save_later()

    def _on_record(self):
        from .audio_io import Recorder
        if self.v_record.get():
            self.sess.recorder = Recorder()
            self.log(f"recording to {self.sess.recorder.paths[0]} / _out")
        else:
            rec, self.sess.recorder = self.sess.recorder, None
            if rec is not None:
                rec.close()
                self.log(f"recording saved: {rec.paths[0]}")
                messagebox.showinfo("Recording saved", "Saved in data/recordings/:\n\n"
                                    + "\n".join(os.path.basename(p) for p in rec.paths), parent=self.root)

    def save_later(self):
        """Save the settings shortly (sliders fire many changes while dragged)."""
        if self._save_job is not None:
            self.root.after_cancel(self._save_job)
        self._save_job = self.root.after(500, lambda: sc.save_config(self.cfg))

    # --- capture settings ---------------------------------------------------------
    def open_capture(self):
        win = tk.Toplevel(self.root)
        win.withdraw()                               # shown by place_near_pointer, no flash
        win.title("Capture settings")
        win.resizable(False, False)
        win.transient(self.root)
        f = ttk.Frame(win, padding=12)
        f.grid()
        ins = [n for _, n in list_devices("input")]
        outs = [n for _, n in list_devices("output")]

        def pick(names, saved):
            return next((n for n in names if saved and saved.lower() in n.lower()), "")

        v_in, v_out = tk.StringVar(value=pick(ins, self.cfg["input"])), tk.StringVar(value=pick(outs, self.cfg["output"]))
        ttk.Label(f, text="Capture card (game audio in)").grid(row=0, column=0, sticky="w")
        ttk.Combobox(f, textvariable=v_in, values=ins, state="readonly", width=60).grid(row=1, column=0, pady=(2, 10))
        ttk.Label(f, text="Output (where you hear it)").grid(row=2, column=0, sticky="w")
        ttk.Combobox(f, textvariable=v_out, values=outs, state="readonly", width=60).grid(row=3, column=0, pady=(2, 10))
        bf = ttk.Frame(f)
        bf.grid(row=4, column=0, sticky="e")

        def apply():
            if not v_in.get() or not v_out.get():
                messagebox.showwarning("Capture settings", "Pick both devices.", parent=win)
                return
            self.cfg["input"], self.cfg["output"] = v_in.get(), v_out.get()
            sc.save_config(self.cfg)
            win.destroy()
            self.start_audio()

        ttk.Button(bf, text="Apply", command=apply).grid(row=0, column=0, padx=4)
        ttk.Button(bf, text="Cancel", command=win.destroy).grid(row=0, column=1)
        place_near_pointer(win)
        win.grab_set()

    # --- map / track settings -------------------------------------------------------
    def open_map(self):
        if self.map_win is not None and self.map_win.win.winfo_exists():
            self.map_win.win.lift()
            return
        self.map_win = MapWindow(self)

    def track_configured(self, group):
        t = self.cfg["tracks"].get(group, {})
        return any(s.get("file") for s in t.get("songs", {}).values()) or bool(
            t.get("final_custom") and t.get("final_file"))

    def silenced(self, group):
        """Whether this track's game music gets removed (its per-track switch, on by default)."""
        return self.cfg["tracks"].get(group, {}).get("silence", True)

    def _update_disabled(self):
        """Tell the engine which songs to leave alone (tracks with cancelling switched off)."""
        off = set()
        for group, lay in self.layout.items():
            if not self.silenced(group):
                off |= set(lay["songs"]) | {f for f, _ in lay["finals"]}
        if self.eng is not None:
            self.eng.disabled = off

    def apply_track(self, group, t):
        """Save one course's settings and rebuild its swap songs in the background."""
        self.cfg["tracks"][group] = t
        sc.save_config(self.cfg)
        self._update_disabled()
        self.status.set(f"Updating {group}...")
        by_name = {c.name: c for c in self.cues}

        def work():
            try:
                swaps = sc.build_track(group, by_name, self.layout, t, self.log)
            except Exception as e:                   # noqa: BLE001
                self.log(f"ERROR updating {group}: {e!r}")
                swaps = {}
            self.msgs.put(("track_ready", (group, swaps)))

        threading.Thread(target=work, daemon=True).start()

    def _install_track(self, group, swaps):
        names = set(self.layout.get(group, {}).get("songs", [])) | {
            f for f, _ in self.layout.get(group, {}).get("finals", [])}
        new = {k: v for k, v in self.eng.swaps.items() if k not in names}
        new.update(swaps)
        self.eng.swaps = new                         # the audio thread picks it up next block
        self.log(f"{group}: {len(swaps)} swap song(s) active")
        if not self.sess.running:                    # (otherwise the status line refreshes itself)
            self.status.set(f"{group} updated")
        if self.map_win is not None and self.map_win.win.winfo_exists():
            self.map_win.refresh_marks()

    def quit(self):
        try:
            self._shutdown()
        finally:
            self.root.destroy()

    def _restore_position(self):
        """Put the window back where it was last time (kept on a screen that still exists)."""
        pos = sc.peek("window_pos")
        if not (isinstance(pos, list) and len(pos) == 2):
            return
        x, y = int(pos[0]), int(pos[1])
        area = work_area(x + 40, y + 15)             # the nearest monitor's usable area
        if area:
            x = min(max(area[0], x), area[2] - 160)
            y = min(max(area[1], y), area[3] - 80)
        self.root.geometry(f"+{x}+{y}")

    def _window_pos(self):
        m = re.search(r"([+-]-?\d+)([+-]-?\d+)$", self.root.geometry())     # "WxH+X+Y"
        return [int(m.group(1).replace("+-", "-").lstrip("+")), int(m.group(2).replace("+-", "-").lstrip("+"))] if m else None

    def _shutdown(self):
        pos = self._window_pos()
        if pos is not None:
            self.cfg["window_pos"] = pos
            if self.eng is None:                     # closed while loading: the settings aren't loaded
                sc.set_value("window_pos", pos)
        if self.overlay is not None:
            self.overlay.shutdown()
            self.overlay.server_close()
            self.overlay = None
        if self.sess is not None:
            self.sess.stop()
            if self.sess.recorder is not None:
                self.sess.recorder.close()
        if self.eng is not None:
            self.eng.save_tuning()
            sc.save_config(self.cfg)


class LoadingWindow:
    """Startup progress: which song / swap song is being set up, how many come from the cache,
    and an estimate of the time left (expected cost per step, corrected by how fast it's going)."""

    def __init__(self, root):
        self.win = tk.Toplevel(root)
        self.win.title("Loading Music Canceller")
        self.win.resizable(False, False)
        self.win.transient(root)
        self.win.protocol("WM_DELETE_WINDOW", lambda: None)     # closes itself when done
        f = ttk.Frame(self.win, padding=14)
        f.grid()
        self.step, self.item, self.stats, self.eta = (tk.StringVar() for _ in range(4))
        ttk.Label(f, textvariable=self.step, font=("Segoe UI", 10, "bold")).grid(sticky="w")
        ttk.Label(f, textvariable=self.item, width=60).grid(sticky="w", pady=(4, 8))
        self.bar = ttk.Progressbar(f, length=420, maximum=1000)
        self.bar.grid(sticky="ew")
        ttk.Label(f, textvariable=self.stats, foreground="#555555").grid(sticky="w", pady=(8, 0))
        ttk.Label(f, textvariable=self.eta).grid(sticky="w", pady=(2, 0))
        self.songs, self.plan = [], []          # [(name, cached)], [(group, job, cost)]
        self.song_cost, self.swap_cost = [], []
        self.done_songs = self.done_swaps = 0
        self.t0 = time.time()
        self.step.set("Getting ready...")
        root.update_idletasks()                      # on top of the dashboard, wherever that is
        self.win.geometry(f"+{root.winfo_rootx() + 20}+{root.winfo_rooty() + 20}")

    def update(self, kind, val):
        if kind == "plan":
            self.songs, self.plan = val
            self.song_cost = [sc.COST_SONG_CACHED if c else sc.COST_SONG_NEW for _, c in self.songs]
            self.swap_cost = [c for *_, c in self.plan]
            self.t0 = time.time()
        elif kind == "song":
            i, name, cached = val
            self.done_songs = i
            if name:
                self.step.set(f"Step 1 of 2: loading songs ({i + 1} / {len(self.songs)})")
                self.item.set(name + ("   (from cache)" if cached else "   (analyzing - first time, slower)"))
        elif kind == "swap":                    # a swap is starting: the ones before it are done
            group, job = val
            name, src, _, rend = job
            self.done_songs = len(self.songs)
            self.done_swaps += 1
            self.step.set(f"Step 2 of 2: setting up swap songs ({self.done_swaps} / {max(len(self.plan), self.done_swaps)})")
            what = "making the final-lap version of " if rend else ""
            self.item.set(f"{name}  <-  {what}{os.path.basename(src)}")
        total = sum(self.song_cost) + sum(self.swap_cost)
        done = sum(self.song_cost[:self.done_songs]) + sum(self.swap_cost[:max(0, self.done_swaps - 1)])
        new_songs = sum(not c for _, c in self.songs)
        slow_swaps = sum(c > sc.COST_SWAP_CACHED * 2 for c in self.swap_cost)
        self.stats.set(f"Songs: {len(self.songs) - new_songs} from cache, {new_songs} new   |   "
                       f"Swap songs: {len(self.plan) - slow_swaps} ready, {slow_swaps} to set up")
        self.bar["value"] = 1000 * done / total if total else 0
        elapsed = time.time() - self.t0
        speed = elapsed / done if done > 0.5 else 1.0      # real seconds per estimated second
        left = max(0.0, (total - done) * min(max(speed, 0.3), 3.0))
        self.eta.set("Almost ready..." if left < 1.5 else
                     f"About {int(left // 60)} min {int(left % 60):02d} s left" if left >= 60 else
                     f"About {int(left)} s left")
        self.win.update_idletasks()

    def close(self):
        self.win.destroy()


class MapWindow:
    """The world map; click a track to choose its music."""

    def __init__(self, app):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.withdraw()
        self.win.title("Swap songs - pick a track")
        self.win.resizable(False, False)
        f = ttk.Frame(self.win, padding=8)
        f.grid()
        bg = Image.open(BLANK_MAP).convert("RGB")
        w, h = round(bg.width * MAP_SCALE), round(bg.height * MAP_SCALE)
        self.bg = ImageTk.PhotoImage(bg.resize((w, h), Image.LANCZOS))
        self.canvas = tk.Canvas(f, width=w, height=h, highlightthickness=0)
        self.canvas.grid(row=0, column=0, columnspan=3)
        self.canvas.create_image(0, 0, image=self.bg, anchor="nw")
        self.images, self.boxes, self.items = [], {}, []
        for group, shown, icon, x, y in TRACKS:
            im = Image.open(os.path.join(ICON_DIR, f"MKWorld_Icon_{icon}.webp")).convert("RGBA")
            bb = im.getchannel("A").point(lambda a: 255 if a > 128 else 0).getbbox()
            s = ICON_SCALE * MAP_SCALE * SMALLER_ICON.get(group, 1.0)
            ph = ImageTk.PhotoImage(im.resize((max(1, round(im.width * s)), max(1, round(im.height * s))), Image.LANCZOS))
            self.images.append(ph)
            cx, cy = x * MAP_SCALE, y * MAP_SCALE
            ox, oy = (bb[0] + bb[2]) / 2 * s, (bb[1] + bb[3]) / 2 * s
            self.canvas.create_image(cx - ox, cy - oy, image=ph, anchor="nw")
            box = (cx - (bb[2] - bb[0]) / 2 * s - 2, cy - (bb[3] - bb[1]) / 2 * s - 2,
                   cx + (bb[2] - bb[0]) / 2 * s + 2, cy + (bb[3] - bb[1]) / 2 * s + 2)
            hl = self.canvas.create_rectangle(*box, outline="#ffd400", width=2, state="hidden")
            self.boxes[group] = (box, None)
            self.items.append((group, shown, box, hl, (cx, cy)))
        # hover / click by hit-testing the mouse position ourselves: per-item <Enter>/<Leave>
        # bindings fed back on themselves (showing the highlight or changing the cursor fired
        # them again) and flooded the window with ~10,000 events a second -> "Not Responding"
        self.cur = None
        self.canvas.bind("<Motion>", lambda e: self._set_hover(self._hit(e.x, e.y)))
        self.canvas.bind("<Leave>", lambda e: self._set_hover(None))
        self.canvas.bind("<Button-1>", self._click)
        self.hover = tk.StringVar(value=HOVER_HELP)
        ttk.Label(f, textvariable=self.hover).grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.dot_img = {k: self._dot_image(c) for k, c in STATUS_COLOR.items()}
        legend = tk.Canvas(f, height=20, highlightthickness=0,
                           bg=ttk.Style().lookup("TFrame", "background") or "SystemButtonFace")
        legend.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        x = 8
        for k, text in (("swap", STATUS_TEXT["swap"]), ("silence", STATUS_TEXT["silence"]),
                        ("off", "game music kept (turned off, or no music file)")):
            self._draw_dot(legend, x, 10, STATUS_COLOR[k])
            t = legend.create_text(x + 10, 10, text=text, anchor="w")
            x = legend.bbox(t)[2] + 18
        self._draw_more(legend, x + 8, 10)
        legend.create_text(x + 22, 10, text="more tracks here (click for the list)", anchor="w")
        ttk.Button(f, text="Menu music...", command=lambda: self.open_track(MENU_GROUP, "Menu music")).grid(
            row=1, column=1, sticky="e", pady=(6, 0), padx=4)
        ttk.Button(f, text="Close", command=self.win.destroy).grid(row=1, column=2, sticky="e", pady=(6, 0))
        self.refresh_marks()
        place_near_pointer(self.win)

    def status(self, group):
        """'off' (cancelling switched off), 'swap' (swap music set), 'silence' (game music removed,
        no swap) or 'none' (no FLAC)."""
        if group not in self.app.layout:
            return "none"
        if not self.app.silenced(group):
            return "off"
        return "swap" if self.app.track_configured(group) else "silence"

    def icon_status(self, group):
        """The best status among the tracks behind one icon."""
        found = {self.status(g) for g, _ in self.choices(group, "")}
        return next(k for k in ("swap", "silence", "off", "none") if k in found or k == "none")

    @staticmethod
    def _draw_dot(canvas, x, y, color, tags=()):
        canvas.create_oval(x - 6, y - 6, x + 6, y + 6, fill=color, outline="white", width=2, tags=tags)

    @staticmethod
    def _draw_more(canvas, x, y, tags=()):
        """'..' badge: three white dots on a dark pill (the icon has several tracks)."""
        canvas.create_oval(x - 12, y - 6, x - 0, y + 6, fill="#333333", outline="", tags=tags)
        canvas.create_oval(x + 0, y - 6, x + 12, y + 6, fill="#333333", outline="", tags=tags)
        canvas.create_rectangle(x - 6, y - 6, x + 6, y + 6, fill="#333333", outline="", tags=tags)
        for dx in (-6, 0, 6):
            canvas.create_oval(x + dx - 2, y - 2, x + dx + 2, y + 2, fill="white", outline="", tags=tags)

    @staticmethod
    def _dot_image(color, size=14):
        """A status dot for menu items (drawn large and scaled down: smooth edges)."""
        from PIL import ImageDraw
        big = Image.new("RGBA", (size * 4, size * 4), (0, 0, 0, 0))
        ImageDraw.Draw(big).ellipse((4, 4, size * 4 - 5, size * 4 - 5), fill=color, outline="white", width=6)
        return ImageTk.PhotoImage(big.resize((size, size), Image.LANCZOS))

    def refresh_marks(self):
        self.canvas.delete("mark")
        for group, (box, _) in self.boxes.items():
            self._draw_dot(self.canvas, box[2] - 4, box[3] - 4, STATUS_COLOR[self.icon_status(group)], ("mark",))
            if len(self.choices(group, "")) > 1:
                self._draw_more(self.canvas, box[0] + 14, box[3] - 4, ("mark",))

    def _hit(self, x, y):
        """The track icon under (x, y), if any (nearest center if two overlap)."""
        hits = [it for it in self.items if it[2][0] <= x <= it[2][2] and it[2][1] <= y <= it[2][3]]
        return min(hits, key=lambda it: (it[4][0] - x) ** 2 + (it[4][1] - y) ** 2) if hits else None

    def _set_hover(self, item):
        if item is self.cur:
            return                                   # only act when the hovered track changes
        if self.cur is not None:
            self.canvas.itemconfigure(self.cur[3], state="hidden")
        self.cur = item
        if item is None:
            self.canvas.configure(cursor="")
            self.hover.set(HOVER_HELP)
            return
        group, shown, _, hl, _ = item
        self.canvas.itemconfigure(hl, state="normal")
        self.canvas.configure(cursor="hand2")
        opts = self.choices(group, shown)
        self.hover.set(" / ".join(n for _, n in opts) + f"   ({STATUS_TEXT[self.icon_status(group)]})")

    def choices(self, group, shown):
        """The tracks behind one map icon: the course, its intro music, then any SNES track sharing
        its spot (each followed by its own intro, if loaded)."""
        opts = []
        for g, n in [(group, shown)] + SHARED.get(group, []):
            opts.append((g, n))
            if f"{g} (Intro)" in self.app.layout:
                opts.append((f"{g} (Intro)", f"{n} (Intro)"))
        return opts

    def _click(self, e):
        item = self._hit(e.x, e.y)
        if item is None:
            return
        opts = self.choices(item[0], item[1])
        if len(opts) == 1:
            self.open_track(*opts[0])
            return
        # several tracks share this spot: a small menu right at the click picks one
        menu = tk.Menu(self.win, tearoff=0)
        for g, n in opts:
            menu.add_command(label="  " + n, image=self.dot_img[self.status(g)], compound="left",
                             command=lambda g=g, n=n: self.open_track(g, n))
        try:
            menu.tk_popup(e.x_root, e.y_root)
        finally:
            menu.grab_release()

    def open_track(self, group, shown):
        TrackWindow(self.app, self.win, group, shown)


class TrackWindow:
    """One course's swap music: a file per song, volume, and the final-lap music."""

    def __init__(self, app, parent, group, shown):
        self.app, self.group = app, group
        lay = app.layout.get(group, {"songs": [], "finals": []})   # no music file: just the switch
        t = app.cfg["tracks"].get(group) or sc.new_track(group)
        self.win = tk.Toplevel(parent)
        self.win.withdraw()
        self.win.title(shown)
        self.win.resizable(False, False)
        self.win.transient(parent)
        f = ttk.Frame(self.win, padding=12)
        f.grid()
        row = 0

        # --- remove this track's music at all?
        sf = ttk.Frame(f)
        sf.grid(row=row, column=0, sticky="w", pady=(0, 8))
        self.v_silence = tk.BooleanVar(value=t.get("silence", True))
        ttk.Checkbutton(sf, text="Remove this track's game music", variable=self.v_silence,
                        command=self._silence_changed).grid(row=0, column=0, sticky="w")
        self.no_file = ttk.Label(sf, foreground="#c62828",
                                 text=f"   No music file for this track in FlacFiles/"
                                      f"{'Intros' if group.endswith('(Intro)') else 'Tracks'} - nothing to remove yet.")
        self.no_file.grid(row=0, column=1, sticky="w")
        self.has_file = group in app.layout
        self._silence_changed()
        row += 1
        if not lay["songs"]:
            self.song_vars, self.v_vol, self.has_final = {}, tk.DoubleVar(value=t.get("volume", 100)), False
            self._buttons(f, row + 1)
            return

        # --- the course's songs
        tf = ttk.LabelFrame(f, text="Track music" if group != MENU_GROUP else "Menu music", padding=8)
        tf.grid(row=row, column=0, sticky="ew")
        self.song_vars = {}
        for i, name in enumerate(lay["songs"]):
            s = t.get("songs", {}).get(name, {})
            v_file = tk.StringVar(value=s.get("file", ""))
            v_sync = tk.BooleanVar(value=s.get("sync", group in sc.PARODIES))
            label = short_label(group, name)
            if len(lay["songs"]) == 1:
                label = ("Menu music" if group == MENU_GROUP else
                         "Intro music" if group.endswith("(Intro)") else "Track music")
            elif label == "Track music" and any("(Lap " in n for n in lay["songs"]):
                label = "Lap 1"
            self._file_row(tf, i, label + ":", v_file, v_sync)
            self.song_vars[name] = (v_file, v_sync)
        row += 1

        vf = ttk.Frame(f)
        vf.grid(row=row, column=0, sticky="ew", pady=(8, 0))
        ttk.Label(vf, text="Volume").grid(row=0, column=0, sticky="w")
        self.v_vol = tk.DoubleVar(value=t.get("volume", 100))
        vol_label = ttk.Label(vf, text=f"{round(self.v_vol.get())}%", width=6)
        ttk.Scale(vf, from_=0, to=200, variable=self.v_vol, length=300,
                  command=lambda _: vol_label.config(text=f"{round(self.v_vol.get())}%")).grid(
            row=0, column=1, padx=8)
        vol_label.grid(row=0, column=2)
        row += 1

        # --- final lap
        self.has_final = bool(lay["finals"])
        if self.has_final:
            finals = [fn for fn, _ in lay["finals"]]
            title = "Final lap" if all(fn.endswith("(Final Lap)") for fn in finals) else \
                f"Final lap ({short_label(group, finals[0])})"
            ff = ttk.LabelFrame(f, text=title, padding=8)
            ff.grid(row=row, column=0, sticky="ew", pady=(10, 0))
            self.v_custom = tk.BooleanVar(value=t.get("final_custom", False))
            ttk.Checkbutton(ff, text="Custom final lap music", variable=self.v_custom,
                            command=self._custom_changed).grid(row=0, column=0, columnspan=5, sticky="w")
            self.v_ffile = tk.StringVar(value=t.get("final_file", ""))
            self.v_fsync = tk.BooleanVar(value=t.get("final_sync", group in sc.PARODIES))
            self.final_widgets = self._file_row(ff, 1, "Final lap music:", self.v_ffile, self.v_fsync)
            self.note = ttk.Label(ff, foreground="#555555",
                                  text="Not checked: the track music above is used, with this pitch and tempo.")
            self.note.grid(row=2, column=0, columnspan=5, sticky="w", pady=(2, 6))

            # pitch: slider (multiplier) + multiplier box + semitone box, all linked
            ttk.Label(ff, text="Pitch").grid(row=3, column=0, sticky="w")
            st0 = t.get("final_pitch", sc.FINAL_PITCH)
            self.v_pmult = tk.DoubleVar(value=2 ** (st0 / 12))
            self.v_ptext = tk.StringVar()
            self.v_semi = tk.StringVar()
            pf = ttk.Frame(ff)
            pf.grid(row=3, column=1, columnspan=4, sticky="w")
            ttk.Scale(pf, from_=0.5, to=2.0, variable=self.v_pmult, length=220,
                      command=lambda _: self._pitch_from("slider")).grid(row=0, column=0)
            e1 = ttk.Entry(pf, textvariable=self.v_ptext, width=7)
            e1.grid(row=0, column=1, padx=(8, 2))
            ttk.Label(pf, text="x").grid(row=0, column=2)
            e2 = ttk.Entry(pf, textvariable=self.v_semi, width=7)
            e2.grid(row=0, column=3, padx=(10, 2))
            ttk.Label(pf, text="semitones").grid(row=0, column=4)
            for e, src in ((e1, "mult"), (e2, "semi")):
                e.bind("<Return>", lambda ev, s_=src: self._pitch_from(s_))
                e.bind("<FocusOut>", lambda ev, s_=src: self._pitch_from(s_))
            self._set_pitch(st0)

            # tempo: % change like Audacity (+20 = 20 % faster)
            ttk.Label(ff, text="Tempo").grid(row=4, column=0, sticky="w", pady=(6, 0))
            self.v_tempo = tk.DoubleVar(value=t.get("final_tempo", sc.final_tempo(group)))
            self.v_ttext = tk.StringVar()
            tfm = ttk.Frame(ff)
            tfm.grid(row=4, column=1, columnspan=4, sticky="w", pady=(6, 0))
            ttk.Scale(tfm, from_=-50, to=100, variable=self.v_tempo, length=220,
                      command=lambda _: self.v_ttext.set(f"{self.v_tempo.get():+.1f}")).grid(row=0, column=0)
            e3 = ttk.Entry(tfm, textvariable=self.v_ttext, width=7)
            e3.grid(row=0, column=1, padx=(8, 2))
            ttk.Label(tfm, text="% change (+ faster / - slower)").grid(row=0, column=2)
            e3.bind("<Return>", lambda ev: self._tempo_from_text())
            e3.bind("<FocusOut>", lambda ev: self._tempo_from_text())
            self.v_ttext.set(f"{self.v_tempo.get():+.1f}")
            ttk.Button(ff, text=f"Default (+1 semitone, {sc.final_tempo(group):+.1f}%)",
                       command=self._final_default).grid(
                row=5, column=0, columnspan=5, sticky="w", pady=(8, 0))
            self._custom_changed()
            row += 1

        self._buttons(f, row)

    def _buttons(self, f, row):
        bf = ttk.Frame(f)
        bf.grid(row=row, column=0, sticky="e", pady=(12, 0))
        ttk.Button(bf, text="Save", command=self.save).grid(row=0, column=0, padx=4)
        ttk.Button(bf, text="Cancel", command=self.win.destroy).grid(row=0, column=1)
        place_near_pointer(self.win)
        self.win.grab_set()

    def _silence_changed(self):
        # the "no music file" note only matters while removing is switched on
        if self.v_silence.get() and not self.has_file:
            self.no_file.grid()
        else:
            self.no_file.grid_remove()

    def _file_row(self, parent, r, label, v_file, v_sync):
        ttk.Label(parent, text=label).grid(row=r, column=0, sticky="w", padx=(0, 6))
        e = ttk.Entry(parent, textvariable=v_file, width=52)
        e.grid(row=r, column=1, pady=2)

        def browse():
            start = os.path.dirname(v_file.get()) if v_file.get() else os.path.abspath("SwapOuts")
            path = filedialog.askopenfilename(parent=self.win, initialdir=start, filetypes=AUDIO_TYPES)
            if path:
                v_file.set(os.path.normpath(path))

        b1 = ttk.Button(parent, text="Browse...", command=browse)
        b1.grid(row=r, column=2, padx=(6, 2))
        b2 = ttk.Button(parent, text="Clear", command=lambda: v_file.set(""))
        b2.grid(row=r, column=3, padx=2)
        c = ttk.Checkbutton(parent, text="Parody (sync to game music)", variable=v_sync)
        c.grid(row=r, column=4, padx=(6, 0))
        return [e, b1, b2, c]

    def _custom_changed(self):
        on = self.v_custom.get()
        for w in self.final_widgets:
            w.state(["!disabled"] if on else ["disabled"])
        self.note.grid() if not on else self.note.grid_remove()

    def _set_pitch(self, semitones):
        semitones = max(-12.0, min(12.0, semitones))
        self.v_pmult.set(2 ** (semitones / 12))
        self.v_ptext.set(f"{2 ** (semitones / 12):.4f}")
        self.v_semi.set(f"{semitones:+.2f}")

    def _pitch_from(self, src):
        import math
        try:
            if src == "slider":
                st = 12 * math.log2(self.v_pmult.get())
            elif src == "mult":
                st = 12 * math.log2(max(0.5, min(2.0, float(self.v_ptext.get()))))
            else:
                st = float(self.v_semi.get().replace("+", ""))
        except ValueError:
            st = 12 * math.log2(self.v_pmult.get())
        if src == "slider":
            self.v_ptext.set(f"{self.v_pmult.get():.4f}")
            self.v_semi.set(f"{st:+.2f}")
        else:
            self._set_pitch(st)

    def _tempo_from_text(self):
        try:
            v = max(-50.0, min(100.0, float(self.v_ttext.get().replace("%", "").replace("+", ""))))
        except ValueError:
            v = self.v_tempo.get()
        self.v_tempo.set(v)
        self.v_ttext.set(f"{v:+.1f}")

    def _final_default(self):
        self._set_pitch(sc.FINAL_PITCH)
        self.v_tempo.set(sc.final_tempo(self.group))
        self.v_ttext.set(f"{sc.final_tempo(self.group):+.1f}")

    def save(self):
        import math
        missing = [v.get() for v, _ in self.song_vars.values() if v.get() and not os.path.exists(v.get())]
        if self.has_final and self.v_custom.get() and self.v_ffile.get() and not os.path.exists(self.v_ffile.get()):
            missing.append(self.v_ffile.get())
        if missing:
            messagebox.showwarning("File not found", "These files don't exist:\n\n" + "\n".join(missing),
                                   parent=self.win)
            return
        t = sc.new_track(self.group)
        t["silence"] = self.v_silence.get()
        t["volume"] = round(self.v_vol.get())
        t["songs"] = {n: {"file": v.get().strip(), "sync": s.get()}
                      for n, (v, s) in self.song_vars.items() if v.get().strip()}
        if self.has_final:
            self._pitch_from("semi")
            self._tempo_from_text()
            t.update(final_custom=self.v_custom.get(), final_file=self.v_ffile.get().strip(),
                     final_sync=self.v_fsync.get(),
                     final_pitch=round(12 * math.log2(self.v_pmult.get()), 3),
                     final_tempo=round(self.v_tempo.get(), 2))
        self.app.apply_track(self.group, t)
        self.win.destroy()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()
