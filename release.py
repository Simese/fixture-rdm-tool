#!/usr/bin/env python3
"""Publishes a new version: every copy of the app then offers it under "Update to vX.Y.Z".

    python release.py 1.1.0 "What changed, in a line or two"

Runs the tests, sets VERSION in version.py, commits, tags v1.1.0, pushes, and creates the
GitHub release with the GitHub CLI (gh). Needs: git, gh (signed in with `gh auth login`).
"""

import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
VERSION_FILE = os.path.join(HERE, "version.py")


def find_gh():
    found = shutil.which("gh")
    if found:
        return found
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("LOCALAPPDATA", "")):
        path = os.path.join(base, "GitHub CLI", "gh.exe")
        if base and os.path.exists(path):
            return path
    return None


def run(*cmd, check=True):
    print("> " + " ".join(cmd))
    return subprocess.run(cmd, cwd=HERE, check=check)


def output(*cmd):
    return subprocess.run(cmd, cwd=HERE, capture_output=True, text=True, check=True).stdout.strip()


def main(argv):
    if len(argv) < 1 or not re.fullmatch(r"\d+\.\d+\.\d+", argv[0]):
        print(__doc__)
        return 2
    new = argv[0]
    notes = argv[1] if len(argv) > 1 else f"Version {new}"
    sys.path.insert(0, HERE)
    import updater
    import version
    if not updater.is_newer(new, version.VERSION):
        print(f"{new} isn't newer than the current {version.VERSION}.")
        return 2
    gh = find_gh()
    if not gh:
        print("The GitHub CLI (gh) isn't installed: https://cli.github.com/")
        return 2
    if output("git", "tag", "--list", f"v{new}"):
        print(f"Tag v{new} already exists.")
        return 2

    if run(sys.executable, "-m", "unittest", "discover", "-s", "tests", check=False).returncode != 0:
        print("Tests failed; nothing was released.")
        return 1

    with open(VERSION_FILE, encoding="utf-8") as f:
        text = f.read()
    text = re.sub(r'^VERSION = ".*"$', f'VERSION = "{new}"', text, count=1, flags=re.M)
    with open(VERSION_FILE, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)

    run("git", "add", "-A")
    run("git", "commit", "-m", f"Release v{new}\n\n{notes}")
    run("git", "tag", "-a", f"v{new}", "-m", f"v{new}")
    run("git", "push")
    run("git", "push", "origin", f"v{new}")
    run(gh, "release", "create", f"v{new}", "--title", f"v{new}", "--notes", notes)
    print(f"\nReleased v{new}. Running copies will offer the update the next time they start.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
