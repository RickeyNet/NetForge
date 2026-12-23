"""Tests for settings snapshots (netforge/data/snapshots.py)."""

import json
import os
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta

from netforge.data import snapshots, storage

T0 = datetime(2026, 1, 2, 3, 4, 5)


class SnapshotTestCase(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_data_dir = storage.DATA_DIR
        storage.DATA_DIR = self._tmpdir.name

    def tearDown(self):
        storage.DATA_DIR = self._orig_data_dir
        self._tmpdir.cleanup()

    def write_all(self, tag):
        for name in snapshots.SNAPSHOT_FILES:
            storage.save_json(name, {"tag": tag, "file": name})

    def read(self, name):
        return storage.load_json(name)

    def snap_dir(self):
        return os.path.join(self._tmpdir.name, "snapshots")

    def make_zip(self, entries, when=T0):
        """Hand-build a snapshot ZIP with the given {entry name: text}."""
        os.makedirs(self.snap_dir(), exist_ok=True)
        name = f"snapshot-{when:%Y%m%d-%H%M%S-%f}.zip"
        with zipfile.ZipFile(os.path.join(self.snap_dir(), name), "w") as zf:
            for entry, text in entries.items():
                zf.writestr(entry, text)
        return name

    def data_state(self):
        return {n: self.read(n) for n in snapshots.SNAPSHOT_FILES
                if os.path.isfile(os.path.join(self._tmpdir.name, n))}


class TestCreate(SnapshotTestCase):
    def test_create_zips_every_settings_file(self):
        self.write_all("a")
        storage.save_json("ui.json", {"theme": "dark"})  # not a settings file
        snap = snapshots.create_snapshot(now=T0)
        self.assertEqual(snap["name"], "snapshot-20260102-030405-000000.zip")
        self.assertEqual(os.path.dirname(snap["path"]), self.snap_dir())
        self.assertEqual(snap["created"], T0)
        with zipfile.ZipFile(snap["path"]) as zf:
            self.assertEqual(sorted(zf.namelist()),
                             sorted(snapshots.SNAPSHOT_FILES))
            self.assertEqual(json.loads(zf.read("roles.json")),
                             {"tag": "a", "file": "roles.json"})

    def test_everything_import_can_overwrite_is_snapshotted(self):
        # Import Settings takes a snapshot first as the way back, so a
        # snapshot has to hold every file an import can replace.
        import ast
        path = os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "netforge", "app.py")
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        found = [ast.literal_eval(node.value) for node in ast.walk(tree)
                 if isinstance(node, ast.Assign)
                 and any(getattr(t, "id", None) == "_SETTINGS_FILES"
                         for t in node.targets)]
        self.assertEqual(len(found), 1)
        self.assertIn("theme.json", found[0])
        self.assertEqual(set(found[0]) - set(snapshots.SNAPSHOT_FILES), set())

    def test_theme_comes_back_after_being_overwritten(self):
        mine = {"theme": "mine", "custom_themes": {"mine": {"bg": "#111111"}}}
        storage.save_json("theme.json", mine)
        snap = snapshots.create_snapshot(now=T0)
        storage.save_json("theme.json", {"theme": "light"})
        result = snapshots.restore_snapshot(snap["name"])
        self.assertEqual(result["restored"], ["theme.json"])
        self.assertEqual(self.read("theme.json"), mine)

    def test_snapshot_from_before_themes_leaves_the_theme_alone(self):
        # Snapshots taken by an earlier version hold no theme.json.
        name = self.make_zip({"models.json": '{"old": 1}'})
        storage.save_json("theme.json", {"theme": "coral"})
        result = snapshots.restore_snapshot(name)
        self.assertEqual(result["restored"], ["models.json"])
        self.assertEqual(self.read("theme.json"), {"theme": "coral"})
        self.assertEqual(self.read("models.json"), {"old": 1})

    def test_create_skips_missing_files(self):
        # Old data folders have no ftd_profiles.json.
        storage.save_json("models.json", {"m": 1})
        snap = snapshots.create_snapshot(now=T0)
        with zipfile.ZipFile(snap["path"]) as zf:
            self.assertEqual(zf.namelist(), ["models.json"])

    def test_create_with_no_files_makes_nothing(self):
        self.assertIsNone(snapshots.create_snapshot(now=T0))
        self.assertEqual(snapshots.list_snapshots(), [])

    def test_same_timestamp_never_overwrites(self):
        self.write_all("a")
        first = snapshots.create_snapshot(now=T0)
        self.write_all("b")
        second = snapshots.create_snapshot(now=T0)
        self.assertNotEqual(first["name"], second["name"])
        names = [s["name"] for s in snapshots.list_snapshots()]
        self.assertEqual(names, [second["name"], first["name"]])

    def test_leftover_partial_file_is_ignored_and_cleared(self):
        # A run that stopped partway leaves a .tmp file behind.
        os.makedirs(self.snap_dir())
        partial = os.path.join(
            self.snap_dir(), "snapshot-20250101-000000-000000.zip.tmp")
        with open(partial, "wb") as f:
            f.write(b"PK\x03\x04 half")
        self.assertEqual(snapshots.list_snapshots(), [])
        self.write_all("a")
        snapshots.create_snapshot(now=T0)
        self.assertFalse(os.path.exists(partial))
        self.assertEqual(len(snapshots.list_snapshots()), 1)


