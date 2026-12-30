"""Checks GitHub for a newer release of the app and installs it in place.

A release is a git tag like v1.2.0 with a GitHub release on it. Installing downloads the
release's source zip and keeps a backup of the files it replaces. It never overwrites this
PC's settings (KEEP), nor the standards and fixture library: those come from the main branch
through standards.py. If the app folder is a git clone, it runs `git pull` instead.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass

import version

HERE = os.path.dirname(os.path.abspath(__file__))
API = "https://api.github.com/repos/{repo}/releases/latest"
TIMEOUT = 6

# This PC's settings: added from the release if missing, never overwritten.
KEEP = {"_config.bat"}
# Never copied from a release.
SKIP_DIRS = {".git", ".github", "__pycache__", "backup"}
BACKUP_DIR = "backup"
MARKER = "rdm_gui.py"  # a release without this file is not this app


class UpdateError(Exception):
    pass


@dataclass
class Release:
    version: str
    notes: str
    zip_url: str
    page_url: str


def parse_version(text: str) -> tuple:
    """'v1.10.2' -> (1, 10, 2). Anything after the numbers (e.g. '-beta') is ignored."""
    m = re.match(r"\s*v?(\d+(?:\.\d+)*)", text or "")
    if not m:
        raise ValueError(f"not a version: {text!r}")
    parts = [int(p) for p in m.group(1).split(".")]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def is_newer(candidate: str, current: str) -> bool:
    return parse_version(candidate) > parse_version(current)


def _get(url: str, timeout: float = TIMEOUT) -> bytes:
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "rdm-tool-updater",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def latest_release(repo: str = None, fetch=_get) -> Release:
    repo = repo or version.REPO
    if not repo:
        raise UpdateError("No update source is set (REPO in version.py).")
    try:
        data = json.loads(fetch(API.format(repo=repo)))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise UpdateError(f"No releases found for {repo} (or the repository is private).") from e
        raise UpdateError(f"GitHub answered {e.code}.") from e
    except (urllib.error.URLError, OSError) as e:
        raise UpdateError(f"Can't reach GitHub: {getattr(e, 'reason', e)}") from e
    except ValueError as e:
        raise UpdateError("GitHub sent something that isn't a release.") from e
    tag = data.get("tag_name") or ""
    try:
        parse_version(tag)
    except ValueError as e:
        raise UpdateError(f"The latest release's tag {tag!r} isn't a version number.") from e
    return Release(version=tag.lstrip("v"), notes=(data.get("body") or "").strip(),
                   zip_url=data.get("zipball_url") or "", page_url=data.get("html_url") or "")


def check(current: str = None, repo: str = None, fetch=_get):
    """The newer Release, or None if this copy is up to date. Raises UpdateError."""
    rel = latest_release(repo, fetch)
    return rel if is_newer(rel.version, current or version.VERSION) else None


def is_git_clone(app_dir: str = HERE) -> bool:
    return os.path.isdir(os.path.join(app_dir, ".git"))


def _is_kept(rel_path: str) -> bool:
    import standards  # the standards and library are updated from the main branch, not from releases
    return rel_path in KEEP or standards.is_data(rel_path)


def read_zip(data: bytes):
    """(ZipFile, {relative path: name in the zip}) for a GitHub source zip, without its top folder."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise UpdateError("The download isn't a valid zip file.") from e
    names = [n for n in zf.namelist() if not n.endswith("/")]
    # GitHub puts everything under one folder (owner-repo-sha/); strip it.
    tops = {n.split("/", 1)[0] for n in names}
    prefix = tops.pop() + "/" if len(tops) == 1 and all("/" in n for n in names) else ""
    files = {}
    for n in names:
        rel = n[len(prefix):]
        parts = rel.split("/")
        if not rel or ".." in parts or rel.startswith("/") or ":" in parts[0] or parts[0] in SKIP_DIRS:
            continue
        files[rel] = n
    return zf, files


def install_zip(data: bytes, app_dir: str = HERE, old_version: str = None) -> list:
    """Copies the release in `data` (a GitHub source zip) over app_dir. Returns the files written."""
    import standards
    zf, files = read_zip(data)
    if MARKER not in files:
        raise UpdateError("The download doesn't contain the app; nothing was changed.")

    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = os.path.join(app_dir, BACKUP_DIR, f"{old_version or version.VERSION}-{stamp}")
    written = []
    # once the standards are synced, a data file that is missing here was removed on purpose
    synced = os.path.exists(os.path.join(app_dir, standards.BASE_FILE))
    for rel, name in sorted(files.items()):
        dest = os.path.join(app_dir, *rel.split("/"))
        exists = os.path.exists(dest)
        if _is_kept(rel) and (exists or (synced and standards.is_data(rel))):
            continue
        body = zf.read(name)
        if exists:
            with open(dest, "rb") as f:
                if f.read() == body:
                    continue
            keep = os.path.join(backup, *rel.split("/"))
            os.makedirs(os.path.dirname(keep), exist_ok=True)
            shutil.copy2(dest, keep)
        os.makedirs(os.path.dirname(dest) or app_dir, exist_ok=True)
        tmp = dest + ".new"
        with open(tmp, "wb") as f:
            f.write(body)
        os.replace(tmp, dest)
        written.append(rel)
    return written


def git_pull(app_dir: str = HERE) -> str:
    try:
        out = subprocess.run(["git", "-C", app_dir, "pull", "--ff-only"], capture_output=True, text=True,
                             timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as e:
        raise UpdateError(f"git pull didn't run: {e}") from e
    if out.returncode != 0:
        raise UpdateError("git pull failed:\n" + (out.stderr or out.stdout).strip())
    return out.stdout.strip()


def install(release: Release, app_dir: str = HERE, fetch=_get) -> str:
    """Installs the release. Returns a one-line summary for the log."""
    if is_git_clone(app_dir):
        return "git pull: " + (git_pull(app_dir).splitlines() or ["done"])[-1]
    if not release.zip_url:
        raise UpdateError("The release has no download.")
    try:
        data = fetch(release.zip_url, timeout=120)
    except (urllib.error.URLError, OSError) as e:
        raise UpdateError(f"Download failed: {getattr(e, 'reason', e)}") from e
    had_backups = set(os.listdir(os.path.join(app_dir, BACKUP_DIR))) if os.path.isdir(
        os.path.join(app_dir, BACKUP_DIR)) else set()
    written = install_zip(data, app_dir)
    backups = os.path.join(app_dir, BACKUP_DIR)
    new = sorted(set(os.listdir(backups)) - had_backups) if os.path.isdir(backups) else []
    where = f"; the replaced ones are in {BACKUP_DIR}\\{new[-1]}" if new else ""
    return f"Installed {len(written)} file(s){where}."
