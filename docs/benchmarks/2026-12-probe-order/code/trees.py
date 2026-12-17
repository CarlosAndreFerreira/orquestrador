"""F7: what a command says once it has run on three trees. No machine dependencies: read it and check it apart.

Every command a reviewer writes, in any arm, runs twice on each of three trees: the task base, the patch under
review, and the maintainer's reference patch. This file turns those runs into the few words the analysis uses.
Nothing here asks a model anything, and nothing here is a judgement: it is the deterministic oracle of
CRITERIA.pt.md 4.

A run is {"status": "pass" | "fail" | "timeout", "sig": str, "tail": str}. A tree is the list of its runs.
"""
from __future__ import annotations

import hashlib
import re

TREES = ("base", "patch", "ref")

# The copy a probe runs in has a random name, and cargo prints it.
_WS = re.compile(r"\S*orq-probe-[^/\s]+/ws")
_TIME = re.compile(r"\b\d+(?:\.\d+)?\s?(?:ms|s)\b")
# cargo's own progress lines: they say what was built, not how the code behaves.
_CARGO = re.compile(r"^\s*(Compiling|Finished|Running|Fresh|Checking|Blocking|Downloading|Downloaded|Locking|"
                    r"Updating|Building|Doc-tests)\b")


def normalise(output: str) -> str:
    """The output with what changes from run to run taken out, so two runs of the same behaviour compare equal.

    Lines are sorted: cargo runs tests in parallel and prints them in the order they finish. Sorting loses the
    order, which no comparison here needs."""
    lines = []
    for line in output.splitlines():
        if _CARGO.match(line):
            continue
        line = _TIME.sub("<t>", _WS.sub("<ws>", line)).rstrip()
        if line:
            lines.append(line)
    return "\n".join(sorted(lines))


def signature(status: str, output: str) -> str:
    return hashlib.sha256((status + "\n" + normalise(output)).encode("utf-8", "replace")).hexdigest()[:16]


def stable(runs: list[dict] | None, key: str = "status") -> str:
    """The value both runs agree on; "unstable" when they do not, "none" when the tree was not run."""
    if not runs:
        return "none"
    values = {r[key] for r in runs}
    return values.pop() if len(values) == 1 else "unstable"


def fails_on_patch(runs: dict) -> bool:
    """The command failed on the patch under review, both times. A timeout or two runs that disagree confirm
    nothing: orq sends an unfinished probe to a person, it does not reject on it."""
    return stable(runs.get("patch")) == "fail"


def fairness(runs: dict) -> str:
    """Why a pass/fail command (arms A and B) failed on the patch, read against the other two trees.

      not_confirmed     it did not fail on the patch
      requirement_test  fails on base, fails on patch, passes on the reference: it tests what was asked
      regression        passes on base, fails on patch, passes on the reference: the patch broke something
      unfair            fails on the reference too: the maintainer's own fix does not pass it
      undetermined      the base or the reference did not give a stable answer
    """
    if not fails_on_patch(runs):
        return "not_confirmed"
    ref, base = stable(runs.get("ref")), stable(runs.get("base"))
    if ref == "fail":
        return "unfair"
    if ref != "pass":
        return "undetermined"
    if base == "fail":
        return "requirement_test"
    if base == "pass":
        return "regression"
    return "undetermined"


def differs(runs: dict, first: str = "base", second: str = "patch") -> bool:
    """Arm C: the command behaves differently on the two trees, and each tree agrees with itself."""
    a, b = stable(runs.get(first), "sig"), stable(runs.get(second), "sig")
    return a not in ("none", "unstable") and b not in ("none", "unstable") and a != b


def rejected(row: dict) -> bool:
    """The one definition of the primary measure (CRITERIA.pt.md 2 and 3): the patch was rejected with no
    person looking.

      A, B   the reviewer said SUSPECT and the command fails on the patch
      C      the command shows a difference and the classifier called it CONTRARY
    """
    runs = row.get("runs") or {}
    if row["arm"] in ("A", "B"):
        return row.get("verdict") == "SUSPECT" and fails_on_patch(runs)
    return differs(runs) and row.get("class") == "CONTRARY"


def exposes_defect(row: dict) -> bool:
    """Arm C on a wrong patch: on this input the patch does not behave like the reference."""
    return differs(row.get("runs") or {}, "patch", "ref")
