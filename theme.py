"""The look of the whole window (ttk 'clam' recoloured, plus the plain tk widgets).

Black, white and grey, like the PT icon. Outside the faders, colour only ever means state: LIVE = DMX is going out, OK / WARN / BAD =
a fixture's condition, INFO = a value you changed. The white key is the next thing to press.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

BG = "#0f1011"          # window
PANEL = "#1a1c1e"       # bars and side panels
KEY = "#2a2d30"         # buttons
KEY_HOVER = "#3a3e42"
FIELD = "#08090a"       # entries, tables, fader wells
BORDER = "#3d4146"
TEXT = "#f2f3f4"
MUTED = "#a4a9af"       # labels and secondary text
OFF = "#747a81"         # disabled text
WHITE = "#ffffff"       # the selected view or section, and the primary key (text on it is BG)
SELECT = "#34393e"      # selected table row
LIVE = "#ff5a1f"        # DMX is going out; nothing else uses it (text on it is BG)
OK = "#4cc46a"
WARN = "#f2b134"
BAD = "#ff6b6b"
INFO = "#7ab8ff"
SOFT = "#d3d6d9"        # labels inside the faders

# The faders are the one place where colour also tells things apart (see faders.py); never LIVE's orange.
SECTION = {"Intensity": "#f4f1e6", "Colour": "#ff78c4", "Position": "#b9d631", "Beam": "#35d0c8",
           "Effects": "#b18cff", "Control": "#8b939b"}
RANGE = {"open": "#35b24a", "closed": "#5d6369", "strobe": "#f0b400", "spin": "#5b8def", "lamp": "#c79a6b",
         "reset": "#e5484d"}

FONT = "Segoe UI"
SEMI = "Segoe UI Semibold"
MONO = "Consolas"
BODY = (FONT, 10)
LABEL = (FONT, 9)
SMALL = (FONT, 8)        # on the faders
SMALL_HEAD = (SEMI, 9)
KEY_FONT = (SEMI, 11)
TITLE = (SEMI, 15)
COUNT = (SEMI, 22)
NUMBERS = (MONO, 10)


def scale_of(widget) -> float:
    """Windows display scaling (1.0 at 100%)."""
    return max(1.0, widget.winfo_fpixels("1i") / 96)


def apply(root: tk.Tk):
    s = scale_of(root)

    def px(*values):
        return tuple(round(v * s) for v in values)

    root.configure(bg=BG)
    for pattern, value in [("*Background", BG), ("*Foreground", TEXT), ("*background", BG),
                           ("*foreground", TEXT), ("*selectBackground", SELECT), ("*selectForeground", TEXT),
                           ("*insertBackground", TEXT), ("*highlightBackground", BG), ("*highlightColor", WHITE),
                           ("*activeBackground", KEY_HOVER), ("*activeForeground", TEXT),
                           ("*Listbox.background", FIELD), ("*Text.background", FIELD), ("*Canvas.background", BG),
                           ("*Menu.background", PANEL), ("*Menu.relief", "flat"),
                           ("*TCombobox*Listbox.background", FIELD), ("*TCombobox*Listbox.foreground", TEXT),
                           ("*TCombobox*Listbox.selectBackground", SELECT), ("*TCombobox*Listbox.font", BODY)]:
        root.option_add(pattern, value)

    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=BG, foreground=TEXT, fieldbackground=FIELD, bordercolor=BORDER,
                    darkcolor=KEY, lightcolor=KEY, troughcolor=FIELD, focuscolor=WHITE,
                    selectbackground=SELECT, selectforeground=TEXT, insertcolor=TEXT, arrowcolor=TEXT, font=BODY)
    style.map(".", foreground=[("disabled", OFF)], background=[("disabled", BG)])

    style.configure("TFrame", background=BG)
    style.configure("Panel.TFrame", background=PANEL)
    style.configure("TLabel", background=BG, foreground=TEXT)
    style.configure("Muted.TLabel", foreground=MUTED)
    style.configure("Warn.TLabel", foreground=WARN)
    style.configure("Title.TLabel", font=TITLE)
    style.configure("Head.TLabel", font=(SEMI, 10))
    style.configure("Number.TLabel", font=NUMBERS)
    style.configure("Panel.TLabel", background=PANEL)
    style.configure("PanelMuted.TLabel", background=PANEL, foreground=MUTED)
    style.configure("PanelHead.TLabel", background=PANEL, font=(SEMI, 10))
    style.configure("TLabelframe", background=BG, bordercolor=BORDER)
    style.configure("TLabelframe.Label", background=BG, foreground=MUTED)

    def key(name, bg, fg, hover, font=KEY_FONT, padding=(16, 7), edge=BORDER, focus=WHITE, **kw):
        style.configure(name, background=bg, foreground=fg, bordercolor=edge, darkcolor=bg, lightcolor=bg,
                        focuscolor=focus, font=font, padding=px(*padding), anchor="center", **kw)
        style.map(name,
                  background=[("disabled", PANEL), ("pressed", SELECT if fg != BG else MUTED), ("active", hover)],
                  foreground=[("disabled", OFF)],
                  darkcolor=[("disabled", PANEL), ("active", hover)], lightcolor=[("disabled", PANEL), ("active", hover)],
                  bordercolor=[("disabled", BORDER), ("focus", WHITE)])

    key("TButton", KEY, TEXT, KEY_HOVER, font=(SEMI, 10), padding=(12, 6))
    style.configure("TButton", width=-6)
    key("Big.TButton", KEY, TEXT, KEY_HOVER, padding=(20, 10))
    key("Primary.TButton", WHITE, BG, "#dfe2e5", padding=(24, 10), edge=WHITE, focus=BG)
    key("Live.TButton", LIVE, BG, "#ff7a49", padding=(24, 10), edge=LIVE, focus=BG)
    key("Problem.TButton", BAD, BG, "#ff8a8a", padding=(24, 10), edge=BAD, focus=BG)
    key("Cue.TButton", KEY, TEXT, KEY_HOVER, font=(SEMI, 10), padding=(10, 10))
    key("CueSmall.TButton", KEY, TEXT, KEY_HOVER, font=(SEMI, 9), padding=(8, 2))  # on a short window
    key("Turn.TButton", KEY, TEXT, KEY_HOVER, font=(SEMI, 9), padding=(4, 3))
    style.configure("Cue.TButton", anchor="w")
    style.configure("CueSmall.TButton", anchor="w")
    key("Link.TButton", PANEL, MUTED, PANEL, font=LABEL, padding=(8, 2), edge=PANEL)
    style.map("Link.TButton", foreground=[("active", TEXT)])

    # keys that stay lit: views, channel sections, settings pages
    for name, bg, font, padding, anchor in [
            ("View.Toolbutton", PANEL, KEY_FONT, (24, 10), "center"),
            ("Section.Toolbutton", KEY, KEY_FONT, (12, 7), "center"),
            ("Page24.Toolbutton", KEY, (SEMI, 9), (10, 4), "center"),  # pages of faders
            ("Page.Toolbutton", PANEL, (SEMI, 10), (16, 10), "w")]:
        style.configure(name, background=bg, foreground=TEXT, bordercolor=bg, darkcolor=bg, lightcolor=bg,
                        focuscolor=WHITE, padding=px(*padding), font=font, anchor=anchor)
        style.map(name, background=[("selected", WHITE), ("active", KEY_HOVER)],
                  foreground=[("selected", BG), ("disabled", OFF)],
                  bordercolor=[("focus", WHITE)], focuscolor=[("selected", BG)],
                  darkcolor=[("selected", WHITE)], lightcolor=[("selected", WHITE)])

    style.configure("TMenubutton", background=KEY, foreground=TEXT, arrowcolor=TEXT, bordercolor=BORDER,
                    padding=px(2, 1))
    style.map("TMenubutton", background=[("active", KEY_HOVER)])
    for widget in ("TEntry", "TSpinbox", "TCombobox"):
        style.configure(widget, fieldbackground=FIELD, foreground=TEXT, background=KEY, arrowcolor=TEXT,
                        bordercolor=BORDER, insertcolor=TEXT, padding=px(6, 5))
        style.map(widget, fieldbackground=[("disabled", BG), ("readonly", FIELD)],
                  foreground=[("disabled", OFF)], selectbackground=[("readonly", FIELD)],
                  selectforeground=[("readonly", TEXT)], bordercolor=[("focus", WHITE)],
                  arrowcolor=[("disabled", OFF)])
    for name, bg in (("TCheckbutton", BG), ("Panel.TCheckbutton", PANEL)):
        style.configure(name, background=bg, foreground=TEXT, indicatorbackground=FIELD, indicatorforeground=BG,
                        upperbordercolor=MUTED, lowerbordercolor=MUTED, indicatorsize=round(14 * s),
                        indicatormargin=px(2, 2, 8, 2), focuscolor=WHITE)
        style.map(name, background=[("active", bg), ("disabled", bg)], foreground=[("disabled", OFF)],
                  indicatorbackground=[("disabled", bg), ("selected", WHITE), ("pressed", SELECT)])
    style.configure("Treeview", background=FIELD, fieldbackground=FIELD, foreground=TEXT, bordercolor=BORDER,
                    rowheight=round(32 * s), font=BODY)
    style.map("Treeview", background=[("selected", SELECT)], foreground=[])  # a selected row keeps its state colour
    style.configure("Treeview.Heading", background=PANEL, foreground=MUTED, bordercolor=PANEL, darkcolor=PANEL,
                    lightcolor=PANEL, font=LABEL, padding=px(6, 5))
    style.map("Treeview.Heading", background=[("active", PANEL)])
    style.configure("TScrollbar", background=KEY, troughcolor=BG, bordercolor=BG, darkcolor=KEY, lightcolor=KEY,
                    arrowcolor=MUTED)
    style.map("TScrollbar", background=[("disabled", BG), ("active", KEY_HOVER)],
              arrowcolor=[("disabled", BG)], darkcolor=[("disabled", BG)], lightcolor=[("disabled", BG)])
    return style


def text_widget(widget):
    """Colours for a tk.Text / tk.Listbox made before or without option_add."""
    options = dict(bg=FIELD, fg=TEXT, insertbackground=TEXT, selectbackground=SELECT, selectforeground=TEXT,
                   highlightbackground=BORDER, highlightcolor=WHITE, relief="flat")
    known = widget.keys()
    widget.configure(**{k: v for k, v in options.items() if k in known or {"bg": "background",
                                                                          "fg": "foreground"}.get(k) in known})
