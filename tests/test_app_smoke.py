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
# Searching the guide finds the section on sharing one item, with its
# plain-text password warning.
from netforge.tabs.guide import GuideTab
guide = next(w for w in map(app.nb.nametowidget, app.nb.tabs())
             if isinstance(w, GuideTab))
for query in ("export... import... model role profile",
              "exported profile passwords plain text"):
    guide._guide_search.delete(0, "end")
    guide._guide_search.insert(0, query)
    guide._apply_guide_search()
    shown = [s["texts"][0][1] for s in guide._guide_sections
             if s["frame"].winfo_manager()]
    assert "Sharing One Model, Role or Profile" in shown, (query, shown)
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
import threading
import time
import tkinter as tk
try:
    root = tk.Tk()
except tk.TclError:
    sys.exit(99)
root.withdraw()
from netforge.app import App
from netforge import batch
from netforge.batch import COLUMNS
from netforge.ui.theme import C
app = App(root)

def finish(dlg, limit=60):
    # The batch runs on a worker thread; keep the window's events going
    # until the dialog has shown the last row.
    end = time.monotonic() + limit
    while dlg.running:
        assert time.monotonic() < end, "batch did not finish"
        root.update()
        time.sleep(0.01)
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
    assert dlg.running and str(dlg.run_btn.cget("state")) == "disabled"
    finish(dlg)
    assert str(dlg.run_btn.cget("state")) == "normal"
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
    finish(dlg)
    assert [o["status"] for o in dlg.outcomes] == ["skipped", "failed"]
    assert "Skipped" in dlg.results_text()
    assert len(os.listdir(out)) == 1

    # A CSV that isn't there is reported in the dialog, not raised.
    dlg.csv_entry.delete(0, "end")
    dlg.csv_entry.insert(0, os.path.join(tmp, "missing.csv"))
    dlg._run()
    finish(dlg)
    assert dlg.outcomes == []
    assert "Could not read" in dlg.status.cget("text")

    # A CSV with no switch rows (header only, or empty) says so and
    # writes nothing; the last good choice of files is kept.
    blank = os.path.join(tmp, "blank.csv")
    open(blank, "w").close()
    for empty in (tpl, blank):
        dlg.csv_entry.delete(0, "end")
        dlg.csv_entry.insert(0, empty)
        dlg._run()
        finish(dlg)
        assert dlg.outcomes == [], dlg.outcomes
        assert "no switch rows" in dlg.status.cget("text"), \
            dlg.status.cget("text")
        assert str(dlg.status.cget("foreground")) == C["red"]
        assert str(dlg.run_btn.cget("state")) == "normal"
        assert dlg.results_text().strip() == ""
        assert len(os.listdir(out)) == 1
        assert app._batch_last == {"csv": src, "folder": out}

    # An output folder that is really a file: a message, no run, and
    # the file is left as it was.
    dlg.csv_entry.delete(0, "end")
    dlg.csv_entry.insert(0, src)
    not_a_folder = os.path.join(tmp, "notes.txt")
    with open(not_a_folder, "w", encoding="utf-8") as f:
        f.write("keep me")
    dlg.folder_entry.delete(0, "end")
    dlg.folder_entry.insert(0, not_a_folder)
    dlg._run()
    assert not dlg.running and dlg._worker is None
    assert dlg.outcomes == [], dlg.outcomes
    assert "is a file, not a folder" in dlg.status.cget("text"), \
        dlg.status.cget("text")
    assert str(dlg.status.cget("foreground")) == C["red"]
    assert str(dlg.run_btn.cget("state")) == "normal"
    with open(not_a_folder, encoding="utf-8") as f:
        assert f.read() == "keep me"
    assert len(os.listdir(out)) == 1
    dlg.folder_entry.delete(0, "end")
    dlg.folder_entry.insert(0, out)

    # The window stays alive during a run: with the worker held inside
    # the first row, events are still handled, progress is shown, and a
    # second click on Generate starts nothing.
    big = os.path.join(tmp, "big.csv")
    with open(big, "w", encoding="utf-8", newline="") as f:
        f.write("Hostname,Model,Profile,Management IP,Mask,Gateway\n")
        for i in range(1, 6):
            f.write(f"hold-sw-{i:02d},Batch-Test-Model,Batch Test Site,"
                    f"10.0.1.{i},255.255.255.0,10.0.0.1\n")
    dlg.csv_entry.delete(0, "end")
    dlg.csv_entry.insert(0, big)
    entered, release = threading.Event(), threading.Event()
    real_render = batch.render_config
    def held_render(*a, **k):
        entered.set()
        assert release.wait(30)
        return real_render(*a, **k)
    batch.render_config = held_render
    try:
        dlg._run()
        end = time.monotonic() + 30
        while not entered.is_set():
            assert time.monotonic() < end, "worker never started"
            root.update()
            time.sleep(0.01)
        assert threading.current_thread() is threading.main_thread()
        ticks = []
        root.after(0, ticks.append, 1)
        for _ in range(10):
            root.update()
            time.sleep(0.01)
        assert ticks == [1], "window did not handle events during the run"
        assert dlg.running and dlg.outcomes == []
        assert "of 5" in dlg.status.cget("text"), dlg.status.cget("text")
        worker = dlg._worker
        dlg._run()                      # ignored while one is running
        assert dlg._worker is worker
    finally:
        release.set()
    finish(dlg)
    batch.render_config = real_render
    assert [o["status"] for o in dlg.outcomes] == ["written"] * 5
    assert "5 written, 0 skipped, 0 failed" in dlg.status.cget("text")
    assert dlg.results_text().count("Written") == 5

    # Closing the dialog partway stops the run after the row in hand:
    # the rows not reached are never written.
    stop_out = os.path.join(tmp, "stopped")
    dlg.folder_entry.delete(0, "end")
    dlg.folder_entry.insert(0, stop_out)
    entered.clear()
    release.clear()
    batch.render_config = held_render
    try:
        dlg._run()
        end = time.monotonic() + 30
        while not entered.is_set():
            assert time.monotonic() < end, "worker never started"
            root.update()
            time.sleep(0.01)
        worker = dlg._worker
        dlg.dlg.destroy()
        root.update()
    finally:
        release.set()
    worker.join(30)
    assert not worker.is_alive()
    batch.render_config = real_render
    root.update()                       # no late callback into a dead window
    assert len(os.listdir(stop_out)) == 1, os.listdir(stop_out)
root.destroy()
print("BATCH_OK")
"""

# Opens File > Snapshots and takes, restores and auto-takes snapshots.
# The data folder is repointed at a temp copy of the bundled data before
# the app is imported, so the real settings files are never touched, and
# the pop-ups are replaced so nothing waits for a click.
_SNAPSHOTS = r"""
import os
import sys
import tempfile
import tkinter as tk
import zipfile
try:
    root = tk.Tk()
except tk.TclError:
    sys.exit(99)
root.withdraw()
tmp = tempfile.TemporaryDirectory()
from netforge.data import storage
storage.DATA_DIR = os.path.join(tmp.name, "data")
import netforge.app as appmod
import netforge.ui.snapshots_dialog as dlgmod
from netforge.data import snapshots
assert appmod.DATA_DIR == storage.DATA_DIR
assert os.path.isfile(os.path.join(storage.DATA_DIR, "models.json"))

asked, told, answer = [], [], [True]
def fake_ask(title, msg):
    asked.append((title, msg))
    return answer[0]
appmod._ask = dlgmod._ask = fake_ask
appmod._dialog = lambda title, msg, kind="info": told.append((title, kind))

MODEL = {"provision": "c9300-48p", "stack_members": 1,
         "port_groups": [{"prefix": "GigabitEthernet1/0/",
                          "start": 1, "end": 48}]}
def set_marker(name):
    models = {k: v for k, v in storage.load_json("models.json", {}).items()
              if not k.startswith("Snap-")}
    models[name] = MODEL
    storage.save_json("models.json", models)
def markers():
    return sorted(k for k in storage.load_json("models.json", {})
                  if k.startswith("Snap-"))

app = appmod.App(root)
menu = app._file_menu
labels = [menu.entrycget(i, "label") if menu.type(i) == "command" else ""
          for i in range(menu.index("end") + 1)]
assert labels.count("Snapshots...") == 1, labels
at = labels.index("Snapshots...")
assert labels[at - 1] == "Import Settings...", labels

menu.invoke(at)
dlg = app._snapshots_dialog
assert dlg is not None and dlg.dlg.winfo_exists()
root.update()
assert dlg.rows_text() == []

# Nothing selected: a message, no confirmation, nothing changed.
dlg._restore()
assert asked == [] and "Select a snapshot" in dlg.status.cget("text")

# Take: one row showing its date and size.
set_marker("Snap-A")
dlg._take()
rows = dlg.rows_text()
assert len(rows) == 1 and len(snapshots.list_snapshots()) == 1, rows
date_a = snapshots.list_snapshots()[0]["created"].strftime(
    "%Y-%m-%d %H:%M:%S")
assert rows[0].startswith(date_a), rows
assert rows[0].rstrip().endswith(("KB", "MB", " B")), rows
assert "Snapshot taken" in dlg.status.cget("text")

# Restore, answering No: asked with the date, nothing changed.
set_marker("Snap-B")
dlg.select(0)
answer[0] = False
dlg._restore()
assert len(asked) == 1 and date_a in asked[0][1], asked
assert markers() == ["Snap-B"] and len(dlg.rows_text()) == 1

