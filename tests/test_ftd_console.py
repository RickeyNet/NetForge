"""Tests for the FTD day-0 console expect engine."""

import time
import unittest

from netforge.ftd.console import (
    LOGIN_RULE_NAMES,
    ExpectSession,
    Rule,
    _fxos_login_rules,
    capture_command,
    capture_login_rules,
    change_mgmt_ip_rules,
    erase_config_rules,
    initial_setup_rules,
    preship_rules,
    regenerate_cert_rules,
)


class FakeSerial:
    """Scripted serial port: each step is (output_bytes, expected_write).

    The next step's output is released once a write containing
    ``expected_write`` arrives. ``expected_write=None`` means the step is
    terminal (nothing more is expected).
    """

    def __init__(self, steps):
        self.steps  = list(steps)
        self.idx    = 0
        self.buf    = bytearray(self.steps[0][0]) if self.steps else bytearray()
        self.writes = []

    @property
    def in_waiting(self):
        return len(self.buf)

    def read(self, n):
        if not self.buf:
            time.sleep(0.002)
            return b""
        n = min(n, len(self.buf))
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def write(self, data):
        self.writes.append(data)
        if self.idx >= len(self.steps):
            return
        expected = self.steps[self.idx][1]
        if expected is not None and expected in data:
            self.idx += 1
            if self.idx < len(self.steps):
                self.buf.extend(self.steps[self.idx][0])


class DelayedSerial:
    """Delivers ``first`` immediately, then ``later`` only once the
    engine has already observed the port go quiet (mirrors a real
    transmission gap between a transient prompt and the command's actual
    echo/result arriving after it). Ignores what's written - it isn't
    scripting a back-and-forth, only the read-side timing gap.
    """

    def __init__(self, first, later):
        self.buf = bytearray(first)
        self._later = later
        self._delivered_later = False
        self.writes = []

    @property
    def in_waiting(self):
        return len(self.buf)

    def read(self, n):
        if not self.buf:
            if not self._delivered_later:
                self._delivered_later = True
                self.buf.extend(self._later)
            else:
                time.sleep(0.002)
            return b""
        n = min(n, len(self.buf))
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def write(self, data):
        self.writes.append(data)


ANSWERS = {
    "username":         "admin",
    "current_password": "Admin123",
    "new_password":     "S3cret!pw",
    "ip":               "10.20.30.40",
    "netmask":          "255.255.255.0",
    "gateway":          "10.20.30.1",
    "hostname":         "",
    "dns":              "",
    "search_domain":    "",
}


def _wizard_steps():
    return [
        (b"\r\nfirepower login: ",                                b"admin"),
        (b"\r\nPassword: ",                                       b"Admin123"),
        (b"\r\nYou are required to change your password."
         b"\r\nEnter new password: ",                             b"S3cret!pw"),
        (b"\r\nConfirm new password: ",                           b"S3cret!pw"),
        (b"\r\nfirepower# ",                                      b"connect ftd"),
        (b"\r\nYou must accept the EULA to continue."
         b"\r\nPress <ENTER> to display the EULA: ",              b"\r"),
        (b"\r\nEND USER LICENSE AGREEMENT ...\r\n--More--",       b" "),
        (b"\r\n...rest of the EULA...\r\nPlease enter 'YES' or "
         b"press <ENTER> to AGREE to the EULA: ",                 b"YES"),
        (b"\r\nDo you want to configure IPv4? (y/n) [y]: ",       b"y"),
        (b"\r\nDo you want to configure IPv6? (y/n) [n]: ",       b"n"),
        (b"\r\nConfigure IPv4 via DHCP or manually? "
         b"(dhcp/manual) [manual]: ",                             b"manual"),
        (b"\r\nEnter an IPv4 address for the management "
         b"interface [192.168.45.45]: ",                          b"10.20.30.40"),
        (b"\r\nEnter an IPv4 netmask for the management "
         b"interface [255.255.255.0]: ",                          b"255.255.255.0"),
        (b"\r\nEnter the IPv4 default gateway for the "
         b"management interface [192.168.45.1]: ",                b"10.20.30.1"),
        (b"\r\nEnter a fully qualified hostname for this "
         b"system [firepower]: ",                                 b"\r"),
        (b"\r\nEnter a comma-separated list of DNS servers "
         b"or 'none' [208.67.222.222]: ",                         b"\r"),
        (b"\r\nEnter a comma-separated list of search "
         b"domains or 'none' []: ",                               b"none"),
        (b"\r\nManage the device locally? (yes/no) [yes]: ",      b"yes"),
        (b"\r\nSuccessfully performed firstboot...\r\n> ",        None),
    ]


