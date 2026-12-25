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
import shlex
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
    # The command could not run at all: its program was not found or could not be executed (see
    # `could_not_run`). That is not a failure of the code either. On 2026-12-19, cargo was missing from the PATH
    # of runs started as systemd units, and most of F6's probes printed "cargo: comando não encontrado" and were
    # counted as confirmed rejections (erratum: PR #23). `missing` names the program when the output does. A
    # cargo test target that does not exist counts too: cargo exits 101, as it does for a failing test, but it
    # ran none.
    could_not_run: bool = False
    missing: str = ""


# The shell's own line for a program it did not find, in English and Portuguese (LANG is passed to the sandbox):
# "bash: line 1: cargo: command not found", "bash: linha 1: cargo: comando não encontrado", "sh: 1: cargo: not
# found". Anchored on the shell's prefix, so a test that prints such text by itself does not match.
_NOT_FOUND_RE = re.compile(r"^(?:ba)?sh: (?:(?:line|linha) \d+: |\d+: )?(\S+): "
                           r"(?:command not found|comando não encontrado|not found)\s*$", re.M)
# Cargo's own line for a `--test` it does not know: "error: no test target named `x`." (older) or "... in default-run
# packages", and "no test target matches pattern `x*`". F9: two hidden tests for a crate with `autotests = false`
# never ran on any commit, and that passed the "must fail on base" control as if they had failed.
_NO_TARGET_RE = re.compile(r"^error: no test target (?:named|matches pattern) `([^`\n]+)`", re.M)
# rustup's own line for a component or a toolchain that is not there. It exits 1, as a failing check does. F8,
# ruff-15443: `rustfmt --check` "confirmed" a defect in a correct patch that way, and the task went up the whole ladder.
_RUSTUP_RE = re.compile(r"^error: (?:'([^'\n]+)' is not installed for the toolchain '[^'\n]+'"
                        r"|toolchain '([^'\n]+)' is not installed)", re.M)
_RUST_PROGRAMS = {"cargo", "rustc", "rustfmt", "rustdoc"}
_SHELLS = {"sh", "bash", "dash", "zsh", "ksh", "fish"}
_SYSTEM_BIN = ("/bin/", "/usr/bin/", "/usr/local/bin/")
# Standard error sent away from the output: `2>/dev/null`, `&>log`, `>log 2>&1`. Not `2>&1` alone.
_STDERR_HIDDEN_RE = re.compile(r"(?:2|&)>>?\s*[^\s&>]|>\s*[^\s&>]+\s+2>&1")
# The dynamic loader stops a program before its first line, with exit 127 and the program's own name.
_LOADER_RE = re.compile(r"^\S+: (?:error while loading shared libraries|symbol lookup error): ", re.M)
# Programs that run the next word as the program: `timeout 600 cargo test` runs cargo.
_WRAPPERS = {"timeout", "env", "nice", "nohup", "exec", "command", "time", "stdbuf", "ionice"}
_SHELL_WORDS = {"if", "then", "else", "elif", "fi", "for", "while", "until", "do", "done", "case", "esac", "in",
                "function", "select", "time", "!", "{", "}", "[[", "]]"}


