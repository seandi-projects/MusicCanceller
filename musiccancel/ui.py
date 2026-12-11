"""Desktop UI: the main window (mode, volumes, optional status panels), menu bar, and the
Devices / Custom Music / Config windows. Plain Windows controls (tkinter "vista").

Run with scripts/ui.py (or "Start Music Canceller.bat").
"""
import math
import os
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import filedialog, messagebox, ttk

from . import appinfo, cachecleanup, folders, hotkeys
from . import swapconfig as sc
from .audio_io import LiveSession, Recorder, find_device, raise_priority
from .engine import Engine, MatcherThread
from .refs import FREE_ROAM, list_library, load_library, song_cached
from .shuffle import ShufflePlayer
from .tuning import TUNE_DIR
from .ui_common import (HOP_MS, LOG_PATH, REC_DIR, bg_color, open_path, setup_styles, work_area)
from .ui_config import ConfigWindow, advanced_settings
from .ui_music import ROAM_SHUFFLE_DIR, TRACK_SHUFFLE_DIR, CustomMusicWindow
from .ui_tools import JingleTimingsWindow, LearningWindow, SetupGuide, show_about, show_shortcuts

try:                                     # stream overlay: personal copy only (not in the public repo)
    from . import overlay
except ImportError:
    overlay = None

NOW_PLAYING = os.path.join(folders.CUSTOM_MUSIC, "1_Current Song.txt")   # overlay text (personal copy)

# Mode menu (saved as the two switches "silencer" / "swap_on" in config.json)
MODE_DISABLED, MODE_SILENCED, MODE_CUSTOM = "Disabled", "Silenced Music", "Custom Music"
MODES = [MODE_DISABLED, MODE_SILENCED, MODE_CUSTOM]
# status dot: removing music, listening, disabled / kept, problem
DOT_COLOR = {"active": "#2bb24c", "idle": "#9a9a9a", "off": "#e0a020", "error": "#d93b3b"}
STATS = [("lost", "Lost audio"), ("underruns", "Output underruns"), ("catchups", "Caught up"),
         ("matcher", "Matcher time per check"), ("skipped", "Checks skipped (busy)"),
         ("errors", "Engine errors")]
# View menu panels: key -> (menu label, shown by default)
PANELS = {"status": ("Show Canceller Status", True), "custom": ("Show Custom Music Status", True),
          "meters": ("Level meters", False), "diag": ("Show Diagnostics", False)}
METER_W, METER_H = 300, 10
METER_FLOOR = -60.0                      # dB at the left end of a level meter
METERS = [("In", "game audio"), ("Removed", "music taken out"), ("Out", "what you hear")]
METER_COLOR = ["#4a86c5", "#2bb24c", "#4a86c5"]


def db(x):
    return 20 * math.log10(x) if x > 1e-7 else -140.0


def fmt_time(s):
    return f"{int(s // 60)}:{int(s % 60):02d}"


