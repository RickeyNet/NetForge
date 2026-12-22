"""Batch generation from CSV: the parser.

Reads a CSV with one switch per row and turns each row into the same
``sw`` dict the Generate tab builds (``GenerateTab._sw_dict``), or into a
list of problems. No UI and no rendering here.

The header row names the fields. Names are matched loosely (case, spaces,
dashes and underscores don't matter) and common spellings are accepted,
e.g. ``Management IP``, ``mgmt_ip`` and ``mgmt-ip`` are the same column.
"""

import csv
import io
import re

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

MAX_STACK = 16
_DEFAULT_USERNAME = "admin"


def _norm_header(text):
    return re.sub(r"[^a-z0-9]+", "_", (text or "").strip().lower()).strip("_")


def _delimiter(header_line):
    """Comma unless the header clearly uses ';' or tab (regional exports)."""
    for d in (",", ";", "\t"):
        if d in header_line:
            return d
    return ","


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
