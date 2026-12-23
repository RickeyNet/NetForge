"""Unit tests for theme loading and palette."""

import tempfile
import unittest

import netforge.data.storage as storage
from netforge.ui.theme import (
    THEME_KEYS,
    THEMES,
    C,
    _load_theme,
    _save_theme,
    apply_theme,
    theme_colors,
)


class TestTheme(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_data_dir = storage.DATA_DIR
        storage.DATA_DIR = self._tmpdir.name
        C.update(THEMES["default"])

    def tearDown(self):
        storage.DATA_DIR = self._orig_data_dir
        self._tmpdir.cleanup()
        C.update(THEMES["default"])

    def test_default_palette_has_required_keys(self):
        for key, _label in [
            ("bg", ""),
            ("fg", ""),
            ("accent", ""),
            ("border", ""),
        ]:
            self.assertIn(key, C)
            self.assertTrue(C[key])

    def test_all_presets_complete(self):
        required = {k for k, _ in [
            ("bg", ""),
            ("bg2", ""),
            ("bg_input", ""),
            ("fg", ""),
            ("fg_dim", ""),
            ("accent", ""),
            ("accent_hover", ""),
            ("border", ""),
            ("green", ""),
            ("red", ""),
            ("red_hover", ""),
            ("sel_bg", ""),
        ]}
        for tid, theme in THEMES.items():
            missing = required - set(theme)
            self.assertEqual(missing, set(), f"{tid} missing {missing}")

    def test_every_preset_has_a_field_error_colour(self):
        for tid, theme in THEMES.items():
            self.assertTrue(theme.get("error"), tid)
        self.assertIn("error", dict(THEME_KEYS))

    def test_custom_theme_saved_before_the_error_colour_borrows_its_red(self):
        old = {k: v for k, v in THEMES["light"].items() if k != "error"}
        old["name"] = "Mine"
        self.assertEqual(theme_colors(old)["error"], old["red"])
        self.assertNotIn("error", old)          # the saved theme is untouched
        self.assertEqual(
            theme_colors(dict(old, error="#123456"))["error"], "#123456")

        storage.save_json("theme.json",
                          {"theme": "mine", "custom_themes": {"mine": old}})
        _load_theme()
        self.assertEqual(C["bg"], old["bg"])
        self.assertEqual(C["error"], old["red"])

    def test_save_and_load_theme(self):
        import tkinter as tk

        _save_theme("light")
        _load_theme()
        self.assertEqual(C["bg"], THEMES["light"]["bg"])

        root = tk.Tk()
        root.withdraw()
        try:
            apply_theme(root)
            style = root.tk.call("ttk::style", "lookup", "TFrame", "-background")
            self.assertEqual(style, C["bg"])
            for name, opt in (("Invalid.TEntry", "-bordercolor"),
                              ("Error.TLabel", "-foreground")):
                self.assertEqual(
                    root.tk.call("ttk::style", "lookup", name, opt),
                    C["error"])
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