# Restore, answering Yes: files back, tabs reloaded, undo snapshot listed.
answer[0] = True
old_tab = app.gen_tab
dlg._restore()
root.update()
assert date_a in asked[1][1], asked
assert markers() == ["Snap-A"], markers()
assert "Snap-A" in app.models and "Snap-B" not in app.models
assert app.gen_tab is not old_tab and len(app.nb.tabs()) >= 5
assert len(dlg.rows_text()) == 2, dlg.rows_text()
assert "Restored" in dlg.status.cget("text")
assert dlg.dlg.winfo_exists()

# Import Settings snapshots the current settings before overwriting.
src = os.path.join(tmp.name, "incoming.zip")
with zipfile.ZipFile(src, "w") as zf:
    zf.writestr("models.json", '{"Snap-Imported": {}}')
app._import_settings_from_path(src)
root.update()
assert markers() == ["Snap-Imported"], markers()
assert list(app.models) == ["Snap-Imported"]
snaps = snapshots.list_snapshots()
assert len(snaps) == 3, snaps
with zipfile.ZipFile(snaps[0]["path"]) as zf:
    before = zf.read("models.json").decode("utf-8")
assert "Snap-A" in before and "Snap-Imported" not in before
assert told[-1] == ("Imported", "info"), told

# Declining the import takes no snapshot.
answer[0] = False
app._import_settings_from_path(src)
assert len(snapshots.list_snapshots()) == 3
answer[0] = True

# An import that overwrites the theme: shown at once, and the snapshot
# taken before it brings the previous theme back, custom themes included.
from netforge.ui.theme import C, THEMES
def theme_labels():
    m = app._theme_menu
    return [m.entrycget(i, "label") for i in range(m.index("end") + 1)
            if m.type(i) == "radiobutton"]
mine = dict(THEMES["default"], name="Mine", bg="#123456")
storage.save_json("theme.json", {"theme": "mine",
                                 "custom_themes": {"mine": mine}})
app._reload_settings()
assert C["bg"] == "#123456" and "Mine" in theme_labels()
themed = os.path.join(tmp.name, "themed.zip")
with zipfile.ZipFile(themed, "w") as zf:
    zf.writestr("theme.json", '{"theme": "light", "custom_themes": {}}')
app._import_settings_from_path(themed)
root.update()
assert told[-1] == ("Imported", "info"), told
assert storage.load_json("theme.json")["theme"] == "light"
assert C["bg"] == THEMES["light"]["bg"] and app._theme_var.get() == "light"
assert "Mine" not in theme_labels()
dlg.refresh()
assert len(dlg.rows_text()) == 4
dlg.select(0)
dlg._restore()
root.update()
assert "Restored" in dlg.status.cget("text"), dlg.status.cget("text")
assert storage.load_json("theme.json") == {
    "theme": "mine", "custom_themes": {"mine": mine}}
assert C["bg"] == "#123456" and app._theme_var.get() == "mine"
assert "Mine" in theme_labels()
# Back to the import's settings, leaving three snapshots as before.
dlg.select(0)
dlg._restore()
root.update()
assert C["bg"] == THEMES["light"]["bg"] and "Mine" not in theme_labels()
for snap in snapshots.list_snapshots()[:3]:
    os.remove(snap["path"])
assert len(snapshots.list_snapshots()) == 3

# No snapshot, no import: a snapshot that can't be written stops it.
real_create = snapshots.create_snapshot
def broken(now=None):
    raise OSError("disk full")
snapshots.create_snapshot = broken
set_marker("Snap-C")
app._import_settings_from_path(src)
assert markers() == ["Snap-C"], markers()
assert told[-1] == ("Import Error", "error"), told
# ... and the dialog reports it instead of raising.
dlg._take()
assert "Could not take a snapshot" in dlg.status.cget("text")
snapshots.create_snapshot = real_create

# Tabs that fail to rebuild after a restore: the files are restored all
# the same, so the dialog says so and lists the undo snapshot.
dlg.refresh()
before_rows = len(dlg.rows_text())
target = snapshots.list_snapshots()[0]
with zipfile.ZipFile(target["path"]) as zf:
    wanted = sorted(k for k in __import__("json").loads(
        zf.read("models.json").decode("utf-8")) if k.startswith("Snap-"))
set_marker("Snap-D")
assert wanted != ["Snap-D"], wanted
real_rebuild = app._rebuild_tabs
def broken_rebuild():
    raise RuntimeError("tab went wrong")
app._rebuild_tabs = broken_rebuild
dlg.select(0)
dlg._restore()      # must not raise
app._rebuild_tabs = real_rebuild
assert markers() == wanted, markers()
assert len(dlg.rows_text()) == before_rows + 1, dlg.rows_text()
text = dlg.status.cget("text")
assert "was restored" in text and "tab went wrong" in text, text
assert "Restart NetForge" in text, text
assert dlg.dlg.winfo_exists()
# Put things back as the checks below expect them.
os.remove(snapshots.list_snapshots()[0]["path"])
set_marker("Snap-C")
app._reload_settings()

# A snapshot that vanished after it was listed (another window pruned
# it): reported in the dialog, settings untouched, list brought up to date.
dlg.refresh()
dlg.select(0)
os.remove(dlg.snaps[0]["path"])
dlg._restore()
assert "Could not restore" in dlg.status.cget("text")
assert markers() == ["Snap-C"] and len(dlg.rows_text()) == 2

# Leftovers of a run that stopped partway, and files that aren't
# snapshots, are not listed.
folder = snapshots.snapshots_dir()
for stray in ("snapshot-20250101-000000-000000.zip.tmp", "notes.txt"):
    open(os.path.join(folder, stray), "w").close()
dlg.refresh()
assert len(dlg.rows_text()) == 2

dlg.dlg.destroy()
root.destroy()
tmp.cleanup()
print("SNAPSHOTS_OK")
"""


# Filters the Switch Models, Interface Roles and Site Profiles lists with
# their search boxes, then edits, renames, duplicates and deletes the one item left
# showing and checks the right entry changed. Runs on a temp data folder.
_FILTER = r"""
import os
import sys
import tempfile
import tkinter as tk
try:
    root = tk.Tk()
except tk.TclError:
    sys.exit(99)
root.withdraw()
tmp = tempfile.TemporaryDirectory()
from netforge.data import storage
storage.DATA_DIR = os.path.join(tmp.name, "data")
import netforge.app as appmod
import netforge.tabs.models as mmod
import netforge.tabs.roles as rmod
import netforge.tabs.profiles as pmod
import netforge.ui.helpers as hmod
for mod in (mmod, rmod, pmod, hmod):
    mod._dialog = lambda *a, **k: None
    mod._ask = lambda *a, **k: True

app = appmod.App(root)

def press_escape(box):
    # Call the Escape binding directly: a withdrawn window can't take
    # keyboard focus, and the test must not grab the desktop's.
    import re
    cmd = re.search(r"\[(\S+)", box.entry.bind("<Escape>")).group(1)
    assert box.entry.tk.call(cmd) == "break"

def check(tab, store, fname, edit, changed):
    store.clear()
    for n in ("Alpha-One", "Beta-Two", "beta-Three", "Gamma"):
        store[n] = {}
    tab._refresh()
    lb, box = tab.lb, tab.search
    assert lb.names() == ["Alpha-One", "Beta-Two", "beta-Three", "Gamma"]

    # case-insensitive substring
    box.set("BETA")
    assert lb.names() == ["Beta-Two", "beta-Three"], lb.names()
    box.set("  ta-th ")
    assert lb.names() == ["beta-Three"], lb.names()

    # select + save: the one remaining row is data index 2, list index 0
    lb._click(lb.names()[0])
    assert tab.name_e.get() == "beta-Three"
    edit(tab)
    tab._save()
    assert changed(store["beta-Three"]), store
    for other in ("Alpha-One", "Beta-Two", "Gamma"):
        assert store[other] == {}, (other, store)
    assert changed(storage.load_json(fname, {})["beta-Three"])
    assert lb.names() == ["beta-Three"] and lb.get_selected() == "beta-Three"

    # narrowing the search until the open item is hidden must not make
    # Save act on another item or leave a stale copy behind
    box.set("gam")
    assert lb.names() == ["Gamma"] and lb.get_selected() is None
    tab.name_e.delete(0, "end"); tab.name_e.insert(0, "Delta")
    tab._save()
    assert "beta-Three" not in store and changed(store["Delta"]), store
    assert store["Gamma"] == {} and len(store) == 4
    # the renamed item no longer matched, so the search was dropped
    assert box.query() == "" and lb.get_selected() == "Delta"

    # duplicate under a filter copies the shown item
    box.set("alpha")
    lb._click("Alpha-One")
    tab._duplicate()
    copies = [n for n in store if n != "Alpha-One" and "Alpha-One" in n]
    assert len(copies) == 1 and len(store) == 5, store
    assert lb.get_selected() == copies[0]

    # checks survive typing for rows still shown, and are dropped for
    # rows filtered out, so Delete never removes something out of sight
    box.set("")
    tab._new()
    lb.select_all()
    assert len(lb.get_checked()) == 5
    box.set("gamma")
    assert lb.get_checked() == ["Gamma"]
    tab._delete()
    assert "Gamma" not in store and len(store) == 4, store
    assert "Gamma" not in storage.load_json(fname, {})

    # delete by selection under a filter
    box.set("two")
    lb._click(lb.names()[0])
    tab._delete()
    assert sorted(store) == sorted(["Alpha-One", copies[0], "Delta"]), store

    # Escape clears the search and the whole list comes back
    box.set("zzz")
    assert lb.names() == []
    press_escape(box)
    assert box.var.get() == "" and len(lb.names()) == 3, lb.names()

    # a brand-new item stays loaded after Save, so a second Save under
    # another name renames it; New starts a separate item
    tab._new()
    tab.name_e.insert(0, "Fresh")
    edit(tab)
    tab._save()
    assert len(store) == 4 and lb.get_selected() == "Fresh", store
    tab.name_e.delete(0, "end"); tab.name_e.insert(0, "Fresher")
    tab._save()
    assert "Fresh" not in store and changed(store["Fresher"]), store
    assert len(store) == 4 and lb.get_selected() == "Fresher", store
    assert sorted(storage.load_json(fname, {})) == sorted(store)
    tab._new()
    tab.name_e.insert(0, "Fresh")
    tab._save()
    assert "Fresher" in store and "Fresh" in store and len(store) == 5, store

