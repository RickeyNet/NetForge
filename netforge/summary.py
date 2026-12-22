"""Dry-run summary: what a render is about to produce, without rendering.

Pure functions only (no tkinter), so the Generate tab and the tests share
one definition of what the summary says.
"""

from netforge.data.iface import expand_port_groups_for_stack
from netforge.render.l3 import (
    _assigned_port_names,
    _sw_loopbacks_map,
    _vlan_id_remap,
)
from netforge.render.normalize import _normalize_l3_sections
from netforge.validate import validate_switch_config

# Most problem lines the panel lists before it says "+N more".
MAX_LISTED = 5


def _disabled_port_count(model, base, assigned):
    """Ports the renderer will shut down with the disabled-port template.

    Mirrors the Interfaces pass of ``render_config_sections``: every model
    port that Step 2 left without a role, except the dedicated management
    port (GigabitEthernet0/x), and none at all when the base settings have
    no disabled-port template.
    """
    if not (base.get("disabled_port_template") or "").strip():
        return 0
    stack = model.get("stack_members", 1)
    count = 0
    for pg in expand_port_groups_for_stack(
            model.get("port_groups", []) or [], stack):
        prefix = pg.get("prefix", "")
        if prefix.startswith("GigabitEthernet0/"):
            continue
        try:
            start, end = int(pg.get("start")), int(pg.get("end"))
        except (TypeError, ValueError):
            continue
        for i in range(start, end + 1):
            if f"{prefix}{i}" not in assigned:
                count += 1
    return count


def _loopback0_ip(profile_sections, sw):
    sw_lb = _sw_loopbacks_map(sw).get("0", {})
    ip = (sw_lb.get("ip") or "").strip()
    if ip:
        return ip
    for entry in (profile_sections.get("loopback") or {}).get("entries") or []:
        if (str(entry.get("number") or "0").strip() or "0") == "0":
            return (entry.get("ip") or "").strip()
    return ""


def _l3_mgmt_vlan(profile, svi_sec, sw):
    """Management VLAN id an L3 profile's mgmt SVI will use on this switch."""
    entries = svi_sec.get("entries") or []
    profile_vlan = str((entries[0] if entries else {}).get("vlan") or "").strip()
    sw_list = [i for i in (sw.get("mgmt_svis") or []) if isinstance(i, dict)]
    vlan = str((sw_list[0] if sw_list else {}).get("vlan") or "").strip()
    if not vlan:
        vlan = _vlan_id_remap(profile, sw).get(profile_vlan, profile_vlan)
    return vlan or str(profile.get("mgmt_vlan") or "1").strip() or "1"


def _management(profile, sw):
    """``(kind, value)``: kind is "vlan" or "loopback0"."""
    if not profile.get("layer3"):
        return "vlan", str(profile.get("mgmt_vlan") or "1").strip() or "1"
    sections = _normalize_l3_sections(profile)
    svi_sec = sections.get("mgmt_svi") or {}
    if svi_sec.get("enabled") and not (
            sections.get("loopback") or {}).get("enabled"):
        return "vlan", _l3_mgmt_vlan(profile, svi_sec, sw)
    return "loopback0", _loopback0_ip(sections, sw)


def dry_run_summary(model, profile, roles, base, sw, model_name=""):
    """Summarize a pending render. Same inputs as ``render_config``.

    Returns a dict:
      model_name, stack_size, assigned_ports, disabled_ports,
      management_kind ("vlan" | "loopback0"), management_value,
      errors, warnings  (the lists ``validate_switch_config`` produces).
    """
    model = model or {}
    profile = profile or {}
    roles = roles or {}
    base = base or {}
    sw = sw or {}
    assigned = _assigned_port_names(
        profile.get("port_assignments") or [], roles)
    kind, value = _management(profile, sw)
    errors, warnings = validate_switch_config(model, profile, roles, base, sw)
    return {
        "model_name": model_name or "",
        "stack_size": model.get("stack_members", 1) or 1,
        "assigned_ports": len(assigned),
        "disabled_ports": _disabled_port_count(model, base, assigned),
        "management_kind": kind,
        "management_value": value,
        "errors": errors,
        "warnings": warnings,
    }


def _problem_lines(title, items):
    if not items:
        return []
    lines = [f"{title} ({len(items)}):"]
    lines += [f"  - {m}" for m in items[:MAX_LISTED]]
    if len(items) > MAX_LISTED:
        lines.append(f"  - +{len(items) - MAX_LISTED} more")
    return lines


def format_summary(summary):
    """Render a ``dry_run_summary`` dict as the panel's plain text."""
    stack = summary["stack_size"]
    stack_txt = "1 switch" if stack == 1 else f"stack of {stack}"
    if summary["management_kind"] == "loopback0":
        mgmt = "Loopback0 address: " + (
            summary["management_value"] or "not set")
    else:
        mgmt = f"Management VLAN: {summary['management_value']}"
    lines = [
        f"Model: {summary['model_name'] or '(none)'} ({stack_txt})",
        f"Ports: {summary['assigned_ports']} assigned, "
        f"{summary['disabled_ports']} disabled",
        mgmt,
    ]
    lines += _problem_lines("Errors", summary["errors"])
    lines += _problem_lines("Warnings", summary["warnings"])
    if not summary["errors"] and not summary["warnings"]:
        lines.append("No warnings.")
    return "\n".join(lines)
