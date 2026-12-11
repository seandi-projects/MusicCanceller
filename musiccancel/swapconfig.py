"""Swap-out settings chosen in the UI: which file replaces which song, per-track volume, and the
final-lap music (a custom file, or the track's music re-pitched / sped up). Saved in
data/config.json together with the device choice and the dashboard switches."""
import copy
import glob
import hashlib
import json
import os
import re
import subprocess

from .folders import CUSTOM_MUSIC
from .refs import file_key, group_of, is_cached
from .swap import AUDIO_EXT, Swap, _norm, ffmpeg_exe

CONFIG_PATH = os.path.join("data", "config.json")
RENDER_DIR = os.path.join("data", "cache", "rendered")
FINAL_PITCH = 1.0       # semitones: default final-lap version of the track music ...
FINAL_TEMPO = 20.0      # ... % faster (Audacity-style tempo change), unless measured below
# How much faster each course's own "(Final Lap)" song is than its normal song (loop-length ratio
# of the rips; a chroma time-stretch fit agrees to 0.1 %, and also finds +1 semitone everywhere).
# Courses with per-lap songs (DK Spaceport, Rainbow Road) use FINAL_TEMPO.
TRACK_FINAL_TEMPO = {
    "Acorn Heights": 16.1, "Airship Fortress": 20.0, "Boo Cinema": 12.4, "Bowser's Castle": 14.4,
    "Cheep Cheep Falls": 21.1, "Choco Mountain": 14.7, "Crown City": 21.1, "DK Pass": 16.3,
    "Dandelion Depths": 11.8, "Desert Hills": 23.1, "Dino Dino Jungle": 12.4,
    "Dry Bones Burnout": 23.1, "Faraway Oasis": 12.8, "Great _ Block Ruins": 15.1,
    "Koopa Troopa Beach": 21.0, "Mario Bros. Circuit": 20.1, "Mario Circuit": 20.0,
    "Moo Moo Meadows": 20.3, "Peach Beach": 16.0, "Peach Stadium": 15.0,
    "Salty Salty Speedway": 20.5, "Shy Guy Bazaar": 28.6, "Sky-High Sundae": 27.4,
    "Starview Peak": 15.3, "Toad's Factory": 15.0, "Wario Shipyard": 17.1, "Wario Stadium": 17.1,
    "Whistlestop Summit": 17.1, "SNES Mario Circuit": 29.5,
    "Choco Island": 32.0, "Vanilla Lake": 31.3, "Koopa Beach": 32.0,
}


def final_tempo(group):
    """Default final-lap tempo change (%) for a course."""
    return TRACK_FINAL_TEMPO.get(group, FINAL_TEMPO)
# per the user: these swap-outs are parodies that follow the original song; everything else in
# custom-music/ is entirely different music (plays through on its own)
# menu music counts as free roam now (Custom Free Roam Music shuffles it): no per-track swap
NO_SWAP_GROUPS = {"Title Theme"}
PARODIES = {"Crown City", "Airship Fortress", "Sky-High Sundae", "Boo Cinema"}

DEFAULTS = {"version": 2, "input": "WARRKY", "output": "SteelSeries Sonar - Gaming", "silencer": True,
            "swap_on": False, "swap_volume": 156, "output_volume": 100, "intros_on": True,
            "freeroam_on": True, "tracks": {}}


def track_layout(cues):
    """{course: {"songs": [regular song names], "finals": [(final-lap song, its base song)]}}.
    The final-lap song is "<song> (Final Lap)", else the highest "(Lap N)" (Rainbow Road).
    A course's intro ("<course> (Intro)", game-music/intros) gets its own entry with its own settings
    (the engine still treats it as part of the course)."""
    groups = {}
    for c in cues:
        groups.setdefault(c.name if c.name.endswith("(Intro)") else c.group, []).append(c.name)
    out = {}
    for g, names in groups.items():
        finals = [n for n in names if n.endswith("(Final Lap)")]
        if not finals:
            laps = [(int(m.group(1)), n) for n in names for m in [re.search(r"\(Lap (\d+)\)$", n)] if m]
            if len(laps) > 1:
                finals = [max(laps)[1]]
        songs = [n for n in names if n not in finals]
        first = next((n for n in songs if n == g or n.endswith("(Lap 1)")), songs[0] if songs else None)
        out[g] = {"songs": songs,
                  "finals": [(f, f[:-len(" (Final Lap)")] if f[:-len(" (Final Lap)")] in songs else first)
                             for f in finals]}
    return out


