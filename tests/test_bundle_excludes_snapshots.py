"""The build and git must leave settings snapshots (data/snapshots) out."""

import os
import sys
import tempfile
import types
import unittest

from netforge.data import snapshots

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _spec_datas(root):
    """Run NetForge.spec against ``root`` with the build tool stubbed out."""
    with open(os.path.join(ROOT, "NetForge.spec"), encoding="utf-8") as f:
        source = f.read()
    seen = {}

    def analysis(*_args, **kwargs):
        seen["datas"] = kwargs["datas"]
        return types.SimpleNamespace(pure=[], scripts=[], binaries=[],
                                     datas=kwargs["datas"])

    hooks = types.ModuleType("PyInstaller.utils.hooks")
    hooks.collect_submodules = lambda _name: []
    utils = types.ModuleType("PyInstaller.utils")
    utils.hooks = hooks
    pkg = types.ModuleType("PyInstaller")
    pkg.utils = utils
    fakes = {"PyInstaller": pkg, "PyInstaller.utils": utils,
             "PyInstaller.utils.hooks": hooks}
    saved = {name: sys.modules.get(name) for name in fakes}
    cwd = os.getcwd()
    sys.modules.update(fakes)
    os.chdir(root)
    try:
        exec(compile(source, "NetForge.spec", "exec"),
             {"Analysis": analysis, "PYZ": lambda *a, **k: None,
              "EXE": lambda *a, **k: None})
    finally:
        os.chdir(cwd)
        for name, mod in saved.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod
    return seen["datas"]


class BundleLeavesSnapshotsOutTest(unittest.TestCase):
    def test_snapshots_folder_is_not_bundled(self):
        with tempfile.TemporaryDirectory() as root:
            root = os.path.realpath(root)
            data = os.path.join(root, "data")
            snaps = os.path.join(data, snapshots.SNAPSHOT_DIRNAME)
            extra = os.path.join(data, "extra")
            os.makedirs(snaps)
            os.makedirs(extra)
            for path in (os.path.join(root, "NetForge.ico"),
                         os.path.join(data, "models.json"),
                         os.path.join(extra, "more.json"),
                         os.path.join(snaps, "snapshot-20260102-030405-000000.zip"),
                         os.path.join(snaps, "half.zip.tmp")):
                with open(path, "w", encoding="utf-8") as f:
                    f.write("{}")
            datas = _spec_datas(root)
        got = sorted((os.path.relpath(os.path.realpath(src), root), dest)
                     for src, dest in datas)
        self.assertEqual(got, sorted([
            ("NetForge.ico", "."),
            (os.path.join("data", "models.json"), "data"),
            (os.path.join("data", "extra", "more.json"),
             os.path.join("data", "extra")),
        ]))

    def test_real_data_folder_still_bundled(self):
        datas = _spec_datas(ROOT)
        names = {os.path.basename(src) for src, dest in datas if dest == "data"}
        for name in snapshots.SNAPSHOT_FILES:
            self.assertIn(name, names)
        for src, _dest in datas:
            self.assertNotIn(snapshots.SNAPSHOT_DIRNAME,
                             os.path.relpath(src, ROOT).split(os.sep))


class GitIgnoresSnapshotsTest(unittest.TestCase):
    def test_snapshots_folder_is_ignored(self):
        with open(os.path.join(ROOT, ".gitignore"), encoding="utf-8") as f:
            lines = [line.strip() for line in f]
        self.assertIn(f"data/{snapshots.SNAPSHOT_DIRNAME}/", lines)


if __name__ == "__main__":
    unittest.main()