def programs(command: str, until_path_changes: bool = False) -> list[str]:
    """The programs a shell command line runs, as far as it can be read without running it: the first word of
    each part between `&&`, `||`, `;`, `|` and newlines, after any `VAR=value`. Words with a `/` (a script in the
    repository or the acceptance directory), shell keywords and words with expansions or quotes are left out:
    they are not looked up on PATH, or cannot be known in advance. With until_path_changes, reading stops at
    anything that can change PATH for what follows (`source`/`.` such as a virtualenv's activate, `export`,
    `PATH=...`), since what runs after it is looked up on a PATH that only exists then."""
    command = re.sub(r"\d*[<>]&(?:\d+|-)|&>>?", " > ", command)   # 2>&1, >&2, &>file: redirections, not `&`
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=";&|()")
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:              # unbalanced quotes: take the first word, which is still the program
        tokens = command.split()[:1]
    out, first, wrapped = [], True, False
    for tok in tokens:
        if tok and set(tok) <= set(";&|()\n"):
            first = True
            continue
        if not first:
            continue
        if until_path_changes and (tok.startswith("PATH=") or tok in ("source", ".", "export", "eval")):
            break
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok) or tok[0] in "<>" or re.match(r"^\d+[<>]", tok):
            continue                # VAR=value or a redirection before the program
        if wrapped and (tok.startswith("-") or re.fullmatch(r"\d+(?:\.\d+)?[smhd]?", tok)):
            continue                # a wrapper's options and duration: `timeout -k 5 600 cargo`
        first = False
        if tok in _SHELL_WORDS:
            first = tok not in ("in", "case", "for", "select", "function")   # `if cargo test` runs cargo
            continue
        if "/" in tok or any(ch in tok for ch in "$`'\"\\*?[]{}<>~"):
            continue
        out.append(tok)
        if tok in _WRAPPERS:
            first, wrapped = True, True     # the wrapper is a program too, and so is what it runs
        else:
            wrapped = False
    return list(dict.fromkeys(out))


def missing_test_target(command: str, output: str) -> str:
    """The test target cargo did not find, or "". Only one the command itself asks for with `--test`: a test that
    prints cargo's message is not cargo saying it."""
    if "cargo" not in programs(command):
        return ""
    for m in _NO_TARGET_RE.finditer(output):
        if re.search(rf"--test[= ]\s*['\"]?{re.escape(m.group(1))}(?![\w*-])", command):
            return m.group(1)
    return ""


def _target_of_a_new_crate(target: str, tests_dir: Path, base: Path) -> bool:
    """Whether the hidden file of a test target belongs to a crate that the base commit does not have. Then the task
    is to write the crate, and cargo not knowing the target is how these tests must fail there."""
    files = [*tests_dir.rglob(f"tests/{target}.rs"), *tests_dir.rglob(f"tests/{target}/main.rs")]
    crates = [f.parents[1 if f.name == f"{target}.rs" else 2].relative_to(tests_dir) for f in files]
    return bool(crates) and not any((root / c / "Cargo.toml").exists() for c in crates for root in (base, tests_dir))


def missing_rust_part(command: str, output: str) -> str:
    """The Rust component or toolchain that rustup says is not installed, or "". Only one the command itself needs:
    `cargo fmt` needs cargo-fmt."""
    own = programs(command)
    for m in _RUSTUP_RE.finditer(output):
        part, toolchain = m.groups()
        if toolchain and _RUST_PROGRAMS & set(own):
            return f"Rust toolchain `{toolchain}`"
        if part and (part in own or "cargo" in own and part.startswith("cargo-") and
                     re.search(rf"\bcargo(?:\s+[+-]\S+)*\s+{re.escape(part[6:])}(?![\w-])", command)):
            return part
    return ""


def _did_not_start(command: str, output: str) -> bool:
    """Whether an exit 126/127 means that a program did not start. A program can use those codes itself: in F8 the
    `env` of coreutils-6377 ran, showed the defect the reviewer had predicted, and exited 126. When a program does not
    start, the one that tried to start it says so, with its own name first: a shell (`bash: line 1: x: ...`, or the
    script it reads, `./run.sh: line 3: x: ...`), a program of the command or a wrapper that a script calls
    (`timeout: failed to run command ...`). Only the name is read, because the rest is in the user's language. The
    dynamic loader is the exception: it speaks with the name of the program. In doubt (no output, or errors sent
    elsewhere) the answer is yes: a person looks, and no patch is rejected for it."""
    if not output.strip() or _STDERR_HIDDEN_RE.search(command) or _LOADER_RE.search(output):
        return True
    own = set(programs(command))
    for line in output.splitlines():
        m = re.match(r"(\S+): (\S+ \d+: )?", line)
        if not m:
            continue
        who = m.group(1)
        for d in _SYSTEM_BIN:
            who = who.removeprefix(d)
        # `cargo run --bin env` prints `env: ...` too: a wrapper's bare name counts only if the command does not say it
        wrapper = who in _WRAPPERS and (m.group(1) != who or not re.search(rf"\b{re.escape(who)}\b", command))
        if who in _SHELLS or who in own or wrapper or m.group(2):
            return True
    return False


