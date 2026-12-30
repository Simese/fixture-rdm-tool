"""DMX view of the desktop window: a vertical fader per channel of the fixture on the truss (drawn by faders.py), each
showing what its values do, and a cue panel with the cues from the ONYX show. The fixture library's page in Settings is here too.

Fixtures come from library/, which is shared through GitHub with the standards (see standards.py). Adding a fixture,
editing its channels or its cue source, and removing it change the library files on this PC; Publish (Settings >
Standards) sends them to everyone.
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter
import tkinter as tk
import urllib.error
import urllib.request
from tkinter import filedialog, messagebox, ttk

import dmx_output as dmx
import fixture_profiles as fp
import onyx_macros
import theme
from faders import (MOST, OTHER_SECTION, RANGE_LETTERS, RANGE_NAMES, SECTIONS, WIDE, FaderBank,  # noqa: F401
                    band_layout, range_kind, section_of)

HERE = os.path.dirname(os.path.abspath(__file__))
NO_SOURCE = "(none)"
OFL_RAW = "https://raw.githubusercontent.com/OpenLightingProject/open-fixture-library/master/fixtures/{}.json"

def _fit(text, chars):
    return text if len(text) <= chars else text[:max(chars - 1, 1)] + "…"


def section_names(profile: fp.Profile, hidden=()):
    """The sections this fixture has channels in (other than the hidden offsets), in panel order."""
    present = {section_of(c) for c in profile.channels if c.offset not in hidden} if profile else set()
    return [name for name in [s for s, _ in SECTIONS] + [OTHER_SECTION] if name in present]


def display_groups(profile: fp.Profile, grouped: bool):
    """Channels to show as strips: [[channel]] - or, grouped, one strip per function for all cells together."""
    if not grouped or len(profile.cells()) < 2:
        return [[c] for c in profile.channels]
    out, by_key, seen, block, in_cells = [], {}, {}, 0, False
    for c in profile.channels:
        if not c.cell:
            out.append([c])
            if in_cells:  # cells split by other channels are another kind (e.g. RGBW pixels vs strobe segments)
                block, in_cells = block + 1, False
            continue
        in_cells = True
        position = seen[c.cell] = seen.get(c.cell, -1) + 1  # 1st, 2nd... channel of its cell
        key = (block, position, c.role, bool(c.fine_of))
        if key in by_key:
            by_key[key].append(c)
        else:
            by_key[key] = [c]
            out.append(by_key[key])
    return out


def model_key(profile: fp.Profile):
    """What hidden faders are remembered by: they are the same in every mode of a model."""
    return f"{profile.manufacturer} {profile.model}".strip().lower()


def channel_keys(profile: fp.Profile):
    """offset -> the channel's name, numbered where a name comes back ("Gobo", "Gobo #2"). Offsets differ between
    modes, names don't."""
    seen, keys = Counter(), {}
    for c in profile.channels:
        seen[c.name] += 1
        keys[c.offset] = c.name if seen[c.name] == 1 else f"{c.name} #{seen[c.name]}"
    return keys


def read_hidden(saved):
    """{model: {channel key}} from the settings file, without anything that doesn't belong there."""
    out = {}
    for model, keys in saved.items() if isinstance(saved, dict) else ():
        names = {k for k in keys if isinstance(k, str)} if isinstance(keys, list) else set()
        if names:
            out[model] = names
    return out