def edit_model(tab):
    tab.provision_e.delete(0, "end"); tab.provision_e.insert(0, "c9300-24s")
def edit_role(tab):
    tab.cmds.delete("1.0", "end"); tab.cmds.insert("1.0", "switchport mode access")

check(app.models_tab, app.models, "models.json", edit_model,
      lambda m: m.get("provision") == "c9300-24s")
check(app.roles_tab, app.roles, "roles.json", edit_role,
      lambda r: r.get("commands") == "switchport mode access")

def edit_profile(tab):
    tab.domain_e.delete(0, "end"); tab.domain_e.insert(0, "lab.example")
check(app.profiles_tab, app.profiles, "profiles.json", edit_profile,
      lambda p: p.get("domain_name") == "lab.example")

# Hide / unhide while filtered only touches items that are still shown -
# checked rows first, else the selected row - on each tab with a search box.
def check_hide(tab, store, category):
    lb, box = tab.lb, tab.search
    store.clear()
    for n in ("Alpha-One", "Beta-Two", "beta-Three", "Gamma"):
        store[n] = {}
    app.hidden[category] = set()
    tab.show_hidden.set(False)
    box.set("")
    tab._new()
    tab._refresh()
    lb.select_all()
    box.set("beta")
    tab._toggle_hide()
    assert app.hidden[category] == {"Beta-Two", "beta-Three"}, app.hidden
    assert sorted(storage.load_json("hidden.json", {})[category]) == [
        "Beta-Two", "beta-Three"]
    assert lb.names() == [] and box.query() == "beta"
    tab.show_hidden.set(True)
    tab._refresh()
    assert lb.names() == ["Beta-Two", "beta-Three"], lb.names()
    # unhide by selection: the hidden row filtered out stays hidden
    box.set("THREE")
    lb._click(lb.names()[0])
    tab._toggle_hide()
    assert app.hidden[category] == {"Beta-Two"}, app.hidden
    assert sorted(storage.load_json("hidden.json", {})[category]) == [
        "Beta-Two"]
    assert lb.names() == ["beta-Three"] and lb.get_selected() == "beta-Three"
    # a checked mix of hidden and shown rows is all hidden, and the
    # checked rows the search filtered out are left as they were
    box.set("")
    assert lb.names() == ["Alpha-One", "Beta-Two", "beta-Three", "Gamma"]
    tab._new()
    lb.select_all()
    box.set("beta")
    tab._toggle_hide()
    assert app.hidden[category] == {"Beta-Two", "beta-Three"}, app.hidden
    box.set("")
    tab.show_hidden.set(False)
    tab._refresh()
    assert lb.names() == ["Alpha-One", "Gamma"], lb.names()

check_hide(app.models_tab, app.models, "models")
check_hide(app.roles_tab, app.roles, "roles")
check_hide(app.profiles_tab, app.profiles, "profiles")

root.destroy()
tmp.cleanup()
print("FILTER_OK")
"""


# Walks the Generate wizard to Step 3 and checks the dry-run summary: filled
# in when the step is entered, refreshed by Generate with what was typed on
# the step, and harmless when the chosen model no longer exists. The model
# and profile are added in memory only and pop-ups are replaced.
_SUMMARY = r"""
import sys
import tkinter as tk
try:
    root = tk.Tk()
except tk.TclError:
    sys.exit(99)
root.withdraw()
import netforge.tabs.generate as gmod
from netforge.app import App

gmod._dialog = lambda *a, **k: None
gmod._ask = lambda *a, **k: True

app = App(root)
app.models["Sum-Model"] = {"stack_members": 2, "port_groups": [
    {"prefix": "GigabitEthernet1/0/", "start": 1, "end": 4}]}
app.profiles["Sum-L3"] = {
    "layer3": True, "mgmt_vlan": "10",
    "l3_sections": {"loopback": {"enabled": True}},
    "port_assignments": [
        {"interfaces": "GigabitEthernet1/0/1", "role": "Sum-Role"},
        {"interfaces": "GigabitEthernet1/0/9", "role": "Sum-Role"}]}
app.roles["Sum-Role"] = {"commands": "description {{ nope }}"}
tab = app.gen_tab
tab.refresh_combos()
assert tab.summary_var.get() == "", tab.summary_var.get()
tab.model_cb.set("Sum-Model")
tab.profile_cb.set("Sum-L3")
tab._step1_next()
tab._step2_next()
text = tab.summary_var.get()
assert "Model: Sum-Model (stack of 2)" in text, text
assert "Ports: 2 assigned, " in text, text
assert "Loopback0 address: not set" in text, text
assert "nope" in text and "GigabitEthernet1/0/9 is not on" in text, text

# The panel sits between the form and the button row.
tab.update_idletasks()
panel = tab.summary_lbl.master
assert panel.winfo_manager() == "pack" and panel.pack_info()["side"] == "bottom"

# Generate re-reads the step's own fields.
app._push_recent = lambda *a, **k: None   # keep data/recent.json untouched
tab.hostname.insert(0, "sw1")
loopback0 = tab.l3_gen_grids["loopback"].rows[0]["fields"]["ip"]
loopback0.insert(0, "10.9.8.7")
text = tab.summary_var.get()
assert "Loopback0 address: not set" in text, text   # typing alone changes nothing
tab._generate()
text = tab.summary_var.get()
assert "Loopback0 address: 10.9.8.7" in text, text

# A model deleted under the wizard: a hint, not a crash.
del app.models["Sum-Model"]
tab._refresh_summary()
assert tab.summary_var.get().startswith("Select a model"), tab.summary_var.get()
root.destroy()
print("SUMMARY_OK")
"""

# Presses "Compare with file..." on the Generate tab's preview step: with
# no preview, with a file that differs, with one that only differs in line
# endings and trailing spaces, with a byte-order mark and in Windows-1252,
# with the file picker cancelled and with a file that can't be read. The
# file picker and pop-ups are replaced so nothing waits for a click, and
# the files live in a temp folder.
_COMPARE = r"""
import os
import sys
import tempfile
import tkinter as tk
try:
    root = tk.Tk()
except tk.TclError:
    sys.exit(99)
root.withdraw()
import netforge.tabs.generate as gmod
from netforge.app import App
from netforge.ui.theme import C

told, picked = [], [""]
gmod._dialog = lambda title, msg, kind="info": told.append((title, kind))
gmod.filedialog.askopenfilename = lambda **kw: picked[0]

app = App(root)
tab = app.gen_tab

def buttons(w):
    out = []
    for c in w.winfo_children():
        if c.winfo_class() == "TButton":
            out.append(c)
        out.extend(buttons(c))
    return out
btn = [b for b in buttons(tab.step_frames[2])
       if b.cget("text") == "Compare with file..."]
assert len(btn) == 1, btn

# Nothing generated yet: a message, no dialog.
picked[0] = "should-not-be-opened.txt"
btn[0].invoke()
assert told == [("Empty", "info")], told
assert tab._diff_dialog is None

tab.preview.configure(state="normal")
tab.preview.insert("1.0", "hostname sw-01\nvlan 10\n name USERS\nend\n")
tab.preview.configure(state="disabled")

tmp = tempfile.TemporaryDirectory()
def write(name, data):
    path = os.path.join(tmp.name, name)
    with open(path, "wb") as f:
        f.write(data)
    return path

# A different file: the diff, coloured from the theme, read-only.
picked[0] = write("old.txt", b"hostname sw-01\r\nvlan 10\r\n name STAFF\r\nend\r\n")
btn[0].invoke()
dlg = tab._diff_dialog
assert dlg is not None and dlg.dlg.winfo_exists()
text = dlg.text
body = text.get("1.0", "end")
assert "- name STAFF" in body and "+ name USERS" in body, body
assert "--- old.txt" in body and "+++ current preview" in body, body
assert str(text.cget("state")) == "disabled"
def tagged(tag):
    r = text.tag_ranges(tag)
    return [text.get(r[i], r[i + 1]) for i in range(0, len(r), 2)]
assert tagged("added") == ["+ name USERS\n"], tagged("added")
assert tagged("removed") == ["- name STAFF\n"], tagged("removed")
assert text.tag_cget("added", "foreground") == C["green"]
assert text.tag_cget("removed", "foreground") == C["red"]
assert "1 added, 1 removed" in dlg.summary.cget("text")
# Short lines fit, so the bar along the bottom has nothing to scroll.
dlg.dlg.update()
assert str(text.cget("wrap")) == "none"
assert text.hscroll.winfo_ismapped()
assert tuple(text.hscroll.get()) == (0.0, 1.0), text.hscroll.get()
dlg.dlg.destroy()

