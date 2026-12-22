"""Tests for the batch CSV parser and the batch file writer."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from netforge import batch
from netforge.batch import generate_batch, parse_batch_csv, parse_batch_text

MODELS = {
    "C9300-48P": {"provision": "c9300-48p", "stack_members": 1,
                  "port_groups": [{"prefix": "GigabitEthernet1/0/",
                                   "start": 1, "end": 48}]},
}
PROFILES = {
    "Site A": {"port_assignments": []},
    "Site B": {"port_assignments": []},
}

HEADER = ("Hostname,Model,Profile,Stack Size,Management IP,Mask,Gateway,"
          "Enable Secret,Admin Password\n")
GOOD = (HEADER
        + "sw-01,C9300-48P,Site A,2,10.0.0.11,255.255.255.0,10.0.0.1,"
          "s3cret,pw1\n"
        + "sw-02,C9300-48P,Site B,,10.0.0.12,255.255.255.0,10.0.0.1,"
          "s3cret,pw2\n")


def parse(text):
    return parse_batch_text(text, MODELS, PROFILES)


def one_row(row, header=HEADER):
    results = parse(header + row + "\n")
    assert len(results) == 1, results
    return results[0]


class TestGoodFile(unittest.TestCase):
    def test_good_file(self):
        results = parse(GOOD)
        self.assertEqual(len(results), 2)
        a, b = results
        self.assertEqual(a["problems"], [])
        self.assertEqual(b["problems"], [])
        self.assertEqual((a["row"], b["row"]), (2, 3))
        self.assertEqual((a["model"], a["profile"]), ("C9300-48P", "Site A"))
        self.assertEqual(b["profile"], "Site B")
        self.assertEqual(a["stack_size"], 2)
        self.assertIsNone(b["stack_size"])
        sw = a["sw"]
        self.assertEqual(sw["hostname"], "sw-01")
        self.assertEqual(sw["mgmt_ip"], "10.0.0.11")
        self.assertEqual(sw["mgmt_mask"], "255.255.255.0")
        self.assertEqual(sw["default_gateway"], "10.0.0.1")
        self.assertEqual(sw["enable_secret"], "s3cret")
        self.assertEqual(sw["admin_password"], "pw1")
        self.assertEqual(sw["local_username"], "admin")
        self.assertEqual(
            sw["users"],
            [{"name": "admin", "password": "pw1", "privilege": 15}])

    def test_sw_has_the_generate_tab_keys(self):
        sw = parse(GOOD)[0]["sw"]
        for key in ("hostname", "users", "local_username", "enable_secret",
                    "admin_password", "domain_name", "mgmt_ip", "mgmt_mask",
                    "default_gateway", "oob_ip", "oob_mask", "work_order",
                    "vlan_definitions", "router_id", "routed_iface_ips",
                    "svi_ips", "static_routes", "bgp_instances",
                    "loopbacks", "routed_mgmt_interfaces", "mgmt_svis"):
            self.assertIn(key, sw)

    def test_good_row_renders(self):
        from netforge.render import render_config_sections
        r = parse(GOOD)[1]
        sections = render_config_sections(
            MODELS[r["model"]], PROFILES[r["profile"]], {}, {}, r["sw"])
        self.assertIn("sw-02", "\n".join(s for s in sections.values() if s))

    def test_other_columns_and_header_spellings(self):
        r = one_row(
            "sw-01,c9300-48p,site a,ops,pw9,corp.example,10.9.0.2,"
            "255.255.255.0,WO-7,10 Users; 20 Voice,1.1.1.1",
            header="HOST NAME,model,profile,username,Password,Domain-Name,"
                   "oob_ip,OOB Mask,Work Order,VLAN Definitions,router id\n")
        self.assertEqual(r["problems"], [])
        self.assertEqual((r["model"], r["profile"]), ("C9300-48P", "Site A"))
        sw = r["sw"]
        self.assertEqual(sw["local_username"], "ops")
        self.assertEqual(
            sw["users"],
            [{"name": "ops", "password": "pw9", "privilege": 15}])
        self.assertEqual(sw["domain_name"], "corp.example")
        self.assertEqual(sw["oob_ip"], "10.9.0.2")
        self.assertEqual(sw["oob_mask"], "255.255.255.0")
        self.assertEqual(sw["work_order"], "WO-7")
        self.assertEqual(sw["vlan_definitions"], "10 Users\n20 Voice")
        self.assertEqual(sw["router_id"], "1.1.1.1")

    def test_blank_lines_are_skipped_and_rows_keep_their_line_number(self):
        results = parse(HEADER + "\n" + "sw-01,C9300-48P,Site A\n" + ",,\n"
                        + "sw-02,C9300-48P,Site A\n")
        self.assertEqual([r["row"] for r in results], [3, 5])
        self.assertEqual([r["problems"] for r in results], [[], []])

    def test_semicolon_delimiter_and_quotes(self):
        results = parse('Hostname;Model;Profile\n"sw-01";C9300-48P;"Site A"\n')
        self.assertEqual(results[0]["problems"], [])
        self.assertEqual(results[0]["sw"]["hostname"], "sw-01")

    def test_comma_inside_a_quoted_header_does_not_pick_the_delimiter(self):
        for d in (";", "\t"):
            with self.subTest(delimiter=d):
                r = parse(d.join(["Hostname", "Model", "Profile",
                                  '"Notes, misc"']) + "\n"
                          + d.join(["sw-01", "C9300-48P", "Site A", "x"])
                          + "\n")[0]
                # Only the odd column is unknown; the rest are read.
                self.assertEqual(r["problems"],
                                 ["Unknown column 'Notes, misc'"])
                self.assertEqual(r["hostname"], "sw-01")

    def test_unquoted_comma_in_a_semicolon_header(self):
        r = parse("Hostname;Model;Profile;Notes, misc\n"
                  "sw-01;C9300-48P;Site A;x\n")[0]
        self.assertEqual(r["problems"], ["Unknown column 'Notes, misc'"])

    def test_comma_in_a_semicolon_file_value(self):
        r = parse("Hostname;Model;Profile;Work Order\n"
                  "sw-01;C9300-48P;Site A;WO-7, urgent\n")[0]
        self.assertEqual(r["problems"], [])
        self.assertEqual(r["sw"]["work_order"], "WO-7, urgent")

    def test_semicolons_inside_a_quoted_header_of_a_comma_file(self):
        r = parse('Hostname,Model,Profile,"a;b;c;d;e"\n'
                  "sw-01,C9300-48P,Site A,x\n")[0]
        self.assertEqual(r["problems"], ["Unknown column 'a;b;c;d;e'"])

    def test_delimiter_choice(self):
        self.assertEqual(batch._delimiter("Hostname"), ",")
        self.assertEqual(batch._delimiter("a,b;c"), ",")
        self.assertEqual(batch._delimiter("a\tb\tc"), "\t")
        self.assertEqual(batch._delimiter('a;"b,c,d";e'), ";")


class TestProblems(unittest.TestCase):
    def assertProblem(self, result, fragment):
        self.assertIsNone(result["sw"])
        self.assertTrue(
            any(fragment in p for p in result["problems"]),
            f"{fragment!r} not in {result['problems']}")

    def test_unknown_model(self):
        r = one_row("sw-01,C9999,Site A")
        self.assertProblem(r, "Unknown model 'C9999'")
        self.assertIsNone(r["model"])
        self.assertEqual(r["row"], 2)
        self.assertEqual(len(r["problems"]), 1)

    def test_unknown_profile(self):
        r = one_row("sw-01,C9300-48P,Nowhere")
        self.assertProblem(r, "Unknown profile 'Nowhere'")
        self.assertIsNone(r["profile"])

    def test_missing_model_and_profile(self):
        r = one_row("sw-01,,")
        self.assertProblem(r, "Model is missing")
        self.assertProblem(r, "Profile is missing")

    def test_bad_management_ip(self):
        r = one_row("sw-01,C9300-48P,Site A,,10.0.0.300")
        self.assertProblem(r, "Management IP: '10.0.0.300'")

    def test_bad_mask(self):
        r = one_row("sw-01,C9300-48P,Site A,,10.0.0.1,255.0.255.0")
        self.assertProblem(r, "Management mask: '255.0.255.0'")

    def test_bad_gateway(self):
        r = one_row("sw-01,C9300-48P,Site A,,10.0.0.1,255.255.255.0,gw")
        self.assertProblem(r, "Default gateway: 'gw'")

    def test_missing_hostname(self):
        r = one_row(",C9300-48P,Site A,,10.0.0.1")
        self.assertProblem(r, "Hostname is missing")

    def test_missing_hostname_column(self):
        r = one_row("C9300-48P,Site A", header="Model,Profile\n")
        self.assertProblem(r, "Hostname is missing")

    def test_duplicate_hostname(self):
        results = parse(HEADER + "sw-01,C9300-48P,Site A\n"
                        + "sw-02,C9300-48P,Site A\n"
                        + "SW-01,C9300-48P,Site B\n")
        self.assertProblem(results[0], "Duplicate hostname 'sw-01' "
                                       "(also on row 4)")
        self.assertProblem(results[2], "Duplicate hostname 'SW-01' "
                                       "(also on row 2)")
        self.assertEqual(results[1]["problems"], [])
        self.assertIsNotNone(results[1]["sw"])

    def test_bad_stack_size(self):
        for bad in ("0", "two", "-1", "99"):
            r = one_row(f"sw-01,C9300-48P,Site A,{bad}")
            self.assertProblem(r, f"Stack size: '{bad}'")

    def test_unknown_column_is_reported_not_dropped(self):
        r = one_row("sw-01,C9300-48P,Site A,10.0.0.1",
                    header="Hostname,Model,Profile,Gatway\n")
        self.assertProblem(r, "Unknown column 'Gatway'")

    def test_same_field_twice(self):
        r = one_row("sw-01,C9300-48P,Site A,10.0.0.1,10.0.0.2",
                    header="Hostname,Model,Profile,Gateway,Default Gateway\n")
        self.assertProblem(r, "are the same field")

    def test_too_many_values(self):
        r = one_row("sw-01,C9300-48P,Site A,extra",
                    header="Hostname,Model,Profile\n")
        self.assertProblem(r, "more values than the header")

    def test_username_without_password(self):
        header = "Hostname,Model,Profile,Username,Password\n"
        # A blank password cell, and no password column at all.
        for r in (one_row("sw-01,C9300-48P,Site A,ops,", header=header),
                  one_row("sw-01,C9300-48P,Site A,ops",
                          header="Hostname,Model,Profile,Username\n")):
            self.assertEqual(r["problems"],
                             ["Password is missing for user 'ops'"])
            self.assertIsNone(r["sw"])
        # A password alone still gives the default user; neither is fine.
        r = one_row("sw-01,C9300-48P,Site A,,pw", header=header)
        self.assertEqual(r["problems"], [])
        self.assertEqual(r["sw"]["users"][0]["name"], "admin")
        r = one_row("sw-01,C9300-48P,Site A,,", header=header)
        self.assertEqual(r["problems"], [])

    def test_row_without_a_password_writes_no_file(self):
        rows = parse("Hostname,Model,Profile,Username\n"
                     "sw-01,C9300-48P,Site A,ops\n")
        with tempfile.TemporaryDirectory() as folder:
            out = generate_batch(rows, folder, MODELS, PROFILES, {}, {})
            self.assertEqual(out[0]["status"], "failed")
            self.assertEqual(out[0]["problems"],
                             ["Password is missing for user 'ops'"])
            self.assertEqual(os.listdir(folder), [])

    def test_several_problems_in_one_row(self):
        r = one_row(",C9999,Nowhere,,bad")
        self.assertEqual(len(r["problems"]), 4)


class TestFiles(unittest.TestCase):
    def _file(self, data):
        fd, path = tempfile.mkstemp(suffix=".csv")
        self.addCleanup(os.remove, path)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return path

    def test_good_file_from_disk(self):
        path = self._file(GOOD.replace("\n", "\r\n").encode("utf-8"))
        results = parse_batch_csv(path, MODELS, PROFILES)
        self.assertEqual([r["problems"] for r in results], [[], []])
        self.assertEqual(results[1]["sw"]["admin_password"], "pw2")

    def test_utf8_bom(self):
        path = self._file(b"\xef\xbb\xbf" + GOOD.encode("utf-8"))
        results = parse_batch_csv(path, MODELS, PROFILES)
        self.assertEqual(len(results), 2)
        self.assertEqual([r["problems"] for r in results], [[], []])
        self.assertEqual(results[0]["sw"]["hostname"], "sw-01")

    def test_bom_in_text(self):
        self.assertEqual(parse("\ufeff" + GOOD)[0]["problems"], [])

    def test_empty_file(self):
        self.assertEqual(
            parse_batch_csv(self._file(b""), MODELS, PROFILES), [])

    def test_bom_only_and_blank_files(self):
        for data in (b"\xef\xbb\xbf", b"\r\n\r\n", b"  \n,,\n"):
            self.assertEqual(
                parse_batch_csv(self._file(data), MODELS, PROFILES), [])

    def test_header_only(self):
        self.assertEqual(
            parse_batch_csv(self._file(HEADER.encode()), MODELS, PROFILES),
            [])

    def test_non_utf8_file_still_reads(self):
        path = self._file(
            "Hostname,Model,Profile,Work Order\n"
            "sw-01,C9300-48P,Site A,caf\xe9\n".encode("cp1252"))
        r = parse_batch_csv(path, MODELS, PROFILES)[0]
        self.assertEqual(r["problems"], [])
        self.assertEqual(r["sw"]["work_order"], "café")

    def test_no_models_or_profiles_loaded(self):
        r = parse_batch_text(GOOD, {}, None)[0]
        self.assertIn("Unknown model 'C9300-48P'", r["problems"])
        self.assertIn("Unknown profile 'Site A'", r["problems"])


# ── Writing the files, with the profiles the app ships ──────────────────

DATA = Path(__file__).resolve().parent.parent / "data"


def _bundled(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


B_MODEL = "C9300-24S-A"
B_PROFILE = "Cisco L3 Baseline (example)"   # has default port assignments
B_PROFILE_2 = "Layer 2"
B_HEADER = "Hostname,Model,Profile,Stack Size,Management IP,Mask,Gateway\n"


def _row(host, profile=B_PROFILE, model=B_MODEL, ip="10.0.0.11"):
    return f"{host},{model},{profile},,{ip},255.255.255.0,10.0.0.1\n"


class TestGenerateBatch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.models = _bundled("models.json")
        cls.profiles = _bundled("profiles.json")
        cls.roles = _bundled("roles.json")
        cls.base = _bundled("base_settings.json")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = os.path.join(tmp.name, "out")   # not created yet

    def run_batch(self, text, **kw):
        rows = parse_batch_text(text, self.models, self.profiles)
        kw.setdefault("template", "{{ hostname }}")
        return generate_batch(rows, self.folder, self.models, self.profiles,
                              self.roles, self.base, **kw)

    def files(self):
        return sorted(os.listdir(self.folder))

    def read(self, name):
        with open(os.path.join(self.folder, name), encoding="utf-8") as f:
            return f.read()

    def test_success_writes_one_file_per_switch(self):
        out = self.run_batch(B_HEADER + _row("sw-01")
                             + _row("sw-02", B_PROFILE_2, ip="10.0.0.12"))
        self.assertEqual([o["status"] for o in out], ["written", "written"],
                         out)
        self.assertEqual([o["row"] for o in out], [2, 3])
        self.assertEqual([o["problems"] for o in out], [[], []])
        self.assertEqual(self.files(), ["sw-01.txt", "sw-02.txt"])
        self.assertEqual(out[0]["path"],
                         os.path.join(self.folder, "sw-01.txt"))
        cfg = self.read("sw-01.txt")
        self.assertIn("hostname sw-01", cfg)
        self.assertNotIn("sw-02", cfg)
        self.assertIn("hostname sw-02", self.read("sw-02.txt"))

    def test_matches_render_config_with_default_port_assignments(self):
        from netforge.data.base_settings import resolve_base
        from netforge.render import render_config
        rows = parse_batch_text(B_HEADER + _row("sw-01"), self.models,
                                self.profiles)
        self.run_batch(B_HEADER + _row("sw-01"))
        profile = self.profiles[B_PROFILE]
        self.assertTrue(profile["port_assignments"])
        expected = render_config(
            self.models[B_MODEL], profile, self.roles,
            resolve_base(self.base, profile.get("base_set")), rows[0]["sw"])
        cfg = self.read("sw-01.txt")
        self.assertEqual(cfg, expected)
        # The profile's default assignments made it into the config.
        for pa in profile["port_assignments"]:
            self.assertIn(pa["description"], cfg)

    def test_blank_and_unassigned_default_assignments_are_left_out(self):
        profiles = {"P": {"port_assignments": [
            {"interfaces": "GigabitEthernet1/0/1", "role": "unassigned"},
            {"interfaces": "GigabitEthernet1/0/2", "role": ""},
            {"interfaces": " ", "role": "X"},
            {"interfaces": " GigabitEthernet1/0/3 ", "role": "X",
             "description": " up "}]}}
        self.assertEqual(
            batch._default_port_assignments(profiles["P"]),
            [{"interfaces": "GigabitEthernet1/0/3", "role": "X",
              "description": "up"}])
        self.assertEqual(batch._default_port_assignments({}), [])

    def test_stack_size_from_the_row_is_used(self):
        text = (B_HEADER + f"sw-01,{B_MODEL},{B_PROFILE_2},3,10.0.0.11,"
                "255.255.255.0,10.0.0.1\n")
        seen = {}
        real = batch.render_config

        def spy(model, *a):
            seen["stack"] = model.get("stack_members")
            return real(model, *a)

        with mock.patch.object(batch, "render_config", spy):
            out = self.run_batch(text)
        self.assertEqual(out[0]["status"], "written", out)
        self.assertEqual(seen["stack"], 3)
        self.assertNotEqual(self.models[B_MODEL].get("stack_members"), 3)

    def test_bad_row_among_good_ones(self):
        out = self.run_batch(B_HEADER + _row("sw-01")
                             + _row("sw-02", model="C9999")
                             + _row("sw-03", ip="10.0.0.13"))
        self.assertEqual([o["status"] for o in out],
                         ["written", "failed", "written"], out)
        self.assertEqual(out[1]["row"], 3)
        self.assertIn("Unknown model 'C9999'", out[1]["problems"])
        self.assertIsNone(out[1]["path"])
        self.assertEqual(self.files(), ["sw-01.txt", "sw-03.txt"])

    def test_row_that_fails_to_render_does_not_stop_the_rest(self):
        real = batch.render_config

        def flaky(model, profile, roles, base, sw):
            if sw["hostname"] == "sw-02":
                raise RuntimeError("boom")
            return real(model, profile, roles, base, sw)

        with mock.patch.object(batch, "render_config", flaky):
            out = self.run_batch(B_HEADER + _row("sw-01") + _row("sw-02")
                                 + _row("sw-03"))
        self.assertEqual([o["status"] for o in out],
                         ["written", "failed", "written"], out)
        self.assertIn("boom", out[1]["problems"][0])
        self.assertEqual(self.files(), ["sw-01.txt", "sw-03.txt"])

    def test_row_that_cannot_be_written_does_not_stop_the_rest(self):
        real = batch._write_new

        def flaky(path, text):
            if path.endswith("sw-01.txt"):
                raise PermissionError("denied")
            return real(path, text)

        with mock.patch.object(batch, "_write_new", flaky):
            out = self.run_batch(B_HEADER + _row("sw-01") + _row("sw-02"))
        self.assertEqual([o["status"] for o in out], ["failed", "written"])
        self.assertIn("denied", out[0]["problems"][0])
        self.assertEqual(self.files(), ["sw-02.txt"])

    def _leftover(self, name, age):
        os.makedirs(self.folder, exist_ok=True)
        path = os.path.join(self.folder, name)
        with open(path, "w") as f:
            f.write("half a conf")
        then = time.time() - age
        os.utime(path, (then, then))
        return path

    def test_killed_write_leaves_a_tmp_file_the_next_run_removes(self):
        # A run killed mid-write never reaches its own clean-up.
        def killed(src, dst):
            raise KeyboardInterrupt

        with mock.patch.object(batch.os, "link", killed), \
                mock.patch.object(batch.os, "remove",
                                  side_effect=OSError("killed")), \
                self.assertRaises(KeyboardInterrupt):
            self.run_batch(B_HEADER + _row("sw-01"))
        left = self.files()
        self.assertEqual(left, [f".sw-01.txt.{os.getpid()}.tmp"])
        old = time.time() - 3600
        os.utime(os.path.join(self.folder, left[0]), (old, old))

        out = self.run_batch(B_HEADER + _row("sw-01"))
        self.assertEqual([o["status"] for o in out], ["written"], out)
        self.assertEqual(self.files(), ["sw-01.txt"])
        self.assertIn("hostname sw-01", self.read("sw-01.txt"))

    def test_stale_tmp_files_of_other_runs_are_removed(self):
        self._leftover(".sw-09.txt.4242.tmp", 3600)
        self._leftover(".other name.cfg.7.tmp", 601)
        out = self.run_batch(B_HEADER + _row("sw-01"))
        self.assertEqual([o["status"] for o in out], ["written"], out)
        self.assertEqual(self.files(), ["sw-01.txt"])

    def test_stale_tmp_files_go_even_when_no_row_is_written(self):
        self._leftover(".sw-09.txt.4242.tmp", 3600)
        out = self.run_batch(B_HEADER + _row("sw-02", model="C9999"))
        self.assertEqual([o["status"] for o in out], ["failed"])
        self.assertEqual(self.files(), [])

    def test_recent_tmp_file_of_a_run_in_progress_is_kept(self):
        self._leftover(".sw-09.txt.4242.tmp", 5)
        self.run_batch(B_HEADER + _row("sw-01"))
        self.assertEqual(self.files(), [".sw-09.txt.4242.tmp", "sw-01.txt"])

    def test_only_our_own_tmp_names_are_removed(self):
        keep = ["notes.tmp", ".hidden", "sw-09.txt.4242.tmp",
                ".sw-09.txt.abc.tmp", ".sw-09.txt.4242.tmp.bak", "old.txt"]
        for name in keep:
            self._leftover(name, 3600)
        os.makedirs(os.path.join(self.folder, ".dir.1.tmp"))
        self.run_batch(B_HEADER + _row("sw-01"))
        self.assertEqual(self.files(),
                         sorted(keep + [".dir.1.tmp", "sw-01.txt"]))

    def test_tmp_file_that_cannot_be_removed_does_not_stop_the_run(self):
        path = self._leftover(".sw-09.txt.4242.tmp", 3600)
        real = os.remove

        def stuck(p):
            if p == path:
                raise PermissionError("in use")
            return real(p)

        with mock.patch.object(batch.os, "remove", stuck):
            out = self.run_batch(B_HEADER + _row("sw-01"))
        self.assertEqual([o["status"] for o in out], ["written"], out)
        self.assertEqual(batch._remove_stale_tmp(
            os.path.join(self.folder, "missing")), [])

    def test_existing_file_is_skipped_not_overwritten(self):
        os.makedirs(self.folder)
        with open(os.path.join(self.folder, "sw-01.txt"), "w") as f:
            f.write("mine")
        out = self.run_batch(B_HEADER + _row("sw-01")
                             + _row("sw-02", ip="10.0.0.12"))
        self.assertEqual([o["status"] for o in out], ["skipped", "written"],
                         out)
        self.assertIn("already exists", out[0]["problems"][0])
        self.assertEqual(out[0]["path"],
                         os.path.join(self.folder, "sw-01.txt"))
        self.assertEqual(self.read("sw-01.txt"), "mine")
        self.assertEqual(self.files(), ["sw-01.txt", "sw-02.txt"])

    def test_two_rows_with_the_same_file_name(self):
        out = self.run_batch(B_HEADER + _row("sw-01")
                             + _row("sw-02", B_PROFILE_2, ip="10.0.0.12"),
                             template="{{ model }}")
        self.assertEqual([o["status"] for o in out], ["written", "skipped"],
                         out)
        self.assertEqual(self.files(), [B_MODEL + ".txt"])
        self.assertIn("hostname sw-01", self.read(B_MODEL + ".txt"))

    def test_running_again_skips_everything_and_changes_nothing(self):
        text = B_HEADER + _row("sw-01") + _row("sw-02", ip="10.0.0.12")
        self.run_batch(text)
        os.remove(os.path.join(self.folder, "sw-02.txt"))   # as if cut short
        before = self.read("sw-01.txt")
        out = self.run_batch(text)
        self.assertEqual([o["status"] for o in out], ["skipped", "written"])
        self.assertEqual(self.read("sw-01.txt"), before)
        self.assertEqual(self.files(), ["sw-01.txt", "sw-02.txt"])

    def test_no_temporary_files_left_behind(self):
        self.run_batch(B_HEADER + _row("sw-01") + _row("sw-01"))
        self.run_batch(B_HEADER + _row("sw-01"))
        self.assertEqual(self.files(), ["sw-01.txt"])

    def test_without_hard_links_still_never_overwrites(self):
        with mock.patch.object(batch.os, "link",
                               side_effect=OSError("unsupported")):
            first = self.run_batch(B_HEADER + _row("sw-01"))
            second = self.run_batch(B_HEADER + _row("sw-01"))
        self.assertEqual(first[0]["status"], "written")
        self.assertEqual(second[0]["status"], "skipped")
        self.assertEqual(self.files(), ["sw-01.txt"])

    def test_default_name_comes_from_the_base_settings_template(self):
        from netforge.data.base_settings import resolve_base
        from netforge.ui.filename_template import apply_filename_template
        out = self.run_batch(B_HEADER + _row("sw-01"), template=None)
        self.assertEqual(out[0]["status"], "written", out)
        profile = self.profiles[B_PROFILE]
        tpl = resolve_base(self.base, profile.get("base_set"))[
            "filename_template"]
        expected = apply_filename_template(
            tpl, hostname="sw-01", model=B_MODEL, profile=B_PROFILE,
            work_order="") + ".txt"
        self.assertEqual(self.files(), [expected])

    def test_unsafe_characters_cannot_leave_the_folder(self):
        out = self.run_batch(B_HEADER + _row("sw-01"),
                             template="../../{{ hostname }}")
        self.assertEqual(out[0]["status"], "written", out)
        self.assertEqual(os.path.dirname(out[0]["path"]), self.folder)
        self.assertEqual(self.files(), ["....sw-01.txt"])

    def test_device_names_become_ordinary_files(self):
        for host, ext, expected in (("CON", ".txt", "_CON.txt"),
                                    ("nul", "", "_nul"),
                                    ("COM1", ".cfg", "_COM1.cfg")):
            with self.subTest(host=host, ext=ext):
                out = self.run_batch(B_HEADER + _row(host), extension=ext)
                self.assertEqual(out[0]["status"], "written", out)
                self.assertEqual(os.path.basename(out[0]["path"]), expected)
                self.assertIn(expected, self.files())
                self.assertIn("hostname", self.read(expected))

    def test_name_never_ends_in_a_dot(self):
        out = self.run_batch(B_HEADER + _row("sw-01"),
                             template="{{ hostname }}.", extension="")
        self.assertEqual(out[0]["status"], "written", out)
        self.assertEqual(os.path.basename(out[0]["path"]), "sw-01")
        self.assertEqual(self.files(), ["sw-01"])

    def test_model_or_profile_gone_since_parsing(self):
        rows = parse_batch_text(B_HEADER + _row("sw-01"), self.models,
                                self.profiles)
        out = generate_batch(rows, self.folder, {}, self.profiles,
                             self.roles, self.base)
        self.assertEqual(out[0]["status"], "failed")
        self.assertIn("Unknown model", out[0]["problems"][0])
        out = generate_batch(rows, self.folder, self.models, None,
                             self.roles, self.base)
        self.assertIn("Unknown profile", out[0]["problems"][0])
        self.assertFalse(os.path.exists(self.folder))

    def test_no_rows(self):
        self.assertEqual(self.run_batch(""), [])
        self.assertEqual(generate_batch(None, self.folder, {}, {}, {}, {}),
                         [])
        self.assertFalse(os.path.exists(self.folder))

    def test_progress_reports_each_row_as_it_finishes(self):
        seen = []

        def progress(out):
            # Called when the row is done: a written row's file is there.
            seen.append((out["hostname"], out["status"],
                         sorted(os.listdir(self.folder))
                         if os.path.isdir(self.folder) else []))

        out = self.run_batch(
            B_HEADER + _row("sw-01") + _row("sw-02", model="No-Such")
            + _row("sw-03", ip="10.0.0.13"), progress=progress)
        self.assertEqual(seen, [
            ("sw-01", "written", ["sw-01.txt"]),
            ("sw-02", "failed", ["sw-01.txt"]),
            ("sw-03", "written", ["sw-01.txt", "sw-03.txt"])])
        self.assertEqual([o["status"] for o in out],
                         ["written", "failed", "written"])

    def test_should_stop_leaves_the_remaining_rows_alone(self):
        done = []
        out = self.run_batch(
            B_HEADER + _row("sw-01") + _row("sw-02", ip="10.0.0.12")
            + _row("sw-03", ip="10.0.0.13"),
            progress=done.append, should_stop=lambda: len(done) >= 2)
        self.assertEqual([o["hostname"] for o in out], ["sw-01", "sw-02"])
        self.assertEqual(self.files(), ["sw-01.txt", "sw-02.txt"])
        # A rerun (as after a restart partway through) picks up the rest.
        out = self.run_batch(
            B_HEADER + _row("sw-01") + _row("sw-02", ip="10.0.0.12")
            + _row("sw-03", ip="10.0.0.13"))
        self.assertEqual([o["status"] for o in out],
                         ["skipped", "skipped", "written"])

    def test_should_stop_before_the_first_row_writes_nothing(self):
        out = self.run_batch(B_HEADER + _row("sw-01"),
                             should_stop=lambda: True)
        self.assertEqual(out, [])
        self.assertFalse(os.path.exists(self.folder))


class TestTemplate(unittest.TestCase):
    def test_template_is_a_header_the_parser_accepts(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "template.csv")
            batch.write_csv_template(path)
            text = Path(path).read_text(encoding="utf-8")
            self.assertEqual(text.strip().split(","), list(batch.COLUMNS))
            self.assertEqual(len(text.splitlines()), 1)
            # Header only: no rows. With a row added, no column is unknown.
            self.assertEqual(parse_batch_csv(path, MODELS, PROFILES), [])
            row = {"hostname": "sw-01", "model": "C9300-48P",
                   "profile": "Site A"}
            line = ",".join(row.get(c, "") for c in batch.COLUMNS)
            results = parse(text + line + "\n")
            self.assertEqual(results[0]["problems"], [])


if __name__ == "__main__":
    unittest.main()
