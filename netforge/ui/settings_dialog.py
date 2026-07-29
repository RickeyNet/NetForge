"""Settings popup: Switch Models / Interface Roles / Site Profiles /
Base Settings editors, out of the way of the day-to-day Switch Config
wizard.
"""

import tkinter as tk
from tkinter import ttk

from netforge.tabs import BaseTab, ModelsTab, ProfilesTab, RolesTab
from netforge.ui.theme import C
from netforge.ui.win_theme import _apply_icon


class SettingsDialog:
    """Modal popup housing the one-time-setup editor tabs.

    Built fresh each time it's opened (like the custom theme editor) so
    it always reflects the current on-disk data. The tab instances are
    stashed on *app* (app.models_tab, etc.) exactly as when they lived
    in the main notebook, so the existing cross-tab refresh calls (e.g.
    app.gen_tab.refresh_combos() from models.py/profiles.py) keep
    working unchanged.
    """

    def __init__(self, app):
        self.app = app
        dlg = tk.Toplevel(app.root)
        self.dlg = dlg
        dlg.title("Settings")
        dlg.configure(bg=C["bg"])
        dlg.geometry("980x720")
        dlg.minsize(760, 520)
        _apply_icon(dlg)
        dlg.transient(app.root)
        dlg.grab_set()

        tk.Frame(dlg, bg=C["accent"], height=3).pack(fill="x")

        nb = ttk.Notebook(dlg)
        nb.pack(fill="both", expand=True, padx=5, pady=(5, 0))

        app.models_tab   = ModelsTab(nb, app)
        app.roles_tab    = RolesTab(nb, app)
        app.profiles_tab = ProfilesTab(nb, app)
        app.base_tab     = BaseTab(nb, app)
        nb.add(app.models_tab,   text="  Switch Models  ")
        nb.add(app.roles_tab,    text="  Interface Roles  ")
        nb.add(app.profiles_tab, text="  Site Profiles  ")
        nb.add(app.base_tab,     text="  Base Settings  ")

        bf = ttk.Frame(dlg, padding=(10, 8))
        bf.pack(fill="x")
        ttk.Button(bf, text="Close", command=dlg.destroy).pack(side="right")

        dlg.update_idletasks()
        try:
            rx = app.root.winfo_x() + (app.root.winfo_width()
                                       - dlg.winfo_width()) // 2
            ry = app.root.winfo_y() + (app.root.winfo_height()
                                       - dlg.winfo_height()) // 2
            dlg.geometry(f"+{max(0, rx)}+{max(0, ry)}")
        except Exception:
            pass
