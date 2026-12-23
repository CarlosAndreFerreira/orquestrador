"""Runs a plan: for each task, climb the ladder until the deterministic checks pass, then review and commit.

Task states: pending -> running -> passed | needs_human | failed | invalid_acceptance | unsafe_stop, or
pending -> blocked (a task it depends on did not pass, or their results could not be merged).
A task that stopped for a person ends as approved or rejected once they decide (cli.decide); an
approved task is never recorded as passed, because nothing checked it but a person.
Nothing is merged into the user's branches: each passed task is a commit on branch orq/<run>/<task>. A task with
`depends_on` starts from its dependencies' results, so its branch also holds their commits (stacked branches).
With `parallel.tasks` > 1, tasks whose dependencies have passed run at the same time, each in its own clone and
build lane (see config.py); plan order decides which ready task starts first.
"""
from __future__ import annotations

import json
import queue
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path

from orq import cloud, pi, policy, sandbox, verify
from orq.opencode import LoopDetector, OcServer, run_round
from orq.plan import Plan, Task, split_anchor
from orq.resources import MemoryManager
from orq.state import State

# The executor's way to tell orq something. orq reads it after every round and deletes it before any check, so it
# never reaches the gate, the hidden tests, the reviewer or a commit. A file works the same in every harness (Pi,
# OpenCode, Claude, agy); the final chat message does not reach orq. Seen 2026-12-07: two rounds found that a task
# superseded an existing test and said so in their final message; orq never read it and climbed the whole ladder.
NOTE_FILE = ".orq-note.md"

# Prefix of the status of a local round in which a request was cut at the model's context limit. When the checks of
# such a round fail, its outcome is "context_limit": the failure says little about the task or the model.
CONTEXT_CUT = "context_limit:"

RULES = (
    "Rules:\n"
    "- Work only inside this repository.\n"
    "- Do not delete, skip or weaken existing tests, and do not edit the gate configuration.\n"
    "- If the task deliberately changes behaviour that an existing test pins down, you may update that test "
    "minimally: keep what it checks and change only the expectation the task supersedes. Declare it in the note "
    "file. A person will confirm the change.\n"
    "- When the gate commands pass and the criteria are met, stop. Do not run the gate again and again.\n"
    "- If the task cannot be done as written (it is unclear, or it contradicts the tests in a way the rule above "
    "does not cover), stop and declare it in the note file instead of guessing.\n"
    f"Note file: only when needed, write `{NOTE_FILE}` at the repository root, one item per line:\n"
    "  TEST-CHANGED: <test name> - <why the task supersedes its old expectation>\n"
    "  BLOCKED: <what contradicts what, and the change you propose>\n"
    "orq reads and removes this file after your turn; it is never committed.\n"
)


@dataclass
class Note:
    blocked: list[str] = field(default_factory=list)
    tests: list[str] = field(default_factory=list)


def take_note(wt: Path) -> Note | None:
    """Read and delete the executor's note file. Lines without a known prefix are ignored."""
    f = wt / NOTE_FILE
    if not f.is_file() or f.is_symlink():
        f.unlink(missing_ok=True)
        return None
    text = f.read_text(errors="replace")[:20000]
    f.unlink()
    note = Note()
    for raw in text.splitlines():
        line = raw.strip().lstrip("-*").strip()
        key, _, rest = line.partition(":")
        key, rest = key.strip().upper(), rest.strip()[:500]
        if key == "BLOCKED" and rest:
            note.blocked.append(rest)
        elif key == "TEST-CHANGED" and rest:
            note.tests.append(rest)
    return note


def truncate_lines(text: str, max_chars: int = 8000) -> str:
    """Truncate text at a newline boundary without cutting mid-line."""
    if len(text) <= max_chars:
        return text
    cut = text.rfind("\n", 0, max_chars)
    if cut <= 0:
        cut = max_chars
    omitted_lines = text[cut:].count("\n")
    return text[:cut] + f"\n... (truncated, {omitted_lines} more lines)"


def worktree_handoff(wt: Path, base: str, round_status: str, reset: bool = False, max_chars: int = 8000) -> str:
    """Summarize the worktree diff and stop reason for the next round."""
    lines, pairs, patch = verify.diff_stats(wt, base)
    parts: list[str] = []
    if round_status.startswith(CONTEXT_CUT):
        round_status = round_status.removeprefix(CONTEXT_CUT)
        parts.append("In the previous round an answer was cut because the context was full. Read only the parts of "
                     "files you need, keep command output short and edit in small steps.")
    if round_status == "timeout":
        parts.append("Previous round ended by timeout; any partial edits may be incomplete or broken.")
    elif round_status.startswith("stopped:"):
        parts.append(f"Previous round was stopped ({round_status}); any partial edits may be incomplete or broken.")
    elif round_status not in ("exit:0", "ok"):
        parts.append(f"Previous round exited with `{round_status}`.")

    if reset:
        parts.append("The worktree has been reset to the base commit.")

    if not pairs:
        parts.append("Changes from previous attempt: none (0 files modified).")
    else:
        summary = ", ".join(f"{st} {p}" for st, p in pairs[:25])
        if len(pairs) > 25:
            summary += f", ... (+{len(pairs) - 25} more files)"
        label = "Previous attempt diff (before reset)" if reset else "Current worktree diff"
        parts.append(f"{label} ({lines} changed lines; files: {summary}):\n{truncate_lines(patch, max_chars)}")
    return "\n".join(parts)


def attempts_text(attempts: list[tuple[str, tuple]]) -> str:
    """One line per finished round, and a warning when the last rounds failed the same way: a repeated identical
    failure means the approach is wrong, and a fresh model given only the latest output tends to repeat it."""
    lines = [a for a, _sig in attempts[-8:]]
    same = 1
    while same < len(attempts) and attempts[-same - 1][1] == attempts[-1][1]:
        same += 1
    if same >= 2:
        lines.append(f"The last {same} rounds failed the same way: that approach does not work. Find the cause "
                     "before editing again (your code, the test, or the task itself).")
    return "\n".join(lines)


def exec_prompt(task: Task, skill: str, history: list[str], hint: str | None,
                handoff: str | None = None, attempts: list[tuple[str, tuple]] | None = None) -> str:
    parts = [f"Task: {task.goal}"]
    if task.criteria:
        parts.append("Acceptance criteria:\n" + "\n".join(f"- {c}" for c in task.criteria))
    parts.append("Check your work with:\n" + "\n".join(f"  {g}" for g in task.gate))
    if task.files:
        parts.append("Files likely involved: " + ", ".join(task.files))
        if any(split_anchor(f)[1] for f in task.files):
            parts.append("A file given as path:LINE-LINE or path::name: start there and read around it; "
                         "do not read the whole file first.")
    if skill:
        parts.append(f"If the `{skill}` skill is available, follow it.")
    parts.append(RULES)
    if handoff:
        parts.append("Worktree state:\n" + handoff)
    if attempts:
        parts.append("Attempts so far:\n" + attempts_text(attempts))
    if history:
        parts.append("Previous attempts failed. Latest result:\n" + history[-1][-3000:])
    if hint:
        parts.append("Advice from a senior reviewer:\n" + hint)
    return "\n\n".join(parts)


def failure_summary(stage: str, output: str, feedback: str) -> str:
    """What the executor is told. For hidden acceptance tests, only the names of failing tests by default,
    so the executor fixes behaviour instead of copying assertions."""
    if stage != "acceptance" or feedback == "full":
        return f"{stage} failed:\n{output[-3000:]}"
    if feedback == "none":
        return "Hidden acceptance tests failed. Re-read the criteria, especially edge cases."
    said = acceptance_messages(output)
    if said:
        # The plan author chose to tell the executor this (a script check: which mutation survived, which file is
        # missing). It is part of the specification, like a compile error naming a missing function.
        return "Hidden acceptance tests failed:\n" + "\n".join(said) + "\nRe-read the criteria."
    names = failing_test_names(output)
    if names:
        return "Hidden acceptance tests failed: " + ", ".join(names[:10]) + \
               ". Re-read the criteria, especially edge cases."
    errors = compile_errors(output)
    if errors:
        # The hidden tests call an API the code does not have (or has with another signature). The message names
        # what is missing, which is part of the specification; it holds no expected values.
        return ("Hidden acceptance tests do not compile against your code:\n" + "\n".join(errors) +
                "\nRe-read the criteria: names, signatures and types must match them exactly.")
    return "Hidden acceptance tests failed: see the criteria. Re-read the criteria, especially edge cases."


