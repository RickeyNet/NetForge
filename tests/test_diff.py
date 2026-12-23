"""Tests for the config comparison (no Tk needed)."""

import unittest

from netforge.diff import (
    ADDED,
    CONTEXT,
    HEADER,
    HUNK,
    REMOVED,
    comparable_lines,
    diff_configs,
    diff_summary,
)

OLD = "hostname sw-01\nvlan 10\n name STAFF\nend\n"
NEW = "hostname sw-01\nvlan 10\n name USERS\nend\n"


class TestComparableLines(unittest.TestCase):
    def test_line_endings_do_not_count(self):
        want = ["a", " b", "c"]
        self.assertEqual(comparable_lines("a\n b\nc\n"), want)
        self.assertEqual(comparable_lines("a\r\n b\r\nc\r\n"), want)
        self.assertEqual(comparable_lines("a\r b\rc"), want)

    def test_trailing_whitespace_goes_but_leading_stays(self):
        self.assertEqual(comparable_lines("  a  \t\n\tb \n"), ["  a", "\tb"])

    def test_blank_lines_at_the_end_go_but_inner_ones_stay(self):
        self.assertEqual(comparable_lines("a\n\n  \nb\n\n \n\n"),
                         ["a", "", "", "b"])

    def test_empty_and_none(self):
        self.assertEqual(comparable_lines(""), [])
        self.assertEqual(comparable_lines(None), [])
        self.assertEqual(comparable_lines("\r\n \r\n"), [])


class TestDiffConfigs(unittest.TestCase):
    def test_equal_texts_give_no_diff(self):
        self.assertEqual(diff_configs(NEW, NEW), [])
        self.assertEqual(diff_configs("", ""), [])

    def test_crlf_against_lf_is_equal(self):
        self.assertEqual(diff_configs(NEW.replace("\n", "\r\n"), NEW), [])

    def test_trailing_whitespace_is_equal(self):
        padded = "hostname sw-01  \nvlan 10\t\n name USERS \nend\n\n\n"
        self.assertEqual(diff_configs(padded, NEW.strip()), [])

    def test_leading_whitespace_is_a_difference(self):
        diff = diff_configs("vlan 10\n name A\n", "vlan 10\nname A\n")
        self.assertEqual(diff_summary(diff), (1, 1))

    def test_changed_line(self):
        diff = diff_configs(OLD.replace("\n", "\r\n"), NEW,
                            old_name="old.txt", new_name="current preview")
        self.assertEqual(diff, [
            (HEADER, "--- old.txt"),
            (HEADER, "+++ current preview"),
            (HUNK, "@@ -1,4 +1,4 @@"),
            (CONTEXT, " hostname sw-01"),
            (CONTEXT, " vlan 10"),
            (REMOVED, "- name STAFF"),
            (ADDED, "+ name USERS"),
            (CONTEXT, " end"),
        ])
        self.assertEqual(diff_summary(diff), (1, 1))

    def test_no_line_carries_a_line_ending(self):
        for _kind, line in diff_configs(OLD.replace("\n", "\r\n"), NEW):
            self.assertNotIn("\n", line)
            self.assertNotIn("\r", line)

    def test_only_added_and_only_removed(self):
        diff = diff_configs("a\n", "a\nb\nc\n")
        self.assertEqual(diff_summary(diff), (2, 0))
        diff = diff_configs("a\nb\nc\n", "a\n")
        self.assertEqual(diff_summary(diff), (0, 2))

    def test_empty_file_against_a_config(self):
        diff = diff_configs("", "a\nb\n")
        self.assertEqual([k for k, _ in diff],
                         [HEADER, HEADER, HUNK, ADDED, ADDED])

    def test_lines_that_look_like_diff_markers_keep_their_kind(self):
        # A removed "-- note" line reads "--- note", an added "++ note"
        # reads "+++ note" and an added "@@" line reads "+@@": none of
        # them is a header or a hunk line.
        diff = diff_configs("-- note\nkeep\n", "keep\n++ note\n@@ x\n")
        self.assertEqual(diff[:2], [(HEADER, "--- saved"),
                                    (HEADER, "+++ preview")])
        self.assertIn((REMOVED, "--- note"), diff)
        self.assertIn((ADDED, "+++ note"), diff)
        self.assertIn((ADDED, "+@@ x"), diff)
        self.assertEqual(diff_summary(diff), (2, 1))

    def test_far_apart_changes_make_two_hunks(self):
        old = "\n".join(f"line {i}" for i in range(30))
        new = old.replace("line 2\n", "line two\n").replace(
            "line 27\n", "line twenty-seven\n")
        diff = diff_configs(old, new)
        self.assertEqual(sum(1 for k, _ in diff if k == HUNK), 2)
        self.assertEqual(diff_summary(diff), (2, 2))

    def test_inputs_are_not_changed_and_result_repeats(self):
        self.assertEqual(diff_configs(OLD, NEW), diff_configs(OLD, NEW))


if __name__ == "__main__":
    unittest.main()