class TestList(SnapshotTestCase):
    def test_no_folder_lists_nothing(self):
        self.assertEqual(snapshots.list_snapshots(), [])

    def test_newest_first_and_other_files_ignored(self):
        self.write_all("a")
        for offset in (2, 0, 1):  # deliberately out of order
            snapshots.create_snapshot(now=T0 + timedelta(hours=offset))
        with open(os.path.join(self.snap_dir(), "notes.txt"), "w") as f:
            f.write("x")
        with open(os.path.join(self.snap_dir(), "backup.zip"), "w") as f:
            f.write("x")
        listed = snapshots.list_snapshots()
        self.assertEqual([s["created"] for s in listed],
                         [T0 + timedelta(hours=h) for h in (2, 1, 0)])


class TestPrune(SnapshotTestCase):
    def test_keeps_only_newest_twenty(self):
        self.write_all("a")
        for i in range(25):
            snapshots.create_snapshot(now=T0 + timedelta(minutes=i))
        listed = snapshots.list_snapshots()
        self.assertEqual(len(listed), snapshots.MAX_SNAPSHOTS)
        self.assertEqual(listed[0]["created"], T0 + timedelta(minutes=24))
        self.assertEqual(listed[-1]["created"], T0 + timedelta(minutes=5))
        zips = [n for n in os.listdir(self.snap_dir()) if n.endswith(".zip")]
        self.assertEqual(len(zips), 20)

    def test_prune_leaves_unrelated_files(self):
        self.write_all("a")
        snapshots.create_snapshot(now=T0)
        other = os.path.join(self.snap_dir(), "notes.txt")
        with open(other, "w") as f:
            f.write("x")
        snapshots.prune_snapshots(keep=0)
        self.assertEqual(snapshots.list_snapshots(), [])
        self.assertTrue(os.path.exists(other))