# Names of failing tests, without assertion text or expected values: unittest ("FAIL: test_x (mod.Cls.test_x)"),
# pytest ("FAILED tests/test_a.py::test_b - AssertionError ...") and cargo test ("test mod::name ... FAILED").
_TEST_NAME_RES = (re.compile(r"^(?:FAIL|ERROR): (.+?)\s*$", re.M),
                  re.compile(r"^FAILED (\S+)", re.M),
                  re.compile(r"^test (\S+) \.\.\. FAILED\s*$", re.M))
_COMPILE_ERROR_RE = re.compile(r"^error(?:\[E\d+\])?: .+$", re.M)


ACCEPTANCE_PREFIX = "ACCEPTANCE:"


def acceptance_messages(output: str, limit: int = 5, width: int = 300) -> list[str]:
    """Lines a hidden acceptance script prints for the executor, marked `ACCEPTANCE: <message>`. Opt-in: other
    output stays hidden, so expected values cannot leak by accident. A script line starting with `FAIL:` already
    reaches the executor, but only by matching the unittest name pattern, mixed with real test names; this
    prefix is the deliberate channel, and when present it is all the executor sees."""
    lines = [ln.strip()[len(ACCEPTANCE_PREFIX):].strip() for ln in output.splitlines()
             if ln.strip().startswith(ACCEPTANCE_PREFIX)]
    return [ln[:width] for ln in dict.fromkeys(ln for ln in lines if ln)][:limit]


def failing_test_names(output: str) -> list[str]:
    names: list[str] = []
    for rx in _TEST_NAME_RES:
        names += [n for n in rx.findall(output) if n not in names]
    return names


def compile_errors(output: str, limit: int = 5, width: int = 200) -> list[str]:
    """cargo/rustc error lines, without cargo's closing "could not compile" summary."""
    lines = [m.group(0).strip() for m in _COMPILE_ERROR_RE.finditer(output)]
    lines = [ln for ln in lines if not ln.startswith(("error: could not compile", "error: aborting due to"))]
    return [ln[:width] for ln in dict.fromkeys(lines)][:limit]


def acceptance_files(tests_dir: Path, max_files: int = 20, max_chars: int = 20000) -> str:
    """The hidden test files as text, for the reviewer that reads them against the requirement. They live
    outside the repository and outside the sandbox, so they have to travel in the prompt."""
    out: list[str] = []
    total = 0
    for p in sorted(tests_dir.rglob("*")):
        if len(out) >= max_files or total >= max_chars:
            break
        if not p.is_file() or p.is_symlink():
            continue
        try:
            body = p.read_text(errors="replace")[:max_chars - total]
        except OSError:
            continue
        if not body.strip():
            continue
        total += len(body)
        out.append(f"--- {p.relative_to(tests_dir).as_posix()} ---\n{body}")
    return "\n".join(out)


def test_changes_need_a_person(test_changes: str, declared: bool) -> bool:
    """After an approving review, do edits to existing tests still need a person? Yes when the reviewer found them
    to be a judgement call or a weakening, and when the executor declared them and no reviewer classified them.
    Undeclared edits without a class keep the earlier rule: the review verdict decides."""
    if test_changes in ("judgement", "weakened"):
        return True
    return test_changes == "" and declared


LOG_VERSION = 2      # version of the round and task_end records; bump it when a key changes meaning


@dataclass
class Rejection:
    """A review rejection confirmed by its probe, handed back to the executor for one more round."""
    reasons: list[str]
    probe: str

    def message(self) -> str:
        return ("An independent reviewer rejected the change, and its probe confirmed the defect.\n"
                "Reasons:\n" + "\n".join(f"- {r[:600]}" for r in self.reasons) +
                f"\nThis command must succeed after your fix:\n  {self.probe}\n"
                "Fix the defect; keep the checks passing.")


