"""DMX view of the desktop window: a vertical fader per channel of the fixture on the truss, each showing what its
values do, and a cue panel with the cues from the ONYX show. The fixture library's page in Settings is here too.

Fixtures come from library/, which lives on GitHub with the standards (see standards.py). On most PCs it is
read-only. Where the standards may be edited (editable), adding a fixture, editing its channels or its cue source,
and removing it change the library files here; Publish (Settings > Standards) sends them to everyone.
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

BAND_COLOURS = ["#24272a", "#34383c"]  # plain greys; only a range that does something special has a colour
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
BASE = {"strip_w": 148, "fader_x": 8, "fader_w": 58, "head_h": 62, "label_gap": 10, "min_band": 15,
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
        self.live = self.canvas.create_line(0, 0, 0, 0, fill=theme.INFO, width=max(3, round(3 * g.scale)),
                                            state="hidden")
        self.live_tip = self.canvas.create_polygon(0, 0, 0, 0, 0, 0, fill=theme.INFO, state="hidden")
        self.line = self.canvas.create_line(x0, 0, x1, 0, fill="#ffffff", width=max(2, round(2 * g.scale)))
        self.marker = self.canvas.create_polygon(0, 0, 0, 0, 0, 0, fill="#ffffff", outline=theme.BG)

        controls = ttk.Frame(self.frame)
        controls.pack(fill="x", pady=(2, 0))
        self.value_var = tk.StringVar()
        spin = ttk.Spinbox(controls, from_=0, to=255, width=4, style="Fader.TSpinbox", font=theme.NUMBERS, textvariable=self.value_var, command=self._typed)
        spin.pack(side="left", padx=(4, 2))
        spin.bind("<Return>", lambda e: self._typed())
        spin.bind("<FocusOut>", lambda e: self._typed())
        menu_button = ttk.Menubutton(controls, width=1)  # only its arrow
        menu_button.pack(side="left")
        menu = tk.Menu(menu_button, tearoff=False, bg=theme.PANEL, fg=theme.TEXT, activebackground=theme.SELECT)
        for r in ch.ranges:
            span = f"{r.start}" if r.start == r.end else f"{r.start}-{r.end}"
            target = r.start if r.action in ("lamp_on", "lamp_off", "reset") else r.middle
            menu.add_command(label=f"{span:>8}   {r.label}", command=lambda v=target: self.set(v))
        if ch.ranges:
            menu.add_separator()
        menu.add_command(label=f"Home ({ch.default})", command=lambda: self.set(ch.default))
        if tab.editable:
            menu.add_command(label="Edit this channel...", command=lambda: tab.edit_channel(ch))
        menu_button["menu"] = menu
        self.desc_var = tk.StringVar()
        self.desc = tk.Label(self.frame, textvariable=self.desc_var, height=2, wraplength=g.strip_w - 4,
                             justify="left", anchor="nw", padx=4, bg=theme.BG, fg=theme.TEXT, font=theme.SMALL)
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
        c.create_text(4, 2, text=number, anchor="nw", fill=theme.TEXT, font=theme.KEY_FONT)
        role = fp.ROLES.get(ch.role, ("?",))[0]
        if grouped:
            sub = f"all {len(self.channels)} cells"
        else:
            sub = role + (f" · cell {ch.cell}" if ch.cell else "") + (" · fine" if ch.fine_of else "")
        c.create_text(g.strip_w - 2, round(5 * g.scale), text=_fit(sub, 16), anchor="ne", fill=theme.MUTED,
                      font=theme.SMALL)
        name = group_label(ch.name) if grouped else ch.name
        c.create_text(4, round(24 * g.scale), text=_fit(name, 34), anchor="nw", width=g.strip_w - 6,
                      fill=theme.TEXT, font=theme.SMALL_HEAD)
        c.create_rectangle(g.fader_x - 1, self.top - 1, g.fader_x + g.fader_w + 1, self.top + g.fader_h + 1,
                           outline=theme.BORDER)

    @staticmethod
    def _band_label(label, chars, lines, fitted):
        """Labels that would all be cut to the same start ("LED frequen…") show their end, where they differ."""
        if lines == 1 and len(label) > chars and fitted[_fit(label, chars)] > 1:
            end = re.sub(r"\s*\([^()]*\)$", "", label)  # "(hold 3 s)" is on all of them
            return end if len(end) <= chars else "…" + end[-(chars - 1):].lstrip()
        return _fit(label, chars * lines)

    def _draw_fader(self):
        c, ch, g = self.canvas, self.ch, self.g
        x0, x1 = g.fader_x, g.fader_x + g.fader_w
        line_h = 12 * g.scale
        chars = max(6, int((g.strip_w - g.label_x) / (5.6 * g.scale)))
        if self.bands:
            fitted = Counter(_fit(r.label, chars) for *_, r in self.bands if r is not None)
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
                    c.create_text(g.label_x, mid, anchor="w", fill="#cfd3d8", font=theme.SMALL,
                                  text=self._band_label(r.label, chars, lines, fitted), width=g.strip_w - g.label_x)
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
                          fill=theme.MUTED, font=theme.SMALL, text=_fit(fp.generic_description(ch, v), chars))
        if ch.role in ("pan", "tilt") and not ch.fine_of:
            y = self.y_of(127.5)
            c.create_line(x0, y, x1 + 8, y, fill="#9fb4ff", dash=(2, 2))
            c.create_text(g.label_x, y, anchor="w", fill=theme.MUTED, font=theme.SMALL, text="centre")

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
            text = f"cue {live}: {text}"
            self.desc.configure(fg=theme.INFO)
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
        if e.y < self.top and self.tab.editable:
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
            self.tab.hint_var.set(name + (" - double-click the name to edit the channel" if self.tab.editable else ""))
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
    def __init__(self, app, view, library_page, library_dir=None, show_path=None, editable=False,
                 every_mode=False):
        self.app = app
        self.root = app.root
        self.editable = editable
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
        self.found = []            # fixtures from the last scan, or the one opened from the Fixtures view
        self.opened_uid = None
        self.problem = False       # the running output reported an error
        self.hint_var = tk.StringVar()
        self.group_var = tk.BooleanVar(value=True)
        self.default_only_var = tk.BooleanVar(value=not every_mode)
        self.section_vars: dict[str, tk.BooleanVar] = {}
        self.shown_sections = {"Intensity"}
        self.all_choices: list[fp.Profile] = []
        self.scale = max(1.0, self.root.winfo_fpixels("1i") / 96)  # Windows display scaling
        self._area = None
        self._relayout_job = None
        self.frame = view
        self._build()
        self._build_library(library_page)
        self.set_editable(editable)  # also loads the fixtures

    # --- layout ---------------------------------------------------------------

    def _build(self):
        top = ttk.Frame(self.frame, padding=(12, 12, 12, 8))
        top.pack(fill="x")
        self.output_button = ttk.Button(top, text="START OUTPUT", style="Primary.TButton", command=self.toggle_output)
        self.output_button.pack(side="right")
        ttk.Label(top, text="Fixture", style="Muted.TLabel").pack(side="left")
        self.fixture_var = tk.StringVar()
        self.fixture_combo = ttk.Combobox(top, textvariable=self.fixture_var, state="readonly", width=42)
        self.fixture_combo.pack(side="left", padx=(8, 16))
        self.fixture_combo.bind("<<ComboboxSelected>>", lambda e: self.on_fixture_chosen())
        ttk.Label(top, text="Address", style="Muted.TLabel").pack(side="left")
        self.address_var = tk.StringVar(value="1")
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
        self.warn_label = ttk.Label(self.frame, textvariable=self.warn_var, style="Warn.TLabel")

        self.keys_row = ttk.Frame(self.frame, padding=(12, 0, 12, 8))
        self.keys_row.pack(fill="x")
        ttk.Button(self.keys_row, text="All to zero", command=self.zero_all).pack(side="right")
        ttk.Button(self.keys_row, text="Home all", command=self.home_all).pack(side="right", padx=8)
        self.group_check = ttk.Checkbutton(self.keys_row, text="Cells together", variable=self.group_var,
                                           command=self.on_group_toggled)
        self.group_check.pack(side="right", padx=8)
        self.section_bar = ttk.Frame(self.keys_row)
        self.section_bar.pack(side="left")

        ttk.Label(self.frame, textvariable=self.hint_var, style="Muted.TLabel").pack(
            side="bottom", anchor="w", padx=12, pady=(0, 4))
        body = ttk.Frame(self.frame)
        body.pack(fill="both", expand=True)
        self._build_cues(body)

        faders = ttk.Frame(body, padding=(12, 0, 8, 0))
        faders.pack(side="left", fill="both", expand=True)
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
        self.show_route()

    def show_route(self):
        """Where the DMX goes, always in sight. Without it, output can't start."""
        route = self.targets_var.get().strip()
        self.route_label.configure(text=f"to {_fit(route, 44)}" if route else "Scan first: no node to send to",
                                   style="Number.TLabel" if route else "Warn.TLabel")
        if self.sender is None:
            self.output_button.configure(state="normal" if route else "disabled")

    def warn(self, text):
        self.warn_var.set(text)
        if text:
            self.warn_label.pack(fill="x", padx=12, pady=(0, 8), before=self.keys_row)
        else:
            self.warn_label.pack_forget()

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

    def _build_cues(self, body):
        box = ttk.Frame(body, style="Panel.TFrame", padding=12)
        box.pack(side="right", fill="y")
        ttk.Label(box, text="CUES", style="PanelHead.TLabel").pack(anchor="w")
        self.legend_var = tk.StringVar()
        ttk.Label(box, textvariable=self.legend_var, style="PanelMuted.TLabel", font=theme.LABEL).pack(
            anchor="w", pady=(0, 8))
        self.cue_grid = ttk.Frame(box, style="Panel.TFrame")  # packed last: GO and Release never get squeezed out
        self.macro_buttons = {}
        for number, name in self.macro_names.items():
            b = ttk.Button(self.cue_grid, text=f"{number}  {name}", width=16, style="Cue.TButton",
                           command=lambda n=number: self.start_macro(n))
            b.bind("<Enter>", lambda e, n=number: self.hint_var.set(self._macro_hint(n)))
            b.bind("<Leave>", lambda e: self.hint_var.set(""))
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
        self.run_list = tk.Listbox(box, height=3, width=30, exportselection=False, font=theme.BODY)
        theme.text_widget(self.run_list)
        self.run_list.pack(side="bottom", fill="x")
        ttk.Label(box, text="RUNNING", style="PanelHead.TLabel").pack(side="bottom", anchor="w", pady=(8, 4))
        self.cue_grid.pack(anchor="w")
        self.cue_box = box
        self.cues_small = False
        box.bind("<Configure>", lambda e: self.fit_cues(e.height))

    def fit_cues(self, height):
        """Smaller keys when the panel is too short for this fixture's cues at full size."""
        rows = -(-sum(1 for b in self.macro_buttons.values() if b.winfo_manager()) // 2)
        small = height > 1 and height < (rows * 46 + 270) * self.scale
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
        self.library_access_var = tk.StringVar()
        ttk.Label(page, textvariable=self.library_access_var, style="Muted.TLabel").pack(anchor="w", pady=(12, 0))

    # --- profiles ---------------------------------------------------------------

    def _filename(self, p):
        return fp.profile_filename(p)

    def set_editable(self, editable: bool):
        self.editable = editable
        state = "normal" if editable else "disabled"
        self.add_file_button.configure(state=state)
        self.add_ofl_button.configure(state=state)
        self.library_access_var.set(
            "To edit a channel, double-click its name in the DMX view. Publish (Standards page) sends changes to "
            "every PC." if editable else "Read-only on this PC: the fixture library comes from GitHub.")
        self.load_profiles()

    def _read_only(self):
        messagebox.showinfo("Fixture library", "The fixture library comes from GitHub and is read-only on this "
                                               "PC. Only someone who can change the repository can edit it.")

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
        self.engine.set_profile(profile, self._address())
        cells = len(profile.cells()) if profile else 0
        if cells > 1:
            self.group_check.pack(side="right", padx=8)
        else:
            self.group_check.pack_forget()
        self.build_section_bar()
        self.build_strips()
        if profile is None:
            ttk.Label(self.strips_frame, text="The fixture library is empty. Add fixtures in Settings > Fixture library.",
                      style="Muted.TLabel").grid(padx=10, pady=20)
            self.source_var.set("")
        else:
            self.source_var.set(f"Channel chart: {profile.source or 'unknown'}")
        self.remove_button.configure(state="normal" if profile is not None and self.editable else "disabled")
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
            ttk.Checkbutton(self.section_bar, text=f"{name} {counts.get(name, 0)}", variable=var,
                            style="Section.Toolbutton", command=self.on_sections_changed).pack(
                side="left", padx=(0, 4))
        if len(names) > 1:
            ttk.Button(self.section_bar, text="All", width=4, command=lambda: self.show_sections(names)).pack(
                side="left", fill="y", padx=(4, 0))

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
        """Writes the fixture to the library folder (only where the library may be edited)."""
        p = profile or self.profile
        if p is None:
            return
        if not self.editable:
            self._read_only()
            return
        p.builtin = True
        fp.save_profile(self.library_dir, p)
        levels = dict(self.engine.levels)
        self.load_profiles(select=self._filename(p))
        for offset, v in levels.items():   # keep the faders where they were
            if offset in self.engine.levels:
                self.engine.set_level(offset, v)
        for strip in self.strips:
            strip.show(self.engine.levels.get(strip.ch.offset, strip.ch.default))

    def remove_fixture(self):
        p = self.profile
        if p is None or not self.editable:
            return
        path = os.path.join(self.library_dir, self._filename(p))
        if not messagebox.askyesno("Remove fixture", f"Remove {p.title} ({p.footprint} ch) from the library?\n\n"
                                                     "Its file is deleted. Publish sends the change to everyone."):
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
        self.fit_cues(self.cue_box.winfo_height())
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
            self.copy_combo.configure(state="readonly" if self.show and self.editable else "disabled")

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
        self.problem = False
        self.output_button.configure(text="STOP OUTPUT", style="Big.TButton")
        self.app.output_changed()
        self.app.write_log(f"DMX output on: {', '.join(t.label for t in targets)}, address {self._address()}")

    def stop_output(self):
        if self.sender is None:
            return
        sender, self.sender = self.sender, None
        sender.stop(blackout=True)
        self.output_button.configure(text="START OUTPUT", style="Primary.TButton")
        self.show_route()
        self.app.output_changed()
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
        live = self.engine.last_output if self.engine.runs else {}
        for strip in self.strips:
            level = self.engine.levels.get(strip.ch.offset, strip.ch.default)
            strip.show(level, live.get(strip.ch.offset) if live else None)

    # --- adding fixtures -----------------------------------------------------------------

    def import_file(self):
        if not self.editable:
            self._read_only()
            return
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
        if not self.editable:
            self._read_only()
            return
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
        win.grab_set()
        return win, ok, mode_combo, copy_combo

    def edit_channel(self, ch: fp.Channel):
        if not self.editable:
            self._read_only()
            return None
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
