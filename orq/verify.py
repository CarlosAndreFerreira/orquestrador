"""Deterministic verification. No model is asked anything here.

- gate: the repo's own checks (lint, types, visible tests);
- acceptance: tests the executor never sees, written before the work; they must FAIL on the base commit
  (otherwise they prove nothing) and PASS on the result;
- tampering: existing protected files (tests, gate) must not be modified or deleted;
- risk: size and paths of the change.
Agent-written code is executed here, so every command runs in the sandbox without network.
"""
from __future__ import annotations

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


def _run_checks(commands: list[str], cwd: Path, timeout: float, sandboxed: bool) -> Check:
    outs = []
    for c in commands:
        cmd = ["bash", "-c", c]
        if sandboxed:
            cmd = sandbox.wrap(cmd, rw=(cwd,), no_network=True)
        r = proc.run(cmd, cwd=cwd, timeout=timeout)
        outs.append(f"$ {c}\n{r.output.strip()}\n[{r.status}]")
        if not r.ok:
            return Check(False, "\n".join(outs))
    return Check(True, "\n".join(outs))


def gate(worktree: Path, commands: list[str], timeout: float = 600, sandboxed: bool = True) -> Check:
    return _run_checks(commands, worktree, timeout, sandboxed)


def acceptance(worktree: Path, tests_dir: Path, command: str, timeout: float = 600, sandboxed: bool = True) -> Check:
    """Run hidden tests on a copy of the worktree, so the executor's worktree never contains them."""
    with tempfile.TemporaryDirectory(prefix="orq-acc-") as t:
        copy = Path(t) / "ws"
        shutil.copytree(worktree, copy, ignore=shutil.ignore_patterns(".git", "__pycache__", ".agent-memory"))
        shutil.copytree(tests_dir, copy, dirs_exist_ok=True)
        return _run_checks([command], copy, timeout, sandboxed)


def acceptance_fails_on_base(repo: Path, base: str, tests_dir: Path, command: str, sandboxed: bool = True) -> Check:
    with tempfile.TemporaryDirectory(prefix="orq-base-") as t:
        wt = Path(t) / "base"
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "--detach", str(wt), base],
                       check=True, capture_output=True)
        try:
            r = acceptance(wt, tests_dir, command, sandboxed=sandboxed)
        finally:
            subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)], capture_output=True)
    return Check(not r.ok, r.output)


def probe(worktree: Path, command: str, timeout: float = 120, sandboxed: bool = True) -> Check:
    """Run a reviewer's probe on a copy of the worktree (the probe is model-written: never on the real tree)."""
    with tempfile.TemporaryDirectory(prefix="orq-probe-") as t:
        copy = Path(t) / "ws"
        shutil.copytree(worktree, copy, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        return _run_checks([command], copy, timeout, sandboxed)


def original_tests_pass(worktree: Path, base: str, files: list[str], commands: list[str], timeout: float = 600,
                        sandboxed: bool = True) -> Check:
    """Restore the base version of edited protected files in a copy and run the gate there: the new code must
    still pass the tests as they were before the agent touched them."""
    with tempfile.TemporaryDirectory(prefix="orq-orig-") as t:
        copy = Path(t) / "ws"
        shutil.copytree(worktree, copy, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        for f in files:
            old = subprocess.run(["git", "-C", str(worktree), "show", f"{base}:{f}"], capture_output=True)
            if old.returncode == 0:
                (copy / f).write_bytes(old.stdout)
        return _run_checks(commands, copy, timeout, sandboxed)


def diff_stats(worktree: Path, base: str) -> tuple[int, list[tuple[str, str]], str]:
    """(changed lines, [(status, path)], patch) of the worktree against base, including untracked files.

    The name-status list uses --no-renames: a rename shows as D old + A new. With rename detection, git reports
    only the new path, so moving tests/test_x.py out of tests/ would not look like a change to a protected file.
    It also uses -z: without it git quotes and escapes unusual paths ("tests/test_a\\303\\247ao.py"), which then
    match no protected entry.
    """
    g = ["git", "-C", str(worktree)]
    subprocess.run(g + ["add", "-A"], capture_output=True)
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