def could_not_run(command: str, status: str, output: str) -> tuple[bool, str]:
    """(True, program) when a check's command did not run rather than ran and failed. Exit 126 (found, not
    executable) and 127 (not found) are what the shell returns for that, unless the program ran and chose that code
    (see `_did_not_start`). The shell's not-found line also counts, but only for a program the command itself names: a
    pipe (`cargo test | tail`) or `|| exit 1` hides the 127. So does rustup's line for a component or a toolchain that
    is not installed. Last, a `--test` target that cargo does not know: the program ran and no test did."""
    said = [m.group(1) for m in _NOT_FOUND_RE.finditer(output)]
    own = programs(command)
    named = next((p for p in said if p in own), "")
    if status.startswith("error:") or status in ("exit:126", "exit:127") and _did_not_start(command, output):
        return True, named or (said[0] if said else (own[0] if own else ""))
    if named:
        return True, named
    if part := missing_rust_part(command, output):
        return True, part
    target = missing_test_target(command, output)
    return (True, f"cargo test target `{target}`") if target else (False, "")


def _run_checks(commands: list[str], cwd: Path, timeout: float, sandboxed: bool, ro: tuple = (),
                network: bool = False, rw: tuple = (), at: Path | None = None) -> Check:
    """at: the path where the commands find cwd (sandbox only)."""
    outs = []
    for c in commands:
        cmd = ["bash", "-c", c]
        if sandboxed:
            cmd = sandbox.wrap(cmd, rw=(cwd, *rw), ro=ro, no_network=not network, clean_env=True,
                               instead=((at, cwd),) if at else ())
        r = proc.run(cmd, cwd=at if sandboxed and at else cwd, timeout=timeout)
        outs.append(f"$ {c}\n{r.output.strip()}\n[{r.status}]")
        if not r.ok:
            cnr, missing = could_not_run(c, r.status, r.output) if r.status != "timeout" else (False, "")
            return Check(False, "\n".join(outs), timed_out=r.status == "timeout", could_not_run=cnr,
                         missing=missing)
    return Check(True, "\n".join(outs))


def gate(worktree: Path, commands: list[str], timeout: float = 600, sandboxed: bool = True) -> Check:
    return _run_checks(commands, worktree, timeout, sandboxed)


def acceptance(worktree: Path, tests_dir: Path, command: str, timeout: float = 600, sandboxed: bool = True,
               network: bool = False) -> Check:
    """Run hidden tests on a copy of the worktree, so the executor's worktree never contains them.

    Two traps of build caches shared with the worktree (seen 2026-12-07 with cargo):
    - The copy keeps file times, so cargo reuses test binaries the gate built in the worktree, and those have the
      worktree's path compiled in (env!("CARGO_MANIFEST_DIR")). The sandbox hides that path, so fixtures were "not
      found". The copy is therefore mounted at the worktree's path. (Until 2026-12-22 the worktree itself was visible
      there, and a binary that was not built again read the agent's fixture, not the hidden one.)
    - A hidden file that replaces an existing one would keep its old time and could count as already built. Hidden
      files are therefore copied with a new time.

    With a build directory of their own (sandbox.acceptance_rw), the binaries in it come from an earlier copy, whose
    path is gone. On 2026-12-22 the correct fix of 4 ruff tasks was refused for that. Every file then gets a new time,
    so the workspace is built again at the path of this copy; its dependencies are not."""
    own_build = bool(sandbox.EXTRA["acceptance_rw"])
    with tempfile.TemporaryDirectory(prefix="orq-acc-") as t:
        copy = Path(t) / "ws"
        shutil.copytree(worktree, copy, symlinks=True, copy_function=shutil.copy if own_build else shutil.copy2,
                        ignore=shutil.ignore_patterns(".git", "__pycache__", ".agent-memory"))
        shutil.copytree(tests_dir, copy, dirs_exist_ok=True, copy_function=shutil.copy)
        # sandbox.acceptance_rw is bound here and nowhere else: a build directory for the hidden tests, so that no
        # agent finds a compiled one in the build directory it shares with the gate.
        return _run_checks([command], copy, timeout, sandboxed, network=network, rw=sandbox.EXTRA["acceptance_rw"],
                           at=Path(worktree).resolve())


