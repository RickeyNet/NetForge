"""Batch generation dialog: many switch configs from one CSV."""

import os
import tkinter as tk
from tkinter import filedialog, ttk

from netforge.batch import (
    COLUMNS,
    generate_batch,
    parse_batch_csv,
    write_csv_template,
)
from netforge.ui.helpers import (
    _attach_context_menu,
    _center_over,
    _field,
    _scrolled_text,
    _section,
)
from netforge.ui.theme import C
from netforge.ui.win_theme import _apply_icon

_STATUS_LABEL = {"written": "Written", "skipped": "Skipped",
                 "failed": "Failed"}


class _BatchDialog:
    """Pick a CSV and an output folder, run the batch, list every row.

    Messages go to the status line and the results list inside the
    dialog, never to a second pop-up, so a long run reads top to bottom
    in one place.
    """

    def __init__(self, app):
        self.app = app
        self.outcomes = []      # what the last run returned, row by row

        dlg = tk.Toplevel()
        self.dlg = dlg
        dlg.title("Batch from CSV")
        dlg.configure(bg=C["bg"])
        dlg.resizable(True, True)
        dlg.minsize(620, 420)
        _apply_icon(dlg)
        try:
            dlg.grab_set()
        except tk.TclError:
            pass    # window not viewable yet (hidden main window)

        tk.Frame(dlg, bg=C["accent"], height=3).pack(fill="x")
        outer = ttk.Frame(dlg, padding=(12, 4, 12, 12))
        outer.pack(fill="both", expand=True)

        _section(outer, "Batch from CSV")
        ttk.Label(
            outer, wraplength=580, justify="left",
            text="One switch per row. Each row names its hostname, model "
                 "and profile; one config file per switch is written to "
                 "the output folder. Existing files are never overwritten."
        ).pack(anchor="w", padx=5, pady=(6, 6))

        last = getattr(app, "_batch_last", {})
        self.csv_entry = _field(outer, "CSV file", last.get("csv", ""))
        ttk.Button(self.csv_entry.master, text="Browse...",
                   command=self._browse_csv).pack(side="left", padx=(6, 0))
        self.folder_entry = _field(outer, "Output folder",
                                   last.get("folder", ""))
        ttk.Button(self.folder_entry.master, text="Browse...",
                   command=self._browse_folder).pack(side="left", padx=(6, 0))

        bf = ttk.Frame(outer)
        bf.pack(fill="x", padx=5, pady=(10, 2))
        self.run_btn = ttk.Button(bf, text="Generate Configs",
                                  command=self._run)
        self.run_btn.pack(side="left")
        ttk.Button(bf, text="Save CSV template",
                   command=self._save_template).pack(side="left", padx=(6, 0))
        ttk.Button(bf, text="Close",
                   command=dlg.destroy).pack(side="right")

        self.status = ttk.Label(outer, text="", wraplength=580,
                                justify="left")
        self.status.pack(anchor="w", padx=5, pady=(6, 0))

        _section(outer, "Results")
        self.results = _scrolled_text(
            outer, height=14, font=("Consolas", 9), wrap="word",
            bg=C["bg_input"], fg=C["fg"], insertbackground=C["fg"],
            selectbackground=C["sel_bg"], relief="flat", bd=2,
            state="disabled")
        self.results.pack(fill="both", expand=True, padx=5, pady=(4, 0))
        self.results.tag_configure("written", foreground=C["green"])
        self.results.tag_configure("failed", foreground=C["red"])
        self.results.tag_configure("skipped", foreground=C["accent"])
        self.results.tag_configure("detail", lmargin1=24, lmargin2=24)
        _attach_context_menu(self.results)

        _center_over(dlg, app.root)

    # ---- choosing files ----
    @staticmethod
    def _set(entry, text):
        entry.delete(0, "end")
        entry.insert(0, text)

    def _browse_csv(self):
        path = filedialog.askopenfilename(
            parent=self.dlg, title="Choose the batch CSV",
            filetypes=[("CSV", "*.csv"), ("All", "*.*")])
        if path:
            self._set(self.csv_entry, path)
            if not self.folder_entry.get().strip():
                self._set(self.folder_entry, os.path.dirname(path))

    def _browse_folder(self):
        path = filedialog.askdirectory(
            parent=self.dlg, title="Choose the output folder")
        if path:
            self._set(self.folder_entry, path)

    def _save_template(self):
        path = filedialog.asksaveasfilename(
            parent=self.dlg, title="Save CSV template",
            defaultextension=".csv", initialfile="netforge_batch.csv",
            filetypes=[("CSV", "*.csv"), ("All", "*.*")])
        if path:
            self.save_template_to(path)

    def save_template_to(self, path):
        """Write the header-only template to ``path``; True when saved."""
        try:
            write_csv_template(path)
        except OSError as exc:
            self._say(f"Could not save the template: {exc}", error=True)
            return False
        self._say(f"Template saved to {path} ({len(COLUMNS)} columns). "
                  "Only hostname, model and profile are required.")
        return True

    # ---- running ----
    def _say(self, text, error=False):
        self.status.configure(text=text,
                              foreground=C["red"] if error else C["fg"])

    def _run(self):
        csv_path = self.csv_entry.get().strip().strip('"')
        folder = self.folder_entry.get().strip().strip('"')
        self.outcomes = []
        self._show([])
        if not csv_path:
            self._say("Choose a CSV file first.", error=True)
            return
        if not folder:
            self._say("Choose an output folder first.", error=True)
            return
        if os.path.exists(folder) and not os.path.isdir(folder):
            self._say("The output folder is a file, not a folder.",
                      error=True)
            return
        app = self.app
        try:
            rows = parse_batch_csv(csv_path, app.models, app.profiles)
        except OSError as exc:
            self._say(f"Could not read the CSV file: {exc}", error=True)
            return
        if not rows:
            self._say("The CSV file has no switch rows. It needs a header "
                      "row and one row per switch.", error=True)
            return

        app._batch_last = {"csv": csv_path, "folder": folder}
        self._say(f"Generating {len(rows)} config(s)...")
        self.run_btn.configure(state="disabled")
        self.dlg.update_idletasks()
        try:
            self.outcomes = generate_batch(
                rows, folder, app.models, app.profiles, app.roles, app.base)
        finally:
            self.run_btn.configure(state="normal")
        self._show(self.outcomes)

        count = {s: 0 for s in _STATUS_LABEL}
        for o in self.outcomes:
            count[o["status"]] = count.get(o["status"], 0) + 1
        self._say(
            f"{count['written']} written, {count['skipped']} skipped, "
            f"{count['failed']} failed. Folder: {folder}",
            error=bool(count["failed"]))

    def _show(self, outcomes):
        t = self.results
        t.configure(state="normal")
        t.delete("1.0", "end")
        for o in outcomes:
            status = o["status"]
            host = o.get("hostname") or "(no hostname)"
            t.insert("end", f"Row {o.get('row')}  {host}  -  "
                            f"{_STATUS_LABEL.get(status, status)}\n", status)
            if status == "written" and o.get("path"):
                t.insert("end", os.path.basename(o["path"]) + "\n", "detail")
            for p in o.get("problems") or []:
                t.insert("end", p + "\n", "detail")
            for w in o.get("warnings") or []:
                t.insert("end", "Warning: " + w + "\n", "detail")
        t.configure(state="disabled")

    def results_text(self):
        return self.results.get("1.0", "end")
