"""Custom Music window: the world map (click a track to choose its music), what plays on tracks
without custom music, and Custom Free Roam Music (shuffle). TrackWindow = one course's settings."""
import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from . import swapconfig as sc
from .folders import CUSTOM_MUSIC, GAME_MUSIC, INTROS, TRACKS as TRACKS_DIR
from .shuffle import list_songs
from .ui_common import AUDIO_TYPES, bg_color, new_window, note, open_path, place_near_pointer, section

ICON_DIR = os.path.join("Icons", "Track_Icons")
BLANK_MAP = os.path.join("Icons", "mkworldmap_blank.jpg")
MAP_SCALE = 1.75            # blank map (447 x 405) shown this much bigger
ICON_SCALE = 0.172          # track icon file -> blank map (see plan.txt)
TRACK_SHUFFLE_DIR = os.path.join(CUSTOM_MUSIC, "shuffle")         # defaults for the shuffle folders
ROAM_SHUFFLE_DIR = os.path.join(CUSTOM_MUSIC, "free-roam")
FALLBACK_LABELS = {"keep": "Keep the game's music", "silence": "Silence it",
                   "shuffle": "Shuffle songs from a folder"}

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
MENU_GROUP = "Title Theme"      # menu music: counts as free roam (Custom Free Roam Music), not on the map
SMALLER_ICON = {"Rainbow Road": 0.5}      # its icon file is drawn twice as big as the others
HOVER_GROW = 1.15                          # a track icon grows this much under the mouse
HOVER_HELP = "Click a track to choose its music."
# map / menu status dots: swap music set, game music removed (no swap), no game music file yet
STATUS_COLOR = {"swap": "#2bb24c", "silence": "#9a9a9a", "off": "#d93b3b", "none": "#d93b3b"}
STATUS_TEXT = {"swap": "custom music set", "silence": "no custom music yet",
               "off": "music removal turned off", "none": "no game music file yet"}
# SNES tracks from the update share a map spot (and icon) with a Mario Kart World track:
# clicking that icon offers both. (course name in the music library, shown name)
SHARED = {
    "Boo Cinema": [("Ghost Valley", "SNES Ghost Valley")],
    "Mario Circuit": [("SNES Mario Circuit", "SNES Mario Circuit")],
    "Choco Mountain": [("Choco Island", "SNES Choco Island")],
    "Koopa Troopa Beach": [("Koopa Beach", "SNES Koopa Beach")],
    "Sky-High Sundae": [("Vanilla Lake", "SNES Vanilla Lake")],
}


def short_label(group, name):
    """Row label for a song of a course: 'Boo Cinema (Inside the Screen)' -> 'Inside the Screen'."""
    if group == MENU_GROUP:
        return "Menu music"
    rest = name[len(group):].strip()
    if rest.startswith("(") and rest.endswith(")"):
        rest = rest[1:-1]
    return rest or "Track music"