# A line wider than the window: the bar along the bottom reaches its end.
long_line = " description " + "x" * 400 + " LINE-END"
picked[0] = write("long.txt",
                  b"hostname sw-01\nvlan 10\n name USERS\n"
                  + long_line.encode() + b"\nend\n")
btn[0].invoke()
dlg = tab._diff_dialog
text = dlg.text
dlg.dlg.update()
assert "-" + long_line in text.get("1.0", "end")
first, last = text.hscroll.get()
assert first == 0.0 and last < 1.0, (first, last)
row = text.search("LINE-END", "1.0")
assert row and text.bbox(row) is None, text.bbox(row)
# Drag the bar itself to the far right, through the command it is wired to.
text.tk.call(text.hscroll.cget("command"), "moveto", "1.0")
dlg.dlg.update()
assert text.hscroll.get()[1] == 1.0, text.hscroll.get()
assert text.bbox(row) is not None
dlg.dlg.destroy()

# Same config with CRLF endings and trailing spaces: no differences.
picked[0] = write("same.txt", b"hostname sw-01  \r\nvlan 10\r\n name USERS\t\r\nend\r\n\r\n")
btn[0].invoke()
dlg = tab._diff_dialog
assert dlg.diff == []
assert "No differences." in dlg.summary.cget("text")
assert dlg.text.get("1.0", "end").strip() == "No differences."
assert str(dlg.text.cget("state")) == "disabled"
dlg.dlg.destroy()

# Same config with a byte-order mark, or in Windows-1252: no differences.
tab.preview.configure(state="normal")
tab.preview.insert("3.end", " CAF\u00c9")
tab.preview.configure(state="disabled")
same = "hostname sw-01\nvlan 10\n name USERS CAF\u00c9\nend\n"
for enc in ("utf-8-sig", "cp1252"):
    picked[0] = write(enc + ".txt", same.encode(enc))
    btn[0].invoke()
    dlg = tab._diff_dialog
    assert dlg.diff == [], (enc, ascii(dlg.diff))
    dlg.dlg.destroy()

# Picker cancelled, then a file that isn't there: no new dialog.
tab._diff_dialog = None
picked[0] = ""
btn[0].invoke()
assert tab._diff_dialog is None and len(told) == 1, told
picked[0] = os.path.join(tmp.name, "gone.txt")
btn[0].invoke()
assert tab._diff_dialog is None
assert told[-1] == ("Compare with File", "error"), told

# The preview itself is untouched.
assert tab.preview.get("1.0", "end").strip().endswith("end")

root.destroy()
tmp.cleanup()
print("COMPARE_OK")
"""


# Presses Export... and Import... on the Switch Models, Interface Roles
# and Site Profiles tabs: a role is exported, deleted and imported back
# equal; a name clash is cancelled, overwritten and imported under a new
# name; a profile import warns about roles that don't exist. File pickers
# and pop-ups are replaced, and data and files live in a temp folder.
_PARTIAL = r"""
import json
import os
import sys
import tempfile
import tkinter as tk
try:
    root = tk.Tk()
except tk.TclError:
    sys.exit(99)
root.withdraw()
tmp = tempfile.TemporaryDirectory()
from netforge.data import storage
storage.DATA_DIR = os.path.join(tmp.name, "data")
import netforge.app as appmod
import netforge.tabs.models as mmod
import netforge.tabs.roles as rmod
import netforge.tabs.profiles as pmod
import netforge.ui.helpers as hmod
import netforge.ui.partial_io as pio

told, save_to, open_from, clash, asked = [], [""], [""], [None], []
for mod in (mmod, rmod, pmod, hmod):
    mod._dialog = lambda *a, **k: None
    mod._ask = lambda *a, **k: True
pio._dialog = lambda title, msg, kind="info": told.append((title, kind, msg))
# What was shown while exporting, in order: ("warn", text) and ("picker",).
steps, go_on = [], [True]
def fake_warn(title, msg):
    steps.append(("warn", msg))
    return go_on[0]
pio._ask = fake_warn
def fake_picker(**kw):
    steps.append(("picker",))
    return save_to[0]
pio.filedialog.asksaveasfilename = fake_picker
pio.filedialog.askopenfilename = lambda **kw: open_from[0]
def fake_clash(kind, name, suggestion):
    asked.append((kind, name, suggestion))
    answer = clash[0]
    return answer.pop(0) if isinstance(answer, list) else answer
real_clash = pio._ask_clash
pio._ask_clash = fake_clash

app = appmod.App(root)
out = os.path.join(tmp.name, "out")
os.makedirs(out)

def buttons(w):
    found = []
    for c in w.winfo_children():
        if c.winfo_class() == "TButton":
            found.append(c)
        found.extend(buttons(c))
    return found
def button(tab, text):
    hit = [b for b in buttons(tab) if b.cget("text") == text]
    assert len(hit) == 1, (text, hit)
    return hit[0]

# Every tab has the two buttons right after Duplicate.
for tab in (app.models_tab, app.roles_tab, app.profiles_tab):
    dup = button(tab, "Duplicate")
    row = [b.cget("text") for b in buttons(dup.master)]
    i = row.index("Duplicate")
    assert row[i + 1:i + 3] == ["Export...", "Import..."], row

# ---- role: export, delete, import back, equal ----
tab, store = app.roles_tab, app.roles
store.clear()
ROLE = {"commands": "switchport mode access\n spanning-tree portfast",
        "requires_ip": True}
store["Access Port"] = json.loads(json.dumps(ROLE))
store["Trunk"] = {"commands": "switchport mode trunk"}
storage.save_json("roles.json", store)
tab._refresh(); tab._new()

# nothing selected, then the picker cancelled: no file
save_to[0] = os.path.join(out, "never.json")
button(tab, "Export...").invoke()
assert told[-1][0] == "No Selection" and not os.listdir(out), told
tab.lb._click("Access Port")
save_to[0] = ""
button(tab, "Export...").invoke()
assert len(told) == 1 and not os.listdir(out)

role_file = save_to[0] = os.path.join(out, "access.role.json")
button(tab, "Export...").invoke()
assert told[-1][0] == "Exported" and "plain text" not in told[-1][2], told
with open(role_file, encoding="utf-8") as f:
    payload = json.load(f)
assert payload["kind"] == "role" and payload["name"] == "Access Port"
assert payload["data"] == ROLE

tab._delete()
assert "Access Port" not in store
assert "Access Port" not in storage.load_json("roles.json", {})

# picker cancelled: nothing happens
open_from[0] = ""
n = len(told)
button(tab, "Import...").invoke()
assert len(told) == n and "Access Port" not in store

open_from[0] = role_file
button(tab, "Import...").invoke()
assert store["Access Port"] == ROLE, store
assert storage.load_json("roles.json", {})["Access Port"] == ROLE
assert store["Trunk"] == {"commands": "switchport mode trunk"}
assert told[-1][:2] == ("Imported", "info") and "imported" in told[-1][2]
assert tab.lb.get_selected() == "Access Port" and not asked
assert tab.name_e.get() == "Access Port"
assert tab.cmds.get("1.0", "end").strip() == ROLE["commands"]

# ---- name clash: cancel, overwrite, new name ----
EDITED = {"commands": "shutdown"}
store["Access Port"] = dict(EDITED)
storage.save_json("roles.json", store)
tab.lb._click("Access Port")
n = len(told)
clash[0] = None
button(tab, "Import...").invoke()
assert asked[-1] == ("role", "Access Port", "Access Port (2)"), asked
assert store["Access Port"] == EDITED and len(told) == n
assert storage.load_json("roles.json", {})["Access Port"] == EDITED

clash[0] = ("overwrite", None)
button(tab, "Import...").invoke()
assert store["Access Port"] == ROLE and len(store) == 2, store
assert storage.load_json("roles.json", {})["Access Port"] == ROLE
assert "replaced" in told[-1][2], told[-1]
# the form showed the old text; it now shows the imported one
assert tab.cmds.get("1.0", "end").strip() == ROLE["commands"]

clash[0] = ("rename", "Access Port (2)")
button(tab, "Import...").invoke()
assert store["Access Port (2)"] == ROLE and len(store) == 3, store
assert storage.load_json("roles.json", {})["Access Port (2)"] == ROLE
assert tab.lb.get_selected() == "Access Port (2)"

# a new name that is taken too asks again, about that name
clash[0] = [("rename", "Trunk"), None]
before = json.dumps(store, sort_keys=True)
n = len(asked)
button(tab, "Import...").invoke()
assert [a[1] for a in asked[n:]] == ["Access Port", "Trunk"], asked[n:]
assert json.dumps(store, sort_keys=True) == before

# a hidden role, with a search that hides it: both give way
clash[0] = ("overwrite", None)
app.toggle_hidden("roles", "Access Port")
tab.search.set("zzz")
assert tab.lb.names() == []
button(tab, "Import...").invoke()
assert not app.is_hidden("roles", "Access Port")
assert tab.search.query() == "" and tab.lb.get_selected() == "Access Port"

# ---- a role file on the Models tab, and a damaged file ----
models_before = json.dumps(app.models, sort_keys=True)
button(app.models_tab, "Import...").invoke()
assert told[-1][:2] == ("Import", "error"), told[-1]
assert "holds a role, not a model" in told[-1][2]
bad = os.path.join(out, "bad.json")
with open(bad, "w", encoding="utf-8") as f:
    f.write("{not json")
