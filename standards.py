"""The standards (personalities.csv, settings.csv) and the fixture library (library/*.json) live on GitHub.

Every copy of the app gets them from the repository's main branch when you update. On a PC that can't change
the repository they are read-only: the app doesn't offer editing, and the files are marked read-only.

Editing is for people who can change the repository: the app folder is a git clone and the GitHub CLI (gh) is
signed in to an account with write access. They edit, save, and Publish; that commits the data files and
pushes them, and every other copy offers them at its next update check.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import time
import urllib.error
from dataclasses import dataclass, field

import updater
import version

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = ("personalities.csv", "settings.csv")
LIBRARY = "library"
BRANCH = "main"
ZIP = "https://api.github.com/repos/{repo}/zipball/{branch}"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def is_data(rel: str) -> bool:
    parts = rel.replace("\\", "/").split("/")
    if len(parts) == 1:
        return parts[0] in FILES
    return len(parts) == 2 and parts[0] == LIBRARY and parts[1].lower().endswith(".json")


def data_paths(app_dir: str = HERE) -> list:
    """The data files on this PC, as relative paths with forward slashes."""
    found = [f for f in FILES if os.path.isfile(os.path.join(app_dir, f))]
    lib = os.path.join(app_dir, LIBRARY)
    if os.path.isdir(lib):
        found += [f"{LIBRARY}/{n}" for n in sorted(os.listdir(lib)) if is_data(f"{LIBRARY}/{n}")]
    return found


def _same(a: bytes, b: bytes) -> bool:
    return a.replace(b"\r\n", b"\n") == b.replace(b"\r\n", b"\n")


@dataclass
class DataUpdate:
    files: dict = field(default_factory=dict)   # rel -> bytes, from GitHub
    changed: list = field(default_factory=list)
    added: list = field(default_factory=list)
    removed: list = field(default_factory=list)

    def __bool__(self):
        return bool(self.changed or self.added or self.removed)

    def describe(self) -> str:
        def fixtures(rels):
            return sum(1 for r in rels if r.startswith(LIBRARY + "/"))
        parts = []
        tables = [r for r in self.changed + self.added if "/" not in r]
        if tables:
            parts.append(" and ".join(tables) + " changed")
        for count, what in [(fixtures(self.added), "new"), (fixtures(self.changed), "changed"),
                            (fixtures(self.removed), "removed")]:
            if count:
                parts.append(f"{count} fixture file(s) {what}")
        return ", ".join(parts)


def compare(files: dict, app_dir: str = HERE) -> DataUpdate:
    """What installing `files` (rel -> bytes) would change on this PC."""
    upd = DataUpdate(files=files)
    for rel, body in sorted(files.items()):
        path = os.path.join(app_dir, *rel.split("/"))
        if not os.path.exists(path):
            upd.added.append(rel)
            continue
        with open(path, "rb") as f:
            if not _same(f.read(), body):
                upd.changed.append(rel)
    upd.removed = [rel for rel in data_paths(app_dir) if rel not in files and "/" in rel]
    return upd


def check(app_dir: str = HERE, repo: str = None, fetch=updater._get) -> DataUpdate:
    """Compares this PC's standards and library with GitHub's. Raises updater.UpdateError."""
    repo = repo or version.REPO
    if not repo:
        raise updater.UpdateError("No update source is set (REPO in version.py).")
    try:
        data = fetch(ZIP.format(repo=repo, branch=BRANCH), timeout=60)
    except urllib.error.HTTPError as e:
        raise updater.UpdateError(f"GitHub answered {e.code} for the standards.") from e
    except (urllib.error.URLError, OSError) as e:
        raise updater.UpdateError(f"Can't reach GitHub: {getattr(e, 'reason', e)}") from e
    zf, names = updater.read_zip(data)
    files = {rel: zf.read(name) for rel, name in names.items() if is_data(rel)}
    if not any(rel in files for rel in FILES):
        raise updater.UpdateError("GitHub's copy has no standards; nothing was changed.")
    return compare(files, app_dir)


def _writable(path):
    if os.path.exists(path):
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)


def install(update: DataUpdate, app_dir: str = HERE) -> str:
    """Writes GitHub's standards and library over this PC's, keeping the old ones in backup/."""
    if not update:
        return "The standards and library are up to date."
    backup = os.path.join(app_dir, updater.BACKUP_DIR, f"standards-{time.strftime('%Y%m%d-%H%M%S')}")
    for rel in update.changed + update.removed:
        src = os.path.join(app_dir, *rel.split("/"))
        keep = os.path.join(backup, *rel.split("/"))
        os.makedirs(os.path.dirname(keep), exist_ok=True)
        shutil.copy2(src, keep)
        _writable(keep)
    for rel in update.changed + update.added:
        dest = os.path.join(app_dir, *rel.split("/"))
        os.makedirs(os.path.dirname(dest) or app_dir, exist_ok=True)
        _writable(dest)
        tmp = dest + ".new"
        with open(tmp, "wb") as f:
            f.write(update.files[rel])
        os.replace(tmp, dest)
    for rel in update.removed:
        path = os.path.join(app_dir, *rel.split("/"))
        _writable(path)
        os.remove(path)
    if not updater.is_git_clone(app_dir):
        protect(app_dir)
    where = f" The old files are in {updater.BACKUP_DIR}\\{os.path.basename(backup)}." if (
        update.changed or update.removed) else ""
    return f"Standards and library updated from GitHub: {update.describe()}.{where}"


def protect(app_dir: str = HERE, read_only: bool = True):
    """Marks the data files read-only (or writable again)."""
    mode = stat.S_IREAD if read_only else stat.S_IREAD | stat.S_IWRITE
    for rel in data_paths(app_dir):
        try:
            os.chmod(os.path.join(app_dir, *rel.split("/")), mode)
        except OSError:
            pass


# --- who may edit -----------------------------------------------------------------------------

def find_gh():
    found = shutil.which("gh")
    if found:
        return found
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("LOCALAPPDATA", "")):
        path = os.path.join(base, "GitHub CLI", "gh.exe")
        if base and os.path.exists(path):
            return path
    return None


def _run(cmd, app_dir, timeout=60):
    return subprocess.run(cmd, cwd=app_dir, capture_output=True, text=True, timeout=timeout,
                          creationflags=NO_WINDOW)


def can_edit(app_dir: str = HERE, repo: str = None, run=_run, gh=None):
    """(True, why) if this PC may change the standards: a git clone, signed in to GitHub with write access."""
    repo = repo or version.REPO
    if not updater.is_git_clone(app_dir):
        return False, "installed from a download"
    gh = gh or find_gh()
    if not gh:
        return False, "the GitHub CLI (gh) isn't installed"
    try:
        out = run([gh, "api", f"repos/{repo}", "--jq", ".permissions.push"], app_dir)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"couldn't ask GitHub ({e})"
    if out.returncode != 0:
        return False, "not signed in to GitHub (run: gh auth login)"
    if out.stdout.strip() != "true":
        return False, f"your GitHub account can't change {repo}"
    return True, f"signed in with write access to {repo}"


def publish(message: str, app_dir: str = HERE, run=_run) -> str:
    """Commits the standards and library and pushes them to GitHub. Raises updater.UpdateError."""
    paths = [p for p in (*FILES, LIBRARY) if os.path.exists(os.path.join(app_dir, p))]

    def git(*args, ok=(0,)):
        try:
            out = run(["git", *args], app_dir, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise updater.UpdateError(f"git didn't run: {e}") from e
        if out.returncode not in ok:
            raise updater.UpdateError(f"git {args[0]} failed:\n" + (out.stderr or out.stdout).strip())
        return out

    git("add", "-A", "--", *paths)
    staged = git("diff", "--cached", "--quiet", "--", *paths, ok=(0, 1)).returncode == 1
    if staged:
        git("commit", "-m", message.strip() or "Update standards", "--", *paths)
    ahead = git("rev-list", "--count", "@{u}..HEAD").stdout.strip()
    if ahead == "0":
        return "Nothing to publish: GitHub already has these standards."
    git("push")
    return f"Published to GitHub ({ahead} commit(s)). Other PCs get it with their next update."
