"""Sanity checks for the GitHub Actions workflow files."""

import re
import unittest
from pathlib import Path

import yaml

WORKFLOWS_DIR = Path(__file__).resolve().parent.parent / ".github" / "workflows"
DEPENDABOT_FILE = WORKFLOWS_DIR.parent / "dependabot.yml"

# A `uses:` line as written in the file (comments excluded), so the check
# also sees steps PyYAML would hide (e.g. a duplicated key).
_USES_LINE = re.compile(r"^\s*(?:-\s+)?uses:\s*(.*?)\s*$")


def _workflow_files():
    return sorted(
        p for p in WORKFLOWS_DIR.rglob("*")
        if p.is_file() and p.suffix in (".yml", ".yaml")
    )


def _uses_values(text):
    """Yield (line number, value) for every `uses:` line in the text."""
    for number, line in enumerate(text.splitlines(), start=1):
        match = _USES_LINE.match(line)
        if not match:
            continue
        value = match.group(1)
        if value[:1] in ('"', "'"):
            # Quoted: the value ends at the closing quote.
            value = value[1:].split(value[0], 1)[0]
        else:
            # Unquoted: a " #" starts a trailing comment (so does a "#"
            # right after the colon, which leaves the value empty).
            value = re.split(r"(?:^|\s+)#", value, maxsplit=1)[0]
        yield number, value.strip()


def _names_version(value):
    """True if a `uses:` value pins a version (or needs none)."""
    if value.startswith("./"):
        # A local action lives in this repo; it has no version to name.
        return True
    if value.startswith("docker://"):
        image = value[len("docker://"):].rsplit("/", 1)[-1]
        return bool(re.search(r"[:@].+", image))
    name, sep, version = value.partition("@")
    return bool(name and sep and version)


class TestWorkflows(unittest.TestCase):
    def test_workflow_files_exist(self):
        self.assertTrue(_workflow_files(), f"no workflows in {WORKFLOWS_DIR}")

    def test_each_parses_with_a_job(self):
        for path in _workflow_files():
            with self.subTest(workflow=path.name):
                data = yaml.safe_load(path.read_text(encoding="utf-8"))
                self.assertIsInstance(data, dict)
                jobs = data.get("jobs")
                self.assertIsInstance(jobs, dict)
                self.assertGreaterEqual(len(jobs), 1)

    def test_every_uses_names_a_version(self):
        for path in _workflow_files():
            text = path.read_text(encoding="utf-8")
            for number, value in _uses_values(text):
                with self.subTest(workflow=path.name, line=number):
                    self.assertTrue(
                        _names_version(value),
                        f"{path.name}:{number}: uses: {value!r} names no version",
                    )

    def test_version_check_rejects_unversioned(self):
        for value in ("actions/checkout", "actions/checkout@", "",
                      "docker://alpine", "docker://ghcr.io/owner/image"):
            with self.subTest(value=value):
                self.assertFalse(_names_version(value))
        for value in ("actions/checkout@v7", "owner/repo/path@0123abc",
                      "./.github/actions/local", "docker://alpine:3.20",
                      "docker://registry:5000/image@sha256:abc"):
            with self.subTest(value=value):
                self.assertTrue(_names_version(value))

    def test_uses_lines_are_found(self):
        text = (
            "steps:\n"
            "  - uses: actions/checkout@v7  # comment\n"
            "  - name: x\n"
            "    uses: 'actions/setup-python@v7'\n"
            "  # - uses: commented/out\n"
            "  - uses: bare/action\n"
        )
        self.assertEqual(
            list(_uses_values(text)),
            [(2, "actions/checkout@v7"), (4, "actions/setup-python@v7"),
             (6, "bare/action")],
        )

    def test_empty_uses_fails_clearly(self):
        # Nothing after the colon must be reported as "names no version",
        # not crash the check.
        text = (
            "steps:\n"
            "  - uses:\n"
            "  - uses:   \n"
            "  - uses: # see owner/repo@v1\n"
            "  - uses: ''\n"
            '  - uses: ""\n'
        )
        found = list(_uses_values(text))
        self.assertEqual(found, [(n, "") for n in range(2, 7)])
        for _, value in found:
            self.assertFalse(_names_version(value))


class TestDependabot(unittest.TestCase):
    def _updates(self):
        self.assertTrue(DEPENDABOT_FILE.is_file(), f"missing {DEPENDABOT_FILE}")
        data = yaml.safe_load(DEPENDABOT_FILE.read_text(encoding="utf-8"))
        self.assertIsInstance(data, dict)
        self.assertEqual(data.get("version"), 2)
        updates = data.get("updates")
        self.assertIsInstance(updates, list)
        return updates

    def test_lists_both_ecosystems_once(self):
        ecosystems = [u.get("package-ecosystem") for u in self._updates()]
        self.assertEqual(sorted(ecosystems), ["github-actions", "pip"])

    def test_each_update_is_weekly_at_the_root(self):
        for update in self._updates():
            with self.subTest(ecosystem=update.get("package-ecosystem")):
                self.assertEqual(update.get("directory"), "/")
                self.assertEqual(update.get("schedule"), {"interval": "weekly"})

    def test_each_update_groups_minor_and_patch_together(self):
        for update in self._updates():
            with self.subTest(ecosystem=update.get("package-ecosystem")):
                groups = update.get("groups")
                self.assertIsInstance(groups, dict)
                # One group, so the minor and patch updates share one PR.
                self.assertEqual(len(groups), 1)
                (group,) = groups.values()
                self.assertEqual(
                    sorted(group.get("update-types", [])), ["minor", "patch"])
                # No pattern filter: the group takes every dependency.
                self.assertNotIn("patterns", group)
                self.assertNotIn("exclude-patterns", group)


if __name__ == "__main__":
    unittest.main()