class CustomMusicWindow:
    """Tabs: Tracks (the world map - click a track to choose its music - and what plays on tracks
    without custom music) and Custom Free Roam Music."""

    def __init__(self, app):
        self.app = app
        self.win = new_window(app.root, "Custom Music")
        outer = ttk.Frame(self.win, padding=10)
        outer.grid()
        self.nb = nb = ttk.Notebook(outer)
        nb.grid(row=0, column=0)
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text="  Tracks  ")
        roam = ttk.Frame(nb, padding=12)
        nb.add(roam, text="  Custom Free Roam Music  ")
        self.notebook = nb
        bg = Image.open(BLANK_MAP).convert("RGB")
        w, h = round(bg.width * MAP_SCALE), round(bg.height * MAP_SCALE)
        self.bg = ImageTk.PhotoImage(bg.resize((w, h), Image.LANCZOS))
        self.canvas = tk.Canvas(f, width=w, height=h, highlightthickness=0)
        self.canvas.grid(row=0, column=0, columnspan=3)
        self.canvas.create_image(0, 0, image=self.bg, anchor="nw")
        self.images, self.boxes, self.items = [], {}, []
        self.looks = {}                              # canvas icon -> [(normal), (grown)]
        for group, shown, icon, x, y in TRACKS:
            im = Image.open(os.path.join(ICON_DIR, f"MKWorld_Icon_{icon}.webp")).convert("RGBA")
            bb = im.getchannel("A").point(lambda a: 255 if a > 128 else 0).getbbox()
            s = ICON_SCALE * MAP_SCALE * SMALLER_ICON.get(group, 1.0)
            cx, cy = x * MAP_SCALE, y * MAP_SCALE
            looks = []                               # (image, top-left) at normal size and grown
            for k in (s, s * HOVER_GROW):
                ph = ImageTk.PhotoImage(im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))),
                                                  Image.LANCZOS))
                self.images.append(ph)
                looks.append((ph, (cx - (bb[0] + bb[2]) / 2 * k, cy - (bb[1] + bb[3]) / 2 * k)))
            icon_id = self.canvas.create_image(*looks[0][1], image=looks[0][0], anchor="nw")
            self.looks[icon_id] = looks
            # the hit box stays the normal size (so a grown icon doesn't flicker at its edge)
            box = (cx - (bb[2] - bb[0]) / 2 * s - 2, cy - (bb[3] - bb[1]) / 2 * s - 2,
                   cx + (bb[2] - bb[0]) / 2 * s + 2, cy + (bb[3] - bb[1]) / 2 * s + 2)
            self.boxes[group] = (box, None)
            self.items.append((group, shown, box, icon_id, (cx, cy)))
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
        legend = tk.Canvas(f, height=20, highlightthickness=0, bg=bg_color())
        legend.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        x = 8
        for k, text in (("swap", STATUS_TEXT["swap"]), ("silence", STATUS_TEXT["silence"]),
                        ("off", "game music kept (turned off, or no music file)")):
            self._draw_dot(legend, x, 10, STATUS_COLOR[k])
            t = legend.create_text(x + 10, 10, text=text, anchor="w")
            x = legend.bbox(t)[2] + 18
        self._draw_more(legend, x + 8, 10)
        legend.create_text(x + 22, 10, text="more tracks here (click for the list)", anchor="w")
        self.coverage = tk.StringVar(value="")
        ttk.Label(f, textvariable=self.coverage).grid(row=1, column=1, columnspan=2, sticky="e", pady=(6, 0))
        self._fallback_row(f, 3)
        self._roam_tab(roam)
        ttk.Button(outer, text="Close", command=self.win.destroy).grid(row=1, column=0, sticky="e", pady=(10, 0))
        self.refresh_marks()
        place_near_pointer(self.win)

    # --- tracks without custom music ------------------------------------------------
    def _fallback_row(self, f, row):
        cfg = self.app.cfg
        ff = ttk.Frame(f)
        ff.grid(row=row, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        ff.columnconfigure(1, weight=1)
        ttk.Label(ff, text="Tracks without custom music:").grid(row=0, column=0, sticky="w", padx=(0, 8))
        labels = list(FALLBACK_LABELS.values())
        self.v_fallback = tk.StringVar(value=FALLBACK_LABELS.get(cfg.get("track_fallback", "keep")))
        cb = ttk.Combobox(ff, textvariable=self.v_fallback, values=labels, state="readonly", width=28)
        cb.grid(row=0, column=1, sticky="w")
        cb.bind("<<ComboboxSelected>>", lambda e: self._fallback_changed())
        self.v_tfolder = tk.StringVar(value=cfg.get("track_shuffle_folder") or TRACK_SHUFFLE_DIR)
        self.tfolder_row = self._folder_row(ff, 1, self.v_tfolder, self._fallback_changed)
        note(ff, "Applies in Custom Music mode. Silenced Music mode always removes the game's music.",
             2, columnspan=4, wrap=700)
        self._show_tfolder()

    def _show_tfolder(self):
        shuffle = self._fallback_key() == "shuffle"
        for w in self.tfolder_row:
            w.grid() if shuffle else w.grid_remove()

    def _fallback_key(self):
        return next((k for k, v in FALLBACK_LABELS.items() if v == self.v_fallback.get()), "keep")

    def _fallback_changed(self):
        self._show_tfolder()
        self.app.set_custom(track_fallback=self._fallback_key(),
                            track_shuffle_folder=self.v_tfolder.get().strip())

    def _folder_row(self, parent, row, var, changed):
        """Folder: [entry] [Browse…] [Open] + song count. Returns its widgets."""
        lbl = ttk.Label(parent, text="Folder:")
        lbl.grid(row=row, column=0, sticky="w", pady=(6, 0))
        fr = ttk.Frame(parent)
        fr.grid(row=row, column=1, columnspan=3, sticky="w", pady=(6, 0))
        e = ttk.Entry(fr, textvariable=var, width=50)
        e.grid(row=0, column=0)
        count = ttk.Label(fr, style="Sub.TLabel")

        def update_count():
            n = len(list_songs(var.get().strip()))
            count.config(text=f"{n} song{'s' if n != 1 else ''}")

        def browse():
            start = var.get() if os.path.isdir(var.get()) else os.path.abspath(CUSTOM_MUSIC)
            path = filedialog.askdirectory(parent=self.win, initialdir=start)
            if path:
                var.set(os.path.normpath(path))
                update_count()
                changed()

        e.bind("<FocusOut>", lambda ev: (update_count(), changed()))
        e.bind("<Return>", lambda ev: (update_count(), changed()))
        ttk.Button(fr, text="Browse…", command=browse).grid(row=0, column=1, padx=(6, 2))
        ttk.Button(fr, text="Open", command=lambda: open_path(var.get().strip() or CUSTOM_MUSIC)).grid(
            row=0, column=2, padx=2)
        count.grid(row=0, column=3, padx=(8, 0))
        update_count()
        return [lbl, fr]

    # --- free roam ------------------------------------------------------------------
    def _roam_tab(self, f):
        cfg = self.app.cfg
        self.v_roam = tk.BooleanVar(value=cfg.get("roam_custom", False))
        ttk.Checkbutton(f, text="Enable Custom Free Roam Music", variable=self.v_roam,
                        command=self._roam_changed).grid(row=0, column=0, columnspan=4, sticky="w")
        note(f, "In Custom Music mode, free roam music (and the menu music) is replaced by songs from "
                "this folder, shuffled. Turned off, the game's free roam music plays as normal in "
                "Custom Music mode. Silenced Music and Disabled modes work as usual.", 1, columnspan=4,
             wrap=640, pady=(4, 8))
        self.v_rfolder = tk.StringVar(value=cfg.get("roam_shuffle_folder") or ROAM_SHUFFLE_DIR)
        self._folder_row(f, 2, self.v_rfolder, self._roam_changed)
        section(f, "Songs in the folder", 3, columnspan=4, pady=(14, 4))
        lf = ttk.Frame(f)
        lf.grid(row=4, column=0, columnspan=4, sticky="nsew")
        lf.rowconfigure(0, weight=1)
        lf.columnconfigure(0, weight=1)
        f.rowconfigure(4, weight=1)
        f.columnconfigure(3, weight=1)
        self.roam_list = tk.Listbox(lf, width=86, height=16, activestyle="none")
        sb = ttk.Scrollbar(lf, orient="vertical", command=self.roam_list.yview)
        self.roam_list.configure(yscrollcommand=sb.set)
        self.roam_list.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        bf = ttk.Frame(f)
        bf.grid(row=5, column=0, columnspan=4, sticky="w", pady=(8, 0))
        ttk.Button(bf, text="Refresh list", command=lambda: (self._fill_roam_list(), self.app.rescan_shuffle())).grid(row=0, column=0, padx=(0, 6))
        ttk.Button(bf, text="Skip the playing song", command=self.app.skip_shuffle).grid(row=0, column=1)
        self._fill_roam_list()

    def _fill_roam_list(self):
        folder = self.v_rfolder.get().strip()
        self.roam_list.delete(0, "end")
        songs = list_songs(folder)
        for p in songs:
            self.roam_list.insert("end", "  " + os.path.relpath(p, folder))
        if not songs:
            self.roam_list.insert("end", "  (no songs here yet - put mp3 / flac / wav files in the folder)")

    def _roam_changed(self):
        self._fill_roam_list()
        self.app.set_custom(roam_custom=self.v_roam.get(), roam_shuffle_folder=self.v_rfolder.get().strip())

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
        groups = [g for g in self.app.layout if g != MENU_GROUP and not g.endswith("(Intro)")]
        done = sum(self.app.track_configured(g) for g in groups)
        self.coverage.set(f"Custom music: {done} of {len(groups)} tracks")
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
            self._grow(self.cur[3], False)
        self.cur = item
        if item is None:
            self.canvas.configure(cursor="")
            self.hover.set(HOVER_HELP)
            return
        group, shown, _, icon_id, _ = item
        self._grow(icon_id, True)
        self.canvas.configure(cursor="hand2")
        opts = self.choices(group, shown)
        self.hover.set(" / ".join(n for _, n in opts) + f"   ({STATUS_TEXT[self.icon_status(group)]})")

    def _grow(self, icon_id, big):
        """Show a track icon at its hover size (on top of its neighbours) or back to normal."""
        ph, (x, y) = self.looks[icon_id][1 if big else 0]
        self.canvas.itemconfigure(icon_id, image=ph)
        self.canvas.coords(icon_id, x, y)
        if big:
            self.canvas.tag_raise(icon_id)
            self.canvas.tag_raise("mark")            # status dots stay visible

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
        self.win = new_window(parent, shown)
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
                                 text=f"   No music file for this track in {GAME_MUSIC}/"
                                      f"{INTROS if group.endswith('(Intro)') else TRACKS_DIR} - nothing to remove yet.")
        self.no_file.grid(row=0, column=1, sticky="w")
        self.has_file = group in app.layout
        self._silence_changed()
        row += 1
        if not lay["songs"]:
            self.song_vars, self.v_vol, self.has_final = {}, tk.DoubleVar(value=t.get("volume", 100)), False
            self._buttons(f, row + 1)
            return

        # --- the course's songs
        tf = ttk.LabelFrame(f, text="Track music", padding=8)
        tf.grid(row=row, column=0, sticky="ew")
        self.song_vars = {}
        for i, name in enumerate(lay["songs"]):
            s = t.get("songs", {}).get(name, {})
            v_file = tk.StringVar(value=s.get("file", ""))
            v_sync = tk.BooleanVar(value=s.get("sync", group in sc.PARODIES))
            label = short_label(group, name)
            if len(lay["songs"]) == 1:
                label = "Intro music" if group.endswith("(Intro)") else "Track music"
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
            start = os.path.dirname(v_file.get()) if v_file.get() else os.path.abspath(CUSTOM_MUSIC)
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