open_from[0] = bad
button(app.models_tab, "Import...").invoke()
assert told[-1][:2] == ("Import", "error"), told[-1]
assert json.dumps(app.models, sort_keys=True) == models_before

# ---- model round trip ----
tab, store = app.models_tab, app.models
store.clear()
MODEL = {"provision": "c9300-24s", "stack_members": 2,
         "port_groups": [{"prefix": "GigabitEthernet1/0/", "start": 1, "end": 24}]}
store["C9300"] = json.loads(json.dumps(MODEL))
storage.save_json("models.json", store)
tab._refresh(); tab.lb._click("C9300")
model_file = save_to[0] = os.path.join(out, "c9300.model.json")
button(tab, "Export...").invoke()
tab._delete()
assert "C9300" not in store
open_from[0] = model_file
button(tab, "Import...").invoke()
assert store["C9300"] == MODEL and tab.provision_e.get() == "c9300-24s"
assert storage.load_json("models.json", {})["C9300"] == MODEL
assert "C9300" in app.gen_tab.model_cb["values"]

# roles and models hold no passwords, so exporting them never warns
assert steps and all(s == ("picker",) for s in steps), steps

# ---- profile: plain-text warning on export, missing roles on import ----
tab, store = app.profiles_tab, app.profiles
store.clear()
PROFILE = {"domain_name": "lab.example", "credentials": {
    "enable_secret": "s3cret-enable", "users": [
        {"name": "admin", "password": "s3cret-user", "privilege": 15}]},
    "port_assignments": [
    {"ports": "1-4", "role": "Access Port", "description": "users"},
    {"ports": "5", "role": "Ghost Role", "description": "gone"},
    {"ports": "6", "role": "unassigned", "description": ""}]}
store["Site A"] = json.loads(json.dumps(PROFILE))
storage.save_json("profiles.json", store)
tab._refresh(); tab.lb._click("Site A")
profile_file = save_to[0] = os.path.join(out, "site-a.profile.json")

# saying no to the warning: no file picker, no file, no message
steps.clear(); go_on[0] = False
n = len(told)
button(tab, "Export...").invoke()
assert [s[0] for s in steps] == ["warn"], steps
assert "Site A" in steps[0][1] and "plain text" in steps[0][1], steps
assert len(told) == n and not os.path.exists(profile_file)

# going on, then cancelling the picker: still no file
steps.clear(); go_on[0] = True
save_to[0] = ""
button(tab, "Export...").invoke()
assert [s[0] for s in steps] == ["warn", "picker"], steps
assert len(told) == n and not os.path.exists(profile_file)

# going on and picking a file: warned before it is written
steps.clear()
save_to[0] = profile_file
button(tab, "Export...").invoke()
assert [s[0] for s in steps] == ["warn", "picker"], steps
with open(profile_file, encoding="utf-8") as f:
    assert json.load(f)["data"] == PROFILE
assert told[-1][0] == "Exported" and "plain text" in told[-1][2], told[-1]
tab._delete()
assert "Site A" not in store
open_from[0] = profile_file
button(tab, "Import...").invoke()
assert store["Site A"] == PROFILE
assert storage.load_json("profiles.json", {})["Site A"] == PROFILE
title, kind, msg = told[-1]
assert (title, kind) == ("Imported", "warning"), told[-1]
assert "Ghost Role" in msg and "Access Port" not in msg, msg
assert "Site A" in app.gen_tab.profile_cb["values"]

# with the role present there is nothing to warn about
app.roles["Ghost Role"] = {"commands": "shutdown"}
storage.save_json("roles.json", app.roles)
clash[0] = ("overwrite", None)
button(tab, "Import...").invoke()
assert told[-1][:2] == ("Imported", "info"), told[-1]

# ---- the real clash dialog: each button gives its answer ----
# The window is kept off the desktop and "waiting" presses a button.
press = [None]
class Hidden(tk.Toplevel):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.withdraw()
    def grab_set(self):
        pass
    def wait_window(self, window=None):
        text, typed = press[0]
        if typed is not None:
            entry = [w for w in self.winfo_children()[1].winfo_children()
                     if w.winfo_class() == "TEntry"][0]
            assert entry.get() == "Trunk (2)", entry.get()
            entry.delete(0, "end"); entry.insert(0, typed)
        [b for b in buttons(self) if b.cget("text") == text][0].invoke()
        if self.winfo_exists():
            self.destroy()
pio.tk.Toplevel = Hidden
def answer(text, typed=None):
    press[0] = (text, typed)
    return real_clash("role", "Trunk", "Trunk (2)")
assert answer("Overwrite") == ("overwrite", None)
assert answer("Cancel") is None
assert answer("Import as New Name", "  Uplink ") == ("rename", "Uplink")
assert answer("Import as New Name", "   ") is None   # blank name: stays open

root.destroy()
tmp.cleanup()
print("PARTIAL_OK")
"""


# Fills in the Generator wizard for a Layer 3 switch (loopback, routed
# uplinks, management VLAN, SVIs, static routes, BGP, per-switch VLANs),
# saves it with File > Save session..., reopens it in a rebuilt app (as
# after a restart) and over a wizard with other values typed in, and
# renders the same config each time. Then opens sessions whose model or
# profile is gone, a cut-short file and files that aren't sessions:
# each is refused with nothing changed. Model, roles and profile exist
# in memory only; data and files live in a temp folder, and the file
# pickers and pop-ups are replaced so nothing waits for a click.
_SESSION = r"""
import json
import os
import sys
import tempfile
import tkinter as tk
try:
    root = tk.Tk()
except tk.TclError:
    sys.exit(99)
root.withdraw()
tmp = tempfile.TemporaryDirectory()
from netforge.data import storage
storage.DATA_DIR = os.path.join(tmp.name, "data")
import netforge.app as appmod
import netforge.tabs.generate as gmod

told, asked, answer, save_to, open_from = [], [], [True], [""], [""]
def fake_ask(title, msg):
    asked.append((title, msg))
    return answer[0]
def fake_dialog(title, msg, kind="info"):
    told.append((title, kind, msg))
appmod._ask = fake_ask
appmod._dialog = fake_dialog
gmod._ask = lambda *a, **k: True
gmod._dialog = fake_dialog
appmod.filedialog.asksaveasfilename = lambda **kw: save_to[0]
appmod.filedialog.askopenfilename = lambda **kw: open_from[0]

app = appmod.App(root)
MODEL, PROFILE = "Session-Test-Model", "Session Test Site"
def add_settings():
    app.models[MODEL] = {
        "provision": "c9300-24p", "stack_members": 2,
        "port_groups": [
            {"prefix": "GigabitEthernet1/0/", "start": 1, "end": 24}]}
    app.roles["Sess Routed"] = {
        "commands": "no switchport\nip address {{ip}} {{mask}}\nno shut",
        "requires_ip": True}
    app.roles["Sess Access"] = {
        "commands": "switchport mode access\n"
                    "switchport access vlan {{user_vlan}}"}
    app.profiles[PROFILE] = {
        "domain_name": "sess.example",
        "vlan_definitions": "vlan 2\n name mgmt\nexit\nvlan 3\n name User\nexit",
        "role_variables": {"user_vlan": "3"},
        "port_assignments": [
            {"interfaces": "GigabitEthernet1/0/1", "role": "Sess Routed",
             "description": "TO-CORE"}],
        "credentials": {"enable_secret": "profsecret", "users": [
            {"name": "profuser", "password": "profpass", "privilege": 15}]},
        "layer3": True, "allow_per_switch_vlans": True,
        "l3_sections": {
            "loopback": {"enabled": True, "ip": "",
                         "mask": "255.255.255.255", "description": "RID"},
            "routed_mgmt": {"enabled": True, "interface": "", "ip": "",
                            "mask": "255.255.255.252",
                            "description": "Uplink"},
            "mgmt_svi": {"enabled": True, "vlan": "2", "ip": "",
                         "mask": "255.255.255.248",
                         "description": "Switch MGMT"}},
        "svis": [{"vlan": "3", "description": "User_Gateway",
                  "helper_addresses": [], "mask": "255.255.255.0"}],
        "ospf": {"enabled": True, "process_id": "1",
                 "passive_default": False, "passive_interfaces": [],
                 "networks": []},
        "bgp": {"instances": [{"local_asn": "65000", "peer_asn": "65001",
                               "slots": [{"peer_asn": "65001",
                                          "description": "ISP_Peer"}]}]}}
add_settings()

def put(w, text):
    w.delete(0, "end")
    w.insert(0, text)

tab = app.gen_tab
tab.model_cb.set(MODEL)
tab.profile_cb.set(PROFILE)
tab._step1_next()
assert tab.current_step == 1
# Step 2 overrides: a second routed port and an access port.
tab._add_pa_row({"interfaces": "GigabitEthernet1/0/2",
                 "role": "Sess Routed", "description": "TO-CORE-B"})
tab._add_pa_row({"interfaces": "range GigabitEthernet1/0/3-4",
                 "role": "Sess Access", "description": "users"})
tab._step2_next()
assert tab.current_step == 2

