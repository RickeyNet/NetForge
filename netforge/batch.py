"""Batch generation from CSV: the parser and the file writer.

The parser reads a CSV with one switch per row and turns each row into
the same ``sw`` dict the Generate tab builds (``GenerateTab._sw_dict``),
or into a list of problems. :func:`generate_batch` then renders each good
row and writes one config file per switch. No UI here.

The header row names the fields. Names are matched loosely (case, spaces,
dashes and underscores don't matter) and common spellings are accepted,
e.g. ``Management IP``, ``mgmt_ip`` and ``mgmt-ip`` are the same column.
"""

import csv
import io
import os
import re
import stat
import time

from netforge.data.base_settings import resolve_base
from netforge.render import render_config
from netforge.ui.filename_template import (
    apply_filename_template, safe_file_name)
from netforge.validate import validate_switch_config

# Canonical column -> other accepted spellings (after normalizing).
_ALIASES = {
    "hostname":         ("host_name", "host", "name", "switch", "switch_name"),
    "model":            ("switch_model",),
    "profile":          ("site_profile",),
    "stack_size":       ("stack", "stack_members", "stack_count"),
    "mgmt_ip":          ("management_ip", "ip", "ip_address"),
    "mgmt_mask":        ("management_mask", "mask", "subnet_mask"),
    "default_gateway":  ("gateway", "management_gateway", "mgmt_gateway"),
    "enable_secret":    ("secret", "enable_password", "enable"),
    "admin_password":   ("password", "local_password", "user_password"),
    "local_username":   ("username", "admin_username", "user", "admin_user"),
    "domain_name":      ("domain",),
    "oob_ip":           ("oob_address",),
    "oob_mask":         (),
    "work_order":       ("workorder", "ticket"),
    "vlan_definitions": ("vlans",),
    "router_id":        ("routerid",),
}
_COLUMN = {}
for _canon, _others in _ALIASES.items():
    for _n in (_canon,) + _others:
        _COLUMN[_n] = _canon

# The columns a batch CSV may have, by their plain names, in the order
# the template lists them.
COLUMNS = tuple(_ALIASES)

MAX_STACK = 16
# The Generate tab's fallback when the base settings name no template.
DEFAULT_FILENAME_TEMPLATE = "{{ hostname }}_{{ model }}_{{ profile }}"
_DEFAULT_USERNAME = "admin"


def _norm_header(text):
    return re.sub(r"[^a-z0-9]+", "_", (text or "").strip().lower()).strip("_")


def _delimiter(header_line):
    """Comma unless the header clearly uses ';' or tab (regional exports)."""
    # Count each candidate outside double quotes, so a quoted column name
    # such as "Model, type" doesn't vote. Most separators wins; a tie
    # (or none at all) goes to the earlier candidate, comma first.
    counts = dict.fromkeys((",", ";", "\t"), 0)
    quoted = False
    for ch in header_line:
        if ch == '"':
            quoted = not quoted
        elif not quoted and ch in counts:
            counts[ch] += 1
    return max(counts, key=counts.get)


