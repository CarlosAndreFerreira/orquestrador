"""Reading a unified diff and breaking one line of it, with no dependency on the benchmark machine.

This is the part of F6 C1 that decides what a wrong patch is, so it is kept apart from the part that builds and
judges: it can be read, and checked, without a Rust toolchain. Nothing here writes a patch by hand. These
functions only say which hunk to reverse and which line to edit; git writes the resulting diff.
"""
from __future__ import annotations

import re

# One mutation per candidate, tried in this order on the lines the patch adds. Each is (name, pattern,
# replacement): a single textual change whose meaning differs and whose syntax does not. `None` means the
# replacement is computed (off_by_one).
MUTATIONS: list[tuple[str, str, str | None]] = [
    ("eq_to_ne", r"==", "!="),
    ("ne_to_eq", r"!=", "=="),
    ("le_to_lt", r"<=", "<"),
    ("ge_to_gt", r">=", ">"),
    ("lt_to_le", r"(?<![<=!>-])<(?![<=])", "<="),
    ("gt_to_ge", r"(?<![<=!>-])>(?![>=])", ">="),
    ("and_to_or", r"&&", "||"),
    ("or_to_and", r"\|\|", "&&"),
    ("true_to_false", r"\btrue\b", "false"),
    ("false_to_true", r"\bfalse\b", "true"),
    ("some_to_none", r"\bis_some\(\)", "is_none()"),
    ("none_to_some", r"\bis_none\(\)", "is_some()"),
    ("empty_to_not", r"\bis_empty\(\)", "!is_empty()"),
    ("negate_guard", r"\bif (?!let\b|!)(?=[A-Za-z_])", "if !"),
    ("off_by_one", r"\b(\d+)\b", None),
]


def file_sections(patch: str) -> list[tuple[str, list[str]]]:
    """The patch split per file: (header, hunks). The header is every line before the first @@ of that file."""
    out: list[tuple[str, list[str]]] = []
    for part in re.split(r"(?m)^(?=diff --git )", patch):
        if not part.strip():
            continue
        lines = part.splitlines(keepends=True)
        first = next((i for i, ln in enumerate(lines) if ln.startswith("@@ ")), len(lines))
        hunks: list[str] = []
        cur: list[str] = []
        for ln in lines[first:]:
            if ln.startswith("@@ ") and cur:
                hunks.append("".join(cur))
                cur = []
            cur.append(ln)
        if cur:
            hunks.append("".join(cur))
        out.append(("".join(lines[:first]), hunks))
    return out


def single_hunk_patches(patch: str) -> list[str]:
    """One applicable patch per hunk, in order, each carrying its own file header."""
    return [header + hunk for header, hunks in file_sections(patch) for hunk in hunks]


def added_lines(patch: str) -> list[str]:
    """The lines the patch adds, without the leading +, in order."""
    return [ln[1:] for ln in patch.splitlines() if ln.startswith("+") and not ln.startswith("+++")]


def mutable(line: str) -> bool:
    """A line worth breaking: code, not a comment, a blank line or a lone brace."""
    s = line.strip()
    return bool(s) and not s.startswith(("//", "/*", "*", "#")) and s not in ("{", "}", "};", ")", ");")


def mutants_of(line: str) -> list[tuple[str, str]]:
    """(operator, mutated line) for every mutation that applies, at its first match only."""
    out = []
    for name, pattern, repl in MUTATIONS:
        m = re.search(pattern, line)
        if not m:
            continue
        new = (line[:m.start()] + str(int(m.group(1)) + 1) + line[m.end():]) if repl is None else \
              (line[:m.start()] + repl + line[m.end():])
        if new != line:
            out.append((name, new))
    return out