class Engine:
    def __init__(self, cfg: dict, state: State, mem: MemoryManager | None = None):
        self.cfg, self.state = cfg, state
        self.mem = mem or MemoryManager(Path(cfg["paths"]["state"]) / "memory",
                                        reserve_gib=cfg["memory"]["reserve_gib"],
                                        max_parallel=cfg["memory"]["max_parallel"],
                                        context=cfg["executor"].get("context_limit", 131072))
        self.sandboxed = bool(cfg["sandbox"]["enabled"])
        self.down: dict[str, str] = {}     # agents that reported quota/rate-limit/login errors in this run
        self._repo_lock = threading.Lock()  # parallel tasks fetch their branches into the same repo
        self._servers: set[str] = set()
        from orq import sandbox
        sandbox.configure(cfg["sandbox"])

    # ---------------------------------------------------------------- git helpers
    @staticmethod
    def git(cwd: Path, *args: str, check: bool = True) -> str:
        r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
        if check and r.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()[:300]}")
        return r.stdout.strip()

    def workspace(self, repo: Path, wt: Path, base: str, branch: str) -> None:
        """An independent clone, not a `git worktree`: a worktree's .git points into the user's repo, which the
        sandbox hides, so git would fail inside it. --no-hardlinks: no object file is shared with the user's repo.
        The clone has no remote, so nothing in the sandbox can push anywhere."""
        wt.parent.mkdir(parents=True, exist_ok=True)
        if sandbox.EXTRA["network"] == "model":
            # A clone of a local path copies every object, also those no branch reaches: the later commits, one of
            # which can be the fix. A fetch of one commit brings that commit and its ancestors, and nothing else.
            steps = [["git", "init", "--quiet", str(wt)],
                     ["git", "-C", str(wt), "fetch", "--quiet", "--no-tags", str(repo), base]]
        else:
            steps = [["git", "clone", "--quiet", "--no-hardlinks", "--no-checkout", str(repo), str(wt)],
                     ["git", "-C", str(wt), "remote", "remove", "origin"]]
        for cmd in steps:
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode:
                raise RuntimeError(f"git {cmd[1] if cmd[1] != '-C' else cmd[3]}: {r.stderr.strip()[:300]}")
        self.git(wt, "checkout", "-q", "-b", branch, base)

    def reset(self, wt: Path, base: str) -> None:
        self.git(wt, "reset", "--hard", base)
        self.git(wt, "clean", "-fdx", "-e", ".agent-memory")

    def harness_changes(self, wt: Path, base: str) -> list[tuple[str, str]]:
        """(status, path) of agent configuration that differs from base. Gitignored files count too ("A!"):
        .claude/settings.local.json and CLAUDE.local.md are usually ignored, and Claude still loads them."""
        _l, pairs, _p = verify.diff_stats(wt, base)
        changed = [(st, path) for st, path in pairs if policy.harness_path(self.cfg, path)]
        ignored = verify.ignored_files(wt, self.cfg["review"].get("harness_paths", []))
        return changed + [("A!", path) for path in ignored if policy.harness_path(self.cfg, path)]

    def restore_harness(self, run_id: str, task: Task, wt: Path, base: str) -> list[str]:
        """Put agent configuration back to the base commit (added files removed) before any agent runs in this
        clone. An executor could otherwise leave CLAUDE.md / AGENTS.md / .claude/settings.json for the advisor,
        the reviewer or the next rung, which load them as project instructions (and Claude runs project hooks).
        The change still counts as tampering in check(); this only keeps it from reaching the next agent."""
        changed = self.harness_changes(wt, base)
        for st, path in changed:
            if st == "A!":                      # gitignored: git does not track it, so just delete it
                (wt / path).unlink(missing_ok=True)
            elif st.startswith("A"):
                self.git(wt, "rm", "-q", "-f", "--", path)
            else:
                self.git(wt, "checkout", base, "--", path)
        if changed:
            self.state.event("harness_restored", run_id, task.id, outcome=",".join(p for _, p in changed)[:500])
        return [p for _, p in changed]

    # ---------------------------------------------------------------- one check of the current worktree
    def check(self, task: Task, wt: Path, base: str, declared: list[str] | tuple = (),
              evidence: list[str] | None = None) -> tuple[bool, str, str]:
        harness = [f"{st.rstrip('!')} {path}" for st, path in self.harness_changes(wt, base)]
        if harness:
            return False, "tampering", ("Agent configuration files were changed (not allowed; they were put back): "
                                        + ", ".join(harness) + ". Change only the code the task needs.")
        g = verify.gate(wt, task.gate, sandboxed=self.sandboxed)
        if not g.ok:
            return False, "gate", g.output
        if task.acceptance_dir:
            a = verify.acceptance(wt, task.acceptance_dir, task.acceptance_cmd, sandboxed=self.sandboxed,
                                  network=task.acceptance_network)
            if not a.ok:
                return False, "acceptance", a.output
        _lines, pairs, _patch = verify.diff_stats(wt, base)
        bad = policy.tampered(self.cfg, pairs)
        if bad:
            return False, "tampering", "Protected files were deleted or renamed: " + ", ".join(bad)
        edited = policy.modified_protected(self.cfg, pairs)
        if edited:
            # Run the tests as they were written, even when the executor declared the change. A declaration used
            # to switch this check off, so the agent's own claim replaced the only deterministic statement there
            # is about an edited test, and nothing but a reviewer's opinion was left. The declaration now decides
            # what the failure means, not whether it is measured: undeclared it is tampering; declared it is
            # evidence that finish() gives the reviewer and, unless the requirement forces the change, a person.
            o = verify.original_tests_pass(wt, base, edited, task.gate, sandboxed=self.sandboxed)
            if not o.ok:
                if not declared:
                    return False, "tampering", ("Protected files were changed and the code fails their original "
                                                "version: " + ", ".join(edited) + ". If the task deliberately "
                                                "changes what such a test checks, keep the change minimal and "
                                                f"declare it (TEST-CHANGED in {NOTE_FILE}); otherwise fix the "
                                                "code instead.\n" + o.output[-1500:])
                if evidence is not None:
                    evidence.append("the base version of " + ", ".join(edited) + " was restored and the gate then "
                                    "FAILED, so the new code does not satisfy those tests as they were "
                                    "written:\n" + o.output[-1500:])
        return True, "passed", ""

    def test_edits(self, wt: Path, base: str) -> list[str]:
        """Existing test lines the change edits or removes, in protected test files and in Rust inline tests.
        New tests added to an existing file do not count (agents following tdd-loop do that all the time)."""
        _l, pairs, _p = verify.diff_stats(wt, base)
        out = []
        for path in policy.modified_protected(self.cfg, pairs):
            out += verify.changed_old_lines(wt, base, path)
        return out + verify.edited_inline_tests(wt, base, pairs)

    def explain_gate(self, task: Task, wt: Path, base: str, out: str, memo: dict) -> tuple[str, bool]:
        """Gate feedback that says which failing tests passed on the base commit. The base gate runs once per task,
        only on the first gate failure that names tests (tasks that pass in round 1 never pay for it).
        Returns (message, base_is_red)."""
        names = failing_test_names(out)
        if not names:
            return f"gate failed:\n{out[-3000:]}", False
        if "base" not in memo:
            b = verify.gate_on_base(wt, base, task.gate, sandboxed=self.sandboxed)
            memo["base"] = (b.ok, failing_test_names(b.output) if not b.ok else [])
        base_ok, base_failing = memo["base"]
        if not base_ok:
            return ("The gate already fails on the base commit" +
                    (f" ({', '.join(base_failing[:10])})" if base_failing else "") +
                    ", so it cannot pass because of anything in this task.\n" + out[-2000:]), True
        old = [n for n in names if verify.exists_in_base(wt, base, n)]
        new = [n for n in names if n not in old]
        parts = ["gate failed."]
        if old:
            parts.append("These existing tests passed on the base commit and fail now: " + ", ".join(old[:10]) +
                         ". Before editing, decide which case it is: (a) your change broke behaviour they protect, "
                         "so fix the code; or (b) the task deliberately changes the behaviour they pin down, so "
                         f"update the test minimally and declare it (TEST-CHANGED in {NOTE_FILE}). Never weaken a "
                         "test just to make it pass.")
        if new:
            parts.append("New tests that fail: " + ", ".join(new[:10]) + ".")
        return "\n".join(parts) + "\n" + out[-3000:], False

    # ---------------------------------------------------------------- executors
    def real_context(self, run_id: str, task: Task, model: str) -> int:
        """Load the model and return the context to tell the harness: what Ollama gave it, at most
        executor.context_limit. A harness that believes in a larger context compacts too late, and the server cuts
        its answers. An unknown context is recorded and does not stop the round: the harness gets the setting."""
        asked = self.cfg["executor"].get("context_limit", 131072)
        error = ""
        try:
            real = self.mem.load(model)
        except (OSError, ValueError) as e:
            real, error = 0, str(e)
        if not real:
            self.state.event("context", run_id, task.id, model=model, outcome="unknown", asked=asked,
                             error=error[:300])
        elif real < asked:
            self.state.event("context", run_id, task.id, model=model, outcome="lower", asked=asked, real=real)
        return min(real or asked, asked)

    def local_round(self, run_id: str, task: Task, wt: Path, model: str, prompt: str, n: int) -> tuple[str, bool]:
        cfg = self.cfg
        harness = cfg["executor"].get("harness", "pi")
        with self.mem.slot(model) as slot:
            self.mem.ensure(model, wait_s=cfg["memory"]["wait_s"], slot=slot)
            context = self.real_context(run_id, task, model)
            root = Path(cfg["paths"]["state"]) / "runs" / run_id / "servers" / f"{task.id}-{n}"
            det = LoopDetector(
                cfg["supervisor"]["loop_repeat"],
                cfg["supervisor"]["idle_s"],
                cfg["supervisor"].get("first_edit_s", 0),
            )
            if harness == "pi":
                r = pi.run_round(
                    root,
                    model,
                    wt,
                    prompt,
                    f"{run_id}-{task.id}-{n}",
                    cfg["executor"]["round_timeout"],
                    detector=det,
                    stall_s=cfg["supervisor"].get("stall_s", 600),
                    context_limit=context,
                    output_limit=cfg["executor"].get("output_limit", 16384),
                    sandboxed=self.sandboxed,
                )
            else:
                srv = OcServer(
                    root,
                    cfg["ports"]["opencode_base"] + slot,
                    sandboxed=self.sandboxed,
                    binds=(wt,),
                    models=(model,),
                    output_limit=cfg["executor"].get("output_limit", 16384),
                    context_limit=context,
                )
                srv.start()
                with self._repo_lock:
                    self._servers.add(str(root))
                    self.state.update_run(run_id, servers=sorted(self._servers))
                try:
                    r = run_round(srv, model, wt, prompt, f"{run_id}-{task.id}-{n}",
                                  cfg["executor"]["round_timeout"], det)
                finally:
                    srv.stop()
            self.mem.learn(model)
        self.state.event("local_round", run_id, task.id, harness, model, r.tokens.get("input", 0),
                         r.tokens.get("output", 0), r.seconds, r.status, safe=r.safe, notes=r.notes,
                         context=context, context_cuts=r.context_cuts)
        return (CONTEXT_CUT if r.context_cuts else "") + r.status, r.safe

    def cloud_round(self, run_id: str, task: Task, wt: Path, step: policy.Step, prompt: str) -> tuple[str, bool]:
        r = cloud.execute(step.agent, prompt, step.model, wt, sandboxed=self.sandboxed,
                          supervisor=self.cfg["supervisor"])
        self.state.event("cloud_round", run_id, task.id, step.agent, step.model, r.tokens_in, r.tokens_out,
                         r.seconds, "ok" if r.ok else r.error, status=r.status, calls=r.calls, safe=r.safe,
                         cache_read=r.cache_read, log=r.log)
        return ("ok" if r.ok else r.error), r.safe

    def advise(self, run_id: str, task: Task, wt: Path, step: policy.Step, base: str, last: str,
               blocked: list[str] | tuple = (), attempts: list | None = None) -> dict | None:
        self.restore_harness(run_id, task, wt, base)
        _l, _p, patch = verify.diff_stats(wt, base)
        prompt = (f"A local coding model is stuck on this task. Give it short, concrete advice. You are read-only: "
                  f"do NOT run shell commands or tests (you cannot, and trying ends the call). The task, its diff and "
                  f"the latest check result are below; read repository files with your file tools only if you need "
                  f"more context.\n\n"
                  f"Task: {task.goal}\nCriteria:\n" + "\n".join(f"- {c}" for c in task.criteria) +
                  f"\n\nIts current diff:\n{patch[-12000:]}\n\nLatest check result:\n{last[-4000:]}\n" +
                  (f"\nAttempts so far:\n{attempts_text(attempts)}\n" if attempts else "") +
                  ("\nThe model stopped and says the task cannot be done as written:\n" +
                   "\n".join(f"- {b}" for b in blocked) +
                   "\nJudge that claim. Set cause to \"test\" or \"spec\" only if it is right (an existing test or "
                   "the task itself must change); \"code\" if the model should keep working.\n" if blocked else "") +
                  "\nAlso set cause: where the problem is (code, test, spec, or unclear).\n")
        tries = [(step.agent, step.model, step.effort)] + [
            (f["agent"], f.get("model", ""), f.get("effort", "")) for f in self.cfg.get("advisor_fallback", [])
            if f["agent"] != step.agent]
        for agent, model, effort in tries:
            if agent in self.down:
                continue
            if policy.searches_the_web(self.cfg, agent):
                self.state.event("advisor", run_id, task.id, agent, model, outcome="skipped:network")
                continue
            if not policy.within_budget(self.cfg, agent, self.state.calls_today(agent)):
                self.state.event("advisor", run_id, task.id, agent, model, outcome="skipped:budget")
                continue
            if agent == "openrouter" and model in ("", "auto"):
                try:
                    model = cloud.openrouter_pick(self.cfg["openrouter"]["preference"]) or ""
                except Exception as e:  # the model list is public; a failure here just skips OpenRouter
                    self.down[agent] = f"model list unavailable: {e}"[:120]
                    continue
                if not model:
                    self.down[agent] = "none of the preferred models is offered now"
                    continue
            # Read-only like the reviewer: the diff tail alone can lose file headers and the code around it.
            r = cloud.ask_json(agent, prompt, cloud.HINT_SCHEMA, model, wt, read_only_tools=True,
                               sandboxed=self.sandboxed, effort=effort)
            self.state.event("advisor", run_id, task.id, agent, model, r.tokens_in, r.tokens_out, r.seconds,
                             "ok" if r.ok and r.data else "error", error=r.error[:300], effort=effort,
                             cache_read=r.cache_read,
                             hint=str((r.data or {}).get("hint", ""))[:600], cause=(r.data or {}).get("cause", ""),
                             blocked=bool(blocked))
            if r.ok and r.data:
                return r.data
            if cloud.unavailable(r.error):
                self.down[agent] = r.error[:120]
        return None

    # ---------------------------------------------------------------- review (the police)
    def ask_reviewer(self, run_id: str, task_id: str, kind: str, prompt: str, schema: dict, cwd: Path,
                     author: str) -> tuple[str, dict | None, list[str]]:
        """Ask the first reviewer that is not of `author`'s family, is not down and is within its budget.
        Returns (who, answer, notes); answer is None when no reviewer gave one."""
        notes: list[str] = []
        for who in policy.reviewers(self.cfg, author):
            if who in self.down:
                notes.append(f"{who} skipped: unavailable earlier in this run ({self.down[who]})")
                continue
            # The reasons of a review go back to the executor. A reading of the hidden tests does not.
            if kind == "review" and policy.searches_the_web(self.cfg, who):
                notes.append(f'{who} skipped: it can search the web, and sandbox.network is "model"')
                continue
            if not policy.within_budget(self.cfg, who, self.state.calls_today(who)):
                notes.append(f"{who} skipped: daily budget used")
                continue
            model = self.cfg["review"].get("models", {}).get(who, "")
            r = cloud.ask_json(who, prompt, schema, model, cwd, read_only_tools=True, sandboxed=self.sandboxed)
            d = r.data or {}
            # The verdict alone cannot be read back: a rejection is only auditable next to the reasons given
            # for it and the probe written to demonstrate it. The prompt is not stored - it is the diff, which
            # the commit already holds - so this keeps only what the reviewer produced.
            self.state.event(kind, run_id, task_id, who, model, r.tokens_in, r.tokens_out, r.seconds,
                             d.get("verdict", "error"), error=r.error[:300], cache_read=r.cache_read,
                             reasons=[str(x)[:600] for x in (d.get("reasons") or [])][:12],
                             probe=str(d.get("probe") or "")[:2000])
            if r.ok and r.data:
                return who, r.data, notes
            notes.append(f"reviewer {who} gave no verdict: {r.error[:200]}")
            if cloud.unavailable(r.error):
                self.down[who] = r.error[:120]
        return "", None, notes

    def check_acceptance(self, run_id: str, task: Task, wt: Path, base_output: str) -> tuple[str, list[str]]:
        """The second control the plan asks for on the hidden tests: they must fail on the base commit, and a
        model of another family than the local executor must find that they test what the requirement says. A
        wrong acceptance test is as bad as wrong code, and until now nothing read it.

        The verdict never decides alone: with review.acceptance = "warn" it is recorded for a person, and with
        "block" it sends the task to a person before it spends a round. It never fails a task by itself.
        """
        mode = self.cfg["review"].get("acceptance", "warn")
        if mode == "never" or not task.acceptance_dir:
            return "not_reviewed", []
        files = acceptance_files(task.acceptance_dir)
        if not files:
            return "not_reviewed", ["the acceptance directory holds no readable file"]
        prompt = (
            "You are checking the hidden acceptance tests of a coding task, before any code is written. The "
            "executor never sees them, and orq accepts the task only when they pass, so a wrong test here is as "
            "bad as wrong code. Do NOT run shell commands or tests: you cannot, and trying ends the review.\n"
            "Answer INVALID only for a concrete defect: a test that contradicts the requirement, one that can "
            "never pass whatever the code does, or one that asserts nothing. Missing coverage is NOT a defect "
            "here, and neither is style: do not ask for more tests. Otherwise answer VALID.\n\n"
            f"Requirement: {task.goal}\nCriteria:\n" + "\n".join(f"- {c}" for c in task.criteria) +
            f"\n\nCommand that runs them: {task.acceptance_cmd}\n\nThe tests:\n{files}\n\n"
            "orq already ran them on the base commit, before the task, and they failed there as they must. "
            f"That output:\n{base_output[-4000:]}\n")
        author = self.cfg["executor"].get("primary", "")
        who, data, notes = self.ask_reviewer(run_id, task.id, "acceptance_review", prompt,
                                             cloud.ACCEPTANCE_SCHEMA, wt, author)
        if data is None:
            return "not_reviewed", notes
        verdict = data.get("verdict") if data.get("verdict") in ("VALID", "INVALID") else "not_reviewed"
        reasons = notes + list(data.get("reasons") or [])
        return verdict, (reasons + [f"judged {verdict} by {who}"] if verdict != "not_reviewed" else reasons)

    def review(self, run_id: str, task: Task, wt: Path, base: str, author: str,
               test_notes: list[str] | tuple = (),
               evidence: list[str] | tuple = ()) -> tuple[str, list[str], str, str]:
        """(verdict, reasons, test_changes, probe). probe is the reviewer's command that failed as predicted
        (only with "rejected"), so the next round can run it again. test_changes is the reviewer's class of the
        edits to existing tests ("required_by_task", "judgement", "weakened"), or "" when there were none or it
        gave no class."""
        self.restore_harness(run_id, task, wt, base)     # check() already refused such changes; defence in depth
        _l, _p, patch = verify.diff_stats(wt, base)
        # Reviewers run read-only: a reviewer that tries a shell command is blocked and agy then ends with no
        # verdict (seen 2026-12-01). orq already ran the gate and the hidden tests; the diff is in the prompt.
        # What already held the change up decides how hard the reviewer must look: with no hidden acceptance
        # tests the gate is the only check there was, and a gate can be weak (F5: 11 of 38 wrong patches passed a
        # compile-only gate). Telling the reviewer that hidden tests passed when there are none would make it
        # least careful exactly where it matters most.
        checked = ("The gate and hidden acceptance tests already passed."
                   if task.acceptance_dir else
                   "The gate passed. This task has NO hidden acceptance tests, so the gate was the only check: "
                   "judge whether the change really meets the requirement, not only whether it builds and the "
                   "visible tests are green.")
        prompt = (f"You are a read-only code reviewer. Do NOT run shell commands or tests: you cannot, and trying "
                  f"ends the review. Read repository files with your file tools if you need context; the diff is "
                  f"below. {checked}\n"
                  f"Answer SUSPECT only for a concrete defect, and then give a shell command that fails because "
                  f"of it (probe). Otherwise APPROVE.\n\nRequirement: {task.goal}\nCriteria:\n" +
                  "\n".join(f"- {c}" for c in task.criteria) +
                  ("\n\nExisting test code was changed:\n" + "\n".join(f"- {t}" for t in test_notes) +
                   "\nCheck each change and set test_changes:\n"
                   "- \"required_by_task\": the requirement itself makes the change necessary: it renames or "
                   "removes what the test uses, or it states the new behaviour the test now expects;\n"
                   "- \"judgement\": the requirement does not say so; the author decided that the old expectation "
                   "no longer holds (a person must confirm this);\n"
                   "- \"weakened\": the test now checks less than before without the requirement asking for it "
                   "(a concrete defect).\n" if test_notes else "") +
                  ("\nWhat orq already measured (a run, not an opinion):\n" +
                   "\n".join(f"- {e}" for e in evidence) +
                   "\nThe new code fails those tests as they were written. Classify the change "
                   "\"required_by_task\" only if the requirement itself states the new expectation; otherwise it "
                   "is \"judgement\" or \"weakened\".\n" if evidence else "") +
                  f"\n\nDiff against {base[:12]}:\n{patch[-20000:]}\n")
        who, data, notes = self.ask_reviewer(run_id, task.id, "review", prompt, cloud.VERDICT_SCHEMA, wt, author)
        if data is None:
            return "needs_human", notes or ["no reviewer of another family is configured"], "", ""
        reasons = notes + list(data.get("reasons") or [])
        tc = data.get("test_changes") or ""
        tc = tc if test_notes and tc in ("required_by_task", "judgement", "weakened") else ""
        if tc:
            reasons.append(f"test changes judged {tc} by {who}")
        if data["verdict"] == "APPROVE":
            return "approved", reasons + [f"approved by {who}"], tc, ""
        probe = data.get("probe")
        if probe:   # stage 2: confirm the defect by running the probe (sandboxed, no network, on a copy)
            seconds = self.cfg["review"].get("probe_timeout", 120)
            res = verify.probe(wt, probe, timeout=seconds, sandboxed=self.sandboxed)
            # The command and its output are written down, not just the outcome: F6 measured that the probe
            # confirmed 22 of the 23 suspicions the reviewers raised about correct patches, and with only
            # "confirmed" in the data there is no way to tell whether those probes tested the defect that was
            # claimed or merely failed for some other reason. The diff is already in the commit, so what is
            # kept here is the part that exists nowhere else: what the reviewer invented, and what it printed.
            self.state.event("probe", run_id, task.id, who,
                             outcome="timed_out" if res.timed_out else "could_not_run" if res.could_not_run else
                             ("confirmed" if not res.ok else "not_confirmed"),
                             probe=probe[:2000], output=res.output[-4000:], timeout_s=seconds,
                             **({"missing": res.missing} if res.could_not_run else {}))
            if res.timed_out:
                # A probe that did not finish demonstrates nothing, and on a large compiled project the usual
                # reason is that building the test binary takes longer than the limit. Rejecting on it would
                # send the executor back over a command that never ran, so an unfinished probe goes where a
                # SUSPECT with no probe already goes: to a person.
                return ("needs_human", reasons + [f"the probe did not finish in {seconds}s, so the defect is "
                        f"neither confirmed nor ruled out: {probe}", res.output[-1500:]], tc, "")
            if res.could_not_run:
                # The probe's program was not found or could not be executed (exit 126/127, "command not
                # found"). It tested nothing, so it confirms nothing: most of F6's probes were "cargo: comando
                # não encontrado", counted as confirmed (erratum: PR #23). Like an unfinished probe, it goes to
                # a person.
                what = f"{res.missing} was not found or could not be executed" if res.missing else \
                    "its program was not found or could not be executed"
                return ("needs_human", reasons + [f"the probe could not run ({what}), so the defect is neither "
                        f"confirmed nor ruled out: {probe}", res.output[-1500:]], tc, "")
            if not res.ok:
                return ("rejected", reasons + [f"probe failed as predicted: {probe}", res.output[-1500:]], tc,
                        probe)
        return "needs_human", reasons + ["SUSPECT without a confirming probe"], tc, ""

    # ---------------------------------------------------------------- one task
    def stack(self, repo: Path, wt: Path, run_id: str, task: Task) -> str:
        """Move the clone onto the results of the tasks it depends on: the first dependency's commit, with the
        others merged in. Returns the new base commit (diffs, review, resets and handoffs are measured from it,
        so each task is judged only on its own change). Raises RuntimeError if the results do not merge."""
        shas = []
        for dep in task.depends_on:
            ref = f"refs/heads/orq/{run_id}/{dep}"
            self.git(wt, "fetch", "--quiet", "--no-tags", str(repo), ref)
            shas.append(self.git(wt, "rev-parse", "FETCH_HEAD"))
        self.git(wt, "reset", "--hard", "--quiet", shas[0])
        for dep, sha in zip(task.depends_on[1:], shas[1:], strict=True):
            r = subprocess.run(["git", "-C", str(wt), "merge", "--no-edit", "--quiet", "-m",
                                f"orq: {task.id}: start from {', '.join(task.depends_on)}", sha],
                               capture_output=True, text=True)
            if r.returncode:
                self.git(wt, "merge", "--abort", check=False)
                raise RuntimeError(f"the result of {dep} does not merge with the others: "
                                   f"{(r.stdout + r.stderr).strip()[:300]}")
        return self.git(wt, "rev-parse", "HEAD")

    def run_task(self, run_id: str, plan: Plan, task: Task, repo: Path, base: str) -> str:
        """Run one task and log a task_end event with its outcome, for `orq stats` and later decision rules."""
        t0, status = time.monotonic(), "crashed"
        try:
            status = self._run_task(run_id, plan, task, repo, base)
            return status
        finally:
            rs = [json.loads(e["detail"]) for e in self.state.events(run_id)
                  if e["task_id"] == task.id and e["kind"] == "round"]
            d = self.task_detail(run_id, task.id)
            self.state.event("task_end", run_id, task.id, seconds=round(time.monotonic() - t0, 1),
                             outcome=status, v=LOG_VERSION, rounds=len(rs),
                             cloud_calls=self.state.cloud_calls(run_id, task.id),
                             escalated=any(r.get("step", 0) > 0 for r in rs), review=d.get("review", ""),
                             risk=d.get("risk", ""), stage=d.get("stage", ""))

    def task_detail(self, run_id: str, task_id: str) -> dict:
        return next((t["detail"] for t in self.state.tasks(run_id) if t["task_id"] == task_id), {})

    def log_round(self, run_id: str, task: Task, wt: Path, base: str, n: int, i: int, step, author: str,
                  round_status: str, stage: str, out: str, attempts: list, timing: tuple[float, float],
                  review: str = "") -> None:
        """One record per executor round with the features a decision rule could use (stable keys; v=2 added
        the outcome "context_limit" and `check`).
        seconds is the executor's time only (as in the older local_round events); check_seconds is the gate,
        hidden tests and probe. review is the verdict when the checks passed ("" when they did not).
        outcome is the check that failed, or "passed"; a failed round in which a request was cut at the context
        limit is "context_limit" instead, and `check` still says which check failed."""
        names = tuple(failing_test_names(out)) if stage in ("gate", "acceptance") else ()
        sig = (stage, names)
        lines, pairs, _ = verify.diff_stats(wt, base)
        ex = next((e for e in reversed(self.state.events(run_id))
                   if e["task_id"] == task.id and e["kind"] in ("local_round", "cloud_round")), None)
        self.state.event(
            "round", run_id, task.id, step.agent, author, ex["tokens_in"] if ex else 0, ex["tokens_out"] if ex else 0,
            seconds=round(timing[0], 2),
            outcome="context_limit" if stage != "passed" and round_status.startswith(CONTEXT_CUT) else stage,
            check=stage,
            v=LOG_VERSION, n=n, step=i, step_kind=step.kind, fresh=step.fresh, with_hint=step.with_hint,
            status=round_status, check_seconds=round(timing[1], 2), review=review,
            repeated=stage != "passed" and bool(attempts) and attempts[-1][1] == sig,
            failing=list(names[:10]), diff_lines=lines, diff_files=len(pairs),
            languages=sorted({Path(p).suffix for _, p in pairs if Path(p).suffix}),
            goal_chars=len(task.goal), criteria=len(task.criteria), gate=len(task.gate),
            acceptance=task.acceptance_dir is not None, files=len(task.files), depends_on=len(task.depends_on))

    def _run_task(self, run_id: str, plan: Plan, task: Task, repo: Path, base: str) -> str:
        st, cfg = self.state, self.cfg
        branch = f"orq/{run_id}/{task.id}"
        wt = Path(cfg["paths"]["state"]) / "runs" / run_id / "worktrees" / task.id
        self.workspace(repo, wt, base, branch)
        if task.depends_on:
            try:
                base = self.stack(repo, wt, run_id, task)
            except RuntimeError as e:
                st.set_task(run_id, task.id, "blocked", depends_on=task.depends_on, reason=str(e))
                self.cleanup(repo, wt)
                return "blocked"
        acc_verdict, acc_reasons = "not_reviewed", []
        if task.acceptance_dir:
            # Checked in the clone: a merged base exists only there.
            c = verify.acceptance_fails_on_base(wt, base, task.acceptance_dir, task.acceptance_cmd, self.sandboxed,
                                                 network=task.acceptance_network)
            if c.could_not_run:
                # Failing on the base proves something only if the tests ran. A runner that is not on the
                # sandbox's PATH fails every test on every commit, so this stops before any round.
                why = f"{c.missing or 'its program'} was not found or could not be executed"
                st.set_task(run_id, task.id, "needs_human", stage="acceptance_could_not_run",
                            reason=f"the acceptance command could not run on the base commit ({why}), so the "
                                   f"hidden tests prove nothing yet: {task.acceptance_cmd}\n{c.output[-1200:]}")
                self.cleanup(repo, wt)
                return "needs_human"
            if not c.ok:
                st.set_task(run_id, task.id, "invalid_acceptance", reason="acceptance tests pass on the base commit")
                self.cleanup(repo, wt)
                return "invalid_acceptance"
            acc_verdict, acc_reasons = self.check_acceptance(run_id, task, wt, c.output)
            if acc_verdict == "INVALID" and cfg["review"].get("acceptance") == "block":
                st.set_task(run_id, task.id, "needs_human", stage="acceptance_review",
                            acceptance_review=acc_verdict, acceptance_review_reasons=acc_reasons,
                            reason="a reviewer of another family doubts the hidden tests: "
                                   + "; ".join(acc_reasons)[:1400])
                self.cleanup(repo, wt)
                return "needs_human"
        st.set_task(run_id, task.id, "running", branch=branch, worktree=str(wt), base=base,
                    depends_on=task.depends_on, acceptance_review=acc_verdict,
                    acceptance_review_reasons=acc_reasons)
        history, hint, handoff, author, escalated, n = [], None, None, None, False, 0
        last_handoff = None
        attempts: list[tuple[str, tuple]] = []   # (line for the prompt, failure signature)
        declared: list[str] = []                  # tests the executor says the task supersedes (TEST-CHANGED)
        memo: dict = {}                           # base gate result, computed at most once
        rejected: Rejection | None = None         # the last review rejection confirmed by its probe
        retries = cfg["review"].get("retry_rejected", 1)
        skill = cfg["skills"].get("execute", "")
        feedback = cfg.get("acceptance_feedback", "summary")
        steps = policy.ladder(cfg)
        advisor_step = next((s for s in steps if s.kind == "advisor"), None)
        for i, step in enumerate(steps):
            if step.kind == "advisor":
                if history:
                    adv = self.advise(run_id, task, wt, step, base, history[-1], attempts=attempts)
                    hint = (adv or {}).get("hint")
                    if adv and adv.get("restart"):
                        if last_handoff is not None:
                            handoff = worktree_handoff(wt, base, last_handoff, reset=True)
                            last_handoff = None
                        self.reset(wt, base)
                        declared = []
                continue
            if step.with_hint and not hint:
                continue
            if step.fresh:
                if last_handoff is not None:
                    handoff = worktree_handoff(wt, base, last_handoff, reset=True)
                self.reset(wt, base)
                declared = []
            escalated = escalated or i > 0
            for _ in range(step.rounds):
                n += 1
                self.restore_harness(run_id, task, wt, base)
                (wt / NOTE_FILE).unlink(missing_ok=True)
                prompt = exec_prompt(task, skill, history, hint if step.with_hint else None, handoff=handoff,
                                     attempts=attempts)
                t_round = time.monotonic()
                if step.kind == "local":
                    round_status, safe = self.local_round(run_id, task, wt, step.model, prompt, n)
                    if not safe:
                        st.set_task(run_id, task.id, "unsafe_stop", reason="the agent did not stop cleanly")
                        raise RuntimeError(f"task {task.id}: round {n} did not stop cleanly; run aborted")
                else:
                    round_status, safe = self.cloud_round(run_id, task, wt, step, prompt)
                    if not safe:
                        st.set_task(run_id, task.id, "unsafe_stop", reason=f"{step.agent} did not stop cleanly")
                        raise RuntimeError(f"task {task.id}: cloud round {n} did not stop cleanly; run aborted")
                t_exec = time.monotonic()
                author = step.model if step.kind == "local" else step.agent
                note = take_note(wt)
                if note:
                    st.event("note", run_id, task.id, author, outcome="blocked" if note.blocked else "tests",
                             blocked=note.blocked, tests=note.tests)
                    if note.tests:
                        declared = note.tests
                evidence: list[str] = []
                ok, stage, out = self.check(task, wt, base, declared, evidence)
                st.event("check", run_id, task.id, outcome=stage)
                if ok and rejected:
                    # The reviewer's probe failed on the rejected code. Run it again first: if it still fails,
                    # the defect is still there, and no reviewer call is spent to find that out.
                    res = verify.probe(wt, rejected.probe, timeout=cfg["review"].get("probe_timeout", 120),
                                       sandboxed=self.sandboxed)
                    st.event("probe", run_id, task.id, outcome="timed_out" if res.timed_out else
                             "could_not_run" if res.could_not_run else
                             ("still_fails" if not res.ok else "passes"),
                             **({"missing": res.missing} if res.could_not_run else {}))
                    if not res.ok and not res.timed_out and not res.could_not_run:
                        # Out of time, or a program not found, says nothing about the fix. Let the reviewer look
                        # instead of failing the round over a command that never ran.
                        ok, stage, out = False, "review", res.output
                timing = (t_exec - t_round, time.monotonic() - t_exec)
                if not ok:
                    self.log_round(run_id, task, wt, base, n, i, step, author, round_status, stage, out,
                                   attempts, timing)
                if ok:      # a BLOCKED claim with a passing check is ignored: the work is done
                    done = self.finish(run_id, plan, task, wt, repo, base, author, escalated, declared,
                                       rejected_before=rejected is not None, retry=retries > 0,
                                       evidence=evidence)
                    # Logged after the review: checks that passed but a reviewer rejected are not a success.
                    review = "rejected" if not isinstance(done, str) else self.task_detail(run_id, task.id).get(
                        "review", "")
                    self.log_round(run_id, task, wt, base, n, i, step, author, round_status, "passed", out,
                                   attempts, timing, review=review)
                    if isinstance(done, str):
                        return done
                    rejected, retries = done, retries - 1
                    stage, msg = "review", done.message()
                    st.event("review_retry", run_id, task.id, author, outcome="rejected")
                elif stage == "review":
                    msg = (f"The reviewer's probe still fails:\n  {rejected.probe}\n{out[-1500:]}\n"
                           f"Earlier review:\n{rejected.message()}")
                elif stage == "gate":
                    msg, base_red = self.explain_gate(task, wt, base, out, memo)
                    if base_red:    # red baseline: no executor can fix this (tdd-loop: stop and report)
                        self.keep_branch(run_id, plan, task, wt, repo, author, "base_red", msg)
                        st.set_task(run_id, task.id, "needs_human", author=author, stage="base_red",
                                    reason=msg[:1500])
                        self.cleanup(repo, wt, keep=True)
                        return "needs_human"
                else:
                    msg = failure_summary(stage, out, feedback)
                history.append(msg)
                names = tuple(failing_test_names(out)) if stage in ("gate", "acceptance") else ()
                attempts.append((f"- round {n} ({author}, {round_status}): {stage} failed" +
                                 (f": {', '.join(names[:5])}" if names else ""), (stage, names)))
                if stage != "review" and note and note.blocked and self.confirm_blocked(
                        run_id, task, wt, step, advisor_step, base, msg, note.blocked, attempts):
                    reason = "; ".join(note.blocked)
                    self.keep_branch(run_id, plan, task, wt, repo, author, "blocked", reason)
                    st.set_task(run_id, task.id, "needs_human", author=author, stage="blocked",
                                reason=reason[:1500], last=msg[-1500:])
                    self.cleanup(repo, wt, keep=True)
                    return "needs_human"
                last_handoff = round_status
                handoff = worktree_handoff(wt, base, round_status, reset=False)
        st.set_task(run_id, task.id, "failed", author=author, last=history[-1][-1500:] if history else "",
                    **({"review": "rejected", "reasons": rejected.reasons} if rejected else {}))
        self.cleanup(repo, wt, keep=True)
        return "failed"

    def confirm_blocked(self, run_id, task, wt, step, advisor_step, base, last, blocked, attempts) -> bool:
        """Should a BLOCKED claim stop the ladder? From a cloud rung, yes: it is the strongest executor and the
        claim is the answer the rules ask for. From a local rung, only if the advisor agrees that an existing test
        or the task itself must change; a weak model must not be able to give up early on a merely hard task."""
        if step.kind == "cloud":
            return True
        if advisor_step is None:
            return False
        adv = self.advise(run_id, task, wt, advisor_step, base, last, blocked=blocked, attempts=attempts)
        return bool(adv) and adv.get("cause") in ("test", "spec")

    def fetch_branch(self, repo: Path, wt: Path, branch: str) -> None:
        with self._repo_lock:
            self.git(repo, "fetch", "--quiet", "--no-tags", str(wt), f"{branch}:{branch}")

    def keep_branch(self, run_id, plan, task, wt, repo, author, stage, reason) -> None:
        """Commit the work of a task that stopped for a person (blocked, base_red) and fetch its branch into the
        repo, like a finished task: the report names that branch, and the person decides from it."""
        self.git(wt, "add", "-A", "--", ".", *verify.NOT_A_CHANGE)
        self.git(wt, "commit", "-q", "--allow-empty", "-m",
                 f"orq: {task.id}: stopped ({stage}), needs a person",
                 "-m", f"Plan: {plan.title}\nAuthor model: {author}\nStage: {stage}\n\n{reason[:1500]}")
        branch = f"orq/{run_id}/{task.id}"
        self.fetch_branch(repo, wt, branch)

    def finish(self, run_id, plan, task, wt, repo, base, author, escalated, declared=(),
               rejected_before: bool = False, retry: bool = False,
               evidence: list[str] | tuple = ()) -> str | Rejection:
        """Review (if needed), commit and record a task whose checks passed. With retry, a rejection confirmed by
        its probe is returned instead of failing the task, so the caller can give it to the executor; a task that
        was rejected before is always reviewed again, whatever its risk."""
        lines, pairs, _ = verify.diff_stats(wt, base)
        level = policy.risk(self.cfg, lines, [p for _, p in pairs])
        edits = self.test_edits(wt, base)
        notes = ([f"declared by the executor: {d}" for d in declared] +
                 [f"edited existing test code: {e}" for e in edits[:20]])
        verdict, reasons, tc = "not_reviewed", [], ""
        if (policy.needs_review(self.cfg, level, escalated, task.acceptance_dir is not None)
                or edits or rejected_before or evidence):
            verdict, reasons, tc, probe = self.review(run_id, task, wt, base, author,
                                                      test_notes=notes if edits else (), evidence=evidence)
            if verdict == "rejected" and retry:
                return Rejection(reasons, probe)
        status = {"approved": "passed", "not_reviewed": "passed", "rejected": "failed"}.get(verdict, "needs_human")
        if (edits or evidence) and status == "passed" and test_changes_need_a_person(tc, bool(declared)):
            # The old expectation was dropped on someone's judgement, not because the requirement says so: a
            # specification decision, so a person confirms it (AQP tdd-loop: "If a test is wrong, say why and ask").
            # Changes the requirement itself forces (an API rename, a stated new result) only need the reviewer.
            status = "needs_human"
            reasons = reasons + ["existing tests changed on purpose; confirm:"] + notes + list(evidence)
        elif declared and not edits:
            reasons = reasons + ["TEST-CHANGED was declared but no existing test code changed: ignored"]
        if status != "failed":
            self.git(wt, "add", "-A", "--", ".", *verify.NOT_A_CHANGE)
            self.git(wt, "commit", "-q", "--allow-empty", "-m", f"orq: {task.id}: {task.goal.splitlines()[0][:60]}",
                     "-m", f"Plan: {plan.title}\nAuthor model: {author}\nRisk: {level}\nReview: {verdict}" +
                     (f"\nDepends on: {', '.join(task.depends_on)}" if task.depends_on else "") +
                     ("\nTests changed on purpose:\n" + "\n".join(f"- {d}" for d in declared)
                      if declared and edits else ""))
            branch = f"orq/{run_id}/{task.id}"
            self.fetch_branch(repo, wt, branch)
        self.state.set_task(run_id, task.id, status, author=author, risk=level, review=verdict, reasons=reasons,
                            lines=lines, test_edits=edits[:20], declared=list(declared), test_changes=tc,
                            original_tests_failed=bool(evidence))
        self.cleanup(repo, wt, keep=status == "failed")
        return status

    def review_branch(self, repo: Path, base: str, head: str, task: Task, author: str,
                      run_checks: bool = True) -> dict:
        """Review work done outside a run (by hand, or finished by hand after a failed task) with the same
        reviewer, family rule and probe as a run, plus the gate and hidden tests if the task has them."""
        base_sha, head_sha = (self.git(repo, "rev-parse", "--verify", f"{r}^{{commit}}") for r in (base, head))
        review_id = "review-" + time.strftime("%Y%m%d-%H%M%S")
        wt = Path(self.cfg["paths"]["state"]) / "reviews" / review_id
        cloud.TRANSCRIPTS = wt.with_name(f"{review_id}.transcripts")
        self.workspace(repo, wt, head_sha, f"orq-review/{task.id}")
        try:
            out: dict = {"review_id": review_id, "base": base_sha[:12], "head": head_sha[:12], "author": author}
            evidence: list[str] = []
            if run_checks:
                # Test edits made outside orq are a person's decision: they go to the reviewer (below) instead of
                # failing the original-test check, which guards against executors.
                ok, stage, msg = self.check(task, wt, base_sha, declared=("change made outside orq",),
                                            evidence=evidence)
                out["checks"] = "passed" if ok else f"{stage} failed"
                if not ok:
                    out["check_output"] = msg[-2000:]
            edits = self.test_edits(wt, base_sha)
            verdict, reasons, tc, _probe = self.review(review_id, task, wt, base_sha, author,
                                               test_notes=[f"edited existing test code: {e}" for e in edits[:20]],
                                               evidence=evidence)
            out.update(verdict=verdict, reasons=reasons, test_edits=edits[:20], test_changes=tc,
                       original_tests_failed=bool(evidence))
            return out
        finally:
            self.cleanup(repo, wt)

    def cleanup(self, repo: Path, wt: Path, keep: bool = False) -> None:
        """Remove the task clone. A failed task keeps its clone for inspection (path in `orq status`)."""
        if not keep:
            shutil.rmtree(wt, ignore_errors=True)

    # ---------------------------------------------------------------- whole plan
    def lanes(self, n: int) -> list[dict[str, str]]:
        """Build-lane variables for `n` parallel tasks. Lane 0 is the configured value; lane k > 0 appends
        "-lane<k>", starting as a reflink copy of lane 0 (copy-on-write: instant on btrfs/XFS) or else empty."""
        base_env = sandbox.EXTRA["env"]
        out: list[dict[str, str]] = [{}]
        for k in range(1, n):
            env = {}
            for var in self.cfg["parallel"]["lane_env"]:
                if var not in base_env:
                    continue
                src = Path(base_env[var])
                dst = Path(f"{src}-lane{k}")
                if not dst.exists():
                    ok = src.is_dir() and subprocess.run(["cp", "-a", "--reflink=always", str(src), str(dst)],
                                                         capture_output=True).returncode == 0
                    if not ok:
                        shutil.rmtree(dst, ignore_errors=True)
                        dst.mkdir(parents=True, exist_ok=True)
                env[var] = str(dst)
            out.append(env)
        return out

    def run(self, run_id: str, plan: Plan, repo: Path) -> dict:
        base = self.git(repo, "rev-parse", plan.base)
        from orq import sandbox
        sandbox.hide(t.acceptance_dir for t in plan.tasks)
        cloud.TRANSCRIPTS = Path(self.cfg["paths"]["state"]) / "runs" / run_id / "transcripts"
        self.state.update_run(run_id, status="running")
        for t in plan.tasks:
            self.state.set_task(run_id, t.id, "pending")
        n = max(1, min(self.cfg["parallel"]["tasks"], self.cfg["memory"]["max_parallel"], len(plan.tasks)))
        results: dict = {}
        status = "done"
        try:
            lanes = queue.Queue()
            for env in self.lanes(n):
                lanes.put(env)

            def one(t: Task) -> str:
                env = lanes.get()
                try:
                    with sandbox.lane(env, rw=tuple(env.values())):
                        return self.run_task(run_id, plan, t, repo, base)
                finally:
                    lanes.put(env)

            pending, running = list(plan.tasks), {}
            with ThreadPoolExecutor(max_workers=n) as pool:
                while pending or running:
                    for t in list(pending):
                        # A task that builds on another is run only on a passed result: needs_human, failed or
                        # blocked dependencies would make it fail for a reason it cannot fix, at the cost of a
                        # whole ladder.
                        unmet = [f"{d} ({results[d]})" for d in t.depends_on if d in results
                                 and results[d] != "passed"]
                        if unmet:
                            self.state.set_task(run_id, t.id, "blocked", depends_on=t.depends_on,
                                                reason="depends on " + ", ".join(unmet))
                            results[t.id] = "blocked"
                            pending.remove(t)
                        elif (status == "done" and len(running) < n
                              and all(results.get(d) == "passed" for d in t.depends_on)):
                            running[pool.submit(one, t)] = t
                            pending.remove(t)
                    if not running:
                        break               # after a crash: the tasks not started stay pending
                    done, _ = wait(running, return_when=FIRST_COMPLETED)
                    for f in done:
                        t = running.pop(f)
                        try:
                            results[t.id] = f.result()
                        except Exception as e:      # stop starting tasks; let the running ones finish
                            status, results["error"] = "crashed", f"{t.id}: {e!r}"[:500]
                            results[t.id] = "crashed"
        except Exception as e:
            status, results["error"] = "crashed", repr(e)[:500]
        finally:
            if self.cfg["memory"]["release_after_run"]:
                self.mem.release_idle()
        # The reason was computed above and used to be returned to _work, which drops it: a run
        # could only say `crashed`. It is now kept on the run and printed in the report.
        report = render_report(self.state, run_id, plan, base, results.get("error"))
        self.state.update_run(run_id, status=status, ended=time.time(), report=report,
                              error=results.get("error"))
        return results

