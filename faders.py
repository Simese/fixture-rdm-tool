"""The fader bank of the DMX view: up to 24 faders side by side, as wide as the space allows, drawn on one canvas.

One canvas and no widgets inside it: that is what lets the bank slide smoothly from page to page. Faders are laid
out in one long row; the window looks at one page of it.

Colour has three jobs, each in its own place, and the words are always there too:
  * the bar on top of a fader: its section (theme.SECTION), the same colour as the section's key
  * a colour fader or a dimmer is, from bottom to top, the light it gives: black to red, black to white...
  * the fill of any other level fader: its section's colour
  * a block of a fader with ranges: what that range does (theme.RANGE); colour-wheel slots show their colour
White is the fader's value, blue the value a cue is sending.
"""

from __future__ import annotations

import colorsys
import ctypes
import re
import time
from collections import Counter
import tkinter as tk
from tkinter import font as tkfont, ttk

import fixture_profiles as fp
import theme

MOST = 24                      # faders on screen at once
PAGE_SIZES = (8, 12, 16, 24)
SLIDE = 0.24                   # seconds a page takes to slide in
WIDEST = 320                   # a lone fader doesn't become a wall (sizes are at 100% display scaling)
WIDE = 84                      # from this width the name is written across; below it, upwards

# Range kinds, in the order the key lists them
RANGE_NAMES = {"open": "Open", "closed": "Closed", "strobe": "Strobe", "spin": "Rotate", "lamp": "Lamp",
               "reset": "Reset"}
RANGE_LETTERS = {"open": "O", "closed": "C", "strobe": "S", "spin": "R", "lamp": "L", "reset": "!"}

# Colour-wheel slots named after their colour. Longer names are tried first, so "light blue" isn't "blue".
SLOT_COLOURS = {
    "congo blue": "#2a0fa8", "steel blue": "#5f93c4", "light blue": "#7fc4ff", "deep blue": "#1a2fd0",
    "green blue": "#12a0a8", "dark blue": "#1a2fb0", "blue": "#2f55ff",
    "light yellow green": "#c6f26b", "dark yellow green": "#7da31e", "greenish yellow": "#dcee3a",
    "laser green": "#19ff4a", "light green": "#86e57f", "dark green": "#127a2e", "green": "#22c93c",
    "light red": "#ff6b5e", "deep red": "#b80012", "dark red": "#9c0f16", "red orange": "#ff5122", "red": "#f0202a",
    "light amber": "#ffd071", "yellow amber": "#ffc22e", "amber": "#ffac1a", "orange": "#ff8420",
    "straw": "#f5d98a", "yellow": "#ffe22e",
    "pale lavender": "#d9ccf7", "light lavender": "#cdb8f5", "lavender": "#a98bea",
    "dark purple": "#4c1a80", "medium purple": "#7a3fc0", "lighter purple": "#b07ae6", "purple": "#7f35c9",
    "warm magenta": "#f0358f", "magenta": "#ee2fb4", "mid rose": "#f06a96", "rose": "#f5567f", "pink": "#ff8fb8",
    "salmon": "#ff9479", "mauve": "#b884b0", "dark aqua": "#0f7f86", "aqua": "#35d6d0", "turquoise": "#25c7b7",
    "teal": "#0f948c", "cyan": "#1ed3ea", "uv": "#6a22e0", "ctb": "#a9d2ff", "cto": "#ffbe78",
    "2700k": "#ffbf7a", "3200k": "#ffcf98", "4200k": "#ffe3c2", "5600k": "#fff5ec", "6500k": "#f3f5ff",
    "8000k": "#d6e4ff", "white": "#f4f4f0",
}
_SLOT_WORDS = re.compile("|".join(rf"\b{re.escape(n)}\b" for n in sorted(SLOT_COLOURS, key=len, reverse=True)))

# Channel sections: the keys above the faders choose which are shown.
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


# Channels whose whole fader is a gradient of the light they give
LIGHT_ROLES = {"dimmer", "cto", "hue", "saturation", *fp.ADDITIVE, *fp.SUBTRACTIVE}


def section_of(channel: fp.Channel):
    return next((name for name, roles in SECTIONS if channel.role in roles), OTHER_SECTION)


def mix(c1, c2, f):
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * f):02x}" for x, y in zip(a, b))


def blend(colours, part):
    """The colour at `part` (0 to 1) of a row of colours."""
    i = min(int(part * (len(colours) - 1)), len(colours) - 2)
    return mix(colours[i], colours[i + 1], part * (len(colours) - 1) - i)


def luminance(colour):
    """How bright a colour looks, 0 to 1 (WCAG)."""
    parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in parts)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def slot_colour(label: str):
    """The colour a wheel slot is named after, or None ("Red to yellow" is a split: it gets the first one)."""
    found = _SLOT_WORDS.search(label.lower())
    return SLOT_COLOURS[found.group()] if found else None