def new_track(group):
    return {"silence": True, "volume": 100, "songs": {}, "final_custom": False, "final_file": "",
            "final_sync": group in PARODIES, "final_pitch": FINAL_PITCH, "final_tempo": final_tempo(group)}


def default_config(cues, swaps_dir=CUSTOM_MUSIC):
    """First run: start from the files already in custom-music/ (matched by song name)."""
    cfg = copy.deepcopy(DEFAULTS)
    layout = track_layout(cues)
    final_of = {f: g for g, lay in layout.items() for f, _ in lay["finals"]}
    names = sorted((c.name for c in cues), key=lambda n: -len(_norm(n)))     # longest name first
    for path in sorted(glob.glob(os.path.join(swaps_dir, "*"))):
        if not path.lower().endswith(AUDIO_EXT):
            continue
        fname = _norm(os.path.splitext(os.path.basename(path))[0])
        name = next((n for n in names if _norm(n) in fname), None)
        if name is None:
            continue
        group = next(c.group for c in cues if c.name == name)
        t = cfg["tracks"].setdefault(group, new_track(group))
        if name in final_of:
            if not t["final_file"]:
                # an existing final-lap swap is already a final-lap version: play it as it is
                t.update(final_custom=True, final_file=os.path.abspath(path), final_pitch=0.0,
                         final_tempo=0.0)
        elif name not in t["songs"]:
            t["songs"][name] = {"file": os.path.abspath(path), "sync": group in PARODIES}
    return cfg


def peek(key, default=None):
    """One setting, readable before the songs are loaded (e.g. which categories to load)."""
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            return json.load(f).get(key, default)
    except (OSError, ValueError):
        return default


def load_config(cues):
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        cfg = default_config(cues)
        save_config(cfg)
    for k, v in DEFAULTS.items():
        cfg.setdefault(k, copy.deepcopy(v))
    if cfg.get("version", 1) < 2:
        # v2: per-course final-lap tempos. Tracks still on the old flat default get theirs.
        for group, t in cfg["tracks"].items():
            if t.get("final_tempo") == FINAL_TEMPO and t.get("final_pitch") == FINAL_PITCH:
                t["final_tempo"] = final_tempo(group)
        cfg["version"] = 2
        save_config(cfg)
    return cfg


def set_value(key, value):
    """Change one setting in the saved file (only if there is one: a missing file means first run)."""
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        return
    cfg[key] = value
    save_config(cfg)


def save_config(cfg):
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=1)
    os.replace(tmp, CONFIG_PATH)


def render_path(src, semitones, tempo_pct):
    """Where render() keeps that version (src itself when nothing changes)."""
    if abs(semitones) < 1e-3 and abs(tempo_pct) < 1e-3:
        return src
    st = os.stat(src)
    key = f"{os.path.abspath(src)}|{st.st_size}|{st.st_mtime_ns}|{semitones:.3f}|{tempo_pct:.3f}"
    return os.path.join(RENDER_DIR, hashlib.sha1(key.encode()).hexdigest()[:16] + ".flac")


def render(src, semitones, tempo_pct, log=print):
    """src re-pitched by `semitones` and sped up by `tempo_pct` % (independently, ffmpeg's
    rubberband), cached in data/cache/rendered/. Returns the file to play."""
    out = render_path(src, semitones, tempo_pct)
    if out == src or os.path.exists(out):
        return out
    os.makedirs(RENDER_DIR, exist_ok=True)
    log(f"rendering {os.path.basename(src)} at {semitones:+.2f} semitones, {tempo_pct:+.1f}% tempo ...")
    part = out + ".part.flac"
    af = f"rubberband=tempo={1 + tempo_pct / 100:.6f}:pitch={2 ** (semitones / 12):.6f}:pitchq=quality"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-i", src, "-af", af, "-ar", "48000", "-ac", "2",
                    part], check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    os.replace(part, out)
    return out


