"""Export or import a single model, role or profile as a JSON file.

An export file looks like::

    {"format": "netforge-partial", "format_version": 1,
     "kind": "role", "name": "Access Port",
     "netforge_version": "1.5.5", "data": {...}}

Logic only: the caller picks the path and decides what to do about a
name clash. Note that an exported profile carries whatever credentials
the profile holds, in plain text.
"""

import json
import os
from dataclasses import dataclass, field

from .. import VERSION
from . import storage

FORMAT = "netforge-partial"
FORMAT_VERSION = 1

# kind -> the settings file its items live in (top-level keys are names).
KIND_FILES = {
    "model": "models.json",
    "role": "roles.json",
    "profile": "profiles.json",
}

ON_CLASH = ("report", "overwrite", "rename")
_TMP_SUFFIX = ".tmp"
_UNASSIGNED = ("", "unassigned")


class PartialError(Exception):
    """An item could not be exported, or a file is not safe to import.
    The message is written to be shown to the user as-is."""


@dataclass
class ImportResult:
    """What ``import_item`` did.

    ``clash`` is True when nothing was imported because ``name`` is
    already taken; call again with on_clash="overwrite", or
    on_clash="rename" and a new name, or drop it to cancel.
    ``warnings`` lists roles a profile names that don't exist here.
    """
    kind: str
    name: str
    imported: bool
    clash: bool = False
    overwritten: bool = False
    netforge_version: str = ""
    warnings: list = field(default_factory=list)


def _check_kind(kind):
    if kind not in KIND_FILES:
        raise PartialError(
            f"Unknown kind '{kind}'. Expected one of: "
            f"{', '.join(KIND_FILES)}.")


def _load_items(kind):
    """The live {name: item} dict for a kind. A settings file that is
    damaged is reported, never replaced."""
    fname = KIND_FILES[kind]
    try:
        items = storage.load_json(fname)
    except (OSError, ValueError) as exc:
        raise PartialError(
            f"Your {fname} could not be read ({exc}). "
            "Nothing was changed.") from exc
    if not isinstance(items, dict):
        raise PartialError(
            f"Your {fname} is not in the expected format. "
            "Nothing was changed.")
    return items


def _write_json_atomic(path, data):
    # Written under a temporary name and renamed when complete, so a run
    # that stops partway never leaves a half-written file at ``path``.
    tmp = path + _TMP_SUFFIX
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


# ---- shape checks ----
# Only what must hold for the app to use the item. Optional keys may be
# missing (files from older versions) and unknown keys are kept (files
# from newer ones).

def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _model_problem(d):
    groups = d.get("port_groups")
    if not isinstance(groups, list):
        return "it has no list of port groups"
    for g in groups:
        if not (isinstance(g, dict) and isinstance(g.get("prefix"), str)
                and _is_int(g.get("start")) and _is_int(g.get("end"))):
            return "a port group is missing its prefix, start or end"
    if not isinstance(d.get("provision", ""), str):
        return "its provision value is not text"
    return None


def _role_problem(d):
    if not isinstance(d.get("commands"), str):
        return "it has no commands text"
    return None


def _profile_problem(d):
    pas = d.get("port_assignments", [])
    if not isinstance(pas, list) or not all(isinstance(p, dict) for p in pas):
        return "its port assignments are not a list of entries"
    for p in pas:
        if not isinstance(p.get("role", ""), str):
            return "a port assignment's role is not text"
    if not isinstance(d.get("role_variables", {}), dict):
        return "its role variables are not a set of name/value pairs"
    return None


_SHAPE = {"model": _model_problem, "role": _role_problem,
          "profile": _profile_problem}


def _clean_name(name):
    if not isinstance(name, str) or not name.strip():
        return None
    return name.strip()


def missing_roles(profile, roles):
    """Role names a profile's port assignments use that are not in
    ``roles``, in first-seen order without repeats."""
    missing = []
    for pa in profile.get("port_assignments") or []:
        role = pa.get("role") if isinstance(pa, dict) else None
        if not isinstance(role, str) or role in _UNASSIGNED:
            continue
        if role not in roles and role not in missing:
            missing.append(role)
    return missing


def suggest_name(kind, name):
    """A free name based on ``name``: "X (2)", "X (3)", ..."""
    _check_kind(kind)
    items = _load_items(kind)
    if name not in items:
        return name
    n = 2
    while f"{name} ({n})" in items:
        n += 1
    return f"{name} ({n})"


