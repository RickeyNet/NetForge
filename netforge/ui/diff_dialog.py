"""Read-only dialog showing a saved config compared with the preview."""

import os
import tkinter as tk
from tkinter import ttk

from netforge import diff as cfgdiff
from netforge.ui.helpers import (
    _attach_context_menu,
    _center_over,
    _scrolled_text,
    _section,
)
from netforge.ui.theme import C
from netforge.ui.win_theme import _apply_icon

NO_DIFFERENCES = "No differences."


class _DiffDialog:
    """Show a diff_configs() result; added and removed lines are coloured.

    *diff* is the list of (kind, line) pairs; an empty list means the two
    configs are the same and the dialog says so instead.
    """

    def __init__(self, parent, diff, file_path):
        self.diff = list(diff)
        name = os.path.basename(file_path) or file_path

        dlg = tk.Toplevel(parent)
        self.dlg = dlg
        dlg.title("Compare with File")
        dlg.configure(bg=C["bg"])
        dlg.resizable(True, True)
        dlg.minsize(520, 360)
        _apply_icon(dlg)

        tk.Frame(dlg, bg=C["accent"], height=3).pack(fill="x")
        outer = ttk.Frame(dlg, padding=(12, 4, 12, 12))
        outer.pack(fill="both", expand=True)

        _section(outer, "Compare with File")
        if self.diff:
            added, removed = cfgdiff.diff_summary(self.diff)
            summary = (f"{name} compared with the current preview: "
                       f"{added} added, {removed} removed. Lines starting "
                       "with + are only in the preview; lines starting "
                       "with - are only in the file.")
        else:
            summary = (f"{NO_DIFFERENCES} {name} matches the current "
                       "preview (line endings and spaces at the end of a "
                       "line are ignored).")
        self.summary = ttk.Label(outer, text=summary, wraplength=640,
                                 justify="left")
        self.summary.pack(anchor="w", padx=5, pady=(6, 6))

        # Close goes in before the text so it stays visible when the
        # window is made small.
        bf = ttk.Frame(outer)
        bf.pack(side="bottom", fill="x", padx=5, pady=(10, 0))
        ttk.Button(bf, text="Close", command=dlg.destroy).pack(side="right")

        # Lines are not wrapped, so a + or - always starts a real line;
        # the bar along the bottom reaches the end of long ones.
        self.text = _scrolled_text(
            outer, horizontal=True,
            wrap="none", font=("Consolas", 10), width=90, height=26,
            bg=C["bg_input"], fg=C["fg"], insertbackground=C["fg"],
            selectbackground=C["sel_bg"], relief="flat", bd=2)
        self.text.pack(fill="both", expand=True, padx=5)
        self.text.tag_configure(cfgdiff.ADDED, foreground=C["green"])
        self.text.tag_configure(cfgdiff.REMOVED, foreground=C["red"])
        self.text.tag_configure(cfgdiff.HUNK, foreground=C["accent"])
        self.text.tag_configure(cfgdiff.HEADER, foreground=C["fg_dim"])
        self.text.tag_configure(cfgdiff.CONTEXT, foreground=C["fg"])
        if self.diff:
            for kind, line in self.diff:
                self.text.insert("end", line + "\n", kind)
        else:
            self.text.insert("end", NO_DIFFERENCES + "\n", cfgdiff.HEADER)
        self.text.configure(state="disabled")
        _attach_context_menu(self.text)

        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        _center_over(dlg, parent)
