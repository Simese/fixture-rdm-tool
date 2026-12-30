#!/usr/bin/env python3
"""Desktop window for rdm_reset.py, laid out like a lighting console: view keys on top, commands at the bottom.

FIXTURES  what's on the truss, what's off-standard, and the Reset key
DMX       faders and cues for the connected fixture (dmx_tab.py)
SETTINGS  everything that isn't day-to-day: network, standards, fixture library, updates, log

The standards and the fixture library can be changed on every PC. They are shared through GitHub (standards.py):
updates are merged in, and a PC that may change the repository can publish its copy.
"""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import tkinter as tk
from collections import Counter
from tkinter import messagebox, ttk

import dmx_tab
import standards
import theme
import updater
import version
import rdm_reset as core

HERE = os.path.dirname(os.path.abspath(__file__))
APP_ID = "FixtureRDMTool.App"  # Windows groups the taskbar button by this, and then shows our icon


def set_icon(root: tk.Tk):
    """The black-and-white PT icon, for this window, its dialogs and the taskbar."""
    try:
        if sys.platform == "win32":
            root.iconbitmap(default=os.path.join(HERE, "icon.ico"))
        else:
            root.iconphoto(True, tk.PhotoImage(file=os.path.join(HERE, "icon.png")))
    except tk.TclError:
        pass  # icon file missing: keep the default


# kind: (status text, order in the table - worst first)
KINDS = {"failed": ("✕ Failed", 0), "change": ("▲ Needs reset", 1), "skip": ("– Not checked", 2),
         "ok": ("● At standard", 3)}
VIEWS = [("fixtures", "FIXTURES"), ("dmx", "DMX"), ("settings", "SETTINGS")]
PAGES = [("network", "Network"), ("standards", "Standards"), ("library", "Fixture library"),
         ("updates", "Updates"), ("log", "Log")]
PREFS_FILE = "gui_settings.json"


def detail_text(a: core.Assessment) -> str:
    """What's different about a fixture, in plain words."""
    if a.kind == "ok":
        return "Reset done" if a.message == "reset done" else ""
    if "(run learn)" in a.message:
        return "This model has no standard yet"
    return a.message.replace(" -> ", " → ").replace("addr ", "address ")


def short_detail(a: core.Assessment) -> str:
    """detail_text for the sheet: settings are counted, not listed. Selecting the row shows the whole text."""
    if a.kind != "change" or not a.setting_changes:
        return detail_text(a)
    parts = a.message.split(", ")
    keep = [p for p in parts if p == "factory reset" or p.startswith(("mode ", "addr "))]
    n = len(a.setting_changes)
    return ", ".join(keep + [f"{n} setting{'' if n == 1 else 's'}"]).replace(" -> ", " → ").replace("addr ", "address ")


class CountKey(tk.Frame):
    """A big count with its label. Press it to list only those fixtures."""

    def __init__(self, parent, label, colour, command):
        super().__init__(parent, bg=theme.BG, highlightthickness=1, highlightbackground=theme.BG,
                         highlightcolor=theme.WHITE, takefocus=True, cursor="hand2")
        self.colour = colour
        self.number = tk.Label(self, font=theme.COUNT, bg=theme.BG, anchor="w")
        self.number.pack(fill="x", padx=12, pady=(4, 0))
        self.label = tk.Label(self, text=label, font=theme.LABEL, bg=theme.BG, anchor="w")
        self.label.pack(fill="x", padx=12, pady=(0, 4))
        self.bar = tk.Frame(self, height=3, bg=theme.BG)
        self.bar.pack(fill="x")
        for w in (self, self.number, self.label):
            w.bind("<Button-1>", lambda e: command())
        for seq in ("<space>", "<Return>"):
            self.bind(seq, lambda e: command())

    def show(self, count, selected):
        bg = theme.SELECT if selected else theme.BG
        for w in (self, self.number, self.label):
            w.configure(bg=bg)
        self.bar.configure(bg=theme.WHITE if selected else theme.BG)
        self.number.configure(text="–" if count is None else str(count), fg=self.colour if count else theme.MUTED)
        self.label.configure(fg=theme.TEXT if selected else theme.MUTED)


class GuiConsole(core.Console):
    """Runs on the worker thread; hands everything to the Tk thread through the event queue."""

    def __init__(self, app: "App"):
        self.app = app

    def say(self, text: str = ""):
        self.app.events.put(("log", text))

    def confirm(self, question: str) -> bool:
        done, box = threading.Event(), {}
        self.app.events.put(("confirm", question, done, box))
        done.wait()
        return box.get("ok", False)

    def show_fixtures(self, assessments):
        self.app.events.put(("fixtures", assessments))

    def found_fixtures(self, fixtures):
        self.app.events.put(("found", fixtures))

    def found_nodes(self, addrs):
        self.app.events.put(("nodes", addrs))


def model_key_text(key):
    return f"{key[0]:04X}:{key[1]:04X}"