class TestInitialSetup(unittest.TestCase):
    def test_full_wizard(self):
        ser = FakeSerial(_wizard_steps())
        session = ExpectSession(ser, initial_setup_rules(ANSWERS),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.reason, "setup-complete")
        self.assertEqual(result.fired, [
            "login", "password", "new-pass", "confirm-pass",
            "connect-ftd", "eula-display", "eula-more", "eula-agree",
            "ipv4", "ipv6", "dhcp-manual", "mgmt-ip", "netmask",
            "gateway", "hostname", "dns", "search-domain",
            "manage-local", "setup-complete",
        ])

    def test_no_write_ends_with_crlf(self):
        # Regression: the appliance console is a Linux tty (icrnl), so a
        # CR+LF line ending arrives as TWO newlines. The stray empty line
        # desyncs paired prompts - the day-0 password change loops with
        # "Passwords do not match" forever because the confirm prompt
        # keeps reading the empty line. Enter must be a bare CR.
        ser = FakeSerial(_wizard_steps())
        session = ExpectSession(ser, initial_setup_rules(ANSWERS),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        for w in ser.writes:
            self.assertFalse(w.endswith(b"\r\n"),
                             msg=f"CR+LF sent to the console: {w!r}")

    def test_new_password_prompt_never_gets_current_password(self):
        # Regression: once new-pass / confirm-pass are out of fires, the
        # generic password rule must NOT answer "Enter new password:"
        # with the current password (seen live after a desync).
        rules = {r.name: r for r in initial_setup_rules(ANSWERS)}
        rules["new-pass"].fires = rules["new-pass"].max_fires
        self.assertIsNone(
            ExpectSession(FakeSerial([]), list(rules.values()))._match(
                b"\r\nEnter new password: "))

    def test_status_lines_are_not_prompts(self):
        # Regression: while applying the config the wizard prints status
        # lines ending in ':' ("Setting DNS servers:") that must not fire
        # the prompt rules - a live run answered one and injected a junk
        # input line ahead of the "Manage the device locally?" prompt.
        session = ExpectSession(FakeSerial([]), initial_setup_rules(ANSWERS))
        for status in (b"\r\nSetting DNS servers:",
                       b"\r\nSetting search domains:"):
            self.assertIsNone(session._match(status),
                              msg=f"rule fired on status line {status!r}")

    def test_already_configured(self):
        steps = [
            (b"\r\nfirepower login: ", b"admin"),
            (b"\r\nPassword: ",        b"Admin123"),
            (b"\r\nfirepower# ",       b"connect ftd"),
            (b"\r\nConnecting to ftd console...\r\n> ", None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, initial_setup_rules(ANSWERS),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok)
        self.assertEqual(result.reason, "already-configured")

    def test_password_retries_with_new_password_after_reject(self):
        # Regression: a prior partial run already changed the password,
        # but the "Current Password" field in the form still holds the
        # old/factory value - the login must fall back to the new
        # password on the second attempt instead of looping until it
        # burns through all its retries and hangs.
        steps = [
            (b"\r\nfirepower login: ",  b"admin"),
            (b"\r\nPassword: ",         b"Admin123"),
            (b"\r\nLogin incorrect\r\nfirepower login: ", b"admin"),
            (b"\r\nPassword: ",         b"S3cret!pw"),
            (b"\r\nfirepower# ",        b"connect ftd"),
            (b"\r\n> ",                 None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, capture_login_rules(ANSWERS),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.reason, "ftd-cli")

    def test_password_not_retried_when_new_equals_current(self):
        # No prior partial run (new_password == current_password, as
        # _start_erase defaults it) - a rejected password must not spin
        # forever resending the identical value; confirm the same string
        # is sent both times rather than erroring out.
        a = dict(ANSWERS, new_password=ANSWERS["current_password"])
        rules = {r.name: r for r in _fxos_login_rules(a)}
        pw_rule = rules["password"]
        pw_rule.fires = 1
        self.assertEqual(pw_rule.response(pw_rule), a["current_password"])
        pw_rule.fires = 2
        self.assertEqual(pw_rule.response(pw_rule), a["current_password"])

    def test_timeout_reports_progress(self):
        steps = [
            (b"\r\nfirepower login: ", b"admin"),
            (b"\r\nPassword: ",        None),   # never answers further
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, initial_setup_rules(ANSWERS),
                                overall_timeout=1.0, idle_timeout=0.5,
                                nudge_interval=10)
        result = session.run()
        self.assertFalse(result.ok)
        self.assertIn("login", result.fired)


class TestChangeMgmtIp(unittest.TestCase):
    def test_full_flow(self):
        # The wizard only runs once, so a device that's already past
        # day-0 must be reachable via a plain login -> connect ftd ->
        # direct CLI command instead.
        steps = [
            (b"\r\nfirepower login: ",  b"admin"),
            (b"\r\nPassword: ",         b"Admin123"),
            (b"\r\nfirepower# ",        b"connect ftd"),
            (b"\r\n> ",
             b"configure network ipv4 manual 10.20.30.40 "
             b"255.255.255.0 10.20.30.1"),
            (b"\r\nSetting IPv4 network configuration.\r\n> ", None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, change_mgmt_ip_rules(ANSWERS),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.reason, "change-ip-complete")
        self.assertEqual(result.fired, [
            "login", "password", "connect-ftd", "change-ip",
            "change-ip-complete"])

    def test_session_already_at_ftd_cli(self):
        # A console left sitting in the FTD CLI answers the nudge with
        # the '>' prompt; login is skipped entirely.
        steps = [
            (b"\r\n> ",
             b"configure network ipv4 manual 10.20.30.40 "
             b"255.255.255.0 10.20.30.1"),
            (b"\r\nSetting IPv4 network configuration.\r\n> ", None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, change_mgmt_ip_rules(ANSWERS),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.fired, ["change-ip", "change-ip-complete"])

    def test_renamed_fxos_prompt_still_connects(self):
        steps = [
            (b"\r\nNYC-FW01 login: ",   b"admin"),
            (b"\r\nPassword: ",         b"Admin123"),
            (b"\r\nNYC-FW01# ",         b"connect ftd"),
            (b"\r\n> ",
             b"configure network ipv4 manual 10.20.30.40 "
             b"255.255.255.0 10.20.30.1"),
            (b"\r\n> ",                 None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, change_mgmt_ip_rules(ANSWERS),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")


    def test_rejected_command_is_a_failure(self):
        # Regression: same guard as preship's mgr-add - a rejected
        # "configure network ipv4 manual ..." must fail the run rather
        # than report the error's trailing '>' prompt as complete.
        steps = [
            (b"\r\nfirepower login: ",  b"admin"),
            (b"\r\nPassword: ",         b"Admin123"),
            (b"\r\nfirepower# ",        b"connect ftd"),
            (b"\r\n> ",
             b"configure network ipv4 manual 10.20.30.40 "
             b"255.255.255.0 10.20.30.1"),
            (b"\r\nSyntax error: Illegal parameter\r\n> ", None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, change_mgmt_ip_rules(ANSWERS),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertFalse(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.reason, "change-ip-rejected")

    def test_stale_rejection_from_a_prior_run_does_not_fail_a_fresh_one(self):
        # Regression: same fix as preship's - a stale, dangling command
        # from a prior run finally getting rejected the instant this
        # session connects must not fail a run that hasn't sent anything
        # yet; the device's own trailing '>' after that old rejection is
        # a fine, fresh prompt for change-ip to fire on.
        steps = [
            (b"\r\nSyntax error: Illegal parameter\r\n> ",
             b"configure network ipv4 manual 10.20.30.40 "
             b"255.255.255.0 10.20.30.1"),
            (b"\r\nSetting IPv4 network configuration.\r\n> ", None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, change_mgmt_ip_rules(ANSWERS),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.fired, ["change-ip", "change-ip-complete"])


class TestEraseConfig(unittest.TestCase):
    def test_erase_flow(self):
        steps = [
            (b"\r\nfirepower login: ",                        b"admin"),
            (b"\r\nPassword: ",                               b"Admin123"),
            (b"\r\nfirepower# ",                              b"connect local-mgmt"),
            (b"\r\nfirepower(local-mgmt)# ",                  b"erase configuration"),
            (b"\r\nAll configurations will be erased and "
             b"system will reboot. Are you sure? (yes/no): ", b"yes"),
            (b"\r\nBroadcast message: The system is going "
             b"down for reboot NOW!\r\n",                     None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, erase_config_rules(ANSWERS),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.reason, "rebooting")

    def test_erase_needs_second_round(self):
        # The guide notes erase sometimes has to run twice; the second
        # round must work end to end.
        steps = [
            (b"\r\nfirepower login: ",                        b"admin"),
            (b"\r\nPassword: ",                               b"Admin123"),
            (b"\r\nfirepower# ",                              b"connect local-mgmt"),
            (b"\r\nfirepower(local-mgmt)# ",                  b"erase configuration"),
            (b"\r\nAll configurations will be erased and "
             b"system will reboot. Are you sure? (yes/no): ", b"yes"),
            (b"\r\nfirepower(local-mgmt)# ",                  b"erase configuration"),
            (b"\r\nAll configurations will be erased and "
             b"system will reboot. Are you sure? (yes/no): ", b"yes"),
            (b"\r\nBroadcast message: The system is going "
             b"down for reboot NOW!\r\n",                     None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, erase_config_rules(ANSWERS),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.reason, "rebooting")
        self.assertEqual(result.fired.count("erase"), 2)

    def test_round_two_prompt_is_not_mistaken_for_reboot(self):
        # Regression: a round-2 confirmation prompt that arrives
        # chunk-split right after '...system will reboot.' must NOT
        # satisfy the terminal 'rebooting' rule (requires=confirm-erase
        # is already met from round 1).
        steps = [
            (b"\r\nfirepower login: ",                        b"admin"),
            (b"\r\nPassword: ",                               b"Admin123"),
            (b"\r\nfirepower# ",                              b"connect local-mgmt"),
            (b"\r\nfirepower(local-mgmt)# ",                  b"erase configuration"),
            (b"\r\nAll configurations will be erased and "
             b"system will reboot. Are you sure? (yes/no): ", b"yes"),
            (b"\r\nfirepower(local-mgmt)# ",                  b"erase configuration"),
            # Chunk ends mid-prompt, right after the word "reboot."
            (b"\r\nAll configurations will be erased and "
             b"system will reboot.",                          None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, erase_config_rules(ANSWERS),
                                overall_timeout=5, idle_timeout=0.4)
        result = session.run()
        self.assertFalse(result.ok)
        self.assertNotIn("rebooting", result.fired)

    def test_renamed_fxos_prompt_still_connects(self):
        # Regression: connect-local-mgmt used to hardcode "firepower#",
        # so a device already given a custom hostname (e.g. by a prior
        # pre-stage run) could never reach the erase recovery flow.
        steps = [
            (b"\r\nNYC-FW01 login: ",                         b"admin"),
            (b"\r\nPassword: ",                               b"Admin123"),
            (b"\r\nNYC-FW01# ",                                b"connect local-mgmt"),
            (b"\r\nNYC-FW01(local-mgmt)# ",                    b"erase configuration"),
            (b"\r\nAll configurations will be erased and "
             b"system will reboot. Are you sure? (yes/no): ", b"yes"),
            (b"\r\nBroadcast message: The system is going "
             b"down for reboot NOW!\r\n",                     None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, erase_config_rules(ANSWERS),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.reason, "rebooting")


PRESHIP_ANSWERS = {
    "username":         "admin",
    "current_password": "S3cret!pw",
    "new_password":     "S3cret!pw",
    "fmc_ip":           "198.51.100.10",
    "reg_key":          "cisco123",
    "use_data_mgmt":    True,
    "data_iface":       "Ethernet1/1",
    "iface_name":       "outside",
    "ip":               "203.0.113.2",
    "netmask":          "255.255.255.252",
    "gateway":          "203.0.113.1",
    "dns":              "0.0.0.0",
    "ddns":             "none",
    "disable_mgmt":     True,
    "dedicated_mgmt":   False,
    "mgmt_ip":          "",
    "mgmt_netmask":     "",
    "mgmt_gateway":     "",
}


class TestPreship(unittest.TestCase):
    def test_full_preship_flow(self):
        steps = [
            (b"\r\nfirepower login: ",  b"admin"),
            (b"\r\nPassword: ",         b"S3cret!pw"),
            (b"\r\nfirepower# ",        b"connect ftd"),
            (b"\r\n> ",                 b"configure manager delete"),
            (b"\r\nManager successfully deleted.\r\n> ",
             b"configure manager add 198.51.100.10 cisco123"),
            (b"\r\nIf you proceed the manager will be set."
             b"\r\nPlease enter 'YES' or 'NO': ",                 b"YES"),
            (b"\r\nManager successfully configured.\r\n> ",
             b"configure network management-data-interface"),
            (b"\r\nData interface to use for management: ",
             b"Ethernet1/1"),
            (b"\r\nSpecify a name for the interface [outside]: ",
             b"outside"),
            (b"\r\nIP address (manual / dhcp) [dhcp]: ",          b"manual"),
            (b"\r\nIPv4/IPv6 address: ",                          b"203.0.113.2"),
            (b"\r\nNetmask/IPv6 prefix: ",
             b"255.255.255.252"),
            (b"\r\nDefault Gateway: ",                            b"203.0.113.1"),
            (b"\r\nComma-separated list of DNS servers [none]: ",
             b"0.0.0.0"),
            (b"\r\nDDNS server update URL [none]: ",              b"none"),
            (b"\r\nDo you wish to clear all the device "
             b"configuration before applying ? (y/n) [n]: ",      b"n"),
            (b"\r\nConfiguration done with option to allow "
             b"manager access from any network\r\n> ",
             b"configure network management-interface disable "
             b"management0"),
            (b"\r\nConfiguration updated successfully\r\n> ",     None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, preship_rules(PRESHIP_ANSWERS),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.reason, "preship-complete")
        self.assertEqual(result.fired, [
            "login", "password", "connect-ftd", "mgr-delete", "mgr-add",
            "mgr-confirm", "mdi-start", "data-iface", "iface-name",
            "dhcp-manual", "mdi-ip", "mdi-netmask", "mdi-gateway",
            "mdi-dns", "mdi-ddns", "mdi-clear", "disable-mgmt0",
            "preship-complete",
        ])
        # Commands typed at the bare '>' clish prompt need CR+LF (see
        # Rule's crlf option); answers within an active wizard's Q&A
        # (like the management-data-interface fields here) stay bare CR.
        by_prefix = {w.split(b"\r")[0]: w for w in ser.writes}
        for cmd in (b"configure manager delete",
                    b"configure manager add 198.51.100.10 cisco123",
                    b"configure network management-data-interface",
                    b"configure network management-interface disable "
                    b"management0"):
            self.assertTrue(by_prefix[cmd].endswith(b"\r\n"),
                            msg=f"{cmd!r} missing CRLF: {by_prefix[cmd]!r}")
        self.assertEqual(by_prefix[b"203.0.113.2"], b"203.0.113.2\r")

    def test_delete_previous_manager_confirm(self):
        # When the device is already managed (a previous / local manager),
        # `configure manager delete` (always run before the add - see
        # preship_rules' docstring) may itself prompt to confirm. That
        # confirm uses square brackets ([yes/no]) and must be answered so
        # the flow reaches the add and its own registration confirm.
        a = dict(PRESHIP_ANSWERS, use_data_mgmt=False, disable_mgmt=False,
                 dedicated_mgmt=False)
        steps = [
            (b"\r\nfirepower login: ",  b"admin"),
            (b"\r\nPassword: ",         b"S3cret!pw"),
            (b"\r\nfirepower# ",        b"connect ftd"),
            (b"\r\n> ",                 b"configure manager delete"),
            (b"\r\nA manager is already configured on this device."
             b"\r\nContinuing will delete the current manager."
             b"\r\nDo you want to continue? [yes/no]: ",          b"YES"),
            (b"\r\nManager successfully deleted.\r\n> ",
             b"configure manager add 198.51.100.10 cisco123"),
            (b"\r\nPlease enter 'YES' or 'NO': ",                 b"YES"),
            (b"\r\nManager successfully configured.\r\n> ",       None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, preship_rules(a),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.reason, "preship-complete")
        self.assertEqual(result.fired.count("mgr-confirm"), 2)
        self.assertEqual(result.fired, [
            "login", "password", "connect-ftd", "mgr-delete",
            "mgr-confirm", "mgr-add", "mgr-confirm", "preship-complete"])

    def test_yesno_clear_prompt_not_hijacked_by_mgr_confirm(self):
        # Regression for rule ordering: if a build phrases the destructive
        # "clear all the device configuration" confirm with "(yes/no)"
        # instead of "(y/n)", it matches mgr-confirm's generic yes/no
        # pattern too. mdi-clear must outrank it and answer "n" - a "YES"
        # here wipes the device config.
        a = dict(PRESHIP_ANSWERS, disable_mgmt=False)
        steps = [
            (b"\r\nfirepower login: ",  b"admin"),
            (b"\r\nPassword: ",         b"S3cret!pw"),
            (b"\r\nfirepower# ",        b"connect ftd"),
            (b"\r\n> ",                 b"configure manager delete"),
            (b"\r\nManager successfully deleted.\r\n> ",
             b"configure manager add 198.51.100.10 cisco123"),
            (b"\r\nPlease enter 'YES' or 'NO': ",                 b"YES"),
            (b"\r\nManager successfully configured.\r\n> ",
             b"configure network management-data-interface"),
            (b"\r\nDo you wish to clear all the device "
             b"configuration before applying ? (yes/no) [n]: ",   b"n"),
            (b"\r\nConfiguration done\r\n> ",                     None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, preship_rules(a),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertNotIn(b"YES\r", ser.writes[-2:])
        self.assertEqual(result.fired, [
            "login", "password", "connect-ftd", "mgr-delete", "mgr-add",
            "mgr-confirm", "mdi-start", "mdi-clear", "preship-complete"])

    def test_want_to_continue_without_brackets_answered(self):
        # The reconfigure warning on some builds says "Do you want to
        # continue?" with no (yes/no) hint at all - continue-y must catch
        # it ("wish" and "want" phrasings both exist in the wild).
        a = dict(PRESHIP_ANSWERS, use_data_mgmt=False, disable_mgmt=False,
                 dedicated_mgmt=False)
        steps = [
            (b"\r\nfirepower login: ",  b"admin"),
            (b"\r\nPassword: ",         b"S3cret!pw"),
            (b"\r\nfirepower# ",        b"connect ftd"),
            (b"\r\n> ",                 b"configure manager delete"),
            (b"\r\nManager successfully deleted.\r\n> ",
             b"configure manager add 198.51.100.10 cisco123"),
            (b"\r\nThis will reconfigure the management path."
             b"\r\nDo you want to continue?: ",                   b"y"),
            (b"\r\nManager successfully configured.\r\n> ",       None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, preship_rules(a),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.fired, [
            "login", "password", "connect-ftd", "mgr-delete", "mgr-add",
            "continue-y", "preship-complete"])

    def test_data_interface_conflict_confirmed_disables_and_retries(self):
        # The selected data interface can already be configured for
        # manager access (a redo, re-staging with a different interface,
        # ...); the wizard refuses to proceed until it's disabled. When
        # the operator confirms, the flow disables it and retries the
        # wizard from scratch instead of failing or silently skipping
        # the data-interface setup.
        a = dict(PRESHIP_ANSWERS, disable_mgmt=False, dedicated_mgmt=False)
        asked = []
        steps = [
            (b"\r\nfirepower login: ",  b"admin"),
            (b"\r\nPassword: ",         b"S3cret!pw"),
            (b"\r\nfirepower# ",        b"connect ftd"),
            (b"\r\n> ",                 b"configure manager delete"),
            (b"\r\nNo managers configured.\r\n> ",
             b"configure manager add 198.51.100.10 cisco123"),
            (b"\r\nManager successfully configured.\r\n> ",
             b"configure network management-data-interface"),
            (b"\r\nThis interface is already configured for manager "
             b"access. Continue? (y/n): ",
             b"configure network management-data-interface disable"),
            (b"\r\nManagement data-interface configuration disabled."
             b"\r\n> ",
             b"configure network management-data-interface"),
            (b"\r\nData interface to use for management: ",
             b"Ethernet1/1"),
            (b"\r\nSpecify a name for the interface [outside]: ",
             b"outside"),
            (b"\r\nIP address (manual / dhcp) [dhcp]: ",          b"manual"),
            (b"\r\nIPv4/IPv6 address: ",                          b"203.0.113.2"),
            (b"\r\nNetmask/IPv6 prefix: ",
             b"255.255.255.252"),
            (b"\r\nDefault Gateway: ",                            b"203.0.113.1"),
            (b"\r\nComma-separated list of DNS servers [none]: ",
             b"0.0.0.0"),
            (b"\r\nDDNS server update URL [none]: ",              b"none"),
            (b"\r\nConfiguration done\r\n> ",                     None),
        ]
        ser = FakeSerial(steps)

        def confirm(msg):
            asked.append(msg)
            return True

        session = ExpectSession(ser, preship_rules(a, confirm=confirm),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.reason, "preship-complete")
        self.assertEqual(result.fired, [
            "login", "password", "connect-ftd", "mgr-delete", "mgr-add",
            "mdi-start", "mdi-conflict", "mdi-retry", "data-iface",
            "iface-name", "dhcp-manual", "mdi-ip", "mdi-netmask",
            "mdi-gateway", "mdi-dns", "mdi-ddns", "preship-complete",
        ])
        self.assertEqual(len(asked), 1)
        self.assertIn("already configured", asked[0])

    def test_data_interface_conflict_declined_ends_the_run(self):
        # Declining must not disable the interface or proceed - the run
        # ends cleanly instead of falling through to the wizard fields
        # or (worse) silently skipping data-interface setup entirely.
        a = dict(PRESHIP_ANSWERS, disable_mgmt=False, dedicated_mgmt=False)
        steps = [
            (b"\r\nfirepower login: ",  b"admin"),
            (b"\r\nPassword: ",         b"S3cret!pw"),
            (b"\r\nfirepower# ",        b"connect ftd"),
            (b"\r\n> ",                 b"configure manager delete"),
            (b"\r\nNo managers configured.\r\n> ",
             b"configure manager add 198.51.100.10 cisco123"),
            (b"\r\nManager successfully configured.\r\n> ",
             b"configure network management-data-interface"),
            (b"\r\nThis interface is already configured for manager "
             b"access. Continue? (y/n): ", None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser,
                                preship_rules(a, confirm=lambda msg: False),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertFalse(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.reason, "mdi-conflict")
        self.assertNotIn("preship-complete", result.fired)
        self.assertNotIn(b"disable", b"".join(ser.writes))

    def test_data_interface_conflict_without_confirm_callback_declines(self):
        # No confirm callback wired up (e.g. a caller that forgot to pass
        # one) must never disable the interface unasked - default to the
        # safe "no" instead of silently overwriting.
        a = dict(PRESHIP_ANSWERS, disable_mgmt=False, dedicated_mgmt=False)
        steps = [
            (b"\r\nfirepower login: ",  b"admin"),
            (b"\r\nPassword: ",         b"S3cret!pw"),
            (b"\r\nfirepower# ",        b"connect ftd"),
            (b"\r\n> ",                 b"configure manager delete"),
            (b"\r\nNo managers configured.\r\n> ",
             b"configure manager add 198.51.100.10 cisco123"),
            (b"\r\nManager successfully configured.\r\n> ",
             b"configure network management-data-interface"),
            (b"\r\nThis interface is already configured for manager "
             b"access. Continue? (y/n): ", None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, preship_rules(a),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertFalse(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.reason, "mdi-conflict")

    def test_dedicated_mgmt_only(self):
        # HA-style run: no management-data-interface, configure
        # management0 statically instead (2100/3100 procedure).
        a = dict(PRESHIP_ANSWERS,
                 use_data_mgmt=False, disable_mgmt=False,
                 dedicated_mgmt=True,
                 mgmt_ip="10.9.8.7", mgmt_netmask="255.255.255.0",
                 mgmt_gateway="10.9.8.1")
        steps = [
            (b"\r\nfirepower login: ",  b"admin"),
            (b"\r\nPassword: ",         b"S3cret!pw"),
            (b"\r\nfirepower# ",        b"connect ftd"),
            (b"\r\n> ",                 b"configure manager delete"),
            (b"\r\nManager successfully deleted.\r\n> ",
             b"configure manager add 198.51.100.10 cisco123"),
            (b"\r\nManager successfully configured.\r\n> ",
             b"configure network ipv4 manual 10.9.8.7 255.255.255.0 "
             b"10.9.8.1 management0"),
            (b"\r\nConfiguration updated successfully\r\n> ",     None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, preship_rules(a),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.reason, "preship-complete")
        self.assertIn("mgmt0-ipv4", result.fired)
        self.assertNotIn("mdi-start", result.fired)

    def test_renamed_fxos_prompt_still_connects(self):
        # Pre-stage may have set a hostname; the supervisor prompt is
        # no longer the factory "firepower#".
        steps = [
            (b"\r\nNYC-FW01 login: ",   b"admin"),
            (b"\r\nPassword: ",         b"S3cret!pw"),
            (b"\r\nNYC-FW01# ",         b"connect ftd"),
            (b"\r\n> ",                 None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, capture_login_rules(PRESHIP_ANSWERS),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.reason, "ftd-cli")

    def test_session_already_at_ftd_cli(self):
        # A console left sitting in the FTD CLI answers the nudge with
        # the '>' prompt; login is skipped entirely.
        steps = [
            (b"\r\n> ",                 b"configure manager delete"),
            (b"\r\nManager successfully deleted.\r\n> ",
             b"configure manager add 198.51.100.10 cisco123"),
            (b"\r\nManager successfully configured.\r\n> ",
             b"configure network management-interface disable "
             b"management0"),
            (b"\r\nConfiguration updated successfully\r\n> ",     None),
        ]
        a = dict(PRESHIP_ANSWERS, use_data_mgmt=False)
        ser = FakeSerial(steps)
        session = ExpectSession(ser, preship_rules(a),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.fired, [
            "mgr-delete", "mgr-add", "disable-mgmt0", "preship-complete"])

    def test_on_first_fire_reports_login_when_needed(self):
        steps = [
            (b"\r\nfirepower login: ",  b"admin"),
            (b"\r\nPassword: ",         b"S3cret!pw"),
            (b"\r\nfirepower# ",        b"connect ftd"),
            (b"\r\n> ",                 None),
        ]
        a = dict(PRESHIP_ANSWERS, use_data_mgmt=False, disable_mgmt=False,
                 dedicated_mgmt=False)
        first = []
        ser = FakeSerial(steps)
        session = ExpectSession(ser, capture_login_rules(a),
                                overall_timeout=10, idle_timeout=2,
                                on_first_fire=first.append)
        session.run()
        self.assertEqual(first, ["login"])
        self.assertIn(first[0], LOGIN_RULE_NAMES)

    def test_overwrite_already_registered_device(self):
        # Regression: rerunning pre-ship against a device that already
        # has a manager configured (a redo, a returned unit, re-staging
        # for a new site, ...) used to send "configure manager add"
        # straight away and some builds reject that outright with a
        # syntax error instead of prompting to confirm the overwrite.
        # preship_rules now runs "configure manager delete" first (see
        # its docstring), so the add lands clean even though a manager
        # was already present.
        a = dict(PRESHIP_ANSWERS, use_data_mgmt=False, disable_mgmt=False,
                 dedicated_mgmt=False)
        steps = [
            (b"\r\nfirepower login: ",  b"admin"),
            (b"\r\nPassword: ",         b"S3cret!pw"),
            (b"\r\nfirepower# ",        b"connect ftd"),
            (b"\r\n> ",                 b"configure manager delete"),
            (b"\r\nSuccessfully unregistered existing manager.\r\n> ",
             b"configure manager add 198.51.100.10 cisco123"),
            (b"\r\nPlease enter 'YES' or 'NO': ",                 b"YES"),
            (b"\r\nManager successfully configured.\r\n> ",       None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, preship_rules(a),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.reason, "preship-complete")
        self.assertEqual(result.fired, [
            "login", "password", "connect-ftd", "mgr-delete", "mgr-add",
            "mgr-confirm", "preship-complete"])

    def test_stale_rejection_from_a_prior_run_does_not_fail_a_fresh_one(self):
        # Regression: observed live - a run's un-submitted line lingers
        # on the device (its clish never actually got a real line
        # ending), and when the NEXT run's session connects, the device
        # finally flushes and rejects that stale, dangling command
        # before this new run has sent anything at all ("Steps
        # completed: preship-rejected" with nothing before it). That's
        # not a failure of THIS run - the device's own trailing '>'
        # after rejecting the old garbage is a perfectly good, fresh
        # prompt, so mgr-delete must fire on it normally instead of the
        # whole run being failed before it even starts.
        a = dict(PRESHIP_ANSWERS, use_data_mgmt=False, disable_mgmt=False,
                 dedicated_mgmt=False)
        steps = [
            (b"\r\nSyntax error: Illegal parameter\r\n> ",
             b"configure manager delete"),
            (b"\r\nNo managers configured.\r\n> ",
             b"configure manager add 198.51.100.10 cisco123"),
            (b"\r\nPlease enter 'YES' or 'NO': ",                 b"YES"),
            (b"\r\nManager successfully configured.\r\n> ",       None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, preship_rules(a),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.reason, "preship-complete")
        self.assertEqual(result.fired, [
            "mgr-delete", "mgr-add", "mgr-confirm", "preship-complete"])

    def test_rejected_manager_add_is_a_failure(self):
        # Regression: a device rejecting "configure manager add" (bad
        # reg key, already-registered onbox monitor, ...) with a syntax
        # error must fail the run - previously the error's own trailing
        # '>' prompt was indistinguishable from success, so the flow kept
        # dispatching mdi-start/disable-mgmt0 and even the post-flow
        # capture as if the manager had actually been registered.
        a = dict(PRESHIP_ANSWERS, use_data_mgmt=False, disable_mgmt=False,
                 dedicated_mgmt=False)
        steps = [
            (b"\r\nfirepower login: ",  b"admin"),
            (b"\r\nPassword: ",         b"S3cret!pw"),
            (b"\r\nfirepower# ",        b"connect ftd"),
            (b"\r\n> ",                 b"configure manager delete"),
            (b"\r\nManager successfully deleted.\r\n> ",
             b"configure manager add 198.51.100.10 cisco123"),
            (b"\r\nSyntax error: Illegal parameter\r\n> ", None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, preship_rules(a),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertFalse(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.reason, "preship-rejected")
        self.assertNotIn("disable-mgmt0", result.fired)
        self.assertNotIn("preship-complete", result.fired)

    def test_on_first_fire_reports_existing_session(self):
        # No login prompt at all - the very first rule to fire is not a
        # login-family rule, so the caller can tell the session was
        # already open.
        steps = [(b"\r\n> ", None)]
        a = dict(PRESHIP_ANSWERS, use_data_mgmt=False)
        first = []
        ser = FakeSerial(steps)
        session = ExpectSession(ser, capture_login_rules(a),
                                overall_timeout=10, idle_timeout=2,
                                on_first_fire=first.append)
        session.run()
        self.assertEqual(first, ["ftd-cli"])
        self.assertNotIn(first[0], LOGIN_RULE_NAMES)


class TestRegenerateCert(unittest.TestCase):
    LOGIN = {"username": "admin", "current_password": "S3cret!pw",
             "new_password": "S3cret!pw"}

    def test_fdm_keyring_with_confirm(self):
        a = dict(self.LOGIN, keyrings=["fdm"])
        steps = [
            (b"\r\nfirepower login: ", b"admin"),
            (b"\r\nPassword: ",        b"S3cret!pw"),
            (b"\r\nfirepower# ",       b"connect ftd"),
            (b"\r\n> ",
             b"system support regenerate-security-keyring fdm"),
            (b"\r\nThis regenerates the fdm keyring certificate."
             b"\r\nDo you want to continue? (yes/no): ",          b"yes"),
            (b"\r\nKeyring certificate regenerated.\r\n> ",       None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, regenerate_cert_rules(a),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.reason, "regen-complete")
        self.assertEqual(result.fired, [
            "login", "password", "connect-ftd",
            "regen-0", "regen-confirm", "regen-complete"])

    def test_no_arg_build_falls_back_to_bare_command(self):
        # Regression: FTD 7.0.1 takes no keyring argument (bare <cr>
        # only) and rejects "... fdm" with "Syntax error: Illegal
        # command line". The flow must re-run the command bare and
        # finish cleanly.
        a = dict(self.LOGIN, keyrings=["fdm"])
        steps = [
            (b"\r\nfirepower login: ", b"admin"),
            (b"\r\nPassword: ",        b"S3cret!pw"),
            (b"\r\nfirepower# ",       b"connect ftd"),
            (b"\r\n> ",
             b"system support regenerate-security-keyring fdm"),
            # Error and the next prompt arrive in one chunk; the bare
            # retry ends in CR with no argument.
            (b"\r\nSyntax error: Illegal command line\r\n\r\n> ",
             b"regenerate-security-keyring\r"),
            (b"\r\nKeyring certificate regenerated.\r\n> ",       None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, regenerate_cert_rules(a),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.reason, "regen-fallback-done")
        self.assertIn("regen-fallback", result.fired)

    def test_rejected_bare_command_is_a_failure(self):
        # A build without the command at all rejects the argument form
        # AND the bare fallback - the run must end as a failure, not
        # report "complete" off the trailing '>' prompt.
        a = dict(self.LOGIN, keyrings=["fdm"])
        steps = [
            (b"\r\nfirepower login: ", b"admin"),
            (b"\r\nPassword: ",        b"S3cret!pw"),
            (b"\r\nfirepower# ",       b"connect ftd"),
            (b"\r\n> ",
             b"system support regenerate-security-keyring fdm"),
            (b"\r\nSyntax error: Illegal command line\r\n\r\n> ",
             b"regenerate-security-keyring\r"),
            (b"\r\nSyntax error: Illegal command line\r\n\r\n> ", None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, regenerate_cert_rules(a),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "regen-failed")

    def test_silent_regen_no_confirm(self):
        # Builds that regenerate without a confirmation prompt still
        # complete (the confirm rule simply never fires).
        a = dict(self.LOGIN, keyrings=["fdm"])
        steps = [
            (b"\r\nfirepower login: ", b"admin"),
            (b"\r\nPassword: ",        b"S3cret!pw"),
            (b"\r\nfirepower# ",       b"connect ftd"),
            (b"\r\n> ",
             b"system support regenerate-security-keyring fdm"),
            (b"\r\nKeyring certificate regenerated.\r\n> ",       None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, regenerate_cert_rules(a),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.fired, [
            "login", "password", "connect-ftd",
            "regen-0", "regen-complete"])

    def test_both_keyrings_in_order(self):
        a = dict(self.LOGIN, keyrings=["default", "fdm"])
        steps = [
            (b"\r\nfirepower login: ", b"admin"),
            (b"\r\nPassword: ",        b"S3cret!pw"),
            (b"\r\nfirepower# ",       b"connect ftd"),
            (b"\r\n> ",
             b"system support regenerate-security-keyring default"),
            (b"\r\nDefault keyring regenerated.\r\n> ",
             b"system support regenerate-security-keyring fdm"),
            (b"\r\nFDM keyring regenerated.\r\n> ",               None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, regenerate_cert_rules(a),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.fired, [
            "login", "password", "connect-ftd",
            "regen-0", "regen-1", "regen-complete"])

    def test_command_dispatch_uses_crlf(self):
        # Regression: the bare '>' clish prompt doesn't submit on a bare
        # CR at all - confirmed on real hardware, where a run's commands
        # piled into one never-submitted line ("configure manager add
        # ...configurenetworkmanagement-data-interface...") instead of
        # each running separately. Commands typed there (regen-0) must
        # be sent CR+LF, each preceded by a Ctrl-C to clear any stale,
        # never-submitted line left behind by the previous one; the
        # regen-confirm y/n reply that follows shares the same clish
        # read and must match both.
        a = dict(self.LOGIN, keyrings=["fdm"])
        steps = [
            (b"\r\nfirepower login: ", b"admin"),
            (b"\r\nPassword: ",        b"S3cret!pw"),
            (b"\r\nfirepower# ",       b"connect ftd"),
            (b"\r\n> ",
             b"system support regenerate-security-keyring fdm"),
            (b"\r\nDo you want to continue? (yes/no): ",           b"yes"),
            (b"\r\nKeyring certificate regenerated.\r\n> ",        None),
        ]
        ser = FakeSerial(steps)
        session = ExpectSession(ser, regenerate_cert_rules(a),
                                overall_timeout=10, idle_timeout=2)
        result = session.run()
        self.assertTrue(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(ser.writes[-4:], [
            b"\x03",
            b"system support regenerate-security-keyring fdm\r\n",
            b"\x03",
            b"yes\r\n",
        ])


class TestSettle(unittest.TestCase):
    """Regression: on real hardware, a just-dispatched command's own
    echo/result can arrive AFTER a transient '>' that looks identical to
    the device being idle again - observed live as a preship command
    going out before the previous one's own "Syntax error" had even
    arrived. ``settle`` makes the engine wait for more bytes before
    trusting a ``crlf=True`` match and re-scan, so a fuller message that
    arrives during the wait (like a rejection) wins over the stale,
    premature match.
    """

    def test_delayed_rejection_wins_over_premature_prompt(self):
        rejected = Rule("rejected", rb"ERROR[\s\S]*?[\r\n]>\s*$", None,
                        terminal=True, fail=True)
        dispatch = Rule("dispatch", rb"[\r\n]>\s*$", "next command",
                        crlf=True)
        ser = DelayedSerial(first=b"\r\n> ",
                            later=b"\r\nERROR: bad command\r\n> ")
        session = ExpectSession(ser, [rejected, dispatch],
                                overall_timeout=5, idle_timeout=2,
                                settle=0.05)
        result = session.run()
        self.assertFalse(result.ok, msg=f"{result!r} fired={result.fired}")
        self.assertEqual(result.reason, "rejected")
        self.assertNotIn("dispatch", result.fired)

    def test_settle_zero_fires_on_the_premature_prompt_immediately(self):
        # settle=0 is the default used by every other test in this file
        # (FakeSerial delivers whole scripted steps atomically, so there
        # is no real transmission gap to wait out) - it must not wait at
        # all, firing on the first match exactly like before this option
        # existed.
        rejected = Rule("rejected", rb"ERROR[\s\S]*?[\r\n]>\s*$", None,
                        terminal=True, fail=True)
        dispatch = Rule("dispatch", rb"[\r\n]>\s*$", "next command",
                        crlf=True, max_fires=1)
        ser = DelayedSerial(first=b"\r\n> ",
                            later=b"\r\nERROR: bad command\r\n> ")
        session = ExpectSession(ser, [rejected, dispatch],
                                overall_timeout=1, idle_timeout=0.5)
        session.run()
        self.assertTrue(any(b"next command" in w for w in ser.writes),
                        msg=f"dispatch never fired: {ser.writes!r}")


class TestCaptureCommand(unittest.TestCase):
    def test_strips_echo_and_prompt(self):
        ser = FakeSerial([
            (b"", b"show managers"),
            (b"show managers\r\n"
             b"Host                      : 198.51.100.10\r\n"
             b"Registration              : pending\r\n"
             b"> ",                                               None),
        ])
        out = capture_command(ser, "show managers", timeout=5, quiet=0.05)
        self.assertEqual(ser.writes[:2], [b"\x03", b"show managers\r\n"])
        self.assertEqual(out,
                         "Host                      : 198.51.100.10\n"
                         "Registration              : pending")

    def test_pages_through_more(self):
        ser = FakeSerial([
            (b"", b"show version"),
            (b"show version\r\nline one\r\n--More--",             b" "),
            (b"\r\nline two\r\n> ",                               None),
        ])
        out = capture_command(ser, "show version", timeout=5, quiet=0.05)
        self.assertEqual(out, "line one\n\nline two")

    def test_strips_ansi_escapes(self):
        # Reverse-video highlighting (e.g. around a duplicate-IP warning)
        # and redraw sequences must not leak into the saved capture text.
        ser = FakeSerial([
            (b"", b"show network"),
            (b"show network\r\n"
             b"Address                   : \x1b[7m192.168.1.2\x1b[m\r\n"
             b"\x1b[K> ",                                          None),
        ])
        out = capture_command(ser, "show network", timeout=5, quiet=0.05)
        self.assertEqual(out, "Address                   : 192.168.1.2")

    def test_does_not_cut_off_a_mid_output_pause(self):
        # A show command can legitimately go quiet for a moment between
        # sections (e.g. show network probing per-interface link state)
        # longer than a too-short grace period would tolerate; that pause
        # must not be mistaken for the device being done and truncate
        # the capture before the rest of the output arrives.
        ser = DelayedSerial(
            first=b"show network\r\nsection one\r\n> ",
            later=b"\r\nsection two\r\n> ")
        out = capture_command(ser, "show network", timeout=5, quiet=0.2)
        self.assertEqual(out, "section one\nsection two")


if __name__ == "__main__":
    unittest.main()
