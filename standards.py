"""The standards (personalities.csv, settings.csv) and the fixture library (library/*.json).

Every PC can change its own copy: learn models, edit settings, add and edit fixtures. The shared copy lives on
GitHub's main branch. An update merges GitHub's changes into this PC's copy: BASE_FILE remembers what GitHub had
last time, so a change made here is kept and everything else follows GitHub.

Publish sends this PC's copy to GitHub. GitHub only accepts that from an account that can change the repository:
the app folder is a git clone and the GitHub CLI (gh) is signed in to such an account.
"""

from __future__ import annotations

import csv
import io
import json
import os
import shutil
import stat
import subprocess
import time
import urllib.error
import zipfile
from dataclasses import dataclass, field

import rdm_reset
import updater
import version

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = ("personalities.csv", "settings.csv")
LIBRARY = "library"
BASE_FILE = ".standards_base.json"  # what GitHub had at the last update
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
    write: dict = field(default_factory=dict)   # rel -> bytes, what this PC gets (GitHub's changes merged in)
    changed: list = field(default_factory=list)
    added: list = field(default_factory=list)
    removed: list = field(default_factory=list)
    kept: list = field(default_factory=list)    # changed both here and on GitHub: this PC's version stays
    unreadable: list = field(default_factory=list)  # broken tables on this PC, replaced by GitHub's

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
        if self.unreadable:
            parts[0] += f" ({' and '.join(self.unreadable)} can't be read here: replaced as a whole)"
        return ", ".join(parts)


# --- merging GitHub's changes with this PC's --------------------------------------------------

def _read_base(app_dir):
    """rel -> bytes as GitHub had them at the last update, or None if that isn't known."""
    try:
        with open(os.path.join(app_dir, BASE_FILE), encoding="utf-8") as f:
            return {rel: text.encode("utf-8") for rel, text in json.load(f).items()}
    except (OSError, ValueError, AttributeError):
        return None


def _write_base(files, app_dir):
    path = os.path.join(app_dir, BASE_FILE)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump({rel: body.decode("utf-8", "replace") for rel, body in files.items()}, f)
    os.replace(path + ".tmp", path)


def _remember(files, app_dir):
    """GitHub's files are the base from now on. A table that can't be read there keeps its old one."""
    base = _read_base(app_dir)
    if base is None:
        base = _first_base(app_dir)
        if base is None:
            return  # a clone where git doesn't work: what was changed here isn't known until it does
    new = dict(files)
    for rel in FILES:
        if rel not in new or not _readable(new[rel]):
            new.pop(rel, None)
            if rel in base:
                new[rel] = base[rel]
    _write_base(new, app_dir)


def read_local(app_dir=HERE):
    """rel -> bytes of the data files on this PC."""
    found = {}
    for rel in data_paths(app_dir):
        with open(os.path.join(app_dir, *rel.split("/")), "rb") as f:
            found[rel] = f.read()
    return found


def _first_base(app_dir):
    """The base when none was written yet. A git clone knows what it got from GitHub, so edits made before are
    seen; None if git can't tell. A downloaded app takes its files as they are."""
    if updater.is_git_clone(app_dir):
        try:
            try:
                rev = _git(app_dir, "merge-base", "HEAD", "@{u}").stdout.strip()
            except updater.UpdateError:  # no upstream branch
                rev = "HEAD"
            return _git_files(app_dir, rev)
        except updater.UpdateError:
            return None
    return read_local(app_dir)


def prepare(app_dir: str = HERE):
    """Run at start: the files are writable, and what GitHub gave this PC is remembered before anyone edits it."""
    protect(app_dir, read_only=False)  # versions up to 1.3.2 marked them read-only
    if _read_base(app_dir) is None:
        try:
            base = _first_base(app_dir)
            if base is not None:
                _write_base(base, app_dir)
        except OSError:
            pass


def _table(body: bytes):
    """(columns, {model key: [row, ...]}) of a standards table. Empty cells are left out of the rows."""
    reader = csv.DictReader(io.StringIO(body.decode("utf-8-sig"), newline=""))
    if body.strip() and not {"manufacturer_id", "model_id"} <= set(reader.fieldnames or []):
        raise ValueError("not a standards table")
    models = {}
    for rec in reader:
        row = {k: v.strip() for k, v in rec.items() if k and isinstance(v, str) and v.strip()}
        if row.get("manufacturer_id", "#").startswith("#"):
            continue
        key = (rdm_reset._parse_hex(row["manufacturer_id"]), rdm_reset._parse_hex(row["model_id"]))
        models.setdefault(key, []).append(row)
    return list(reader.fieldnames or []), models


def _readable(body: bytes) -> bool:
    try:
        _table(body)
        return True
    except (KeyError, ValueError, csv.Error):
        return False


