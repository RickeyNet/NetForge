"""Tests for the dry-run summary shown above the Generate button."""

import copy
import json
import unittest
from pathlib import Path

from netforge.data.base_settings import load_base_settings, resolve_base
from netforge.summary import MAX_LISTED, dry_run_summary, format_summary

DATA = Path(__file__).resolve().parent.parent / "data"


def _load(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


MODELS = _load("models.json")
PROFILES = _load("profiles.json")
ROLES = _load("roles.json")

L2_PROFILE = "Cisco L2 Baseline (example)"
L3_PROFILE = "Cisco L3 Baseline (example)"
L2_MODEL = "C9200L-24T-4G-A"        # 24 + 4 ports, single switch
L3_MODEL = "C9300-24S-A 2 Stack"    # 41 ports per member, 1 mgmt port


def _summary(profile, model_name, sw=None):
    base = resolve_base(load_base_settings(), profile.get("base_set"))
    return dry_run_summary(MODELS[model_name], profile, ROLES, base,
                           sw or {}, model_name=model_name)


class TestBundledL2Profile(unittest.TestCase):
    def setUp(self):
        self.profile = copy.deepcopy(PROFILES[L2_PROFILE])

    def test_counts_and_management_vlan(self):
        self.profile["port_assignments"] = [
            {"interfaces": "range GigabitEthernet1/0/1-4",
             "role": "L2 Access (Hardened)", "description": ""},
            {"interfaces": "GigabitEthernet1/1/1",
             "role": "L2 Trunk (Hardened)", "description": ""},
            # Left without a role in Step 2: still a disabled port.
            {"interfaces": "GigabitEthernet1/0/5", "role": "unassigned"},
        ]
        s = _summary(self.profile, L2_MODEL)
        self.assertEqual(s["model_name"], L2_MODEL)
        self.assertEqual(s["stack_size"], 1)
        self.assertEqual(s["assigned_ports"], 5)
        self.assertEqual(s["disabled_ports"], 28 - 5)
        self.assertEqual(s["management_kind"], "vlan")
        self.assertEqual(s["management_value"],
                         str(PROFILES[L2_PROFILE]["mgmt_vlan"]))
        self.assertEqual(s["errors"], [])
        self.assertEqual(s["warnings"], [])
        text = format_summary(s)
        self.assertIn(f"Model: {L2_MODEL} (1 switch)", text)
        self.assertIn("Ports: 5 assigned, 23 disabled", text)
        self.assertIn("Management VLAN: 3", text)
        self.assertIn("No warnings.", text)

    def test_reports_validation_warnings_and_errors(self):
        roles = dict(ROLES)
        roles["Needs Voice"] = {
            "commands": "switchport voice vlan {{ voice_vlan }}"}
        self.profile["port_assignments"] = [
            {"interfaces": "GigabitEthernet1/0/1", "role": "Needs Voice"},
            # Port 30 is past the 24-port model.
            {"interfaces": "GigabitEthernet1/0/30",
             "role": "L2 Access (Hardened)"},
        ]
        base = resolve_base(load_base_settings(),
                            self.profile.get("base_set"))
        s = dry_run_summary(MODELS[L2_MODEL], self.profile, roles, base,
                            {"mgmt_ip": "10.0.0.999"}, model_name=L2_MODEL)
        joined = "\n".join(s["warnings"])
        self.assertIn("voice_vlan", joined)
        self.assertIn("GigabitEthernet1/0/30 is not on the selected model",
                      joined)
        self.assertEqual(len(s["errors"]), 1)
        # A port the model doesn't have can't take a disabled port's place.
        self.assertEqual(s["assigned_ports"], 2)
        self.assertEqual(s["disabled_ports"], 27)
        text = format_summary(s)
        self.assertIn("Errors (1):", text)
        self.assertIn("Warnings (2):", text)
        self.assertNotIn("No warnings.", text)

    def test_no_disabled_ports_without_a_disabled_port_template(self):
        s = dry_run_summary(MODELS[L2_MODEL], self.profile, ROLES, {}, {})
        self.assertEqual(s["disabled_ports"], 0)
        self.assertIn("Model: (none)", format_summary(s))


class TestBundledL3Profile(unittest.TestCase):
    def setUp(self):
        self.profile = copy.deepcopy(PROFILES[L3_PROFILE])

    def test_counts_and_loopback0_address(self):
        sw = {"loopbacks": [{"number": "0", "ip": "10.255.0.1",
                             "mask": "255.255.255.255"}]}
        s = _summary(self.profile, L3_MODEL, sw)
        self.assertEqual(s["stack_size"], 2)
        # The profile ships with two routed uplinks assigned.
        self.assertEqual(s["assigned_ports"], 2)
        # 41 data ports per member; the Gi0/0 management port isn't counted.
        self.assertEqual(s["disabled_ports"], 2 * 41 - 2)
        self.assertEqual(s["management_kind"], "loopback0")
        self.assertEqual(s["management_value"], "10.255.0.1")
        text = format_summary(s)
        self.assertIn(f"Model: {L3_MODEL} (stack of 2)", text)
        self.assertIn("Loopback0 address: 10.255.0.1", text)

    def test_loopback0_not_set_and_legacy_key(self):
        s = _summary(self.profile, L3_MODEL)
        self.assertEqual(s["management_value"], "")
        self.assertIn("Loopback0 address: not set", format_summary(s))
        s = _summary(self.profile, L3_MODEL, {"loopback0_ip": "10.9.9.9"})
        self.assertEqual(s["management_value"], "10.9.9.9")

    def test_management_vlan_when_only_the_mgmt_svi_is_enabled(self):
        self.profile["l3_sections"] = {
            "loopback": {"enabled": False},
            "routed_mgmt": {"enabled": False},
            "mgmt_svi": {"enabled": True,
                         "entries": [{"vlan": "99"}]},
        }
        s = _summary(self.profile, L3_MODEL)
        self.assertEqual((s["management_kind"], s["management_value"]),
                         ("vlan", "99"))
        s = _summary(self.profile, L3_MODEL,
                     {"mgmt_svis": [{"vlan": "120"}]})
        self.assertEqual(s["management_value"], "120")


class TestFormatSummary(unittest.TestCase):
    def test_long_warning_lists_are_cut_short(self):
        s = {"model_name": "M", "stack_size": 1, "assigned_ports": 0,
             "disabled_ports": 0, "management_kind": "vlan",
             "management_value": "1", "errors": [],
             "warnings": [f"w{i}" for i in range(MAX_LISTED + 3)]}
        text = format_summary(s)
        self.assertIn(f"Warnings ({MAX_LISTED + 3}):", text)
        self.assertIn(f"w{MAX_LISTED - 1}", text)
        self.assertNotIn(f"w{MAX_LISTED}", text)
        self.assertIn("+3 more", text)

    def test_empty_inputs_do_not_raise(self):
        s = dry_run_summary(None, None, None, None, None)
        self.assertEqual(s["assigned_ports"], 0)
        self.assertEqual(s["stack_size"], 1)
        format_summary(s)


if __name__ == "__main__":
    unittest.main()
