"""Version, update check, problem reports and settings backups (File / Help menus)."""
import glob
import json
import os
import platform
import urllib.error
import urllib.parse
import urllib.request
import zipfile

VERSION = "0.9.0"
REPO = "seandi-projects/MusicCanceller"
REPO_URL = f"https://github.com/{REPO}"
CONFIG_PATH = os.path.join("data", "config.json")

# what a settings backup holds (paths relative to the app folder)
BACKUP_FILES = [CONFIG_PATH, os.path.join("data", "jingle_delays.json")]
BACKUP_GLOBS = [os.path.join("data", "tuning", "*.npz")]


def _version_tuple(v):
    out = []
    for part in v.lstrip("vV").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        out.append(int(digits) if digits else 0)
    return tuple(out)


def check_update(timeout=6):
    """(latest version, its page URL, newer than this one?) from the repo's latest GitHub release.
    Returns None if the repo has no releases yet. Raises OSError when offline."""
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases/latest",
                                 headers={"Accept": "application/vnd.github+json",
                                          "User-Agent": "MusicCanceller-update-check"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    tag = data.get("tag_name") or data.get("name") or ""
    return tag, data.get("html_url") or f"{REPO_URL}/releases", _version_tuple(tag) > _version_tuple(VERSION)


def issue_url():
    """New GitHub issue, pre-filled with the version and system (no logs or personal paths;
    the reporter attaches data/live.log themselves if they want to)."""
    body = (f"**What happened:**\n\n\n**What I expected:**\n\n\n---\n"
            f"Music Canceller {VERSION} · {platform.system()} {platform.release()} · "
            f"Python {platform.python_version()}\n"
            f"(If you can, attach `data/live.log` - Help menu → Report a problem opens its folder.)")
    q = urllib.parse.urlencode({"title": "", "body": body})
    return f"{REPO_URL}/issues/new?{q}"


def backup_paths():
    paths = [p for p in BACKUP_FILES if os.path.isfile(p)]
    for g in BACKUP_GLOBS:
        paths += sorted(glob.glob(g))
    return paths


def backup(zip_path):
    """Settings + learned data into a zip. Returns the number of files saved."""
    paths = backup_paths()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for p in paths:
            z.write(p, p.replace(os.sep, "/"))
    return len(paths)


def restore(zip_path):
    """Put a backup's files back (only the kinds backup() writes; nothing outside data/).
    Returns the number of files restored. The app should restart afterwards."""
    n = 0
    with zipfile.ZipFile(zip_path) as z:
        for name in z.namelist():
            norm = os.path.normpath(name)
            ok = (norm in [os.path.normpath(p) for p in BACKUP_FILES]
                  or (os.path.dirname(norm) == os.path.join("data", "tuning") and norm.endswith(".npz")))
            if not ok or norm.startswith("..") or os.path.isabs(norm):
                continue
            os.makedirs(os.path.dirname(norm), exist_ok=True)
            with z.open(name) as src, open(norm, "wb") as dst:
                dst.write(src.read())
            n += 1
    return n
