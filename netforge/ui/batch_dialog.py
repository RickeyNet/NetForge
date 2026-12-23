"""Batch generation dialog: many switch configs from one CSV."""

import copy
import os
import queue
import threading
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
# How often the window looks for news from a running batch.
_POLL_MS = 50


class _BatchDialog:
    """Pick a CSV and an output folder, run the batch, list every row.

    Messages go to the status line and the results list inside the
    dialog, never to a second pop-up, so a long run reads top to bottom
    in one place.

    The batch itself runs on a worker thread, so the window keeps
    responding and each row is listed as it finishes. The worker never
    touches a widget: it puts messages on a queue that the window reads
    on a timer. Closing the dialog stops the run after the row in hand.
    """

    def __init__(self, app):
        self.app = app
        self.outcomes = []      # what the last run returned, row by row
        self.running = False    # a batch is being generated right now
        self._stop = threading.Event()
        self._queue = None
        self._worker = None
        self._poll_id = None
        self._folder = ""
        self._total = 0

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

        dlg.bind("<Destroy>", self._on_destroy, add="+")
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
        if self.running:
            return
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
        # The worker gets its own copy of the data, so nothing it reads
        # can change under it while the window stays usable.
        data = copy.deepcopy(
            (app.models, app.profiles, app.roles, app.base))
        self._folder = folder
        self._total = 0
        self._stop = threading.Event()
        self._queue = queue.Queue()
        self.running = True
        self._say("Reading the CSV file...")
        self.run_btn.configure(state="disabled")
        self._worker = threading.Thread(
            target=self._work,
            args=(csv_path, folder, data, self._queue, self._stop),
            name="netforge-batch", daemon=True)
        self._worker.start()
        self._poll_id = self.dlg.after(_POLL_MS, self._poll)

    @staticmethod
    def _work(csv_path, folder, data, q, stop):
        """The worker thread: parse, generate, report through ``q``.

        Touches no widget and nothing of the dialog but its arguments.
        Always ends with one ("error", text) or ("done", None) message.
        """
        models, profiles, roles, base = data
        try:
            try:
                rows = parse_batch_csv(csv_path, models, profiles)
            except OSError as exc:
                q.put(("error", f"Could not read the CSV file: {exc}"))
                return
            if not rows:
                q.put(("error",
                       "The CSV file has no switch rows. It needs a header "
                       "row and one row per switch."))
                return
            q.put(("start", {"csv": csv_path, "folder": folder,
                             "total": len(rows)}))
            generate_batch(rows, folder, models, profiles, roles, base,
                           progress=lambda out: q.put(("row", out)),
                           should_stop=stop.is_set)
            q.put(("done", None))
        except Exception as exc:   # report it; never die silently
            q.put(("error", f"The batch stopped: {exc}"))

    def _poll(self):
        """Take the worker's news and show it (runs on the window's thread)."""
        self._poll_id = None
        if not self.running:
            return
        fresh, finished = [], False
        try:
            while True:
                kind, payload = self._queue.get_nowait()
                if kind == "start":
                    self._total = payload["total"]
                    self.app._batch_last = {"csv": payload["csv"],
                                            "folder": payload["folder"]}
                elif kind == "row":
                    fresh.append(payload)
                elif kind == "error":
                    self._append(fresh)
                    self._finish()
                    self._say(payload, error=True)
                    return
                elif kind == "done":
                    finished = True
        except queue.Empty:
            pass
        self._append(fresh)
        if finished:
            self._finish()
            count = {s: 0 for s in _STATUS_LABEL}
            for o in self.outcomes:
                count[o["status"]] = count.get(o["status"], 0) + 1
            self._say(
                f"{count['written']} written, {count['skipped']} skipped, "
                f"{count['failed']} failed. Folder: {self._folder}",
                error=bool(count["failed"]))
            return
        if self._total:
            self._say(f"Generating config {len(self.outcomes)} of "
                      f"{self._total}...")
        self._poll_id = self.dlg.after(_POLL_MS, self._poll)

    def _append(self, outcomes):
        """Add newly finished rows to the list and keep the end in view."""
        if not outcomes:
            return
        self.outcomes.extend(outcomes)
        self._show(outcomes, clear=False)
        self.results.see("end")

    def _finish(self):
        self.running = False
        self._worker = None
        self.run_btn.configure(state="normal")

    def _on_destroy(self, event):
        """The dialog is going (Close, the X, or the app quitting): tell a
        running batch to stop after the row in hand and stop polling."""
        if event.widget is not self.dlg:
            return
        self._stop.set()
        self.running = False
        if self._poll_id is not None:
            try:
                self.dlg.after_cancel(self._poll_id)
            except tk.TclError:
                pass
            self._poll_id = None

    def _show(self, outcomes, clear=True):
        t = self.results
        t.configure(state="normal")
        if clear:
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