def light_colours(channel: fp.Channel):
    """For a channel that sets a light colour or the brightness: the colours from value 0 to 255, else None.
    Also when it has ranges, unless one of them does something else (a strobe at the end of a dimmer)."""
    if channel.role not in LIGHT_ROLES or any(range_kind(r.action) for r in channel.ranges):
        return None
    if channel.role == "hue":
        return ["#" + "".join(f"{round(v * 255):02x}" for v in rgb) for rgb in (colorsys.hsv_to_rgb(i / 12, 0.9, 1) for i in range(13))]
    _name, full, zero = fp.ROLES[channel.role]
    colours = [zero, mix(zero, full, 0.5) if channel.fine_of else full]  # fine halves are dimmer
    kelvin = next((m for r in channel.ranges if (m := re.search(r"(\d+) ?K\D+(\d+) ?K", r.label))), None)
    if kelvin and int(kelvin[1]) < int(kelvin[2]):  # this one goes from warm to cool
        colours.reverse()
    return colours


def range_kind(action: str):
    return "lamp" if action in ("lamp_on", "lamp_off") else action if action in RANGE_NAMES else ""


def group_label(name: str):
    return re.sub(r"\s*(?:\(?cell\s*)?\d+\)?$", "", name, flags=re.I).strip() or name


def fader_width(area: float, faders: int, per_page: int, widest: float):
    """Fewer faders are wider: they share the whole width, up to `widest` each."""
    return min(area / max(1, min(faders, per_page)), widest)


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


def animations_on():
    """False when Windows is set to show no animations: pages then change at once."""
    try:
        on = ctypes.c_int(1)
        ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)
        return bool(on.value)
    except (AttributeError, OSError):
        return True