def _decode(data):
    """Bytes -> text. UTF-8 (with or without BOM), else Windows-1252."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _lookup(table, name):
    """Find ``name`` in a dict of models/profiles; exact, then any case."""
    if name in table:
        return name
    matches = [k for k in table if k.lower() == name.lower()]
    return matches[0] if len(matches) == 1 else None


def _build_sw(v):
    """The ``sw`` dict for one row, with the keys ``_sw_dict`` builds."""
    users = []
    username, password = v["local_username"], v["admin_password"]
    if username or password:
        users.append({"name": username or _DEFAULT_USERNAME,
                      "password": password, "privilege": 15})
    first = users[0] if users else {}
    return {
        "hostname":         v["hostname"],
        "users":            users,
        "local_username":   first.get("name", ""),
        "enable_secret":    v["enable_secret"],
        "admin_password":   first.get("password", ""),
        "domain_name":      v["domain_name"],
        "mgmt_ip":          v["mgmt_ip"],
        "mgmt_mask":        v["mgmt_mask"],
        "default_gateway":  v["default_gateway"],
        "oob_ip":           v["oob_ip"],
        "oob_mask":         v["oob_mask"],
        "work_order":       v["work_order"],
        # One definition per line; a cell may use ";" between them.
        "vlan_definitions": v["vlan_definitions"],
        # Layer-3 fields have no CSV columns yet: present and empty, as
        # the Generate tab leaves them for a profile without layer 3.
        "loopbacks": [], "loopback0_ip": "", "loopback0_mask": "",
        "loopback0_desc": "",
        "routed_mgmt_interfaces": [], "routed_mgmt_ip": "",
        "routed_mgmt_mask": "",
        "mgmt_svis": [], "mgmt_svi_ip": "", "mgmt_svi_mask": "",
        "mgmt_svi_vlan": "",
        "router_id":        v["router_id"],
        "routed_iface_ips": {},
        "svi_ips":          {},
        "static_routes":    [],
        "bgp_instances":    [],
    }


def parse_batch_text(text, models, profiles):
    """Parse CSV text. See :func:`parse_batch_csv` for the result."""
    text = (text or "").lstrip("\ufeff")
    lines = text.splitlines()
    header_line = next((ln for ln in lines if ln.strip()), "")
    if not header_line:
        return []
    reader = csv.reader(io.StringIO(text, newline=""),
                        delimiter=_delimiter(header_line))
    records = [(reader.line_num, rec) for rec in reader]
    # Drop blank lines, keeping each record's line number in the file.
    records = [(n, rec) for n, rec in records
               if any((c or "").strip() for c in rec)]
    if not records:
        return []
    header = records[0][1]

    # Problems with the header apply to every row.
    file_problems = []
    columns, seen = [], {}
    for raw in header:
        canon = _COLUMN.get(_norm_header(raw))
        if not (raw or "").strip():
            columns.append(None)
            continue
        if canon is None:
            file_problems.append(f"Unknown column '{raw.strip()}'")
        elif canon in seen:
            file_problems.append(
                f"Columns '{seen[canon]}' and '{raw.strip()}' are the same "
                "field")
            canon = None
        else:
            seen[canon] = raw.strip()
        columns.append(canon)

    results = []
    for line_no, rec in records[1:]:
        problems = list(file_problems)
        values = dict.fromkeys(_ALIASES, "")
        for i, cell in enumerate(rec):
            cell = (cell or "").strip()
            if i >= len(columns):
                if cell:
                    problems.append(
                        "Row has more values than the header has columns")
                    break
                continue
            if columns[i]:
                values[columns[i]] = cell
        values["vlan_definitions"] = "\n".join(
            p.strip() for p in re.split(r"[;\n]", values["vlan_definitions"])
            if p.strip())

        hostname = values["hostname"]
        if not hostname:
            problems.append("Hostname is missing")

        model_name = profile_name = None
        if not values["model"]:
            problems.append("Model is missing")
        else:
            model_name = _lookup(models or {}, values["model"])
            if model_name is None:
                problems.append(f"Unknown model '{values['model']}'")
        if not values["profile"]:
            problems.append("Profile is missing")
        else:
            profile_name = _lookup(profiles or {}, values["profile"])
            if profile_name is None:
                problems.append(f"Unknown profile '{values['profile']}'")

        stack = None
        if values["stack_size"]:
            s = values["stack_size"]
            if s.isdigit() and 1 <= int(s) <= MAX_STACK:
                stack = int(s)
            else:
                problems.append(
                    f"Stack size: '{s}' is not a number from 1 to "
                    f"{MAX_STACK}")

        # A named user with no password would be written to the config
        # with a blank secret.
        if values["local_username"] and not values["admin_password"]:
            problems.append(
                f"Password is missing for user '{values['local_username']}'")

        sw = _build_sw(values)
        model = dict((models or {}).get(model_name) or {})
        if stack is not None:
            model["stack_members"] = stack
        profile = (profiles or {}).get(profile_name) or {}
        # Only the errors: the advisory warnings need the roles and base
        # settings, which belong to the rendering step.
        errors, _warnings = validate_switch_config(model, profile, {}, {}, sw)
        problems.extend(errors)

        results.append({
            "row": line_no, "hostname": hostname,
            "model": model_name, "profile": profile_name,
            "stack_size": stack, "sw": sw, "problems": problems,
        })

    by_host = {}
    for r in results:
        if r["hostname"]:
            by_host.setdefault(r["hostname"].lower(), []).append(r)
    for group in by_host.values():
        if len(group) > 1:
            for r in group:
                others = ", ".join(str(o["row"]) for o in group if o is not r)
                r["problems"].append(
                    f"Duplicate hostname '{r['hostname']}' "
                    f"(also on row {others})")

    for r in results:
        if r["problems"]:
            r["sw"] = None
    return results


def parse_batch_csv(path, models, profiles):
    """Read a batch CSV file and return one result dict per data row.

    ``models`` and ``profiles`` are the app's dicts, keyed by name. Each
    result has:

    - ``row``: the row's line number in the file (the header is row 1)
    - ``hostname``: as written in the file ('' when missing)
    - ``model`` / ``profile``: the matched names, or None when unknown
    - ``stack_size``: the stack size to use instead of the model's own,
      or None when the column is blank or absent
    - ``sw``: the per-switch dict ready for rendering, or None when the
      row has problems
    - ``problems``: human-readable strings; empty when the row is good

    An empty file, or one with only a header, gives an empty list.
    """
    with open(path, "rb") as f:
        return parse_batch_text(_decode(f.read()), models, profiles)


def write_csv_template(path):
    """Write a header-only CSV naming every column the parser accepts."""
    with open(path, "w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerow(COLUMNS)


def _default_port_assignments(profile):
    """The profile's own port assignments, as Step 2 of the wizard hands
    them to the renderer when the user changes nothing: rows without an
    interface or a role (or marked "unassigned") are left out."""
    pas = []
    for pa in profile.get("port_assignments") or []:
        iface = (pa.get("interfaces") or "").strip()
        role = pa.get("role") or ""
        if iface and role and role != "unassigned":
            pas.append({"interfaces": iface, "role": role,
                        "description": (pa.get("description") or "").strip()})
    return pas


def _write_new(path, text):
    """Write ``text`` to ``path`` only if nothing is there yet.

    Raises FileExistsError when the name is taken. The text goes to a
    temporary file first and is given its real name only when complete,
    so an interrupted run never leaves a half-written config under a
    real name (which a rerun would then skip as "already exists").
    """
    if os.path.lexists(path):
        raise FileExistsError(path)
    folder, name = os.path.split(path)
    tmp = os.path.join(folder, f".{name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        try:
            # A hard link never replaces an existing name, on any OS.
            os.link(tmp, path)
        except FileExistsError:
            raise
        except OSError:
            # No hard links here (some network / FAT drives): create the
            # file exclusively instead; still never an overwrite.
            with open(path, "x", encoding="utf-8") as f:
                f.write(text)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


# A write takes a moment, so a temporary file this old was left behind by
# a run that was killed; anything younger may belong to a run in progress
# (another NetForge window writing to the same folder).
_STALE_TMP_SECONDS = 600
_TMP_NAME = re.compile(r"^\..+\.\d+\.tmp$")


def _remove_stale_tmp(folder, now=None):
    """Delete temporary files an interrupted run left in ``folder``.

    Only plain files named the way :func:`_write_new` names its own
    ('.<name>.<pid>.tmp') and untouched for ten minutes go; a folder that
    is missing or unreadable, or a file that will not delete, is ignored.
    Returns the paths removed.
    """
    removed = []
    try:
        names = os.listdir(folder)
    except OSError:
        return removed
    now = time.time() if now is None else now
    for name in names:
        if not _TMP_NAME.match(name):
            continue
        path = os.path.join(folder, name)
        try:
            st = os.lstat(path)
            if not stat.S_ISREG(st.st_mode):
                continue
            if now - st.st_mtime < _STALE_TMP_SECONDS:
                continue
            os.remove(path)
            removed.append(path)
        except OSError:
            pass
    return removed


def generate_batch(rows, folder, models, profiles, roles, base_root,
                   template=None, extension=".txt", progress=None,
                   should_stop=None):
    """Render every good row from the parser and write one file each.

    ``rows`` is the list :func:`parse_batch_csv` returns. ``models``,
    ``profiles`` and ``roles`` are the app's dicts and ``base_root`` its
    base settings (``{"sets": ..., "default": ...}``); each row uses the
    base set its profile names, as the Generate tab does. Files go into
    ``folder`` (created if missing), named by ``template`` or, when that
    is None, by the base set's ``filename_template``.

    Nothing is ever overwritten, and one bad row never stops the rest.
    Temporary files a killed earlier run left in ``folder`` are removed.
    Returns one outcome dict per row, in order:

    - ``row`` / ``hostname``: from the parsed row
    - ``status``: ``"written"``, ``"skipped"`` (a file with that name is
      already there, from before or from an earlier row) or ``"failed"``
    - ``path``: the file written, or the one in the way; None for a row
      that failed before a name was chosen
    - ``problems``: why it was skipped or failed; empty when written
    - ``warnings``: advisory validation messages; the file is still
      written

    ``progress``, when given, is called with each row's outcome as soon
    as that row is finished, so a caller can show a long run as it goes.
    ``should_stop``, when given, is asked before each row; once it
    returns true the remaining rows are left alone (nothing is written
    for them and they get no outcome).
    """
    outcomes = []
    _remove_stale_tmp(folder)
    for r in rows or []:
        if should_stop is not None and should_stop():
            break
        out = {"row": r.get("row"), "hostname": r.get("hostname", ""),
               "status": "failed", "path": None, "problems": [],
               "warnings": []}
        outcomes.append(out)
        try:
            sw = r.get("sw")
            if r.get("problems") or not sw:
                out["problems"] = list(r.get("problems") or
                                       ["Row has no settings to render"])
                continue
            if r.get("model") not in (models or {}):
                out["problems"] = [f"Unknown model '{r.get('model')}'"]
                continue
            if r.get("profile") not in (profiles or {}):
                out["problems"] = [f"Unknown profile '{r.get('profile')}'"]
                continue
            model = dict(models[r["model"]])
            if r.get("stack_size") is not None:
                model["stack_members"] = r["stack_size"]
            profile = dict(profiles[r["profile"]])
            profile["port_assignments"] = _default_port_assignments(profile)
            base = resolve_base(base_root, profile.get("base_set") or None)

            errors, warnings = validate_switch_config(
                model, profile, roles or {}, base, sw)
            out["warnings"] = list(warnings)
            if errors:
                out["problems"] = list(errors)
                continue
            text = render_config(model, profile, roles or {}, base, sw)

            name = apply_filename_template(
                template if template is not None else base.get(
                    "filename_template", DEFAULT_FILENAME_TEMPLATE),
                hostname=sw["hostname"], model=r["model"],
                profile=r["profile"], work_order=sw.get("work_order", ""))
            # Checked again with the extension on: "sw1" + "." or an
            # empty extension must not end in a dot or name a device.
            path = os.path.join(
                folder, safe_file_name(name + (extension or "")))
            out["path"] = path
            os.makedirs(folder, exist_ok=True)
            try:
                _write_new(path, text)
            except FileExistsError:
                out["status"] = "skipped"
                taken = os.path.basename(path)
                out["problems"] = [
                    f"A file named '{taken}' already exists; not overwritten"]
                continue
            out["status"] = "written"
        except Exception as exc:  # one bad row must not stop the batch
            out["status"] = "failed"
            out["problems"] = [f"Could not generate: {exc}"]
        finally:
            if progress is not None:
                progress(out)
    return outcomes
