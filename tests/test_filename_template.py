"""Tests for netforge.ui.filename_template."""

import unittest
from datetime import date
from unittest.mock import patch

from netforge.ui.filename_template import apply_filename_template


class TestFilenameTemplate(unittest.TestCase):
    @patch("netforge.ui.filename_template.date")
    def test_expands_placeholders(self, mock_date):
        mock_date.today.return_value = date(2026, 5, 29)
        result = apply_filename_template(
            "{{ hostname }}_{{ model }}_{{ date }}",
            hostname="sw1",
            model="C9300",
        )
        self.assertEqual(result, "sw1_C9300_2026-05-29")

    def test_strips_invalid_filename_chars(self):
        result = apply_filename_template(
            'bad<>name',
            hostname="sw/1",
        )
        self.assertNotIn("<", result)
        self.assertNotIn(">", result)

    def test_empty_result_becomes_config(self):
        self.assertEqual(apply_filename_template(""), "config")

    def test_reserved_device_names_get_a_prefix(self):
        for raw, expected in (("CON", "_CON"), ("nul", "_nul"),
                              ("Com1", "_Com1"), ("LPT9.txt", "_LPT9.txt"),
                              ("AUX .a.txt", "_AUX .a.txt"),
                              ("PRN:", "_PRN"), ("CONIN$", "_CONIN$"),
                              ("COM\u00b2", "_COM\u00b2")):
            with self.subTest(raw=raw):
                self.assertEqual(apply_filename_template(raw), expected)
        self.assertEqual(
            apply_filename_template("{{ hostname }}", hostname="CON"), "_CON")

    def test_names_that_only_look_reserved_are_kept(self):
        for name in ("CONSOLE", "COM10", "sw-CON", "CON_C9300", "null",
                     "sw.CON"):
            with self.subTest(name=name):
                self.assertEqual(apply_filename_template(name), name)

    def test_trailing_dots_and_spaces_are_dropped(self):
        self.assertEqual(apply_filename_template("sw1."), "sw1")
        self.assertEqual(apply_filename_template("sw1. . "), "sw1")
        self.assertEqual(apply_filename_template("CON."), "_CON")
        self.assertEqual(apply_filename_template("..."), "config")
        self.assertEqual(apply_filename_template("..sw1"), "..sw1")


if __name__ == "__main__":
    unittest.main()