class Fader:
    """One channel, or the same channel of every cell moved together. Drawn by its bank."""

    def __init__(self, bank: "FaderBank", index: int, channels: list):
        self.bank, self.index, self.channels = bank, index, channels
        self.ch = channels[0]
        self.section = section_of(self.ch)
        self.value = self.live = None
        self.text = ""
        self.bands = None
        self.blocks = []      # of each range: (top, bottom, its colour when in use, label item, width of its stripe)
        self.picture = None
        self.lit = None
        self.colour = None

    @property
    def title(self):
        if len(self.channels) > 1:
            return f"{group_label(self.ch.name)} (all {len(self.channels)} cells)"
        return f"{self.ch.offset} {self.ch.name}"

    # --- value <-> position -------------------------------------------------------------

    def y_of(self, value):
        b = self.bank
        value = max(0, min(255, value))
        if self.bands:
            for s, e, y0, y1, _r in self.bands:
                if value <= e:
                    return y1 - (max(value, s) - s + 0.5) / (e - s + 1) * (y1 - y0)
        return b.top + (255 - value) * (b.bottom - b.top) / 255

    def value_at(self, y):
        b = self.bank
        if self.bands:
            if y >= self.bands[0][3]:
                return 0
            for s, e, y0, y1, _r in self.bands:
                if y0 <= y <= y1:
                    return min(e, s + int((y1 - y) / max(y1 - y0, 1e-6) * (e - s + 1)))
            return 255
        return max(0, min(255, round(255 - (y - b.top) * 255 / (b.bottom - b.top))))

    def set(self, value):
        value = max(0, min(255, int(value)))
        self.bank.on_set(self, value)
        self.show(value)

    # --- drawing ------------------------------------------------------------------------

    def draw(self):
        b, c, s = self.bank, self.bank.canvas, self.bank.scale
        gap = b.gap
        self.x0, self.x1 = x0, x1 = round(self.index * b.width + gap), round((self.index + 1) * b.width - gap)
        family = theme.SECTION[self.section]
        if self.ch.cell % 2 and len(self.channels) == 1:  # every other cell on a lighter ground
            c.create_rectangle(x0 - gap, 0, x1 + gap, b.height, fill=theme.PANEL, width=0)
        c.create_rectangle(x0, 0, x1, round(4 * s), fill=family, width=0)
        number = str(self.ch.offset) + ("+" if len(self.channels) > 1 else "")
        c.create_text(x0, round(7 * s), anchor="nw", text=number, fill=theme.TEXT, font=theme.SMALL_HEAD)
        name = group_label(self.ch.name) if len(self.channels) > 1 else self.ch.name
        room = x1 - x0
        if b.width >= WIDE * s:
            c.create_text(x0, round(23 * s), anchor="nw", fill=theme.TEXT, font=theme.SMALL_HEAD,
                          text=b.lines(name, theme.SMALL_HEAD, room, 2))
        else:  # narrow: the name is written upwards, where there is room for all of it
            lines = max(1, min(3, round(room / b.line_h)))
            c.create_text(x0, b.top - round(5 * s), anchor="nw", angle=90, fill=theme.TEXT, font=theme.SMALL,
                          text=b.lines(name, theme.SMALL, b.top - round(29 * s), lines))
        c.create_rectangle(x0, b.top - 1, x1, b.bottom + 1, fill=theme.FIELD, outline=theme.BORDER)
        self.light_colours = light_colours(self.ch)
        self.bands, self.blocks, self.fill = None, [], None
        if self.light_colours:
            self._draw_gradient()
        elif self.ch.ranges:
            self._draw_bands(family)
        else:
            self._draw_level(family)
        edge = max(1, round((2 if self.light_colours else 1) * s))  # stands out on white and on its own colour
        self.live_line = c.create_rectangle(0, 0, 0, 0, fill=theme.INFO, outline=theme.BG, width=edge, state="hidden")
        self.live_tip = c.create_polygon(0, 0, 0, 0, 0, 0, fill=theme.INFO, outline=theme.BG, state="hidden")
        self.cap = c.create_rectangle(0, 0, 0, 0, fill=theme.WHITE, outline=theme.BG, width=edge)
        self.box = c.create_rectangle(x0, b.bottom + round(6 * s), x1, b.bottom + round(27 * s), fill=theme.FIELD,
                                      outline=theme.BORDER)
        self.number = c.create_text((x0 + x1) / 2, b.bottom + round(16.5 * s), fill=theme.TEXT,
                                    font=theme.NUMBERS if b.width >= 34 * s else (theme.MONO, 9))
        self.desc = c.create_text(x0, b.bottom + round(31 * s), anchor="nw", fill=theme.MUTED, font=theme.SMALL)
        self.value = self.live = self.lit = None
        self.show(*self.bank.value_of(self))

    def _draw_bands(self, family):
        """The ranges as one picture (hundreds of separate blocks would make the bank slide in jerks), one block on
        top that lights up the range in use, and the labels that have room to say something."""
        b, c, s = self.bank, self.bank.canvas, self.bank.scale
        x0, x1 = self.x0 + 1, self.x1
        self.bands = band_layout(self.ch.ranges, b.top, b.bottom - b.top, 15 * s)
        stripe = max(3, round((6 if b.width >= WIDE * s else 4) * s))
        self.picture = tk.PhotoImage(master=c, width=x1 - x0, height=b.bottom - b.top + 1)
        self.picture.put(theme.FIELD, to=(0, 0, x1 - x0, b.bottom - b.top + 1))
        c.create_image(x0, b.top, anchor="nw", image=self.picture)
        self.light = c.create_rectangle(0, 0, 0, 0, width=0, state="hidden")
        tx = x0 + stripe + round(4 * s)
        room = x1 - tx - 2
        line_h = b.line_h
        cut = Counter(b.fit(r.label, theme.SMALL, room) for *_, r in self.bands if r is not None)
        self.blocks, last, odd, before = [], None, 0, None
        for _s, _e, y0, y1, r in self.bands:
            if r is None:
                self.blocks.append(None)
                continue
            odd ^= 1
            kind = range_kind(r.action)
            colour = theme.RANGE.get(kind) or (slot_colour(r.label) if self.ch.role == "color_wheel" else None)
            normal = mix(theme.FIELD, colour or theme.MUTED, 0.24 if kind else 0.13 if odd else 0.2)
            lit = mix(theme.FIELD, colour if kind else family, 0.5)
            top, bottom = round(y0 - b.top), round(y1 - b.top)
            if bottom - top > 2:
                top += 1  # a dark line between blocks
            if bottom > top:
                self.picture.put(normal, to=(0, top, x1 - x0, bottom))
                if colour:
                    self.picture.put(colour, to=(0, top, min(stripe, x1 - x0), bottom))
            label, mid = None, (y0 + y1) / 2
            if y1 - y0 >= 0.8 * line_h and (last is None or last - mid >= 0.9 * line_h):
                lines = 1 + (y1 - y0 >= 2.4 * line_h)
                text = b.lines(r.label, theme.SMALL, room, lines)
                if lines == 1 and text != r.label and cut[text] > 1:
                    text = b.last_words(r.label, theme.SMALL, room) or text  # they start the same: show where they differ
                if "…" in text and len(text) < (4 if colour else 7):  # a stump says nothing; for a range kind its
                    text = RANGE_LETTERS.get(kind, "")                # letter does, so colour isn't the only sign
                if text and text != before:
                    label = c.create_text(tx, mid, anchor="w", text=text, fill=theme.SOFT, font=theme.SMALL)
                    last = mid - line_h / 2 * text.count("\n")
                before = text
            self.blocks.append((top + b.top, bottom + b.top, lit, label, stripe if colour else 0))

    def _draw_gradient(self):
        """The whole fader in the light it gives, whatever its value: the cap says where on it we are."""
        b, c = self.bank, self.bank.canvas
        x0, width, height = self.x0 + 1, self.x1 - self.x0 - 1, b.bottom - b.top + 1
        self.picture = b.gradient(tuple(self.light_colours), width, height)
        c.create_image(x0, b.top, anchor="nw", image=self.picture)
        self._draw_ticks(lambda part: theme.BG if luminance(blend(self.light_colours, 1 - part)) > 0.18 else theme.SOFT)

    def _draw_ticks(self, colour):
        b = self.bank
        for part in (0.25, 0.5, 0.75):
            y = b.top + (b.bottom - b.top) * part
            length = (self.x1 - self.x0) * (0.5 if part == 0.5 else 0.25)
            b.canvas.create_line(self.x1 - length, y, self.x1, y, fill=colour(part))

    def _draw_level(self, family):
        b, c = self.bank, self.bank.canvas
        self.centred = self.ch.role in ("pan", "tilt") and not self.ch.fine_of
        self.colour = mix(theme.FIELD, family, 0.45 if self.ch.fine_of else 0.88)  # fine halves are dimmer
        self.fill = c.create_rectangle(0, 0, 0, 0, fill=self.colour, width=0)
        self._draw_ticks(lambda part: theme.OFF)

    def show(self, value, live=None):
        """Puts the cap at the fader's value and the blue line at what a cue is sending."""
        if live == value:
            live = None
        if value == self.value and live == self.live:
            return
        b, c, s = self.bank, self.bank.canvas, self.bank.scale
        x0, x1 = self.x0, self.x1
        self.value, self.live = value, live
        y, half = self.y_of(value), max(2, round((3.5 if self.light_colours else 2.5) * s))
        c.coords(self.cap, x0 - b.gap + 1, y - half, x1 + b.gap - 1, y + half)
        shown = value if live is None else live
        if live is None:
            c.itemconfigure(self.live_line, state="hidden")
            c.itemconfigure(self.live_tip, state="hidden")
        else:
            ly, t = self.y_of(live), min(6 * s, b.width / 5)
            c.coords(self.live_line, x0, ly - half, x1, ly + half)
            c.coords(self.live_tip, x0 - 1, ly - t, x0 - 1, ly + t, x0 - 1 + 1.3 * t, ly)
            c.itemconfigure(self.live_line, state="normal")
            c.itemconfigure(self.live_tip, state="normal")
        if self.bands:
            lit = next((i for i, band in enumerate(self.bands) if shown <= band[1]), None)
            if lit != self.lit:
                for i, colour in ((self.lit, theme.SOFT), (lit, theme.TEXT)):
                    if i is not None and self.blocks[i] and self.blocks[i][3]:
                        c.itemconfigure(self.blocks[i][3], fill=colour)
                if lit is not None and self.blocks[lit]:
                    top, bottom, bright, _label, stripe = self.blocks[lit]
                    c.coords(self.light, x0 + 1 + stripe, top, x1, bottom)
                    c.itemconfigure(self.light, fill=bright, state="normal")
                else:
                    c.itemconfigure(self.light, state="hidden")
                self.lit = lit
        elif self.fill:
            base = self.y_of(127.5) if self.centred else b.bottom
            fy = self.y_of(shown)
            c.coords(self.fill, x0 + 1, min(fy, base), x1, max(fy, base))
        r = self.ch.range_at(shown) if self.light_colours else None
        self.text = (fp.generic_description(self.ch, shown) if r and r.end - r.start > 127  # "37%", not "Red"
                     else self.ch.describe(shown))
        colour = theme.INFO if live is not None else theme.TEXT if shown or not self.light_colours else theme.MUTED
        c.itemconfigure(self.number, text=str(shown), fill=colour)
        c.itemconfigure(self.desc, text=b.lines(self.text, theme.SMALL, x1 - x0, 2),
                        fill=theme.SOFT if live is None else theme.INFO)