class DmxTab:
    def __init__(self, app, view, library_page, library_dir=None, show_path=None,
                 every_mode=False, per_page=MOST, hidden=None, cues=True):
        self.app = app
        self.root = app.root
        self.per_page = per_page
        self.hidden = read_hidden(hidden)  # faders this PC doesn't show
        self.library_dir = library_dir or os.path.join(HERE, "library")
        try:
            self.show = onyx_macros.load_show(show_path or os.path.join(HERE, "onyx_test_macros.json"))
        except (OSError, ValueError, KeyError):
            self.show = None
        self.macro_names = onyx_macros.macro_names(self.show)
        self.macros = {}
        self.engine = dmx.Engine()
        self.sender: dmx.DmxSender | None = None
        self.dmx_port = dmx.ARTNET_PORT  # tests point it at a local listener
        self.library: list[fp.Profile] = []
        self.choices: list[fp.Profile] = []
        self.profile: fp.Profile | None = None
        self.found = []            # fixtures from the last scan, or the one opened from the Fixtures view
        self.opened_uid = None
        self.problem = False       # the running output reported an error
        self.hint_var = tk.StringVar()
        self.group_var = tk.BooleanVar(value=True)
        self.default_only_var = tk.BooleanVar(value=not every_mode)
        self.section_vars: dict[str, tk.BooleanVar] = {}
        self.shown_sections = {name for name, _ in SECTIONS} | {OTHER_SECTION}
        self.all_choices: list[fp.Profile] = []
        self.cues_var = tk.BooleanVar(value=cues)  # not everyone uses the cue panel
        self.scale = max(1.0, self.root.winfo_fpixels("1i") / 96)  # Windows display scaling
        self.frame = view
        self._build()
        self._build_library(library_page)
        self.load_profiles()

    # --- layout ---------------------------------------------------------------

    def _build(self):
        top = ttk.Frame(self.frame, padding=(12, 12, 12, 8))
        top.pack(fill="x")
        self.output_button = ttk.Button(top, text="START OUTPUT", style="Primary.TButton", command=self.toggle_output)
        self.output_button.pack(side="right")
        self.cues_key = ttk.Checkbutton(top, text="Cues", variable=self.cues_var, style="Section.Toolbutton",
                                        command=self.on_cues_toggled)
        self.cues_key.pack(side="right", padx=8)
        self.cues_key.bind("<Enter>", lambda e: self.hint_var.set("Show or hide the cue panel on this PC"))
        self.cues_key.bind("<Leave>", lambda e: self.hint_var.set(""))
        ttk.Label(top, text="Fixture", style="Muted.TLabel").pack(side="left")
        self.fixture_var = tk.StringVar()
        self.fixture_combo = ttk.Combobox(top, textvariable=self.fixture_var, state="readonly", width=42)
        self.fixture_combo.pack(side="left", padx=(8, 16))
        self.fixture_combo.bind("<<ComboboxSelected>>", lambda e: self.on_fixture_chosen())
        ttk.Label(top, text="Address", style="Muted.TLabel").pack(side="left")
        self.address_var = tk.StringVar(value="1")
        self.good_address = 1
        addr = ttk.Spinbox(top, from_=1, to=512, width=5, textvariable=self.address_var, font=theme.NUMBERS,
                           command=self.on_address_changed)
        addr.pack(side="left", padx=(8, 16))
        addr.bind("<Return>", lambda e: self.on_address_changed())
        addr.bind("<FocusOut>", lambda e: self.on_address_changed())
        self.targets_var = tk.StringVar()  # typed in Settings > Network, or filled in by a scan
        self.route_label = ttk.Label(top)
        self.route_label.pack(side="left")
        self.targets_var.trace_add("write", lambda *a: self.show_route())

        self.warn_var = tk.StringVar()
        self.notices = {}  # what the warning line says, by subject
        self.warn_label = ttk.Label(self.frame, textvariable=self.warn_var, style="Warn.TLabel")

        self.keys_row = ttk.Frame(self.frame, padding=(12, 0, 12, 8))
        self.keys_row.pack(fill="x")
        self.keys_row.bind("<Configure>", lambda e: self.fit_keys(e.width))
        self.all_keys = ttk.Frame(self.frame)  # to the right of the sections, or in a row of its own (fit_keys)
        ttk.Button(self.all_keys, text="All to zero", command=self.zero_all).pack(side="right")
        self.home_key = ttk.Button(self.all_keys, text="Home all", command=self.home_all)
        self.home_key.pack(side="right", padx=8)
        self.lamp_box = ttk.Frame(self.all_keys)  # only shown for fixtures with a lamp to switch
        self.lamp_keys = [ttk.Button(self.lamp_box, text=text, command=lambda n=number: self.lamp(n))
                          for number, text in ((1, "Lamp on"), (2, "Lamp off"))]
        for key in self.lamp_keys:
            key.pack(side="left", padx=(8, 0))
        self.group_check = ttk.Checkbutton(self.all_keys, text="Cells together", variable=self.group_var,
                                           command=self.on_group_toggled)
        self.group_check.pack(side="right", padx=8)
        self.section_bar = ttk.Frame(self.keys_row)
        self.section_bar.pack(side="left")
        self.choose_key = ttk.Button(self.keys_row, text="Choose faders...", command=self.choose_faders)
        self.choose_key.pack(side="left", padx=(8, 0))
        self.reset_key = ttk.Button(self.keys_row, command=self.reset_hidden)  # only shown when faders are hidden
        self.all_keys.pack(in_=self.keys_row, side="right")
        for widget in (self.section_bar, self.reset_key, self.all_keys):  # other sections, a lamp or not...
            widget.bind("<Configure>", lambda e: self.fit_keys())
        self.reset_key.bind("<Unmap>", lambda e: self.fit_keys())

        foot = ttk.Frame(self.frame, padding=(12, 0, 12, 4))
        foot.pack(side="bottom", fill="x")
        self.legend_bar = ttk.Frame(foot)
        self.legend_bar.pack(side="right")
        ttk.Label(foot, textvariable=self.hint_var, style="Muted.TLabel").pack(side="left")
        body = ttk.Frame(self.frame)
        body.pack(fill="both", expand=True)
        self._build_cues(body)
        self.fader_menu = tk.Menu(self.frame, tearoff=False, bg=theme.PANEL, fg=theme.TEXT,
                                  activebackground=theme.SELECT)
        self.bank_side = ttk.Frame(body)
        self.bank_side.pack(side="left", fill="both", expand=True, padx=(12, 8))
        self.bank = FaderBank(self.bank_side, self.scale, on_set=self._set_levels, value_of=self._value_of,
                              on_hint=self._hint, on_menu=self._fader_menu,
                              on_edit=lambda f: self.edit_channel(f.ch), per_page=self.per_page,
                              on_drawn=self.show_legend)
        self.bank.frame.pack(side="bottom", fill="both", expand=True, pady=(0, 4))
        self.show_cues()
        self.show_route()

    def show_route(self):
        """Where the DMX goes, always in sight. Without it, output can't start."""
        route = self.targets_var.get().strip()
        self.route_label.configure(text=f"to {_fit(route, 44)}" if route else "Scan first: no node to send to",
                                   style="Number.TLabel" if route else "Warn.TLabel")
        if self.sender is None:
            for key in (self.output_button, *self.lamp_keys):
                key.configure(state="normal" if route else "disabled")

    def warn(self, text, subject="fixture"):
        self.notices[subject] = text
        text = "   ".join(t for t in self.notices.values() if t)
        self.warn_var.set(text)
        if text:
            self.warn_label.pack(fill="x", padx=12, pady=(0, 8), before=self.keys_row)
        else:
            self.warn_label.pack_forget()

    @property
    def strips(self):
        return self.bank.faders

    def fit_keys(self, width=None):
        """The keys for all faders go below the section keys when they don't fit beside them: above the faders only,
        so the cues keep their height."""
        width = width or self.keys_row.winfo_width()
        needed = sum(w.winfo_reqwidth() + 8 * self.scale for w in (self.section_bar, self.choose_key, self.reset_key)
                     if w.winfo_manager()) + self.all_keys.winfo_reqwidth() + 24 * self.scale
        own_row = 1 < width < needed
        if own_row != (self.all_keys.pack_info()["in"] is self.bank_side):
            self.all_keys.pack_forget()
            if own_row:
                self.all_keys.pack(in_=self.bank_side, side="top", fill="x", pady=(0, 8),
                                   before=self.bank.frame)
            else:
                self.all_keys.pack(in_=self.keys_row, side="right")
            self.all_keys.lift()

    def build_strips(self, stay=False):
        groups = [channels for channels in self.visible_groups() if section_of(channels[0]) in self.shown_sections]
        self.bank.set_groups(groups, "The fixture library is empty. Add fixtures in Settings > Fixture library."
                             if not self.profile else "Press a section above to see its faders."
                             if self.section_vars else "Every fader of this fixture is hidden. Press Reset hidden to "
                                                       "show them.", stay)

    # --- hidden faders ----------------------------------------------------------------------

    def hidden_offsets(self, profile=None):
        profile = profile or self.profile
        if profile is None:
            return set()
        keys = self.hidden.get(model_key(profile), ())
        return {offset for offset, key in channel_keys(profile).items() if key in keys}

    def visible_groups(self):
        """The channels of every fader that isn't hidden. A hidden cell isn't driven by the others either."""
        if self.profile is None:
            return []
        hidden = self.hidden_offsets()
        groups = [[c for c in channels if c.offset not in hidden]
                  for channels in display_groups(self.profile, self.group_var.get())]
        return [channels for channels in groups if channels]

    def set_hidden(self, profile, hide=(), show=()):
        """Hides and shows channels of a fixture model, and remembers it on this PC."""
        keys = channel_keys(profile)
        model = model_key(profile)
        now = (self.hidden.get(model, set()) | {keys[c.offset] for c in hide}) - {keys[c.offset] for c in show}
        self.hidden[model] = now
        if not now:
            del self.hidden[model]
        self.hidden_changed()

    def hidden_changed(self):
        self.app._save_prefs()
        self.home_hidden()
        self.build_section_bar()
        self.build_strips(stay=True)

    def home_hidden(self):
        """Nothing odd stays on out of sight."""
        for offset in self.hidden_offsets():
            self.engine.set_level(offset, self.profile.channel(offset).default)

    def hide_fader(self, fader, profile=None):
        if profile is not None and profile != self.profile:
            return  # the menu was still open when a scan picked another fixture
        self.set_hidden(self.profile, hide=fader.channels)
        self.hint_var.set(f"{fader.title} is hidden. Choose faders brings it back.")

    def reset_hidden(self):
        p = self.profile
        if p is None or not messagebox.askyesno(
                "Reset hidden faders", f"Show every fader of the {p.manufacturer} {p.model} again on this PC?"):
            return
        self.hidden.pop(model_key(p), None)
        self.hidden_changed()

    def choose_faders(self):
        """A list with every fader of the fixture, to tick the ones to show."""
        p = self.profile
        if p is None:
            return
        win = tk.Toplevel(self.root, bg=theme.BG)
        win.title("Choose faders")
        win.transient(self.root)
        frm = ttk.Frame(win, padding=16)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text=f"Faders to show for the {p.manufacturer} {p.model} on this PC, in every mode.\n"
                            "Hidden channels stay at their home value.", justify="left").pack(anchor="w", pady=(0, 8))
        hidden = self.hidden_offsets(p)
        rows = display_groups(p, self.group_var.get())
        before = []  # True, False, or None: some cells are hidden
        for channels in rows:
            states = {c.offset not in hidden for c in channels}
            before.append(states.pop() if len(states) == 1 else None)
        shown = list(before)
        buttons = ttk.Frame(frm)
        buttons.pack(side="bottom", fill="x", pady=(16, 0))
        frame, tree = self.app._tree(frm, [("show", "Show"), ("ch", "Ch"), ("name", "Name"), ("section", "Section")],
                                     [60, 60, 320, 120], height=min(16, max(4, len(rows))), selectmode="extended")
        frame.pack(fill="both", expand=True)
        for i, channels in enumerate(rows):
            name = channels[0].name + (f" (all {len(channels)} cells)" if len(channels) > 1 else "")
            tree.insert("", "end", iid=str(i), values=("", channels[0].offset, name, section_of(channels[0])))
        tree.tag_configure("off", foreground=theme.MUTED)

        def draw(i):
            tree.set(str(i), "show", "some" if shown[i] is None else "✓" if shown[i] else "")
            tree.item(str(i), tags=("off",) if shown[i] is False else ())

        def toggle(items):
            """The rows all get what the first one changes to."""
            to = not shown[int(items[0])] if items else False
            for item in items:
                shown[int(item)] = to
                draw(int(item))

        def set_all(to):
            for i in range(len(rows)):
                shown[i] = to
                draw(i)

        def save():
            win.destroy()
            changed = [i for i in range(len(rows)) if shown[i] != before[i]]
            if changed:
                self.set_hidden(p, hide=[c for i in changed if not shown[i] for c in rows[i]],
                                show=[c for i in changed if shown[i] for c in rows[i]])

        def clicked(e):
            item = tree.identify_row(e.y)
            if item and tree.identify_region(e.x, e.y) == "cell" and not e.state & 0x5:  # Shift, Ctrl: select more
                toggle([item])
        tree.bind("<ButtonRelease-1>", clicked)
        tree.bind("<space>", lambda e: (toggle(tree.selection()), "break")[1])
        for i in range(len(rows)):
            draw(i)
        ttk.Button(buttons, text="Show all", command=lambda: set_all(True)).pack(side="left")
        ttk.Button(buttons, text="Hide all", command=lambda: set_all(False)).pack(side="left", padx=8)
        ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(buttons, text="Save", command=save).pack(side="right", padx=8)
        win.bind("<Return>", lambda e: e.widget.invoke() if isinstance(e.widget, ttk.Button) else save())
        win.bind("<Escape>", lambda e: win.destroy())
        win.grab_set()
        tree.focus_set()
        if rows:
            tree.focus("0")
        return win, tree, toggle, set_all, save

    # --- the faders ----------------------------------------------------------------------------

    def show_legend(self):
        """What the block colours mean: only the kinds these faders have."""
        for child in self.legend_bar.winfo_children():
            child.destroy()
        narrow = self.bank.width < WIDE * self.scale  # the blocks then have letters instead of names
        kinds = {range_kind(r.action) for f in self.strips for r in f.ch.ranges}
        for kind, name in RANGE_NAMES.items():
            if kind in kinds:
                tk.Frame(self.legend_bar, bg=theme.RANGE[kind], width=round(10 * self.scale),
                         height=round(10 * self.scale)).pack(side="left", padx=(12, 5))
                ttk.Label(self.legend_bar, text=f"{name} ({RANGE_LETTERS[kind]})" if narrow else name, style="Muted.TLabel", font=theme.LABEL).pack(side="left")

    def _set_levels(self, fader, value):
        for ch in fader.channels:
            self.engine.set_level(ch.offset, value)

    def _value_of(self, fader):
        level = self.engine.levels.get(fader.ch.offset, fader.ch.default)
        return level, (self.engine.last_output.get(fader.ch.offset) if self.engine.runs else None)

    def _hint(self, fader, value):
        if fader is None:
            self.hint_var.set("")
            return
        ch = fader.ch
        text = f"{fader.title} · {fp.ROLES.get(ch.role, ('?',))[0]}"
        if value is None:
            text += " · double-click to edit the channel"
        else:
            r = ch.range_at(value)
            text += f": {value} = {r.label} ({r.start}-{r.end})" if r else f": {value} = {ch.describe(value)}"
        self.hint_var.set(text)

    def _fader_menu(self, fader, e):
        """Every range of the fader, to jump to."""
        ch = fader.ch
        menu = self.fader_menu
        menu.delete(0, "end")
        for i, r in enumerate(ch.ranges):
            span = f"{r.start}" if r.start == r.end else f"{r.start}-{r.end}"
            target = r.start if r.action in ("lamp_on", "lamp_off", "reset") else r.middle
            menu.add_command(label=f"{span:>8}   {r.label}", columnbreak=bool(i and i % 28 == 0),
                             command=lambda v=target: fader.set(v))
        if ch.ranges:
            menu.add_separator()
        else:
            for v, name in ((255, "Full"), (128, "Half"), (0, "Zero")):
                menu.add_command(label=f"{name} ({v})", command=lambda v=v: fader.set(v))
        menu.add_command(label=f"Home ({ch.default})", command=lambda: fader.set(ch.default))
        menu.add_command(label="Hide this fader", command=lambda p=self.profile: self.hide_fader(fader, p))
        menu.add_command(label="Edit this channel...", command=lambda: self.edit_channel(ch))
        menu.tk_popup(e.x_root, e.y_root)

    def _build_cues(self, body):
        box = ttk.Frame(body, style="Panel.TFrame", padding=12)  # placed by show_cues
        head = ttk.Frame(box, style="Panel.TFrame")
        head.pack(fill="x", pady=(0, 8))
        ttk.Label(head, text="CUES", style="PanelHead.TLabel").pack(side="left")
        self.legend_var = tk.StringVar()
        ttk.Label(head, textvariable=self.legend_var, style="PanelMuted.TLabel", font=theme.LABEL).pack(
            side="left", padx=(8, 0))
        # packed last, so GO and Release never get squeezed out; scrolls when even the small keys don't all fit
        self.cue_view = tk.Canvas(box, bg=theme.PANEL, highlightthickness=0, bd=0, takefocus=False)
        self.cue_bar = ttk.Scrollbar(box, command=self.cue_view.yview)
        self.cue_view.configure(yscrollcommand=self.cue_bar.set)
        self.cue_grid = ttk.Frame(self.cue_view, style="Panel.TFrame")
        self.cue_view.create_window(0, 0, window=self.cue_grid, anchor="nw")
        self.macro_buttons = {}
        for number, name in self.macro_names.items():
            b = ttk.Button(self.cue_grid, text=f"{number}  {name}", width=16, style="Cue.TButton",
                           command=lambda n=number: self.start_macro(n))
            b.bind("<Enter>", lambda e, n=number: self.hint_var.set(self._macro_hint(n)))
            b.bind("<Leave>", lambda e: self.hint_var.set(""))
            b.bind("<MouseWheel>", self._cue_wheel)
            b.bind("<FocusIn>", lambda e: self._see_cue(e.widget))
            self.macro_buttons[number] = b

        row = ttk.Frame(box, style="Panel.TFrame")  # playback keys at the bottom, where a console has them
        row.pack(side="bottom", fill="x", pady=(8, 0))
        for i, (text, command) in enumerate([("Release", self.release), ("Release all", self.release_all)]):
            ttk.Button(row, text=text, command=command).grid(row=1, column=i, sticky="ew", padx=2, pady=2)
        self.back_key = ttk.Button(row, text="◀  Back", style="Big.TButton", command=self.back)
        self.back_key.grid(row=0, column=0, sticky="ew", padx=2, pady=2)
        self.go_key = ttk.Button(row, text="GO  ▶", style="Big.TButton", command=self.go)
        self.go_key.grid(row=0, column=1, sticky="ew", padx=2, pady=2)
        row.columnconfigure((0, 1), weight=1, uniform="playback")
        running = ttk.Frame(box, style="Panel.TFrame")
        running.pack(side="bottom", fill="x", pady=(8, 0))
        self.run_label = ttk.Label(running, text="RUNNING", style="PanelHead.TLabel")
        self.run_label.pack(anchor="w", pady=(0, 4))
        self.run_list = tk.Listbox(running, height=3, width=20, exportselection=False, font=theme.BODY)
        theme.text_widget(self.run_list)
        self.run_list.pack(side="left", fill="x", expand=True)
        self.cue_view.pack(side="left", anchor="n")
        self.cue_grid.bind("<Configure>", lambda e: self.cue_view.configure(
            width=e.width, height=e.height, scrollregion=(0, 0, e.width, e.height)))
        for widget in (self.cue_view, self.cue_grid):
            widget.bind("<Configure>", lambda e: self._fit_cue_bar(), add="+")
            widget.bind("<MouseWheel>", self._cue_wheel)
        self.cue_box = box
        self.cues_small = False
        box.bind("<Configure>", lambda e: self.fit_cues(e.height))

    def show_cues(self):
        if self.cues_var.get():
            self.cue_box.pack(side="right", fill="y", before=self.bank_side)
        else:
            self.cue_box.pack_forget()

    def on_cues_toggled(self):
        self.show_cues()
        if not self.cues_var.get():  # a cue must not run on without its Release key; a lamp command ends by itself
            for run in list(self.engine.runs):
                if run.macro.number not in onyx_macros.LAMP_MACROS:
                    self.engine.release(run.macro.number)
            if str(self.root.tk.call("focus")).startswith(f"{self.cue_box}."):
                self.cues_key.focus_set()  # or Space would still press the hidden key
        self.app._save_prefs()

    def _cues_cut_off(self):
        return bool(self.cue_view.winfo_manager()) and self.cue_view.winfo_height() < self.cue_grid.winfo_reqheight()

    def _fit_cue_bar(self):
        if self._cues_cut_off():
            self.cue_bar.pack(side="right", fill="y", before=self.cue_view)
        else:
            self.cue_bar.pack_forget()
            self.cue_view.yview_moveto(0)

    def _cue_wheel(self, e):
        if self._cues_cut_off():
            self.cue_view.yview_scroll(-1 if e.delta > 0 else 1, "units")

    def _see_cue(self, key):
        """Tab can reach a key that is scrolled away."""
        top, total = self.cue_view.canvasy(0), max(1, self.cue_grid.winfo_reqheight())
        if key.winfo_y() < top:
            self.cue_view.yview_moveto(key.winfo_y() / total)
        elif key.winfo_y() + key.winfo_height() > top + self.cue_view.winfo_height():
            self.cue_view.yview_moveto((key.winfo_y() + key.winfo_height() - self.cue_view.winfo_height()) / total)

    def fit_cues(self, height):
        """Smaller keys when the panel is too short for this fixture's cues at full size."""
        rows = -(-sum(1 for b in self.macro_buttons.values() if b.winfo_manager()) // 2)
        small = height > 1 and height < (rows * 46 + 250) * self.scale
        if small == self.cues_small:
            return
        self.cues_small = small
        for b in self.macro_buttons.values():
            b.configure(style="CueSmall.TButton" if small else "Cue.TButton", width=18 if small else 16)
            if b.winfo_manager():
                b.grid_configure(pady=1 if small else 2)
        for b in (self.back_key, self.go_key):
            b.configure(style="TButton" if small else "Big.TButton")
        self.run_list.configure(height=1 if small else 3)
        self.run_label.pack_configure(before=self.run_list, **(dict(side="left", padx=(0, 8), pady=0) if small else
                                                               dict(side="top", padx=0, pady=(0, 4))))

    def _build_library(self, page):
        """Settings > Fixture library."""
        ttk.Checkbutton(page, text="List every mode in the DMX view, not only the one each fixture ships in",
                        variable=self.default_only_var, onvalue=False, offvalue=True,
                        command=lambda: self.load_profiles()).pack(anchor="w", pady=(0, 24))
        ttk.Label(page, text="Fixture", style="Head.TLabel").pack(anchor="w")
        self.library_combo = ttk.Combobox(page, textvariable=self.fixture_var, state="readonly", width=52)
        self.library_combo.pack(anchor="w", pady=4)
        self.library_combo.bind("<<ComboboxSelected>>", lambda e: self.on_library_chosen())
        self.source_var = tk.StringVar()
        ttk.Label(page, textvariable=self.source_var, style="Muted.TLabel", justify="left",
                  wraplength=round(640 * self.scale)).pack(anchor="w")
        row = ttk.Frame(page)
        row.pack(anchor="w", pady=(16, 24))
        ttk.Label(row, text="Copy cues from").pack(side="left")
        self.copy_var = tk.StringVar()
        self.copy_combo = ttk.Combobox(row, textvariable=self.copy_var, state="readonly", width=36,
                                       values=[NO_SOURCE] + (self.show.models if self.show else []))
        self.copy_combo.pack(side="left", padx=8)
        self.copy_combo.bind("<<ComboboxSelected>>", lambda e: self.on_copy_chosen())
        tools = ttk.Frame(page)
        tools.pack(anchor="w")
        self.add_file_button = ttk.Button(tools, text="Add from a file...", command=self.import_file)
        self.add_file_button.pack(side="left")
        self.add_ofl_button = ttk.Button(tools, text="Add from Open Fixture Library...",
                                         command=self.import_from_ofl_site)
        self.add_ofl_button.pack(side="left", padx=8)
        self.remove_button = ttk.Button(tools, text="Remove this fixture...", command=self.remove_fixture)
        self.remove_button.pack(side="left")
        ttk.Label(page, text="To edit a channel, double-click its name in the DMX view.", style="Muted.TLabel").pack(
            anchor="w", pady=(12, 0))

    # --- profiles ---------------------------------------------------------------

    def _filename(self, p):
        return fp.profile_filename(p)

    def load_profiles(self, select=None):
        self.library = fp.load_profiles(self.library_dir, builtin=True)
        self.all_choices = sorted(self.library, key=lambda p: (p.manufacturer.lower(), p.model.lower()))
        target = select or (self.profile and self._filename(self.profile))
        if self.found and not any(self._filename(p) == target for p in self.all_choices):
            best = self._match_found()
            target = best and self._filename(best)
        modes = Counter((p.manufacturer, p.model) for p in self.library)
        # hide the library's other modes, but never the one a scan found or that is on screen
        self.choices = [p for p in self.all_choices
                        if not self.default_only_var.get() or not p.builtin or p.default_mode
                        or modes[(p.manufacturer, p.model)] == 1 or self._filename(p) == target]
        self.fixture_combo["values"] = self.library_combo["values"] = [self._choice_text(p) for p in self.choices]
        index = next((i for i, p in enumerate(self.choices) if self._filename(p) == target), None)
        if index is None and self.choices:
            index = 0
        if index is not None:
            self.fixture_combo.current(index)
            self.on_fixture_chosen()
        else:
            self.set_profile(None)

    def _choice_text(self, p: fp.Profile):
        return f"{p.title} ({p.footprint} ch)"

    def on_fixture_chosen(self):
        i = self.fixture_combo.current()
        if 0 <= i < len(self.choices):
            self.set_profile(self.choices[i])

    def on_library_chosen(self):
        self.fixture_combo.current(self.library_combo.current())
        self.on_fixture_chosen()

    def set_profile(self, profile):
        self.profile = profile
        self.warn("")
        if profile is not None and profile == self.engine.profile:  # only read again: a running output carries on
            with self.engine.lock:
                self.engine.profile, self.engine.address = profile, self._address()
        else:
            self.engine.set_profile(profile, self._address())
        cells = len(profile.cells()) if profile else 0
        if cells > 1:
            self.group_check.pack(side="right", padx=8)
        else:
            self.group_check.pack_forget()
        self.build_section_bar()
        self.build_strips()
        self.source_var.set(f"Channel chart: {profile.source or 'unknown'}" if profile else "")
        self.remove_button.configure(state="normal" if profile is not None else "disabled")
        self.update_macro_buttons()
        self.fill_targets()
        self.check_room()

    def build_section_bar(self):
        for child in self.section_bar.winfo_children():
            child.destroy()
        self.section_vars = {}
        names = section_names(self.profile, self.hidden_offsets())
        if names and not self.shown_sections & set(names):
            # nothing picked that this fixture has: show them all, and keep what is only away because it's hidden
            self.shown_sections = set(names) | self.shown_sections & set(section_names(self.profile))
        counts = {}
        for channels in self.visible_groups():
            counts[section_of(channels[0])] = counts.get(section_of(channels[0]), 0) + 1
        for name in names:
            var = self.section_vars[name] = tk.BooleanVar(value=name in self.shown_sections)
            box = tk.Frame(self.section_bar, bg=theme.SECTION[name])  # the colour its faders wear
            box.pack(side="left", padx=(0, 4))
            key = ttk.Checkbutton(box, text=f"{name} {counts.get(name, 0)}", variable=var,
                                  style="Section.Toolbutton", command=self.on_sections_changed)
            key.pack(pady=(0, round(4 * self.scale)))
            key.bind("<Double-1>", lambda e, n=name: (self.show_sections([n]), "break")[1])
            key.bind("<Enter>", lambda e, n=name: self.hint_var.set(f"{n}: press to show or hide, double-click to "
                                                                    "show only these"))
            key.bind("<Leave>", lambda e: self.hint_var.set(""))
        if len(names) > 1:
            ttk.Button(self.section_bar, text="All", width=4, command=lambda: self.show_sections(names)).pack(
                side="left", fill="y", padx=(4, 0))
        hidden = self.hidden_offsets()
        if hidden:
            count = sum(1 for channels in display_groups(self.profile, self.group_var.get())
                        if any(c.offset in hidden for c in channels))
            self.reset_key.configure(text=f"Reset hidden ({count})")
            self.reset_key.pack(side="left", padx=(8, 0), after=self.choose_key)
        else:
            self.reset_key.pack_forget()
        self.choose_key.configure(state="normal" if self.profile else "disabled")

    def show_sections(self, names):
        for name, var in self.section_vars.items():
            var.set(name in names)
        self.on_sections_changed()

    def on_sections_changed(self):
        # a section without a key, because all its faders are hidden, comes back as it was
        gone = set(section_names(self.profile)) - set(self.section_vars)
        self.shown_sections = {name for name, var in self.section_vars.items() if var.get()} | (
            self.shown_sections & gone)
        self.build_strips()

    def on_group_toggled(self):
        if self.group_var.get() and self.profile:  # grouped strips show the first cell: bring the others level
            for strip_channels in self.visible_groups():
                first = self.engine.levels.get(strip_channels[0].offset, strip_channels[0].default)
                for ch in strip_channels[1:]:
                    self.engine.set_level(ch.offset, first)
        self.build_section_bar()
        self.build_strips()

    def save_profile(self, profile=None):
        """Writes the fixture to the library folder."""
        p = profile or self.profile
        if p is None:
            return
        p.builtin = True
        fp.save_profile(self.library_dir, p)
        levels = dict(self.engine.levels)
        self.engine.release()  # running cues were made for the channels as they were
        self.load_profiles(select=self._filename(p))
        for offset, v in levels.items():   # keep the faders where they were
            if offset in self.engine.levels:
                self.engine.set_level(offset, v)
        self.home_hidden()  # a new name can be one that is hidden
        self.refresh_faders()

    def remove_fixture(self):
        p = self.profile
        if p is None:
            return
        path = os.path.join(self.library_dir, self._filename(p))
        if not messagebox.askyesno("Remove fixture", f"Remove {p.title} ({p.footprint} ch) from the library?\n\n"
                                                     "Its file is deleted on this PC."):
            return
        try:
            os.remove(path)
        except OSError as e:
            messagebox.showerror("Remove fixture", f"Couldn't delete {path}: {e}")
            return
        self.profile = None
        self.load_profiles()

    # --- macros: buttons and where they come from ------------------------------------------------

    def update_macro_buttons(self):
        p = self.profile
        self.macros = {m.number: (m, src) for m, src in onyx_macros.macros_for(p, self.show, self.library)}
        self.cue_view.yview_moveto(0)  # a shorter list than the last one would be scrolled out of sight
        shown = 0
        for number, (m, source) in self.macros.items():
            button = self.macro_buttons[number]
            ok = p is not None and m.available(p)[0]
            button.configure(state="normal" if ok else "disabled", text=f"{number}  {m.name}")
            if ok:  # cues this fixture can't play aren't shown at all
                button.grid(row=shown // 2, column=shown % 2, padx=2, pady=1 if self.cues_small else 2, sticky="ew")
                shown += 1
            else:
                button.grid_remove()
        if shown:
            self.cue_view.pack(side="left", anchor="n")
        else:
            self.cue_bar.pack_forget()
            self.cue_view.pack_forget()
        self.fit_cues(self.cue_box.winfo_height())
        if self.has_lamp():
            self.lamp_box.pack(side="right", after=self.home_key)
        else:
            self.lamp_box.pack_forget()
        if not shown:
            self.legend_var.set("No cues for this fixture.")
        elif p.onyx_model:
            self.legend_var.set("From the ONYX show")
        elif p.macros_from:
            self.legend_var.set(_fit(f"Copied from {p.macros_from.split('(')[0].strip()}", 40))
        else:
            self.legend_var.set("")
        if p is None:
            self.copy_var.set(NO_SOURCE)
            self.copy_combo.configure(state="disabled")
        elif p.onyx_model:
            self.copy_var.set("(has its own cues in the show)")
            self.copy_combo.configure(state="disabled")
        else:
            self.copy_var.set(p.macros_from or NO_SOURCE)
            self.copy_combo.configure(state="readonly" if self.show else "disabled")

    def _macro_hint(self, number):
        m, source = self.macros.get(number, (None, ""))
        if m is None:
            return ""
        ok, why = m.available(self.profile)
        return f"{m.number} {m.name}" + (f" ({source})" if source else "") + f" - {m.description}"

    def on_copy_chosen(self):
        if self.profile is None or self.profile.onyx_model:
            return
        choice = self.copy_var.get()
        self.profile.macros_from = "" if choice == NO_SOURCE else choice
        self.save_profile()

    # --- fixtures found by a scan ------------------------------------------------------

    def _match_found(self):
        for f in self.found:
            best = fp.best_match(self.all_choices, f.manufacturer, f.model, f.key, f.info.personality if f.info else None)
            if best:
                return best
        return None

    def fixtures_found(self, fixtures):
        self.found = [f for f in fixtures if f.info]
        if self.sender is not None:
            return  # a scan never changes what a running output drives
        self.opened_uid = None
        self._show_found()

    def open_fixture(self, fixture):
        """Faders for one fixture of the sheet. Never starts output; stops it if it was driving something else."""
        if self.sender is not None and self.opened_uid != fixture.uid:
            self.stop_output()
        self.found, self.opened_uid = [fixture], fixture.uid
        self._show_found()

    def _show_found(self):
        best = self._match_found()
        if best is not None and (self.profile is None or self._filename(best) != self._filename(self.profile)):
            self.load_profiles(select=self._filename(best))  # one fixture type at a time: show the connected one
            return
        self.fill_targets()
        self.warn(f"No faders for {self.found[0].name}: it isn't in the fixture library. These are for "
                  f"{self.profile.title}." if best is None and self.found and self.profile else "")

    def fill_targets(self):
        if self.sender is not None:
            return  # don't change where a running output goes
        fixtures = self.found
        targets = []
        for f in fixtures:
            t = dmx.Target(f.node.ip, f.port.port_address)
            if t not in targets:
                targets.append(t)
        if targets:
            self.targets_var.set("; ".join(
                f"{t.ip} {t.port_address >> 8}:{(t.port_address >> 4) & 0xF}:{t.port_address & 0xF}"
                for t in targets))
            addresses = sorted({f.info.start_address for f in fixtures})
            if len(addresses) == 1:
                self.address_var.set(str(addresses[0]))
                self.on_address_changed()

    def parse_targets(self):
        targets = []
        for part in self.targets_var.get().replace(",", ";").split(";"):
            bits = part.split()
            if not bits:
                continue
            ip = bits[0]
            universe = dmx.parse_universe(bits[1]) if len(bits) > 1 else 0
            targets.append(dmx.Target(ip, universe))
        if not targets:
            raise ValueError("Scan first, or type where to send: node IP and universe, e.g. "
                             "169.254.11.182 0:0:0")
        return targets

    # --- output -----------------------------------------------------------------------

    def _address(self):
        """The address in the box, or the last good one if that isn't an address."""
        text = self.address_var.get().strip()
        if text.isdecimal() and 1 <= int(text) <= 512:
            self.good_address = int(text)
        return self.good_address

    def on_address_changed(self):
        """Takes over the typed address. False: it isn't one, and the box shows the last good one again."""
        typed, address = self.address_var.get().strip(), self._address()
        with self.engine.lock:
            self.engine.address = address
        self.check_room()
        if typed != str(address):
            self.address_var.set(str(address))
            if not typed.isdecimal() or int(typed) != address:  # "007" is fine, "600" isn't
                self.warn(f"The address must be 1 to 512: still {address}.", "address")
                return False
        return True

    def check_room(self):
        """Warns when the fixture's last channels don't fit in the universe."""
        end = self._address() + self.profile.footprint - 1 if self.profile else 0
        self.warn(f"{end - 512} of this fixture's {self.profile.footprint} channels are past 512 and aren't sent."
                  if end > 512 else "", "address")

    def toggle_output(self):
        if self.sender is not None:
            self.stop_output()
            return
        if not self.on_address_changed():
            return  # never to a fixture that wasn't asked for; the warning says why
        try:
            targets = self.parse_targets()
        except ValueError as e:
            messagebox.showerror("Where to send DMX", str(e))
            return
        try:
            self.sender = dmx.DmxSender(targets, self.engine.frame, self.app.bind_var.get().strip(),
                                        self.dmx_port).start()
        except OSError as e:
            messagebox.showerror("DMX output", f"Couldn't open a network socket: {e}")
            return
        self.problem = False
        self.output_button.configure(text="STOP OUTPUT", style="Big.TButton")
        self.app.output_changed()
        self.app.write_log(f"DMX output on: {', '.join(t.label for t in targets)}, address {self._address()}")

    def stop_output(self):
        if self.sender is None:
            return
        sender, self.sender = self.sender, None
        sender.stop(blackout=True)
        for number in (*onyx_macros.LAMP_MACROS, onyx_macros.RESET_MACRO):  # never sent again by the next start
            self.engine.release(number)
        self.output_button.configure(text="START OUTPUT", style="Primary.TButton")
        self.show_route()
        self.app.output_changed()
        self.app.write_log("DMX output off (sent a blackout).")

    def home_all(self):
        self.engine.home()
        self.refresh_faders()

    def zero_all(self):
        hidden = self.hidden_offsets()  # those stay home: a closed shutter nobody can see looks like a dead lamp
        for ch in self.profile.channels if self.profile else []:  # also the sections not on screen
            if ch.offset not in hidden:
                self.engine.set_level(ch.offset, 0)
        self.refresh_faders()

    # --- the lamp ---------------------------------------------------------------------------

    def has_lamp(self):
        return self.profile is not None and all(onyx_macros.lamp_cues(self.profile, action)
                                                for action in onyx_macros.LAMP_MACROS.values())

    def lamp(self, number):
        """Runs LAMP ON (1) or LAMP OFF (2), starting the output if it's off."""
        entry = self.macros.get(number)
        if entry is None or not self.has_lamp():
            return
        if not self.on_address_changed():  # typed without Enter: pressing a key doesn't leave the box
            return  # never the lamp of another fixture; the warning says why
        meant = self.profile, self._address()
        name = "Lamp on" if number == 1 else "Lamp off"
        if number == 2 and not messagebox.askyesno(
                "Lamp off", f"Switch off the lamp of the {self.profile.title} at address {self._address()}?\n\n"
                            "It has to cool down before it can be switched on again."
                            + ("" if self.sender else "\n\nThis starts the DMX output.")):
            return
        if (self.profile, self._address()) != meant:  # a scan finished while the question was open
            self.app.write_log(f"{name}: not sent, another fixture was picked meanwhile.")
            return
        if self.sender is None:
            self.engine.release()  # cues tried out on the faders don't go live with the lamp
        self.engine.start_macro(entry[0])  # before the output, so the shutter is closed from the first frame
        if self.sender is None:
            self.toggle_output()
            if self.sender is None:  # it couldn't start, and has said why
                self.engine.release(number)
                return
        self.app.write_log(f"{name}: sent for {onyx_macros.LAMP_HOLD:g} seconds with the shutter closed.")

    # --- running macros -------------------------------------------------------------------------

    def start_macro(self, number):
        entry = self.macros.get(number)
        if self.profile is None or entry is None or not entry[0].available(self.profile)[0]:
            return
        if number == onyx_macros.RESET_MACRO:
            self.engine.release()  # reset releases everything else, as in ONYX
        self.engine.start_macro(entry[0])
        if self.sender is None:
            self.hint_var.set("Cue started on the faders only. Press START OUTPUT to send it to the fixture.")

    def go(self):
        self.engine.go(self._selected_run())

    def back(self):
        self.engine.back(self._selected_run())

    def release(self):
        number = self._selected_run()
        if number is not None or self.engine.runs:
            self.engine.release(number if number is not None else self.engine.runs[-1].macro.number)

    def release_all(self):
        self.engine.release()

    def _selected_run(self):
        sel = self.run_list.curselection()
        if not sel:
            return None
        try:
            return int(self.run_list.get(sel[0]).split()[0])
        except (ValueError, IndexError):
            return None

    # --- periodic refresh (called from the app's poll loop) -------------------------------

    def refresh(self):
        if self.sender is not None:
            if bool(self.sender.error) != self.problem:
                self.problem = bool(self.sender.error)
                self.app.output_changed(self.problem)
                self.app.write_log(f"Output problem: {self.sender.error}" if self.problem else "Output is back.")
        else:
            self.engine.frame()  # keep macros stepping so the faders show what would be sent
        statuses = self.engine.statuses()
        if statuses != list(self.run_list.get(0, "end")):
            selected = self._selected_run()
            self.run_list.delete(0, "end")
            for s in statuses:
                self.run_list.insert("end", s)
            numbers = [int(s.split()[0]) for s in statuses]
            if statuses:
                self.run_list.selection_set(numbers.index(selected) if selected in numbers else len(statuses) - 1)
        self.refresh_faders()

    def refresh_faders(self):
        for fader in self.strips:
            fader.show(*self._value_of(fader))

    # --- adding fixtures -----------------------------------------------------------------

    def import_file(self):
        path = filedialog.askopenfilename(
            title="Fixture file: Open Fixture Library JSON (open-fixture-library.org > fixture > Download > OFL), "
                  "or a profile saved by this app",
            filetypes=[("Fixture JSON", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            profiles = fp.load_profile_file(path)
        except (OSError, ValueError, KeyError, TypeError) as e:
            messagebox.showerror("Add fixture", f"Couldn't read {os.path.basename(path)}: {e}")
            return
        if not profiles:
            messagebox.showerror("Add fixture", "That file has no modes.")
            return
        self.open_import_dialog(profiles, os.path.basename(path))

    def import_from_ofl_site(self):
        win = tk.Toplevel(self.root, bg=theme.BG)
        win.title("Add from Open Fixture Library")
        win.transient(self.root)
        frm = ttk.Frame(win, padding=14)
        frm.pack(fill="both")
        ttk.Label(frm, text="Fixture page on open-fixture-library.org, or manufacturer/fixture:").pack(anchor="w")
        var = tk.StringVar()
        entry = ttk.Entry(frm, textvariable=var, width=60)
        entry.pack(fill="x", pady=4)
        entry.focus_set()
        ttk.Label(frm, text="e.g. https://open-fixture-library.org/robe/robin-t1-profile   or   glp/jdc1",
                  style="Muted.TLabel").pack(anchor="w")

        def fetch():
            key = fixture_key(var.get())
            if not key:
                messagebox.showerror("Open Fixture Library", "Give it as manufacturer/fixture, e.g. glp/jdc1.",
                                     parent=win)
                return
            try:
                with urllib.request.urlopen(OFL_RAW.format(key), timeout=20) as r:
                    data = json.loads(r.read().decode("utf-8"))
                profiles = fp.profiles_from_ofl(data)
            except urllib.error.HTTPError as e:
                messagebox.showerror("Open Fixture Library", f"{key}: not found ({e.code}).", parent=win)
                return
            except (OSError, ValueError, KeyError, TypeError) as e:
                messagebox.showerror("Open Fixture Library", f"Couldn't get {key}: {e}", parent=win)
                return
            win.destroy()
            self.open_import_dialog(profiles, f"OFL {key}")

        buttons = ttk.Frame(frm)
        buttons.pack(anchor="e", pady=(10, 0))
        ttk.Button(buttons, text="Get", command=fetch).pack(side="left", padx=4)
        ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="left")
        entry.bind("<Return>", lambda e: fetch())
        win.bind("<Escape>", lambda e: win.destroy())
        win.grab_set()
        return win, var, fetch

    def open_import_dialog(self, imported, source_name):
        unmatched = next((f for f in self.found if not fp.best_match(self.all_choices, f.manufacturer, f.model, f.key)),
                         None)
        win = tk.Toplevel(self.root, bg=theme.BG)
        win.title(f"Add {source_name}")
        win.transient(self.root)
        frm = ttk.Frame(win, padding=14)
        frm.pack(fill="both")
        ttk.Label(frm, text="Mode:").grid(row=0, column=0, sticky="w")
        mode_combo = ttk.Combobox(frm, state="readonly", width=56,
                                  values=[f"{p.mode} ({p.footprint} ch)" for p in imported])
        mode_combo.grid(row=0, column=1, pady=4, sticky="w")
        mode_combo.current(0)
        ttk.Label(frm, text="Name:").grid(row=1, column=0, sticky="w")
        name_var = tk.StringVar(value=f"{imported[0].manufacturer} {imported[0].model}".strip())
        ttk.Entry(frm, textvariable=name_var, width=58).grid(row=1, column=1, pady=4, sticky="w")
        ttk.Label(frm, text="Recognise by (RDM name):").grid(row=2, column=0, sticky="w")
        match_var = tk.StringVar(value=(unmatched.model if unmatched and unmatched.model
                                        else ", ".join(imported[0].match) or imported[0].model))
        ttk.Entry(frm, textvariable=match_var, width=58).grid(row=2, column=1, pady=4, sticky="w")
        ttk.Label(frm, text="Copy cues from:").grid(row=3, column=0, sticky="w")
        copy_combo = ttk.Combobox(frm, state="readonly", width=56,
                                  values=[NO_SOURCE] + (self.show.models if self.show else []))
        copy_combo.grid(row=3, column=1, pady=4, sticky="w")
        copy_combo.current(0)
        ttk.Label(frm, text="Words of the fixture's RDM model name, comma separated: when a scan finds a fixture "
                            "whose name contains them, the DMX view picks this profile. Pick a similar show fixture "
                            "below to carry its cues across.",
                  style="Muted.TLabel", wraplength=560, justify="left").grid(row=4, column=0, columnspan=2,
                                                                             sticky="w", pady=(6, 0))

        def ok():
            p = imported[mode_combo.current()]
            text = name_var.get().strip()
            if text:
                maker, _, model = text.partition(" ")
                p.manufacturer, p.model = (maker, model) if model else (p.manufacturer, text)
            p.match = [w.strip() for w in match_var.get().split(",") if w.strip()]
            p.builtin = True
            if unmatched is not None:
                p.manufacturer_id, p.model_id = unmatched.key
            else:
                p.manufacturer_id = p.model_id = 0
            p.personality = 0
            choice = copy_combo.get()
            p.macros_from = "" if choice == NO_SOURCE else choice
            p.source = (p.source or source_name) if source_name in (p.source or "") else \
                f"{p.source} ({source_name})".strip()
            if os.path.exists(os.path.join(self.library_dir, self._filename(p))) and not messagebox.askyesno(
                    "Add fixture", f"{p.title} is already in the library. Replace it?", parent=win):
                return
            fp.apply_known_controls(p)
            fp.save_profile(self.library_dir, p)
            win.destroy()
            self.load_profiles(select=self._filename(p))
            self.app.write_log(f"Added {p.title} ({p.footprint} ch) from {source_name}.")

        buttons = ttk.Frame(frm)
        buttons.grid(row=5, column=0, columnspan=2, sticky="e", pady=(10, 0))
        ttk.Button(buttons, text="Add", command=ok).pack(side="left", padx=4)
        ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="left")
        win.bind("<Escape>", lambda e: win.destroy())
        win.grab_set()
        return win, ok, mode_combo, copy_combo

    def edit_channel(self, ch: fp.Channel):
        win = tk.Toplevel(self.root, bg=theme.BG)
        win.title(f"Channel {ch.offset}")
        win.transient(self.root)
        frm = ttk.Frame(win, padding=14)
        frm.pack(fill="both", expand=True)
        name_var = tk.StringVar(value=ch.name)
        role_names = {k: v[0] for k, v in fp.ROLES.items()}
        role_var = tk.StringVar(value=role_names.get(ch.role, ch.role))
        cell_var, default_var, fine_var = (tk.StringVar(value=str(ch.cell)), tk.StringVar(value=str(ch.default)),
                                           tk.StringVar(value=str(ch.fine_of or "")))
        rows = [("Name:", ttk.Entry(frm, textvariable=name_var, width=36)),
                ("Function:", ttk.Combobox(frm, textvariable=role_var, values=list(role_names.values()),
                                           state="readonly", width=33)),
                ("Cell / pixel (0 = whole fixture):", ttk.Spinbox(frm, from_=0, to=256, textvariable=cell_var,
                                                                  width=6)),
                ("Home value:", ttk.Spinbox(frm, from_=0, to=255, textvariable=default_var, width=6)),
                ("Fine channel of (channel no., empty = no):", ttk.Entry(frm, textvariable=fine_var, width=8))]
        for i, (label, widget) in enumerate(rows):
            ttk.Label(frm, text=label).grid(row=i, column=0, sticky="w", pady=2)
            widget.grid(row=i, column=1, sticky="w", pady=2)
        note = "Value ranges, one per line:  start-end  what it does  [action]\nactions: " + \
            ", ".join(f"[{a}] {fp.ACTION_NAMES[a]}" for a in fp.ACTIONS if a)
        note = "Saving changes the library on this PC; Publish (Settings > Standards) sends it to everyone.\n\n" + note
        ttk.Label(frm, text=note, style="Muted.TLabel", wraplength=520, justify="left").grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(10, 2))
        text = tk.Text(frm, width=70, height=14, font=theme.NUMBERS)
        theme.text_widget(text)
        text.grid(row=6, column=0, columnspan=2, sticky="nsew")
        text.insert("1.0", fp.format_ranges(ch.ranges))
        ttk.Label(frm, text="Example:  0-7 Open [open]   8-127 Strobe slow to fast [strobe]   200 Reset [reset]",
                  style="Muted.TLabel").grid(row=7, column=0, columnspan=2, sticky="w")

        def ok():
            try:
                ranges = fp.parse_ranges(text.get("1.0", "end"))
                cell, default = int(cell_var.get() or 0), int(default_var.get() or 0)
                fine = int(fine_var.get()) if fine_var.get().strip() else 0
                if not 0 <= default <= 255:
                    raise ValueError("home value must be 0-255")
                if fine and (fine == ch.offset or self.profile.channel(fine) is None):
                    raise ValueError(f"there is no other channel {fine}")
            except ValueError as e:
                messagebox.showerror("Channel", str(e), parent=win)
                return
            ch.name = name_var.get().strip() or f"Ch {ch.offset}"
            ch.role = next((k for k, v in role_names.items() if v == role_var.get()), ch.role)
            ch.cell, ch.default, ch.fine_of, ch.ranges = cell, default, fine, ranges
            if "edited" not in self.profile.source:
                self.profile.source = (self.profile.source + ", edited").lstrip(", ")
            win.destroy()
            self.save_profile()

        buttons = ttk.Frame(frm)
        buttons.grid(row=8, column=0, columnspan=2, sticky="e", pady=(10, 0))
        ttk.Button(buttons, text="Save", command=ok).pack(side="left", padx=4)
        ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="left")
        win.bind("<Escape>", lambda e: win.destroy())
        win.grab_set()
        return win, ok, text, name_var, role_var

    def close(self):
        self.stop_output()


def fixture_key(text: str):
    """'https://open-fixture-library.org/robe/robin-t1-profile' or 'robe/robin-t1-profile' -> 'robe/robin-t1-profile'."""
    text = text.strip().split("?")[0].split("#")[0].rstrip("/")
    text = re.sub(r"^https?://[^/]+/", "", text)
    text = re.sub(r"^fixtures/", "", text)
    text = re.sub(r"\.json$", "", text)
    m = re.fullmatch(r"([a-z0-9-]+)/([a-z0-9-]+)", text.lower())
    return f"{m.group(1)}/{m.group(2)}" if m else ""
