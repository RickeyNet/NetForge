"""Snapshots dialog: list, take and restore settings snapshots."""

import os
import tkinter as tk
from tkinter import ttk

from netforge.data import snapshots
from netforge.ui.helpers import _ask, _center_over, _dark_listbox, _section
from netforge.ui.theme import C
from netforge.ui.win_theme import _apply_icon

_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def _date_text(snap):
    return snap["created"].strftime(_DATE_FORMAT)


def _size_text(path):
    try:
        size = os.path.getsize(path)
    except OSError:
        return "?"
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


class _SnapshotsDialog:
    """List the settings snapshots, newest first; take one or restore one.

    Messages go to the status line inside the dialog. The only pop-up is
    the confirmation before a restore.
    """

    def __init__(self, app):
        self.app = app
        self.snaps = []         # what the list shows, in the same order

        dlg = tk.Toplevel()
        self.dlg = dlg
        dlg.title("Snapshots")
        dlg.configure(bg=C["bg"])
        dlg.resizable(True, True)
        dlg.minsize(460, 360)
        _apply_icon(dlg)
        self._grab()

        tk.Frame(dlg, bg=C["accent"], height=3).pack(fill="x")
        outer = ttk.Frame(dlg, padding=(12, 4, 12, 12))
        outer.pack(fill="both", expand=True)

        _section(outer, "Settings Snapshots")
        ttk.Label(
            outer, wraplength=420, justify="left",
            text="A snapshot is a dated copy of your models, roles, "
                 "profiles, base settings and theme. Restoring one puts those "
                 "settings back as they were. The newest "
                 f"{snapshots.MAX_SNAPSHOTS} are kept."
        ).pack(anchor="w", padx=5, pady=(6, 6))

        lf = ttk.Frame(outer)
        lf.pack(fill="both", expand=True, padx=5)
        self.listbox = _dark_listbox(lf, height=10, exportselection=False)
        self.listbox.configure(selectmode="browse")
        sb = ttk.Scrollbar(lf, orient="vertical",
                           command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.listbox.pack(side="left", fill="both", expand=True)

        bf = ttk.Frame(outer)
        bf.pack(fill="x", padx=5, pady=(10, 2))
        ttk.Button(bf, text="Take snapshot",
                   command=self._take).pack(side="left")
        ttk.Button(bf, text="Restore selected",
                   command=self._restore).pack(side="left", padx=(6, 0))
        ttk.Button(bf, text="Close",
                   command=dlg.destroy).pack(side="right")

        self.status = ttk.Label(outer, text="", wraplength=420,
                                justify="left")
        self.status.pack(anchor="w", padx=5, pady=(6, 0))

        self.refresh()
        if not self.snaps:
            self._say("No snapshots yet.")
        _center_over(dlg, app.root)

    def _grab(self):
        try:
            self.dlg.grab_set()
        except tk.TclError:
            pass    # window not viewable yet (hidden main window)

    def _say(self, text, error=False):
        self.status.configure(text=text,
                              foreground=C["red"] if error else C["fg"])

    def refresh(self):
        """Re-read the snapshots folder into the list."""
        self.snaps = snapshots.list_snapshots()
        self.listbox.delete(0, "end")
        for snap in self.snaps:
            self.listbox.insert(
                "end", f"{_date_text(snap)}   {_size_text(snap['path']):>10}")

    def rows_text(self):
        return list(self.listbox.get(0, "end"))

    def select(self, index):
        self.listbox.selection_clear(0, "end")
        self.listbox.selection_set(index)

    # ---- actions ----
    def _take(self):
        try:
            snap = snapshots.create_snapshot()
        except OSError as exc:
            self._say(f"Could not take a snapshot: {exc}", error=True)
            return
        self.refresh()
        if snap is None:
            self._say("There are no settings to save yet.", error=True)
            return
        self._say(f"Snapshot taken: {_date_text(snap)}.")

    def _restore(self):
        sel = self.listbox.curselection()
        if not sel or sel[0] >= len(self.snaps):
            self._say("Select a snapshot to restore first.", error=True)
            return
        snap = self.snaps[sel[0]]
        when = _date_text(snap)
        ok = _ask(
            "Restore Snapshot",
            f"This will replace your current settings with the snapshot "
            f"from {when}.\n\n"
            "Your current settings are saved as a new snapshot first, so "
            "you can go back. Continue?")
        self._grab()
        if not ok:
            return
        try:
            snapshots.restore_snapshot(snap["name"])
        except (snapshots.SnapshotError, OSError) as exc:
            self.refresh()
            self._say(f"Could not restore the snapshot from {when}: {exc}",
                      error=True)
            return
        # The files are back on disk from here on, whatever happens to
        # the window: say so, and still list the undo snapshot.
        try:
            self.app._reload_settings()
        except Exception as exc:
            self.refresh()
            self._say(f"The snapshot from {when} was restored, but the "
                      f"window could not be refreshed: {exc}\n"
                      "Restart NetForge to see the restored settings.",
                      error=True)
            return
        self.refresh()
        self._say(f"Restored the snapshot from {when}. "
                  "All tabs have been refreshed.")
