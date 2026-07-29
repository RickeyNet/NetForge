"""Format validation for config inputs (IPv4 addresses, masks, VLAN IDs).

Pure functions shared by the Generate tab (pre-render checks) and the FTD
setup dialog (field checks) so a fat-fingered address is caught at the
desk instead of on the wire.
"""

import ipaddress
import re

from netforge.data.iface import (
    expand_port_groups_for_stack,
    expand_range_iface,
)

# Variables the renderer always injects into a role template, so a role
# referencing them is never "undefined". See render/render.py (port
# assignment context) and render/l3.py (_role_variables_for_switch).
_BUILTIN_ROLE_VARS = {"description", "ip", "mask", "ospf_pid"}
_VAR_RE = re.compile(r"{{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*}}")


def is_ipv4(value):
    try:
        ipaddress.IPv4Address((value or "").strip())
        return True
    except Exception:
        return False


def is_ipv4_mask(value):
    """True for a contiguous dotted-quad netmask (e.g. 255.255.255.0)."""
    v = (value or "").strip()
    if not is_ipv4(v):
        return False
    bits = int(ipaddress.IPv4Address(v))
    inv = bits ^ 0xFFFFFFFF          # the host part must be a run of 1s
    return (inv & (inv + 1)) == 0    # ...which means inv+1 is a power of 2


def is_vlan_id(value):
    v = str(value or "").strip()
    return v.isdigit() and 1 <= int(v) <= 4094


def _csv_ips_ok(value):
    parts = [p.strip() for p in str(value or "").split(",") if p.strip()]
    return all(is_ipv4(p) for p in parts)


def is_alnum(value):
    """True if *value* is letters/digits only (no spaces or punctuation).

    The registration key is substituted unquoted into the FMC console's
    `configure manager add <ip> <key>` command, so a space or shell/CLI
    metacharacter would silently split into extra arguments.
    """
    v = (value or "").strip()
    return v.isalnum()


_CHECKS = {
    "ip":     (is_ipv4,      "IPv4 address"),
    "mask":   (is_ipv4_mask, "subnet mask"),
    "vlan":   (is_vlan_id,   "VLAN ID (1-4094)"),
    "ip_csv": (_csv_ips_ok,  "comma-separated IPv4 list"),
    "alnum":  (is_alnum,     "alphanumeric value (no special characters)"),
}


def gateway_in_subnet(ip, mask, gateway):
    """True unless *ip*/*mask*/*gateway* are all well-formed AND the
    gateway falls outside the ip/mask subnet.

    Blank or malformed values pass (format is field_errors' job; this
    only adds the membership check once the individual values are
    already valid IPv4/mask/IPv4).
    """
    ip, mask, gateway = (v.strip() if isinstance(v, str) else v
                         for v in (ip, mask, gateway))
    if not ip or not mask or not gateway:
        return True
    if not (is_ipv4(ip) and is_ipv4_mask(mask) and is_ipv4(gateway)):
        return True
    network = ipaddress.IPv4Network(f"{ip}/{mask}", strict=False)
    return ipaddress.IPv4Address(gateway) in network


def subnet_error(label, ip, mask, gateway):
    """Error string if *gateway* isn't in the *ip*/*mask* subnet, else None.

    Mirrors the message the FTD day-0 wizard itself gives ("The
    management IP must be within the same subnet as the gateway IP"),
    surfaced up front instead of after minutes of a console retry loop.
    """
    if gateway_in_subnet(ip, mask, gateway):
        return None
    return (f"{label}: gateway '{gateway}' is not in the same subnet as "
            f"'{ip}/{mask}'")


def field_errors(specs):
    """Validate ``(label, value, kind)`` triples; blank values pass.

    ``kind`` is one of 'ip', 'mask', 'vlan', 'ip_csv'. Returns a list of
    human-readable error strings for the values that failed.
    """
    errors = []
    for label, value, kind in specs:
        v = value.strip() if isinstance(value, str) else value
        if v in (None, ""):
            continue
        check, name = _CHECKS[kind]
        if not check(v):
            errors.append(f"{label}: '{v}' is not a valid {name}")
    return errors


def _duplicate_interfaces(profile):
    """Interfaces assigned to more than one role in the profile."""
    seen, dups = set(), []
    for pa in profile.get("port_assignments") or []:
        for iface in expand_range_iface(pa.get("interfaces", "") or ""):
            key = iface.strip().lower()
            if not key:
                continue
            if key in seen:
                dups.append(iface.strip())
            else:
                seen.add(key)
    return sorted(set(dups))


def _role_variable_warnings(profile, roles):
    """Roles used by the profile that reference an unset {{ variable }}.

    Jinja renders an undefined variable as an empty string, so this is a
    likely-mistake warning rather than a hard error.
    """
    available = set(_BUILTIN_ROLE_VARS)
    available |= set((profile.get("role_variables") or {}).keys())
    warnings, seen = [], set()
    for pa in profile.get("port_assignments") or []:
        rname = pa.get("role") or ""
        if not rname or rname == "unassigned":
            continue
        cmds = ((roles or {}).get(rname) or {}).get("commands", "") or ""
        for var in _VAR_RE.findall(cmds):
            if var in available or (rname, var) in seen:
                continue
            seen.add((rname, var))
            warnings.append(
                f"Role '{rname}' uses {{{{ {var} }}}} which is not set in "
                f"the profile's role variables")
    return warnings


