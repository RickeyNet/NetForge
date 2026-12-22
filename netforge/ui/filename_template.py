"""Filename template expansion for saved configs."""

import re
from datetime import date

# Names Windows keeps for devices. A file called one of these (with or
# without an extension, in any letter case) opens the device instead of
# a file on disk, or fails with a confusing error.
_RESERVED_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"]
    + [f"{dev}{n}" for dev in ("COM", "LPT") for n in "0123456789\u00b9\u00b2\u00b3"])


def safe_file_name(name):
    """Make ``name`` (a bare file name, no folders) safe on Windows too.

    Trailing dots and spaces go, since Windows silently drops them and
    the file would get a different name than the one reported. A name
    whose part before the first dot is a reserved device name (CON, NUL,
    COM1, ...) gets a leading underscore. The same result is used on
    every OS so a saved config can be copied anywhere. An empty result
    becomes "config".
    """
    name = name.strip().rstrip(". ")
    if name.split(".", 1)[0].rstrip(" ").upper() in _RESERVED_NAMES:
        name = "_" + name
    return name or "config"


def apply_filename_template(template, *, hostname="", model="", profile="",
                            work_order=""):
    """Expand {{ var }} placeholders in a filename template.

    Supported variables: hostname, model, profile, date (YYYY-MM-DD),
    work_order.
    Returns a sanitized string safe for use as a file name.
    """
    today = date.today().strftime("%Y-%m-%d")
    subs = {"hostname": hostname, "model": model,
            "profile": profile, "date": today,
            "work_order": work_order}
    result = template
    for key, val in subs.items():
        result = result.replace("{{ " + key + " }}", val)
        result = result.replace("{{" + key + "}}", val)
    # remove characters invalid in file names on Windows and Unix
    result = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", result)
    return safe_file_name(result)
