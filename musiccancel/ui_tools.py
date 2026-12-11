"""Tools / Help windows: Learning, Jingle Timings, Setup Guide, Keyboard Shortcuts, About."""
import tkinter as tk
import webbrowser
from tkinter import messagebox, ttk

from . import appinfo, hotkeys
from .audio_io import list_devices
from .refs import list_library
from .folders import FREE_ROAM, GAME_MUSIC, INTROS, TRACKS
from .ui_common import new_window, note, open_path, place_near_pointer, section


# ======================================================================================
class LearningWindow:
    """Per-song fine-tuning: how much each song has learned, and resetting it."""

    def __init__(self, app):
        self.app = app
        self.win = new_window(app.root, "Learning")
        f = ttk.Frame(self.win, padding=14)
        f.grid()
        note(f, "While a song is being removed with a confident match, the canceller learns how the "
                "game's version sounds compared to the music file and adapts. Reset a song after "
                "replacing its music file.", 0, wrap=540, pady=(0, 10))
        cols = ("song", "learned", "state")
        self.tree = ttk.Treeview(f, columns=cols, show="headings", height=16, selectmode="extended")
        for c, text, w in (("song", "Song", 330), ("learned", "Learned", 90), ("state", "Status", 110)):
            self.tree.heading(c, text=text)
            self.tree.column(c, width=w, anchor="w" if c == "song" else "center")
        sb = ttk.Scrollbar(f, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.grid(row=1, column=0, sticky="nsew")
        sb.grid(row=1, column=1, sticky="ns")
        bf = ttk.Frame(f)
        bf.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(bf, text="Reset selected", command=self._reset_selected).grid(row=0, column=0, padx=(0, 6))
        ttk.Button(bf, text="Reset all", command=self._reset_all).grid(row=0, column=1)
        ttk.Button(bf, text="Close", command=self.win.destroy).grid(row=0, column=2, padx=(60, 0))
        self._fill()
        place_near_pointer(self.win)

    def _fill(self):
        self.tree.delete(*self.tree.get_children())
        eng = self.app.eng
        rows = sorted(((n, tu) for n, tu in eng.tuners.items()), key=lambda x: -x[1].seconds)
        for name, tu in rows:
            s = tu.seconds
            learned = f"{int(s // 60)}:{int(s % 60):02d}" if s else "-"
            state = "in use" if tu.applied else ("collecting" if s else "")
            self.tree.insert("", "end", iid=name, values=(name, learned, state))

    def _reset_selected(self):
        names = list(self.tree.selection())
        if names and messagebox.askyesno("Learning", f"Forget what {len(names)} song(s) learned?", parent=self.win):
            for n in names:
                self.app.eng.reset_tuning(n)
            self._fill()

    def _reset_all(self):
        if messagebox.askyesno("Learning", "Forget what EVERY song learned?", parent=self.win):
            for n in list(self.app.eng.tuners):
                self.app.eng.reset_tuning(n)
            self._fill()


# ======================================================================================
class JingleTimingsWindow:
    """Learned final-lap timings: when each course's final-lap song starts after its jingle."""

    def __init__(self, app):
        self.app = app
        self.win = new_window(app.root, "Jingle Timings")
        f = ttk.Frame(self.win, padding=14)
        f.grid()
        note(f, "When the final-lap jingle plays, the canceller lines up the final-lap song this long "
                "after it, so it's removed from its first moments. Timings are learned per course. "
                "Forget one if a course's final lap keeps leaking at the start.", 0, wrap=520, pady=(0, 10))
        cols = ("jingle", "course", "delay", "n")
        self.tree = ttk.Treeview(f, columns=cols, show="headings", height=12)
        for c, text, w in (("jingle", "Jingle", 170), ("course", "Course", 170), ("delay", "Song starts after", 120),
                           ("n", "Measured", 70)):
            self.tree.heading(c, text=text)
            self.tree.column(c, width=w, anchor="w" if c in ("jingle", "course") else "center")
        self.tree.grid(row=1, column=0, sticky="nsew")
        bf = ttk.Frame(f)
        bf.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        ttk.Button(bf, text="Forget selected", command=self._forget).grid(row=0, column=0)
        ttk.Button(bf, text="Close", command=self.win.destroy).grid(row=0, column=1, padx=(40, 0))
        self._fill()
        place_near_pointer(self.win)

    def _fill(self):
        self.tree.delete(*self.tree.get_children())
        for i, (jingle, course, delay, n) in enumerate(self.app.eng.delays.items()):
            self.tree.insert("", "end", iid=str(i), values=(jingle, course or "(any)", f"{delay:.3f} s", n))

    def _forget(self):
        for iid in self.tree.selection():
            jingle, course, *_ = self.tree.item(iid, "values")
            self.app.eng.delays.forget(jingle, "" if course == "(any)" else course)
        self._fill()


# ======================================================================================
class SetupGuide:
    """First-run walkthrough: what the app does, devices, music files, custom music, hotkeys."""

    def __init__(self, app):
        self.app = app
        self.win = new_window(app.root, "Setup Guide")
        self.body = ttk.Frame(self.win, padding=18)
        self.body.grid(row=0, column=0, sticky="nsew")
        nav = ttk.Frame(self.win, padding=(18, 0, 18, 14))
        nav.grid(row=1, column=0, sticky="ew")
        nav.columnconfigure(0, weight=1)
        self.step_lbl = ttk.Label(nav, style="Sub.TLabel")
        self.step_lbl.grid(row=0, column=0, sticky="w")
        self.back = ttk.Button(nav, text="Back", command=lambda: self.show(self.page - 1))
        self.back.grid(row=0, column=1, padx=(0, 6))
        self.next = ttk.Button(nav, text="Next", command=self._next)
        self.next.grid(row=0, column=2)
        self.pages = [self._welcome, self._devices, self._music, self._custom, self._keys]
        self.page = 0
        self.show(0)
        place_near_pointer(self.win)

    def show(self, i):
        self.page = max(0, min(i, len(self.pages) - 1))
        for w in self.body.winfo_children():
            w.destroy()
        self.pages[self.page](self.body)
        self.step_lbl.config(text=f"Step {self.page + 1} of {len(self.pages)}")
        self.back.state(["disabled"] if self.page == 0 else ["!disabled"])
        self.next.config(text="Finish" if self.page == len(self.pages) - 1 else "Next")

    def _next(self):
        if self.pages[self.page] == self._devices and self.v_in.get() and self.v_out.get():
            self.app.set_devices(self.v_in.get(), self.v_out.get())
        if self.page == len(self.pages) - 1:
            self.app.cfg["setup_done"] = True
            self.app.save_later()
            self.win.destroy()
        else:
            self.show(self.page + 1)

    @staticmethod
    def _title(f, text):
        ttk.Label(f, text=text, style="Big.TLabel").grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))

    def _welcome(self, f):
        self._title(f, "Welcome to Music Canceller")
        note(f, "Music Canceller removes Mario Kart World's music from the game audio in real time and "
                "keeps every sound effect - so you can listen to your own music, or have it swap in "
                "custom songs that follow the race.", 1, wrap=480)
        note(f, "How it works: the game's audio comes in through your capture card. The app recognizes "
                "which song is playing (from music files you provide), lines it up to the millisecond and "
                "subtracts it, then plays the result on the output you choose.", 2, wrap=480, pady=(10, 0))
        note(f, "This guide takes a minute. You can open it again from Help → Setup Guide.", 3, wrap=480,
             pady=(10, 0))

    def _devices(self, f):
        self._title(f, "Audio devices")
        ins = [n for _, n in list_devices("input")]
        outs = [n for _, n in list_devices("output")]
        cfg = self.app.cfg

        def pick(names, saved):
            return next((n for n in names if saved and saved.lower() in n.lower()), "")

        self.v_in = tk.StringVar(value=pick(ins, cfg.get("input")))
        self.v_out = tk.StringVar(value=pick(outs, cfg.get("output")))
        ttk.Label(f, text="Capture card (the game's audio comes in here)").grid(row=1, column=0, sticky="w")
        ttk.Combobox(f, textvariable=self.v_in, values=ins, state="readonly", width=58).grid(
            row=2, column=0, sticky="w", pady=(2, 10))
        ttk.Label(f, text="Output (where you listen)").grid(row=3, column=0, sticky="w")
        ttk.Combobox(f, textvariable=self.v_out, values=outs, state="readonly", width=58).grid(
            row=4, column=0, sticky="w", pady=(2, 6))
        note(f, "Your own music must play on a different device or channel - it must not go into the "
                "capture card's input, or the app would hear it as game audio.", 5, wrap=480)

    def _music(self, f):
        self._title(f, "Music files")
        counts = {}
        for cat, _, _ in list_library():
            counts[cat] = counts.get(cat, 0) + 1
        note(f, "The app needs the game's music as FLAC files (game rips, e.g. from KHInsider - direct "
                "game rips work better than soundtrack releases). Put them in:", 1, wrap=480)
        rows = [(f"{GAME_MUSIC}/{TRACKS}", "race music (one file per song: \"DK Pass.flac\", "
                                          "\"DK Pass (Final Lap).flac\")", TRACKS),
                (f"{GAME_MUSIC}/{INTROS}", "music while approaching a track (optional)", INTROS),
                (f"{GAME_MUSIC}/{FREE_ROAM}", "free roam music (optional)", FREE_ROAM)]
        for i, (folder, what, cat) in enumerate(rows):
            ttk.Label(f, text=folder, style="Section.TLabel").grid(row=2 + i, column=0, sticky="w", pady=(8, 0))
            ttk.Label(f, text=f"{what} - {counts.get(cat, 0)} found").grid(
                row=2 + i, column=1, sticky="w", padx=(10, 0), pady=(8, 0))
        ttk.Button(f, text="Open the music files folder", command=lambda: open_path(GAME_MUSIC)).grid(
            row=5, column=0, sticky="w", pady=(14, 0))
        note(f, "New files are loaded when the app restarts (it offers to).", 6, columnspan=2, wrap=480,
             pady=(10, 0))

    def _custom(self, f):
        self._title(f, "Modes and custom music")
        for i, (mode, text) in enumerate((
                ("Disabled", "the game's audio plays unchanged."),
                ("Silenced Music", "the game's music is removed, sound effects stay."),
                ("Custom Music", "your custom songs replace the game's music, following the race - "
                                 "a song per track, its own final-lap version (sped up automatically), "
                                 "and shuffled songs for free roam."))):
            ttk.Label(f, text=mode, style="Section.TLabel").grid(row=1 + i, column=0, sticky="nw", pady=(6, 0))
            ttk.Label(f, text=text, wraplength=380, justify="left").grid(
                row=1 + i, column=1, sticky="w", padx=(10, 0), pady=(6, 0))
        note(f, "Pick the songs in the Custom Music window (button on the main window): click a track on "
                "the map.", 4, columnspan=2, wrap=480, pady=(14, 0))

    def _keys(self, f):
        self._title(f, "Hotkeys")
        note(f, "These work while the game has focus (change them in Config → Hotkeys):", 1, wrap=480)
        b = self.app.hotkey_bindings()
        r = 2
        for action, label in hotkeys.ACTIONS.items():
            if b.get(action):
                ttk.Label(f, text=b[action], style="Section.TLabel").grid(row=r, column=0, sticky="w", pady=(4, 0))
                ttk.Label(f, text=label).grid(row=r, column=1, sticky="w", padx=(12, 0), pady=(4, 0))
                r += 1
        note(f, "You're all set. Have fun racing!", r, columnspan=2, wrap=480, pady=(14, 0))