def render_report(state: State, run_id: str, plan: Plan, base: str, error: str | None = None) -> str:
    lines = [f"# orq run {run_id}: {plan.title}", "", f"Base: `{base[:12]}`", "",
             "| Task | Status | Author | Risk | Review | Starts from | Branch |", "|---|---|---|---|---|---|---|"]
    order = {t.id: i for i, t in enumerate(plan.tasks)}       # plan order, not the order of the last update
    for t in sorted(state.tasks(run_id), key=lambda t: order.get(t["task_id"], len(order))):
        d = t["detail"]
        start = ", ".join(d["depends_on"]) if d.get("depends_on") else "base"
        lines.append(f"| {t['task_id']} | {t['status']} | {t['author'] or ''} | {d.get('risk', '')} | "
                     f"{d.get('review', '')} | {start} | `{t['branch'] or ''}` |")
    doubted = [t["task_id"] for t in state.tasks(run_id) if t["detail"].get("acceptance_review") == "INVALID"]
    if doubted:
        lines += ["", "A reviewer of another family doubts the hidden tests of: " + ", ".join(doubted) +
                      ". `orq status` has the reasons; read them before you merge."]
    if error:
        lines += ["", "## The run did not finish", "", f"`{error}`", "",
                  "A task still shown as pending was never started; one shown as running was in flight when"
                  " the run stopped, so its branch holds whatever the agent had written by then."]
    ev = state.events(run_id)
    tin, tout = sum(e["tokens_in"] for e in ev), sum(e["tokens_out"] for e in ev)
    cloud_kinds = ("advisor", "cloud_round", "review", "acceptance_review")
    lines += ["", f"Events: {len(ev)}. Tokens in/out: {tin}/{tout}. "
                  f"Cloud calls: {sum(e['kind'] in cloud_kinds for e in ev)}."]
    return "\n".join(lines)
