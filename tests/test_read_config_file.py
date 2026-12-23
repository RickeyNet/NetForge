"""Tests for reading a saved config to compare with (no window needed)."""

import os
import tempfile
import unittest

from netforge.diff import diff_configs
from netforge.tabs.generate import _read_config_file

CONFIG = "hostname sw-01\nvlan 10\n name CAFÉ – 1\nend\n"


class TestReadConfigFile(unittest.TestCase):
    def _read(self, data):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "saved.txt")
        with open(path, "wb") as f:
            f.write(data)
        return _read_config_file(path)

    def test_plain_utf8(self):
        self.assertEqual(self._read(CONFIG.encode("utf-8")), CONFIG)

    def test_byte_order_mark_is_dropped(self):
        text = self._read(b"\xef\xbb\xbf" + CONFIG.encode("utf-8"))
        self.assertEqual(text, CONFIG)
        # Left in, the mark would show the first line as changed.
        self.assertEqual(diff_configs(text, CONFIG), [])

    def test_windows_1252(self):
        # The dash is 0x96, which Latin-1 would read as a control character.
        data = CONFIG.encode("cp1252")
        self.assertIn(b"CAF\xc9 \x96 1", data)
        text = self._read(data)
        self.assertEqual(text, CONFIG)
        self.assertEqual(diff_configs(text, CONFIG), [])

    def test_bytes_windows_1252_does_not_define_are_replaced(self):
        self.assertEqual(self._read(b"name \xc9 \x81\nend\n"),
                         "name É \ufffd\nend\n")

    def test_empty_and_mark_only_files(self):
        self.assertEqual(self._read(b""), "")
        self.assertEqual(self._read(b"\xef\xbb\xbf"), "")


if __name__ == "__main__":
    unittest.main()
