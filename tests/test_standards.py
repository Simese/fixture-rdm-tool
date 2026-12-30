"""Standards and fixture library from GitHub: compare, install, merge with local changes, who may publish."""

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import rdm_reset  # noqa: E402
import standards  # noqa: E402
import updater  # noqa: E402
from test_updater import make_zip  # noqa: E402

HAVE_GIT = shutil.which("git") is not None


class Folder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        standards.protect(self.dir, read_only=False)
        for root, _dirs, files in os.walk(self.dir):
            for f in files:
                os.chmod(os.path.join(root, f), stat.S_IREAD | stat.S_IWRITE)
        self.tmp.cleanup()

    def write(self, rel, text):
        path = os.path.join(self.dir, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)

    def read(self, rel):
        with open(os.path.join(self.dir, *rel.split("/")), encoding="utf-8", newline="") as f:
            return f.read()


class SyncTests(Folder):
    def setUp(self):
        super().setUp()
        self.write("personalities.csv", "modes\r\n")
        self.write("settings.csv", "my local edit")
        self.write("library/same.json", "{}\r\n")
        self.write("library/changed.json", "old")
        self.write("library/gone.json", "removed on GitHub")
        self.write("rdm_gui.py", "app")
        self.github = make_zip({
            "personalities.csv": "modes\n",          # same apart from line endings
            "settings.csv": "the standard",
            "library/same.json": "{}\n",
            "library/changed.json": "new",
            "library/added.json": "added",
            "library/readme.txt": "not a fixture",
            "rdm_gui.py": "app from main",           # app files come from releases, not here
        })

    def test_check_lists_the_differences(self):
        upd = standards.check(self.dir, repo="o/r", fetch=lambda url, **k: self.github)
        self.assertEqual(upd.changed, ["library/changed.json", "settings.csv"])
        self.assertEqual(upd.added, ["library/added.json"])
        self.assertEqual(upd.removed, ["library/gone.json"])
        self.assertEqual(upd.describe(), "settings.csv changed, 1 fixture file(s) new, "
                                         "1 fixture file(s) changed, 1 fixture file(s) removed")

    def test_install_replaces_and_backs_up(self):
        upd = standards.check(self.dir, repo="o/r", fetch=lambda url, **k: self.github)
        summary = standards.install(upd, self.dir)
        self.assertIn("backup", summary)
        self.assertEqual(self.read("settings.csv"), "the standard")
        self.assertEqual(self.read("library/added.json"), "added")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "library", "gone.json")))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "library", "readme.txt")))
        self.assertEqual(self.read("rdm_gui.py"), "app")
        (backup,) = os.listdir(os.path.join(self.dir, "backup"))
        with open(os.path.join(self.dir, "backup", backup, "settings.csv"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "my local edit")
        for rel in ("settings.csv", "library/added.json"):
            self.assertTrue(os.access(os.path.join(self.dir, *rel.split("/")), os.W_OK), rel)
        standards.protect(self.dir)  # as versions up to 1.3.2 left them: still replaced by the next update
        again = make_zip({"personalities.csv": "modes v2", "settings.csv": "the standard"})
        upd = standards.check(self.dir, repo="o/r", fetch=lambda url, **k: again)
        standards.install(upd, self.dir)
        self.assertEqual(self.read("personalities.csv"), "modes v2")
        self.assertFalse(standards.check(self.dir, repo="o/r", fetch=lambda url, **k: again))

    def test_learn_refuses_read_only_standards_before_touching_fixtures(self):
        standards.protect(self.dir)
        args = types.SimpleNamespace(csv=os.path.join(self.dir, "personalities.csv"),
                                     settings=os.path.join(self.dir, "settings.csv"))
        with self.assertRaises(rdm_reset.ToolError) as e:
            rdm_reset.cmd_learn(args, None, None)  # would fail on the scan if it got that far
        self.assertIn("read-only", str(e.exception))

    def test_a_zip_without_standards_changes_nothing(self):
        with self.assertRaises(updater.UpdateError):
            standards.check(self.dir, repo="o/r", fetch=lambda url, **k: make_zip({"rdm_gui.py": "x"}))
        self.assertEqual(self.read("settings.csv"), "my local edit")


class MergeTests(Folder):
    """A PC that learned models or edited fixtures keeps them when it gets GitHub's changes."""
    HEAD = "manufacturer_id,model_id,model,personality,ship_default\n"

    def modes(self, *models):
        return self.HEAD + "".join(f"0x0001,0x{n:04X},Model {n},{mode},Y\n" for n, mode in models)

    def setUp(self):
        super().setUp()
        self.start = {"personalities.csv": self.modes((1, 1), (2, 1), (3, 1)), "settings.csv": "",
                      "library/a.json": "a", "library/b.json": "b", "library/c.json": "c"}
        for rel, text in self.start.items():
            self.write(rel, text)
        standards.protect(self.dir)  # as version 1.3.2 left them
        standards.prepare(self.dir)

    def github(self, **changes):
        files = {**self.start, **{k: v for k, v in changes.pop("files", {}).items()}}
        data = make_zip({rel: text for rel, text in files.items() if text is not None})
        return standards.check(self.dir, repo="o/r", fetch=lambda url, **k: data)

    def defaults(self):
        rows = rdm_reset.load_table(os.path.join(self.dir, "personalities.csv"))
        return {r.model_id: r.personality for r in rows}

    def test_prepare_makes_the_files_writable(self):
        self.write("personalities.csv", self.start["personalities.csv"])  # raises if read-only

    def test_local_changes_alone_are_not_an_update(self):
        self.write("personalities.csv", self.modes((1, 1), (2, 9), (3, 1), (7, 1)))
        self.write("library/a.json", "edited here")
        self.write("library/mine.json", "added here")
        os.remove(os.path.join(self.dir, "library", "b.json"))
        self.assertFalse(self.github())

    def test_both_sides_are_merged(self):
        self.write("personalities.csv", self.modes((1, 1), (2, 9), (3, 1), (7, 1)))  # 2 changed, 7 learned
        self.write("library/a.json", "edited here")
        self.write("library/mine.json", "added here")
        changes = {"personalities.csv": self.modes((1, 5), (2, 6), (8, 1)),  # 1, 2 changed, 3 removed, 8 new
                   "library/a.json": "edited there", "library/b.json": "new b", "library/c.json": None}
        summary = standards.install(self.github(files=changes), self.dir)
        self.assertEqual(self.defaults(), {1: 5, 2: 9, 7: 1, 8: 1})
        self.assertEqual([self.read(f"library/{n}.json") for n in ("a", "b", "mine")],
                         ["edited here", "new b", "added here"])
        self.assertFalse(os.path.exists(os.path.join(self.dir, "library", "c.json")))
        self.assertIn("left as they are: a.json, Model 2.", summary)
        self.assertFalse(self.github(files=changes), "the same changes aren't offered again")

    def test_learned_after_the_check_survives_the_install(self):
        update = self.github(files={"personalities.csv": self.modes((1, 5), (2, 1), (3, 1))})
        self.write("personalities.csv", self.modes((1, 1), (2, 1), (3, 1), (7, 1)))
        standards.install(update, self.dir)
        self.assertEqual(self.defaults(), {1: 5, 2: 1, 3: 1, 7: 1})

    def test_shipped_tables_survive_a_merge(self):
        repo = os.path.dirname(HERE)
        for name, load in (("personalities.csv", rdm_reset.load_table), ("settings.csv", rdm_reset.load_settings)):
            with open(os.path.join(repo, name), "rb") as f:
                body = f.read()
            merged, kept = standards.merge_table(b"", b"", body)
            self.write("copy.csv", merged.decode("utf-8"))
            self.assertEqual(load(os.path.join(self.dir, "copy.csv")), load(os.path.join(repo, name)))
            self.assertEqual(kept, [])

    def test_app_update_doesnt_bring_back_removed_fixtures(self):
        os.remove(os.path.join(self.dir, "library", "b.json"))
        updater.install_zip(make_zip({"rdm_gui.py": "app", **self.start}), self.dir)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "library", "b.json")))
        self.assertEqual(self.read("rdm_gui.py"), "app")


