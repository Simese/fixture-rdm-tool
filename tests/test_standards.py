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
        self.assertEqual(upd.describe(),
                         "settings.csv changed (settings.csv can't be read here: replaced as a whole), "
                         "1 fixture file(s) new, 1 fixture file(s) changed, 1 fixture file(s) removed")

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

    def test_a_broken_table_on_github_never_replaces_a_good_one(self):
        self.assertFalse(self.github(files={"personalities.csv": "<html>oops</html>"}))
        update = self.github(files={"personalities.csv": self.modes((1, 5), (2, 1), (3, 1))})  # repaired
        self.assertEqual((update.changed, update.kept), (["personalities.csv"], []))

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
            f.write(MergeTests.HEAD + "0x0001,0x0002,Model 2,1,Y\n")
        with open(os.path.join(self.clone, "library", "y.json"), "w") as f:
            f.write("{}")
        with open(os.path.join(self.clone, "rdm_gui.py"), "w") as f:
            f.write("work in progress")  # not part of the standards: stays uncommitted
        self.assertIn("Published", standards.publish("New fixture y", self.clone))
        files = self.git("show", "--name-only", "--format=%s", "main", cwd=self.remote).stdout.split()
        self.assertEqual(files[:3], ["New", "fixture", "y"])
        self.assertEqual(sorted(files[3:]), ["library/y.json", "settings.csv"])
        self.assertIn("rdm_gui.py", self.git("status", "--short").stdout)

    def put(self, folder, rel, text):
        with open(os.path.join(folder, *rel.split("/")), "w", encoding="utf-8", newline="") as f:
            f.write(text)

    def models(self, folder):
        rows = rdm_reset.load_table(os.path.join(folder, "personalities.csv"))
        return {r.model_id: r.personality for r in rows}

    def two_pcs(self):
        """This clone and another PC start alike. The other one changes model 1 and fixture z; this one has model 2
        and fixture x changed and model 7 and fixture mine added, saved but not published."""
        modes = MergeTests.modes
        self.put(self.clone, "personalities.csv", modes(MergeTests, (1, 1), (2, 1)))
        self.git("commit", "-am", "real table")
        self.git("push")
        other = os.path.join(self.dir, "other")
        subprocess.run(["git", "clone", self.remote, other], capture_output=True, check=True)
        self.git("config", "user.name", "Other", cwd=other)
        self.git("config", "user.email", "other@example.com", cwd=other)
        self.put(other, "personalities.csv", modes(MergeTests, (1, 5), (2, 1)))
        self.put(other, "library/z.json", "theirs")
        self.put(self.clone, "personalities.csv", modes(MergeTests, (1, 1), (2, 9), (7, 1)))
        self.put(self.clone, "library/x.json", "edited here")
        self.put(self.clone, "library/mine.json", "mine")
        return other

    def assert_merged(self, folder):
        self.assertEqual(self.models(folder), {1: 5, 2: 9, 7: 1})
        for rel, text in (("x", "edited here"), ("mine", "mine"), ("z", "theirs")):
            with open(os.path.join(folder, "library", rel + ".json"), encoding="utf-8") as f:
                self.assertEqual(f.read(), text, rel)

    def test_a_clone_without_a_base_keeps_what_was_changed_before(self):
        other = self.two_pcs()
        files = {rel: open(os.path.join(other, *rel.split("/")), encoding="utf-8").read()
                 for rel in standards.data_paths(other)}
        update = standards.check(self.clone, repo="o/r", fetch=lambda url, **k: make_zip(files))
        self.assertEqual((update.changed, update.added, update.removed),
                         (["personalities.csv"], ["library/z.json"], []))
        standards.install(update, self.clone)
        self.assert_merged(self.clone)

    def test_app_update_on_a_clone_carries_local_changes_over(self):
        other = self.two_pcs()
        self.put(other, "rdm_gui.py", "new app")
        self.put(other, "library/mine.json", "same name, theirs")
        self.git("add", "-A", cwd=other)
        self.git("commit", "-m", "new version", cwd=other)
        self.git("push", cwd=other)
        updater.install(updater.Release("9.9.9", "", "", ""), self.clone)
        self.assert_merged(self.clone)
        with open(os.path.join(self.clone, "rdm_gui.py")) as f:
            self.assertEqual(f.read(), "new app")

    def test_a_failed_pull_leaves_everything_as_it_was(self):
        other = self.two_pcs()
        self.put(other, "rdm_gui.py", "new app")
        self.git("add", "-A", cwd=other)
        self.git("commit", "-m", "new version", cwd=other)
        self.git("push", cwd=other)
        self.put(self.clone, "rdm_gui.py", "work in progress")  # git refuses to overwrite this
        before = standards.read_local(self.clone)
        with self.assertRaises(updater.UpdateError):
            standards.pull(self.clone)
        self.assertEqual(standards.read_local(self.clone), before)

    def test_a_file_open_in_another_program_stops_the_pull_first(self):
        other = self.two_pcs()
        standards.publish("from the other PC", other)
        before = standards.read_local(self.clone)
        real, locked = standards.prepare, os.path.join(self.clone, "personalities.csv")

        def prepare(app_dir):
            real(app_dir)
            os.chmod(locked, stat.S_IREAD)  # can't be opened for writing, as when Excel has it
        standards.prepare = prepare
        try:
            with self.assertRaisesRegex(updater.UpdateError, "personalities.csv can't be changed"):
                standards.pull(self.clone)
        finally:
            standards.prepare = real
        self.assertEqual(standards.read_local(self.clone), before)

    def test_putting_back_goes_on_past_a_file_that_fails(self):
        saved = {"personalities.csv": b"mine", "library/a.json": b"mine", "library/b.json": b"mine"}
        self.put(self.clone, "personalities.csv", "theirs")
        path = os.path.join(self.clone, "personalities.csv")
        os.chmod(path, stat.S_IREAD)
        with self.assertRaises(OSError):
            standards._put_back(saved, self.clone)
        left = standards.read_local(self.clone)
        self.assertEqual((left["library/a.json"], left["library/b.json"]), (b"mine", b"mine"))
        self.assertNotIn("library/x.json", left)

    def test_a_later_change_from_another_pc_arrives_after_publishing(self):
        other = self.two_pcs()
        standards.publish("from here", self.clone)
        self.put(other, "personalities.csv", MergeTests.modes(MergeTests, (1, 1), (2, 1)))
        standards.pull(other)
        self.put(other, "personalities.csv", MergeTests.modes(MergeTests, (1, 1), (2, 6), (7, 1)))
        standards.publish("model 2 again", other)
        self.assertEqual(standards.pull(self.clone).kept, [])
        self.assertEqual(self.models(self.clone)[2], 6)

    def test_a_failed_push_can_be_tried_again(self):
        other = self.two_pcs()

        def no_push(cmd, app_dir, timeout=60):
            if cmd[1] == "push":
                return types.SimpleNamespace(returncode=1, stdout="", stderr="no network")
            return standards._run(cmd, app_dir, timeout)
        with self.assertRaisesRegex(updater.UpdateError, "no network"):
            standards.publish("first try", self.clone, run=no_push)
        standards.publish("from the other PC", other)
        self.assertIn("Published", standards.publish("second try", self.clone))
        self.assert_merged(self.clone)

    def test_a_clone_where_git_doesnt_work_keeps_local_changes(self):
        self.two_pcs()
        real = standards._git_files

        def broken(*a):
            raise updater.UpdateError("git didn't run")
        standards._git_files = broken
        try:
            standards.prepare(self.clone)
            self.assertFalse(os.path.exists(os.path.join(self.clone, standards.BASE_FILE)))
            files = {"personalities.csv": MergeTests.modes(MergeTests, (1, 1), (2, 1)), "library/x.json": "{}"}
            standards.install(standards.check(self.clone, repo="o/r", fetch=lambda url, **k: make_zip(files)),
                              self.clone)
            self.assertFalse(os.path.exists(os.path.join(self.clone, standards.BASE_FILE)),
                             "or the old standards would look like changes made here once git works")
        finally:
            standards._git_files = real
        self.assertEqual(self.models(self.clone), {1: 1, 2: 9, 7: 1})

    def test_publish_merges_what_another_pc_published(self):
        other = self.two_pcs()
        standards.publish("from the other PC", other)
        self.assertIn("Published", standards.publish("from here", self.clone))
        self.assert_merged(self.clone)
        standards.pull(other)
        self.assert_merged(other)


if __name__ == "__main__":
    unittest.main()
