"""Dark theme for the whole window (ttk 'clam' recoloured, plus the plain tk widgets)."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

BG = "#1e1f22"          # window
PANEL = "#2b2d31"       # frames, buttons
FIELD = "#141517"       # entries, lists, faders
BORDER = "#3c3f45"
TEXT = "#e3e5e8"
MUTED = "#9aa0a8"       # hints and secondary text
ACCENT = "#e8710a"      # live output / selection
SELECT = "#3d5a80"
OK = "#5ccf6b"
WARN = "#f0a43a"
BAD = "#ff6b6b"
INFO = "#6aa8ff"
UI_FONT = ("Segoe UI", 9)
BUTTON_FONT = ("Segoe UI", 10)


def apply(root: tk.Tk):
    root.configure(bg=BG)
    for pattern, value in [("*Background", BG), ("*Foreground", TEXT), ("*background", BG),
                           ("*foreground", TEXT), ("*selectBackground", SELECT), ("*selectForeground", TEXT),
                           ("*insertBackground", TEXT), ("*highlightBackground", BG), ("*highlightColor", SELECT),
                           ("*activeBackground", SELECT), ("*activeForeground", TEXT),
                           ("*Listbox.background", FIELD), ("*Text.background", FIELD), ("*Canvas.background", BG),
                           ("*Menu.background", PANEL), ("*Menu.relief", "flat"),
                           ("*TCombobox*Listbox.background", FIELD), ("*TCombobox*Listbox.foreground", TEXT),
                           ("*TCombobox*Listbox.selectBackground", SELECT)]:
        root.option_add(pattern, value)

    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=BG, foreground=TEXT, fieldbackground=FIELD, bordercolor=BORDER,
                    darkcolor=PANEL, lightcolor=PANEL, troughcolor=FIELD, focuscolor=SELECT,
                    selectbackground=SELECT, selectforeground=TEXT, insertcolor=TEXT, arrowcolor=TEXT,
                    font=UI_FONT)
    style.map(".", foreground=[("disabled", "#62666d")], background=[("disabled", BG)])
    style.configure("TFrame", background=BG)
    style.configure("TLabel", background=BG, foreground=TEXT)
    style.configure("Muted.TLabel", foreground=MUTED)
    style.configure("Head.TLabel", font=("Segoe UI", 9, "bold"))
    style.configure("TLabelframe", background=BG, bordercolor=BORDER)
    style.configure("TLabelframe.Label", background=BG, foreground=MUTED)
    style.configure("TButton", background=PANEL, foreground=TEXT, bordercolor=BORDER, padding=(12, 7),
                    font=BUTTON_FONT)
    style.map("TButton", background=[("disabled", BG), ("pressed", SELECT), ("active", "#383b41")],
              foreground=[("disabled", "#5c6067")])
    style.configure("Macro.TButton", anchor="w", padding=(8, 8))
    style.configure("Star.TButton", anchor="w", padding=(8, 8), foreground="#ffd27a")
    # channel section toggles above the faders: lit when their faders are shown
    style.configure("Section.Toolbutton", background=PANEL, foreground=TEXT, bordercolor=BORDER,
                    padding=(16, 8), font=(UI_FONT[0], 11, "bold"), anchor="center")
    style.map("Section.Toolbutton", background=[("selected", ACCENT), ("active", "#383b41")],
              foreground=[("selected", "#ffffff")])
    style.configure("Section.TButton", padding=(16, 8), font=(UI_FONT[0], 11))
    style.configure("Accent.TButton", background=ACCENT, foreground="#ffffff", font=(UI_FONT[0], 10, "bold"))
    style.map("Accent.TButton", background=[("disabled", BG), ("pressed", SELECT), ("active", "#f08a2c")])
    style.configure("TMenubutton", background=PANEL, foreground=TEXT, arrowcolor=TEXT, padding=(2, 1))
    style.map("TMenubutton", background=[("active", "#383b41")])
    for widget in ("TEntry", "TSpinbox", "TCombobox"):
        style.configure(widget, fieldbackground=FIELD, foreground=TEXT, background=PANEL, arrowcolor=TEXT,
                        bordercolor=BORDER, insertcolor=TEXT)
        style.map(widget, fieldbackground=[("readonly", FIELD), ("disabled", BG)],
                  foreground=[("disabled", "#5c6067")], selectbackground=[("readonly", FIELD)],
                  selectforeground=[("readonly", TEXT)])
    style.configure("TCheckbutton", background=BG, foreground=TEXT, indicatorbackground=FIELD,
                    indicatorforeground="#ffffff", upperbordercolor=MUTED, lowerbordercolor=MUTED)
    style.map("TCheckbutton", background=[("active", BG)],
              indicatorbackground=[("disabled", BG), ("selected", ACCENT), ("pressed", SELECT)])
    style.configure("TNotebook", background=BG, bordercolor=BORDER, tabmargins=(4, 4, 0, 0))
    style.configure("TNotebook.Tab", background=PANEL, foreground=MUTED, padding=(14, 5), bordercolor=BORDER)
    style.map("TNotebook.Tab", background=[("selected", "#383b41")], foreground=[("selected", TEXT)])
    style.configure("Treeview", background=FIELD, fieldbackground=FIELD, foreground=TEXT, bordercolor=BORDER,
                    rowheight=22)
    style.map("Treeview", background=[("selected", SELECT)], foreground=[("selected", TEXT)])
    style.configure("Treeview.Heading", background=PANEL, foreground=TEXT, bordercolor=BORDER)
    style.map("Treeview.Heading", background=[("active", "#383b41")])
    style.configure("TScrollbar", background=PANEL, troughcolor=BG, bordercolor=BG, arrowcolor=MUTED)
    style.map("TScrollbar", background=[("active", "#44474e")])
    style.configure("TPanedwindow", background=BG)
    style.configure("Sash", sashthickness=6, background=BORDER)
    return style


def text_widget(widget):
    """Colours for a tk.Text / tk.Listbox made before or without option_add."""
    options = dict(bg=FIELD, fg=TEXT, insertbackground=TEXT, selectbackground=SELECT, selectforeground=TEXT,
                   highlightbackground=BORDER, highlightcolor=SELECT, relief="flat")
    known = widget.keys()
    widget.configure(**{k: v for k, v in options.items() if k in known or {"bg": "background",
                                                                          "fg": "foreground"}.get(k) in known})
