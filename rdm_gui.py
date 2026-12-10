#!/usr/bin/env python3
"""Desktop window for rdm_reset.py: scan, learn and reset fixtures, and edit the standard per model.

Fixtures tab   what's on the truss and whether each fixture is at the standard
Standards tab  per model: ship-default mode, and for each setting whether to enforce it and its value

The standards and the fixture library come from GitHub (standards.py): read-only unless this PC may change the
repository, where they can be edited and published.
"""

from __future__ import annotations

import os
import queue
import sys
import threading
import tkinter as tk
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


KIND_TAGS = {"ok": "ok", "change": "change", "failed": "failed", "skip": "skip"}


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
                 editor=False):
        self.root = root
        self.csv_path = csv_path
        self.settings_path = settings_path
        self.library_path = library_path or core.default_path("library")
        self.editor = editor  # may change the standards and library (see standards.can_edit)
        self.editor_reason = ""
        self.extra_args = list(extra_args)  # tests point the tool at a simulator
        self.events = queue.Queue()
        self.busy = False
        self.dirty = False
        self.last_exit_code = None
        self.modes: list[core.ModeRow] = []
        self.settings: list[core.SettingRow] = []
        self.current_model = None
        self.current_setting: core.SettingRow | None = None
        self.fixture_keys = {}
        self.known_nodes = []      # node(s) the last scan used; the next scan asks them first
        self.known_bind = None
        self.update_release = None  # a newer release, once the check finds one
        self.update_data = None     # newer standards / library on GitHub
        self.updating = False

        theme.apply(root)
        set_icon(root)
        root.title(f"Fixture RDM reset and DMX test  v{version.VERSION}")
        root.geometry("1320x860")
        root.minsize(1000, 640)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._build()
        self.load_files()
        root.after(100, self.poll)

    # --- layout ---------------------------------------------------------------

    def _build(self):
        top = ttk.Frame(self.root, padding=(10, 8))
        top.pack(fill="x")
        ttk.Label(top, text="This PC's IP:").pack(side="left")
        self.bind_var = tk.StringVar()
        ttk.Entry(top, textvariable=self.bind_var, width=16).pack(side="left", padx=(4, 16))
        self.buttons = []
        self.edit_buttons = []  # only where the standards may be edited
        for text, cmd in [("Scan", lambda: self.run("list")),
                          ("Learn new models", lambda: self.run("learn")),
                          ("Preview reset", lambda: self.run("reset", "--dry-run")),
                          ("Reset to standard", lambda: self.run("reset"))]:
            b = ttk.Button(top, text=text, command=cmd)
            b.pack(side="left", padx=3)
            self.buttons.append(b)
        self.edit_buttons.append(self.buttons[1])
        self.update_button = ttk.Button(top, text="Check for updates", command=self.on_update_button)
        self.update_button.pack(side="right")
        ttk.Label(top, text=f"v{version.VERSION}", style="Muted.TLabel").pack(side="right", padx=8)
        self.status_var = tk.StringVar()
        ttk.Label(top, textvariable=self.status_var, style="Muted.TLabel").pack(side="left", padx=12)

        panes = ttk.PanedWindow(self.root, orient="vertical")
        panes.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.notebook = ttk.Notebook(panes)
        panes.add(self.notebook, weight=3)
        self._build_fixtures_tab()
        self._build_standards_tab()
        self.dmx = dmx_tab.DmxTab(self, self.notebook, self.library_path, editable=self.editor)

        log_frame = ttk.Frame(panes)
        panes.add(log_frame, weight=1)
        self.log = tk.Text(log_frame, height=6, wrap="none", font=("Consolas", 9), state="disabled")
        theme.text_widget(self.log)
        sb = ttk.Scrollbar(log_frame, command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log.pack(fill="both", expand=True)

    def _tree(self, parent, columns, widths, **kw):
        frame = ttk.Frame(parent)
        tree = ttk.Treeview(frame, columns=[c for c, _ in columns], show="headings", **kw)
        for (cid, title), w in zip(columns, widths):
            tree.heading(cid, text=title, anchor="w")
            tree.column(cid, width=w, anchor="w", stretch=w > 150)
        sb = ttk.Scrollbar(frame, command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        tree.pack(fill="both", expand=True)
        return frame, tree

    def _build_fixtures_tab(self):
        tab = ttk.Frame(self.notebook, padding=6)
        self.notebook.add(tab, text="Fixtures")
        frame, self.fixture_tree = self._tree(
            tab, [("where", "Where"), ("uid", "UID"), ("fixture", "Fixture"), ("mode", "Mode"),
                  ("addr", "Addr"), ("status", "Status")], [190, 110, 230, 120, 50, 420])
        frame.pack(fill="both", expand=True)
        for tag, colour in [("ok", theme.OK), ("change", theme.WARN), ("failed", theme.BAD), ("skip", theme.MUTED)]:
            self.fixture_tree.tag_configure(tag, foreground=colour)
        self.fixture_tree.bind("<Double-1>", self.on_fixture_double_click)

    def _build_standards_tab(self):
        tab = ttk.Frame(self.notebook, padding=6)
        self.notebook.add(tab, text="Standards")

        left = ttk.Frame(tab)
        left.pack(side="left", fill="y")
        ttk.Label(left, text="Fixture models").pack(anchor="w")
        frame, self.model_tree = self._tree(left, [("model", "Model"), ("id", "RDM ID")], [230, 90],
                                            selectmode="browse")
        frame.pack(fill="y", expand=True)
        self.model_tree.bind("<<TreeviewSelect>>", lambda e: self.on_model_selected())

        right = ttk.Frame(tab, padding=(12, 0, 0, 0))
        right.pack(side="left", fill="both", expand=True)
        self.access_var = tk.StringVar()
        ttk.Label(right, textvariable=self.access_var, style="Muted.TLabel").pack(anchor="w", pady=(0, 6))
        row = ttk.Frame(right)
        row.pack(fill="x")
        ttk.Label(row, text="Ship-default DMX mode:").pack(side="left")
        self.mode_var = tk.StringVar()
        self.mode_combo = ttk.Combobox(row, textvariable=self.mode_var, state="readonly", width=40)
        self.mode_combo.pack(side="left", padx=6)
        self.mode_combo.bind("<<ComboboxSelected>>", lambda e: self.on_mode_chosen())

        frame, self.setting_tree = self._tree(
            right, [("apply", "Apply"), ("setting", "Setting"), ("factory", "Factory"),
                    ("standard", "Standard"), ("options", "Options")], [55, 230, 120, 120, 330],
            selectmode="browse")
        frame.pack(fill="both", expand=True, pady=(8, 4))
        self.setting_tree.tag_configure("custom", foreground=theme.INFO)
        self.setting_tree.tag_configure("off", foreground=theme.MUTED)
        self.setting_tree.bind("<<TreeviewSelect>>", lambda e: self.on_setting_selected())

        editor = ttk.LabelFrame(right, text="Selected setting", padding=8)
        editor.pack(fill="x")
        self.edit_name = ttk.Label(editor, text="(select a setting)", width=40)
        self.edit_name.grid(row=0, column=0, sticky="w")
        self.apply_var = tk.BooleanVar()
        self.apply_check = ttk.Checkbutton(editor, text="Apply on reset", variable=self.apply_var,
                                           command=self.on_editor_changed)
        self.apply_check.grid(row=0, column=1, padx=10)
        ttk.Label(editor, text="Standard value:").grid(row=0, column=2)
        self.value_var = tk.StringVar()
        self.value_combo = ttk.Combobox(editor, textvariable=self.value_var, width=28)
        self.value_combo.grid(row=0, column=3, padx=6)
        self.value_combo.bind("<<ComboboxSelected>>", lambda e: self.on_editor_changed())
        self.value_combo.bind("<Return>", lambda e: self.on_editor_changed())
        self.value_combo.bind("<FocusOut>", lambda e: self.on_editor_changed())
        self.factory_button = ttk.Button(editor, text="Use factory value", command=self.use_factory_value)
        self.factory_button.grid(row=0, column=4)
        self.rename_button = ttk.Button(editor, text="Rename...", command=self.open_rename_dialog)
        self.rename_button.grid(row=0, column=5, padx=(6, 0))
        self.edit_hint = ttk.Label(editor, text="", style="Muted.TLabel")
        self.edit_hint.grid(row=1, column=0, columnspan=5, sticky="w", pady=(4, 0))

        bottom = ttk.Frame(right)
        bottom.pack(fill="x", pady=(8, 0))
        self.save_button = ttk.Button(bottom, text="Save changes", command=self.save)
        self.save_button.pack(side="left")
        self.discard_button = ttk.Button(bottom, text="Discard changes", command=self.discard)
        self.discard_button.pack(side="left", padx=6)
        self.publish_button = ttk.Button(bottom, text="Publish to GitHub...", command=self.publish)
        self.publish_button.pack(side="left", padx=(12, 0))
        self.remove_button = ttk.Button(bottom, text="Remove model...", command=self.remove_model)
        self.remove_button.pack(side="right")
        self.relearn_button = ttk.Button(bottom, text="Re-learn model...", command=self.relearn_model)
        self.relearn_button.pack(side="right", padx=6)
        self.buttons += [self.relearn_button, self.publish_button]
        self.edit_buttons += [self.save_button, self.discard_button, self.publish_button, self.remove_button,
                              self.relearn_button]
        self.dirty_var = tk.StringVar()
        ttk.Label(bottom, textvariable=self.dirty_var, foreground=theme.WARN).pack(side="left", padx=10)
        self.set_editor(self.editor)

    # --- who may edit ---------------------------------------------------------

    def set_editor(self, editor: bool, reason: str = ""):
        self.editor, self.editor_reason = editor, reason
        for b in self.edit_buttons:
            b.configure(state="normal" if editor and not self.busy else "disabled")
        self.mode_combo.configure(state="readonly" if editor and self.model_modes() else "disabled")
        if editor:
            self.access_var.set("You can edit the standards and fixture library (" + (reason or "editor") +
                                "). Save, then Publish to send them to every PC.")
        else:
            self.access_var.set("Read-only: the standards and fixture library come from GitHub"
                                + (f" ({reason})" if reason else "") + ". Update gets the latest.")
        if hasattr(self, "dmx") and self.dmx.editable != editor:
            self.dmx.set_editable(editor)
        self._set_editor_enabled(False)

    def start_editor_check(self):
        """Asks GitHub (through gh) whether this PC may change the repository; locked until it answers."""
        def work():
            self.events.put(("editor", *standards.can_edit()))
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
        if not self.editor:
            return False
        try:
            core.save_table(self.csv_path, self.modes)
            core.save_settings(self.settings_path, self.settings)
        except core.ToolError as e:
            messagebox.showerror("Not saved", str(e))
            return False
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
        return f"{r.personality} - {r.description or '?'}{fp}"

    def show_model(self):
        modes = self.model_modes()
        self.mode_combo["values"] = [self.mode_text(r) for r in modes]
        defaults = [r for r in modes if r.ship_default]
        self.mode_var.set(self.mode_text(defaults[0]) if len(defaults) == 1 else "")
        self.mode_combo.configure(state="readonly" if modes and self.editor else "disabled")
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
        if not self.editor:
            return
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
        if row is None or not self.editor:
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
        enabled = enabled and self.editor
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
        if row is None or row.is_factory_reset or not self.editor:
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
                ttk.Label(frm, text=title, font=("Segoe UI", 9, "bold")).grid(row=2, column=col, sticky="w")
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
        if self.current_model is None or self.busy or not self.editor:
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
        if self.current_model is None or not self.editor:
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
        if self.busy or (command == "learn" and not self.editor):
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
        self._set_busy(True, f"Running {command}...")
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
        for b in self.buttons:
            b.configure(state="disabled" if busy or (b in self.edit_buttons and not self.editor) else "normal")
        self.root.configure(cursor="watch" if busy else "")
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
                box["ok"] = messagebox.askyesno("Please confirm", question, icon="warning")
                done.set()
            elif kind == "fixtures":
                self.show_fixtures(event[1])
            elif kind == "found":
                self.dmx.fixtures_found(event[1])
            elif kind == "nodes":
                self.known_nodes, self.known_bind = event[1], self.bind_var.get().strip()
            elif kind == "editor":
                self.set_editor(*event[1:])
            elif kind == "published":
                self.published(*event[1:])
            elif kind == "update":
                self.update_checked(*event[1:])
            elif kind == "updated":
                self.update_installed(*event[1:])
            elif kind == "done":
                _, command, code = event
                self.last_exit_code = code
                text = {0: "Done.", 1: "Done - some fixtures FAILED (see log).", 2: "Stopped - see log."}
                self._set_busy(False, text.get(code, "Error - see log."))
                if command == "learn" and code == 0:
                    self.load_files()
        self.dmx.refresh()
        self.root.after(100, self.poll)

    def show_fixtures(self, assessments):
        self.fixture_tree.delete(*self.fixture_tree.get_children())
        self.fixture_keys = {}
        for i, a in enumerate(assessments):
            fx = a.fx
            iid = str(i)
            self.fixture_tree.insert("", "end", iid=iid, tags=(KIND_TAGS.get(a.kind, ""),), values=(
                fx.location, core.format_uid(fx.uid), fx.name if fx.info else "?", a.mode_text,
                fx.info.start_address if fx.info else "", a.status))
            if fx.info:
                self.fixture_keys[iid] = fx.key
        self.notebook.select(0)

    def on_fixture_double_click(self, _event):
        sel = self.fixture_tree.selection()
        key = self.fixture_keys.get(sel[0]) if sel else None
        if key is None:
            return
        self.notebook.select(1)
        if self.model_tree.exists(model_key_text(key)):
            self.select_model(key)
        else:
            messagebox.showinfo("Not learned yet", "This model isn't in the tables yet. Use 'Learn new models'.")

    def write_log(self, text: str):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    # --- updates --------------------------------------------------------------

    def start_update_check(self, quiet: bool = True):
        """Asks GitHub for a newer release and newer standards on a worker thread.
        quiet: say nothing unless there is something new."""
        if quiet and not version.REPO:
            return
        self.update_button.configure(state="disabled")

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

    def _update_text(self):
        rel, data = self.update_release, self.update_data
        if rel and data:
            return f"Update to v{rel.version} + standards"
        return f"Update to v{rel.version}" if rel else ("Update standards" if data else "Check for updates")

    def update_checked(self, release, data, error, quiet):
        self.update_button.configure(state="normal")
        self.update_release, self.update_data = release, data
        if release or data:
            self.update_button.configure(text=self._update_text(), style="Accent.TButton")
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
        parts = []
        if rel:
            notes = rel.notes if len(rel.notes) < 1500 else rel.notes[:1500] + "..."
            parts.append(f"Install version {rel.version}? You have {version.VERSION}.\n\n{notes}\n\n"
                         "_config.bat is kept. The app restarts afterwards.")
        if data:
            parts.append(f"Get the standards and fixture library from GitHub: {data.describe()}. "
                         "The files they replace are kept in the backup folder.")
        if not messagebox.askyesno(self._update_text(), "\n\n".join(parts)):
            return
        self.updating = True
        self.update_button.configure(state="disabled", text="Updating...")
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
                except updater.UpdateError as e:
                    errors.append(str(e))
            self.events.put(("updated", " ".join(done), "\n".join(errors) or None, bool(data), app_updated))

        threading.Thread(target=work, daemon=True).start()

    def update_installed(self, summary, error, data_tried, app_updated):
        self.updating = False
        self._set_busy(False, "")
        if summary:
            self.write_log(summary)
        if data_tried:
            self.update_data = None
            self.load_files()
        if app_updated:
            self.status_var.set("Updated - restart to use the new version.")
            self.update_button.configure(text="Restart to finish update", state="normal", command=self.restart)
        else:
            self.update_button.configure(state="normal", text=self._update_text(),
                                         style="Accent.TButton" if self.update_release else "TButton")
        if error:
            self.write_log(f"Update failed: {error}")
            messagebox.showerror("Update failed", error)
        if app_updated and messagebox.askyesno("Updated", f"{summary}\n\nRestart the app now?"):
            self.restart()
        elif summary and not app_updated and not error:
            messagebox.showinfo("Updated", summary)

    # --- publishing the standards -------------------------------------------------

    def publish(self):
        if not self.editor or self.busy:
            return
        if self.dirty:
            answer = messagebox.askyesnocancel("Unsaved changes", "Save your changes before publishing?")
            if answer is None or (answer and not self.save()):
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
            self._set_busy(True, "Publishing...")

            def work():
                try:
                    self.events.put(("published", standards.publish(message), None))
                except updater.UpdateError as e:
                    self.events.put(("published", None, str(e)))

            threading.Thread(target=work, daemon=True).start()

        buttons = ttk.Frame(frm)
        buttons.pack(anchor="e")
        ttk.Button(buttons, text="Publish", command=ok).pack(side="left", padx=4)
        ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="left")
        win.bind("<Return>", lambda e: ok())
        win.bind("<Escape>", lambda e: win.destroy())
        win.grab_set()
        return win, var, ok

    def published(self, summary, error):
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
        if self.dirty:
            answer = messagebox.askyesnocancel("Unsaved changes", "Save your changes before closing?")
            if answer is None or (answer and not self.save()):
                return False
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
    root = tk.Tk()
    app = App(root, core.default_path("personalities.csv"), core.default_path("settings.csv"), sys.argv[1:])
    if updater.is_git_clone():
        app.start_editor_check()
    else:
        standards.protect()  # a downloaded copy: the standards and library are read-only here
        app.set_editor(False, "installed from a download")
    root.after(1500, app.start_update_check)
    if sys.platform == "win32":
        root.state("zoomed")  # the faders use all the room they get
    root.mainloop()


if __name__ == "__main__":
    main()