class App:
    def __init__(self, root: tk.Tk, csv_path: str, settings_path: str, extra_args=(), library_path=None,
                 prefs_path=None):
        self.root = root
        self.csv_path = csv_path
        self.settings_path = settings_path
        self.library_path = library_path or core.default_path("library")
        self.can_publish = False  # until GitHub says so (see standards.can_publish)
        self.extra_args = list(extra_args)  # tests point the tool at a simulator
        self.events = queue.Queue()
        self.busy = False
        self.dirty = False
        self.last_exit_code = None
        self.modes: list[core.ModeRow] = []
        self.settings: list[core.SettingRow] = []
        self.current_model = None
        self.current_setting: core.SettingRow | None = None
        self.prefs_path = prefs_path  # None: nothing is remembered (tests)
        self.prefs = self._load_prefs()
        self.assessments = None    # the fixtures on screen; None until a scan
        self.standards_changed = False  # since the last scan
        self.filter = None         # show only this kind; None for all
        self.rows = {}             # table row id -> Assessment
        self.command = ""          # the running (or last) command
        self.closing_risk = ""     # why closing the window now would do harm
        self.last_error = ""
        self.known_nodes = []      # node(s) the last scan used; the next scan asks them first
        self.known_bind = None
        self.update_release = None  # a newer release, once the check finds one
        self.update_data = None     # newer standards / library on GitHub
        self.updating = False

        theme.apply(root)
        for wheel in root.bind_class("TCombobox"):  # scrolling past a list must not pick something else in it
            if "MouseWheel" in wheel:
                root.unbind_class("TCombobox", wheel)
        set_icon(root)
        root.title("Fixture RDM Tool")
        scale = theme.scale_of(root)
        room = root.winfo_screenwidth(), root.winfo_screenheight() - round(80 * scale)
        width, height = (min(round(v * scale), most) for v, most in zip((1320, 800), room))
        root.geometry(f"{width}x{height}")
        root.minsize(*(min(round(v * scale), most) for v, most in zip((1000, 640), room)))
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._build()
        self.load_files()
        root.after(100, self.poll)

    # --- remembered between runs --------------------------------------------------

    def _load_prefs(self):
        try:
            with open(self.prefs_path, encoding="utf-8") as f:
                prefs = json.load(f)
            return prefs if isinstance(prefs, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def _save_prefs(self):
        if not self.prefs_path:
            return
        hidden = {model: sorted(keys) for model, keys in sorted(self.dmx.hidden.items())}
        prefs = {"bind": self.bind_var.get().strip(), "every_mode": not self.dmx.default_only_var.get(),
                 "faders": self.dmx.bank.per_page.get(), "hidden": hidden,
                 "cues": self.dmx.cues_var.get()}
        try:
            with open(self.prefs_path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(prefs, f, indent=2)
            os.replace(self.prefs_path + ".tmp", self.prefs_path)
        except OSError as e:  # not worth stopping the app from closing
            self.write_log(f"Couldn't save this PC's settings: {e}")

    # --- layout: top bar, the current view, status line ---------------------------------

    def _build(self):
        self.px = theme.scale_of(self.root)
        self.buttons = []       # off while a command runs
        self.bind_var = tk.StringVar(value=str(self.prefs.get("bind", "")))
        self.status_var = tk.StringVar(value="Ready")

        top = ttk.Frame(self.root, style="Panel.TFrame")
        top.pack(fill="x")
        tk.Label(top, text="PT", bg=theme.WHITE, fg=theme.BG, font=theme.TITLE, padx=12).pack(side="left", fill="y",
                                                                                                  padx=(0, 8))
        self.view_var = tk.StringVar()
        self.view_keys = {}
        for name, text in VIEWS:
            key = ttk.Radiobutton(top, text=text, value=name, variable=self.view_var, style="View.Toolbutton",
                                  command=lambda n=name: self.show_view(n))
            key.pack(side="left", fill="y")
            self.view_keys[name] = key
        output = ttk.Frame(top, style="Panel.TFrame")  # always in the same corner, in every view
        output.pack(side="right", fill="y")
        self.live_key = ttk.Button(output, style="Live.TButton", command=lambda: self.dmx.stop_output())
        self.off_label = ttk.Label(output, text="OUTPUT OFF", style="PanelMuted.TLabel", font=theme.KEY_FONT)
        self.off_label.pack(side="right", fill="y", padx=16)
        self.update_key = ttk.Button(top, command=self.on_update_button)
        self.summary_var = tk.StringVar()
        self.summary_label = ttk.Label(top, textvariable=self.summary_var, style="PanelMuted.TLabel")
        self.summary_label.pack(side="right", padx=12)
        self.live_line = tk.Frame(self.root, height=round(4 * self.px), bg=theme.PANEL)
        self.live_line.pack(fill="x")

        status = ttk.Frame(self.root, style="Panel.TFrame")
        status.pack(side="bottom", fill="x")
        ttk.Button(status, text="Show log", style="Link.TButton", command=lambda: self.open_settings("log")).pack(
            side="right", padx=8, pady=2)
        ttk.Label(status, textvariable=self.status_var, style="PanelMuted.TLabel", font=theme.LABEL).pack(
            side="left", padx=12, pady=4)

        body = ttk.Frame(self.root)
        body.pack(fill="both", expand=True)
        self.views = {name: ttk.Frame(body) for name, _ in VIEWS}
        self._build_settings(self.views["settings"])
        self._build_fixtures(self.views["fixtures"])
        self.dmx = dmx_tab.DmxTab(self, self.views["dmx"], self.pages["library"], self.library_path,
                                  every_mode=bool(self.prefs.get("every_mode")),
                                  per_page=self.prefs.get("faders"), hidden=self.prefs.get("hidden"),
                                  cues=self.prefs.get("cues") is not False)
        self._build_network(self.pages["network"])
        self.show_view("fixtures")

        for i, (name, _) in enumerate(VIEWS, 1):
            self.root.bind(f"<Control-Key-{i}>", lambda e, n=name: self.show_view(n))
        self.root.bind("<F5>", lambda e: self.run("list"))
        self.root.bind("<Control-b>", lambda e: self.dmx.stop_output())
        self.root.bind("<Configure>", self._resized)

    def _resized(self, e):
        if e.widget is self.root:  # on a narrow window the summary is the first thing to go
            if e.width < 1180 * self.px:
                self.summary_label.pack_forget()
            elif not self.summary_label.winfo_manager():
                self.summary_label.pack(side="right", padx=12)

    def show_view(self, name):
        for frame in self.views.values():
            frame.pack_forget()
        self.views[name].pack(fill="both", expand=True)
        self.view_var.set(name)

    def open_settings(self, page):
        self.show_view("settings")
        self._show_page(page)

    def _show_page(self, page):
        for frame in self.pages.values():
            frame.pack_forget()
        self.pages[page].pack(side="left", fill="both", expand=True, padx=24, pady=16)
        self.page_var.set(page)

    def output_changed(self, problem: bool = False):
        """Called when DMX output starts, stops or hits a problem: shown the same way in every view."""
        live = self.dmx.sender is not None
        self.live_line.configure(bg=theme.BAD if live and problem else theme.LIVE if live else theme.PANEL)
        self.live_key.pack_forget()
        self.off_label.pack_forget()
        if live:
            self.live_key.configure(text="■  OUTPUT PROBLEM: STOP" if problem else "■  OUTPUT LIVE: STOP",
                                    style="Problem.TButton" if problem else "Live.TButton")
            self.live_key.pack(side="right", fill="y")
        else:
            self.off_label.pack(side="right", fill="y", padx=16)

    def _tree(self, parent, columns, widths, **kw):
        frame = ttk.Frame(parent)
        tree = ttk.Treeview(frame, columns=[c for c, _ in columns], show="headings", **kw)
        for (cid, title), w in zip(columns, widths):
            tree.heading(cid, text=title, anchor="w")
            tree.column(cid, width=round(w * self.px), anchor="w", stretch=w > 150)
        sb = ttk.Scrollbar(frame, command=tree.yview)
        tree.pack(fill="both", expand=True)

        def scrolled(first, last):  # the scrollbar only takes room when there is something to scroll
            sb.set(first, last)
            if float(first) <= 0 and float(last) >= 1:
                sb.pack_forget()
            elif not sb.winfo_manager():
                sb.pack(side="right", fill="y", before=tree)

        tree.configure(yscrollcommand=scrolled)
        return frame, tree

    def _build_fixtures(self, view):
        counts = ttk.Frame(view)
        counts.pack(fill="x", padx=12, pady=8)
        self.count_keys = {}
        for kind, label, colour in [(None, "FOUND", theme.TEXT), ("failed", "FAILED", theme.BAD),
                                    ("change", "NEED RESET", theme.WARN), ("skip", "NOT CHECKED", theme.TEXT),
                                    ("ok", "AT STANDARD", theme.OK)]:
            key = CountKey(counts, label, colour, lambda k=kind: self.set_filter(k))
            key.pack(side="left", padx=(0, 4))
            self.count_keys[kind] = key

        actions = ttk.Frame(view, style="Panel.TFrame", padding=12)  # before the table: never squeezed out
        actions.pack(side="bottom", fill="x")
        self.scan_button = ttk.Button(actions, text="SCAN", command=lambda: self.run("list"))
        self.scan_button.pack(side="left")
        self.reset_button = ttk.Button(actions, command=lambda: self.run("reset"))
        self.reset_button.pack(side="right")
        self.open_dmx_button = ttk.Button(actions, text="Open in DMX", style="Big.TButton", command=self.open_in_dmx)
        self.open_dmx_button.pack(side="right", padx=12)

        self.banner = tk.Frame(view, bg=theme.BG, highlightthickness=1, highlightbackground=theme.BAD)
        ttk.Button(self.banner, text="Network settings", command=lambda: self.open_settings("network")).pack(
            side="right", padx=8, pady=8)
        self.banner_var = tk.StringVar()
        tk.Label(self.banner, textvariable=self.banner_var, bg=theme.BG, fg=theme.BAD, font=theme.BODY,
                 justify="left", anchor="w", wraplength=round(760 * self.px)).pack(side="left", padx=12, pady=8)

        self.table_frame, self.fixture_tree = self._tree(
            view, [("status", "Status"), ("fixture", "Fixture"), ("mode", "Mode"), ("addr", "Address"),
                   ("detail", "Details"), ("where", "Node and output"), ("uid", "UID")],
            [124, 220, 100, 64, 200, 150, 112], selectmode="browse")
        self.fixture_tree.column("fixture", stretch=False)  # spare width goes to the details
        self.table_frame.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        # ttk colours whole rows, so only the ones that need a look are coloured
        for tag, colour in [("change", theme.WARN), ("failed", theme.BAD), ("skip", theme.MUTED)]:
            self.fixture_tree.tag_configure(tag, foreground=colour)
        self.fixture_tree.bind("<Double-1>", lambda e: self.open_in_dmx())
        self.fixture_tree.bind("<Return>", lambda e: self.open_in_dmx())
        self.fixture_tree.bind("<<TreeviewSelect>>", self.on_fixture_selected)

        self.empty = tk.Frame(self.table_frame, bg=theme.FIELD)
        self.empty_title = tk.Label(self.empty, bg=theme.FIELD, fg=theme.TEXT, font=theme.TITLE)
        self.empty_title.pack()
        self.empty_text = tk.Label(self.empty, bg=theme.FIELD, fg=theme.MUTED, font=theme.BODY)
        self.empty_text.pack(pady=(4, 0))
        self.refresh_fixtures()

    # --- settings pages -----------------------------------------------------------

    def _build_settings(self, view):
        nav = ttk.Frame(view, style="Panel.TFrame")
        nav.pack(side="left", fill="y")
        self.page_var = tk.StringVar()
        self.pages = {}
        for name, text in PAGES:
            ttk.Radiobutton(nav, text=text, value=name, variable=self.page_var, style="Page.Toolbutton", width=14,
                            command=lambda n=name: self._show_page(n)).pack(fill="x")
            self.pages[name] = ttk.Frame(view)
            ttk.Label(self.pages[name], text=text, style="Title.TLabel").pack(anchor="w", pady=(0, 12))
        self._build_standards(self.pages["standards"])
        self._build_updates(self.pages["updates"])
        self._build_log(self.pages["log"])
        self._show_page("network")

    def _build_network(self, page):
        for label, var, width, hint in [
                ("This PC's IP address", self.bind_var, 24,
                 "Leave empty to choose automatically. Set it if this PC has several network cards and Scan picks "
                 "the wrong one."),
                ("Send DMX to", self.dmx.targets_var, 48,
                 "Scan fills this in. By hand: node IP and universe, e.g. 2.144.182.10 0:0:0. Separate several with "
                 "a semicolon.")]:
            ttk.Label(page, text=label, style="Head.TLabel").pack(anchor="w")
            ttk.Entry(page, textvariable=var, width=width, font=theme.NUMBERS).pack(anchor="w", pady=4)
            ttk.Label(page, text=hint, style="Muted.TLabel", wraplength=round(620 * self.px), justify="left").pack(
                anchor="w", pady=(0, 24))
        ttk.Label(page, text="Close ONYX before scanning: only one of the two can use the Art-Net port at a time.",
                  style="Muted.TLabel").pack(anchor="w")

    def _build_updates(self, page):
        ttk.Label(page, text=f"Version {version.VERSION}").pack(anchor="w")
        ttk.Label(page, text="Updates also bring the latest standards and fixture library. The app checks every time "
                             "it starts.", style="Muted.TLabel").pack(anchor="w", pady=(4, 12))
        self.update_button = ttk.Button(page, text="Check for updates", command=self.on_update_button)
        self.update_button.pack(anchor="w")

    def _build_log(self, page):
        bar = ttk.Frame(page)
        bar.pack(fill="x", pady=(0, 8))
        ttk.Button(bar, text="Copy log", command=self.copy_log).pack(side="left")
        self.preview_button = ttk.Button(bar, text="Preview reset (changes nothing)",
                                         command=lambda: self.run("reset", "--dry-run"))
        self.preview_button.pack(side="left", padx=8)
        self.buttons.append(self.preview_button)
        frame = ttk.Frame(page)
        frame.pack(fill="both", expand=True)
        self.log = tk.Text(frame, height=6, wrap="none", font=theme.NUMBERS, state="disabled", padx=8, pady=8)
        theme.text_widget(self.log)
        sb = ttk.Scrollbar(frame, command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log.pack(fill="both", expand=True)

    def copy_log(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.log.get("1.0", "end"))
        self.status_var.set("Log copied")

    def _build_standards(self, tab):
        self.access_var = tk.StringVar()
        ttk.Label(tab, textvariable=self.access_var, style="Muted.TLabel").pack(anchor="w", pady=(0, 12))
        left = ttk.Frame(tab)
        left.pack(side="left", fill="y")
        self.learn_button = ttk.Button(left, text="Learn new models", command=lambda: self.run("learn"))
        model_keys = ttk.Frame(left)
        model_keys.pack(side="bottom", fill="x", pady=(8, 0))
        self.learn_button.pack(side="bottom", fill="x", pady=(8, 0))
        self.buttons.append(self.learn_button)
        frame, self.model_tree = self._tree(left, [("model", "Model"), ("id", "RDM ID")], [184, 78],
                                            selectmode="browse")
        frame.pack(fill="y", expand=True)
        self.model_tree.bind("<<TreeviewSelect>>", lambda e: self.on_model_selected())

        right = ttk.Frame(tab, padding=(16, 0, 0, 0))
        right.pack(side="left", fill="both", expand=True)
        row = ttk.Frame(right)
        row.pack(fill="x")
        ttk.Label(row, text="Standard DMX mode").pack(side="left")
        self.mode_var = tk.StringVar()
        self.mode_combo = ttk.Combobox(row, textvariable=self.mode_var, state="readonly", width=36)
        self.mode_combo.pack(side="left", padx=8)
        self.mode_combo.bind("<<ComboboxSelected>>", lambda e: self.on_mode_chosen())

        table, self.setting_tree = self._tree(
            right, [("apply", "Apply"), ("setting", "Setting"), ("factory", "Factory"),
                    ("standard", "Standard"), ("options", "Options")], [56, 190, 110, 110, 160],
            selectmode="browse")
        self.setting_tree.tag_configure("custom", foreground=theme.INFO)
        self.setting_tree.tag_configure("off", foreground=theme.MUTED)
        self.setting_tree.bind("<<TreeviewSelect>>", lambda e: self.on_setting_selected())

        editor = ttk.LabelFrame(right, text="Selected setting", padding=8)
        self.edit_name = ttk.Label(editor, text="(select a setting)", style="Head.TLabel")
        self.edit_name.grid(row=0, column=0, columnspan=5, sticky="w", pady=(0, 6))
        self.apply_var = tk.BooleanVar()
        self.apply_check = ttk.Checkbutton(editor, text="Apply on reset", variable=self.apply_var,
                                           command=self.on_editor_changed)
        self.apply_check.grid(row=1, column=0, padx=(0, 12))
        ttk.Label(editor, text="Standard value").grid(row=1, column=1)
        self.value_var = tk.StringVar()
        self.value_combo = ttk.Combobox(editor, textvariable=self.value_var, width=15)
        self.value_combo.grid(row=1, column=2, padx=8)
        self.value_combo.bind("<<ComboboxSelected>>", lambda e: self.on_editor_changed())
        self.value_combo.bind("<Return>", lambda e: self.on_editor_changed())
        self.value_combo.bind("<FocusOut>", lambda e: self.on_editor_changed())
        self.factory_button = ttk.Button(editor, text="Use factory", command=self.use_factory_value)
        self.factory_button.grid(row=1, column=3)
        self.rename_button = ttk.Button(editor, text="Rename...", command=self.open_rename_dialog)
        self.rename_button.grid(row=1, column=4, padx=(8, 0))
        self.edit_hint = ttk.Label(editor, text="", style="Muted.TLabel", justify="left",
                                   wraplength=round(500 * self.px))
        self.edit_hint.grid(row=2, column=0, columnspan=5, sticky="w", pady=(4, 0))

        bottom = ttk.Frame(right)
        bottom.pack(side="bottom", fill="x", pady=(8, 0))  # the table gives way, never the buttons
        editor.pack(side="bottom", fill="x")
        table.pack(fill="both", expand=True, pady=8)
        self.save_button = ttk.Button(bottom, text="Save", command=self.save)
        self.save_button.pack(side="left")
        self.discard_button = ttk.Button(bottom, text="Discard", command=self.discard)
        self.discard_button.pack(side="left", padx=6)
        self.publish_button = ttk.Button(bottom, text="Publish...", command=self.publish)
        self.publish_button.pack(side="left", padx=(12, 0))
        self.remove_button = ttk.Button(model_keys, text="Remove...", command=self.remove_model)
        self.remove_button.pack(side="right")
        self.relearn_button = ttk.Button(model_keys, text="Re-learn...", command=self.relearn_model)
        self.relearn_button.pack(side="left")
        self.buttons += [self.relearn_button, self.publish_button]
        self.dirty_var = tk.StringVar()
        ttk.Label(bottom, textvariable=self.dirty_var, style="Warn.TLabel").pack(side="left", padx=10)
        self.set_can_publish(False)
        self._set_editor_enabled(False)

    # --- who may publish ------------------------------------------------------

    def set_can_publish(self, can_publish: bool, reason: str = ""):
        self.can_publish = can_publish
        self.publish_button.configure(state="normal" if can_publish and not self.busy else "disabled")
        if can_publish:
            self.access_var.set("Changes are saved on this PC. Publish sends them to every PC.")
        else:
            self.access_var.set("Changes are saved on this PC only. Publish needs a GitHub sign-in"
                                + (f" ({reason})" if reason else "") + ".")

    def start_publish_check(self):
        """Asks GitHub (through gh) whether this PC may change the repository; no Publish until it answers."""
        def work():
            self.events.put(("can_publish", *standards.can_publish()))
        threading.Thread(target=work, daemon=True).start()

    # --- files ----------------------------------------------------------------

    def load_files(self):
        try:
            self.modes = core.load_table(self.csv_path)
            self.settings = core.load_settings(self.settings_path)
        except core.ToolError as e:
            messagebox.showerror("Can't read the tables", str(e))
            self.modes, self.settings = [], []
        self._set_dirty(False)
        self.refresh_models()
        if hasattr(self, "dmx"):
            self.dmx.load_profiles()

    def save(self):
        try:
            core.save_table(self.csv_path, self.modes)
            core.save_settings(self.settings_path, self.settings)
        except core.ToolError as e:
            messagebox.showerror("Not saved", str(e))
            return False
        if self.dirty:
            self.forget_scan()
        self._set_dirty(False)
        self.write_log("Saved personalities.csv and settings.csv.")
        return True

    def discard(self):
        if self.dirty and not messagebox.askyesno("Discard changes", "Throw away unsaved changes?"):
            return
        self.load_files()

    def _set_dirty(self, dirty: bool):
        self.dirty = dirty
        self.dirty_var.set("Unsaved changes" if dirty else "")
        self.view_keys["settings"].configure(text="SETTINGS •" if dirty else "SETTINGS")

    # --- standards editor -----------------------------------------------------

    def models(self):
        names = {}
        for r in list(self.modes) + list(self.settings):
            names.setdefault(r.key, f"{r.manufacturer} {r.model}".strip())
        return sorted(names.items(), key=lambda kv: kv[1].lower())

    def refresh_models(self):
        keep = self.current_model
        self.model_tree.delete(*self.model_tree.get_children())
        for key, name in self.models():
            self.model_tree.insert("", "end", iid=model_key_text(key), values=(name, model_key_text(key)))
        if keep and self.model_tree.exists(model_key_text(keep)):
            self.select_model(keep)
        else:
            self.current_model = None
            self.show_model()

    def select_model(self, key):
        iid = model_key_text(key)
        if self.model_tree.exists(iid):
            self.model_tree.selection_set(iid)
            self.model_tree.see(iid)
            self.current_model = key
            self.show_model()

    def on_model_selected(self):
        sel = self.model_tree.selection()
        if not sel:
            return
        esta, model = (int(x, 16) for x in sel[0].split(":"))
        if (esta, model) != self.current_model:
            self.current_model = (esta, model)
            self.show_model()

    def model_modes(self):
        return sorted((r for r in self.modes if r.key == self.current_model), key=lambda r: r.personality)

    def model_settings(self):
        rows = [r for r in self.settings if r.key == self.current_model]
        return sorted(rows, key=lambda r: (not r.is_factory_reset, r.pid))

    @staticmethod
    def mode_text(r: core.ModeRow):
        fp = f" ({r.footprint} ch)" if r.footprint is not None else ""
        return f"{r.personality} - {r.description}{fp}" if r.description else f"Mode {r.personality}{fp}"

    def show_model(self):
        modes = self.model_modes()
        self.mode_combo["values"] = [self.mode_text(r) for r in modes]
        defaults = [r for r in modes if r.ship_default]
        self.mode_var.set(self.mode_text(defaults[0]) if len(defaults) == 1 else "")
        self.mode_combo.configure(state="readonly" if modes else "disabled")
        self.setting_tree.delete(*self.setting_tree.get_children())
        for i, r in enumerate(self.model_settings()):
            if r.is_factory_reset:
                values = ("Yes" if r.apply else "No", "Factory reset before applying settings", "", "",
                          "Sends RDM FACTORY_DEFAULTS when the fixture isn't at factory defaults")
            else:
                values = ("Yes" if r.apply else "No", r.display_name, r.label(r.factory_value),
                          r.label(r.standard_value), core.format_options(r.option_map) or f"{r.minimum}-{r.maximum}")
            tags = ("off",) if not r.apply else (("custom",) if (not r.is_factory_reset and
                                                                  r.standard_value != r.factory_value) else ())
            self.setting_tree.insert("", "end", iid=str(i), values=values, tags=tags)
        self.current_setting = None
        self._set_editor_enabled(False)

    def on_mode_chosen(self):
        text = self.mode_var.get()
        if not text:
            return
        number = int(text.split(" - ", 1)[0])
        for r in self.modes:
            if r.key == self.current_model:
                r.ship_default = r.personality == number
        self._set_dirty(True)

    def select_setting(self, index: int):
        self.setting_tree.selection_set(str(index))
        self.on_setting_selected()

    def on_setting_selected(self):
        sel = self.setting_tree.selection()
        if not sel:
            return
        row = self.model_settings()[int(sel[0])]
        self.current_setting = row
        self.edit_name.configure(text=row.display_name if not row.is_factory_reset else core.FACTORY_ROW_NAME)
        self.apply_var.set(row.apply)
        self._set_editor_enabled(True, value=not row.is_factory_reset)
        if row.is_factory_reset:
            self.value_var.set("")
            self.edit_hint.configure(text="")
            return
        options = row.option_map
        self.value_combo["values"] = [f"{k} - {v}" for k, v in sorted(options.items())]
        self.value_var.set(self.value_text(row, row.standard_value))
        hint = f"Allowed: {row.minimum}-{row.maximum}. Factory: {row.label(row.factory_value)}."
        if row.label_text or row.option_labels:
            hint += f"  Fixture calls it: {row.setting} [{row.options or 'no named values'}]."
        if row.notes:
            hint += f"  ({row.notes})"
        self.edit_hint.configure(text=hint)

    @staticmethod
    def value_text(row, value):
        if value is None:
            return ""
        name = row.option_map.get(value)
        return f"{value} - {name}" if name else str(value)

    def on_editor_changed(self):
        row = self.current_setting
        if row is None:
            return
        changed = row.apply != self.apply_var.get()
        row.apply = self.apply_var.get()
        if not row.is_factory_reset:
            text = self.value_var.get().strip()
            try:
                value = int(text.split(" - ", 1)[0].split()[0]) if text else None
            except ValueError:
                value = "bad"
            if value == "bad" or (value is not None and not (
                    row.minimum <= value <= row.maximum and value < 256 ** max(row.size, 1))):
                messagebox.showerror("Not a valid value",
                                     f"{row.display_name}: enter a number from {row.minimum} to {row.maximum}.")
                self.value_var.set(self.value_text(row, row.standard_value))
                return
            if value != row.standard_value:
                row.standard_value = value
                changed = True
        if changed:
            self._set_dirty(True)
            index = self.setting_tree.selection()
            self.show_model()
            if index:
                self.select_setting(int(index[0]))

    def use_factory_value(self):
        row = self.current_setting
        if row is None or row.is_factory_reset:
            return
        self.value_var.set(self.value_text(row, row.factory_value))
        self.on_editor_changed()

    def _set_editor_enabled(self, enabled: bool, value: bool = True):
        self.apply_check.configure(state="normal" if enabled else "disabled")
        self.value_combo.configure(state="normal" if enabled and value else "disabled")
        self.factory_button.configure(state="normal" if enabled and value else "disabled")
        self.rename_button.configure(state="normal" if enabled and value else "disabled")
        if not enabled:
            self.edit_name.configure(text="(select a setting)")
            self.value_var.set("")
            self.edit_hint.configure(text="")

    @staticmethod
    def rename_values(row: core.SettingRow):
        """Values to offer names for: the named ones, plus the whole range when it's short."""
        values = set(row.fixture_option_map) | set(core.parse_options(row.option_labels))
        if row.maximum - row.minimum <= 31:
            values |= set(range(row.minimum, row.maximum + 1))
        return sorted(values)

    def rename_setting(self, row: core.SettingRow, name: str, labels: dict):
        """Store your names. Empty or same-as-fixture entries fall back to the fixture's names."""
        def clean(text):
            return text.strip().replace(";", ",").replace("=", "-")
        name = clean(name)
        row.label_text = "" if name == row.setting else name
        fixture = row.fixture_option_map
        row.option_labels = core.format_options(
            {v: clean(t) for v, t in labels.items() if clean(t) and clean(t) != fixture.get(v)})
        self._set_dirty(True)
        index = self.setting_tree.selection()
        self.show_model()
        if index:
            self.select_setting(int(index[0]))

    def open_rename_dialog(self):
        row = self.current_setting
        if row is None or row.is_factory_reset:
            return
        win = tk.Toplevel(self.root)
        win.title("Rename setting")
        win.transient(self.root)
        win.resizable(False, False)
        frm = ttk.Frame(win, padding=14)
        frm.pack(fill="both")
        ttk.Label(frm, text=f"The fixture calls this setting:  {row.setting}").grid(
            row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(frm, text="Your name:").grid(row=1, column=0, sticky="w", pady=(8, 8))
        name_var = tk.StringVar(value=row.display_name)
        name_entry = ttk.Entry(frm, textvariable=name_var, width=34)
        name_entry.grid(row=1, column=1, columnspan=2, sticky="w", pady=(8, 8))
        values = self.rename_values(row)
        fixture, custom = row.fixture_option_map, core.parse_options(row.option_labels)
        value_vars = {}
        if values:
            for col, title in enumerate(["Value", "Fixture's name", "Your name"]):
                ttk.Label(frm, text=title, style="Head.TLabel").grid(row=2, column=col, sticky="w")
            for i, v in enumerate(values, 3):
                ttk.Label(frm, text=str(v)).grid(row=i, column=0, sticky="w", padx=(0, 12))
                ttk.Label(frm, text=fixture.get(v, "")).grid(row=i, column=1, sticky="w", padx=(0, 12))
                var = tk.StringVar(value=custom.get(v, ""))
                ttk.Entry(frm, textvariable=var, width=24).grid(row=i, column=2, sticky="w", pady=1)
                value_vars[v] = var
            last = 3 + len(values)
            ttk.Label(frm, text="Leave a box empty to keep the fixture's name.", style="Muted.TLabel").grid(
                row=last, column=0, columnspan=3, sticky="w", pady=(8, 0))
        else:
            last = 2
            ttk.Label(frm, text=f"No named values (it's a number from {row.minimum} to {row.maximum}).",
                      style="Muted.TLabel").grid(row=last, column=0, columnspan=3, sticky="w")
        buttons = ttk.Frame(frm)
        buttons.grid(row=last + 1, column=0, columnspan=3, sticky="e", pady=(12, 0))

        def ok():
            self.rename_setting(row, name_var.get(), {v: var.get() for v, var in value_vars.items()})
            win.destroy()

        ttk.Button(buttons, text="OK", command=ok).pack(side="left", padx=4)
        ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="left")
        win.bind("<Return>", lambda e: ok())
        win.bind("<Escape>", lambda e: win.destroy())
        name_entry.focus_set()
        win.grab_set()

    def relearn_model(self):
        if self.current_model is None or self.busy:
            return
        name = dict(self.models()).get(self.current_model, "")
        if not messagebox.askyesno(
                "Re-learn model",
                f"Re-learn {name} from a fixture on the truss (e.g. after a firmware update)?\n\n"
                f"One fixture of this model will be FACTORY RESET. Your names, standard values and "
                f"Apply choices are kept.", icon="warning"):
            return
        self.run("learn", "--relearn", model_key_text(self.current_model), "--yes")

    def remove_model(self):
        if self.current_model is None:
            return
        name = dict(self.models()).get(self.current_model, "")
        if not messagebox.askyesno("Remove model", f"Remove {name} from both tables? Run Learn again to add "
                                                   f"it back (that factory-resets one fixture)."):
            return
        self.modes = [r for r in self.modes if r.key != self.current_model]
        self.settings = [r for r in self.settings if r.key != self.current_model]
        self.current_model = None
        self._set_dirty(True)
        self.refresh_models()

    # --- running the tool -----------------------------------------------------

    def run(self, command: str, *extra):
        if self.busy:
            return
        if self.dirty:
            answer = messagebox.askyesnocancel("Unsaved changes", "Save your changes to the standards first?")
            if answer is None or (answer and not self.save()):
                return
        argv = [command, "--csv", self.csv_path, "--settings", self.settings_path, *extra, *self.extra_args]
        ip = self.bind_var.get().strip()
        if ip:
            argv += ["--bind", ip]
        args = core.build_parser().parse_args(argv)
        if self.known_bind == ip:  # same network card as last time: keep using the node it found
            args.known_nodes = list(self.known_nodes)
        preview = "--dry-run" in extra
        if command in ("reset", "learn") and not preview:
            self.dmx.stop_output()  # the fixtures may reboot: don't drive them meanwhile
            self.closing_risk = f"{'A reset' if command == 'reset' else 'Learning'} is still running. " \
                                "Closing now can leave fixtures half done."
        if command == "list" or (command == "reset" and not preview):
            self.show_view("fixtures")
        self.command, self.last_error = command, ""
        self.banner.pack_forget()
        self._set_busy(True, {"list": "Scanning...", "learn": "Learning new models..."}.get(
            command, "Checking..." if preview else "Resetting..."))
        self.write_log(f"\n=== {command} {' '.join(extra)}".rstrip())

        def work():
            try:
                code = core.run_command(args, GuiConsole(self))
            except Exception as e:  # keep the window alive; show what happened
                self.events.put(("log", f"ERROR: {e!r}"))
                code = 3
            self.events.put(("done", command, code))

        threading.Thread(target=work, daemon=True).start()

    def _set_busy(self, busy: bool, text: str = ""):
        self.busy = busy
        if not busy:
            self.closing_risk = ""
        for b in self.buttons:
            b.configure(state="disabled" if busy or (b is self.publish_button and not self.can_publish) else "normal")
        self.root.configure(cursor="watch" if busy else "")
        self.update_actions()
        if text:
            self.status_var.set(text)

    def poll(self):
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            kind = event[0]
            if kind == "log":
                self.write_log(event[1])
            elif kind == "confirm":
                _, question, done, box = event
                box["ok"] = self.confirm(question)
                done.set()
            elif kind == "fixtures":
                self.show_fixtures(event[1])
            elif kind == "found":
                self.dmx.fixtures_found(event[1])
            elif kind == "nodes":
                self.known_nodes, self.known_bind = event[1], self.bind_var.get().strip()
                self.update_summary()
            elif kind == "can_publish":
                self.set_can_publish(*event[1:])
            elif kind == "published":
                self.published(*event[1:])
            elif kind == "update":
                self.update_checked(*event[1:])
            elif kind == "updated":
                self.update_installed(*event[1:])
            elif kind == "done":
                _, command, code = event
                self.last_exit_code = code
                last = self.status_var.get()
                done = last if last.startswith(("Summary:", "Cancelled")) else \
                    "Scan finished." if command == "list" else "Done."
                self._set_busy(False, {0: done, 1: "Done, but some fixtures FAILED."}.get(
                    code, "Stopped. The log has the details."))
                if code not in (0, 1):
                    self.show_error()
                if command == "learn" and code == 0:
                    self.load_files()
                    self.forget_scan()
        self.dmx.refresh()
        self.root.after(100, self.poll)

    def confirm(self, question):
        """A question from the running command. For Reset: what will be overwritten, on which fixtures."""
        if self.command != "reset":
            return messagebox.askyesno("Please confirm", question, icon="warning", default="no")
        models = Counter(a.fx.name for a in self.assessments or [] if a.kind == "change")
        lines = [f"    {n} x {name}" for name, n in models.most_common(8)]
        if len(models) > 8:
            lines.append(f"    and {len(models) - 8} more models")
        return messagebox.askyesno(
            "Reset to standard",
            f"Reset {sum(models.values())} fixture(s) to standard?\n\n" + "\n".join(lines) +
            "\n\nThis overwrites their mode, address and settings. Some will be factory-reset and may reboot.",
            icon="warning", default="no")

    def show_error(self):
        # the tool's advice is for the command line; here the Network settings key does that
        text = self.last_error.split(", and try --bind")[0].replace(", that this", ", and that this") or "The command stopped. The log has the details."
        if self.assessments:
            text = text.rstrip(".") + ".\nThe list below is from the last scan that worked."
        self.banner_var.set(text)
        self.banner.pack(fill="x", padx=12, pady=(0, 8), before=self.table_frame)

    # --- the fixture sheet --------------------------------------------------------

    def show_fixtures(self, assessments):
        self.assessments = sorted(assessments, key=lambda a: KINDS[a.kind][1])
        self.standards_changed = False
        self.filter = None
        self.refresh_fixtures()

    def forget_scan(self):
        """The standards changed, so what the last scan said no longer holds."""
        if self.assessments is not None:
            self.assessments, self.filter, self.standards_changed = None, None, True
            self.refresh_fixtures()

    def set_filter(self, kind):
        if self.assessments:
            self.filter = None if kind == self.filter else kind
            self.refresh_fixtures()

    def refresh_fixtures(self):
        found = self.assessments
        for kind, key in self.count_keys.items():
            count = None if found is None else sum(1 for a in found if kind in (None, a.kind))
            key.show(count, bool(found) and kind == self.filter)
        self.fixture_tree.delete(*self.fixture_tree.get_children())
        self.rows = {}
        for i, a in enumerate(found or []):
            if self.filter not in (None, a.kind):
                continue
            fx = a.fx
            self.rows[str(i)] = a
            self.fixture_tree.insert("", "end", iid=str(i), tags=(a.kind,), values=(
                KINDS[a.kind][0], fx.name if fx.info else "?", a.mode_text,
                fx.info.start_address if fx.info else "", short_detail(a), fx.location, core.format_uid(fx.uid)))
        if self.rows:
            self.empty.place_forget()
        else:
            if found:
                title, text = "None", "Press the count again to see every fixture."
            elif found is not None:
                title, text = "No fixtures answered", "Check power, the data cable, and that RDM is on at the node."
            elif self.standards_changed:
                title, text = "The standards changed", "Scan again to check the fixtures against them."
            else:
                title, text = "No scan yet", "Connect the fixtures, close ONYX, then scan."
            self.empty_title.configure(text=title)
            self.empty_text.configure(text=text)
            self.empty.place(relx=0.5, rely=0.45, anchor="center")
        self.update_summary()
        self.update_actions()

    def update_summary(self):
        def count(n, word):
            return f"{n} {word}{'' if n == 1 else 's'}"
        self.summary_var.set("" if self.assessments is None else
                             f"{count(len(self.known_nodes), 'node')}, {count(len(self.assessments), 'fixture')}")

    def update_actions(self):
        """One white key, the next thing to do: Scan, until a scan finds fixtures to reset."""
        if not hasattr(self, "open_dmx_button"):
            return  # still building the window
        found = self.assessments or []
        n = sum(1 for a in found if a.kind == "change")
        if self.busy and self.command == "reset":
            text = "RESETTING..."
        elif n:
            text = f"RESET {n} TO STANDARD"
        else:
            text = "ALL AT STANDARD" if found and all(a.kind == "ok" for a in found) else "RESET TO STANDARD"
        self.reset_button.configure(text=text, style="Primary.TButton" if n else "Big.TButton",
                                    state="normal" if n and not self.busy else "disabled")
        self.scan_button.configure(text="SCANNING..." if self.busy and self.command == "list" else "SCAN",
                                   style="Big.TButton" if n else "Primary.TButton",
                                   state="disabled" if self.busy else "normal")
        self.open_dmx_button.configure(state="normal" if self.selected_fixture() else "disabled")

    def selected_fixture(self):
        sel = self.fixture_tree.selection()
        a = self.rows.get(sel[0]) if sel else None
        return a if a is not None and a.fx.info else None

    def on_fixture_selected(self, _event=None):
        sel = self.fixture_tree.selection()
        a = self.rows.get(sel[0]) if sel else None
        if a is not None and not self.busy:  # the whole text, where the column cuts it off
            name = a.fx.name if a.fx.info else core.format_uid(a.fx.uid)
            self.status_var.set(f"{name}: {detail_text(a) or 'at standard'}")
        self.update_actions()

    def open_in_dmx(self):
        a = self.selected_fixture()
        if a is not None:
            self.dmx.open_fixture(a.fx)
            self.show_view("dmx")

    def write_log(self, text: str):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if lines:
            self.status_var.set(lines[-1][:160])
            if lines[-1].startswith("ERROR:"):
                self.last_error = lines[-1][6:].strip()

    # --- updates --------------------------------------------------------------

    def start_update_check(self, quiet: bool = True):
        """Asks GitHub for a newer release and newer standards on a worker thread.
        quiet: say nothing unless there is something new."""
        if quiet and not version.REPO:
            return
        self._set_update("Checking...", "disabled")

        def work():
            release = data = None
            errors = []
            try:
                release = updater.check()
            except updater.UpdateError as e:
                errors.append(str(e))
            if not updater.is_git_clone():  # a clone gets the standards with git pull, along with the app
                try:
                    data = standards.check() or None
                except updater.UpdateError as e:
                    errors.append(str(e))
            self.events.put(("update", release, data, "; ".join(dict.fromkeys(errors)) or None, quiet))

        threading.Thread(target=work, daemon=True).start()

    def _set_update(self, text, state="normal", command=None):
        """The key on the Updates page. The top bar shows the same key only when there is something to get."""
        for key in (self.update_button, self.update_key):
            key.configure(text=text, state=state, command=command or self.on_update_button)
        if text in ("Check for updates", "Checking..."):
            self.update_key.pack_forget()
        elif not self.update_key.winfo_manager():
            self.update_key.pack(side="right", padx=8, pady=6)

    def _update_text(self):
        rel, data = self.update_release, self.update_data
        if rel and data:
            return f"Update to v{rel.version} + standards"
        return f"Update to v{rel.version}" if rel else ("Update standards" if data else "Check for updates")

    def update_checked(self, release, data, error, quiet):
        self.update_release, self.update_data = release, data
        self._set_update(self._update_text())
        if release:
            self.write_log(f"Version {release.version} is available (this is {version.VERSION}).")
        if data:
            self.write_log(f"Newer standards on GitHub: {data.describe()}.")
        if error:
            self.write_log(f"Update check: {error}")
            if not quiet and not (release or data):
                messagebox.showwarning("Check for updates", error)
        elif not quiet and not (release or data):
            messagebox.showinfo("Check for updates", f"You have the latest version ({version.VERSION}) "
                                                     "and the latest standards and fixture library.")

    def on_update_button(self):
        if not (self.update_release or self.update_data):
            self.start_update_check(quiet=False)
            return
        if self.busy or self.updating:
            return
        rel, data = self.update_release, self.update_data
        if self.dirty:  # the update reads and replaces the saved files
            answer = messagebox.askyesnocancel("Unsaved changes", "Save your changes to the standards first?")
            if answer is None or (answer and not self.save()):
                return
        parts = []
        if rel:
            notes = rel.notes if len(rel.notes) < 1500 else rel.notes[:1500] + "..."
            parts.append(f"Install version {rel.version}? You have {version.VERSION}.\n\n{notes}\n\n"
                         "_config.bat is kept. The app restarts afterwards.")
        if data:
            parts.append(f"Get the standards and fixture library from GitHub: {data.describe()}. "
                         "What you changed or learned on this PC is kept.")
        if not messagebox.askyesno(self._update_text(), "\n\n".join(parts)):
            return
        self.updating = True
        self.command, self.closing_risk = "update", "The update isn't finished yet."
        self._set_update("Updating...", "disabled")
        self._set_busy(True, "Updating...")

        def work():
            done, errors = [], []
            if data:
                try:
                    done.append(standards.install(data))
                except (updater.UpdateError, OSError) as e:
                    errors.append(f"Standards: {e}")
            app_updated = False
            if rel:
                try:
                    done.append(updater.install(rel))
                    app_updated = True
                except (updater.UpdateError, OSError) as e:
                    errors.append(str(e))
            self.events.put(("updated", " ".join(done), "\n".join(errors) or None, bool(data), app_updated))

        threading.Thread(target=work, daemon=True).start()

    def update_installed(self, summary, error, data_tried, app_updated):
        self.updating = False
        self._set_busy(False, "Ready")
        if summary:
            self.write_log(summary)
        if data_tried:
            self.update_data = None
            self.load_files()
            self.forget_scan()
        if app_updated:
            self.status_var.set("Updated - restart to use the new version.")
            self._set_update("Restart to finish update", command=self.restart)
        else:
            self._set_update(self._update_text())
        if error:
            self.write_log(f"Update failed: {error}")
            messagebox.showerror("Update failed", error)
        if app_updated and messagebox.askyesno("Updated", f"{summary}\n\nRestart the app now?"):
            self.restart()
        elif summary and not app_updated and not error:
            messagebox.showinfo("Updated", summary)

    # --- publishing the standards -------------------------------------------------

    def publish(self):
        if not self.can_publish or self.busy:
            return
        if self.dirty:
            if not messagebox.askyesno("Unsaved changes", "Save your changes and publish them?") or not self.save():
                return
        win = tk.Toplevel(self.root)
        win.title("Publish to GitHub")
        win.transient(self.root)
        frm = ttk.Frame(win, padding=14)
        frm.pack(fill="both")
        ttk.Label(frm, text="Sends personalities.csv, settings.csv and the fixture library to GitHub.\n"
                            "Every PC gets them at its next update. What changed?").pack(anchor="w")
        var = tk.StringVar()
        entry = ttk.Entry(frm, textvariable=var, width=60)
        entry.pack(fill="x", pady=8)
        entry.focus_set()

        def ok():
            message = var.get().strip() or "Update standards"
            win.destroy()
            self.command, self.closing_risk = "publish", "Your changes are still being published."
            self._set_busy(True, "Publishing...")

            def work():
                before, summary, error = None, None, None
                try:
                    before = standards.read_local()
                    summary = standards.publish(message)
                except (updater.UpdateError, OSError) as e:
                    error = str(e)
                try:
                    merged = before is not None and standards.read_local() != before
                except OSError:
                    merged = True
                self.events.put(("published", summary, error, merged))

            threading.Thread(target=work, daemon=True).start()

        buttons = ttk.Frame(frm)
        buttons.pack(anchor="e")
        ttk.Button(buttons, text="Publish", command=ok).pack(side="left", padx=4)
        ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="left")
        win.bind("<Return>", lambda e: ok())
        win.bind("<Escape>", lambda e: win.destroy())
        win.grab_set()
        return win, var, ok

    def published(self, summary, error, merged=False):
        if merged:  # publishing merges what other PCs published
            if self.dirty:
                self.write_log("What was edited while publishing isn't kept: other PCs' changes were loaded.")
            self.load_files()
            self.forget_scan()
        self._set_busy(False, "Published." if summary else "Publish failed - see log.")
        if error:
            self.write_log(f"Publish failed: {error}")
            messagebox.showerror("Publish failed", error)
        else:
            self.write_log(summary)
            messagebox.showinfo("Publish to GitHub", summary)

    def restart(self):
        if not self.on_close():
            return
        exe = sys.executable
        if os.name == "nt" and os.path.basename(exe).lower() == "python.exe":
            quiet_exe = os.path.join(os.path.dirname(exe), "pythonw.exe")
            exe = quiet_exe if os.path.exists(quiet_exe) else exe
        import subprocess
        subprocess.Popen([exe, os.path.abspath(__file__), *sys.argv[1:]], cwd=os.path.dirname(os.path.abspath(__file__)))

    def on_close(self):
        if self.closing_risk and not messagebox.askyesno(
                "Close the app?", f"{self.closing_risk}\n\nClose anyway?", icon="warning", default="no"):
            return False
        if self.dirty:
            answer = messagebox.askyesnocancel("Unsaved changes", "Save your changes before closing?")
            if answer is None or (answer and not self.save()):
                return False
        self._save_prefs()
        self.dmx.close()
        self.root.destroy()
        return True


def main():
    if sys.platform == "win32":
        try:  # sharp text on high-DPI screens
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
        try:  # its own taskbar button with the PT icon, not Python's
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except (AttributeError, OSError):
            pass
    standards.prepare()
    root = tk.Tk()
    app = App(root, core.default_path("personalities.csv"), core.default_path("settings.csv"), sys.argv[1:],
              prefs_path=core.default_path(PREFS_FILE))
    app.start_publish_check()
    root.after(1500, app.start_update_check)
    if sys.platform == "win32":
        root.state("zoomed")  # the faders use all the room they get
    root.mainloop()


if __name__ == "__main__":
    main()