class TestRestore(SnapshotTestCase):
    def test_restore_puts_files_back_and_can_be_undone(self):
        self.write_all("old")
        snap = snapshots.create_snapshot(now=T0)
        self.write_all("new")

        result = snapshots.restore_snapshot(snap["name"])
        self.assertEqual(result["restored"], list(snapshots.SNAPSHOT_FILES))
        for name in snapshots.SNAPSHOT_FILES:
            self.assertEqual(self.read(name)["tag"], "old")

        # A fresh snapshot of the pre-restore settings was taken.
        undo = result["undo"]
        self.assertEqual(snapshots.list_snapshots()[0]["name"], undo["name"])
        self.assertNotEqual(undo["name"], snap["name"])
        snapshots.restore_snapshot(undo["name"])
        for name in snapshots.SNAPSHOT_FILES:
            self.assertEqual(self.read(name)["tag"], "new")

    def test_restore_accepts_a_path(self):
        self.write_all("old")
        snap = snapshots.create_snapshot(now=T0)
        self.write_all("new")
        snapshots.restore_snapshot(snap["path"])
        self.assertEqual(self.read("models.json")["tag"], "old")

    def test_restore_leaves_files_the_snapshot_lacks(self):
        # A snapshot from before ftd_profiles.json existed.
        storage.save_json("models.json", {"tag": "old"})
        snap = snapshots.create_snapshot(now=T0)
        storage.save_json("models.json", {"tag": "new"})
        storage.save_json("ftd_profiles.json", {"tag": "later"})
        result = snapshots.restore_snapshot(snap["name"])
        self.assertEqual(result["restored"], ["models.json"])
        self.assertEqual(self.read("models.json"), {"tag": "old"})
        self.assertEqual(self.read("ftd_profiles.json"), {"tag": "later"})

    def test_restore_oldest_when_full_still_works(self):
        # The undo snapshot pushes the restored one out of the newest 20.
        self.write_all("oldest")
        oldest = snapshots.create_snapshot(now=T0)
        self.write_all("new")
        for i in range(1, 20):
            snapshots.create_snapshot(now=T0 + timedelta(minutes=i))
        self.assertEqual(len(snapshots.list_snapshots()), 20)
        snapshots.restore_snapshot(oldest["name"])
        self.assertEqual(self.read("roles.json")["tag"], "oldest")
        self.assertEqual(len(snapshots.list_snapshots()), 20)

    def assert_refused(self, name):
        """Restore must fail without changing data or taking a snapshot."""
        before = self.data_state()
        count = len(snapshots.list_snapshots())
        with self.assertRaises(snapshots.SnapshotError):
            snapshots.restore_snapshot(name)
        self.assertEqual(self.data_state(), before)
        self.assertEqual(len(snapshots.list_snapshots()), count)
        leftovers = [n for n in os.listdir(self._tmpdir.name)
                     if n not in snapshots.SNAPSHOT_FILES and n != "snapshots"]
        self.assertEqual(leftovers, [])

    def test_damaged_zip_is_refused(self):
        self.write_all("current")
        os.makedirs(self.snap_dir())
        name = "snapshot-20260102-030405-000000.zip"
        with open(os.path.join(self.snap_dir(), name), "wb") as f:
            f.write(b"this is not a zip file")
        self.assert_refused(name)

    def test_truncated_zip_is_refused(self):
        self.write_all("old")
        snap = snapshots.create_snapshot(now=T0)
        with open(snap["path"], "rb") as f:
            raw = f.read()
        with open(snap["path"], "wb") as f:
            f.write(raw[:len(raw) // 2])
        self.write_all("current")
        self.assert_refused(snap["name"])

    def test_corrupted_entry_is_refused(self):
        self.write_all("current")
        name = self.make_zip({"models.json": json.dumps({"k": "v" * 200})})
        path = os.path.join(self.snap_dir(), name)
        with open(path, "rb") as f:
            raw = bytearray(f.read())
        at = raw.index(b"vvvv") + 10  # stored uncompressed: breaks the CRC
        raw[at] ^= 0xFF
        with open(path, "wb") as f:
            f.write(bytes(raw))
        self.assert_refused(name)

    def test_unexpected_entry_is_refused(self):
        self.write_all("current")
        for bad in ("evil.json", "../models.json", "sub/models.json",
                    "..\\..\\NetForge.py", "MODELS.JSON"):
            with self.subTest(entry=bad):
                name = self.make_zip({"models.json": "{}", bad: "{}"})
                self.assert_refused(name)
        self.assertFalse(os.path.exists(
            os.path.join(self._tmpdir.name, "evil.json")))

    def test_duplicate_entry_is_refused(self):
        self.write_all("current")
        os.makedirs(self.snap_dir())
        name = "snapshot-20260102-030405-000000.zip"
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with zipfile.ZipFile(os.path.join(self.snap_dir(), name),
                                 "w") as zf:
                zf.writestr("models.json", "{}")
                zf.writestr("models.json", '{"x": 1}')
        self.assert_refused(name)

    def test_entry_that_is_not_json_is_refused(self):
        self.write_all("current")
        self.assert_refused(self.make_zip({"models.json": "{not json"}))

    def test_empty_zip_is_refused(self):
        self.write_all("current")
        self.assert_refused(self.make_zip({}))

    def test_missing_or_misnamed_snapshot_is_refused(self):
        self.write_all("current")
        self.assert_refused("snapshot-20260102-030405-000000.zip")
        self.assert_refused("models.json")
        # A ZIP outside the snapshots folder is not restorable by path.
        outside = os.path.join(self._tmpdir.name, "elsewhere")
        os.makedirs(outside)
        p = os.path.join(outside, "snapshot-20260102-030405-000000.zip")
        with zipfile.ZipFile(p, "w") as zf:
            zf.writestr("models.json", '{"tag": "outside"}')
        with self.assertRaises(snapshots.SnapshotError):
            snapshots.restore_snapshot(p)
        self.assertEqual(self.read("models.json")["tag"], "current")


    def test_entry_that_unpacks_too_large_is_refused(self):
        # A small ZIP whose one file unpacks to more than the limit.
        self.write_all("current")
        os.makedirs(self.snap_dir())
        name = f"snapshot-{T0:%Y%m%d-%H%M%S-%f}.zip"
        path = os.path.join(self.snap_dir(), name)
        big = b"[" + b" " * snapshots.MAX_ENTRY_BYTES + b"]"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("models.json", big)
        self.assertLess(os.path.getsize(path), 1024 * 1024)
        with self.assertRaises(snapshots.SnapshotError) as caught:
            snapshots.restore_snapshot(name)
        self.assertIn("too large", str(caught.exception))
        self.assert_refused(name)

    def test_size_limit_is_checked_before_any_entry_is_read(self):
        self.write_all("current")
        name = self.make_zip({"models.json": "[1, 2, 3]"})
        orig_limit, orig_open = snapshots.MAX_ENTRY_BYTES, zipfile.ZipFile.open
        opened = []

        def spy(zf, *args, **kwargs):
            opened.append(args)
            return orig_open(zf, *args, **kwargs)

        snapshots.MAX_ENTRY_BYTES = 8
        zipfile.ZipFile.open = spy
        try:
            self.assert_refused(name)
        finally:
            snapshots.MAX_ENTRY_BYTES = orig_limit
            zipfile.ZipFile.open = orig_open
        self.assertEqual(opened, [])

    def test_entry_exactly_at_the_size_limit_is_restored(self):
        self.write_all("current")
        name = self.make_zip({"models.json": "[1, 2, 3]"})
        orig_limit = snapshots.MAX_ENTRY_BYTES
        snapshots.MAX_ENTRY_BYTES = len("[1, 2, 3]")
        try:
            result = snapshots.restore_snapshot(name)
        finally:
            snapshots.MAX_ENTRY_BYTES = orig_limit
        self.assertEqual(result["restored"], ["models.json"])
        self.assertEqual(self.read("models.json"), [1, 2, 3])


if __name__ == "__main__":
    unittest.main()
