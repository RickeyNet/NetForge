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

# Site Profiles: Hide / unhide while filtered only touches profiles that
# are still shown - checked rows first, else the selected row.
tab, store = app.profiles_tab, app.profiles
lb, box = tab.lb, tab.search
store.clear()
for n in ("Alpha-One", "Beta-Two", "beta-Three", "Gamma"):
    store[n] = {}
box.set("")
tab._new()
tab._refresh()
lb.select_all()
box.set("beta")
tab._toggle_hide()
assert app.hidden["profiles"] == {"Beta-Two", "beta-Three"}, app.hidden
assert sorted(storage.load_json("hidden.json", {})["profiles"]) == [
    "Beta-Two", "beta-Three"]
assert lb.names() == [] and box.query() == "beta"
tab.show_hidden.set(True)
tab._refresh()
assert lb.names() == ["Beta-Two", "beta-Three"], lb.names()
box.set("THREE")
lb._click(lb.names()[0])
tab._toggle_hide()
assert app.hidden["profiles"] == {"Beta-Two"}, app.hidden
assert lb.names() == ["beta-Three"] and lb.get_selected() == "beta-Three"
box.set("")
assert lb.names() == ["Alpha-One", "Beta-Two", "beta-Three", "Gamma"]

root.destroy()
tmp.cleanup()
print("FILTER_OK")
"""


# Presses "Compare with file..." on the Generate tab's preview step: with
# no preview, with a file that differs, with one that only differs in line
# endings and trailing spaces, with the file picker cancelled and with a
# file that can't be read. The file picker and pop-ups are replaced so
# nothing waits for a click, and the files live in a temp folder.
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
pio.filedialog.asksaveasfilename = lambda **kw: save_to[0]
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

# ---- profile: plain-text note on export, missing roles on import ----
tab, store = app.profiles_tab, app.profiles
store.clear()
PROFILE = {"domain_name": "lab.example", "port_assignments": [
    {"ports": "1-4", "role": "Access Port", "description": "users"},
    {"ports": "5", "role": "Ghost Role", "description": "gone"},
    {"ports": "6", "role": "unassigned", "description": ""}]}
store["Site A"] = json.loads(json.dumps(PROFILE))
storage.save_json("profiles.json", store)
tab._refresh(); tab.lb._click("Site A")
profile_file = save_to[0] = os.path.join(out, "site-a.profile.json")
button(tab, "Export...").invoke()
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


if __name__ == "__main__":
    unittest.main()
