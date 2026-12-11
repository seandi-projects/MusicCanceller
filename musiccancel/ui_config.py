"""Config window: Audio Devices, Misc, Lock-On (song search), Hotkeys, Advanced."""
import tkinter as tk
from tkinter import messagebox, ttk

from . import audio_io, hotkeys, searchcfg
from .audio_io import list_devices
from .ui_common import HOP_MS, new_window, note, place_near_pointer, section

TABS = ["devices", "misc", "lockon", "hotkeys", "advanced"]

# Advanced settings: key -> (label, explanation, min, max, step, default)
ADVANCED = {
    "max_behind": ("Catch-up limit (s)",
                   "If the canceller falls this far behind (busy PC), it skips ahead to the newest audio.",
                   0.1, 2.0, 0.1, audio_io.MAX_BEHIND),
    "buffer_ms": ("Output buffer (ms)",
                  "Audio kept ready for your headphones. Lower = less delay, higher = fewer crackles.",
                  10, 100, 10, round(audio_io.TARGET_FILL / audio_io.SR * 1000)),
    "in_latency_ms": ("Capture buffer (ms)",
                      "Room for the capture card's audio to arrive late. Raise it if 'Lost audio' counts up "
                      "while streaming.", 10, 200, 10, round(audio_io.IN_LATENCY * 1000)),
}


def advanced_settings(cfg):
    """Advanced settings from config, complete and in range (+ "high_priority")."""
    a = dict(cfg.get("advanced") or {})
    out = {}
    for k, (_, _, lo, hi, _, default) in ADVANCED.items():
        try:
            out[k] = min(max(float(a.get(k, default)), lo), hi)
        except (TypeError, ValueError):
            out[k] = default
    out["high_priority"] = bool(a.get("high_priority", True))
    return out


