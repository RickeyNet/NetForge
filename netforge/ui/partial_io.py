"""Export... / Import... for one model, role or profile.

The Switch Models, Interface Roles and Site Profiles tabs share these;
the file handling itself is in ``netforge/data/partial.py``.
"""

import re
import tkinter as tk
from tkinter import filedialog, ttk

from netforge.data import partial
from netforge.ui.helpers import (
    _ask, _attach_context_menu, _center_over, _dialog)
from netforge.ui.theme import C
from netforge.ui.win_theme import _apply_icon

_FILETYPES = [("NetForge export", "*.json"), ("All", "*.*")]
# kind -> the App attribute and hidden-list category that hold its items
_STORE = {"model": "models", "role": "roles", "profile": "profiles"}


def _file_name(kind, name):
    safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", name).strip(" .") or kind
    return f"{safe}.{kind}.json"


def export_selected(tab, kind):
    """Ask for a file and write the item selected on *tab* to it. For a
    profile, first warn that its passwords are written in plain text.
    Returns the path written, or None when cancelled or failed."""
    name = tab.lb.get_selected()
    if not name:
        _dialog("No Selection", f"Select a {kind} to export.")
        return None
    if kind == "profile" and not _ask(
            "Export Profile",
            f"The file will hold any passwords saved in profile '{name}', "
            "including the enable secret and local user passwords, in "
            "plain text.\n\n"
            "Store and share it accordingly. Continue?"):
        return None
    path = filedialog.asksaveasfilename(
        title=f"Export {kind}",
        defaultextension=".json",
        initialfile=_file_name(kind, name),
        filetypes=_FILETYPES)
    if not path:
        return None
    try:
        partial.export_item(kind, name, path)
    except partial.PartialError as exc:
        _dialog("Export", str(exc), "error")
        return None
    msg = f"{kind.capitalize()} '{name}' exported to:\n{path}"
    if kind == "profile":
        msg += ("\n\nThe file holds any passwords saved in the profile "
                "as plain text, so share it with care.")
    _dialog("Exported", msg)
    return path


def _ask_clash(kind, name, suggestion):
    """Ask what to do about a *kind* named *name* that already exists.

    Returns ("overwrite", None), ("rename", new_name) or None to cancel.
    """
    result = [None]
    dlg = tk.Toplevel()
    dlg.title("Name Already Used")
    dlg.configure(bg=C["bg"])
    dlg.resizable(False, False)
    _apply_icon(dlg)
    dlg.grab_set()
    tk.Frame(dlg, bg=C["accent"], height=3).pack(fill="x")
    inner = ttk.Frame(dlg, padding=(22, 14, 22, 18))
    inner.pack()
    ttk.Label(inner, text="Name Already Used",
              style="Sec.TLabel").pack(anchor="w")
    ttk.Label(inner, wraplength=360, justify="left",
              text=f"There is already a {kind} named '{name}'.\n\n"
                   "Overwrite it, or import the file under a new name?"
              ).pack(anchor="w", pady=(6, 10))
    ttk.Label(inner, text="New name").pack(anchor="w")
    entry = ttk.Entry(inner, width=44)
    entry.pack(anchor="w", pady=(2, 16))
    entry.insert(0, suggestion)
    _attach_context_menu(entry)

    def _finish(value):
        result[0] = value
        dlg.destroy()

    def _rename(_event=None):
        new = entry.get().strip()
        if new:
            _finish(("rename", new))

    bf = ttk.Frame(inner)
    bf.pack(anchor="e")
    ttk.Button(bf, text="Overwrite", style="Del.TButton",
               command=lambda: _finish(("overwrite", None))
               ).pack(side="left", padx=(0, 6))
    ttk.Button(bf, text="Import as New Name",
               command=_rename).pack(side="left", padx=(0, 6))
    ttk.Button(bf, text="Cancel", command=dlg.destroy).pack(side="left")
    entry.bind("<Return>", _rename)
    dlg.bind("<Escape>", lambda _e: dlg.destroy())
    _center_over(dlg, dlg.nametowidget("."))
    dlg.wait_window()
    return result[0]


def import_into(tab, kind):
    """Ask for an export file and import its *kind* into the settings
    shown on *tab*. On a name clash the user picks overwrite, a new name
    or cancel. Returns the name imported under, or None."""
    path = filedialog.askopenfilename(
        title=f"Import {kind}", filetypes=_FILETYPES)
    if not path:
        return None
    try:
        result = partial.import_item(path, expected_kind=kind)
        while result.clash:
            choice = _ask_clash(kind, result.name,
                                partial.suggest_name(kind, result.name))
            if choice is None:
                return None
            result = partial.import_item(
                path, expected_kind=kind,
                on_clash=choice[0], new_name=choice[1])
        # The file on disk is now the truth: take the item from it.
        item = partial._load_items(kind)[result.name]
    except partial.PartialError as exc:
        _dialog("Import", str(exc), "error")
        return None

    app, name = tab.app, result.name
    getattr(app, _STORE[kind])[name] = item
    # An item that was hidden would not show in the list or the Generate
    # tab; importing it is asking to see it.
    if app.is_hidden(_STORE[kind], name):
        app.toggle_hidden(_STORE[kind], name)
    tab._reveal(name)
    if hasattr(app, "gen_tab"):
        app.gen_tab.refresh_combos()
    tab.lb.select(name)      # also reloads the form if it was open

    verb = "replaced" if result.overwritten else "imported"
    msg = f"{kind.capitalize()} '{name}' {verb}."
    kind_msg = "info"
    if result.warnings:
        kind_msg = "warning"
        msg += ("\n\nIt uses interface roles that don't exist here:\n  "
                + "\n  ".join(result.warnings)
                + "\n\nCreate or import those roles, or change the "
                  "profile's port assignments, before generating.")
    _dialog("Imported", msg, kind_msg)
    return name