class App:
    def __init__(self, root):
        self.root = root
        root.title("Music Canceller")
        root.resizable(False, False)
        setup_styles()
        os.makedirs("data", exist_ok=True)
        self.log_file = open(LOG_PATH, "a", encoding="utf-8")
        self.msgs = queue.Queue()            # background threads -> UI thread
        self.eng = self.sess = self.mt = None
        self.cues, self.cfg, self.layout = [], dict(sc.DEFAULTS), {}
        self.music_win = self.config_win = None
        self.hotkeys = None
        self._save_job = None
        self._now_playing = None     # last swap song written to NOW_PLAYING
        self.loading = None          # LoadingWindow while starting up
        self.overlay = None
        self._next_scan = 0.0        # next look for new song files
        self._ignored_new = set()    # new songs the user chose not to restart for
        self._asking = False
        self._build_vars()
        self._build_menu()
        self._build_main()
        self._restore_position()
        root.protocol("WM_DELETE_WINDOW", self.quit)
        self._bind_keys()
        threading.Thread(target=self._load, daemon=True).start()
        root.after(200, self._tick)
        root.after(100, self._tick_meters)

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
            if advanced_settings({"advanced": sc.peek("advanced")})["high_priority"]:
                raise_priority(self.log)
            # old folder names -> game-music / custom-music / game-jingles. Retried for a few seconds:
            # right after a restart the previous copy of the app may still be closing.
            for attempt in range(12):
                try:
                    folders.migrate(self.log if attempt in (0, 11) else None)
                except Exception as e:               # noqa: BLE001
                    self.log(f"folder migration failed: {e!r}")
                if not folders.pending():
                    break
                time.sleep(0.5)
            if folders.pending():
                names = ", ".join(folders.pending())
                self.log(f"not starting: couldn't rename {names}")
                self.msgs.put(("status", "Couldn't rename the music folders"))
                self.msgs.put(("fatal", f"The folders {names} need new names in this version "
                                        f"(game-music, custom-music, game-jingles), but Windows "
                                        "wouldn't allow it - something has a file in them open.\n\n"
                                        "Close File Explorer windows, media players or editors showing "
                                        "those folders, then start the app again."))
                return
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
            self.msgs.put(("plan", ([(n, song_cached(p)) for _, p, n in items], plan)))
            cues = load_library(log=self.log, skip=skip,
                                progress=lambda i, n, name, cached: self.msgs.put(("song", (i, name, cached))))
            self.msgs.put(("song", (len(items), "", True)))
            cfg = sc.load_config(cues)
            eng = Engine(cues, log=self.log, tune_dir=TUNE_DIR)
            eng.set_search(cfg.get("search"))
            mt = MatcherThread(eng)
            eng.dispatch = mt.submit
            mt.start()
            self.msgs.put(("status", "Loading custom music..."))
            eng.swaps = sc.build_all(cues, cfg, self.log,
                                     progress=lambda g, job: self.msgs.put(("swap", (g, job))))
            eng.swap_on = cfg["swap_on"]
            eng.swap_volume = cfg["swap_volume"] / 100
            sess = LiveSession(eng, log=self.log)
            sess.bypass = not cfg["silencer"]
            sess.volume = cfg.get("output_volume", 100) / 100
            self._apply_advanced_to(sess, advanced_settings(cfg))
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
                    self._install_track(*val)
                elif kind == "hotkey":
                    self._on_hotkey(val)
                elif kind == "fatal":
                    if self.loading is not None:
                        self.loading.close()
                        self.loading = None
                    messagebox.showerror("Music Canceller", val, parent=self.root)
                elif kind == "update":
                    self._show_update(*val)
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
        self.layout = self.race_layout(cues)
        if overlay is not None:
            self.overlay = overlay.start(NOW_PLAYING, self.log)
        self._update_disabled()
        self.v_mode.set(MODE_DISABLED if not cfg["silencer"] else MODE_CUSTOM if cfg["swap_on"] else MODE_SILENCED)
        self.v_out_volume.set(cfg.get("output_volume", 100))
        self.v_volume.set(cfg["swap_volume"])
        self._show_volumes()
        self.v_cleanup.set(cfg.get("extra_cleanup", True))
        self.v_intros.set(cfg.get("intros_on", True))
        self.v_roam.set(cfg.get("freeroam_on", True))
        self._on_cleanup(save=False)
        self.set_custom(save=False)
        self.set_hotkeys(self.hotkey_bindings(), save=False)
        for w in self.controls:
            w.state(["!disabled"])
        self.mode_box.state(["readonly"])
        for menu, idx in self.loaded_items:
            menu.entryconfigure(idx, state="normal")
        self.start_audio()
        if not cfg.get("setup_done"):
            self.root.after(300, lambda: SetupGuide(self))

    def start_audio(self):
        dev_in = find_device(self.cfg["input"], "input")
        dev_out = find_device(self.cfg["output"], "output")
        if dev_in is None or dev_out is None:
            self.sess.stop()
            missing = "capture card" if dev_in is None else "output device"
            self.status.set(f"The {missing} wasn't found")
            self.substatus.set("Click Devices to pick it.")
            self._set_dot("error")
            return
        try:
            self.sess.start(dev_in, dev_out)
            self.log(f"audio: {self.cfg['input']} -> {self.cfg['output']}")
        except Exception as e:                       # noqa: BLE001
            self.log(f"ERROR starting audio: {e!r}")
            self.status.set("Couldn't start the audio")
            self.substatus.set(str(e)[:90])
            self._set_dot("error")

    # --- status ------------------------------------------------------------------------
    def _update_status(self):
        eng, sess = self.eng, self.sess
        if not sess.running:
            return
        playing = [n for n, tr in eng.trackers.items() if tr.locked and tr.gate]
        heard = [n for n, tr in eng.trackers.items() if tr.locked and not tr.armed]
        sub, dot = "", "idle"
        if sess.bypass:
            text, sub, dot = "Disabled", "The game audio plays unchanged.", "off"
        elif playing and eng.kept(playing[0]):
            text, dot = f"Keeping: {playing[0]}", "off"
            sub = ("Music removal is off for this track." if playing[0] in eng.disabled
                   else "No custom music for this one - the game's music plays.")
        elif playing:
            text, dot = f"Removing: {playing[0]}", "active"
            sub = "Game music removed."
        elif heard:
            text, sub = "Listening", f"Last heard: {heard[0]}"
        else:
            text, sub = "Listening", "No game music right now."
        if sess.recorder is not None:
            sub = "Recording  |  " + sub
        self.status.set(text)
        self.substatus.set(sub)
        self._set_dot(dot)
        self._update_card()
        if overlay is not None and playing and eng.swap_on and playing[0] in eng.swaps \
                and playing[0] not in eng.disabled:
            sw = eng.swaps[playing[0]]
            self._write_now_playing(getattr(sw, "source", sw.path))
        busy = self.mt.skipped / self.mt.hops if self.mt.hops else 0.0
        st = self.stats
        st["lost"].set(f"{sess.gaps.gaps}x")
        st["underruns"].set(f"{sess.fifo.underruns}x")
        st["catchups"].set(f"{sess.catchups}x")
        st["matcher"].set(f"{self.mt.avg_ms:.0f} ms  (one check every {HOP_MS} ms)")
        st["skipped"].set(f"{busy:.0%}")
        st["errors"].set(str(sess.errors))

    def _update_card(self):
        """Custom music status: what the game plays and what you hear instead."""
        eng = self.eng
        now = eng.now if (self.sess.running and not self.sess.bypass) else None
        if not eng.swap_on or self.sess.bypass:
            self.card_game.set("-")
            self.card_music.set("Custom music is used in the Custom Music mode.")
            self.card_time.set("")
            self.card_bar["value"] = 0
            return
        if now is None:
            self.card_game.set("-")
            self.card_music.set("Nothing playing")
            self.card_time.set("")
            self.card_bar["value"] = 0
            return
        name, music, pos, length = now
        self.card_game.set(name)
        if music is None:
            self.card_music.set("(game music kept)" if eng.kept(name) else "(silenced)")
        else:
            self.card_music.set(music)
        if pos is not None and length:
            self.card_time.set(f"{fmt_time(pos)} / {fmt_time(length)}")
            self.card_bar["value"] = 1000 * min(1.0, pos / length)
        else:
            self.card_time.set("")
            self.card_bar["value"] = 0

    def _tick_meters(self):
        if self.v_panels["meters"].get() and not self.v_compact.get() and self.eng is not None:
            running = self.sess is not None and self.sess.running
            lv = self.eng.levels if running else [0.0, 0.0, 0.0]
            for i, v in enumerate(lv):
                d = db(v)
                frac = min(1.0, max(0.0, (d - METER_FLOOR) / -METER_FLOOR))
                self.meter_canvas[i].coords(self.meter_bars[i], 0, 0, METER_W * frac, METER_H)
                self.meter_text[i].set(f"{d:5.0f} dB" if d > -100 else "  -∞ dB")
            music = lv[1]
            if running and not self.sess.bypass and music > 1e-4 and lv[0] > 1e-4:
                self.meter_readout.set(f"Game audio {db(lv[2]) - db(lv[0]):+.0f} dB after removing the music")
            else:
                self.meter_readout.set("No music being removed.")
        self.root.after(100, self._tick_meters)

    def _write_now_playing(self, path):
        """custom-music/1_Current Song.txt = the swap song now playing (for the stream overlay),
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

    # --- window -------------------------------------------------------------------------
    def _build_vars(self):
        self.status = tk.StringVar(value="Starting...")
        self.substatus = tk.StringVar(value="")
        self.v_mode = tk.StringVar(value=MODE_SILENCED)
        self.v_out_volume = tk.DoubleVar(value=100)
        self.v_volume = tk.DoubleVar(value=156)          # custom music volume
        self.v_cleanup = tk.BooleanVar(value=True)
        self.v_intros = tk.BooleanVar(value=True)
        self.v_roam = tk.BooleanVar(value=True)
        self.v_record = tk.BooleanVar(value=False)
        self.stats = {k: tk.StringVar(value="-") for k, _ in STATS}
        view = sc.peek("view") or {}
        self.v_panels = {k: tk.BooleanVar(value=bool(view.get(k, d))) for k, (_, d) in PANELS.items()}
        self.v_ontop = tk.BooleanVar(value=bool(view.get("on_top", False)))
        self.v_compact = tk.BooleanVar(value=bool(view.get("compact", False)))
        self.card_game, self.card_music, self.card_time = (tk.StringVar(value="") for _ in range(3))
        self.meter_text = [tk.StringVar(value="") for _ in METERS]
        self.meter_readout = tk.StringVar(value="")

    def _build_menu(self):
        bar = tk.Menu(self.root)
        self.loaded_items = []                       # (menu, index): enabled once the songs are loaded

        m = tk.Menu(bar, tearoff=False)
        m.add_command(label="Open app folder", command=lambda: open_path("."))
        m.add_command(label="Open music files folder", command=lambda: open_path(folders.GAME_MUSIC))
        m.add_command(label="Open custom music folder", command=lambda: open_path(folders.CUSTOM_MUSIC))
        m.add_separator()
        m.add_command(label="Rescan songs", command=lambda: self._ask_restart(
            "Songs are loaded when the app starts."))
        m.add_separator()
        m.add_command(label="Back up settings…", command=self._backup)
        m.add_command(label="Restore settings…", command=self._restore)
        m.add_separator()
        m.add_command(label="Restart", accelerator="Ctrl+R", command=self.restart)
        m.add_command(label="Exit", accelerator="Ctrl+Q", command=self.quit)
        bar.add_cascade(label="File", menu=m)

        m = tk.Menu(bar, tearoff=False)
        for key, (label, _) in PANELS.items():
            m.add_checkbutton(label=label, variable=self.v_panels[key], command=self._apply_view)
        m.add_separator()
        m.add_checkbutton(label="Always on top", variable=self.v_ontop, command=self._apply_view)
        m.add_checkbutton(label="Compact mode", variable=self.v_compact, command=self._apply_view)
        bar.add_cascade(label="View", menu=m)

        m = tk.Menu(bar, tearoff=False)
        for label, cmd in (("Learning…", lambda: LearningWindow(self)),
                           ("Jingle Timings…", lambda: JingleTimingsWindow(self))):
            m.add_command(label=label, command=cmd, state="disabled")
            self.loaded_items.append((m, m.index("end")))
        m.add_separator()
        m.add_command(label="Test output tone", command=self.test_output, state="disabled")
        self.loaded_items.append((m, m.index("end")))
        m.add_checkbutton(label="Record what the canceller hears", variable=self.v_record,
                          command=self._on_record, state="disabled")
        self.loaded_items.append((m, m.index("end")))
        m.add_command(label="Open recordings folder", command=lambda: open_path(REC_DIR))
        m.add_command(label="Open log file", command=lambda: open_path(LOG_PATH))
        bar.add_cascade(label="Tools", menu=m)

        m = tk.Menu(bar, tearoff=False)
        m.add_command(label="Setup Guide", accelerator="F1", command=lambda: SetupGuide(self), state="disabled")
        self.loaded_items.append((m, m.index("end")))
        m.add_command(label="Keyboard Shortcuts", command=lambda: show_shortcuts(self))
        m.add_separator()
        m.add_command(label="Check for updates", command=self._check_update)
        m.add_command(label="GitHub page", command=lambda: webbrowser.open(appinfo.REPO_URL))
        m.add_command(label="Report a problem", command=lambda: webbrowser.open(appinfo.issue_url()))
        m.add_separator()
        m.add_command(label="About", command=lambda: show_about(self))
        bar.add_cascade(label="Help", menu=m)
        self.root.config(menu=bar)

    def _build_main(self):
        """Status header, the everyday controls and the three window buttons; the other panels
        are optional (View menu)."""
        bg = bg_color()
        outer = ttk.Frame(self.root, padding=(14, 12, 14, 12))
        outer.grid(sticky="nsew")
        outer.columnconfigure(0, weight=1)
        self.panels = {}

        # status header
        head = ttk.Frame(outer)
        self.dot = tk.Canvas(head, width=14, height=14, highlightthickness=0, bg=bg)
        self.dot.grid(row=0, column=0, padx=(0, 8), pady=(3, 0), sticky="n")
        self._dot_item = self.dot.create_oval(2, 2, 12, 12, fill=DOT_COLOR["idle"], outline="")
        ttk.Label(head, textvariable=self.status, style="Status.TLabel", width=46).grid(row=0, column=1, sticky="w")
        ttk.Label(head, textvariable=self.substatus, style="Sub.TLabel").grid(row=1, column=1, sticky="w")
        ttk.Separator(head).grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 10))
        self.panels["status"] = (head, 0)

        # everyday controls
        top = ttk.Frame(outer)
        top.grid(row=1, column=0, sticky="ew")
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text="Mode").grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.mode_box = ttk.Combobox(top, textvariable=self.v_mode, values=MODES, state="readonly", width=20)
        self.mode_box.grid(row=0, column=1, sticky="w")
        self.mode_box.bind("<<ComboboxSelected>>", lambda e: self._on_mode())
        ttk.Label(top, text="Output volume").grid(row=1, column=0, sticky="w", padx=(0, 12), pady=(8, 0))
        s_out = ttk.Scale(top, from_=0, to=150, variable=self.v_out_volume, command=self._on_out_volume)
        s_out.grid(row=1, column=1, sticky="ew", pady=(8, 0))
        self.out_vol_label = ttk.Label(top, text="100%", width=5, anchor="e")
        self.out_vol_label.grid(row=1, column=2, sticky="e", padx=(8, 0), pady=(8, 0))
        ttk.Label(top, text="Custom music volume").grid(row=2, column=0, sticky="w", padx=(0, 12), pady=(8, 0))
        s_swap = ttk.Scale(top, from_=0, to=300, variable=self.v_volume, command=self._on_volume)
        s_swap.grid(row=2, column=1, sticky="ew", pady=(8, 0))
        self.vol_label = ttk.Label(top, text="156%", width=5, anchor="e")
        self.vol_label.grid(row=2, column=2, sticky="e", padx=(8, 0), pady=(8, 0))

        # window buttons
        bf = ttk.Frame(outer)
        b_dev = ttk.Button(bf, text="Devices", command=lambda: self.open_config("devices"))
        b_dev.grid(row=0, column=0, padx=(0, 6))
        b_music = ttk.Button(bf, text="Custom Music", command=self.open_music)
        b_music.grid(row=0, column=1, padx=(0, 6))
        b_cfg = ttk.Button(bf, text="Config", command=lambda: self.open_config())
        b_cfg.grid(row=0, column=2)
        self.panels["buttons"] = (bf, 2)

        # custom music status
        card = ttk.LabelFrame(outer, text=" Custom music ", padding=(10, 6, 10, 8))
        card.columnconfigure(1, weight=1)
        ttk.Label(card, text="Game", style="Sub.TLabel").grid(row=0, column=0, sticky="w", padx=(0, 10))
        ttk.Label(card, textvariable=self.card_game).grid(row=0, column=1, columnspan=2, sticky="w")
        ttk.Label(card, text="Playing", style="Sub.TLabel").grid(row=1, column=0, sticky="w", padx=(0, 10))
        ttk.Label(card, textvariable=self.card_music, style="Section.TLabel", width=44).grid(
            row=1, column=1, columnspan=2, sticky="w")
        self.card_bar = ttk.Progressbar(card, maximum=1000, length=300)
        self.card_bar.grid(row=2, column=1, sticky="ew", pady=(4, 0))
        ttk.Label(card, textvariable=self.card_time, style="Sub.TLabel", width=11, anchor="e").grid(
            row=2, column=2, sticky="e", pady=(4, 0))
        self.panels["custom"] = (card, 3)

        # level meters
        mf = ttk.LabelFrame(outer, text=" Levels ", padding=(10, 6, 10, 8))
        self.meter_canvas, self.meter_bars = [], []
        for i, (label, what) in enumerate(METERS):
            ttk.Label(mf, text=label, width=10).grid(row=i, column=0, sticky="w")
            c = tk.Canvas(mf, width=METER_W, height=METER_H, highlightthickness=1,
                          highlightbackground="#b5b5b5", bg="#ffffff")
            c.grid(row=i, column=1, sticky="w", pady=2)
            self.meter_bars.append(c.create_rectangle(0, 0, 0, METER_H, fill=METER_COLOR[i], outline=""))
            self.meter_canvas.append(c)
            ttk.Label(mf, textvariable=self.meter_text[i], width=8, anchor="e").grid(row=i, column=2, padx=(6, 0))
        ttk.Label(mf, textvariable=self.meter_readout, style="Sub.TLabel").grid(
            row=len(METERS), column=0, columnspan=3, sticky="w", pady=(4, 0))
        self.panels["meters"] = (mf, 4)

        # diagnostics
        df = ttk.LabelFrame(outer, text=" Diagnostics ", padding=(10, 6, 10, 8))
        df.columnconfigure(1, weight=1)
        for r, (key, label) in enumerate(STATS):
            ttk.Label(df, text=label).grid(row=r, column=0, sticky="w", padx=(0, 16), pady=1)
            ttk.Label(df, textvariable=self.stats[key]).grid(row=r, column=1, sticky="w", pady=1)
        ttk.Button(df, text="Log file", command=lambda: open_path(LOG_PATH)).grid(
            row=len(STATS), column=0, sticky="w", pady=(6, 0))
        self.panels["diag"] = (df, 5)

        self.controls = [self.mode_box, s_out, s_swap, b_dev, b_music, b_cfg]
        for w in self.controls:
            w.state(["disabled"])
        self._apply_view(save=False)

    def _apply_view(self, save=True):
        """Show / hide the optional panels (View menu). Compact = just the status and controls."""
        compact = self.v_compact.get()
        for key, (frame, row) in self.panels.items():
            show = (key == "status" and not compact and self.v_panels["status"].get()
                    or key == "buttons" and not compact
                    or key in ("custom", "meters", "diag") and not compact and self.v_panels[key].get())
            if show:
                frame.grid(row=row, column=0, sticky="ew", pady=(12, 0) if row >= 2 else 0)
            else:
                frame.grid_remove()
        if compact:                                  # one line of status above the controls
            frame, _ = self.panels["status"]
            frame.grid(row=0, column=0, sticky="ew")
        self.root.attributes("-topmost", self.v_ontop.get())
        if save:
            view = {k: v.get() for k, v in self.v_panels.items()}
            view.update(on_top=self.v_ontop.get(), compact=compact)
            self.cfg["view"] = view
            if self.eng is not None:
                self.save_later()
            else:
                sc.set_value("view", view)

    def _bind_keys(self):
        r = self.root
        for i, mode in enumerate(MODES, start=1):
            r.bind_all(f"<Control-Key-{i}>", lambda e, m=mode: self._set_mode(m))
        r.bind_all("<Control-d>", lambda e: self.open_config("devices"))
        r.bind_all("<Control-m>", lambda e: self.open_music())
        r.bind_all("<Control-comma>", lambda e: self.open_config())
        r.bind_all("<Control-r>", lambda e: self.restart())
        r.bind_all("<Control-q>", lambda e: self.quit())
        r.bind_all("<F1>", lambda e: SetupGuide(self) if self.eng is not None else None)

    def _set_dot(self, kind):
        self.dot.itemconfigure(self._dot_item, fill=DOT_COLOR[kind])

    def _show_volumes(self):
        self.out_vol_label.config(text=f"{round(self.v_out_volume.get())}%")
        self.vol_label.config(text=f"{round(self.v_volume.get())}%")

    # --- controls ------------------------------------------------------------------------
    def _set_mode(self, mode):
        if self.eng is None:
            return
        self.v_mode.set(mode)
        self._on_mode()

    def _on_mode(self, save=True):
        """Mode = the two old switches: Disabled = silencer off (game audio untouched),
        Silenced Music = silencer on, Custom Music = silencer on + custom music."""
        mode = self.v_mode.get()
        self.cfg["silencer"] = mode != MODE_DISABLED
        self.cfg["swap_on"] = mode == MODE_CUSTOM
        self.sess.bypass = not self.cfg["silencer"]
        self.eng.swap_on = self.cfg["swap_on"]
        self.mode_box.selection_clear()
        self.log(f"mode: {mode}")
        if save:
            self.save_later()

    def _on_out_volume(self, _=None):
        v = round(self.v_out_volume.get())
        self.out_vol_label.config(text=f"{v}%")
        if self.sess is not None:
            self.sess.volume = v / 100
            self.cfg["output_volume"] = v
            self.save_later()

    def _on_volume(self, _=None):
        v = round(self.v_volume.get())
        self.vol_label.config(text=f"{v}%")
        if self.eng is not None:
            self.eng.swap_volume = v / 100
            self.cfg["swap_volume"] = v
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
        self.ask_restart("Intro music is loaded when the app starts.")

    def _on_roam(self):
        self.cfg["freeroam_on"] = self.v_roam.get()
        sc.save_config(self.cfg)
        self.ask_restart("Free roam music is loaded when the app starts.")

    def _on_hotkey(self, action):
        if self.eng is None:
            return
        if action == "mode_next":
            self._set_mode(MODES[(MODES.index(self.v_mode.get()) + 1) % len(MODES)])
        elif action.startswith("mode_"):
            self._set_mode({"mode_disabled": MODE_DISABLED, "mode_silenced": MODE_SILENCED,
                            "mode_custom": MODE_CUSTOM}[action])
        elif action in ("volume_up", "volume_down"):
            self.v_out_volume.set(min(150, max(0, self.v_out_volume.get() + (5 if action == "volume_up" else -5))))
            self._on_out_volume()
        elif action in ("custom_up", "custom_down"):
            self.v_volume.set(min(300, max(0, self.v_volume.get() + (10 if action == "custom_up" else -10))))
            self._on_volume()
        elif action == "skip":
            self.skip_shuffle()

    def save_later(self):
        """Save the settings shortly (sliders fire many changes while dragged)."""
        if self._save_job is not None:
            self.root.after_cancel(self._save_job)
        self._save_job = self.root.after(500, lambda: sc.save_config(self.cfg))

    # --- windows ---------------------------------------------------------------------------
    def open_config(self, tab=None):
        if self.eng is None:
            return
        if self.config_win is not None and self.config_win.win.winfo_exists():
            self.config_win.win.deiconify()
            self.config_win.win.lift()
            if tab:
                self.config_win.select(tab)
            return
        self.config_win = ConfigWindow(self, tab or "devices")

    def open_music(self):
        if self.eng is None:
            return
        if self.music_win is not None and self.music_win.win.winfo_exists():
            self.music_win.win.deiconify()
            self.music_win.win.lift()
            return
        self.music_win = CustomMusicWindow(self)

    # --- called by the windows -------------------------------------------------------------
    def set_devices(self, dev_in, dev_out):
        self.cfg["input"], self.cfg["output"] = dev_in, dev_out
        sc.save_config(self.cfg)
        self.start_audio()

    def test_output(self):
        if self.sess is None or not self.sess.running:
            messagebox.showwarning("Test output", "The audio isn't running - check the devices.",
                                   parent=self.root)
            return
        self.sess.test_tone()

    @staticmethod
    def _apply_advanced_to(sess, a):
        sess.max_behind = a["max_behind"]
        sess.target_fill = int(round(a["buffer_ms"] * 48))
        sess.in_latency = a["in_latency_ms"] / 1000

    def set_advanced(self, a):
        self.cfg["advanced"] = dict(a)
        sc.save_config(self.cfg)
        self._apply_advanced_to(self.sess, a)
        self.log(f"advanced settings: {a}")
        self.start_audio()                           # buffers take effect when the devices reopen

    def apply_search(self, settings):
        """New song-search (Lock-On) settings: save, and hand them to the engine (in a thread: a
        new listening window rebuilds the first-pass index, ~0.5 s)."""
        self.cfg["search"] = dict(settings)
        self.save_later()
        threading.Thread(target=self.eng.set_search, args=(dict(settings),), daemon=True).start()

    def hotkey_bindings(self):
        b = self.cfg.get("hotkeys")
        return dict(b) if isinstance(b, dict) else dict(hotkeys.DEFAULTS)

    def set_hotkeys(self, bindings, save=True):
        """Register the global hotkeys; returns the combos Windows refused."""
        if self.hotkeys is not None:
            self.hotkeys.stop()
        self.hotkeys = hotkeys.Hotkeys(bindings, lambda a: self.msgs.put(("hotkey", a)), log=self.log)
        if save:
            self.cfg["hotkeys"] = dict(bindings)
            sc.save_config(self.cfg)
        return list(self.hotkeys.failed)

    def set_custom(self, save=True, **kw):
        """Custom Music settings: what tracks without custom music do (keep / silence / shuffle),
        Custom Free Roam Music on/off, and the two shuffle folders."""
        self.cfg.update(kw)
        eng = self.eng
        fallback = self.cfg.get("track_fallback", "keep")
        eng.track_fallback = fallback if fallback in ("keep", "silence", "shuffle") else "keep"
        eng.roam_custom = bool(self.cfg.get("roam_custom", False))
        t_dir = self.cfg.get("track_shuffle_folder") or TRACK_SHUFFLE_DIR
        r_dir = self.cfg.get("roam_shuffle_folder") or ROAM_SHUFFLE_DIR
        eng.shuffle_tracks = self._player(eng.shuffle_tracks, t_dir, eng.track_fallback == "shuffle")
        eng.shuffle_roam = self._player(eng.shuffle_roam, r_dir, eng.roam_custom)
        if save:
            sc.save_config(self.cfg)

    def _player(self, current, folder, wanted):
        """Keep the shuffle player if it still plays from this folder, else a new one (or None).
        A rescan of the same folder (Refresh) also makes a new one."""
        if not wanted:
            return None
        if current is not None and os.path.normcase(os.path.abspath(current.folder)) == \
                os.path.normcase(os.path.abspath(folder)) and not getattr(self, "_rescan", False):
            return current
        return ShufflePlayer(folder, log=self.log)

    def rescan_shuffle(self):
        self._rescan = True
        try:
            self.set_custom(save=False)
        finally:
            self._rescan = False

    def skip_shuffle(self):
        """Next song in whichever shuffle is playing (both if neither is)."""
        eng = self.eng
        players = [p for p in (eng.shuffle_tracks, eng.shuffle_roam) if p is not None]
        audible = [p for p in players if eng._shuffle_gain.get(id(p), 0.0) > 0.0]
        for p in audible or players:
            p.skip()

    def start_recording(self):
        if self.sess is None or not self.sess.running:
            return False
        if self.sess.recorder is None:
            self.sess.recorder = Recorder()
            self.log(f"recording to {self.sess.recorder.paths[0]} / _out")
        self.v_record.set(True)
        return True

    def stop_recording(self, show=True):
        """Stop; returns the recording's stem (for the Rip Builder) or None."""
        rec, self.sess.recorder = self.sess.recorder, None
        self.v_record.set(False)
        if rec is None:
            return None
        rec.close()
        self.log(f"recording saved: {rec.paths[0]}")
        if show:
            messagebox.showinfo("Recording saved", "Saved in data/recordings/:\n\n"
                                + "\n".join(os.path.basename(p) for p in rec.paths), parent=self.root)
        return os.path.basename(rec.paths[0])[:-len("_in.flac")]

    def _on_record(self):
        if self.v_record.get():
            if not self.start_recording():
                self.v_record.set(False)
                messagebox.showwarning("Record", "The audio isn't running - check the devices.",
                                       parent=self.root)
        else:
            self.stop_recording()

    # --- File / Help ------------------------------------------------------------------------
    def _backup(self):
        path = filedialog.asksaveasfilename(
            parent=self.root, title="Back up settings", defaultextension=".zip",
            initialfile=f"MusicCanceller settings {time.strftime('%Y-%m-%d')}.zip",
            filetypes=[("Zip files", "*.zip")])
        if not path:
            return
        if self.eng is not None:
            sc.save_config(self.cfg)
            self.eng.save_tuning()
        try:
            n = appinfo.backup(path)
            messagebox.showinfo("Back up settings", f"Saved {n} files:\n\n{path}", parent=self.root)
        except OSError as e:
            messagebox.showerror("Back up settings", f"Couldn't save the backup:\n{e}", parent=self.root)

    def _restore(self):
        path = filedialog.askopenfilename(parent=self.root, title="Restore settings",
                                          filetypes=[("Zip files", "*.zip")])
        if not path or not messagebox.askyesno(
                "Restore settings", "Replace your settings and learned data with this backup?\n"
                                    "The app restarts afterwards.", parent=self.root):
            return
        try:
            if self.sess is not None:
                self.sess.stop()
            if self.hotkeys is not None:
                self.hotkeys.stop()
            n = appinfo.restore(path)
        except Exception as e:                       # noqa: BLE001 - bad zip etc.
            messagebox.showerror("Restore settings", f"Couldn't restore:\n{e}", parent=self.root)
            return
        self.log(f"restored {n} files from {path}")
        self.restart(save=False)

    def _check_update(self):
        def work():
            try:
                self.msgs.put(("update", (appinfo.check_update(), None)))
            except Exception as e:                   # noqa: BLE001 - offline etc.
                self.msgs.put(("update", (None, e)))
        threading.Thread(target=work, daemon=True).start()

    def _show_update(self, result, error):
        if error is not None:
            messagebox.showwarning("Check for updates", f"Couldn't check for updates:\n{error}", parent=self.root)
        elif result is None:
            messagebox.showinfo("Check for updates", f"You have version {appinfo.VERSION}. "
                                "No releases have been published yet.", parent=self.root)
        else:
            tag, url, newer = result
            if newer:
                if messagebox.askyesno("Check for updates", f"Version {tag} is available (you have "
                                       f"{appinfo.VERSION}).\n\nOpen the download page?", parent=self.root):
                    webbrowser.open(url)
            else:
                messagebox.showinfo("Check for updates", f"You have the latest version ({appinfo.VERSION}).",
                                    parent=self.root)

    # --- songs / restarts ---------------------------------------------------------------------
    @staticmethod
    def _skip():
        """Song categories (game-music/<category>/) switched off in the settings."""
        return tuple(cat for cat, key in ((folders.INTROS, "intros_on"), (FREE_ROAM, "freeroam_on"))
                     if not sc.peek(key, True))

    def _check_new_songs(self):
        """New FLACs in game-music while running: they only load at startup, so offer a restart."""
        if self._asking or not self.cues:
            return
        loaded = {c.path for c in self.cues}
        new = {(p, n) for _, p, n in list_library(skip=self._skip())} - self._ignored_new
        new = {(p, n) for p, n in new if p not in loaded}
        if new:
            names = sorted(n for _, n in new)
            shown = "\n".join(names[:8]) + (f"\n... and {len(names) - 8} more" if len(names) > 8 else "")
            if not self.ask_restart(f"New song{'s' if len(names) > 1 else ''} found:\n\n{shown}\n\n"
                                    "Songs are loaded when the app starts."):
                self._ignored_new |= new

    def ask_restart(self, why):
        self._asking = True
        try:
            if messagebox.askyesno("Restart needed", why + "\n\nRestart the Music Canceller now?",
                                   parent=self.root):
                self.restart()
                return True
            return False
        finally:
            self._asking = False

    def restart(self, save=True):
        """Close everything (audio devices, hotkeys, overlay port) and start a fresh copy of the app."""
        self.log("restarting")
        self._shutdown(save=save)
        subprocess.Popen([sys.executable, os.path.abspath(sys.argv[0])], cwd=os.getcwd())
        self.root.destroy()

    # --- track settings -------------------------------------------------------------------
    @staticmethod
    def race_layout(cues):
        """Race tracks (and their intros) with custom music settings: not free roam songs and not
        the menu music (both shuffle with Custom Free Roam Music instead)."""
        roam = {c.group for c in cues if getattr(c, "category", None) == FREE_ROAM}
        return {g: v for g, v in sc.track_layout(cues).items()
                if g not in sc.NO_SWAP_GROUPS and g not in roam}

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
        """Save one course's settings and rebuild its custom music in the background."""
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
        self.log(f"{group}: {len(swaps)} custom song(s) active")
        if not self.sess.running:                    # (otherwise the status line refreshes itself)
            self.status.set(f"{group} updated")
        if self.music_win is not None and self.music_win.win.winfo_exists():
            self.music_win.refresh_marks()

    # --- closing ----------------------------------------------------------------------------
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

    def _shutdown(self, save=True):
        pos = self._window_pos()
        if self.hotkeys is not None:
            self.hotkeys.stop()
            self.hotkeys = None
        if self.overlay is not None:
            self.overlay.shutdown()
            self.overlay.server_close()
            self.overlay = None
        if self.sess is not None:
            self.sess.stop()
            if self.sess.recorder is not None:
                self.sess.recorder.close()
        if not save:                                 # (restoring a backup: keep its files)
            return
        if pos is not None:
            self.cfg["window_pos"] = pos
            if self.eng is None:                     # closed while loading: the settings aren't loaded
                sc.set_value("window_pos", pos)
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



def main():
    root = tk.Tk()
    App(root)
    root.mainloop()