class ConfigWindow:
    def __init__(self, app, tab="devices"):
        self.app = app
        self.win = new_window(app.root, "Config")
        outer = ttk.Frame(self.win, padding=10)
        outer.grid()
        self.nb = ttk.Notebook(outer)
        self.nb.grid(row=0, column=0, sticky="nsew")
        self.tabs = {}
        for key, title, build in (("devices", "Audio Devices", self._devices_tab),
                                  ("misc", "Misc", self._misc_tab),
                                  ("lockon", "Lock-On", self._lockon_tab),
                                  ("hotkeys", "Hotkeys", self._hotkeys_tab),
                                  ("advanced", "Advanced", self._advanced_tab)):
            f = ttk.Frame(self.nb, padding=14)
            f.columnconfigure(1, weight=1)
            self.nb.add(f, text=f"  {title}  ")
            self.tabs[key] = f
            build(f)
        ttk.Button(outer, text="Close", command=self.close).grid(row=1, column=0, sticky="e", pady=(10, 0))
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.select(tab)
        place_near_pointer(self.win)
        self._tick()

    def select(self, tab):
        if tab in self.tabs:
            self.nb.select(self.tabs[tab])

    def close(self):
        self.win.destroy()

    # --- Audio Devices ---------------------------------------------------------------
    def _devices_tab(self, f):
        cfg = self.app.cfg
        ins = [n for _, n in list_devices("input")]
        outs = [n for _, n in list_devices("output")]

        def pick(names, saved):
            return next((n for n in names if saved and saved.lower() in n.lower()), "")

        self.v_in = tk.StringVar(value=pick(ins, cfg.get("input")))
        self.v_out = tk.StringVar(value=pick(outs, cfg.get("output")))
        section(f, "Game audio in (capture card)", 0)
        ttk.Combobox(f, textvariable=self.v_in, values=ins, state="readonly", width=62).grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(4, 12))
        section(f, "Output (where you hear it)", 2)
        ttk.Combobox(f, textvariable=self.v_out, values=outs, state="readonly", width=62).grid(
            row=3, column=0, columnspan=3, sticky="w", pady=(4, 6))
        note(f, "Your own music (Spotify etc.) must NOT go into the capture card's input - only the "
                "game's audio. Pick the output you listen on (e.g. a Sonar / Voicemeeter channel).", 4)
        bf = ttk.Frame(f)
        bf.grid(row=5, column=0, columnspan=3, sticky="w", pady=(12, 0))
        ttk.Button(bf, text="Apply", command=self._apply_devices).grid(row=0, column=0, padx=(0, 6))
        ttk.Button(bf, text="Test output", command=self.app.test_output).grid(row=0, column=1)

    def _apply_devices(self):
        if not self.v_in.get() or not self.v_out.get():
            messagebox.showwarning("Audio devices", "Pick both devices.", parent=self.win)
            return
        self.app.set_devices(self.v_in.get(), self.v_out.get())

    # --- Misc ----------------------------------------------------------------------------
    def _misc_tab(self, f):
        app = self.app
        section(f, "Music removal", 0)
        ttk.Checkbutton(f, text="Extra cleanup  (turns down leftover music)", variable=app.v_cleanup,
                        command=app._on_cleanup).grid(row=1, column=0, columnspan=3, sticky="w", pady=(6, 0))
        note(f, "After subtracting the music, also turns down what's left of it. Sound effects get "
                "very slightly quieter.", 2)
        section(f, "Song libraries", 3, pady=(16, 0))
        ttk.Checkbutton(f, text="Intro music", variable=app.v_intros,
                        command=app._on_intros).grid(row=4, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Checkbutton(f, text="Free roam music", variable=app.v_roam,
                        command=app._on_roam).grid(row=5, column=0, columnspan=3, sticky="w", pady=(4, 0))
        note(f, "Songs are loaded when the app starts; turning a library off saves memory and "
                "start-up time.", 6)

    # --- Lock-On (song search) -------------------------------------------------------------
    def _lockon_tab(self, f):
        self.lockon = LockOnTab(f, self.app)

    # --- Hotkeys ----------------------------------------------------------------------------
    def _hotkeys_tab(self, f):
        note(f, "Global keys: they work while the game or OBS has focus. Click a box and press the "
                "keys (e.g. Ctrl+Alt+M); Delete / Backspace clears it.", 0, wrap=460, pady=(0, 10))
        current = self.app.hotkey_bindings()
        self.hk_vars = {}
        for r, (action, label) in enumerate(hotkeys.ACTIONS.items(), start=1):
            ttk.Label(f, text=label).grid(row=r, column=0, sticky="w", padx=(0, 12), pady=2)
            v = tk.StringVar(value=current.get(action, ""))
            e = ttk.Entry(f, textvariable=v, width=20, justify="center")
            e.grid(row=r, column=1, sticky="w", pady=2)
            e.bind("<KeyPress>", lambda ev, v=v: self._record_key(ev, v))
            self.hk_vars[action] = v
        r = len(hotkeys.ACTIONS) + 1
        bf = ttk.Frame(f)
        bf.grid(row=r, column=0, columnspan=3, sticky="w", pady=(12, 0))
        ttk.Button(bf, text="Apply", command=self._apply_hotkeys).grid(row=0, column=0, padx=(0, 6))
        ttk.Button(bf, text="Defaults", command=self._default_hotkeys).grid(row=0, column=1)
        self.hk_status = tk.StringVar(value="")
        ttk.Label(f, textvariable=self.hk_status, foreground="#c62828", wraplength=460).grid(
            row=r + 1, column=0, columnspan=3, sticky="w", pady=(8, 0))

    @staticmethod
    def _record_key(ev, v):
        if ev.keysym in ("BackSpace", "Delete") and not ev.state & 0x20004:
            v.set("")
            return "break"
        combo = hotkeys.from_tk(ev)
        if combo is not None:
            v.set(combo)
        return "break"                          # don't type into the box

    def _default_hotkeys(self):
        for a, v in self.hk_vars.items():
            v.set(hotkeys.DEFAULTS.get(a, ""))

    def _apply_hotkeys(self):
        bindings = {a: v.get() for a, v in self.hk_vars.items() if v.get()}
        combos = list(bindings.values())
        dupes = sorted({c for c in combos if combos.count(c) > 1})
        if dupes:
            self.hk_status.set("Used twice: " + ", ".join(dupes))
            return
        failed = self.app.set_hotkeys(bindings)
        self.hk_status.set("" if not failed else
                           "Windows refused " + ", ".join(failed) + " - another program uses it. Pick another.")

    # --- Advanced --------------------------------------------------------------------------
    def _advanced_tab(self, f):
        a = advanced_settings(self.app.cfg)
        self.adv_vars = {}
        r = 0
        for key, (label, text, lo, hi, step, _) in ADVANCED.items():
            ttk.Label(f, text=label).grid(row=r, column=0, sticky="w", padx=(0, 12))
            v = tk.StringVar(value=f"{a[key]:g}")
            ttk.Spinbox(f, from_=lo, to=hi, increment=step, textvariable=v, width=7).grid(
                row=r, column=1, sticky="w")
            note(f, text, r + 1, pady=(0, 8))
            self.adv_vars[key] = v
            r += 2
        self.v_prio = tk.BooleanVar(value=a["high_priority"])
        ttk.Checkbutton(f, text="High process priority", variable=self.v_prio).grid(
            row=r, column=0, columnspan=3, sticky="w")
        note(f, "Keeps the game, OBS etc. from starving the audio. Applies at the next start.", r + 1,
             pady=(0, 8))
        bf = ttk.Frame(f)
        bf.grid(row=r + 2, column=0, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Button(bf, text="Apply  (restarts the audio)", command=self._apply_advanced).grid(
            row=0, column=0, padx=(0, 6))
        ttk.Button(bf, text="Defaults", command=self._default_advanced).grid(row=0, column=1)

    def _default_advanced(self):
        for key, (*_, default) in ADVANCED.items():
            self.adv_vars[key].set(f"{default:g}")
        self.v_prio.set(True)

    def _apply_advanced(self):
        raw = {k: v.get() for k, v in self.adv_vars.items()}
        raw["high_priority"] = self.v_prio.get()
        s = advanced_settings({"advanced": raw})
        for k, v in self.adv_vars.items():
            v.set(f"{s[k]:g}")
        self.app.set_advanced(s)

    def _tick(self):
        if not self.win.winfo_exists():
            return
        self.lockon.tick()
        self.win.after(500, self._tick)


class LockOnTab:
    """How hard the matcher works to find a NEW song: a preset, or each number by hand. Changes
    apply right away, so the load line at the bottom shows what they cost."""

    def __init__(self, f, app):
        self.app = app
        self.s = searchcfg.clean(app.cfg.get("search"))
        self._setting = False                        # True while filling in a preset
        ttk.Label(f, text="Preset").grid(row=0, column=0, sticky="w")
        self.v_preset = tk.StringVar(value=searchcfg.preset_of(self.s))
        cb = ttk.Combobox(f, textvariable=self.v_preset, state="readonly", width=34,
                          values=list(searchcfg.PRESETS) + ["Custom"])
        cb.grid(row=0, column=1, sticky="w", padx=(8, 0))
        cb.bind("<<ComboboxSelected>>", self._on_preset)
        note(f, "How quickly a NEW song is recognized, and how much CPU that takes. The song already "
                "playing is followed the same way.", 1, columnspan=2, wrap=480, pady=(6, 4))
        ttk.Separator(f).grid(row=2, column=0, columnspan=2, sticky="ew", pady=6)
        self.vars = {}
        r = 3
        for key, (label, help_text) in searchcfg.HELP.items():
            if key == "first_pass":
                v = tk.BooleanVar(value=self.s[key])
                ttk.Checkbutton(f, text=label, variable=v, command=self._changed).grid(
                    row=r, column=0, columnspan=2, sticky="w")
            else:
                lo, hi, step = searchcfg.RANGES[key]
                v = tk.StringVar(value=self._fmt(self.s[key]))
                ttk.Label(f, text=label).grid(row=r, column=0, sticky="w")
                w = ttk.Spinbox(f, from_=lo, to=hi, increment=step, textvariable=v, width=7,
                                command=self._changed)
                w.grid(row=r, column=1, sticky="w", padx=(8, 0))
                w.bind("<FocusOut>", lambda e: self._changed())
                w.bind("<Return>", lambda e: self._changed())
            ttk.Label(f, text=help_text, wraplength=480, style="Sub.TLabel").grid(
                row=r + 1, column=0, columnspan=2, sticky="w", pady=(0, 4))
            self.vars[key] = v
            r += 2
        if app.eng is not None and app.eng.matcher.first is None:
            ttk.Label(f, text="The first pass isn't available (songs loaded without it).",
                      foreground="#d93b3b").grid(row=r, column=0, columnspan=2, sticky="w")
            r += 1
        ttk.Separator(f).grid(row=r, column=0, columnspan=2, sticky="ew", pady=6)
        self.load = tk.StringVar(value="")
        ttk.Label(f, textvariable=self.load, wraplength=480).grid(row=r + 1, column=0, columnspan=2, sticky="w")

    @staticmethod
    def _fmt(v):
        return f"{v:g}" if isinstance(v, float) else str(v)

    def _read(self):
        s = {}
        for key, v in self.vars.items():
            try:
                s[key] = v.get()
            except (tk.TclError, ValueError):
                s[key] = self.s[key]
        return searchcfg.clean(s)

    def _changed(self):
        if self._setting:
            return
        s = self._read()
        for key, v in self.vars.items():                  # show the cleaned (in range) values
            if key != "first_pass" and v.get() != self._fmt(s[key]):
                v.set(self._fmt(s[key]))
        if s != self.s:
            self.s = s
            self.app.apply_search(s)
        self.v_preset.set(searchcfg.preset_of(s))

    def _on_preset(self, _=None):
        p = searchcfg.PRESETS.get(self.v_preset.get())
        if p is None:                                      # "Custom": keep the current numbers
            return
        self._setting = True
        for key, v in self.vars.items():
            v.set(p[key] if key == "first_pass" else self._fmt(p[key]))
        self._setting = False
        self._changed()

    def tick(self):
        mt, eng = self.app.mt, self.app.eng
        if mt is None or eng is None:
            return
        busy = mt.skipped / mt.hops if mt.hops else 0.0
        fp = eng.matcher.first_ms if eng.search["first_pass"] and eng.matcher.first is not None else None
        text = (f"Matcher: {mt.avg_ms:.0f} ms per check on average (one check every {HOP_MS} ms)"
                + (f", first pass {fp:.0f} ms" if fp else "")
                + f".  Skipped because it was still busy: {busy:.0%}.")
        if busy >= 0.05:
            text += "  Too slow for this PC: try the Light preset or fewer songs per check."
        self.load.set(text)
