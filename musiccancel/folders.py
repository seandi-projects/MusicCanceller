"""Folder layout, and the one-time move from the old folder names.

    game-music/tracks      race music (FLAC rips)          was FlacFiles/Tracks
    game-music/intros      track-approach music            was FlacFiles/Intros
    game-music/free-roam   free roam music                 was FlacFiles/FreeRoam
    custom-music/          your own songs                  was SwapOuts
    game-jingles/          jingle cuts the engine listens for   was Jingles

Several caches are keyed by a file's full path (song analysis, alignment of custom songs,
final-lap renders, per-song learning). `migrate()` renames the folders AND those cache entries,
and rewrites the paths in data/config.json, so nothing has to be analysed or learned again.
"""
import glob
import hashlib
import json
import os
import re
import shutil

GAME_MUSIC = "game-music"
CUSTOM_MUSIC = "custom-music"
GAME_JINGLES = "game-jingles"
TRACKS, INTROS, FREE_ROAM = "tracks", "intros", "free-roam"      # categories = game-music subfolders

OLD_TOP = {"FlacFiles": GAME_MUSIC, "SwapOuts": CUSTOM_MUSIC, "Jingles": GAME_JINGLES}
RENAME_SUBFOLDERS = (GAME_MUSIC, CUSTOM_MUSIC)      # their direct subfolders become kebab-case too

CONFIG_PATH = os.path.join("data", "config.json")
CACHE_DIR = os.path.join("data", "cache")
RENDER_DIR = os.path.join(CACHE_DIR, "rendered")
TUNE_DIR = os.path.join("data", "tuning")


def kebab(name):
    """'FreeRoam' -> 'free-roam', 'Free Roam' -> 'free-roam', 'Misc' -> 'misc'."""
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", name)
    return re.sub(r"[\s_]+", "-", s).lower()


def _real_name(parent, name):
    """The on-disk spelling of `name` in `parent` (case-insensitive file system), or None."""
    try:
        return next((n for n in os.listdir(parent or ".") if n.lower() == name.lower()), None)
    except OSError:
        return None


def planned_moves():
    """[(old dir, new dir)] in the order to do them (top folders first)."""
    moves = []
    for old, new in OLD_TOP.items():
        if _real_name("", old) == old and _real_name("", new) is None:
            moves.append((old, new))
    tops = {new: (old if (old, new) in moves else new) for old, new in OLD_TOP.items()}
    for top in RENAME_SUBFOLDERS:
        src_top = tops.get(top, top)
        if not os.path.isdir(src_top):
            continue
        for name in sorted(os.listdir(src_top)):
            if os.path.isdir(os.path.join(src_top, name)) and kebab(name) != name:
                clash = _real_name(src_top, kebab(name))
                if clash is None or clash == name:          # (same folder, only the case differs)
                    moves.append((os.path.join(top, name), os.path.join(top, kebab(name))))
    return moves


def _mapper(moves):
    """old relative path -> new relative path, following the planned folder moves."""
    tops = [(o, n) for o, n in moves if os.sep not in o]
    subs = [(o, n) for o, n in moves if os.sep in o]

    def new_path(rel):
        parts = os.path.normpath(rel).split(os.sep)
        for o, n in tops:
            if parts[0].lower() == o.lower():
                parts[0] = n
        for o, n in subs:
            op, np_ = o.split(os.sep), n.split(os.sep)
            if len(parts) > 1 and parts[0] == op[0] and parts[1].lower() == op[1].lower():
                parts[1] = np_[1]
        return os.path.join(*parts)
    return new_path


# --- the cache keys (same formulas as refs.file_key / cache_stem, swapconfig.render_path, tuning._path)
def _file_key(abs_path, st, version):
    return f"{abs_path}|{st.st_size}|{st.st_mtime_ns}|v{version}"


def _digest(text, n):
    return hashlib.sha1(text.encode()).hexdigest()[:n]


def _cache_prefix(path):
    return re.sub(r"[^A-Za-z0-9]+", "_", os.path.splitext(os.path.basename(path))[0])[:48]


