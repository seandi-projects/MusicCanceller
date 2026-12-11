"""Song-search settings (UI "Search settings..." -> config.json "search"): how much CPU the matcher
spends on finding a NEW song. Following the song that's already playing is not affected.

Two ways a new song gets found:
  first pass   - every song is scored at once (firstpass.py), the best few get the exact check
  in turns     - the exact check on a few songs per hop, round-robin (the original method; also
                 the backup for the moments the first pass misses)
"""

# key: (label, explanation) - shown in the settings window
HELP = {
    "first_pass": ("Fast first pass",
                   "Score every song at once, then check only the best few exactly. "
                   "Finds new songs much faster when you have many songs (free roam)."),
    "fp_window": ("Listening window (s)",
                  "How much recent audio the first pass compares. Longer = picks the right song more "
                  "often under loud sound effects, but costs more CPU and needs a bit more of the song."),
    "fp_every": ("First pass every N checks",
                 "1 = every 0.25 s. 2 = every 0.5 s (half the first-pass CPU, new songs found ~0.25 s later)."),
    "fp_every_racing": ("First pass every N checks, while racing",
                        "While a race song is being removed the next songs come from the race start / "
                        "lap jingles anyway, so the first pass can run rarely: 8 = every 2 s."),
    "fp_candidates": ("Candidates checked exactly",
                      "How many of the first pass's best songs get the exact check (~3-6 ms each)."),
    "idle_per_hop": ("In turns: songs per hop, nothing playing",
                     "Race/intro songs checked in turns per hop while no music is recognized."),
    "race_others": ("In turns: other songs per hop, racing",
                    "Other race songs checked in turns per hop while a course plays."),
    "race_free": ("In turns: free roam songs per hop, racing",
                  "Free roam songs checked in turns per hop while a course plays."),
    "free_cycle": ("In turns: free roam cycle (s)",
                   "Every free roam song gets checked once per this many seconds (while not racing)."),
    "roam_track_cycle": ("In turns: race songs cycle in free roam (s)",
                         "While free roam music plays, every race/intro song gets checked once per this "
                         "many seconds (driving into a track's intro zone)."),
}

# ranges for the UI: (min, max, step)
RANGES = {
    "fp_window": (1.0, 3.0, 0.5),
    "fp_every": (1, 4, 1),
    "fp_every_racing": (1, 40, 1),
    "fp_candidates": (1, 12, 1),
    "idle_per_hop": (0, 40, 1),
    "race_others": (0, 12, 1),
    "race_free": (0, 8, 1),
    "free_cycle": (2.0, 30.0, 1.0),
    "roam_track_cycle": (1.0, 30.0, 1.0),
}

# The original fixed numbers, without the first pass
NO_FIRST_PASS = {"first_pass": False, "fp_window": 2.0, "fp_every": 1, "fp_every_racing": 8, "fp_candidates": 5,
           "idle_per_hop": 24, "race_others": 4, "race_free": 2, "free_cycle": 4.0,
           "roam_track_cycle": 2.0}

PRESETS = {
    "Balanced (recommended)": {"first_pass": True, "fp_window": 2.0, "fp_every": 1, "fp_every_racing": 8,
                               "fp_candidates": 5, "idle_per_hop": 6, "race_others": 2, "race_free": 1,
                               "free_cycle": 12.0, "roam_track_cycle": 6.0},
    "Light (slower PC / streaming)": {"first_pass": True, "fp_window": 2.0, "fp_every": 2,
                                      "fp_every_racing": 16, "fp_candidates": 3, "idle_per_hop": 3,
                                      "race_others": 1, "race_free": 0, "free_cycle": 20.0,
                                      "roam_track_cycle": 10.0},
    # (a 3 s window locked LATER on the free-roam test - 6.0 vs 5.0 s - it needs more of the song)
    "Thorough (strong PC)": {"first_pass": True, "fp_window": 2.0, "fp_every": 1,
                                    "fp_every_racing": 2, "fp_candidates": 8, "idle_per_hop": 24,
                                    "race_others": 4, "race_free": 2, "free_cycle": 4.0,
                                    "roam_track_cycle": 2.0},
    "No First Pass": NO_FIRST_PASS,
}
DEFAULT_PRESET = "Balanced (recommended)"
DEFAULTS = PRESETS[DEFAULT_PRESET]


def clean(s):
    """Settings from config (maybe old / partial / hand-edited) -> complete, in range."""
    out = dict(DEFAULTS)
    for k, v in (s or {}).items():
        if k not in out:
            continue
        if k == "first_pass":
            out[k] = bool(v)
            continue
        lo, hi, _ = RANGES[k]
        try:
            v = float(v)                               # spinboxes give text like "2" or "2.0"
            v = int(round(v)) if isinstance(DEFAULTS[k], int) else v
        except (TypeError, ValueError):
            continue
        out[k] = min(max(v, lo), hi)
    return out


def preset_of(s):
    """Name of the preset these settings equal, else "Custom"."""
    for name, p in PRESETS.items():
        if all(s.get(k) == v for k, v in p.items()):
            return name
    return "Custom"