def _iter_strings(obj):
    """Yield every string nested anywhere in a dict/list structure."""
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _iter_strings(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _iter_strings(v)


def _unused_role_variable_warnings(profile, roles, base):
    """Profile role_variables that no role or base section references.

    Catches typos: defining `acccess_vlan` while the role uses
    `{{ access_vlan }}` flags both (the role's reference as undefined and
    this definition as unused). Checks the whole roles library and base
    so a variable used anywhere is considered used (keeps noise low).
    """
    defined = list((profile.get("role_variables") or {}).keys())
    if not defined:
        return []
    referenced = set()
    for role in (roles or {}).values():
        referenced.update(_VAR_RE.findall((role or {}).get("commands") or ""))
    for text in _iter_strings(base or {}):
        referenced.update(_VAR_RE.findall(text))
    for key in ("vlan_definitions", "ospf_config"):
        referenced.update(_VAR_RE.findall(profile.get(key) or ""))
    return [f"Profile variable '{name}' is defined but not used by any "
            "role or base section"
            for name in defined if name not in referenced]


def _norm_iface(name):
    """Normalize an interface name for loose matching.

    Returns (family, numeric-tail) where family is the first two letters
    of the type, lowercased, so abbreviations match full names
    (Gi1/0/1 == GigabitEthernet1/0/1).
    """
    s = (name or "").strip().lower()
    m = re.match(r"^([a-z][a-z\-]*)\s*(.*)$", s)
    if not m:
        return ("", s)
    return (m.group(1)[:2], m.group(2).replace(" ", ""))


def _model_interfaces(model):
    """(set of normalized interface names, set of families) for a model."""
    stack = model.get("stack_members", 1) or 1
    pgs = expand_port_groups_for_stack(
        model.get("port_groups", []) or [], stack)
    valid = set()
    for pg in pgs:
        prefix = pg.get("prefix", "")
        try:
            start, end = int(pg.get("start")), int(pg.get("end"))
        except (TypeError, ValueError):
            continue
        for i in range(start, end + 1):
            valid.add(_norm_iface(f"{prefix}{i}"))
    return valid, {fam for fam, _ in valid}


def _unknown_interface_warnings(profile, model):
    """Assigned physical ports that don't exist on the model/stack.

    Only flags ports in a family the model actually has (so Port-channel,
    Vlan, or Loopback assignments aren't false-flagged) whose specific
    number falls outside the model's range or stack size.
    """
    if not model or not model.get("port_groups"):
        return []
    valid, families = _model_interfaces(model)
    warnings, seen = [], set()
    for pa in profile.get("port_assignments") or []:
        for iface in expand_range_iface(pa.get("interfaces", "") or ""):
            iface = iface.strip()
            if not iface:
                continue
            norm = _norm_iface(iface)
            if (norm[0] in families and norm not in valid
                    and iface.lower() not in seen):
                seen.add(iface.lower())
                warnings.append(
                    f"Interface {iface} is not on the selected model "
                    "(check the port number or stack size)")
    return warnings


def validate_switch_config(model, profile, roles, base, sw):
    """Pre-render checks. Returns ``(errors, warnings)`` lists of strings.

    Errors should block generation; warnings are advisory. Only non-blank
    values are checked, so a partially filled switch is not over-flagged.
    """
    errors, warnings = [], []

    specs = [
        ("Management IP",   sw.get("mgmt_ip"),         "ip"),
        ("Management mask", sw.get("mgmt_mask"),       "mask"),
        ("Default gateway", sw.get("default_gateway"), "ip"),
        ("OOB IP",          sw.get("oob_ip"),          "ip"),
        ("OOB mask",        sw.get("oob_mask"),        "mask"),
        ("Router ID",       sw.get("router_id"),       "ip"),
    ]
    for svi in sw.get("svis") or []:
        v = svi.get("vlan")
        specs.append((f"SVI {v} VLAN", v,            "vlan"))
        specs.append((f"SVI {v} IP",   svi.get("ip"),   "ip"))
        specs.append((f"SVI {v} mask", svi.get("mask"), "mask"))
        for h in svi.get("helper_addresses") or []:
            specs.append((f"SVI {v} helper address", h, "ip"))
    for name, entry in (sw.get("routed_iface_ips") or {}).items():
        entry = entry or {}
        specs.append((f"Routed {name} IP",   entry.get("ip"),   "ip"))
        specs.append((f"Routed {name} mask", entry.get("mask"), "mask"))
    for r in sw.get("static_routes") or []:
        specs.append(("Static route network",  r.get("prefix"),   "ip"))
        specs.append(("Static route mask",     r.get("mask"),     "mask"))
        specs.append(("Static route next-hop", r.get("next_hop"), "ip"))
    for b in sw.get("bgp_instances") or []:
        specs.append(("BGP ISP gateway",       b.get("isp_gateway"),  "ip"))
        specs.append(("BGP advertised network", b.get("user_network"), "ip"))
        specs.append(("BGP advertised mask",    b.get("user_mask"),    "mask"))
        for f in b.get("peer_fills") or []:
            specs.append(("BGP peer IP", f.get("peer_ip"), "ip"))

    errors.extend(field_errors(specs))

    for iface in _duplicate_interfaces(profile):
        errors.append(
            f"Interface {iface} is assigned to more than one role")

    warnings.extend(_role_variable_warnings(profile, roles))
    warnings.extend(_unused_role_variable_warnings(profile, roles, base))
    warnings.extend(_unknown_interface_warnings(profile, model or {}))

    return errors, warnings
