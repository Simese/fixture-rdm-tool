"""Smoke tests for the desktop window, driven against the simulated node."""

import os
import shutil
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

try:
    import tkinter as tk
    _root = tk.Tk()
    _root.destroy()
    HAVE_TK = True
except Exception:  # no Tk or no display
    HAVE_TK = False

import rdm_reset  # noqa: E402
from sim_node import SimNode  # noqa: E402
from test_rdm_reset import acme_fixture  # noqa: E402


@unittest.skipUnless(HAVE_TK, "Tk not available")
class GuiTests(unittest.TestCase):
    def setUp(self):
        import rdm_gui
        from tkinter import messagebox
        self.tmp = tempfile.TemporaryDirectory()
        self.csv = os.path.join(self.tmp.name, "personalities.csv")
        self.settings = os.path.join(self.tmp.name, "settings.csv")
        self.fx = acme_fixture()
        self.node = SimNode([(0, [self.fx])]).__enter__()
        self.root = tk.Tk()
        self.root.withdraw()
        # Answer every dialog with "yes" so the test never blocks on a window.
        self._saved = (messagebox.askyesno, messagebox.askyesnocancel, messagebox.showerror)
        messagebox.askyesno = lambda *a, **k: True
        messagebox.askyesnocancel = lambda *a, **k: True
        self.errors = []
        messagebox.showerror = lambda *a, **k: self.errors.append(a)
        # a copy of the library, so editing tests never touch the real one
        self.library = os.path.join(self.tmp.name, "library")
        shutil.copytree(os.path.join(os.path.dirname(HERE), "library"), self.library)
        self.app = rdm_gui.App(self.root, self.csv, self.settings,
                               ["--node", self.node.target, "--bind", "127.0.0.1", "--listen-port", "0",
                                "--test-timing"], library_path=self.library, editor=True)

    def tearDown(self):
        from tkinter import messagebox
        messagebox.askyesno, messagebox.askyesnocancel, messagebox.showerror = self._saved
        self.root.destroy()
        self.node.__exit__(None, None, None)
        self.tmp.cleanup()

    def run_and_wait(self, command, *extra):
        self.app.run(command, *extra)
        deadline = time.monotonic() + 30
        while self.app.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.02)
        self.root.update()
        self.assertFalse(self.app.busy, "command didn't finish")
        return self.app.last_exit_code

    def test_learn_edit_standard_and_reset(self):
        self.assertEqual(self.run_and_wait("learn"), 0)
        self.assertTrue(self.fx.at_factory())
        self.assertEqual(len(self.app.model_tree.get_children()), 1)

        self.app.select_model((0x3806, 0x07E6))
        names = [self.app.setting_tree.item(i)["values"][1] for i in self.app.setting_tree.get_children()]
        self.assertIn("INVERT_PIXEL_ORDER", names)
        index = names.index("INVERT_PIXEL_ORDER")
        self.app.select_setting(index)
        self.app.value_var.set("1 - Yes")
        self.app.on_editor_changed()
        self.assertTrue(self.app.dirty)

        self.app.mode_var.set(self.app.mode_combo["values"][1])  # 14CH
        self.app.on_mode_chosen()
        self.assertTrue(self.app.save())
        rows = {r.pid: r for r in rdm_reset.load_settings(self.settings)}
        self.assertEqual(rows[0xA007].standard_value, 1)
        self.assertEqual([r.ship_default for r in rdm_reset.load_table(self.csv)], [False, True])

        self.assertEqual(self.run_and_wait("reset"), 0)
        self.assertEqual((self.fx.current, self.fx.settings[0xA007], self.fx.address), (2, 1, 1))
        statuses = [self.app.fixture_tree.item(i)["values"][0] for i in self.app.fixture_tree.get_children()]
        self.assertEqual(statuses, ["● At standard"])

        self.assertEqual(self.run_and_wait("list"), 0)
        statuses = [self.app.fixture_tree.item(i)["values"][0] for i in self.app.fixture_tree.get_children()]
        self.assertEqual(statuses, ["● At standard"])

    def test_update_button_offers_a_newer_release(self):
        import standards
        import updater
        self.assertEqual(self.app.update_button.cget("text"), "Check for updates")
        self.app.update_checked(None, None, "Can't reach GitHub: offline", True)  # quiet: log only
        self.assertEqual(self.errors, [])
        self.app.update_checked(updater.Release("9.0.0", "notes", "https://example/zip", ""), None, None, True)
        self.assertEqual(self.app.update_button.cget("text"), "Update to v9.0.0")
        self.app.update_installed("", "Download failed: offline", False, False)
        self.assertEqual(len(self.errors), 1)
        self.assertEqual(self.app.update_button.cget("text"), "Update to v9.0.0")
        self.assertFalse(self.app.busy)
        data = standards.DataUpdate(files={"library/x.json": b"{}"}, added=["library/x.json"])
        self.app.update_checked(None, data, None, True)
        self.assertEqual(self.app.update_button.cget("text"), "Update standards")
        self.assertIn("1 fixture file(s) new", data.describe())

    def test_read_only_without_repository_access(self):
        self.app.set_editor(False, "installed from a download")
        self.assertIn("Read-only", self.app.access_var.get())
        for b in [self.app.save_button, self.app.publish_button, self.app.remove_button, self.app.learn_button]:
            self.assertEqual(str(b.cget("state")), "disabled")
        self.app.run("learn")
        self.assertFalse(self.app.busy, "Learn writes the standards: not offered")
        self.assertEqual(self.run_and_wait("list"), 0)
        self.assertEqual(str(self.app.learn_button.cget("state")), "disabled", "still locked after a command")
        self.assertEqual(str(self.app.scan_button.cget("state")), "normal")
        tab = self.app.dmx
        self.assertFalse(tab.editable)
        self.assertEqual(str(tab.add_file_button.cget("state")), "disabled")
        self.assertEqual(str(tab.remove_button.cget("state")), "disabled")
        from tkinter import messagebox
        saved, messagebox.showinfo = messagebox.showinfo, lambda *a, **k: None
        try:
            self.assertIsNone(tab.edit_channel(tab.profile.channel(1)))
            tab.save_profile()
        finally:
            messagebox.showinfo = saved
        self.app.set_editor(True, "test")
        self.assertEqual(str(self.app.save_button.cget("state")), "normal")
        self.assertTrue(tab.editable)

    def test_rename_setting_and_options(self):
        self.run_and_wait("learn")
        self.app.select_model((0x3806, 0x07E6))
        rows = self.app.model_settings()
        index = [r.pid for r in rows].index(0xA007)
        self.app.select_setting(index)
        row = self.app.current_setting
        self.assertEqual(self.app.rename_values(row), [0, 1])
        self.app.rename_setting(row, "Invert Pixel", {0: "No", 1: "Reversed"})  # "No" = fixture's name: not stored
        self.assertTrue(self.app.save())
        saved = {r.pid: r for r in rdm_reset.load_settings(self.settings)}[0xA007]
        self.assertEqual((saved.label_text, saved.option_labels), ("Invert Pixel", "1=Reversed"))
        names = [self.app.setting_tree.item(i)["values"][1] for i in self.app.setting_tree.get_children()]
        self.assertIn("Invert Pixel", names)
        self.app.rename_setting(self.app.current_setting, "INVERT_PIXEL_ORDER", {})  # back to the fixture's
        self.assertEqual((self.app.current_setting.label_text, self.app.current_setting.option_labels), ("", ""))

    def test_rename_dialog_opens(self):
        self.run_and_wait("learn")
        self.app.select_model((0x3806, 0x07E6))
        self.app.select_setting(1)
        self.app.open_rename_dialog()
        self.root.update()
        dialogs = [w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)]
        self.assertEqual(len(dialogs), 1)
        dialogs[0].destroy()

    def test_dmx_tab_faders_output_and_macros(self):
        import socket
        import fixture_profiles as fp
        tab = self.app.dmx
        self.run_and_wait("list")
        self.assertEqual(tab.profile.model, "Blinder Line 10 IP", "the scan picks the library fixture")
        self.assertTrue(tab.profile.builtin)
        import dmx_tab
        sections = dmx_tab.section_names(tab.profile)
        self.assertEqual(sections[0], "Intensity")
        self.assertEqual({dmx_tab.section_of(s.ch) for s in tab.strips}, {"Intensity"},
                         "only the picked section's faders are shown")
        tab.section_vars["Colour"].set(True)
        tab.on_sections_changed()
        self.assertEqual({dmx_tab.section_of(s.ch) for s in tab.strips}, {"Intensity", "Colour"})
        tab.show_sections(sections)
        self.assertEqual(len(tab.strips), 10, "one vertical fader per function, cells grouped")
        self.assertEqual(len(tab.choices), 12, "default modes only: one entry per library fixture")
        self.assertIn("15CH", " ".join(tab.fixture_combo["values"]), "Pixel Line ships in 15CH")
        tab.default_only_var.set(False)
        tab.load_profiles()
        self.assertGreater(len(tab.choices), 30, "every mode")
        self.assertEqual(tab.profile.model, "Blinder Line 10 IP", "the fixture on screen stays")
        tab.default_only_var.set(True)
        tab.load_profiles()
        self.assertIn("127.0.0.1 0:0:0", tab.targets_var.get(), "targets come from the scan")
        self.assertEqual(str(tab.macro_buttons[9].cget("state")), "normal", "show macro for the Blinder Line")
        self.assertEqual(str(tab.macro_buttons[4].cget("state")), "disabled", "no pan/tilt on a blinder")
        self.assertEqual(tab.macro_buttons[4].winfo_manager(), "", "and its key isn't shown")

        win, ok, text, name_var, role_var = tab.edit_channel(tab.profile.channel(14))
        name_var.set("Cell 2 blue")
        ok()
        self.assertEqual(tab.library_dir, self.library)
        library_file = os.path.join(self.library, fp.profile_filename(tab.profile))
        with open(library_file, encoding="utf-8") as f:
            self.assertIn("Cell 2 blue", f.read(), "an editor's change goes into the library file")
        self.assertEqual(tab.profile.channel(14).name, "Cell 2 blue")

        tab.strips[3].set(200)  # dimmer
        self.assertEqual(tab.strips[3].desc_var.get(), "78%")
        self.assertEqual(len(tab.strips), 10, "cells grouped: 5 fixture channels + W/R/G/B/A for all cells")
        red = tab.strips[6]
        self.assertEqual([c.offset for c in red.channels], list(range(7, 56, 5)))
        red.set(99)
        self.assertEqual({tab.engine.levels[o] for o in range(7, 56, 5)}, {99}, "one fader moves every cell")
        tab.group_var.set(False)
        tab.on_group_toggled()
        self.assertEqual(len(tab.strips), 55)
        tab.show_rows(1)  # paging rows, not pixel-scrolling: the first row is taken off screen
        self.assertEqual(tab.strips[0].frame.winfo_manager(), "")
        self.assertEqual(tab.strips[tab._columns()].frame.winfo_manager(), "grid")
        tab.show_rows(0)
        self.assertEqual(tab.strips[0].frame.winfo_manager(), "grid")
        special = tab.strips[0]
        heights = [y1 - y0 for _s, _e, y0, y1, r in special.bands]
        least = min(special.g.min_band, (special.g.fader_h - 4) / len(heights))
        self.assertGreaterEqual(min(heights), least - 0.01, "every special-function range gets its share")
        self.assertGreater(min(heights), 10, "and is big enough to click")
        for s_, e_, y0, y1, r in special.bands:
            self.assertTrue(s_ <= special.value_at((y0 + y1) / 2) <= e_)
        before, name = len(tab.all_choices), fp.profile_filename(tab.profile)
        tab.remove_fixture()
        self.assertFalse(os.path.exists(library_file), "remove deletes the library file")
        self.assertEqual(len(tab.all_choices), before - 1)
        shutil.copy(os.path.join(os.path.dirname(HERE), "library", name), library_file)
        tab.load_profiles(select=name)

        rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        rx.bind(("127.0.0.1", 0))
        rx.settimeout(2)
        tab.dmx_port = rx.getsockname()[1]
        tab.targets_var.set("127.0.0.1 0:0:0")
        tab.toggle_output()
        try:
            base = int(tab.address_var.get()) - 1
            self.assertEqual(base, 39, "address from the scan")
            tab.strips[3].set(77)
            tab.start_macro(10)  # the show's STROBE steps: only the strobe channel, dimmer from the fader
            tab.go()
            self.root.update()
            tab.refresh()
            deadline = time.monotonic() + 2
            data = b""
            while time.monotonic() < deadline:
                pkt, _ = rx.recvfrom(1024)
                data = pkt[18 + base:]
                if data[3] == 77 and data[2] != 8:
                    break
            self.assertEqual(data[3], 77)
            self.assertNotEqual(data[2], 8, "strobe channel driven by the macro")
            self.assertIn("STROBE", tab.run_list.get(0))
        finally:
            tab.toggle_output()
            rx.close()
        self.assertIsNone(tab.sender)

    def test_fixture_sheet_states_and_keys(self):
        app = self.app
        self.assertEqual(app.empty_title.cget("text"), "No scan yet")
        self.assertEqual(app.scan_button.cget("style"), "Primary.TButton", "the next thing to do is Scan")
        self.assertEqual(str(app.reset_button.cget("state")), "disabled")
        self.assertEqual(self.run_and_wait("learn"), 0)
        self.fx.address = 40
        self.assertEqual(self.run_and_wait("list"), 0)
        self.assertEqual(app.reset_button.cget("text"), "RESET 1 TO STANDARD", "address 40 isn't the standard")
        self.assertEqual(app.reset_button.cget("style"), "Primary.TButton")
        self.assertEqual(app.count_keys["change"].number.cget("text"), "1")
        app.set_filter("ok")
        self.assertEqual(app.fixture_tree.get_children(), ())
        app.set_filter("ok")
        self.assertEqual(len(app.fixture_tree.get_children()), 1, "the same key again shows everything")

        asked = []
        from tkinter import messagebox
        messagebox.askyesno = lambda *a, **k: asked.append((a, k))  # None: don't
        self.run_and_wait("reset")
        self.assertIn("1 x ", asked[0][0][1], "the question names the fixtures")
        self.assertEqual(asked[0][1]["default"], "no")
        self.assertEqual(self.fx.address, 40, "nothing changed")
        messagebox.askyesno = lambda *a, **k: True
        self.assertEqual(self.run_and_wait("reset"), 0)
        self.assertEqual(app.reset_button.cget("text"), "ALL AT STANDARD")
        self.assertEqual(app.fixture_tree.item("0")["values"][3], 1, "the sheet shows the new address")

        app.select_model((0x3806, 0x07E6))
        app.mode_var.set(app.mode_combo["values"][1])
        app.on_mode_chosen()
        self.assertTrue(app.save())
        self.assertEqual(app.empty_title.cget("text"), "The standards changed", "the old result no longer holds")
        self.assertEqual(app.reset_button.cget("text"), "RESET TO STANDARD")

    def test_failed_command_shows_why(self):
        self.app.extra_args = ["--node", "127.0.0.1:9", "--bind", "127.0.0.1", "--listen-port", "0", "--test-timing"]
        self.assertNotIn(self.run_and_wait("list"), (0, 1))
        self.assertTrue(self.app.banner_var.get())
        self.assertEqual(self.app.banner.winfo_manager(), "pack")

    def test_open_in_dmx_never_starts_output(self):
        self.run_and_wait("list")
        app, tab = self.app, self.app.dmx
        app.fixture_tree.selection_set("0")
        self.root.update()
        app.open_in_dmx()
        self.assertEqual(app.view_var.get(), "dmx")
        self.assertIsNone(tab.sender)
        self.assertEqual(tab.address_var.get(), "40")
        tab.dmx_port = 9
        tab.toggle_output()
        self.assertEqual(app.live_key.winfo_manager(), "pack", "live in the top bar")
        app.show_view("settings")
        app.live_key.invoke()
        self.assertIsNone(tab.sender, "the same key stops it from any view")
        self.assertEqual(app.live_key.winfo_manager(), "")
        tab.toggle_output()
        self.run_and_wait("reset")
        self.assertIsNone(tab.sender, "Reset stops the output first")
        tab.targets_var.set("")
        self.assertEqual(str(tab.output_button.cget("state")), "disabled", "nowhere to send")

    def test_window_settings_are_remembered(self):
        path = os.path.join(self.tmp.name, "gui_settings.json")
        self.app.prefs_path = path
        self.app.bind_var.set("2.0.0.10")
        self.app.dmx.default_only_var.set(False)
        self.app._save_prefs()
        self.assertEqual(self.app._load_prefs(), {"bind": "2.0.0.10", "every_mode": True})

    def test_invalid_value_is_refused(self):
        self.run_and_wait("learn")
        self.app.select_model((0x3806, 0x07E6))
        names = [self.app.setting_tree.item(i)["values"][1] for i in self.app.setting_tree.get_children()]
        self.app.select_setting(names.index("INVERT_PIXEL_ORDER"))
        self.app.value_var.set("7")
        self.app.on_editor_changed()
        self.assertTrue(self.errors)
        self.assertFalse(self.app.dirty)


if __name__ == "__main__":
    unittest.main()