def merge_table(base: bytes, ours: bytes, theirs: bytes):
    """Merges a standards table model by model. Returns (bytes, or None if ours needs no change; names of the
    models changed on both sides, where ours is kept)."""
    _, was = _table(base)
    our_columns, mine = _table(ours)
    columns, github = _table(theirs)
    result, kept = {}, []
    for key in [*github, *(k for k in mine if k not in github)]:
        if mine.get(key) == was.get(key):
            rows = github.get(key)
        else:
            rows = mine.get(key)
            if github.get(key) not in (was.get(key), rows):
                row = (rows or github.get(key) or was[key])[0]
                kept.append(row.get("model") or f"{key[0]:04X}:{key[1]:04X}")
        if rows:
            result[key] = rows
    if result == mine:
        return None, kept
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, columns + [c for c in our_columns if c not in columns], restval="")
    writer.writeheader()
    for rows in result.values():
        writer.writerows(rows)
    return out.getvalue().encode("utf-8-sig"), kept


def compare(files: dict, app_dir: str = HERE) -> DataUpdate:
    """What GitHub's `files` (rel -> bytes) change on this PC. Changes made here are kept."""
    upd = DataUpdate(files=files)
    local = read_local(app_dir)
    base = _read_base(app_dir)
    if base is None:
        base = _first_base(app_dir) or {}  # unknown: whatever differs counts as changed here, and stays
    for rel in sorted({*files, *local}):
        ours, theirs, was = local.get(rel), files.get(rel), base.get(rel)
        if theirs is None and rel in FILES:
            continue
        if ours is None:
            if was is None or rel in FILES:
                upd.added.append(rel)
                upd.write[rel] = theirs
            continue  # else: removed on this PC
        if theirs is not None and _same(ours, theirs):
            continue
        if rel in FILES:
            if not _readable(ours):  # take GitHub's (the old one goes to backup/)
                merged, kept = theirs, []
                upd.unreadable.append(rel)
            elif not _readable(theirs):
                merged, kept = None, [rel]
            else:
                merged, kept = merge_table(was if was and _readable(was) else b"", ours, theirs)
            upd.kept += [k for k in kept if k not in upd.kept]
            if merged is not None:
                upd.changed.append(rel)
                upd.write[rel] = merged
            continue
        if was is None or not _same(ours, was):  # added or changed on this PC
            if theirs is not None and (was is None or not _same(theirs, was)):
                upd.kept.append(rel.split("/")[-1])
            continue
        if theirs is None:
            upd.removed.append(rel)
        else:
            upd.changed.append(rel)
            upd.write[rel] = theirs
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
    upd = compare(files, app_dir)
    if not upd:  # nothing to install, so this is what the next check compares with
        try:
            _remember(files, app_dir)
        except OSError:
            pass
    return upd


def _writable(path):
    if os.path.exists(path):
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)


def install(update: DataUpdate, app_dir: str = HERE) -> str:
    """Merges GitHub's standards and library into this PC's, keeping the replaced files in backup/."""
    update = compare(update.files, app_dir)  # something may have been learned or edited since the check
    if not update:
        _remember(update.files, app_dir)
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
            f.write(update.write[rel])
        os.replace(tmp, dest)
    for rel in update.removed:
        path = os.path.join(app_dir, *rel.split("/"))
        _writable(path)
        os.remove(path)
    _remember(update.files, app_dir)
    where = f" The old files are in {updater.BACKUP_DIR}\\{os.path.basename(backup)}." if (
        update.changed or update.removed) else ""
    kept = f" Also changed on this PC, so left as they are: {', '.join(update.kept)}." if update.kept else ""
    return f"Standards and library updated from GitHub: {update.describe()}.{where}{kept}"


def protect(app_dir: str = HERE, read_only: bool = True):
    """Marks the data files read-only (or writable again)."""
    mode = stat.S_IREAD if read_only else stat.S_IREAD | stat.S_IWRITE
    for rel in data_paths(app_dir):
        try:
            os.chmod(os.path.join(app_dir, *rel.split("/")), mode)
        except OSError:
            pass


# --- a git clone ---------------------------------------------------------------------------------

def _run(cmd, app_dir, timeout=60):
    return subprocess.run(cmd, cwd=app_dir, capture_output=True, text=True, timeout=timeout,
                          creationflags=NO_WINDOW)


