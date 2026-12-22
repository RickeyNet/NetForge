"""Tests for the batch CSV parser."""

import os
import tempfile
import unittest

from netforge.batch import parse_batch_csv, parse_batch_text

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
            "sw-01,c9300-48p,site a,ops,corp.example,10.9.0.2,"
            "255.255.255.0,WO-7,10 Users; 20 Voice,1.1.1.1",
            header="HOST NAME,model,profile,username,Domain-Name,oob_ip,"
                   "OOB Mask,Work Order,VLAN Definitions,router id\n")
        self.assertEqual(r["problems"], [])
        self.assertEqual((r["model"], r["profile"]), ("C9300-48P", "Site A"))
        sw = r["sw"]
        self.assertEqual(sw["local_username"], "ops")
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


if __name__ == "__main__":
    unittest.main()