def _key_renames(files, new_path, cfg, version):
    """[(old file, new file)] for every cache / learning entry whose key contains a moved path."""
    root = os.path.abspath(".")
    stats = {}
    for f in files:
        try:
            stats[f] = os.stat(f)
        except OSError:
            pass

    def keys(f):              # (old key, new key) of a file that is moving (or not)
        st = stats.get(f) or os.stat(f)
        new = new_path(os.path.relpath(f, root)) if os.path.abspath(f).startswith(root + os.sep) else f
        return _file_key(os.path.abspath(f), st, version), _file_key(os.path.join(root, new), st, version)

    out = []
    index = {}                                   # "<prefix>-<digest>" -> its cache files
    for f in glob.glob(os.path.join(CACHE_DIR, "*")):
        stem, dot, _ = os.path.basename(f).partition(".")
        if dot:
            index.setdefault(stem, []).append(os.path.basename(f))

    def rename_stem(prefix, d_old, d_new):
        if d_old == d_new:
            return
        for name in index.get(f"{prefix}-{d_old}", ()):
            out.append((os.path.join(CACHE_DIR, name),
                        os.path.join(CACHE_DIR, f"{prefix}-{d_new}" + name[len(prefix) + 13:])))

    flacs = [f for f in files if f.lower().endswith(".flac") and os.path.normpath(f).split(os.sep)[0] == "FlacFiles"]
    swaps = [f for f in files if os.path.normpath(f).split(os.sep)[0] == "SwapOuts"]
    swaps += glob.glob(os.path.join(RENDER_DIR, "*.flac"))
    for t in (cfg or {}).get("tracks", {}).values():
        extra = [s.get("file") for s in t.get("songs", {}).values()] + [t.get("final_file")]
        swaps += [p for p in extra if p and os.path.isfile(p) and p not in swaps]
    flac_keys = {f: keys(f) for f in flacs}

    # song analysis (+ first-pass features): data/cache/<name>-<sha1(key)[:12]>.*
    for f, (k_old, k_new) in flac_keys.items():
        rename_stem(_cache_prefix(f), _digest(k_old, 12), _digest(k_new, 12))
    # custom song alignment: stem of the swap file, extra = "|align|" + the FLAC's key + "|True/False"
    for s in swaps:
        try:
            s_old, s_new = keys(s)
        except OSError:
            continue
        prefix = _cache_prefix(s)
        if not any(e.startswith(prefix + "-") for e in index):
            continue
        for f, (k_old, k_new) in flac_keys.items():
            for flag in ("True", "False"):
                rename_stem(prefix, _digest(f"{s_old}|align|{k_old}|{flag}", 12),
                            _digest(f"{s_new}|align|{k_new}|{flag}", 12))
    # final-lap renders: data/cache/rendered/<sha1(abs path|size|mtime|pitch|tempo)[:16]>.flac
    from .swapconfig import FINAL_PITCH, final_tempo
    for group, t in (cfg or {}).get("tracks", {}).items():
        srcs = [s.get("file") for s in t.get("songs", {}).values()]
        pitch = t.get("final_pitch", FINAL_PITCH)
        tempo = t.get("final_tempo", final_tempo(group))
        for src in {p for p in srcs if p and os.path.isfile(p)}:
            st = os.stat(src)
            rel = os.path.relpath(src, root) if os.path.abspath(src).startswith(root + os.sep) else None
            if rel is None or new_path(rel) == rel:
                continue
            tail = f"|{st.st_size}|{st.st_mtime_ns}|{pitch:.3f}|{tempo:.3f}"
            old = os.path.join(RENDER_DIR, _digest(os.path.abspath(src) + tail, 16) + ".flac")
            new = os.path.join(RENDER_DIR, _digest(os.path.join(root, new_path(rel)) + tail, 16) + ".flac")
            if os.path.isfile(old):
                out.append((old, new))
    # per-song learning: data/tuning/<name>-<sha1(relative path as the library lists it)[:8]>.npz
    for f in flacs:
        rel = os.path.normpath(f)
        name = re.sub(r"^[\d-]+\.\s*", "", os.path.splitext(os.path.basename(f))[0])
        base = re.sub(r"[^A-Za-z0-9]+", "_", name)[:48]
        old = os.path.join(TUNE_DIR, f"{base}-{_digest(rel, 8)}.npz")
        new = os.path.join(TUNE_DIR, f"{base}-{_digest(new_path(rel), 8)}.npz")
        if old != new and os.path.isfile(old):
            out.append((old, new))
    return out


