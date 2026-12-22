"""Suite-wide test setup.

Importing the helper here keeps any Tk window built in the test process
off the desktop (see tests/_headless_tk.py). Child processes the tests
launch import it themselves.
"""

import tests._headless_tk  # noqa: F401
