"""Timestamped ZIP snapshots of the settings files in data/.

A snapshot holds whichever of ``SNAPSHOT_FILES`` exist at the time. They
live in ``<DATA_DIR>/snapshots`` and only the newest ``MAX_SNAPSHOTS`` are
kept. Restoring takes a fresh snapshot first, so a restore can be undone.
"""

import json
import os
import re
import zipfile
from datetime import datetime, timedelta

from . import storage

SNAPSHOT_FILES = (
    "models.json",
    "roles.json",
    "profiles.json",
    "base_settings.json",
    "ftd_profiles.json",
    # Import Settings can overwrite the theme too, so it is kept as well.
    "theme.json",
)
SNAPSHOT_DIRNAME = "snapshots"
MAX_SNAPSHOTS = 20
# The most one settings file in a snapshot may unpack to. Real settings
# files are a few kilobytes; a ZIP can claim to hold far more than its own
# size, and restore reads each file into memory.
MAX_ENTRY_BYTES = 32 * 1024 * 1024

_STAMP = "%Y%m%d-%H%M%S-%f"
_NAME_RE = re.compile(r"^snapshot-(\d{8}-\d{6}-\d{6})\.zip$")
_TMP_SUFFIX = ".tmp"


class SnapshotError(Exception):
    """A snapshot could not be read or is not safe to restore."""


def snapshots_dir():
    # Looked up on every call: DATA_DIR can be repointed (tests do).
    return os.path.join(storage.DATA_DIR, SNAPSHOT_DIRNAME)


def _name_for(when):
    return f"snapshot-{when.strftime(_STAMP)}.zip"


def _created(name):
    m = _NAME_RE.match(name)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), _STAMP)
    except ValueError:
        return None


def _clear_leftovers(folder):
    """Remove half-written files left by a run that stopped partway."""
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        if name.endswith(_TMP_SUFFIX):
            try:
                os.remove(os.path.join(folder, name))
            except OSError:
                pass


def list_snapshots():
    """Return snapshots, newest first, as dicts: name, path, created."""
    folder = snapshots_dir()
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    found = []
    for name in names:
        created = _created(name)
        path = os.path.join(folder, name)
        if created is None or not os.path.isfile(path):
            continue
        found.append({"name": name, "path": path, "created": created})
    found.sort(key=lambda s: s["name"], reverse=True)
    return found


def prune_snapshots(keep=MAX_SNAPSHOTS):
    """Delete all but the newest ``keep`` snapshots. Returns removed names."""
    removed = []
    for snap in list_snapshots()[max(keep, 0):]:
        try:
            os.remove(snap["path"])
        except OSError:
            continue
        removed.append(snap["name"])
    return removed


def create_snapshot(now=None):
    """Snapshot the settings files that exist. Returns the new snapshot's
    dict (name, path, created), or None when there is nothing to save.
    """
    present = [n for n in SNAPSHOT_FILES
               if os.path.isfile(os.path.join(storage.DATA_DIR, n))]
    if not present:
        return None

    folder = snapshots_dir()
    os.makedirs(folder, exist_ok=True)
    _clear_leftovers(folder)

    when = now or datetime.now()
    # Two snapshots in the same microsecond: step forward, never overwrite.
    while os.path.exists(os.path.join(folder, _name_for(when))):
        when += timedelta(microseconds=1)
    name = _name_for(when)
    path = os.path.join(folder, name)
    tmp = path + _TMP_SUFFIX

    # Written under a temporary name and renamed when complete, so a
    # half-written ZIP is never listed as a snapshot.
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            for n in present:
                zf.write(os.path.join(storage.DATA_DIR, n), arcname=n)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise

    prune_snapshots()
    return {"name": name, "path": path, "created": _created(name)}


def _read_snapshot(path):
    """Return {file name: bytes} after checking the whole ZIP is safe."""
    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            for n in names:
                if n not in SNAPSHOT_FILES:
                    raise SnapshotError(
                        f"Snapshot contains an unexpected entry: {n!r}")
            if len(set(names)) != len(names):
                raise SnapshotError("Snapshot lists the same file twice.")
            if not names:
                raise SnapshotError("Snapshot is empty.")
            for info in zf.infolist():
                if info.file_size > MAX_ENTRY_BYTES:
                    raise SnapshotError(
                        f"Snapshot file {info.filename} is too large to "
                        f"restore ({info.file_size:,} bytes; the limit is "
                        f"{MAX_ENTRY_BYTES:,}).")
            contents = {}
            for n in names:
                # Read at most one byte past the limit, in case the size
                # the ZIP declares is not the size it unpacks to.
                with zf.open(n) as f:
                    raw = f.read(MAX_ENTRY_BYTES + 1)
                if len(raw) > MAX_ENTRY_BYTES:
                    raise SnapshotError(
                        f"Snapshot file {n} is too large to restore "
                        f"(the limit is {MAX_ENTRY_BYTES:,} bytes).")
                contents[n] = raw
    except SnapshotError:
        raise
    except (zipfile.BadZipFile, OSError, EOFError, ValueError,
            NotImplementedError, RuntimeError) as exc:
        raise SnapshotError(f"Snapshot is damaged or unreadable: {exc}")

    for n, raw in contents.items():
        try:
            json.loads(raw.decode("utf-8"))
        except ValueError as exc:  # includes UnicodeDecodeError
            raise SnapshotError(
                f"Snapshot file {n} is not valid JSON: {exc}")
    return contents


def restore_snapshot(name):
    """Put a snapshot's files back into data/.

    ``name`` is a snapshot's file name (a path is reduced to its file
    name; only snapshots in the snapshots folder can be restored). The
    snapshot is checked in full before anything is changed, and the
    current settings are snapshotted first. Settings files the snapshot
    does not contain are left as they are.

    Returns {"restored": [file names], "undo": snapshot dict or None}.
    Raises SnapshotError if the snapshot is missing, damaged or unsafe.
    """
    base = os.path.basename(str(name))
    if _created(base) is None:
        raise SnapshotError(f"Not a snapshot: {name!r}")
    path = os.path.join(snapshots_dir(), base)
    if not os.path.isfile(path):
        raise SnapshotError(f"Snapshot not found: {base}")

    # Fully read and checked before the undo snapshot is taken: pruning
    # after that may delete the very snapshot being restored.
    contents = _read_snapshot(path)
    undo = create_snapshot()

    os.makedirs(storage.DATA_DIR, exist_ok=True)
    restored = []
    for n in SNAPSHOT_FILES:
        if n not in contents:
            continue
        dest = os.path.join(storage.DATA_DIR, n)
        tmp = dest + _TMP_SUFFIX
        try:
            with open(tmp, "wb") as f:
                f.write(contents[n])
            os.replace(tmp, dest)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        restored.append(n)
    return {"restored": restored, "undo": undo}
