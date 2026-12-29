"""build.bat must stop, not fall back to the system Python, without a usable venv."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BUILD_BAT = Path(__file__).resolve().parent.parent / "build.bat"


@unittest.skipUnless(sys.platform == "win32", "build.bat is a Windows script")
class TestBuildScriptVenv(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        # A folder name with a space and parentheses, as checkouts can have.
        self.checkout = Path(tmp.name) / "Net Forge (copy)"
        self.checkout.mkdir()
        self.elsewhere = Path(tmp.name) / "elsewhere"
        self.elsewhere.mkdir()
        shutil.copy(BUILD_BAT, self.checkout / "build.bat")

    def _run(self):
        # Run from another folder: the script must find its own checkout.
        return subprocess.run(
            ["cmd", "/d", "/c", str(self.checkout / "build.bat")],
            cwd=self.elsewhere,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def _make_venv(self):
        subprocess.run(
            [sys.executable, "-m", "venv", "--without-pip",
             str(self.checkout / "venv")],
            check=True, capture_output=True, timeout=120,
        )

    def _assert_stopped(self, result, message):
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 1, output)
        self.assertIn(message, output)
        self.assertIn("BUILD FAILED", output)
        # Nothing past the environment check may have run.
        self.assertNotIn("Version:", output)
        self.assertFalse((self.checkout / "build").exists())
        self.assertFalse((self.checkout / "dist").exists())

    def test_stops_when_there_is_no_venv(self):
        result = self._run()
        self._assert_stopped(result, "No virtual environment found")
        self.assertIn("python -m venv venv", result.stdout)

    def test_stops_when_the_venv_is_only_half_made(self):
        (self.checkout / "venv" / "Scripts").mkdir(parents=True)
        (self.checkout / "venv" / "Scripts" / "activate.bat").write_text(
            "@echo off\r\n", encoding="ascii")
        self._assert_stopped(self._run(), "No virtual environment found")

    def test_stops_when_the_venv_is_broken(self):
        self._make_venv()
        (self.checkout / "venv" / "pyvenv.cfg").unlink()
        self._assert_stopped(self._run(), "does not work")

    def test_installs_with_the_venv_python_not_the_system_one(self):
        # This venv has no pip. The system Python does, so the install only
        # fails here if the script really used the venv's own interpreter.
        self._make_venv()
        result = self._run()
        self._assert_stopped(result, "Installing the build dependencies failed")
        self.assertIn("No module named pip", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