# Step 3: every field gets a value of its own.
put(tab.hostname, "sess-sw-01")
put(tab.secret, "En4ble!Secret")
put(tab.domain, "corp.example")
put(tab.gateway, "10.9.0.1")
put(tab.work_order, "WO-4711")
put(tab.router_id, "10.255.0.9")
tab._add_sw_user({"name": "netops", "password": "Us3r!Pass",
                  "privilege": 7})
tab.sw_vlans_text.delete("1.0", "end")
tab.sw_vlans_text.insert(
    "1.0", "vlan 2\n name mgmt\nexit\nvlan 30\n name Staff\nexit")
n = [0]
def ip():
    n[0] += 1
    return "10.9.%d.1" % n[0]
for kind, grid in tab.l3_gen_grids.items():
    assert len(grid.rows) == 1, (kind, len(grid.rows))
    for row in grid.rows:
        f = row["fields"]
        put(f["ip"], ip())
        if hasattr(f.get("description"), "insert"):
            put(f["description"], "desc " + kind)
put(tab.l3_gen_grids["loopback"].rows[0]["fields"]["mask"],
    "255.255.255.255")
assert [r["iface_name"] for r in tab.l3_ip_rows] == [
    "GigabitEthernet1/0/1", "GigabitEthernet1/0/2"], tab.l3_ip_rows
for r in tab.l3_ip_rows:
    put(r["ip"], ip())
    put(r["mask"], "255.255.255.252")
assert len(tab.svi_ip_rows) == 1 and tab.svi_ip_rows[0]["editable"]
svi = tab.svi_ip_rows[0]
put(svi["vlan"], "30")
put(svi["desc"], "Staff_Gateway")
put(svi["ip"], "10.9.30.1")
put(svi["mask"], "255.255.254.0")
tab._add_l3_static({"prefix": "172.20.0.0", "mask": "255.255.0.0",
                    "next_hop": "10.9.0.5", "description": "to lab"})
assert len(tab.bgp_inst_blocks) == 1
blk = tab.bgp_inst_blocks[0]
put(blk["isp_gateway"], "198.51.100.1")
put(blk["user_network"], "203.0.113.0")
put(blk["user_mask"], "255.255.255.128")
put(blk["circuit_id"], "CKT-88")
put(blk["peers"][0]["ip"], "198.51.100.2")
put(blk["peers"][0]["pwd"], "Bgp!Peer")

def render(t):
    before = len(told)
    t._generate()
    assert len(told) == before, told[before:]
    return t.preview.get("1.0", "end")

first = render(tab)
for want in ("hostname sess-sw-01", "En4ble!Secret", "netops",
             "10.9.30.1 255.255.254.0", "172.20.0.0 255.255.0.0 10.9.0.5",
             "198.51.100.2", "Bgp!Peer", "name Staff", "10.255.0.9",
             "interface GigabitEthernet1/0/2"):
    assert want in first, (want, first)
state = tab.session_state()
assert json.loads(json.dumps(state)) == state, "state must be JSON-ready"
assert state["model"] == MODEL and state["profile"] == PROFILE
assert state["stack_size"] == 2 and state["step"] == 2
assert len(state["port_assignments"]) == 3

menu = app._file_menu
def entry(label):
    hits = [i for i in range(menu.index("end") + 1)
            if menu.type(i) == "command"
            and menu.entrycget(i, "label") == label]
    assert len(hits) == 1, (label, hits)
    return hits[0]
save_i, open_i = entry("Save session..."), entry("Open session...")

# Saving warns about clear-text passwords first; "No" writes nothing.
path = os.path.join(tmp.name, "sess-sw-01_session.json")
save_to[0] = path
answer[0] = False
menu.invoke(save_i)
assert len(asked) == 1 and "clear text" in asked[0][1], asked
assert "password" in asked[0][1]
assert not os.path.exists(path)
answer[0] = True
menu.invoke(save_i)
assert os.listdir(tmp.name).count("sess-sw-01_session.json") == 1
assert not os.path.exists(path + ".part")
assert told[-1][0] == "Session Saved" and "clear text" in told[-1][2], told
with open(path, encoding="utf-8") as f:
    raw = f.read()
assert json.loads(raw) == state
assert "En4ble!Secret" in raw and "Bgp!Peer" in raw
# A cancelled file picker writes nothing either.
save_to[0] = ""
assert app._save_session() is None

# As after a restart: a rebuilt app with an empty wizard opens the file.
app._rebuild_tabs()
tab = app.gen_tab
assert tab.session_state()["model"] == ""
open_from[0] = ""
assert app._open_session() is False
open_from[0] = path
before = len(told)
menu.invoke(open_i)
assert len(told) == before, told[before:]
assert tab.current_step == 2
assert tab.preview.get("1.0", "end").strip() == ""
assert tab.session_state() == state, (tab.session_state(), state)
assert render(tab) == first

# Over a wizard that already holds other values: all of them replaced.
def scribble(t):
    put(t.hostname, "other-sw")
    put(t.gateway, "192.0.2.1")
    t._add_sw_user({"name": "extra", "password": "x", "privilege": 1})
    t._add_l3_static({"prefix": "192.0.2.0", "mask": "255.255.255.0",
                      "next_hop": "192.0.2.9", "description": ""})
    t._del_pa_row(t.pa_rows[0]["grid_row"])
    put(t.bgp_inst_blocks[0]["peers"][0]["pwd"], "changed")
    put(t.svi_ip_rows[0]["ip"], "192.0.2.33")
    put(t.l3_gen_grids["loopback"].rows[0]["fields"]["ip"], "192.0.2.44")
scribble(tab)
assert tab.session_state() != state
assert app._open_session() is True
assert tab.session_state() == state
assert render(tab) == first

# The model or profile is gone: says which, changes nothing.
def refused(expect, absent=()):
    scribble(tab)
    held = tab.session_state()
    shown = tab.preview.get("1.0", "end")
    before = len(told)
    assert app._open_session() is False
    assert len(told) == before + 1, told[before:]
    title, kind, msg = told[-1]
    assert (title, kind) == ("Open Session Error", "error"), told[-1]
    for text in expect:
        assert text in msg, (text, msg)
    for text in absent:
        assert text not in msg, (text, msg)
    assert tab.session_state() == held, "a refused session changed the wizard"
    assert tab.preview.get("1.0", "end") == shown
    # put the wizard back for the next case
    tab.apply_session(state)

def write(name, data):
    p = os.path.join(tmp.name, name)
    with open(p, "w", encoding="utf-8") as f:
        f.write(data if isinstance(data, str) else json.dumps(data))
    return p

open_from[0] = write("no-profile.json", dict(state, profile="Closed Site"))
refused(["site profile 'Closed Site'", "Nothing was changed"],
        absent=["switch model"])
open_from[0] = write("no-model.json", dict(state, model="C-Retired"))
refused(["switch model 'C-Retired'", "Nothing was changed"],
        absent=["site profile"])
open_from[0] = write("neither.json",
                     dict(state, model="C-Retired", profile="Closed Site"))
refused(["switch model 'C-Retired'", "site profile 'Closed Site'"])