def track_jobs(group, layout, t):
    """The swaps one course's settings ask for: [(song, source file, sync, (pitch, tempo) or None)]
    (pitch/tempo: a final-lap version rendered from the track music)."""
    if group not in layout:
        return []
    jobs = []
    songs = t.get("songs", {})
    for name in layout[group]["songs"]:
        s = songs.get(name)
        if s and s.get("file"):
            jobs.append((name, s["file"], s.get("sync", False), None))
    pitch, tempo = t.get("final_pitch", FINAL_PITCH), t.get("final_tempo", final_tempo(group))
    for final, base in layout[group]["finals"]:
        if t.get("final_custom") and t.get("final_file"):
            jobs.append((final, t["final_file"], t.get("final_sync", False), None))
            continue
        # no custom final-lap music: the track's own music, re-pitched and sped up
        files = [songs.get(n, {}).get("file") for n in [base] + layout[group]["songs"]]
        src = next((f for f in files if f), None)
        if src and os.path.exists(src):
            jobs.append((final, src, False, (pitch, tempo)))
    return jobs


# rough seconds per step, for the loading window's time estimate (corrected while loading)
COST_SONG_CACHED, COST_SONG_NEW = 0.03, 0.8
COST_SWAP_CACHED, COST_SWAP_AUDIO, COST_SWAP_ALIGN, COST_RENDER = 0.05, 1.0, 3.0, 8.0


def job_cost(job, cue_path):
    """Expected seconds to set up one swap: much more when its files aren't cached yet."""
    name, src, sync, rend = job
    try:
        path = render_path(src, *rend) if rend else src
        if rend and path != src and not os.path.exists(path):
            return COST_SWAP_CACHED + COST_RENDER + COST_SWAP_AUDIO + COST_SWAP_ALIGN
        cost = COST_SWAP_CACHED + (0 if is_cached(path) else COST_SWAP_AUDIO)
        if not is_cached(path, "|align|" + file_key(cue_path) + "|True"):
            cost += COST_SWAP_ALIGN
        return cost
    except OSError:
        return COST_SWAP_CACHED


def plan_all(items, cfg):
    """Before loading: [(group, job, expected seconds)] for every swap, from list_library items."""
    cues = [type("C", (), {"name": n, "group": group_of(n), "path": p})() for _, p, n in items]
    layout, paths = track_layout(cues), {c.name: c.path for c in cues}
    return [(g, job, job_cost(job, paths[job[0]])) for g, t in cfg.get("tracks", {}).items()
            if g not in NO_SWAP_GROUPS for job in track_jobs(g, layout, t)]


def build_track(group, cues_by_name, layout, t, log=print, progress=None):
    """Swaps for one course from its settings: {song name: Swap}. progress(job) before each."""
    vol = t.get("volume", 100) / 100
    out = {}
    for job in track_jobs(group, layout, t):
        name, src, sync, rend = job
        if progress:
            progress(job)
        try:
            path = render(src, *rend, log) if rend else src
        except (OSError, subprocess.CalledProcessError) as e:
            log(f"swap: {name}: couldn't make the final-lap version: {e}")
            continue
        if not os.path.exists(path):
            log(f"swap: {name}: file not found: {path}")
            continue
        try:
            out[name] = Swap(cues_by_name[name], path, log=log, volume=vol, sync=sync)
            if rend:
                out[name].source = src           # rendered copies have hashed names: show the original
        except Exception as e:                         # noqa: BLE001 - keep going with the rest
            log(f"swap: {name}: couldn't load '{os.path.basename(path)}': {e}")
    return out


def build_all(cues, cfg, log=print, progress=None):
    """Every course's swaps. progress(group, job) is called before each swap is set up."""
    layout = track_layout(cues)
    by_name = {c.name: c for c in cues}
    swaps = {}
    for group, t in cfg.get("tracks", {}).items():
        if group in NO_SWAP_GROUPS:
            continue
        swaps.update(build_track(group, by_name, layout, t, log,
                                 None if progress is None else (lambda job, g=group: progress(g, job))))
    return swaps
