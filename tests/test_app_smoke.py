"""Smoke test: the whole App (every tab) constructs without error.

This is the safety net for tab refactors - it builds Generate, Models,
Roles, Profiles, Base, and Guide against the real bundled data and
round-trips every profile through the editors.

It runs in a *subprocess*: creating and destroying a Tk root pollutes the
Tcl interpreter, so a second tk.Tk() in the same process fails on some Tk
builds ("invalid command name tcl_findLibrary"). Isolating the App's Tk
lifecycle in its own process keeps it from breaking other GUI tests.
Skips cleanly where Tk has no display.
"""

import os
import subprocess
import sys
import unittest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Exit code the child uses to say "no display, please skip".
_SKIP_CODE = 99

_SMOKE = r"""
import sys
import tkinter as tk
try:
    root = tk.Tk()
except tk.TclError:
    sys.exit(99)
root.withdraw()
from netforge.app import App
app = App(root)
assert len(app.nb.tabs()) >= 5, "expected the editor tabs plus the guide"
assert hasattr(app.profiles_tab, "bgp_blocks")
assert hasattr(app.gen_tab, "pa_rows")
# Load every bundled profile through the editor and run the collectors -
# exercises the BGP/ACL/SVI sub-editors without writing to disk.
pt = app.profiles_tab
for name in list(app.profiles):
    pt._on_select(name)
    assert isinstance(pt._collect_bgp_instances(), list)
    assert isinstance(pt._collect_acls(), list)
root.destroy()
print("SMOKE_OK")
"""

# Opens File > Batch from CSV and runs a two-row CSV through the dialog:
# one good row, one naming a model that doesn't exist. The model and
# profile are added in memory only, so the test doesn't depend on (or
# touch) the data files, and everything is written to a temp folder.
_BATCH = r"""
import csv
import os
import sys
import tempfile
import tkinter as tk
try:
    root = tk.Tk()
except tk.TclError:
    sys.exit(99)
root.withdraw()
from netforge.app import App
from netforge.batch import COLUMNS
app = App(root)
app.models["Batch-Test-Model"] = {
    "provision": "c9300-48p", "stack_members": 1,
    "port_groups": [{"prefix": "GigabitEthernet1/0/", "start": 1, "end": 48}]}
app.profiles["Batch Test Site"] = {"port_assignments": []}

menu = app._file_menu
entry = [i for i in range(menu.index("end") + 1)
         if menu.type(i) == "command"
         and menu.entrycget(i, "label") == "Batch from CSV..."]
assert len(entry) == 1, "File menu should have one Batch from CSV entry"

with tempfile.TemporaryDirectory() as tmp:
    out = os.path.join(tmp, "configs")
    src = os.path.join(tmp, "switches.csv")
    with open(src, "w", encoding="utf-8", newline="") as f:
        f.write("Hostname,Model,Profile,Management IP,Mask,Gateway\n"
                "bt-sw-01,Batch-Test-Model,Batch Test Site,10.0.0.11,"
                "255.255.255.0,10.0.0.1\n"
                "bt-sw-02,No-Such-Model,Batch Test Site,10.0.0.12,"
                "255.255.255.0,10.0.0.1\n")

    menu.invoke(entry[0])
    dlg = app._batch_dialog
    assert dlg is not None and dlg.dlg.winfo_exists()
    root.update()

    # Nothing chosen yet: a message, no run.
    dlg._run()
    assert dlg.outcomes == [], dlg.outcomes
    assert "CSV" in dlg.status.cget("text")

    # The template is a header-only file with the accepted columns.
    tpl = os.path.join(tmp, "template.csv")
    assert dlg.save_template_to(tpl)
    with open(tpl, encoding="utf-8", newline="") as f:
        assert list(csv.reader(f)) == [list(COLUMNS)]

    dlg.csv_entry.insert(0, src)
    dlg.folder_entry.insert(0, out)
    dlg._run()
    root.update()
    got = [(o["hostname"], o["status"]) for o in dlg.outcomes]
    assert got == [("bt-sw-01", "written"), ("bt-sw-02", "failed")], \
        dlg.outcomes
    assert os.listdir(out) == [os.path.basename(dlg.outcomes[0]["path"])]
    with open(dlg.outcomes[0]["path"], encoding="utf-8") as f:
        assert "hostname bt-sw-01" in f.read()
    shown = dlg.results_text()
    assert "Row 2  bt-sw-01  -  Written" in shown, shown
    assert "Row 3  bt-sw-02  -  Failed" in shown, shown
    assert "Unknown model 'No-Such-Model'" in shown, shown
    assert "1 written, 0 skipped, 1 failed" in dlg.status.cget("text")

    # Run again (as after a restart partway through): the finished file
    # is kept and reported as skipped, not overwritten.
    dlg._run()
    assert [o["status"] for o in dlg.outcomes] == ["skipped", "failed"]
    assert "Skipped" in dlg.results_text()
    assert len(os.listdir(out)) == 1

    # A CSV that isn't there is reported in the dialog, not raised.
    dlg.csv_entry.delete(0, "end")
    dlg.csv_entry.insert(0, os.path.join(tmp, "missing.csv"))
    dlg._run()
    assert dlg.outcomes == []
    assert "Could not read" in dlg.status.cget("text")
    dlg.dlg.destroy()
root.destroy()
print("BATCH_OK")
"""


class TestAppSmoke(unittest.TestCase):
    def test_app_builds_all_tabs(self):
        proc = subprocess.run(
            [sys.executable, "-c", _SMOKE],
            cwd=_REPO_ROOT, capture_output=True, text=True)
        if proc.returncode == _SKIP_CODE:
            self.skipTest("Tk unavailable (no display)")
        self.assertEqual(
            proc.returncode, 0,
            msg=f"smoke build failed\nSTDOUT:\n{proc.stdout}\n"
                f"STDERR:\n{proc.stderr}")
        self.assertIn("SMOKE_OK", proc.stdout)

    def test_batch_dialog_runs_a_two_row_csv(self):
        proc = subprocess.run(
            [sys.executable, "-c", _BATCH],
            cwd=_REPO_ROOT, capture_output=True, text=True)
        if proc.returncode == _SKIP_CODE:
            self.skipTest("Tk unavailable (no display)")
        self.assertEqual(
            proc.returncode, 0,
            msg=f"batch dialog failed\nSTDOUT:\n{proc.stdout}\n"
                f"STDERR:\n{proc.stderr}")
        self.assertIn("BATCH_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
