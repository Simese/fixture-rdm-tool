"""DMX tab of the desktop window: a vertical fader per channel of the fixture on the truss, each showing what its
values do, plus the test macros from the ONYX show.

Fixtures come from two folders:
- library/ (ships with the app, read-only): the truss fixtures in their default modes;
- profiles/ (yours): fixtures added from Open Fixture Library files, and your copies of library fixtures. Editing a
  library fixture (channel names, ranges, macro source) saves your copy there; 'Revert to library' deletes it.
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

HERE = os.path.dirname(os.path.abspath(__file__))
NO_SOURCE = "(none)"
OFL_RAW = "https://raw.githubusercontent.com/OpenLightingProject/open-fixture-library/master/fixtures/{}.json"

BAND_COLOURS = ["#2c3a4f", "#463b28", "#2e4430", "#4a3242", "#3a3352", "#45432a"]
ACTION_COLOURS = {"open": "#2f6b3a", "closed": "#3a3a3a", "strobe": "#7a6a1c", "slot": None, "spin": "#2b4a75",
                  "lamp_on": "#7a5020", "lamp_off": "#7a5020", "reset": "#7a2c2c"}

def _mix(c1, c2, f):
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * f):02x}" for x, y in zip(a, b))


def _fit(text, chars):
    return text if len(text) <= chars else text[:max(chars - 1, 1)] + "…"


# One strip per channel (or per group of cells). Sizes are for a 96-dpi screen and scaled to the real screen, so
# the drawing grows with the text when Windows display scaling is above 100%. The fader is 45% larger than before
# (58 px wide); its height fills the space the window gives it.
BASE = {"strip_w": 136, "fader_x": 8, "fader_w": 58, "head_h": 52, "label_gap": 10, "min_band": 15,
        "fader_h": 392, "min_fader_h": 200, "below_h": 74}


class Geometry:
    def __init__(self, scale: float, fader_h=None):
        self.scale = scale
        for k, v in BASE.items():
            setattr(self, k, round(v * scale))
        if fader_h:
            self.fader_h = max(self.min_fader_h, int(fader_h))
        self.canvas_h = self.head_h + self.fader_h + round(6 * scale)
        self.label_x = self.fader_x + self.fader_w + self.label_gap


def band_layout(ranges, top, height, min_band):
    """Ranges (gaps filled) -> [(start, end, y_top, y_bottom, range or None)], each band at least min_band tall,
    so short ranges such as the special-function settings are big enough to hit. Value 255 is at the top."""
    bands, value = [], 0
    for r in sorted(ranges, key=lambda r: r.start):
        if r.start > value:
            bands.append((value, r.start - 1, None))
        bands.append((max(r.start, value), r.end, r))
        value = r.end + 1
    if value <= 255:
        bands.append((value, 255, None))
    spans = [e - s + 1 for s, e, _ in bands]
    least = min(min_band, height / len(bands))
    fixed = set()
    while True:  # bands that would be too thin get the minimum; the rest share what's left by value span
        free = height - least * len(fixed)
        total = sum(sp for i, sp in enumerate(spans) if i not in fixed) or 1
        thin = {i for i, sp in enumerate(spans) if i not in fixed and free * sp / total < least}
        if not thin:
            break
        fixed |= thin
    heights = [least if i in fixed else free * sp / total for i, sp in enumerate(spans)]
    out, bottom = [], top + height
    for (s, e, r), h in zip(bands, heights):
        out.append((s, e, bottom - h, bottom, r))
        bottom -= h
    return out


def group_label(name: str):
    return re.sub(r"\s*(?:\(?cell\s*)?\d+\)?$", "", name, flags=re.I).strip() or name


class FaderStrip:
    """One channel - or the same channel of every cell, moved together - with a vertical fader drawn over its value
    ranges, the value, and what that value does."""

    def __init__(self, tab: "DmxTab", parent, channels: list, geo: Geometry):
        self.tab, self.channels, self.g = tab, channels, geo
        self.ch = ch = channels[0]
        g = geo
        self.top = g.head_h
        self.bands = band_layout(ch.ranges, self.top + 2, g.fader_h - 4, g.min_band) if ch.ranges else None
        self.frame = ttk.Frame(parent, padding=(2, 0))
        self.canvas = tk.Canvas(self.frame, width=g.strip_w, height=g.canvas_h, highlightthickness=0, bg=theme.BG)
        self.canvas.pack()
        self._draw_head()
        self._draw_fader()
        x0, x1 = g.fader_x, g.fader_x + g.fader_w
        self.live = self.canvas.create_line(0, 0, 0, 0, fill=theme.ACCENT, width=max(3, round(3 * g.scale)),
                                            state="hidden")
        self.live_tip = self.canvas.create_polygon(0, 0, 0, 0, 0, 0, fill=theme.ACCENT, state="hidden")
        self.line = self.canvas.create_line(x0, 0, x1, 0, fill="#ffffff", width=max(2, round(2 * g.scale)))
        self.marker = self.canvas.create_polygon(0, 0, 0, 0, 0, 0, fill="#ffffff", outline=theme.BG)

        controls = ttk.Frame(self.frame)
        controls.pack(fill="x", pady=(2, 0))
        self.value_var = tk.StringVar()
        spin = ttk.Spinbox(controls, from_=0, to=255, width=4, textvariable=self.value_var, command=self._typed)
        spin.pack(side="left", padx=(4, 2))
        spin.bind("<Return>", lambda e: self._typed())
        spin.bind("<FocusOut>", lambda e: self._typed())
        menu_button = ttk.Menubutton(controls, text="▾", width=2)
        menu_button.pack(side="left")
        menu = tk.Menu(menu_button, tearoff=False, bg=theme.PANEL, fg=theme.TEXT, activebackground=theme.SELECT)
        for r in ch.ranges:
            span = f"{r.start}" if r.start == r.end else f"{r.start}-{r.end}"
            target = r.start if r.action in ("lamp_on", "lamp_off", "reset") else r.middle
            menu.add_command(label=f"{span:>8}   {r.label}", command=lambda v=target: self.set(v))
        if ch.ranges:
            menu.add_separator()
        menu.add_command(label=f"Home ({ch.default})", command=lambda: self.set(ch.default))
        menu.add_command(label="Edit this channel...", command=lambda: tab.edit_channel(ch))
        menu_button["menu"] = menu
        self.desc_var = tk.StringVar()
        self.desc = tk.Label(self.frame, textvariable=self.desc_var, height=2, wraplength=g.strip_w - 4,
                             justify="center", anchor="n", bg=theme.BG, fg=theme.TEXT, font=("Segoe UI", 8))
        self.desc.pack(fill="x", pady=(2, 0))

        c = self.canvas
        for seq in ("<Button-1>", "<B1-Motion>"):
            c.bind(seq, self._mouse)
        c.bind("<Double-1>", self._double)
        c.bind("<MouseWheel>", self._wheel)
        c.bind("<Motion>", self._hover)
        c.bind("<Leave>", lambda e: tab.hint_var.set(""))
        for w in (self.frame, controls, self.desc):
            w.bind("<MouseWheel>", tab.scroll_strips)
        self.value = None
        self.show(tab.engine.levels.get(ch.offset, ch.default))

    # value <-> position
    def y_of(self, value):
        value = max(0, min(255, value))
        if self.bands:
            for s, e, y0, y1, _r in self.bands:
                if s <= value <= e or value < s:
                    frac = (min(max(value, s), e) - s + 0.5) / (e - s + 1)
                    return y1 - frac * (y1 - y0)
        return self.top + 2 + (255 - value) * (self.g.fader_h - 4) / 255

    def value_at(self, y):
        if self.bands:
            if y >= self.bands[0][3]:
                return 0
            for s, e, y0, y1, _r in self.bands:
                if y0 <= y <= y1:
                    return min(e, s + int((y1 - y) / max(y1 - y0, 1e-6) * (e - s + 1)))
            return 255
        return max(0, min(255, round(255 - (y - self.top - 2) * 255 / (self.g.fader_h - 4))))

    def _draw_head(self):
        c, ch, g = self.canvas, self.ch, self.g
        grouped = len(self.channels) > 1
        number = f"{ch.offset}" if not grouped else f"{ch.offset}…{self.channels[-1].offset}"
        c.create_text(4, 2, text=number, anchor="nw", fill=theme.TEXT, font=("Segoe UI", 11, "bold"))
        role = fp.ROLES.get(ch.role, ("?",))[0]
        if grouped:
            sub = f"all {len(self.channels)} cells"
        else:
            sub = role + (f" · cell {ch.cell}" if ch.cell else "") + (" · fine" if ch.fine_of else "")
        c.create_text(g.strip_w - 2, round(5 * g.scale), text=_fit(sub, 16), anchor="ne", fill=theme.MUTED,
                      font=("Segoe UI", 7))
        name = group_label(ch.name) if grouped else ch.name
        c.create_text(4, round(24 * g.scale), text=_fit(name, 34), anchor="nw", width=g.strip_w - 6,
                      fill=theme.TEXT, font=("Segoe UI", 8, "bold"))
        c.create_rectangle(g.fader_x - 1, self.top - 1, g.fader_x + g.fader_w + 1, self.top + g.fader_h + 1,
                           outline=theme.BORDER)

    def _draw_fader(self):
        c, ch, g = self.canvas, self.ch, self.g
        x0, x1 = g.fader_x, g.fader_x + g.fader_w
        line_h = 11 * g.scale
        chars = max(6, int((g.strip_w - g.label_x) / (5.2 * g.scale)))
        if self.bands:
            last_label, last_lines = None, 1  # labels never print over each other
            colour = 0
            for s, e, y0, y1, r in self.bands:
                if r is None:
                    c.create_rectangle(x0, y0, x1, y1, fill="#202226", outline="#3a3d42")
                    continue
                fill = ACTION_COLOURS.get(r.action) or BAND_COLOURS[colour % len(BAND_COLOURS)]
                colour += 1
                c.create_rectangle(x0, y0, x1, y1, fill=fill, outline="#5a6068")
                h, mid = y1 - y0, (y0 + y1) / 2
                lines = 2 if h >= 2.3 * line_h else 1
                if h >= 0.55 * line_h and (last_label is None or last_label - mid >= line_h * (lines + last_lines) / 2):
                    last_label, last_lines = mid, lines
                    c.create_line(x1, mid, g.label_x - 3, mid, fill="#5a6068")
                    c.create_text(g.label_x, mid, anchor="w", fill="#cfd3d8", font=("Segoe UI", 7),
                                  text=_fit(r.label, chars * lines), width=g.strip_w - g.label_x)
            return
        full, zero = fp.ROLES.get(ch.role, ("", None, None))[1:]
        if ch.fine_of or full is None:
            full, zero = "#8a8f96", "#18191b"
        steps = 64
        for i in range(steps):
            ya, yb = self.y_of(i * 255 / steps), self.y_of((i + 1) * 255 / steps)
            c.create_rectangle(x0, yb - 1, x1, ya, fill=_mix(zero, full, i / (steps - 1)), width=0)
        for v in (255, 0):
            c.create_text(g.label_x, self.y_of(v) + (1 if v == 255 else -1) * 7 * g.scale, anchor="w",
                          fill=theme.MUTED, font=("Segoe UI", 7), text=_fit(fp.generic_description(ch, v), chars))
        if ch.role in ("pan", "tilt") and not ch.fine_of:
            y = self.y_of(127.5)
            c.create_line(x0, y, x1 + 8, y, fill="#9fb4ff", dash=(2, 2))
            c.create_text(g.label_x, y, anchor="w", fill=theme.MUTED, font=("Segoe UI", 7), text="centre")

    def show(self, value, live=None):
        c, g = self.canvas, self.g
        x0, x1 = g.fader_x, g.fader_x + g.fader_w
        if value != self.value:
            self.value = value
            y = self.y_of(value)
            t = 7 * g.scale
            c.coords(self.line, x0, y, x1, y)
            c.coords(self.marker, x1 + 1, y, x1 + 1.5 * t, y - t, x1 + 1.5 * t, y + t)
            self.value_var.set(str(value))
        shown = value if live is None else live
        text = self.ch.describe(shown)
        if live is not None and live != value:
            y = self.y_of(live)
            t = 6 * g.scale
            c.coords(self.live, x0, y, x1, y)
            c.coords(self.live_tip, x0 - 1, y, x0 - 1 - t, y - t, x0 - 1 - t, y + t)
            c.itemconfigure(self.live, state="normal")
            c.itemconfigure(self.live_tip, state="normal")
            text = f"macro {live}: {text}"
            self.desc.configure(fg=theme.ACCENT)
        else:
            c.itemconfigure(self.live, state="hidden")
            c.itemconfigure(self.live_tip, state="hidden")
            self.desc.configure(fg=theme.TEXT)
        if self.desc_var.get() != text:
            self.desc_var.set(text)

    def set(self, value):
        value = max(0, min(255, int(value)))
        for ch in self.channels:
            self.tab.engine.set_level(ch.offset, value)
        self.show(value)

    def _in_fader(self, e):
        return self.top - 4 <= e.y <= self.top + self.g.fader_h + 4

    def _mouse(self, e):
        if self._in_fader(e):
            self.set(self.value_at(e.y))
            self._hover(e)

    def _double(self, e):
        if e.y < self.top:
            self.tab.edit_channel(self.ch)

    def _wheel(self, e):
        if not self._in_fader(e):
            self.tab.scroll_strips(e)
            return
        step = 10 if e.state & 0x0001 else 1
        self.set(self.value + (step if e.delta > 0 else -step))

    def _typed(self):
        try:
            self.set(int(self.value_var.get()))
        except ValueError:
            self.value_var.set(str(self.value))

    def _hover(self, e):
        name = group_label(self.ch.name) + f" (all {len(self.channels)} cells)" if len(self.channels) > 1 \
            else f"{self.ch.offset} {self.ch.name}"
        if not self._in_fader(e):
            self.tab.hint_var.set(f"{name} - double-click the name to edit the channel")
            return
        v = self.value_at(e.y)
        r = self.ch.range_at(v)
        text = f"{name}: {v}"
        text += f" - {r.label} ({r.start}-{r.end})" if r else f" - {fp.generic_description(self.ch, v)}"
        self.tab.hint_var.set(text)


# Channel sections: only the faders of the sections picked above the fader area are shown.
SECTIONS = [
    ("Intensity", {"dimmer", "shutter"}),
    ("Colour", {"red", "green", "blue", "white", "warm_white", "cool_white", "amber", "lime", "uv", "cyan",
                "magenta", "yellow", "cto", "hue", "saturation", "color_wheel"}),
    ("Position", {"pan", "tilt"}),
    ("Beam", {"gobo_wheel", "gobo_wheel2", "gobo_rotate", "prism", "prism_rotate", "effects_wheel", "frost",
              "iris", "zoom", "focus"}),
    ("Effects", {"fx", "speed"}),
]
OTHER_SECTION = "Control"


def section_of(channel: fp.Channel):
    return next((name for name, roles in SECTIONS if channel.role in roles), OTHER_SECTION)


def section_names(profile: fp.Profile):
    """The sections this fixture has channels in, in panel order."""
    present = {section_of(c) for c in profile.channels} if profile else set()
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


class DmxTab:
    def __init__(self, app, notebook: ttk.Notebook, profiles_dir: str, show_path=None, library_dir=None):
        self.app = app
        self.root = app.root
        self.profiles_dir = profiles_dir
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
        self.strips: list[FaderStrip] = []
        self.found = []            # fixtures from the last scan
        self.hint_var = tk.StringVar()
        self.group_var = tk.BooleanVar(value=True)
        self.default_only_var = tk.BooleanVar(value=True)
        self.section_vars: dict[str, tk.BooleanVar] = {}
        self.shown_sections = {"Intensity"}
        self.all_choices: list[fp.Profile] = []
        self.scale = max(1.0, self.root.winfo_fpixels("1i") / 96)  # Windows display scaling
        self._area = None
        self._relayout_job = None
        self.frame = ttk.Frame(notebook, padding=6)
        notebook.add(self.frame, text="DMX test")
        self._build()
        self.load_profiles()

    # --- layout ---------------------------------------------------------------

    def _build(self):
        top = ttk.Frame(self.frame)
        top.pack(fill="x")
        ttk.Label(top, text="Fixture:").pack(side="left")
        self.fixture_var = tk.StringVar()
        self.fixture_combo = ttk.Combobox(top, textvariable=self.fixture_var, state="readonly", width=52)
        self.fixture_combo.pack(side="left", padx=(4, 12))
        self.fixture_combo.bind("<<ComboboxSelected>>", lambda e: self.on_fixture_chosen())
        ttk.Checkbutton(top, text="Default modes only", variable=self.default_only_var,
                        command=lambda: self.load_profiles()).pack(side="left", padx=(0, 12))
        ttk.Label(top, text="Address:").pack(side="left")
        self.address_var = tk.StringVar(value="1")
        addr = ttk.Spinbox(top, from_=1, to=512, width=5, textvariable=self.address_var,
                           command=self.on_address_changed)
        addr.pack(side="left", padx=(4, 12))
        addr.bind("<Return>", lambda e: self.on_address_changed())
        addr.bind("<FocusOut>", lambda e: self.on_address_changed())
        ttk.Label(top, text="Send to:").pack(side="left")
        self.targets_var = tk.StringVar()
        ttk.Entry(top, textvariable=self.targets_var, width=28).pack(side="left", padx=(4, 8))
        self.output_button = ttk.Button(top, text="Start output", command=self.toggle_output)
        self.output_button.pack(side="left")
        self.output_var = tk.StringVar(value="Output off")
        self.output_label = ttk.Label(top, textvariable=self.output_var, style="Muted.TLabel")
        self.output_label.pack(side="left", padx=8)

        tools = ttk.Frame(self.frame)
        tools.pack(fill="x", pady=(6, 0))
        ttk.Button(tools, text="Add fixture from a file...", command=self.import_file).pack(side="left")
        ttk.Button(tools, text="Add from Open Fixture Library...", command=self.import_from_ofl_site).pack(
            side="left", padx=6)
        self.revert_button = ttk.Button(tools, text="Revert to library", command=self.revert_or_remove)
        self.revert_button.pack(side="left")
        self.group_check = ttk.Checkbutton(tools, text="Move all cells together", variable=self.group_var,
                                           command=self.on_group_toggled)
        self.group_check.pack(side="left", padx=(18, 0))
        ttk.Button(tools, text="Home all", command=self.home_all).pack(side="left", padx=(12, 0))
        ttk.Button(tools, text="All to zero", command=self.zero_all).pack(side="left", padx=6)
        self.source_var = tk.StringVar()
        ttk.Label(tools, textvariable=self.source_var, style="Muted.TLabel").pack(side="left", padx=12)

        body = ttk.Frame(self.frame)
        body.pack(fill="both", expand=True, pady=(8, 0))
        self._build_macros(body)

        faders = ttk.Frame(body)
        faders.pack(side="left", fill="both", expand=True)
        self.section_bar = ttk.Frame(faders)
        self.section_bar.pack(side="top", fill="x", pady=(0, 6))
        # Rows of faders are paged, never pixel-scrolled: Tk smears a canvas full of widgets while it scrolls
        # it on Windows, so the scrollbar and wheel swap whole rows in, which redraw sharp.
        self.strip_scroll = ttk.Scrollbar(faders, orient="vertical", command=self._scrollbar_moved)
        self.strip_scroll.pack(side="right", fill="y")
        self.strip_area = ttk.Frame(faders, height=Geometry(self.scale).canvas_h + round(80 * self.scale))
        self.strip_area.pack(side="left", fill="both", expand=True)
        self.strip_area.pack_propagate(False)
        self.strip_area.bind("<Configure>", self._area_resized)
        self.strips_frame = ttk.Frame(self.strip_area)
        self.strips_frame.place(x=0, y=0)
        self.strip_area.bind("<MouseWheel>", self.scroll_strips)
        self.strips_frame.bind("<MouseWheel>", self.scroll_strips)
        self.first_row = 0
        ttk.Label(self.frame, textvariable=self.hint_var).pack(anchor="w", pady=(4, 0))

    def scroll_strips(self, e):
        self.show_rows(self.first_row + (-1 if e.delta > 0 else 1))

    def _scrollbar_moved(self, action, amount, unit=None):
        if action == "moveto":
            self.show_rows(round(float(amount) * self._row_count()))
        else:
            self.show_rows(self.first_row + int(amount))

    def _columns(self):
        width = self._area[0] if self._area and self._area[0] > 50 else self.strip_area.winfo_width()
        return max(1, width // (self.strips[0].g.strip_w + 4))

    def _row_count(self):
        return -(-len(self.strips) // self._columns()) if self.strips else 0

    def _rows_fit(self):
        g = self.strips[0].g
        row_h = g.canvas_h + g.below_h + round(14 * self.scale)
        height = self._area[1] if self._area and self._area[1] > 50 else self.strip_area.winfo_height()
        return max(1, height // row_h)

    def show_rows(self, first):
        """Show the rows of faders that fit, starting at row `first`."""
        if not self.strips:
            self.strip_scroll.set(0, 1)
            return
        rows, fit = self._row_count(), self._rows_fit()
        self.first_row = max(0, min(first, rows - fit))
        self.grid_strips()

    # --- fader layout: as many strips across as fit, the rest wrap onto more rows ------------------

    def _area_resized(self, e):
        size = (e.width, e.height)
        if size != self._area:
            self._area = size
            if self._relayout_job:
                self.root.after_cancel(self._relayout_job)
            self._relayout_job = self.root.after(150, self.layout_strips)

    def _fader_height(self):
        """Fill the height of the fader area with one row of strips."""
        g = Geometry(self.scale)
        height = self._area[1] if self._area else 0
        if height < 100:
            return g.fader_h
        return height - g.head_h - g.below_h - round(16 * self.scale)

    def layout_strips(self):
        self._relayout_job = None
        if self.profile is None or not self.strips:
            return
        fader_h = self._fader_height()
        if abs(fader_h - self.strips[0].g.fader_h) > 8 * self.scale and fader_h >= Geometry(self.scale).min_fader_h \
                or (fader_h < Geometry(self.scale).min_fader_h < self.strips[0].g.fader_h):
            self.build_strips()
            return
        self.grid_strips()

    def grid_strips(self):
        if not self.strips:
            return
        cols, rows, fit = self._columns(), self._row_count(), self._rows_fit()
        self.first_row = max(0, min(self.first_row, rows - fit))
        shown = range(self.first_row, self.first_row + fit)
        for i, strip in enumerate(self.strips):
            if i // cols in shown:
                strip.frame.grid(row=i // cols, column=i % cols, sticky="n", pady=(0, round(8 * self.scale)))
            else:
                strip.frame.grid_remove()
        self.strip_scroll.set(self.first_row / rows, min(rows, self.first_row + fit) / rows)

    def build_strips(self):
        for child in self.strips_frame.winfo_children():
            child.destroy()
        self.strips = []
        if self.profile is None:
            return
        geo = Geometry(self.scale, self._fader_height())
        for channels in display_groups(self.profile, self.group_var.get()):
            if section_of(channels[0]) in self.shown_sections:
                self.strips.append(FaderStrip(self, self.strips_frame, channels, geo))
        self.first_row = 0
        self.grid_strips()

    def _build_macros(self, body):
        box = ttk.LabelFrame(body, text="Test macros (ONYX show)", padding=6)
        box.pack(side="left", fill="y", padx=(0, 8))
        grid = ttk.Frame(box)
        grid.pack()
        self.macro_buttons = {}
        for i, (number, name) in enumerate(self.macro_names.items()):
            b = ttk.Button(grid, text=f"{number}  {name}", width=17, style="Macro.TButton",
                           command=lambda n=number: self.start_macro(n))
            b.grid(row=i // 2, column=i % 2, padx=2, pady=2, sticky="w")
            b.bind("<Enter>", lambda e, n=number: self.hint_var.set(self._macro_hint(n)))
            b.bind("<Leave>", lambda e: self.hint_var.set(""))
            self.macro_buttons[number] = b
        self.legend_var = tk.StringVar()
        ttk.Label(box, textvariable=self.legend_var, style="Muted.TLabel", wraplength=330,
                  justify="left").pack(anchor="w", pady=(6, 0))

        ttk.Label(box, text="Running").pack(anchor="w", pady=(6, 2))
        self.run_list = tk.Listbox(box, height=3, width=44, exportselection=False)
        theme.text_widget(self.run_list)
        self.run_list.pack(fill="x")
        row = ttk.Frame(box)
        row.pack(fill="x", pady=(6, 0))
        ttk.Button(row, text="Go ▶", command=self.go).pack(side="left")
        ttk.Button(row, text="◀ Back", command=self.back).pack(side="left", padx=4)
        ttk.Button(row, text="Release", command=self.release).pack(side="left", padx=4)
        ttk.Button(row, text="Release all", command=self.release_all).pack(side="left")


        src = ttk.Frame(box)
        src.pack(fill="x", pady=(8, 0))
        ttk.Label(src, text="Copy show macros from:").pack(side="left")
        self.copy_var = tk.StringVar()
        self.copy_combo = ttk.Combobox(src, textvariable=self.copy_var, state="readonly", width=26,
                                       values=[NO_SOURCE] + (self.show.models if self.show else []))
        self.copy_combo.pack(side="left", padx=4)
        self.copy_combo.bind("<<ComboboxSelected>>", lambda e: self.on_copy_chosen())

    # --- profiles ---------------------------------------------------------------

    def _filename(self, p):
        return fp.profile_filename(p)

    def is_copy(self, p):
        """A profile of yours that stands in for a library fixture."""
        return p is not None and not p.builtin and any(self._filename(q) == self._filename(p) for q in self.library)

    def load_profiles(self, select=None):
        self.library = fp.load_profiles(self.library_dir, builtin=True)
        mine = {self._filename(p): p for p in fp.load_profiles(self.profiles_dir)}
        lib = [mine.pop(self._filename(p), p) for p in self.library]
        lib.sort(key=lambda p: (p.manufacturer.lower(), p.model.lower()))
        added = sorted(mine.values(), key=lambda p: (p.manufacturer.lower(), p.model.lower()))
        self.all_choices = lib + added
        target = select or (self.profile and self._filename(self.profile))
        if self.found and not any(self._filename(p) == target for p in self.all_choices):
            best = self._match_found()
            target = best and self._filename(best)
        modes = Counter((p.manufacturer, p.model) for p in self.library)
        # hide the library's other modes, but never the one a scan found or that is on screen
        self.choices = [p for p in self.all_choices
                        if not self.default_only_var.get() or not p.builtin or p.default_mode
                        or modes[(p.manufacturer, p.model)] == 1 or self._filename(p) == target]
        self.fixture_combo["values"] = [self._choice_text(p) for p in self.choices]
        index = next((i for i, p in enumerate(self.choices) if self._filename(p) == target), None)
        if index is None and self.choices:
            index = 0
        if index is not None:
            self.fixture_combo.current(index)
            self.on_fixture_chosen()
        else:
            self.set_profile(None)

    def _choice_text(self, p: fp.Profile):
        tag = "library" if p.builtin else ("your copy" if self.is_copy(p) else "added")
        return f"{p.title} ({p.footprint} ch)  [{tag}]"

    def on_fixture_chosen(self):
        i = self.fixture_combo.current()
        if 0 <= i < len(self.choices):
            self.set_profile(self.choices[i])

    def set_profile(self, profile):
        self.profile = profile
        self.engine.set_profile(profile, self._address())
        cells = len(profile.cells()) if profile else 0
        self.group_check.configure(state="normal" if cells > 1 else "disabled")
        self.build_section_bar()
        self.build_strips()
        if profile is None:
            ttk.Label(self.strips_frame, text="No fixtures. Add one from an Open Fixture Library file.",
                      style="Muted.TLabel").grid(padx=10, pady=20)
            self.source_var.set("")
        else:
            where = "library" if profile.builtin else ("your copy of the library fixture" if self.is_copy(profile)
                                                       else "added by you")
            self.source_var.set(f"{where} - {profile.source or 'unknown source'}")
        self.revert_button.configure(
            text="Remove fixture" if profile is not None and not profile.builtin and not self.is_copy(profile)
            else "Revert to library",
            state="normal" if profile is not None and not profile.builtin else "disabled")
        self.update_macro_buttons()
        self.fill_targets()

    def build_section_bar(self):
        for child in self.section_bar.winfo_children():
            child.destroy()
        self.section_vars = {}
        names = section_names(self.profile)
        if names and not self.shown_sections & set(names):
            self.shown_sections = {names[0]}  # nothing picked that this fixture has: start with its first
        counts = {}
        if self.profile:
            for channels in display_groups(self.profile, self.group_var.get()):
                counts[section_of(channels[0])] = counts.get(section_of(channels[0]), 0) + 1
        for name in names:
            var = self.section_vars[name] = tk.BooleanVar(value=name in self.shown_sections)
            ttk.Checkbutton(self.section_bar, text=f"{name}  {counts.get(name, 0)}", variable=var,
                            style="Section.Toolbutton", command=self.on_sections_changed).pack(
                side="left", padx=(0, 4))
        if len(names) > 1:
            ttk.Button(self.section_bar, text="All", style="Section.TButton",
                       command=lambda: self.show_sections(names)).pack(side="left", padx=(8, 0))

    def show_sections(self, names):
        for name in names:
            self.section_vars[name].set(True)
        self.on_sections_changed()

    def on_sections_changed(self):
        self.shown_sections = {name for name, var in self.section_vars.items() if var.get()}
        self.build_strips()

    def on_group_toggled(self):
        if self.group_var.get() and self.profile:  # grouped strips show the first cell: bring the others level
            for strip_channels in display_groups(self.profile, True):
                first = self.engine.levels.get(strip_channels[0].offset, strip_channels[0].default)
                for ch in strip_channels[1:]:
                    self.engine.set_level(ch.offset, first)
        self.build_section_bar()
        self.build_strips()

    def save_profile(self, profile=None):
        """Save to your profiles folder. A library fixture becomes your copy; the library file is never changed."""
        p = profile or self.profile
        if p is None:
            return
        if p.builtin:
            p.builtin = False
            if "your copy" not in p.source:
                p.source = (p.source + " - your copy").strip(" -")
        fp.save_profile(self.profiles_dir, p)
        levels = dict(self.engine.levels)
        self.load_profiles(select=self._filename(p))
        for offset, v in levels.items():   # keep the faders where they were
            if offset in self.engine.levels:
                self.engine.set_level(offset, v)
        for strip in self.strips:
            strip.show(self.engine.levels.get(strip.ch.offset, strip.ch.default))

    def revert_or_remove(self):
        p = self.profile
        if p is None or p.builtin:
            return
        path = os.path.join(self.profiles_dir, self._filename(p))
        if self.is_copy(p):
            question = (f"Go back to the library version of {p.model}?\n\nYour channel edits for it will be "
                        "deleted.")
        else:
            question = f"Remove {p.title} from the fixture list?\n\nIts file in the profiles folder is deleted."
        if not messagebox.askyesno("Fixture", question):
            return
        try:
            os.remove(path)
        except OSError as e:
            messagebox.showerror("Fixture", f"Couldn't delete {path}: {e}")
            return
        self.profile = None
        self.load_profiles(select=self._filename(p))

    # --- macros: buttons and where they come from ------------------------------------------------

    def update_macro_buttons(self):
        p = self.profile
        self.macros = {m.number: (m, src) for m, src in onyx_macros.macros_for(p, self.show, self.library)}
        missing = []
        for number, (m, source) in self.macros.items():
            ok, _why = m.available(p)
            mark = " ★" if source == "ONYX show" else (" ◇" if source else "")
            self.macro_buttons[number].configure(state="normal" if ok else "disabled",
                                                 text=f"{number}  {m.name}{mark}",
                                                 style="Star.TButton" if source == "ONYX show" else "Macro.TButton")
            if not ok and p is not None:
                missing.append(str(number))
        legend = []
        if p is not None and p.onyx_model:
            legend.append(f"★ {p.onyx_model.split('(')[0].strip()} show cues")
        if p is not None and p.macros_from:
            legend.append(f"◇ from {p.macros_from.split('(')[0].strip()}")
        self.legend_var.set("\n".join(legend))
        if p is None:
            self.copy_var.set(NO_SOURCE)
            self.copy_combo.configure(state="disabled")
        elif p.onyx_model:
            self.copy_var.set("this fixture is in the show")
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
        best = self._match_found()
        if best is not None and best is not self.profile:
            self.load_profiles(select=self._filename(best))  # one fixture type at a time: show the connected one
        elif best is None and self.found:
            f = self.found[0]
            self.source_var.set(f"No fixture in the list matches '{f.name}' - pick it, or add it from a file.")
            self.fill_targets()
        else:
            self.fill_targets()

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
        try:
            return max(1, min(512, int(self.address_var.get())))
        except ValueError:
            return 1

    def on_address_changed(self):
        with self.engine.lock:
            self.engine.address = self._address()

    def toggle_output(self):
        if self.sender is not None:
            self.stop_output()
            return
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
        self.output_button.configure(text="Stop output (blackout)")
        self.output_label.configure(foreground=theme.OK)
        self.app.write_log(f"DMX output on: {', '.join(t.label for t in targets)}, address {self._address()}")

    def stop_output(self):
        if self.sender is None:
            return
        sender, self.sender = self.sender, None
        sender.stop(blackout=True)
        self.output_button.configure(text="Start output")
        self.output_label.configure(foreground=theme.MUTED)
        self.output_var.set("Output off")
        self.app.write_log("DMX output off (sent a blackout).")

    def home_all(self):
        self.engine.home()
        for strip in self.strips:
            strip.show(self.engine.levels.get(strip.ch.offset, 0))

    def zero_all(self):
        for strip in self.strips:
            strip.set(0)

    # --- running macros -------------------------------------------------------------------------

    def start_macro(self, number):
        entry = self.macros.get(number)
        if self.profile is None or entry is None or not entry[0].available(self.profile)[0]:
            return
        if number == 3:
            self.engine.release()  # reset releases everything else, as in ONYX
        self.engine.start_macro(entry[0])
        if self.sender is None:
            self.hint_var.set("Macro started - press 'Start output' to send it to the fixture.")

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
            text = f"Sending {dmx.FRAME_RATE:g} frames/s to {len(self.sender.targets)} universe(s)"
            if self.sender.error:
                text = f"Output problem: {self.sender.error}"
            self.output_var.set(text)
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
        live = self.engine.last_output if self.engine.runs else {}
        for strip in self.strips:
            level = self.engine.levels.get(strip.ch.offset, strip.ch.default)
            strip.show(level, live.get(strip.ch.offset) if live else None)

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
        ttk.Label(frm, text="Copy show macros from:").grid(row=3, column=0, sticky="w")
        copy_combo = ttk.Combobox(frm, state="readonly", width=56,
                                  values=[NO_SOURCE] + (self.show.models if self.show else []))
        copy_combo.grid(row=3, column=1, pady=4, sticky="w")
        copy_combo.current(0)
        ttk.Label(frm, text="Words of the fixture's RDM model name, comma separated: when a scan finds a fixture "
                            "whose name contains them, the DMX tab picks this profile. Pick a similar show fixture "
                            "below to carry its macros across.",
                  style="Muted.TLabel", wraplength=560, justify="left").grid(row=4, column=0, columnspan=2,
                                                                             sticky="w", pady=(6, 0))

        def ok():
            p = imported[mode_combo.current()]
            text = name_var.get().strip()
            if text:
                maker, _, model = text.partition(" ")
                p.manufacturer, p.model = (maker, model) if model else (p.manufacturer, text)
            p.match = [w.strip() for w in match_var.get().split(",") if w.strip()]
            p.builtin = False
            if unmatched is not None:
                p.manufacturer_id, p.model_id = unmatched.key
            else:
                p.manufacturer_id = p.model_id = 0
            p.personality = 0
            choice = copy_combo.get()
            p.macros_from = "" if choice == NO_SOURCE else choice
            p.source = (p.source or source_name) if source_name in (p.source or "") else \
                f"{p.source} ({source_name})".strip()
            if os.path.exists(os.path.join(self.profiles_dir, self._filename(p))) and not messagebox.askyesno(
                    "Add fixture", f"{p.title} is already in your list. Replace it?", parent=win):
                return
            fp.apply_known_controls(p)
            fp.save_profile(self.profiles_dir, p)
            win.destroy()
            self.load_profiles(select=self._filename(p))
            self.app.write_log(f"Added {p.title} ({p.footprint} ch) from {source_name}.")

        buttons = ttk.Frame(frm)
        buttons.grid(row=5, column=0, columnspan=2, sticky="e", pady=(10, 0))
        ttk.Button(buttons, text="Add", command=ok).pack(side="left", padx=4)
        ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="left")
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
        if self.profile and self.profile.builtin:
            note = "This is a library fixture: saving keeps your changes as your own copy.\n\n" + note
        ttk.Label(frm, text=note, style="Muted.TLabel", wraplength=520, justify="left").grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(10, 2))
        text = tk.Text(frm, width=70, height=14, font=("Consolas", 9))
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