# ======================================================================================
def show_shortcuts(app):
    win = new_window(app.root, "Keyboard Shortcuts")
    f = ttk.Frame(win, padding=16)
    f.grid()
    section(f, "Global hotkeys  (work in the game; change them in Config → Hotkeys)", 0, pady=(0, 6))
    b = app.hotkey_bindings()
    r = 1
    for action, label in hotkeys.ACTIONS.items():
        ttk.Label(f, text=b.get(action) or "-", style="Section.TLabel" if b.get(action) else "Sub.TLabel").grid(
            row=r, column=0, sticky="w", pady=1)
        ttk.Label(f, text=label).grid(row=r, column=1, sticky="w", padx=(14, 0), pady=1)
        r += 1
    section(f, "In this window", r, pady=(14, 6))
    for keys, what in (("Ctrl+1 / 2 / 3", "Mode: Disabled / Silenced Music / Custom Music"),
                       ("Ctrl+D", "Audio devices"), ("Ctrl+M", "Custom Music"), ("Ctrl+,", "Config"),
                       ("Ctrl+R", "Restart"), ("Ctrl+Q", "Exit"), ("F1", "Setup Guide")):
        r += 1
        ttk.Label(f, text=keys, style="Section.TLabel").grid(row=r, column=0, sticky="w", pady=1)
        ttk.Label(f, text=what).grid(row=r, column=1, sticky="w", padx=(14, 0), pady=1)
    ttk.Button(f, text="Close", command=win.destroy).grid(row=r + 1, column=1, sticky="e", pady=(14, 0))
    place_near_pointer(win)


def show_about(app):
    win = new_window(app.root, "About Music Canceller")
    f = ttk.Frame(win, padding=20)
    f.grid()
    ttk.Label(f, text="Music Canceller", style="Big.TLabel").grid(row=0, column=0, sticky="w")
    ttk.Label(f, text=f"Version {appinfo.VERSION}", style="Sub.TLabel").grid(row=1, column=0, sticky="w")
    note(f, "Removes Mario Kart World's music from your capture card's audio in real time - sound "
            "effects stay - and can swap in your own songs that follow the race.", 2, wrap=360, pady=(12, 0))
    note(f, "Not affiliated with or endorsed by Nintendo. Music files are not included; use your own.",
         3, wrap=360, pady=(10, 0))
    bf = ttk.Frame(f)
    bf.grid(row=4, column=0, sticky="w", pady=(16, 0))
    ttk.Button(bf, text="GitHub page", command=lambda: webbrowser.open(appinfo.REPO_URL)).grid(
        row=0, column=0, padx=(0, 6))
    ttk.Button(bf, text="Close", command=win.destroy).grid(row=0, column=1)
    place_near_pointer(win)