def typed_value(text):
    """What someone typed on a fader as a DMX value: "128" or "50%". None if it is neither."""
    m = re.fullmatch(r"([0-9]+)\s*(%?)", text.strip())
    if not m:
        return None
    return min(255, (int(m[1]) * 255 + 50) // 100 if m[2] else int(m[1]))


class FaderBank:
    """The canvas with the faders, and under it the page keys and how many faders a page holds."""

    def __init__(self, parent, scale, on_set, value_of, on_hint, on_menu, on_edit, per_page=MOST,
                 on_drawn=lambda: None):
        self.scale, self.on_set, self.value_of = scale, on_set, value_of
        self.on_hint, self.on_menu, self.on_edit, self.on_drawn = on_hint, on_menu, on_edit, on_drawn
        self.faders: list[Fader] = []
        self.groups = []
        self.empty_text = ""
        self.width = self.height = 1
        self.top, self.bottom, self.gap = 0, 1, 1
        self.x = 0.0                     # left edge of what is on screen, in canvas pixels
        self.size = None
        self.selected = None
        self.grabbed = None
        self.entry = None
        self._slide = self._relayout = self._settle = None
        self._fonts, self._fitted, self._gradients = {}, {}, {}
        self.line_h = self._font(theme.SMALL).metrics("linespace")

        self.frame = ttk.Frame(parent)
        bar = self.bar = ttk.Frame(self.frame)
        bar.pack(side="bottom", fill="x", pady=(6, 0))
        self.per_page = tk.IntVar(value=per_page if per_page in PAGE_SIZES else MOST)
        for n in reversed(PAGE_SIZES):
            ttk.Radiobutton(bar, text=str(n), value=n, variable=self.per_page, style="Page24.Toolbutton",
                            command=self.rebuild).pack(side="right", padx=(2, 0))
        ttk.Label(bar, text="Faders per page", style="Muted.TLabel", font=theme.LABEL).pack(side="right", padx=(12, 6))
        self.page_bar = ttk.Frame(bar)
        self.page_bar.pack(side="left")
        self.page_keys = []
        self.page_var = tk.IntVar(value=0)
        self.page_label = None
        self.scroll = ttk.Scrollbar(self.frame, orient="horizontal", command=self._scrollbar)
        self.canvas = c = tk.Canvas(self.frame, highlightthickness=0, bg=theme.BG, takefocus=True, width=200,
                                    height=200, xscrollincrement=1)
        c.pack(side="top", fill="both", expand=True)
        c.bind("<Configure>", self._resized)
        c.bind("<Button-1>", self._press)
        c.bind("<B1-Motion>", self._drag)
        c.bind("<ButtonRelease-1>", self._release)
        c.bind("<Double-1>", self._double)
        c.bind("<Button-3>", self._menu)
        c.bind("<MouseWheel>", self._wheel)
        c.bind("<Motion>", self._hover)
        c.bind("<Leave>", lambda e: self._no_hover())
        c.bind("<FocusIn>", lambda e: self._focus(True))
        c.bind("<FocusOut>", lambda e: self._focus(False))
        for key, step in (("Up", 1), ("Down", -1), ("Shift-Up", 10), ("Shift-Down", -10)):
            c.bind(f"<{key}>", lambda e, n=step: self._nudge(n))
        for key, step in (("Left", -1), ("Right", 1)):
            c.bind(f"<{key}>", lambda e, n=step: self._move_selection(n))
        c.bind("<Prior>", lambda e: self.turn_page(-1))
        c.bind("<Next>", lambda e: self.turn_page(1))
        c.bind("<Return>", lambda e: self.type_value(self.selected))
        c.bind("<Key>", self._key)

    def gradient(self, colours, width, height):
        """A picture of the colours from bottom to top; faders of the same colour and size share one."""
        key = (colours, width, height)
        if key not in self._gradients:
            picture = self._gradients[key] = tk.PhotoImage(master=self.canvas, width=width, height=height)
            rows = " ".join("{%s}" % blend(colours, 1 - y / (height - 1)) for y in range(height))
            picture.put(rows, to=(0, 0, width, height))
        return self._gradients[key]

    # --- text that fits --------------------------------------------------------------------

    def _font(self, spec):
        if spec not in self._fonts:
            self._fonts[spec] = tkfont.Font(font=spec)
        return self._fonts[spec]

    def fit(self, text, font, px):
        key = (text, font, int(px))
        if key not in self._fitted:
            measure, out = self._font(font).measure, text
            if measure(text) > px:
                low, high = 0, len(text)
                while low < high:
                    mid = (low + high + 1) // 2
                    low, high = (mid, high) if measure(text[:mid].rstrip() + "…") <= px else (low, mid - 1)
                out = text[:low].rstrip() + "…" if low else ""
            self._fitted[key] = out
        return self._fitted[key]

    def last_words(self, text, font, px):
        """As many whole words from the end as fit ("LED frequency 900Hz (hold 3 s)" -> "900Hz")."""
        words = re.sub(r"\s*\([^()]*\)$", "", text).split(" ")
        while words and self._font(font).measure(" ".join(words)) > px:
            words.pop(0)
        return " ".join(words)

    def lines(self, text, font, px, most):
        """The text on at most `most` lines, broken at spaces, the last one cut to fit."""
        if most < 2 or self._font(font).measure(text) <= px:
            return self.fit(text, font, px)
        words, first = text.split(" "), ""
        while words and self._font(font).measure(f"{first} {words[0]}".strip()) <= px:
            first = f"{first} {words.pop(0)}".strip()
        if not first:
            return self.fit(text, font, px)
        return first + "\n" + self.lines(" ".join(words), font, px, most - 1)

    # --- building --------------------------------------------------------------------------

    def set_groups(self, groups, empty_text="", stay=False):
        """New faders: one per group of channels. stay: about the same ones as before, so stay on this page."""
        self.groups, self.empty_text = groups, empty_text
        self.selected = None
        if not stay:
            self.x = 0.0
        self.rebuild()

    def rebuild(self):
        """Draws every fader at the size that fits now. What was the first fader on screen stays the first."""
        self._relayout = None
        self._stop_slide()
        self._close_entry()
        c, s = self.canvas, self.scale
        area, height = self.size or (max(c.winfo_width(), 1), max(c.winfo_height(), 1))
        area = max(area, round(MOST * 12 * s))  # a window not on screen yet has no width
        first = round(self.x / self.width) if self.faders else 0
        selected = self.selected.index if self.selected else None
        self.grabbed = None
        c.delete("all")
        self._fitted.clear()
        self._gradients.clear()
        self.faders = [Fader(self, i, channels) for i, channels in enumerate(self.groups)]
        n = len(self.faders)
        self.width = fader_width(area, n, self.per_page.get(), WIDEST * s)
        self.gap = max(1.5, min(4 * s, self.width * 0.06))
        self.height = height
        self.top = round((62 if self.width >= WIDE * s else 104) * s)
        self.bottom = max(self.top + round(80 * s), height - round(62 * s))
        for fader in self.faders:
            fader.draw()
        if not n and self.empty_text:
            c.create_text(round(4 * s), round(20 * s), anchor="nw", text=self.empty_text, fill=theme.MUTED,
                          font=theme.BODY)
        self.ring = c.create_rectangle(0, 0, 0, 0, outline=theme.WHITE, width=max(1, round(s)), state="hidden")
        self.tip_box = c.create_rectangle(0, 0, 0, 0, fill=theme.SELECT, outline=theme.MUTED, state="hidden")
        self.tip = c.create_text(0, 0, anchor="w", fill=theme.TEXT, font=theme.LABEL, state="hidden")
        c.configure(scrollregion=(0, 0, max(self.total, area), height))
        self._build_pages()
        self.x = self._limit(first * self.width)
        self._look()
        if selected is not None and selected < n:
            self.select(self.faders[selected])
        self.on_drawn()

    @property
    def total(self):
        return self.width * len(self.faders)

    @property
    def on_screen(self):
        """How many faders a page shows."""
        return min(self.per_page.get(), len(self.faders))

    @property
    def pages(self):
        return -(-len(self.faders) // self.per_page.get()) if self.faders else 0

    @property
    def page(self):
        """The page on screen; the last one also when it is filled up with faders of the page before."""
        if self.x >= self._limit(1e9) - 1:
            return max(0, self.pages - 1)
        return round(self.x / (self.width * self.per_page.get()))

    def visible(self):
        """The faders at least half on screen."""
        area = self.width * self.on_screen
        return [f for f in self.faders if self.x <= (f.index + 0.5) * self.width <= self.x + area]

    def _build_pages(self):
        for child in self.page_bar.winfo_children():
            child.destroy()
        self.page_keys, self.page_label = [], None
        many = self.pages > 1
        if many != bool(self.scroll.winfo_manager()):
            if many:
                self.scroll.pack(side="bottom", fill="x", pady=(2, 0))
                self.bar.pack_forget()
                self.bar.pack(side="bottom", fill="x", pady=(6, 0), before=self.scroll)
            else:
                self.scroll.pack_forget()
        if not many:
            return
        ttk.Button(self.page_bar, text="◀", width=3, style="Turn.TButton",
                   command=lambda: self.turn_page(-1)).pack(side="left")
        size = self.per_page.get()
        if self.pages <= 6:
            for page in range(self.pages):
                part = self.faders[page * size:(page + 1) * size]
                key = ttk.Radiobutton(self.page_bar, value=page, variable=self.page_var, style="Page24.Toolbutton",
                                      text=f"{part[0].ch.offset}–{part[-1].channels[-1].offset}",
                                      command=lambda p=page: self.show_page(p))
                key.pack(side="left", padx=(2, 0))
                self.page_keys.append(key)
        else:
            self.page_label = ttk.Label(self.page_bar, width=14, anchor="center")
            self.page_label.pack(side="left")
        ttk.Button(self.page_bar, text="▶", width=3, style="Turn.TButton",
                   command=lambda: self.turn_page(1)).pack(side="left", padx=(2, 0))

    def _resized(self, e):
        if (e.width, e.height) != self.size:
            self.size = (e.width, e.height)
            if self._relayout:
                self.canvas.after_cancel(self._relayout)
            self._relayout = self.canvas.after(60, self.rebuild)

    # --- moving along the bank ---------------------------------------------------------------

    def _limit(self, x):
        return max(0.0, min(x, self.total - self.width * self.on_screen))

    def _look(self):
        """Moves the canvas to self.x."""
        span = max(self.total, self.size[0] if self.size else 1, 1)
        self.canvas.xview_moveto(round(self.x) / span)
        if self.pages > 1:
            self.scroll.set(self.x / self.total, (self.x + self.width * self.on_screen) / self.total)
            target = self._slide[1] if self._slide else self.x
            page = self.pages - 1 if target >= self._limit(1e9) - 1 else \
                round(target / (self.width * self.per_page.get()))
            if self.page_var.get() != page:
                self.page_var.set(page)
            if self.page_label:
                self.page_label.configure(text=f"Page {page + 1} of {self.pages}")

    def slide_to(self, x, now=False):
        """Glides there: fast at first, soft at the end. A new target mid-way carries on from where it is."""
        x = self._limit(round(x / self.width) * self.width)
        self._close_entry()
        self._hide_tip()
        if now or not animations_on() or abs(x - self.x) < 1:
            self._stop_slide()
            self.x = x
            self._look()
            return
        running = self._slide
        self._slide = (self.x, x, time.perf_counter())
        if not running:
            self._step()

    def _step(self):
        if not self._slide:
            return
        start, target, began = self._slide
        part = min(1.0, (time.perf_counter() - began) / SLIDE)
        self.x = start + (target - start) * (1 - (1 - part) ** 3)
        if part >= 1:
            self.x, self._slide = target, None
        self._look()
        if self._slide:
            self.canvas.after(1, self._step)  # as often as the screen can be drawn

    def _stop_slide(self):
        self._slide = None

    def show_page(self, page, now=False):
        self.slide_to(page * self.per_page.get() * self.width, now)

    def turn_page(self, step):
        """The next or previous page. Pressed again while sliding, it goes one further."""
        target = self._slide[1] if self._slide else self.x
        self.slide_to(target + step * self.per_page.get() * self.width)
        return "break"

    def _scrollbar(self, action, amount, unit=None):
        if action == "moveto":  # follows the hand, then settles on a whole fader
            self._stop_slide()
            self._hide_tip()
            self._close_entry()
            self.x = self._limit(float(amount) * self.total)
            self._look()
            if self._settle:
                self.canvas.after_cancel(self._settle)
            self._settle = self.canvas.after(180, self._settle_down)
        elif unit == "pages":
            self.turn_page(int(amount))
        else:
            self.slide_to((self._slide[1] if self._slide else self.x) + int(amount) * self.width)

    def _settle_down(self):
        self._settle = None
        self.slide_to(self.x)

    # --- mouse and keys ----------------------------------------------------------------------

    def fader_at(self, x):
        i = int((x + round(self.x)) // self.width)
        return self.faders[i] if 0 <= i < len(self.faders) else None

    def _in_well(self, y):
        return self.top - 4 <= y <= self.bottom + 4

    def _press(self, e):
        self.canvas.focus_set()
        fader = self.fader_at(e.x)
        if fader is None:
            return
        self.select(fader)
        if self._in_well(e.y):
            self.grabbed = fader
            self._drag(e)
        elif e.y > self.bottom + 4:
            if e.y <= self.bottom + 28 * self.scale:
                self.type_value(fader)
            else:
                self.on_menu(fader, e)

    def _drag(self, e):
        if self.grabbed:  # it stays with the fader it took hold of, wherever the mouse goes
            self.grabbed.set(self.grabbed.value_at(e.y))
            self._show_tip(self.grabbed, e.y)

    def _release(self, _e):
        self.grabbed = None

    def _double(self, e):
        fader = self.fader_at(e.x)
        if fader and e.y < self.top - 4:
            self.on_edit(fader)
        else:
            self._press(e)  # two quick clicks on a fader are two clicks

    def _menu(self, e):
        fader = self.fader_at(e.x)
        if fader:
            self.select(fader)
            self.on_menu(fader, e)

    def _wheel(self, e):
        """On a fader: its value. Anywhere else, or with Shift: along the bank."""
        up = 1 if e.delta > 0 else -1
        fader = self.fader_at(e.x)
        if fader and self._in_well(e.y) and not e.state & 0x0001:
            if not self._slide:
                fader.set(fader.value + up * (10 if e.state & 0x0004 else 1))
                self._show_tip(fader, e.y, fader.value)
            return
        if self.pages > 1:
            target = self._slide[1] if self._slide else self.x
            self.slide_to(target - up * max(1, self.on_screen // 4) * self.width)

    def _hover(self, e):
        fader = self.fader_at(e.x)
        if self._slide or fader is None:
            self._no_hover()
        elif self._in_well(e.y):
            self._show_tip(fader, e.y)
        else:
            self._hide_tip()
            self.on_hint(fader, None)

    def _no_hover(self):
        if not self.grabbed:
            self._hide_tip()
            self.on_hint(None, None)

    def _show_tip(self, fader, y, value=None):
        """What the value under the mouse does, in full, beside the fader."""
        c, s = self.canvas, self.scale
        v = fader.value_at(y) if value is None else value
        self.on_hint(fader, v)
        c.itemconfigure(self.tip, text=f"{v}  {fader.ch.describe(v)}", state="normal")
        left, right = round(self.x), round(self.x) + (self.size[0] if self.size else 1)
        pad = round(6 * s)
        y = max(self.top, min(self.bottom, y))
        c.coords(self.tip, 0, y)
        x0, y0, x1, y1 = c.bbox(self.tip)
        x = fader.x1 + 3 * pad
        if x + x1 - x0 + pad > right:
            x = max(left + pad, fader.x0 - 3 * pad - (x1 - x0))
        c.coords(self.tip, x, y)
        c.coords(self.tip_box, x - pad, y0 - pad / 2, x + x1 - x0 + pad, y1 + pad / 2)
        c.itemconfigure(self.tip_box, state="normal")
        c.tag_raise(self.tip_box)
        c.tag_raise(self.tip)

    def _hide_tip(self):
        if self.faders:
            self.canvas.itemconfigure(self.tip, state="hidden")
            self.canvas.itemconfigure(self.tip_box, state="hidden")

    def select(self, fader):
        self.selected = fader
        self._focus(self.canvas.focus_get() is self.canvas)

    def _focus(self, on):
        if on and self.selected is None and self.visible():
            self.selected = self.visible()[0]
        f, c = self.selected, self.canvas
        if f is None or not on:
            c.itemconfigure(self.ring, state="hidden")
            return
        c.coords(self.ring, f.x0 - self.gap + 1, 1, f.x1 + self.gap - 1, self.height - 2)
        c.itemconfigure(self.ring, state="normal")

    def _nudge(self, step):
        if self.selected:
            self.selected.set(self.selected.value + step)
            self.on_hint(self.selected, self.selected.value)
        return "break"

    def _move_selection(self, step):
        if self.faders:
            i = (self.selected.index if self.selected else -1) + step
            self.select(self.faders[max(0, min(len(self.faders) - 1, i))])
            self.bring_in(self.selected)
            self.on_hint(self.selected, self.selected.value)
        return "break"

    def bring_in(self, fader):
        left = fader.index * self.width
        x = self._slide[1] if self._slide else self.x
        if left < x - 1:
            self.slide_to(left)
        elif left + self.width > x + self.on_screen * self.width + 1:
            self.slide_to(left - (self.on_screen - 1) * self.width)

    def _key(self, e):
        if e.char.isdigit() and self.selected and not e.state & 0x0004:
            self.type_value(self.selected, e.char)

    # --- typing a value ------------------------------------------------------------------------

    def type_value(self, fader, start=""):
        if fader is None:
            return
        self._close_entry()
        c, s = self.canvas, self.scale
        entry = tk.Entry(c, font=theme.NUMBERS, justify="center", bg=theme.FIELD, fg=theme.TEXT, relief="flat",
                         insertbackground=theme.TEXT, highlightthickness=1, highlightbackground=theme.WHITE,
                         highlightcolor=theme.WHITE)
        entry.insert(0, start or str(fader.value))
        if not start:
            entry.selection_range(0, "end")
        width = max(fader.x1 - fader.x0, round(40 * s))
        x = max(round(self.x), min((fader.x0 + fader.x1 - width) // 2, round(self.x + self.size[0]) - width))
        item = c.create_window(x, self.bottom + round(6 * s), anchor="nw", window=entry, width=width,
                               height=round(22 * s))
        self.entry = (entry, item)

        def done(keep, step=0):
            if self.entry is None or self.entry[0] is not entry:
                return
            value = typed_value(entry.get())
            self._close_entry()
            if keep and value is not None:
                fader.set(value)
            if step:
                self._move_selection(step)
                self.type_value(self.selected)
            else:
                self.canvas.focus_set()

        entry.bind("<Return>", lambda e: done(True))
        entry.bind("<Tab>", lambda e: (done(True, 1), "break")[1])
        entry.bind("<Shift-Tab>", lambda e: (done(True, -1), "break")[1])
        entry.bind("<Escape>", lambda e: done(False))
        entry.bind("<FocusOut>", lambda e: done(True))
        entry.focus_set()

    def _close_entry(self):
        if self.entry:
            (entry, item), self.entry = self.entry, None
            self.canvas.delete(item)
            entry.destroy()