def acceptance_fails_on_base(repo: Path, base: str, tests_dir: Path, command: str, sandboxed: bool = True,
                             network: bool = False) -> Check:
    with tempfile.TemporaryDirectory(prefix="orq-base-") as t:
        wt = Path(t) / "base"
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "--detach", str(wt), base],
                       check=True, capture_output=True)
        try:
            r = acceptance(wt, tests_dir, command, sandboxed=sandboxed, network=network)
            target = missing_test_target(command, r.output) if r.could_not_run else ""
            if target and _target_of_a_new_crate(target, Path(tests_dir), wt):
                return Check(True, r.output)
        finally:
            subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)], capture_output=True)
    if r.could_not_run:
        # A command that did not run failed for no reason the tests know about: it passes nothing, including
        # this control. ok is False and the caller reads why. (A timeout still counts as failing: a hidden test
        # for a hang is meant to hang on the base.)
        return Check(False, r.output, could_not_run=True, missing=r.missing)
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


def preflight(commands: list[str], cwd: Path | None = None, sandboxed: bool = True) -> tuple[list[str], str]:
    """(missing programs, PATH) for the programs these commands run, looked up the way a check will run them:
    inside the sandbox, with its clean environment and its PATH. The sandbox inherits PATH from the process that
    started orq, and a systemd unit, an MCP client or a desktop app may start it without ~/.cargo/bin. Call
    sandbox.configure first: `sandbox.ro` and `sandbox.env` decide what the sandbox can see."""
    progs = list(dict.fromkeys(p for c in commands for p in programs(c, until_path_changes=True)))
    script = ('for p in "$@"; do command -v -- "$p" >/dev/null 2>&1 || printf "MISSING:%s\\n" "$p"; done; '
              'printf "PATH=%s\\n" "$PATH"')
    cwd = Path(cwd).resolve() if cwd else None
    cmd = ["bash", "-c", script, "orq-preflight", *progs]
    if sandboxed:
        cmd = sandbox.wrap(cmd, ro=(cwd,) if cwd else (), no_network=True, clean_env=True)
    r = proc.run(cmd, cwd=cwd, timeout=60)
    if not r.ok:
        raise RuntimeError(f"preflight could not run ({r.status}): {r.output.strip()[-500:]}")
    lines = r.output.splitlines()
    missing = [ln.removeprefix("MISSING:") for ln in lines if ln.startswith("MISSING:")]
    path = next((ln.removeprefix("PATH=") for ln in reversed(lines) if ln.startswith("PATH=")), "")
    return missing, path


def preflight_message(missing: list[str], path: str) -> str:
    return (f"not found inside the sandbox: {', '.join(missing)}. PATH there: {path or '(empty)'}. "
            "The sandbox inherits PATH from the process that started orq (a systemd unit, an MCP client or a "
            "desktop app may have a shorter one). Start orq with that program on PATH, or set PATH in "
            "sandbox.env and bind its directory in sandbox.ro.")


def plan_commands(tasks) -> list[str]:
    """Every gate and acceptance command of a plan's tasks."""
    return [c for t in tasks for c in [*t.gate, *([t.acceptance_cmd] if t.acceptance_cmd else [])]]