def _fix_config_paths(cfg, new_path):
    """Rewrite paths into the moved folders. Paths into a SwapOuts folder that doesn't exist (an old
    copy of the app) are pointed at the same file here if it exists."""
    root = os.path.abspath(".")
    changed = [0]

    def fix(p):
        if not isinstance(p, str) or not p or not (os.sep in p or "/" in p):
            return p
        norm = os.path.normpath(p)
        absn = os.path.abspath(norm)
        rel = os.path.relpath(absn, root) if absn.lower().startswith(root.lower() + os.sep) else None
        if rel is not None and not rel.startswith(".."):
            new = new_path(rel)
            if new != rel:
                changed[0] += 1
                return os.path.join(root, new) if os.path.isabs(norm) else new
            return p
        if not os.path.exists(norm):                       # e.g. ...\MusicCancelerLive\SwapOuts\x.mp3
            parts = norm.split(os.sep)
            low = [x.lower() for x in parts]
            for top in ("swapouts", CUSTOM_MUSIC):
                if top not in low:
                    continue
                tail = parts[low.index(top) + 1:]
                if not tail:
                    continue
                old_here = os.path.join(_real_name("", "SwapOuts") or "SwapOuts", *tail)
                new_here = os.path.join(CUSTOM_MUSIC, *[kebab(x) for x in tail[:-1]], tail[-1])
                if os.path.isfile(old_here):               # not moved yet: where it will be
                    changed[0] += 1
                    return os.path.join(root, new_path(old_here))
                if os.path.isfile(new_here):
                    changed[0] += 1
                    return os.path.join(root, new_here)
        return p

    def walk(o):
        if isinstance(o, dict):
            return {k: walk(v) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v) for v in o]
        return fix(o)
    return walk(cfg), changed[0]


def pending():
    """Old folders that still need renaming (a failed or not yet run migrate)."""
    return [old for old, new in OLD_TOP.items() if _real_name("", old) == old and _real_name("", new) is None]


def migrate(log=print):
    """Move the old folders to the new layout (once). Safe to call at every start."""
    moves = planned_moves()
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        cfg = None
    new_path = _mapper(moves)
    if cfg is not None:                          # stale paths into an old copy of the app, even without moves
        fixed, n_fixed = _fix_config_paths(cfg, new_path)
    else:
        fixed, n_fixed = None, 0
    if not moves and not n_fixed:
        return False
    if moves:
        from .refs import CACHE_VERSION
        files = [p for old, _ in moves if os.sep not in old
                 for p in glob.glob(os.path.join(old, "**", "*"), recursive=True) if os.path.isfile(p)]
        renames = _key_renames(files, new_path, cfg, CACHE_VERSION)
        done = []
        try:
            for old, new in moves:
                os.rename(old, new)                  # also fine for a case-only rename
                done.append((old, new))
        except OSError as e:
            for old, new in reversed(done):          # all or nothing: put back what moved
                try:
                    os.rename(new, old)
                except OSError:
                    pass
            if log:
                log(f"folder rename skipped ({e}); close Explorer windows / players using these folders "
                    "and restart")
            return False
        n = 0
        for old, new in renames:
            try:
                if not os.path.exists(new):
                    os.replace(old, new)
                    n += 1
            except OSError:
                pass
        if log:
            log("moved folders: " + ", ".join(f"{o} -> {n_}" for o, n_ in moves)
                + f"; carried over {n} cache / learning files")
    if cfg is not None and n_fixed:
        shutil.copy(CONFIG_PATH, CONFIG_PATH.replace(".json", ".before-folder-rename.json"))
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(fixed, f, indent=1)
        os.replace(tmp, CONFIG_PATH)
        if log:
            log(f"settings: updated {n_fixed} file paths")
    return True