def export_item(kind, name, path):
    """Write the named model, role or profile to ``path``. Returns the
    payload written. Raises PartialError if there is no such item."""
    _check_kind(kind)
    items = _load_items(kind)
    if name not in items:
        raise PartialError(f"There is no {kind} named '{name}'.")
    payload = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "kind": kind,
        "name": name,
        "netforge_version": VERSION,
        "data": items[name],
    }
    try:
        _write_json_atomic(path, payload)
    except OSError as exc:
        raise PartialError(f"Could not write '{path}': {exc}") from exc
    return payload


def read_export(path, expected_kind=None):
    """Read and check an export file. Returns its payload dict (format,
    kind, name, netforge_version, data). Raises PartialError with a
    readable reason when the file is damaged, is not a NetForge export,
    or holds a different kind than ``expected_kind``."""
    if expected_kind is not None:
        _check_kind(expected_kind)
    try:
        with open(path, encoding="utf-8") as f:
            payload = json.load(f)
    except OSError as exc:
        raise PartialError(f"Could not read '{path}': {exc}") from exc
    except ValueError as exc:  # bad JSON, or not UTF-8 text
        raise PartialError(
            "This file is damaged or is not a NetForge export "
            f"(not valid JSON: {exc}).") from exc

    if not isinstance(payload, dict) or payload.get("format") != FORMAT:
        raise PartialError(
            "This file is not a NetForge model, role or profile export.")
    fv = payload.get("format_version")
    if not _is_int(fv) or fv < 1:
        raise PartialError("This export file has no valid format version.")
    if fv > FORMAT_VERSION:
        made_by = payload.get("netforge_version")
        raise PartialError(
            "This export was made by a newer NetForge"
            + (f" ({made_by})" if isinstance(made_by, str) and made_by
               else "")
            + f" than this one ({VERSION}). Update NetForge to import it.")

    kind = payload.get("kind")
    if kind not in KIND_FILES:
        raise PartialError(
            f"This export holds an unknown kind of item ({kind!r}). "
            f"Expected one of: {', '.join(KIND_FILES)}.")
    if expected_kind is not None and kind != expected_kind:
        raise PartialError(
            f"This file holds a {kind}, not a {expected_kind}.")

    name = _clean_name(payload.get("name"))
    if name is None:
        raise PartialError(f"This export does not name its {kind}.")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise PartialError(
            f"This export does not contain the {kind}'s settings.")
    problem = _SHAPE[kind](data)
    if problem:
        raise PartialError(
            f"The {kind} '{name}' in this file is not usable: {problem}.")

    version = payload.get("netforge_version")
    return {
        "format": FORMAT,
        "format_version": fv,
        "kind": kind,
        "name": name,
        "netforge_version": version if isinstance(version, str) else "",
        "data": data,
    }


def import_item(path, expected_kind=None, on_clash="report", new_name=None):
    """Import the item in an export file into the live settings.

    on_clash says what to do when the name is already taken:
      "report"    - import nothing; the result has clash=True (default)
      "overwrite" - replace the existing item
      "rename"    - import as ``new_name``; if that is taken too, import
                    nothing and report the clash on ``new_name``

    Returns an ImportResult. A profile naming roles that don't exist
    here is still imported; the names come back in ``warnings``.
    Raises PartialError for an unusable file (see ``read_export``).
    """
    if on_clash not in ON_CLASH:
        raise ValueError(f"on_clash must be one of {ON_CLASH}")
    payload = read_export(path, expected_kind)
    kind, data = payload["kind"], payload["data"]

    name = payload["name"]
    if on_clash == "rename":
        name = _clean_name(new_name)
        if name is None:
            raise PartialError("Enter a new name to import under.")

    items = _load_items(kind)
    exists = name in items
    result = ImportResult(kind=kind, name=name, imported=False,
                          netforge_version=payload["netforge_version"])
    if kind == "profile":
        result.warnings = missing_roles(data, _load_items("role"))
    if exists and on_clash != "overwrite":
        result.clash = True
        return result

    items[name] = data
    os.makedirs(storage.DATA_DIR, exist_ok=True)
    try:
        _write_json_atomic(
            os.path.join(storage.DATA_DIR, KIND_FILES[kind]), items)
    except OSError as exc:
        raise PartialError(
            f"Could not save the {kind}: {exc}. Nothing was changed.") from exc
    result.imported = True
    result.overwritten = exists
    return result
