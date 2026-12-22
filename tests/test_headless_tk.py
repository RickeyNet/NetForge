"""The test-only Tk helper keeps the app's windows off the desktop.

Run the same way as the app smoke test: the App is built in a child Python
process (a second Tk root in one process is unreliable). The child imports
tests._headless_tk first, builds the App, asks for the main window to be
shown in every way the helper is meant to block, opens a dialog, pumps the
event loop and checks neither window was ever mapped.
Skips cleanly where Tk has no display.
"""

import os
import subprocess
import sys
import unittest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Exit code the child uses to say "no display, please skip".
_SKIP_CODE = 99

_SCRIPT = r"""
import tests._headless_tk  # must come before any window is created
import sys
try:
    import tkinter as tk
except ImportError:
    sys.exit(99)
try:
    root = tk.Tk()
except tk.TclError:
    sys.exit(99)

def pump(times=5):
    for _ in range(times):
        root.update()

pump()
assert root.winfo_viewable() == 0, "bare root was shown"

from netforge.app import App
app = App(root)

# Everything that would normally put the window on screen / take focus.
root.deiconify()
root.state("normal")
root.state("zoomed")
root.lift()
root.focus_force()
root.attributes("-topmost", True)
root.grab_set()
pump()
assert root.winfo_viewable() == 0, "main window was shown"
assert root.state() == "withdrawn", root.state()

# Open a real dialog (it calls grab_set, which fails on an unmapped
# window unless the helper neutralises it).
app._sc_show_help()
dialogs = [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)]
assert len(dialogs) == 1, dialogs
dlg = dialogs[0]
dlg.deiconify()
dlg.lift()
dlg.focus_force()
pump()
assert dlg.winfo_viewable() == 0, "dialog was shown"
assert root.winfo_viewable() == 0, "main window was shown"

# Layout, geometry and widget queries still work while hidden.
root.geometry("900x600+40+40")
root.update_idletasks()
# (Tk applies a requested size only when a window is mapped, so the
# position is what can be read back here.)
assert root.geometry().endswith("+40+40"), root.geometry()
assert dlg.winfo_reqwidth() > 50 and dlg.winfo_reqheight() > 50
assert len(app.nb.tabs()) >= 5
assert dlg.title() == "Keyboard Shortcuts"

dlg.destroy()
root.destroy()
print("HEADLESS_OK")
"""


class TestHeadlessTk(unittest.TestCase):
    def test_app_and_dialog_stay_unmapped(self):
        proc = subprocess.run(
            [sys.executable, "-c", _SCRIPT],
            cwd=_REPO_ROOT, capture_output=True, text=True, check=False)
        if proc.returncode == _SKIP_CODE:
            self.skipTest("Tk unavailable (no display)")
        self.assertEqual(
            proc.returncode, 0,
            msg=f"headless check failed\nSTDOUT:\n{proc.stdout}\n"
                f"STDERR:\n{proc.stderr}")
        self.assertIn("HEADLESS_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
