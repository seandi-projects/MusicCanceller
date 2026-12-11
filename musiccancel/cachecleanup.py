"""Startup cleanup of data/cache. Song / swap analysis is cached per file and never deleted when the
file goes away (renamed, removed, replaced by a new rip), and every pitch/tempo setting tried for a
final-lap swap leaves a rendered copy behind. This removes:
  - data/cache/<name>-<hash>.*  whose <name> belongs to no existing file: FLACs (every category, also
    ones switched off), custom-music/, files picked in the swap settings, rendered final-lap versions kept
  - data/cache/rendered/<hash>.flac  that no current swap setting uses (and unfinished *.part.flac)
Everything removed is rebuilt automatically if it's needed again. Only files matching those name
patterns are touched. Without a readable config.json, rendered files are left alone."""
import glob
import json
import os
import re

from . import swapconfig as sc
from .folders import CUSTOM_MUSIC, GAME_MUSIC, OLD_TOP
from .refs import CACHE_DIR, cache_prefix, group_of, list_library
from .swap import AUDIO_EXT

ENTRY = re.compile(r"^(?P<prefix>[A-Za-z0-9_]+)-[0-9a-f]{12}\.(json|npy|low\.npy|fp\d+\.npy)$")
RENDER = re.compile(r"^[0-9a-f]{16}(\.part)?\.flac$")


def _norm(p):
    return os.path.normcase(os.path.abspath(p))


def _config():
    try:
        with open(sc.CONFIG_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def plan(flac_dir=GAME_MUSIC, swaps_dir=CUSTOM_MUSIC):
    """[(path, bytes)] of the cache files clean() would delete."""
    if not os.path.isdir(flac_dir) or any(os.path.isdir(old) for old in OLD_TOP):
        return []            # music folder missing / not renamed yet: everything would look unused
    items = list_library(flac_dir)                     # every category, switched on or not
    if not items:
        return []
    cfg = _config()
    out = []

    # rendered final-lap versions that no current setting asks for
    renders = [f for f in glob.glob(os.path.join(sc.RENDER_DIR, "*")) if RENDER.match(os.path.basename(f))]
    if cfg is not None:
        cues = [type("C", (), {"name": n, "group": group_of(n), "path": p})() for _, p, n in items]
        layout = sc.track_layout(cues)
        wanted = set()
        for g, t in cfg.get("tracks", {}).items():
            for _, src, _, rend in sc.track_jobs(g, layout, t):
                if rend:
                    wanted.add(_norm(sc.render_path(src, *rend)))
        out += [f for f in renders if f.endswith(".part.flac") or _norm(f) not in wanted]
    gone = {_norm(f) for f in out}

    # analysis / alignment entries of files that no longer exist
    sources = [p for _, p, _ in items]
    sources += [p for p in glob.glob(os.path.join(swaps_dir, "**", "*"), recursive=True)
                if p.lower().endswith(AUDIO_EXT)]
    for t in (cfg or {}).get("tracks", {}).values():
        sources += [s.get("file") for s in t.get("songs", {}).values()] + [t.get("final_file")]
    sources += [f for f in renders if _norm(f) not in gone]
    keep = {cache_prefix(p) for p in sources if p and os.path.exists(p)}
    for f in glob.glob(os.path.join(CACHE_DIR, "*")):
        m = ENTRY.match(os.path.basename(f))
        if m and m.group("prefix") not in keep and os.path.isfile(f):
            out.append(f)
    return [(f, os.path.getsize(f)) for f in out if os.path.isfile(f)]


def clean(log=print, dry_run=False):
    """Delete what plan() lists. Returns (files removed, bytes freed)."""
    n = freed = 0
    for f, size in plan():
        if dry_run:
            n, freed = n + 1, freed + size
            continue
        try:
            os.remove(f)
            n, freed = n + 1, freed + size
        except OSError:
            pass                                       # in use / read-only: try again next start
    if n and log:
        log(f"cache cleanup: {'would remove' if dry_run else 'removed'} {n} unused files "
            f"({freed / 1e9:.2f} GB)")
    return n, freed
