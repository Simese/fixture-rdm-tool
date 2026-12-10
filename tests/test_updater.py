"""Update check and install, with GitHub replaced by canned answers."""

import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import updater  # noqa: E402


def release_json(tag, body="notes"):
    return json.dumps({"tag_name": tag, "body": body, "zipball_url": "https://example/zip",
                       "html_url": "https://example/page"}).encode()


def make_zip(files, top="owner-repo-abc123/"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, body in files.items():
            z.writestr(top + name, body)
    return buf.getvalue()


class VersionTests(unittest.TestCase):
    def test_versions_compare_as_numbers(self):
        self.assertTrue(updater.is_newer("v1.10.0", "1.9.9"))
        self.assertTrue(updater.is_newer("2", "1.9"))
        self.assertFalse(updater.is_newer("v1.0.0", "1.0"))
        self.assertFalse(updater.is_newer("1.0.0-beta", "1.0.0"))
        with self.assertRaises(ValueError):
            updater.parse_version("latest")


class CheckTests(unittest.TestCase):
    def test_newer_release_is_reported(self):
        rel = updater.check("1.0.0", "o/r", fetch=lambda url, **k: release_json("v1.2.0", "Faster scan"))
        self.assertEqual(rel.version, "1.2.0")
        self.assertEqual(rel.notes, "Faster scan")
        self.assertEqual(rel.zip_url, "https://example/zip")

    def test_same_or_older_release_means_up_to_date(self):
        self.assertIsNone(updater.check("1.2.0", "o/r", fetch=lambda url, **k: release_json("v1.2.0")))
        self.assertIsNone(updater.check("1.3.0", "o/r", fetch=lambda url, **k: release_json("v1.2.0")))

    def test_errors_become_update_errors(self):
        def offline(url, **k):
            raise urllib.error.URLError("no network")

        def missing(url, **k):
            raise urllib.error.HTTPError(url, 404, "Not Found", None, None)

        for fetch, words in [(offline, "Can't reach GitHub"), (missing, "No releases"),
                             (lambda url, **k: b"<html>", "isn't a release"),
                             (lambda url, **k: release_json("nightly"), "isn't a version")]:
            with self.assertRaises(updater.UpdateError) as cm:
                updater.check("1.0.0", "o/r", fetch=fetch)
            self.assertIn(words, str(cm.exception))

    def test_no_repo_set(self):
        saved, updater.version.REPO = updater.version.REPO, ""
        try:
            with self.assertRaises(updater.UpdateError):
                updater.check("1.0.0", "", fetch=lambda url, **k: release_json("v9"))
        finally:
            updater.version.REPO = saved


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.write("rdm_gui.py", "old gui")
        self.write("dmx_tab.py", "same")
        self.write("settings.csv", "my standards")
        self.write("_config.bat", "set RDM_OPTS=--bind 2.0.0.10")
        self.write("library/old.json", "standards from main")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text):
        path = os.path.join(self.dir, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def read(self, rel):
        with open(os.path.join(self.dir, *rel.split("/")), encoding="utf-8") as f:
            return f.read()

    def test_replaces_app_files_and_leaves_the_standards(self):
        data = make_zip({
            "rdm_gui.py": "new gui",
            "dmx_tab.py": "same",
            "updater.py": "brand new",
            "library/new.json": "{}",
            "settings.csv": "shipped standards",
            "personalities.csv": "shipped modes",
            "_config.bat": "set RDM_OPTS=",
            "library/old.json": "standards in the release",
            ".github/workflows/x.yml": "ci",
            "../escape.txt": "nope",
        })
        written = updater.install_zip(data, self.dir, old_version="1.0.0")
        self.assertEqual(sorted(written), ["library/new.json", "personalities.csv", "rdm_gui.py", "updater.py"])
        self.assertEqual(self.read("rdm_gui.py"), "new gui")
        self.assertEqual(self.read("settings.csv"), "my standards")
        self.assertEqual(self.read("_config.bat"), "set RDM_OPTS=--bind 2.0.0.10")
        self.assertEqual(self.read("library/old.json"), "standards from main",
                         "the standards and library come from the main branch, not releases")
        self.assertEqual(self.read("personalities.csv"), "shipped modes")  # was missing, so added
        self.assertFalse(os.path.exists(os.path.join(self.dir, ".github")))
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.dir), "escape.txt")))
        backups = os.listdir(os.path.join(self.dir, "backup"))
        self.assertEqual(len(backups), 1)
        self.assertTrue(backups[0].startswith("1.0.0-"))
        with open(os.path.join(self.dir, "backup", backups[0], "rdm_gui.py"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "old gui")

    def test_zip_without_the_app_changes_nothing(self):
        with self.assertRaises(updater.UpdateError):
            updater.install_zip(make_zip({"readme.txt": "hi"}), self.dir)
        with self.assertRaises(updater.UpdateError):
            updater.install_zip(b"not a zip", self.dir)
        self.assertEqual(self.read("rdm_gui.py"), "old gui")

    def test_install_downloads_the_release_zip(self):
        rel = updater.Release("1.1.0", "", "https://example/zip", "")
        seen = []

        def fetch(url, **k):
            seen.append(url)
            return make_zip({"rdm_gui.py": "v1.1 gui"})

        summary = updater.install(rel, self.dir, fetch=fetch)
        self.assertEqual(seen, ["https://example/zip"])
        self.assertIn("Installed 1 file", summary)
        self.assertEqual(self.read("rdm_gui.py"), "v1.1 gui")


if __name__ == "__main__":
    unittest.main()