def _git(app_dir, *args, ok=(0,), run=_run):
    try:
        out = run(["git", *args], app_dir, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise updater.UpdateError(f"git didn't run: {e}") from e
    if out.returncode not in ok:
        raise updater.UpdateError(f"git {args[0]} failed:\n" + (out.stderr or out.stdout).strip())
    return out


def _git_files(app_dir, rev):
    """rel -> bytes of the data files in a commit."""
    try:
        out = subprocess.run(["git", "archive", "--format=zip", rev], cwd=app_dir, capture_output=True, timeout=60,
                             creationflags=NO_WINDOW)
        if out.returncode != 0:
            raise updater.UpdateError("git archive failed:\n" + out.stderr.decode("utf-8", "replace").strip())
        with zipfile.ZipFile(io.BytesIO(out.stdout)) as zf:
            return {name: zf.read(name) for name in zf.namelist() if is_data(name)}
    except (OSError, subprocess.TimeoutExpired, zipfile.BadZipFile) as e:
        raise updater.UpdateError(f"git didn't run: {e}") from e


def _put_back(saved, app_dir):
    """Makes the data files exactly `saved` again. One file that can't be written doesn't stop the others."""
    failed = []
    now = read_local(app_dir)
    for rel in sorted({*now, *saved}):
        if now.get(rel) == saved.get(rel):
            continue
        path = os.path.join(app_dir, *rel.split("/"))
        try:
            if rel not in saved:
                os.remove(path)
                continue
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(saved[rel])
        except OSError as e:
            failed.append(e)
    if failed:
        raise failed[0]


def _check_not_locked(app_dir):
    """Raises before anything is touched when another program (Excel...) holds a data file."""
    for rel in data_paths(app_dir):
        try:
            with open(os.path.join(app_dir, *rel.split("/")), "r+b"):
                pass
        except OSError as e:
            raise updater.UpdateError(f"{rel} can't be changed: close the program that has it open, "
                                      f"then try again. ({e.strerror})") from e


def _fast_forward(app_dir, run):
    """Git refuses to move on over changed files, so changed data files are set aside meanwhile."""
    _check_not_locked(app_dir)
    saved = read_local(app_dir)
    keep = os.path.join(app_dir, updater.BACKUP_DIR, f"standards-{time.strftime('%Y%m%d-%H%M%S')}-before-pull")
    os.makedirs(os.path.join(keep, LIBRARY), exist_ok=True)
    _put_back(saved, keep)  # in case the PC goes off halfway
    try:
        _git(app_dir, "reset", "-q", "--", *FILES, LIBRARY, run=run)
        tracked = [r for r in _git(app_dir, "ls-tree", "-r", "--name-only", "HEAD", run=run).stdout.splitlines()
                   if is_data(r)]
        for rel in saved:
            if rel not in tracked:
                os.remove(os.path.join(app_dir, *rel.split("/")))
        if tracked:
            _git(app_dir, "checkout", "-q", "HEAD", "--", *tracked, run=run)
        _git(app_dir, "merge", "--ff-only", "@{u}", run=run)
    finally:
        try:
            _put_back(saved, app_dir)
        except OSError as e:
            raise updater.UpdateError(f"Couldn't put this PC's standards back: {e}. They are in {keep}.") from e


def pull(app_dir: str = HERE, run=_run) -> DataUpdate:
    """Brings a git clone up to date and merges GitHub's standards with this PC's. Returns what the merge changed."""
    try:
        prepare(app_dir)  # the base has to be known before git moves on
        _git(app_dir, "fetch", run=run)
        if _git(app_dir, "rev-list", "--count", "HEAD..@{u}", run=run).stdout.strip() != "0":
            _fast_forward(app_dir, run)
        update = compare(_git_files(app_dir, "@{u}"), app_dir)
        install(update, app_dir)
        return update
    except OSError as e:
        raise updater.UpdateError(f"Couldn't update the standards: {e}") from e


# --- who may publish -----------------------------------------------------------------------------

def find_gh():
    found = shutil.which("gh")
    if found:
        return found
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("LOCALAPPDATA", "")):
        path = os.path.join(base, "GitHub CLI", "gh.exe")
        if base and os.path.exists(path):
            return path
    return None


def can_publish(app_dir: str = HERE, repo: str = None, run=_run, gh=None):
    """(True, why) if this PC may publish to GitHub: a git clone, signed in to GitHub with write access."""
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
    def git(*args, ok=(0,)):
        return _git(app_dir, *args, ok=ok, run=run)

    merged = pull(app_dir, run)  # what other PCs published meanwhile goes in first
    paths = [p for p in (*FILES, LIBRARY) if os.path.exists(os.path.join(app_dir, p))]
    git("add", "-A", "--", *paths)
    staged = git("diff", "--cached", "--quiet", "--", *paths, ok=(0, 1)).returncode == 1
    if staged:
        git("commit", "-m", message.strip() or "Update standards", "--", *paths)
    ahead = git("rev-list", "--count", "@{u}..HEAD").stdout.strip()
    if ahead == "0":
        return "Nothing to publish: GitHub already has these standards."
    try:
        git("push")
    except updater.UpdateError:
        if staged:  # take the commit back (the files stay), or the next pull finds two versions of the history
            git("reset", "-q", "--soft", "HEAD~1")
            git("reset", "-q", "--", *paths)
        raise
    try:
        _remember(_git_files(app_dir, "HEAD"), app_dir)  # GitHub has this PC's changes now
    except (updater.UpdateError, OSError):
        pass  # it is published all the same; the next check finds out
    kept = f" Also changed on GitHub; this PC's version replaced it: {', '.join(merged.kept)}." if merged.kept else ""
    return f"Published to GitHub ({ahead} commit(s)). Other PCs get it with their next update.{kept}"