class PublisherTests(Folder):
    def answer(self, code, out=""):
        return lambda cmd, app_dir, **k: types.SimpleNamespace(returncode=code, stdout=out, stderr="")

    def test_who_may_publish(self):
        self.assertEqual(standards.can_publish(self.dir, "o/r")[0], False, "not a git clone")
        os.mkdir(os.path.join(self.dir, ".git"))
        self.assertEqual(standards.can_publish(self.dir, "o/r", run=self.answer(0, "true\n"), gh="gh"),
                         (True, "signed in with write access to o/r"))
        self.assertFalse(standards.can_publish(self.dir, "o/r", run=self.answer(0, "false\n"), gh="gh")[0])
        ok, why = standards.can_publish(self.dir, "o/r", run=self.answer(1), gh="gh")
        self.assertFalse(ok)
        self.assertIn("gh auth login", why)


@unittest.skipUnless(HAVE_GIT, "git not installed")
class PublishTests(Folder):
    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.clone, capture_output=True, text=True, check=True)

    def setUp(self):
        super().setUp()
        self.remote = os.path.join(self.dir, "remote.git")
        self.clone = os.path.join(self.dir, "clone")
        subprocess.run(["git", "init", "--bare", "-b", "main", self.remote], capture_output=True, check=True)
        subprocess.run(["git", "clone", self.remote, self.clone], capture_output=True, check=True)
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.com")
        self.git("checkout", "-b", "main")
        for rel, text in [("personalities.csv", "a"), ("settings.csv", "b"), ("library/x.json", "{}"),
                          ("rdm_gui.py", "app")]:
            path = os.path.join(self.clone, *rel.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(text)
        self.git("add", "-A")
        self.git("commit", "-m", "start")
        self.git("push", "-u", "origin", "main")

    def test_publish_commits_only_the_data_and_pushes(self):
        self.assertIn("Nothing to publish", standards.publish("x", self.clone))
        with open(os.path.join(self.clone, "settings.csv"), "w") as f:
            f.write("new standard")
        with open(os.path.join(self.clone, "library", "y.json"), "w") as f:
            f.write("{}")
        with open(os.path.join(self.clone, "rdm_gui.py"), "w") as f:
            f.write("work in progress")  # not part of the standards: stays uncommitted
        self.assertIn("Published", standards.publish("New fixture y", self.clone))
        files = self.git("show", "--name-only", "--format=%s", "main", cwd=self.remote).stdout.split()
        self.assertEqual(files[:3], ["New", "fixture", "y"])
        self.assertEqual(sorted(files[3:]), ["library/y.json", "settings.csv"])
        self.assertIn("rdm_gui.py", self.git("status", "--short").stdout)


if __name__ == "__main__":
    unittest.main()
