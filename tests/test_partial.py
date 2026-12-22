"""Tests for single-item export/import (netforge/data/partial.py)."""

import json
import os
import tempfile
import unittest
from unittest import mock

from netforge import VERSION
from netforge.data import partial, storage

MODEL = {"provision": "", "port_groups": [
    {"prefix": "GigabitEthernet1/0/", "start": 1, "end": 24}]}
ROLE = {"commands": "switchport mode access\nno shut"}
PROFILE = {
    "domain_name": "example.test",
    "role_variables": {"user_vlan": "2"},
    "port_assignments": [
        {"interfaces": "Gi1/0/1", "role": "Access", "description": "a"},
        {"interfaces": "Gi1/0/2", "role": "Ghost", "description": "b"},
        {"interfaces": "Gi1/0/3", "role": "Ghost", "description": "c"},
        {"interfaces": "Gi1/0/4", "role": "unassigned", "description": ""},
        {"interfaces": "Gi1/0/5", "role": "Phantom"},
    ],
}
SAMPLES = {"model": ("M1", MODEL), "role": ("Access", ROLE),
           "profile": ("P1", PROFILE)}


class PartialTestCase(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_data_dir = storage.DATA_DIR
        # data/ and the export folder are separate, both temporary.
        storage.DATA_DIR = os.path.join(self._tmpdir.name, "data")
        self.out = os.path.join(self._tmpdir.name, "out")
        os.makedirs(self.out)
        storage.save_json("models.json", {"M1": MODEL})
        storage.save_json("roles.json", {"Access": ROLE})
        storage.save_json("profiles.json", {"P1": PROFILE})

    def tearDown(self):
        storage.DATA_DIR = self._orig_data_dir
        self._tmpdir.cleanup()

    def path(self, name="item.json"):
        return os.path.join(self.out, name)

    def write(self, payload, name="item.json"):
        p = self.path(name)
        with open(p, "w", encoding="utf-8") as f:
            if isinstance(payload, str):
                f.write(payload)
            else:
                json.dump(payload, f)
        return p

    def payload(self, kind="role", name="New", data=None, **extra):
        d = {"format": partial.FORMAT,
             "format_version": partial.FORMAT_VERSION,
             "kind": kind, "name": name, "netforge_version": "1.0.0",
             "data": SAMPLES[kind][1] if data is None else data}
        d.update(extra)
        return d

    def items(self, kind):
        return storage.load_json(partial.KIND_FILES[kind])


class ExportTests(PartialTestCase):
    def test_export_records_kind_name_and_version(self):
        for kind, (name, data) in SAMPLES.items():
            with self.subTest(kind=kind):
                p = self.path(f"{kind}.json")
                partial.export_item(kind, name, p)
                with open(p, encoding="utf-8") as f:
                    got = json.load(f)
                self.assertEqual(got["kind"], kind)
                self.assertEqual(got["name"], name)
                self.assertEqual(got["netforge_version"], VERSION)
                self.assertEqual(got["data"], data)
                self.assertEqual(got["format"], partial.FORMAT)

    def test_export_unknown_name_or_kind(self):
        with self.assertRaisesRegex(partial.PartialError, "no role named"):
            partial.export_item("role", "Nope", self.path())
        with self.assertRaisesRegex(partial.PartialError, "Unknown kind"):
            partial.export_item("widget", "M1", self.path())
        self.assertFalse(os.path.exists(self.path()))

    def test_export_leaves_no_temporary_file(self):
        partial.export_item("role", "Access", self.path())
        self.assertEqual(os.listdir(self.out), ["item.json"])

    def test_export_unwritable_path_is_readable_error(self):
        bad = os.path.join(self.out, "missing-folder", "x.json")
        with self.assertRaisesRegex(partial.PartialError, "Could not write"):
            partial.export_item("role", "Access", bad)


class RoundTripTests(PartialTestCase):
    def test_round_trip_each_kind(self):
        for kind, (name, data) in SAMPLES.items():
            with self.subTest(kind=kind):
                p = self.path(f"{kind}.json")
                partial.export_item(kind, name, p)
                # Remove it from the live settings, then bring it back.
                storage.save_json(partial.KIND_FILES[kind], {"Other": data})
                res = partial.import_item(p, expected_kind=kind)
                self.assertTrue(res.imported)
                self.assertFalse(res.clash)
                self.assertFalse(res.overwritten)
                self.assertEqual((res.kind, res.name), (kind, name))
                self.assertEqual(res.netforge_version, VERSION)
                self.assertEqual(self.items(kind),
                                 {"Other": data, name: data})

    def test_import_when_settings_file_does_not_exist_yet(self):
        os.remove(os.path.join(storage.DATA_DIR, "roles.json"))
        res = partial.import_item(self.write(self.payload()))
        self.assertTrue(res.imported)
        self.assertEqual(self.items("role"), {"New": ROLE})

    def test_import_leaves_no_temporary_file(self):
        partial.import_item(self.write(self.payload()))
        self.assertEqual(sorted(os.listdir(storage.DATA_DIR)),
                         ["models.json", "profiles.json", "roles.json"])

    def test_leftover_temporary_file_from_a_stopped_run_is_harmless(self):
        tmp = os.path.join(storage.DATA_DIR, "roles.json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write('{"half": ')
        res = partial.import_item(self.write(self.payload()))
        self.assertTrue(res.imported)
        self.assertEqual(self.items("role"), {"Access": ROLE, "New": ROLE})
        self.assertFalse(os.path.exists(tmp))

    def test_failed_save_keeps_existing_settings(self):
        p = self.write(self.payload())
        with mock.patch.object(partial.os, "replace",
                               side_effect=OSError("disk full")), \
                self.assertRaisesRegex(partial.PartialError, "disk full"):
            partial.import_item(p)
        self.assertEqual(self.items("role"), {"Access": ROLE})
        self.assertNotIn("roles.json.tmp", os.listdir(storage.DATA_DIR))

    def test_old_export_without_optional_keys_imports(self):
        # Older versions wrote profiles with far fewer keys, and exports
        # may lack the version stamp.
        payload = self.payload("profile", "Old", data={"domain_name": "x"})
        del payload["netforge_version"]
        res = partial.import_item(self.write(payload))
        self.assertTrue(res.imported)
        self.assertEqual(res.netforge_version, "")
        self.assertEqual(res.warnings, [])
        self.assertEqual(self.items("profile")["Old"], {"domain_name": "x"})

    def test_unknown_keys_are_kept(self):
        data = dict(ROLE, requires_ip=True, future_key=[1])
        partial.import_item(self.write(self.payload(data=data)))
        self.assertEqual(self.items("role")["New"], data)


class ClashTests(PartialTestCase):
    def setUp(self):
        super().setUp()
        self.new_role = {"commands": "shutdown"}
        self.p = self.write(self.payload(name="Access", data=self.new_role))

    def test_clash_is_reported_and_nothing_changes(self):
        res = partial.import_item(self.p)
        self.assertTrue(res.clash)
        self.assertFalse(res.imported)
        self.assertEqual(res.name, "Access")
        self.assertEqual(self.items("role"), {"Access": ROLE})

    def test_overwrite(self):
        res = partial.import_item(self.p, on_clash="overwrite")
        self.assertTrue(res.imported)
        self.assertTrue(res.overwritten)
        self.assertFalse(res.clash)
        self.assertEqual(self.items("role"), {"Access": self.new_role})

    def test_rename(self):
        new = partial.suggest_name("role", "Access")
        self.assertEqual(new, "Access (2)")
        res = partial.import_item(self.p, on_clash="rename", new_name=new)
        self.assertTrue(res.imported)
        self.assertEqual(res.name, "Access (2)")
        self.assertEqual(self.items("role"),
                         {"Access": ROLE, "Access (2)": self.new_role})
        self.assertEqual(partial.suggest_name("role", "Access"), "Access (3)")
        self.assertEqual(partial.suggest_name("role", "Free"), "Free")

    def test_rename_to_a_taken_name_reports_the_clash_again(self):
        storage.save_json("roles.json", {"Access": ROLE, "Trunk": ROLE})
        res = partial.import_item(self.p, on_clash="rename",
                                  new_name="Trunk")
        self.assertTrue(res.clash)
        self.assertFalse(res.imported)
        self.assertEqual(res.name, "Trunk")
        self.assertEqual(self.items("role"), {"Access": ROLE, "Trunk": ROLE})

    def test_rename_needs_a_name(self):
        for blank in (None, "", "   "):
            with self.assertRaisesRegex(partial.PartialError, "new name"):
                partial.import_item(self.p, on_clash="rename",
                                    new_name=blank)

    def test_bad_on_clash_value(self):
        with self.assertRaises(ValueError):
            partial.import_item(self.p, on_clash="cancel")


class RejectTests(PartialTestCase):
    def assertRejected(self, path, regex, **kw):
        before = {k: self.items(k) for k in partial.KIND_FILES}
        with self.assertRaisesRegex(partial.PartialError, regex):
            partial.import_item(path, **kw)
        self.assertEqual({k: self.items(k) for k in partial.KIND_FILES},
                         before)

    def test_wrong_kind(self):
        p = self.path()
        partial.export_item("model", "M1", p)
        self.assertRejected(p, "holds a model, not a role",
                            expected_kind="role")

    def test_unknown_kind_in_file(self):
        self.assertRejected(self.write(self.payload(kind="role") |
                                       {"kind": "base_set"}),
                            "unknown kind")

    def test_damaged_json(self):
        partial.export_item("role", "Access", self.path())
        with open(self.path(), encoding="utf-8") as f:
            text = f.read()
        self.assertRejected(self.write(text[:len(text) // 2]),
                            "damaged or is not a NetForge export")
        self.assertRejected(self.write(""), "damaged")

    def test_not_text(self):
        p = self.path()
        with open(p, "wb") as f:
            f.write(b"\xff\xfe\x00\x01PK")
        self.assertRejected(p, "damaged")

    def test_missing_file(self):
        self.assertRejected(self.path("nope.json"), "Could not read")

    def test_not_a_netforge_export(self):
        for body in ([1, 2], {"Access": ROLE}, json.dumps("text"), None):
            with self.subTest(body=body):
                self.assertRejected(self.write(body),
                                    "not a NetForge model, role or profile")

    def test_bad_envelope(self):
        cases = [
            (self.payload(name=""), "does not name its role"),
            (self.payload(name=7), "does not name its role"),
            (self.payload() | {"data": []}, "does not contain"),
            (self.payload(format_version="1"), "format version"),
            (self.payload(format_version=partial.FORMAT_VERSION + 1,
                          netforge_version="9.0.0"),
             r"newer NetForge \(9\.0\.0\)"),
        ]
        for payload, regex in cases:
            with self.subTest(regex=regex):
                self.assertRejected(self.write(payload), regex)

    def test_wrong_shape_for_each_kind(self):
        cases = [
            ("model", {"provision": ""}, "port groups"),
            ("model", {"port_groups": [{"prefix": "Gi", "start": "1",
                                        "end": 2}]}, "prefix, start or end"),
            ("role", {"commands": ["a"]}, "commands"),
            ("role", {}, "commands"),
            ("profile", {"port_assignments": "x"}, "port assignments"),
            ("profile", {"port_assignments": [{"role": 3}]}, "role"),
            ("profile", {"role_variables": []}, "role variables"),
        ]
        for kind, data, regex in cases:
            with self.subTest(kind=kind, data=data):
                self.assertRejected(
                    self.write(self.payload(kind, data=data)),
                    f"not usable: .*{regex}")

    def test_damaged_live_settings_are_not_replaced(self):
        target = os.path.join(storage.DATA_DIR, "roles.json")
        for text, regex in (("{oops", "could not be read"),
                            ("[]", "not in the expected format")):
            with self.subTest(text=text):
                with open(target, "w", encoding="utf-8") as f:
                    f.write(text)
                with self.assertRaisesRegex(partial.PartialError, regex):
                    partial.import_item(self.write(self.payload()))
                with open(target, encoding="utf-8") as f:
                    self.assertEqual(f.read(), text)


class MissingRoleTests(PartialTestCase):
    def test_profile_with_missing_roles_imports_with_warnings(self):
        res = partial.import_item(
            self.write(self.payload("profile", "P2")))
        self.assertTrue(res.imported)
        self.assertEqual(res.warnings, ["Ghost", "Phantom"])
        self.assertEqual(self.items("profile")["P2"], PROFILE)

    def test_no_warnings_when_roles_exist(self):
        storage.save_json("roles.json",
                          {"Access": ROLE, "Ghost": ROLE, "Phantom": ROLE})
        res = partial.import_item(
            self.write(self.payload("profile", "P2")))
        self.assertEqual(res.warnings, [])

    def test_clash_report_carries_the_warnings_too(self):
        res = partial.import_item(
            self.write(self.payload("profile", "P1")))
        self.assertTrue(res.clash)
        self.assertEqual(res.warnings, ["Ghost", "Phantom"])


if __name__ == "__main__":
    unittest.main()
