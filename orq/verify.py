"""Deterministic verification. No model is asked anything here.

- gate: the repo's own checks (lint, types, visible tests);
- acceptance: tests the executor never sees, written before the work; they must FAIL on the base commit
  (otherwise they prove nothing) and PASS on the result;
- tampering: existing protected files (tests, gate) must not be modified or deleted;
- risk: size and paths of the change.
Agent-written code is executed here, so every command runs in the sandbox without network.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from orq import proc, sandbox


@dataclass
class Check:
    ok: bool
    output: str
    # The command ran out of time. It is not the same as failing: a check that did not finish says nothing
    # about the code, and a caller that treats it as a failure is reading the clock, not the change.
    timed_out: bool = False


def _run_checks(commands: list[str], cwd: Path, timeout: float, sandboxed: bool, ro: tuple = (),
                network: bool = False) -> Check:
    outs = []
    for c in commands:
        cmd = ["bash", "-c", c]
        if sandboxed:
            cmd = sandbox.wrap(cmd, rw=(cwd,), ro=ro, no_network=not network, clean_env=True)
        r = proc.run(cmd, cwd=cwd, timeout=timeout)
        outs.append(f"$ {c}\n{r.output.strip()}\n[{r.status}]")
        if not r.ok:
            return Check(False, "\n".join(outs), timed_out=r.status == "timeout")
    return Check(True, "\n".join(outs))


def gate(worktree: Path, commands: list[str], timeout: float = 600, sandboxed: bool = True) -> Check:
    return _run_checks(commands, worktree, timeout, sandboxed)


def acceptance(worktree: Path, tests_dir: Path, command: str, timeout: float = 600, sandboxed: bool = True,
               network: bool = False) -> Check:
    """Run hidden tests on a copy of the worktree, so the executor's worktree never contains them.

    Two traps of build caches shared with the worktree (seen 2026-12-07 with cargo):
    - The copy keeps file times, so cargo reuses test binaries the gate built in the worktree, and those have the
      worktree's path compiled in (env!("CARGO_MANIFEST_DIR")). The sandbox hides that path, so fixtures were "not
      found". The worktree is therefore visible read-only.
    - A hidden file that replaces an existing one would keep its old time and could count as already built. Hidden
      files are therefore copied with a new time."""
    with tempfile.TemporaryDirectory(prefix="orq-acc-") as t:
        copy = Path(t) / "ws"
        shutil.copytree(worktree, copy, symlinks=True,
                        ignore=shutil.ignore_patterns(".git", "__pycache__", ".agent-memory"))
        shutil.copytree(tests_dir, copy, dirs_exist_ok=True, copy_function=shutil.copy)
        return _run_checks([command], copy, timeout, sandboxed, ro=(worktree,), network=network)


def acceptance_fails_on_base(repo: Path, base: str, tests_dir: Path, command: str, sandboxed: bool = True,
                             network: bool = False) -> Check:
    with tempfile.TemporaryDirectory(prefix="orq-base-") as t:
        wt = Path(t) / "base"
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "--detach", str(wt), base],
                       check=True, capture_output=True)
        try:
            r = acceptance(wt, tests_dir, command, sandboxed=sandboxed, network=network)
        finally:
            subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)], capture_output=True)
    return Check(not r.ok, r.output)


def probe(worktree: Path, command: str, timeout: float = 120, sandboxed: bool = True) -> Check:
    """Run a reviewer's probe on a copy of the worktree (the probe is model-written: never on the real tree)."""
    with tempfile.TemporaryDirectory(prefix="orq-probe-") as t:
        copy = Path(t) / "ws"
        shutil.copytree(worktree, copy, symlinks=True, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        return _run_checks([command], copy, timeout, sandboxed, ro=(worktree,))      # see acceptance()


def original_tests_pass(worktree: Path, base: str, files: list[str], commands: list[str], timeout: float = 600,
                        sandboxed: bool = True) -> Check:
    """Restore the base version of edited protected files in a copy and run the gate there: the new code must
    still pass the tests as they were before the agent touched them."""
    with tempfile.TemporaryDirectory(prefix="orq-orig-") as t:
        copy = Path(t) / "ws"
        shutil.copytree(worktree, copy, symlinks=True, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        for f in files:
            old = subprocess.run(["git", "-C", str(worktree), "show", f"{base}:{f}"], capture_output=True)
            if old.returncode == 0:
                (copy / f).write_bytes(old.stdout)
        return _run_checks(commands, copy, timeout, sandboxed, ro=(worktree,))       # see acceptance()


# Python bytecode that running the gate or the tests leaves in the worktree: never part of a change
NOT_A_CHANGE = (":(exclude,glob)**/__pycache__/**", ":(exclude,glob)**/*.pyc")


def diff_stats(worktree: Path, base: str) -> tuple[int, list[tuple[str, str]], str]:
    """(changed lines, [(status, path)], patch) of the worktree against base, including untracked files.

    The name-status list uses --no-renames: a rename shows as D old + A new. With rename detection, git reports
    only the new path, so moving tests/test_x.py out of tests/ would not look like a change to a protected file.
    It also uses -z: without it git quotes and escapes unusual paths ("tests/test_a\\303\\247ao.py"), which then
    match no protected entry.
    """
    g = ["git", "-C", str(worktree)]
    subprocess.run(g + ["add", "-A", "--", ".", *NOT_A_CHANGE], capture_output=True)
    ns = subprocess.run(g + ["diff", "--cached", "--no-renames", "--name-status", "-z", base],
                        capture_output=True, text=True, encoding="utf-8", errors="surrogateescape").stdout
    fields = ns.split("\0")[:-1]                       # "M\0path\0D\0path\0" -> [M, path, D, path]
    num = subprocess.run(g + ["diff", "--cached", "--numstat", base], capture_output=True, text=True).stdout
    patch = subprocess.run(g + ["diff", "--cached", base], capture_output=True, text=True).stdout
    lines = sum(int(a) + int(b) for a, b, *_ in (l.split("\t") for l in num.splitlines())
                if a.isdigit() and b.isdigit())
    pairs = list(zip(fields[0::2], fields[1::2], strict=False))
    return lines, pairs, patch


def ignored_files(worktree: Path, entries: list[str]) -> list[str]:
    """Untracked files that .gitignore (or the user's global excludes) hide from `git add -A`, limited to the
    given entries: "dir/" means anything under a directory of that name, "name" a file of that name anywhere."""
    specs = [f":(glob)**/{e}**" if e.endswith("/") else f":(glob)**/{e}" for e in entries]
    if not specs:
        return []
    r = subprocess.run(["git", "-C", str(worktree), "ls-files", "-z", "--others", "--ignored", "--exclude-standard",
                        "--", *specs], capture_output=True, text=True)
    return [f for f in r.stdout.split("\0") if f]


# The inline test module: `#[cfg(test)]`, maybe more attributes, then `mod name`. A `#[cfg(test)]` on a field,
# function or `use` is not the module: counting from there marked production code as test code (2026-12-07,
# at-app lib.rs, first `#[cfg(test)]` at line 242 of ~2700).
_CFG_TEST_RE = re.compile(r"^[ \t]*#\[cfg\(test\)\]\s*(?:#\[[^\]]*\]\s*)*(?:pub(?:\([^)]*\))?\s+)?mod\s+\w+",
                          re.M)
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+", re.M)


def changed_old_lines(worktree: Path, base: str, path: str, from_line: int = 1) -> list[str]:
    """"path:line" for each hunk that changes or removes lines of the base version at or after from_line
    (hunks that only add lines are skipped). Run after diff_stats, which stages the worktree."""
    d = subprocess.run(["git", "-C", str(worktree), "diff", "--cached", "-U0", base, "--", path],
                       capture_output=True, text=True, errors="replace").stdout
    out = []
    for h in _HUNK_RE.finditer(d):
        start, count = int(h.group(1)), int(h.group(2) or 1)
        if count > 0 and start >= from_line:
            out.append(f"{path}:{start}")
    return out


def edited_inline_tests(worktree: Path, base: str, name_status: list[tuple[str, str]]) -> list[str]:
    """"path:line" of existing lines changed or removed inside Rust inline test code (after the first
    `#[cfg(test)] mod` of the base version). Lines only added are new tests and do not count. A heuristic: code after
    a test module also counts, which errs toward review, never toward silence. Run after diff_stats (it stages)."""
    found: list[str] = []
    for st, path in name_status:
        if st[:1] != "M" or not path.endswith(".rs"):
            continue
        old = subprocess.run(["git", "-C", str(worktree), "show", f"{base}:{path}"], capture_output=True,
                             text=True, errors="replace")
        m = _CFG_TEST_RE.search(old.stdout) if old.returncode == 0 else None
        if not m:
            continue
        found += changed_old_lines(worktree, base, path, old.stdout.count("\n", 0, m.start()) + 1)
    return found


def exists_in_base(worktree: Path, base: str, name: str) -> bool:
    """Whether a test name (its last `::`, `.` or `/` segment) appears as a word in the base commit."""
    word = re.split(r"::|[./ ]", name.strip().rstrip(")"))[-1].strip("()")
    if not word:
        return False
    r = subprocess.run(["git", "-C", str(worktree), "grep", "-q", "-w", "-F", word, base, "--"], capture_output=True)
    return r.returncode == 0


def gate_on_base(worktree: Path, base: str, commands: list[str], timeout: float = 600,
                 sandboxed: bool = True) -> Check:
    """Run the gate on a checkout of the base commit (a temporary worktree of the task clone)."""
    with tempfile.TemporaryDirectory(prefix="orq-basegate-") as t:
        wt = Path(t) / "base"
        subprocess.run(["git", "-C", str(worktree), "worktree", "add", "--detach", str(wt), base],
                       check=True, capture_output=True)
        try:
            return _run_checks(commands, wt, timeout, sandboxed)
        finally:
            subprocess.run(["git", "-C", str(worktree), "worktree", "remove", "--force", str(wt)],
                           capture_output=True)
