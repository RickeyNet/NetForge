"""Keep every Tk window a test creates off the desktop.

Importing this module patches tkinter so that each ``tkinter.Tk`` and
``Toplevel`` created afterwards is withdrawn before the event loop can map
it, and so that the calls which would show a window or take keyboard focus
(deiconify, iconify, state normal/zoomed/iconic, lift, focus_force,
grab_set, -topmost / -fullscreen attributes) do nothing. Everything else -
update(), update_idletasks(), geometry(), winfo_* queries - is untouched, so
layout and widget logic can still be exercised.

Tests only: nothing under netforge/ imports this. Use it by importing it
*before* the first window is created:

* in the test process - tests/conftest.py does it for the whole suite;
* in a child process a test launches - put ``import tests._headless_tk``
  at the top of the child script (the child's cwd must be the repo root).

Not covered: the native message / file-chooser boxes (tkinter.messagebox,
tkinter.filedialog), which are not Tk windows, and raw ``tk.call("wm", ...)``
calls that bypass the tkinter methods. Note that wait_window() on a dialog
still blocks until the dialog is destroyed, exactly as it does on screen.
"""

try:
    import tkinter as _tk
except ImportError:  # Python built without Tk - nothing to hide.
    _tk = None

# Window attributes that show the window or put it above others.
_BLOCKED_ATTRS = {"-topmost", "-fullscreen", "-zoomed"}
# wm state values that would map the window (or its taskbar button).
_BLOCKED_STATES = {"normal", "zoomed", "iconic", "icon"}


def _is_window(widget):
    return isinstance(widget, (_tk.Tk, _tk.Toplevel))


def _install():
    if _tk is None or getattr(_tk, "_netforge_headless", False):
        return
    _tk._netforge_headless = True

    real_withdraw = _tk.Wm.wm_withdraw
    real_state = _tk.Wm.wm_state
    real_attributes = _tk.Wm.wm_attributes
    real_lift = _tk.Misc.tkraise

    def _wrap_init(cls):
        real_init = cls.__init__

        def __init__(self, *args, **kwargs):
            real_init(self, *args, **kwargs)
            # A new toplevel is only mapped at the next idle; withdrawing
            # now means it never reaches the screen.
            try:
                real_withdraw(self)
            except _tk.TclError:
                pass
        __init__.__wrapped__ = real_init
        cls.__init__ = __init__

    _wrap_init(_tk.Tk)
    _wrap_init(_tk.Toplevel)

    def _noop(self, *args, **kwargs):
        return None

    def wm_state(self, newstate=None):
        if newstate is not None and str(newstate) in _BLOCKED_STATES:
            return ""
        return real_state(self, newstate)

    def wm_attributes(self, *args, **kwargs):
        blocked = False
        for key in list(kwargs):
            if "-" + key in _BLOCKED_ATTRS and kwargs[key] is not None:
                del kwargs[key]
                blocked = True
        if len(args) >= 2:
            kept = []
            for i in range(0, len(args) - 1, 2):
                if str(args[i]) in _BLOCKED_ATTRS:
                    blocked = True
                else:
                    kept.extend(args[i:i + 2])
            args = tuple(kept)
        if blocked and not args and not kwargs:
            return ""
        return real_attributes(self, *args, **kwargs)

    def lift(self, aboveThis=None):
        # Stacking order inside a window still matters; raising the window
        # itself does not.
        if _is_window(self):
            return None
        return real_lift(self, aboveThis)

    Wm, Misc = _tk.Wm, _tk.Misc
    Wm.wm_deiconify = Wm.deiconify = _noop
    Wm.wm_iconify = Wm.iconify = _noop
    Wm.wm_state = Wm.state = wm_state
    Wm.wm_attributes = Wm.attributes = wm_attributes
    Misc.tkraise = Misc.lift = lift
    Misc.focus_force = _noop
    # A grab on an unmapped window raises "window not viewable".
    Misc.grab_set = _noop
    Misc.grab_set_global = _noop
    # Would wait forever for a window that is never shown.
    Misc.wait_visibility = _noop


_install()
