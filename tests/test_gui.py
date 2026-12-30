"""Smoke tests for the desktop window, driven against the simulated node."""

import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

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
                                "--test-timing"], library_path=self.library)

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

    def test_every_pc_can_edit_and_learn_but_publish_needs_github(self):
        self.app.set_can_publish(False, "installed from a download")
        self.assertIn("GitHub sign-in", self.app.access_var.get())
        self.assertEqual(str(self.app.publish_button.cget("state")), "disabled")
        tab = self.app.dmx
        for b in [self.app.save_button, self.app.remove_button, self.app.learn_button, self.app.relearn_button,
                  tab.add_file_button, tab.add_ofl_button, tab.remove_button]:
            self.assertEqual(str(b.cget("state")), "normal")
        self.assertEqual(self.run_and_wait("learn"), 0)
        self.assertTrue(self.app.modes, "learned without access to GitHub")
        self.assertTrue(self.app.save())
        self.assertEqual(str(self.app.publish_button.cget("state")), "disabled", "still off after a command")
        self.app.set_can_publish(True)
        self.assertEqual(str(self.app.publish_button.cget("state")), "normal")

    def test_updating_the_standards_saves_your_edits_first(self):
        import standards
        self.run_and_wait("learn")
        self.app._set_dirty(True)
        self.app.update_data = standards.DataUpdate(added=["library/x.json"])
        from tkinter import messagebox
        messagebox.askyesno = lambda *a, **k: self.assertFalse(self.app.dirty, "saved before asking") or False
        self.app.on_update_button()
        self.assertFalse(self.app.updating)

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
        self.assertEqual({dmx_tab.section_of(s.ch) for s in tab.strips}, set(sections), "starts with everything")
        tab.show_sections(["Intensity"])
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
        self.assertEqual(tab.strips[3].text, "78%")
        self.assertEqual(len(tab.strips), 10, "cells grouped: 5 fixture channels + W/R/G/B/A for all cells")
        red = tab.strips[6]
        self.assertEqual([c.offset for c in red.channels], list(range(7, 56, 5)))
        red.set(99)
        self.assertEqual({tab.engine.levels[o] for o in range(7, 56, 5)}, {99}, "one fader moves every cell")
        tab.group_var.set(False)
        tab.on_group_toggled()
        self.assertEqual(len(tab.strips), 55)
        tab.bank.size = (1400, 900)  # the window is hidden here
        tab.bank.rebuild()
        special = tab.strips[0]
        heights = [y1 - y0 for _s, _e, y0, y1, r in special.bands]
        least = min(15 * tab.scale, (tab.bank.bottom - tab.bank.top) / len(heights))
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

    def test_fader_bank_sizes_pages_mouse_and_keys(self):
        import faders
        self.run_and_wait("list")
        tab, bank = self.app.dmx, self.app.dmx.bank
        self.app.show_view("dmx")
        self.root.geometry("1800x1000+0+0")
        self.root.deiconify()
        tab.group_var.set(False)
        tab.on_group_toggled()

        def settle(seconds=0.15):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                self.root.update()

        def wait_slide():
            end = time.monotonic() + 3
            while bank._slide and time.monotonic() < end:
                self.root.update()
            self.assertIsNone(bank._slide)

        settle(0.4)
        c, area = bank.canvas, bank.size[0]
        self.assertEqual((len(bank.faders), bank.pages, len(bank.visible())), (55, 3, 24), "24 on screen")
        self.assertAlmostEqual(bank.width * 24, area, delta=1)
        narrow = bank.width
        bank.per_page.set(8)
        bank.rebuild()
        self.assertAlmostEqual(bank.width, narrow * 3, delta=1, msg="fewer faders on a page are wider")
        self.assertEqual(len(bank.visible()), 8)
        bank.per_page.set(24)
        bank.rebuild()

        places, look = [], bank._look
        bank._look = lambda: (places.append(bank.x), look())
        animated, faders.animations_on = faders.animations_on, lambda: True
        try:
            bank.turn_page(1)
            wait_slide()
            self.assertEqual(places, sorted(places), "it only ever moves forward")
            self.assertGreater(len(places), 4, "a page slides in, it doesn't jump")
            self.assertEqual((bank.page, bank.visible()[0].ch.offset), (1, 25))
            bank.turn_page(1)
            bank.turn_page(1)  # past the end
            wait_slide()
            self.assertEqual((bank.page, bank.visible()[-1].ch.offset), (2, 55), "the last page is a full one")
            self.assertEqual(len(bank.visible()), 24)
            faders.animations_on = lambda: False
            bank.show_page(0)
            self.assertEqual((bank.x, bank._slide), (0, None), "at once when Windows shows no animations")
        finally:
            faders.animations_on = animated
            bank._look = look

        dimmer, levels = bank.faders[3], tab.engine.levels
        x = round((dimmer.x0 + dimmer.x1) / 2)
        c.event_generate("<Button-1>", x=x, y=bank.top)
        self.assertEqual(levels[4], 255)
        c.event_generate("<B1-Motion>", x=x + 300, y=bank.bottom)
        self.assertEqual(levels[4], 0, "a drag keeps the fader it took hold of")
        c.event_generate("<ButtonRelease-1>", x=x + 300, y=bank.bottom)
        c.event_generate("<MouseWheel>", x=x, y=bank.top + 50, delta=120)
        c.event_generate("<MouseWheel>", x=x, y=bank.top + 50, delta=120, state=4)
        self.assertEqual(levels[4], 11, "wheel: one step, with Ctrl ten")
        c.event_generate("<Motion>", x=x, y=bank.top + 5)
        self.assertIn("Dimmer", tab.hint_var.get())
        self.assertEqual(c.itemcget(bank.tip, "state"), "normal")

        c.event_generate("<Button-1>", x=x, y=bank.bottom + round(16 * tab.scale))
        bank.entry[0].delete(0, "end")
        bank.entry[0].insert(0, "130")
        bank.entry[0].focus_force()
        self.root.update()
        bank.entry[0].event_generate("<Return>")
        self.assertEqual((levels[4], bank.entry), (130, None), "a typed value")
        c.focus_force()
        self.root.update()
        c.event_generate("<Up>")
        self.assertEqual(levels[4], 131)
        c.event_generate("<Right>")
        self.assertIs(bank.selected, bank.faders[4])
        tab.show_sections([])
        self.assertEqual(bank.faders, [])
        for event in ("<Button-1>", "<MouseWheel>", "<Motion>"):  # nothing there: nothing happens
            c.event_generate(event, x=50, y=100)
        c.event_generate("<Right>")

    def test_colour_faders_and_dimmers_are_gradients_of_their_light(self):
        import faders
        import fixture_profiles as fp

        def channel(role, *ranges, **more):
            return fp.Channel(1, role, role, ranges=[fp.Range(*r) for r in ranges], **more)

        self.assertEqual(faders.light_colours(channel("dimmer")), ["#000000", "#ffffff"])
        self.assertEqual(faders.light_colours(channel("red")), ["#000000", fp.ROLES["red"][1]])
        self.assertIsNotNone(faders.light_colours(channel("dimmer", (0, 5, "Off"), (6, 255, "Dimmer 0-100%"))),
                             "a dimmer described with ranges is one too")
        self.assertIsNone(faders.light_colours(channel("dimmer", (0, 200, "Dimmer"), (201, 255, "Strobe", "strobe"))),
                          "but not when a range does something else")
        self.assertIsNone(faders.light_colours(channel("zoom")))
        cool_to_warm = faders.light_colours(channel("cto"))
        self.assertEqual(faders.light_colours(channel("cto", (0, 255, "2000K to 10000K"))), cool_to_warm[::-1])

        self.run_and_wait("list")
        bank = self.app.dmx.bank
        bank.size = (1400, 900)
        bank.rebuild()
        red = next(f for f in bank.faders if f.ch.role == "red")
        red.set(0)
        top, bottom = red.picture.get(3, 0), red.picture.get(3, red.picture.height() - 1)
        red.ch.ranges = [fp.Range(0, 255, "Red")]
        red.set(128)
        self.assertEqual(red.text, "50%", "its level, not its name again")
        self.assertEqual((top, bottom), ((255, 32, 32), (0, 0, 0)), "all of it, also with the fader at 0")

    def test_wheel_slots_show_the_colour_they_are_named_after(self):
        import faders
        self.assertEqual(faders.slot_colour("Light blue"), faders.SLOT_COLOURS["light blue"])
        self.assertEqual(faders.slot_colour("Red to yellow"), faders.SLOT_COLOURS["red"])
        self.assertIsNone(faders.slot_colour("Reserved"), "'red' inside a word isn't a colour")
        self.assertIsNone(faders.slot_colour("Color Macro 1"))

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

    def test_lamp_buttons(self):
        from tkinter import messagebox
        tab = self.app.dmx
        tab.dmx_port = 9
        for model, mode in (("MegaPointe", 1), ("MegaPointe", 2), ("MAC Axiom Hybrid", None)):
            tab.default_only_var.set(False)
            p = next(p for p in tab.library if p.model == model and mode in (None, p.personality))
            tab.load_profiles(select=tab._filename(p))
            self.assertEqual(tab.lamp_box.winfo_manager(), "pack", p.title)
            tab.targets_var.set("")
            self.assertEqual({str(b.cget("state")) for b in tab.lamp_keys}, {"disabled"}, "nowhere to send")
            tab.lamp(1)
            self.assertIsNone(tab.sender)
            self.assertEqual(tab.engine.runs, [], "a lamp command that can't be sent isn't left running")

            tab.targets_var.set("127.0.0.1 0:0:0")
            sent = []
            real = tab.engine.frame
            tab.engine.frame = lambda: sent.append(real()) or sent[-1]
            tab.lamp_keys[0].invoke()
            self.assertIsNotNone(tab.sender, "one press starts the output")
            deadline = time.monotonic() + 2
            while not sent and time.monotonic() < deadline:
                time.sleep(0.01)
            shutter = p.by_role("shutter")[0]
            first = sent[0][int(tab.address_var.get()) - 1 + shutter.offset - 1]
            self.assertEqual(shutter.range_at(first).action, "closed", "closed from the very first frame")
            self.assertIn("LAMP ON", tab.engine.statuses()[0])

            messagebox.askyesno = lambda *a, **k: False
            tab.lamp_keys[1].invoke()
            self.assertFalse([s for s in tab.engine.statuses() if "LAMP OFF" in s], "Lamp off asks first")
            messagebox.askyesno = lambda *a, **k: True
            tab.lamp_keys[1].invoke()
            self.assertIn("LAMP OFF", tab.engine.statuses()[-1])
            tab.stop_output()
            tab.engine.frame = real
            self.assertEqual(tab.engine.runs, [], "the next start doesn't send Lamp off again")

            tab.start_macro(5)  # a cue tried out with the output off
            tab.address_var.set("101")  # typed, no Enter
            tab.lamp(1)
            self.assertEqual([r.macro.number for r in tab.engine.runs], [1], "only the lamp goes live")
            self.assertEqual(tab.engine.address, 101)
            tab.start_macro(5)
            frame = tab.engine.frame()
            self.assertEqual(shutter.range_at(frame[100 + shutter.offset - 1]).action, "closed", "whatever starts next")
            tab.address_var.set("201")
            tab.lamp(1)
            self.assertEqual(tab.engine.address, 201, "also with the output running")
            tab.stop_output()

            def scan_finishes(*a, **k):
                tab.set_profile(next(q for q in tab.library if q.model == "Blinder Line 10 IP"))
                return True
            messagebox.askyesno = scan_finishes
            tab.lamp(2)
            self.assertEqual((tab.engine.runs, tab.sender), ([], None), "never sent to a different fixture")
            messagebox.askyesno = lambda *a, **k: True
        wash = next(p for p in tab.library if p.model == "Blinder Line 10 IP")
        tab.load_profiles(select=tab._filename(wash))
        self.assertEqual(tab.lamp_box.winfo_manager(), "", "no lamp, no buttons")

    def test_fixture_outside_the_library_is_warned_about(self):
        self.fx.model, self.fx.model_id, self.fx.manufacturer = "Mystery Spot", 0x99, "Unknown Co"
        self.run_and_wait("list")
        self.assertIn("No faders for Unknown Co Mystery Spot", self.app.dmx.warn_var.get())

    def test_reading_the_library_again_leaves_live_output_alone(self):
        tab = self.app.dmx
        tab.engine.set_level(1, 200)
        tab.start_macro(9)
        with mock.patch("tkinter.messagebox.showinfo"):
            self.app.published(None, "no network")
            self.app.published("Published", None, True)
        self.assertEqual(tab.engine.levels[1], 200)
        self.assertEqual([r.macro.number for r in tab.engine.runs], [9])

    def test_scan_leaves_live_output_alone(self):
        tab = self.app.dmx
        tab.dmx_port = 9
        mega = next(p for p in tab.library if p.model == "MegaPointe" and p.personality == 1)
        tab.load_profiles(select=tab._filename(mega))
        tab.targets_var.set("127.0.0.1 0:0:0")
        tab.toggle_output()
        tab.strips[0].set(200)
        self.run_and_wait("list")
        self.assertEqual(tab.profile.model, "MegaPointe")
        self.assertEqual(tab.engine.levels[1], 200)
        self.assertIsNotNone(tab.sender)
        tab.stop_output()
        self.run_and_wait("list")
        self.assertEqual(tab.profile.model, "Blinder Line 10 IP", "with the output off a scan picks the fixture")

    def test_mouse_wheel_never_changes_a_list(self):
        self.assertFalse([b for b in self.root.bind_class("TCombobox") if "Wheel" in b])

    def test_all_to_zero_includes_hidden_faders(self):
        tab = self.app.dmx
        tab.engine.set_level(4, 255)
        tab.show_sections(["Colour"])
        tab.zero_all()
        self.assertEqual(set(tab.engine.levels.values()), {0})

    def pick(self, model, mode):
        tab = self.app.dmx
        p = next(p for p in tab.library if p.model == model and p.personality == mode)
        tab.load_profiles(select=tab._filename(p))
        return p

    def names(self):
        return [s.ch.name for s in self.app.dmx.strips]

    def test_hidden_faders_stay_hidden_on_this_pc(self):
        import dmx_tab
        tab = self.app.dmx
        self.app.prefs_path = os.path.join(self.tmp.name, "gui_settings.json")
        self.pick("MegaPointe", 1)
        everything = self.names()
        self.assertEqual(tab.reset_key.winfo_manager(), "", "nothing to reset yet")
        fader = next(s for s in tab.strips if s.ch.name == "Cyan")
        fader.set(200)
        tab.hide_fader(fader)
        self.assertNotIn("Cyan", self.names())
        self.assertEqual(tab.engine.levels[fader.ch.offset], fader.ch.default, "a hidden channel goes home")
        self.assertEqual((tab.reset_key.winfo_manager(), tab.reset_key.cget("text")), ("pack", "Reset hidden (1)"))
        self.pick("MegaPointe", 2)
        self.assertNotIn("Cyan", self.names(), "in every mode of the model")
        self.assertIn("Magenta", self.names())
        prefs = self.app._load_prefs()  # saved right away, not only on closing
        self.assertEqual(prefs["hidden"], {"robe megapointe": ["Cyan"]})
        self.assertEqual(dmx_tab.read_hidden(prefs["hidden"]), {"robe megapointe": {"Cyan"}})

        self.pick("MegaPointe", 1)
        tab.reset_hidden()
        self.assertEqual(self.names(), everything)
        self.assertEqual(self.app._load_prefs()["hidden"], {})
        self.assertEqual(tab.reset_key.winfo_manager(), "")

    def test_broken_hidden_setting_is_ignored(self):
        import dmx_tab
        for value in (None, [], "x", 3, {"a": None}, {"a": [1, None]}, {"a": []}):
            self.assertEqual(dmx_tab.read_hidden(value), {}, value)

    def test_hidden_channels_are_left_alone_by_the_other_faders(self):
        tab = self.app.dmx
        self.pick("MegaPointe", 1)
        shutter = tab.profile.by_role("shutter")[0]
        tab.hide_fader(next(s for s in tab.strips if s.ch is shutter))
        tab.zero_all()
        self.assertEqual(tab.engine.levels[shutter.offset], shutter.default, "or no light comes out, out of sight")
        self.assertEqual({v for o, v in tab.engine.levels.items() if o != shutter.offset}, {0})

        self.run_and_wait("list")  # Blinder Line: ten cells
        tab.group_var.set(False)
        tab.on_group_toggled()
        red = next(s for s in tab.strips if s.ch.role == "red")
        tab.hide_fader(red)
        tab.group_var.set(True)
        tab.on_group_toggled()
        together = next(s for s in tab.strips if s.ch.role == "red")
        together.set(99)
        self.assertEqual(tab.engine.levels[red.ch.offset], red.ch.default, "one hidden cell stays out of the group")
        self.assertEqual({tab.engine.levels[c.offset] for c in together.channels}, {99})
        tab.hide_fader(together)
        self.assertFalse([s for s in tab.strips if s.ch.role == "red"], "all cells at once")

    def test_choose_faders_dialog(self):
        tab = self.app.dmx
        self.pick("MegaPointe", 1)
        everything = self.names()
        win, tree, toggle, set_all, save = tab.choose_faders()
        self.assertEqual(len(tree.get_children()), len(everything))
        toggle(["0", "1"])
        self.assertEqual(self.names(), everything, "nothing changes before Save")
        save()
        self.assertFalse(win.winfo_exists())
        self.assertEqual(self.names(), everything[2:])
        self.assertNotIn("Pan", tab.section_vars)

        win, tree, toggle, set_all, save = tab.choose_faders()
        self.assertEqual(tree.set("0", "show"), "")
        toggle(["0"])
        save()
        self.assertEqual(self.names(), [everything[0], *everything[2:]])

        win, tree, toggle, set_all, save = tab.choose_faders()
        set_all(False)
        save()
        self.assertEqual((self.names(), list(tab.section_vars)), ([], []))
        self.assertIn("Reset hidden", tab.bank.empty_text)
        tab.reset_hidden()
        self.assertEqual(self.names(), everything)

    def test_a_section_comes_back_with_its_faders(self):
        from faders import section_of
        tab = self.app.dmx
        self.pick("MegaPointe", 1)
        everything = self.names()
        colours = [c for c in tab.profile.channels if section_of(c) == "Colour"]
        tab.set_hidden(tab.profile, hide=colours)
        self.assertNotIn("Colour", tab.section_vars)
        tab.section_vars["Beam"].set(False)
        tab.on_sections_changed()
        tab.reset_hidden()
        self.assertTrue(tab.section_vars["Colour"].get())
        self.assertIn("Cyan", self.names())
        self.assertFalse(tab.section_vars["Beam"].get(), "that one was switched off, not hidden")
        tab.show_sections(["Colour"])
        tab.set_hidden(tab.profile, hide=colours)  # the only section on screen
        tab.reset_hidden()
        self.assertTrue(tab.section_vars["Colour"].get())
        self.assertEqual(self.names(), everything)

    def test_a_partly_hidden_group_can_be_shown_again(self):
        tab = self.app.dmx
        self.run_and_wait("list")
        red = next(c for c in tab.profile.channels if c.role == "red")
        tab.set_hidden(tab.profile, hide=[red])
        self.assertEqual(tab.reset_key.cget("text"), "Reset hidden (1)")
        win, tree, toggle, set_all, save = tab.choose_faders()
        self.assertEqual([tree.set(i, "show") for i in tree.get_children()].count("some"), 1)
        save()
        self.assertEqual(tab.hidden_offsets(), {red.offset}, "untouched rows stay as they are")
        win, tree, toggle, set_all, save = tab.choose_faders()
        set_all(True)
        save()
        self.assertEqual(tab.hidden, {})

    def test_hiding_never_touches_the_wrong_channel(self):
        tab = self.app.dmx
        before = self.pick("MegaPointe", 1)
        stale = tab.strips[5]
        self.pick("MegaPointe", 2)
        tab.hide_fader(stale, before)
        self.assertEqual(tab.hidden, {}, "the menu belonged to another fixture")

        cyan, magenta = (next(c for c in tab.profile.channels if c.name == n) for n in ("Cyan", "Magenta"))
        tab.set_hidden(tab.profile, hide=[magenta])
        tab.engine.set_level(cyan.offset, 200)
        _win, ok, _text, name_var, _role = tab.edit_channel(cyan)
        name_var.set("Magenta")
        ok()
        self.assertIn(cyan.offset, tab.hidden_offsets())
        self.assertEqual(tab.engine.levels[cyan.offset], cyan.default)

    def test_keys_get_their_own_row_when_the_window_is_narrow(self):
        tab = self.app.dmx
        self.pick("MegaPointe", 2)
        tab.hide_fader(tab.strips[0])
        self.root.deiconify()
        self.app.show_view("dmx")
        self.root.update()
        for width, own_row in ((1000, True), (3000, False)):
            tab.fit_keys(round(width * tab.scale))
            self.assertEqual(tab.all_keys.pack_info()["in"] is tab.bank_side, own_row, width)

    def test_cues_can_be_switched_off_on_this_pc(self):
        import rdm_gui
        tab = self.app.dmx
        self.app.prefs_path = os.path.join(self.tmp.name, "gui_settings.json")
        self.pick("MegaPointe", 1)
        self.root.deiconify()
        self.app.show_view("dmx")
        self.root.geometry("{}x{}".format(*self.root.minsize()))
        self.root.update()
        narrow = tab.bank.frame.winfo_width()
        self.assertTrue(tab.cue_box.winfo_ismapped() and tab.cues_key.winfo_ismapped(), "shown until switched off")
        tab.start_macro(4)
        tab.engine.start_macro(tab.macros[1][0])
        tab.macro_buttons[4].focus_force()
        self.root.update()
        tab.cues_key.invoke()
        for _ in range(3):
            self.root.update()
        self.assertFalse(tab.cue_box.winfo_ismapped())
        self.assertEqual(str(self.root.tk.call("focus")), str(tab.cues_key), "Space can't start a cue out of sight")
        self.assertTrue(tab.cues_key.winfo_ismapped(), "the way back")
        self.assertGreater(tab.bank.frame.winfo_width(), narrow, "the faders get the room")
        self.assertEqual([r.macro.number for r in tab.engine.runs], [1],
                         "no cue runs on without its Release key; the lamp has its own keys and ends by itself")
        self.pick("MegaPointe", 2)
        self.root.update()
        self.assertFalse(tab.cue_box.winfo_ismapped(), "for every fixture")
        self.assertIs(self.app._load_prefs()["cues"], False)  # saved right away

        again = rdm_gui.App(self.root, self.csv, self.settings, [], library_path=self.library,
                            prefs_path=self.app.prefs_path)
        self.assertEqual(again.dmx.cue_box.winfo_manager(), "", "still off the next time")

        tab.cues_key.invoke()
        for _ in range(3):
            self.root.update()
        self.assertTrue(tab.cue_box.winfo_ismapped())
        self.assertGreater(tab.cue_box.winfo_rootx(), tab.bank.frame.winfo_rootx(), "back on the right")
        self.assertIs(self.app._load_prefs()["cues"], True)
        tab.bank.canvas.focus_force()
        self.root.update()
        tab.cues_key.invoke()
        self.assertEqual(str(self.root.tk.call("focus")), str(tab.bank.canvas), "the arrow keys stay on the fader")

    def test_a_stopped_reset_is_not_sent_by_the_next_start(self):
        tab = self.app.dmx
        self.pick("MegaPointe", 1)
        tab.dmx_port = int(self.node.target.rsplit(":", 1)[1])
        tab.targets_var.set("127.0.0.1 0:0:0")
        tab.toggle_output()
        self.assertIsNotNone(tab.sender)
        tab.start_macro(3)
        self.assertEqual([r.macro.number for r in tab.engine.runs], [3])
        tab.stop_output()
        self.assertEqual(tab.engine.runs, [])

    def test_wrong_address_is_refused_and_overrun_is_warned_about(self):
        tab = self.app.dmx
        tab.address_var.set("20")
        tab.on_address_changed()
        for text in ("600", "0", "abc", ""):
            tab.address_var.set(text)
            tab.on_address_changed()
            self.assertEqual((tab.address_var.get(), tab.engine.address), ("20", 20))
            self.assertIn("1 to 512", tab.warn_var.get())
        tab.address_var.set("500")
        tab.on_address_changed()
        self.assertEqual(tab.engine.address, 500)
        self.assertIn("past 512", tab.warn_var.get())
        tab.address_var.set("458")  # 55 channels: the last one is exactly 512
        tab.on_address_changed()
        self.assertEqual(tab.warn_var.get(), "")

    def test_nothing_is_sent_to_an_address_that_was_not_typed(self):
        tab = self.app.dmx
        self.pick("MegaPointe", 1)
        tab.dmx_port = int(self.node.target.rsplit(":", 1)[1])
        tab.targets_var.set("127.0.0.1 0:0:0")
        tab.address_var.set("101")
        tab.on_address_changed()
        for text in ("600", "0", "", "abc"):
            for press in (lambda: tab.lamp(1), lambda: tab.lamp(2), tab.toggle_output):
                tab.address_var.set(text)
                press()
                self.assertIsNone(tab.sender, text)
                self.assertEqual(tab.engine.runs, [], text)
                self.assertEqual(tab.address_var.get(), "101")
                self.assertIn("still 101", tab.warn_var.get(), "the warning stays")
        tab.lamp(1)  # pressed again, now that the box shows a good one
        self.assertIsNotNone(tab.sender)
        self.assertEqual(tab.warn_var.get(), "")
        tab.address_var.set("600")
        tab.toggle_output()
        self.assertIsNone(tab.sender, "stopping always works")

    def test_every_cue_fits_in_the_smallest_window(self):
        import dmx_output
        import onyx_macros
        tab = self.app.dmx
        self.root.deiconify()
        self.app.show_view("dmx")
        tab.targets_var.set("127.0.0.1 0:0:0")
        fullest = sorted(tab.choices, key=lambda p: -sum(m.available(p)[0] for m, _source in onyx_macros.macros_for(
            p, tab.show, tab.library)))[:2]
        width, height = self.root.minsize()
        for size in (f"{width}x{height}", f"{width}x{height + round(120 * tab.scale)}", f"{width * 2}x{height * 2}"):
            self.root.geometry(size)
            for profile in fullest:
                tab.load_profiles(select=tab._filename(profile))
                for warning in ("", "3 of this fixture's channels are past 512 and aren't sent."):
                    tab.warn(warning)
                    for _ in range(3):
                        self.root.update()
                    where = (size, profile.title, warning)
                    self.assertTrue(tab.cue_view.winfo_ismapped() and tab.run_list.winfo_ismapped(), where)
                    self.assertGreaterEqual(tab.cue_view.winfo_height(), tab.cue_grid.winfo_reqheight(), where)
                    self.assertFalse(tab.cue_bar.winfo_ismapped(), where)
                    self.assertGreaterEqual(tab.run_list.winfo_height(), tab.run_list.winfo_reqheight(), where)

        tab.warn("")
        self.root.minsize(1, 1)  # a small screen at a high zoom has less room than that
        self.root.geometry(f"{width}x{round(height * 0.75)}")
        for _ in range(4):
            self.root.update()
        self.assertTrue(tab.cue_bar.winfo_ismapped())
        shown = [b for b in tab.macro_buttons.values() if b.winfo_manager()]

        def in_view(key):
            top, bottom = tab.cue_view.canvasy(0), tab.cue_view.canvasy(tab.cue_view.winfo_height())
            return top <= key.winfo_y() + 1 and key.winfo_y() + key.winfo_height() <= bottom + 1

        self.assertFalse(in_view(shown[-1]))
        tab._see_cue(shown[-1])  # what Tab does
        self.root.update()
        self.assertTrue(in_view(shown[-1]))
        for _ in range(20):
            shown[0].event_generate("<MouseWheel>", delta=120)
        self.assertTrue(in_view(shown[0]))

        tab.cue_view.yview_moveto(1)
        fewest = min((p for p in tab.choices if any(m.available(p)[0] for m, _source in onyx_macros.macros_for(
            p, tab.show, tab.library))), key=lambda p: sum(m.available(p)[0] for m, _source in onyx_macros.macros_for(
                p, tab.show, tab.library)))
        tab.load_profiles(select=tab._filename(fewest))
        for _ in range(4):
            self.root.update()
        first = next(b for b in tab.macro_buttons.values() if b.winfo_manager())
        self.assertTrue(first.winfo_viewable() and in_view(first), "a short list after a long one that was scrolled")
        self.assertFalse(tab.cue_bar.winfo_ismapped())
        with mock.patch.object(dmx_output.Macro, "available", lambda *a: (False, "")):
            tab.update_macro_buttons()
            self.root.update()
            self.assertFalse(tab.cue_view.winfo_ismapped() or tab.cue_bar.winfo_ismapped(), "no cues at all")
        tab.load_profiles(select=tab._filename(fullest[0]))
        self.root.geometry(f"{width}x{height * 2}")
        for _ in range(4):
            self.root.update()
        self.assertTrue(in_view(shown[-1]))
        self.assertFalse(tab.cue_bar.winfo_ismapped())

    def test_percent_typed_on_a_fader(self):
        import faders
        self.assertEqual([faders.typed_value(t) for t in ("50%", "100 %", "0%", "77", "999", "150%")],
                         [128, 255, 0, 77, 255, 255])
        self.assertEqual([faders.typed_value(t) for t in ("", "abc", "-5", "%")], [None] * 4)

    def test_escape_closes_the_dmx_dialogs(self):
        tab = self.app.dmx
        self.root.deiconify()
        for win in (tab.edit_channel(tab.profile.channel(1))[0], tab.import_from_ofl_site()[0],
                    tab.open_import_dialog([tab.profile], "test")[0], tab.choose_faders()[0]):
            win.update()
            win.focus_force()
            win.event_generate("<Escape>")
            self.root.update()
            self.assertFalse(win.winfo_exists())

    def test_closing_during_a_reset_asks_first(self):
        from tkinter import messagebox
        asked = []
        messagebox.askyesno = lambda title, text, **k: asked.append(text)  # None: keep it open
        self.app.command, self.app.closing_risk = "reset", "A reset is still running."
        self.app._set_busy(True)
        self.assertFalse(self.app.on_close())
        self.assertIn("reset is still running", asked[0])
        self.app._set_busy(False)
        self.assertEqual(self.app.closing_risk, "")
        self.run_and_wait("learn")
        self.app.run("reset")
        self.assertIn("reset", self.app.closing_risk)
        while self.app.busy:
            self.root.update()
        self.app.run("list")
        self.assertEqual(self.app.closing_risk, "", "a scan changes nothing: just close")
        while self.app.busy:
            self.root.update()

    def test_window_settings_are_remembered(self):
        path = os.path.join(self.tmp.name, "gui_settings.json")
        self.app.prefs_path = path
        self.app.bind_var.set("2.0.0.10")
        self.app.dmx.default_only_var.set(False)
        self.app._save_prefs()
        self.assertEqual(self.app._load_prefs(), {"bind": "2.0.0.10", "every_mode": True, "faders": 24,
                                                  "hidden": {}, "cues": True})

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