# A file cut short partway through a write, and files that aren't
# sessions (an old or foreign JSON file, one from a newer version).
open_from[0] = write("cut.json", raw[:len(raw) // 2])
refused(["Could not read", "Nothing was changed"])
open_from[0] = write("model.json", {"provision": "c9300-24p"})
refused(["not a NetForge session"])
open_from[0] = write("list.json", [1, 2, 3])
refused(["not a NetForge session"])
open_from[0] = write("newer.json", dict(state, netforge_session=99))
refused(["newer version"])
open_from[0] = os.path.join(tmp.name, "gone.json")
refused(["Could not read"])

# A session saved before Step 3 held anything (an older, shorter file)
# still opens: missing parts load as blank.
open_from[0] = write("short.json", {
    "netforge_session": 1, "model": MODEL, "profile": PROFILE})
assert app._open_session() is True
assert tab.hostname.get() == "" and tab.current_step == 1
assert tab.pa_rows == []

# An unexpected error partway through loading (here a site profile with a
# damaged port list) is reported once, saying the wizard may be incomplete.
tab.apply_session(state)          # a full wizard, so there is work to lose
good_ports = app.profiles[PROFILE]["port_assignments"]
app.profiles[PROFILE]["port_assignments"] = ["not a port entry"]
scribble(tab)
app.nb.select(app.nb.tabs()[-1])
assert app.nb.select() != str(tab)
open_from[0] = path
before = len(told)
assert app._open_session() is False
assert len(told) == before + 1, told[before:]
title, kind, msg = told[-1]
assert (title, kind) == ("Open Session Error", "error"), told[-1]
assert "AttributeError" in msg and "may be incomplete" in msg, msg
assert "Nothing was changed" not in msg, msg
assert app.nb.select() == str(tab), "the half-loaded wizard isn't shown"
with open(path, encoding="utf-8") as f:
    assert f.read() == raw, "the session file was changed"
# Once the cause is gone, the same file opens in full.
app.profiles[PROFILE]["port_assignments"] = good_ports
assert app._open_session() is True
assert tab.session_state() == state

# The site profile (or a role it uses) changed since the save, so the
# Layer 3 rows no longer match: one note says so, and only the part that
# changed differs. Each kind of row is changed on its own.
PROFILE_NOTE = ("Site profile '" + PROFILE + "' has changed since this "
                "session was saved")
def reopened(label, *parts):
    # Opens the session file: noted, with only *parts* of Step 3 not as
    # saved. With no parts it must open in full and without a note.
    before = len(told)
    assert app._open_session() is True, label
    now = tab.session_state()
    differ = {k for k in saved["switch"]
              if now["switch"][k] != saved["switch"][k]}
    assert differ == set(parts), (label, differ)
    assert dict(now, switch=0) == dict(saved, switch=0), (label, now)
    if not parts:
        assert len(told) == before, (label, told[before:])
        return now["switch"]
    assert len(told) == before + 1, (label, told[before:])
    title, kind, msg = told[-1]
    assert (title, kind) == ("Session Opened", "warning"), (label, told[-1])
    assert msg.count("\n- ") == 1 and PROFILE_NOTE in msg, (label, msg)
    assert "Check Step 3" in msg, (label, msg)
    return now["switch"]

saved, good_profile = state, json.dumps(app.profiles[PROFILE])
open_from[0] = path
def edit_profile():
    app.profiles[PROFILE] = json.loads(good_profile)
    return app.profiles[PROFILE]

edit_profile()["l3_sections"]["loopback"]["enabled"] = False
now = reopened("section turned off", "l3")
assert now["l3"] == dict(state["switch"]["l3"], loopback=[]), now["l3"]

edit_profile()["svis"].append({"vlan": "4", "description": "Voice"})
now = reopened("SVI added", "svis")
assert len(now["svis"]) == 2 and now["svis"][0] == state["switch"]["svis"][0]
edit_profile()["svis"] = []
assert reopened("SVI removed", "svis")["svis"] == []

edit_profile()["bgp"]["instances"][0]["local_asn"] = "65010"
now = reopened("BGP AS number changed", "bgp_instances")
assert "Bgp!Peer" not in json.dumps(now), "peer password on another AS"
edit_profile()["bgp"]["instances"][0]["slots"].append(
    {"peer_asn": "65002", "description": "ISP_B"})
now = reopened("BGP peer added", "bgp_instances")
peers = now["bgp_instances"][0]["peers"]
assert len(peers) == 2, peers
assert peers[0] == state["switch"]["bgp_instances"][0]["peers"][0], peers

edit_profile()
app.roles["Sess Routed"]["requires_ip"] = False
now = reopened("routed ports gone", "routed_iface_ips")
assert now["routed_iface_ips"] == []
app.roles["Sess Routed"]["requires_ip"] = True

# Where the profile fixes the VLAN IDs, a different ID is a change too,
# though the number of rows is the same.
edit_profile()["allow_per_switch_vlans"] = False
assert app._open_session() is True
saved = tab.session_state()
assert saved["switch"]["svis"][0]["vlan"] == "3", saved["switch"]["svis"]
open_from[0] = write("fixed-vlans.json", saved)
reopened("fixed VLAN unchanged")
app.profiles[PROFILE]["svis"][0]["vlan"] = "4"
now = reopened("fixed VLAN ID changed", "svis")
assert now["svis"][0]["vlan"] == "4", now["svis"]

# With the profile back as it was, the note is gone too.
edit_profile()
saved = state
open_from[0] = path
reopened("profile back as saved")

# Settings that changed since the save load with a note, not silently.
app.models[MODEL]["stack_members"] = 3
del app.roles["Sess Access"]
open_from[0] = path
assert app._open_session() is True
title, kind, msg = told[-1]
assert (title, kind) == ("Session Opened", "warning"), told[-1]
assert "stack size of 2" in msg and "Sess Access" in msg, msg
assert tab.hostname.get() == "sess-sw-01"

root.destroy()
tmp.cleanup()
print("SESSION_OK")
"""

# Step 3 flags a badly formatted address when focus leaves the field: an
# error border plus a one-line reason beneath it, both gone once the value
# is valid or empty. Focus is moved with in-process events only, and the
# model, roles and profiles live in memory, so no data file is touched.
_INLINE = r"""
import sys
import tkinter as tk
from tkinter import ttk
try:
    root = tk.Tk()
except tk.TclError:
    sys.exit(99)
root.withdraw()
import netforge.tabs.generate as gmod
from netforge.app import App
from netforge.ui.theme import C

told = []
gmod._dialog = lambda title, msg, kind="info": told.append((title, msg))
gmod._ask = lambda *a, **k: True

app = App(root)
app._push_recent = lambda *a, **k: None   # keep data/recent.json untouched
app.models["Inl-Model"] = {"stack_members": 1, "port_groups": [
    {"prefix": "GigabitEthernet1/0/", "start": 1, "end": 4}]}
app.roles["Inl-Routed"] = {"commands": "no switchport", "requires_ip": True}
app.profiles["Inl-L3"] = {
    "layer3": True, "allow_per_switch_vlans": True,
    "svis": [{"vlan": "20", "description": "users"}],
    "port_assignments": [
        {"interfaces": "GigabitEthernet1/0/1", "role": "Inl-Routed"}]}
app.profiles["Inl-L2"] = {"port_assignments": []}
tab = app.gen_tab
tab.refresh_combos()
tab.model_cb.set("Inl-Model")
tab.profile_cb.set("Inl-L2")
tab._step1_next()
tab._step2_next()
root.update()

def put(w, text):
    w.delete(0, "end")
    w.insert(0, text)

def leave(w):
    w.event_generate("<FocusOut>")
    root.update()

def reason(w):
    # The error line packed directly beneath the field's row, or None.
    row = w.master
    after = row.master.pack_slaves()
    nxt = after[after.index(row) + 1:][:1]
    if nxt and str(nxt[0].cget("style")) == "Error.TLabel":
        return str(nxt[0].cget("text"))
    return None

def marked(w):
    flagged = str(w.cget("style")) == "Invalid.TEntry"
    assert flagged == (reason(w) is not None), (w.get(), reason(w))
    return flagged

ip = tab.mgmt_ip
assert not marked(ip)

# A bad value: nothing while typing, the marker once focus leaves.
put(ip, "10.1.1")
root.update()
assert not marked(ip)
leave(ip)
assert marked(ip)
assert reason(ip) == "Management IP: '10.1.1' is not a valid IPv4 address"
style = ttk.Style(root)
assert style.lookup("Invalid.TEntry", "bordercolor") == C["error"]
assert style.lookup("Invalid.TEntry", "bordercolor", ["focus"]) == C["error"]
assert style.lookup("Error.TLabel", "foreground") == C["error"]

# Still bad while typing: the reason follows the text. Good: both clear
# at once, before focus moves on.
ip.insert("end", ".999")
assert marked(ip) and "'10.1.1.999'" in reason(ip)
ip.delete(len(ip.get()) - 2, "end")
assert ip.get() == "10.1.1.9" and not marked(ip)
leave(ip)
assert not marked(ip)

# Bad again, then emptied: an empty field is never flagged.
put(ip, "nope")
leave(ip)
assert marked(ip)
put(ip, "")
leave(ip)
assert not marked(ip)

# Mask, gateway and the VLAN ID of an SVI row get the same check.
put(tab.mgmt_mask, "255.0.255.0")
leave(tab.mgmt_mask)
assert marked(tab.mgmt_mask) and "subnet mask" in reason(tab.mgmt_mask)
put(tab.gateway, "10.1.1.")
leave(tab.gateway)
assert marked(tab.gateway)

# A Layer 3 profile hides Management IP / Subnet Mask: the reason line
# goes with the row instead of being left behind on the form.
form = tab.gateway.master.master
lines = lambda: [w for w in form.pack_slaves()
                 if str(w.cget("style")) == "Error.TLabel"]
assert len(lines()) == 2
tab._step3_back()
tab._show_step(0)
tab.profile_cb.set("Inl-L3")
tab._step1_next()
tab._step2_next()
root.update()
assert tab.mgmt_mask.master.winfo_manager() == ""
assert str(tab.mgmt_mask.cget("style")) != "Invalid.TEntry"
assert len(lines()) == 1 and marked(tab.gateway)
svi = tab.svi_ip_rows[0]
put(svi["vlan"], "4095")
leave(svi["vlan"])
assert marked(svi["vlan"]) and "VLAN ID (1-4094)" in reason(svi["vlan"])
put(svi["vlan"], "20")
leave(svi["vlan"])
assert not marked(svi["vlan"])
routed = tab.l3_ip_rows[0]
put(routed["ip"], "1.2.3")
leave(routed["ip"])
assert marked(routed["ip"])
assert reason(routed["ip"]).startswith("GigabitEthernet1/0/1 IP:")

# The message box on Generate is still the gate.
tab.hostname.insert(0, "inl-sw")
tab._generate()
assert told and "not a valid" in told[-1][1], told
assert marked(tab.gateway)
assert routed["ip"].winfo_exists() == 0      # Generate rebuilt the row...
routed = tab.l3_ip_rows[0]
assert routed["ip"].get() == "1.2.3" and marked(routed["ip"])   # ...flag kept

# A removed row takes its reason with it; so does a rebuilt grid.
tab._add_l3_static()
sr = tab.l3_static_rows[-1]
put(sr["nh"], "gw")
leave(sr["nh"])
assert marked(sr["nh"])
holder = sr["frame"].master
before = len(holder.pack_slaves())
tab._del_l3_static(sr["frame"])
root.update()
assert len(holder.pack_slaves()) == before - 2
tab._populate_l3_ip_rows()
root.update()
assert len(tab.l3_ip_frame.pack_slaves()) == 2    # one row, one reason
put(tab.l3_ip_rows[0]["ip"], "1.2.3.4")
assert len(tab.l3_ip_frame.pack_slaves()) == 1
assert all(w.winfo_exists() for w in tab._watched)

# A value the app replaces (an opened session) drops its stale marker.
state = tab.session_state()
state["switch"]["default_gateway"] = "10.1.1.1"
tab.apply_session(state)
root.update()
assert tab.gateway.get() == "10.1.1.1"
assert not marked(tab.gateway)

# Bad values that arrive with an opened session are flagged as Step 3
# shows, with no focus change; good and empty ones are not.
def lines_under(w):
    row = w.master
    after = row.master.pack_slaves()
    out = []
    for s in after[after.index(row) + 1:]:
        if str(s.cget("style")) != "Error.TLabel":
            break
        out.append(str(s.cget("text")))
    return out

def flagged(w):
    return str(w.cget("style")) == "Invalid.TEntry"

sw = state["switch"]
sw["default_gateway"] = "10.1.1"
sw["mgmt_ip"] = "hidden-bad"
sw["routed_iface_ips"][0].update(ip="1.2.3.4", mask="")
sw["svis"][0].update(vlan="4095", ip="10.20.0", mask="255.0.255.0")
sw["static_routes"] = [{"prefix": "10.9.0.0", "mask": "255.255.0.0",
                        "next_hop": "gw"}]
state["step"] = 2
tab.apply_session(state)
assert flagged(tab.gateway) and len(lines_under(tab.gateway)) == 1
assert flagged(tab.l3_static_rows[0]["nh"])
assert not flagged(tab.l3_static_rows[0]["prefix"])
assert not flagged(tab.l3_ip_rows[0]["ip"])
assert not flagged(tab.l3_ip_rows[0]["mask"])
assert not flagged(tab.mgmt_ip)       # hidden by the Layer 3 profile
assert len(lines()) == 1, "a reason line for a hidden row"

def check_svi():
    r = tab.svi_ip_rows[0]
    assert all(flagged(r[k]) for k in ("vlan", "ip", "mask"))
    got = lines_under(r["ip"])
    assert [t.split(":")[0] for t in got] == [
        "VLAN", "Vlan20 IP", "Vlan20 mask"], got
    assert len(tab.svi_ip_frame.pack_slaves()) == 4    # row + 3 reasons
check_svi()

# Back to Step 1 and forward again rebuilds the SVI rows: still flagged,
# once each.
old = tab.svi_ip_rows[0]["ip"]
tab._step3_back()
tab._show_step(0)
tab._step1_next()
tab._step2_next()
assert old.winfo_exists() == 0
check_svi()
assert len(lines()) == 1

# A session saved on Step 2 is flagged on reaching Step 3.
state["step"] = 1
tab.apply_session(state)
assert not flagged(tab.gateway)
tab._step2_next()
assert flagged(tab.gateway)
check_svi()

# An older session file without the newer fields opens with no flags.
tab.apply_session({"netforge_session": 1, "model": "Inl-Model",
                   "profile": "Inl-L3", "step": 2, "switch": {}})
assert not any(flagged(w) for w in tab._watched)

# The Management rows are kept in place, each above its own reason, when
# Step 3 is left and reached again.
tab.apply_session({"netforge_session": 1, "model": "Inl-Model",
                   "profile": "Inl-L2", "step": 2,
                   "switch": {"mgmt_ip": "10.1", "mgmt_mask": "255.1"}})
for again in (False, True):
    if again:
        tab._step3_back()
        tab._show_step(0)
        tab._step1_next()
        tab._step2_next()
    assert marked(tab.mgmt_ip) and marked(tab.mgmt_mask)
    assert reason(tab.mgmt_ip).startswith("Management IP:")
    assert reason(tab.mgmt_mask).startswith("Subnet Mask:")
    assert len(lines()) == 2

root.destroy()
print("INLINE_OK")
"""

# The buttons under the Models, Roles and Profiles lists must not set a pane
# width that squeezes the edit form beside the list.
_LIST_BUTTONS = r"""
import sys
import tkinter as tk
try:
    root = tk.Tk()
except tk.TclError:
    sys.exit(99)
root.withdraw()
from netforge.app import App
app = App(root)
root.update_idletasks()

def buttons(w):
    found = [w] if w.winfo_class() == "TButton" else []
    for child in w.winfo_children():
        found += buttons(child)
    return found

smallest = root.minsize()[0]
for tab in (app.models_tab, app.roles_tab, app.profiles_tab):
    left = root.nametowidget(str(tab.winfo_children()[0].panes()[0]))
    row = [b for b in buttons(left) if b.master is not tab.search]
    assert [b.cget("text") for b in row] == [
        "New", "Duplicate", "Export...", "Import...", "Select All", "Hide",
        "Delete"], [b.cget("text") for b in row]
    need = left.winfo_reqwidth()
    assert need <= smallest * 0.6, (
        f"{tab}: list pane wants {need}px of a {smallest}px window")
root.destroy()
print("LIST_BUTTONS_OK")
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

    def test_list_buttons_leave_room_for_the_edit_form(self):
        proc = subprocess.run(
            [sys.executable, "-c", _LIST_BUTTONS],
            cwd=_REPO_ROOT, capture_output=True, text=True)
        if proc.returncode == _SKIP_CODE:
            self.skipTest("Tk unavailable (no display)")
        self.assertEqual(
            proc.returncode, 0,
            msg=f"list buttons too wide\nSTDOUT:\n{proc.stdout}\n"
                f"STDERR:\n{proc.stderr}")
        self.assertIn("LIST_BUTTONS_OK", proc.stdout)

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

    def test_snapshots_dialog_takes_restores_and_import_snapshots(self):
        proc = subprocess.run(
            [sys.executable, "-c", _SNAPSHOTS],
            cwd=_REPO_ROOT, capture_output=True, text=True)
        if proc.returncode == _SKIP_CODE:
            self.skipTest("Tk unavailable (no display)")
        self.assertEqual(
            proc.returncode, 0,
            msg=f"snapshots dialog failed\nSTDOUT:\n{proc.stdout}\n"
                f"STDERR:\n{proc.stderr}")
        self.assertIn("SNAPSHOTS_OK", proc.stdout)

    def test_search_filters_models_roles_and_profiles_and_edits_the_right_item(self):
        proc = subprocess.run(
            [sys.executable, "-c", _FILTER],
            cwd=_REPO_ROOT, capture_output=True, text=True)
        if proc.returncode == _SKIP_CODE:
            self.skipTest("Tk unavailable (no display)")
        self.assertEqual(
            proc.returncode, 0,
            msg=f"search filter failed\nSTDOUT:\n{proc.stdout}\n"
                f"STDERR:\n{proc.stderr}")
        self.assertIn("FILTER_OK", proc.stdout)

    def test_step3_shows_the_dry_run_summary_above_generate(self):
        proc = subprocess.run(
            [sys.executable, "-c", _SUMMARY],
            cwd=_REPO_ROOT, capture_output=True, text=True)
        if proc.returncode == _SKIP_CODE:
            self.skipTest("Tk unavailable (no display)")
        self.assertEqual(
            proc.returncode, 0,
            msg=f"summary panel failed\nSTDOUT:\n{proc.stdout}\n"
                f"STDERR:\n{proc.stderr}")
        self.assertIn("SUMMARY_OK", proc.stdout)

    def test_compare_with_file_opens_the_diff_dialog(self):
        proc = subprocess.run(
            [sys.executable, "-c", _COMPARE],
            cwd=_REPO_ROOT, capture_output=True, text=True)
        if proc.returncode == _SKIP_CODE:
            self.skipTest("Tk unavailable (no display)")
        self.assertEqual(
            proc.returncode, 0,
            msg=f"compare dialog failed\nSTDOUT:\n{proc.stdout}\n"
                f"STDERR:\n{proc.stderr}")
        self.assertIn("COMPARE_OK", proc.stdout)

    def test_export_and_import_round_trip_a_role_and_handle_name_clashes(self):
        proc = subprocess.run(
            [sys.executable, "-c", _PARTIAL],
            cwd=_REPO_ROOT, capture_output=True, text=True)
        if proc.returncode == _SKIP_CODE:
            self.skipTest("Tk unavailable (no display)")
        self.assertEqual(
            proc.returncode, 0,
            msg=f"partial export/import failed\nSTDOUT:\n{proc.stdout}\n"
                f"STDERR:\n{proc.stderr}")
        self.assertIn("PARTIAL_OK", proc.stdout)

    def test_session_round_trips_a_filled_in_l3_wizard_through_a_file(self):
        proc = subprocess.run(
            [sys.executable, "-c", _SESSION],
            cwd=_REPO_ROOT, capture_output=True, text=True)
        if proc.returncode == _SKIP_CODE:
            self.skipTest("Tk unavailable (no display)")
        self.assertEqual(
            proc.returncode, 0,
            msg=f"session save/open failed\nSTDOUT:\n{proc.stdout}\n"
                f"STDERR:\n{proc.stderr}")
        self.assertIn("SESSION_OK", proc.stdout)

    def test_step3_marks_a_bad_management_ip_and_clears_it_when_fixed(self):
        proc = subprocess.run(
            [sys.executable, "-c", _INLINE],
            cwd=_REPO_ROOT, capture_output=True, text=True)
        if proc.returncode == _SKIP_CODE:
            self.skipTest("Tk unavailable (no display)")
        self.assertEqual(
            proc.returncode, 0,
            msg=f"inline validation failed\nSTDOUT:\n{proc.stdout}\n"
                f"STDERR:\n{proc.stderr}")
        self.assertIn("INLINE_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
