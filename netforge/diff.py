"""Compare two config texts. Pure: no Tk, no files."""

import difflib

# The kinds a diff line can have, in the order a unified diff shows them.
HEADER = "header"       # the two "---" / "+++" lines naming the sides
HUNK = "hunk"           # "@@ -1,4 +1,5 @@"
ADDED = "added"         # only in the new text
REMOVED = "removed"     # only in the old text
CONTEXT = "context"     # the same in both


def comparable_lines(text):
    """Split *text* into the lines that count for a comparison.

    Line endings (CRLF, LF, lone CR) and whitespace at the end of a line
    don't count, and neither do blank lines at the end of the text, so a
    file saved on another system compares equal to the same config here.
    """
    lines = [line.rstrip() for line in (text or "").splitlines()]
    while lines and not lines[-1]:
        lines.pop()
    return lines


def diff_configs(old_text, new_text, old_name="saved", new_name="preview",
                 context=3):
    """Unified diff of *old_text* against *new_text*.

    Returns a list of ``(kind, line)`` pairs, without line endings; the
    kind is one of HEADER, HUNK, ADDED, REMOVED, CONTEXT. The list is
    empty when the two texts are the same (see comparable_lines).
    """
    raw = difflib.unified_diff(
        comparable_lines(old_text), comparable_lines(new_text),
        fromfile=old_name, tofile=new_name, n=context, lineterm="")
    out = []
    for i, line in enumerate(raw):
        # Go by position for the header: a removed line whose own text
        # starts with "--" also begins with "---".
        if i < 2:
            kind = HEADER
        elif line.startswith("@@"):
            kind = HUNK
        elif line.startswith("+"):
            kind = ADDED
        elif line.startswith("-"):
            kind = REMOVED
        else:
            kind = CONTEXT
        out.append((kind, line))
    return out


def diff_summary(diff):
    """``(added, removed)`` line counts for a diff_configs() result."""
    added = sum(1 for kind, _ in diff if kind == ADDED)
    removed = sum(1 for kind, _ in diff if kind == REMOVED)
    return added, removed
