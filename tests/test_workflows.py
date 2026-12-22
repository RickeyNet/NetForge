"""Sanity checks for the GitHub Actions workflow files."""

import re
import unittest
from pathlib import Path

import yaml

WORKFLOWS_DIR = Path(__file__).resolve().parent.parent / ".github" / "workflows"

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
        if value[:1] in "\"'":
            # Quoted: the value ends at the closing quote.
            value = value[1:].split(value[0], 1)[0]
        else:
            # Unquoted: a " #" starts a trailing comment.
            value = re.split(r"\s+#", value, maxsplit=1)[0]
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


if __name__ == "__main__":
    unittest.main()
