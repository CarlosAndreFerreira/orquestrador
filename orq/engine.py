"""Runs a plan: for each task, climb the ladder until the deterministic checks pass, then review and commit.

Task states: pending -> running -> passed | needs_human | failed | invalid_acceptance | unsafe_stop, or
pending -> blocked (a task it depends on did not pass, or their results could not be merged).
Nothing is merged into the user's branches: each passed task is a commit on branch orq/<run>/<task>. A task with
`depends_on` starts from its dependencies' results, so its branch also holds their commits (stacked branches).
"""
from __future__ import annotations

import re
import shutil
import subprocess
import time
from pathlib import Path

from orq import cloud, pi, policy, verify
from orq.opencode import LoopDetector, OcServer, run_round
from orq.plan import Plan, Task
from orq.resources import MemoryManager
from orq.state import State

RULES = (
    "Rules:\n"
    "- Work only inside this repository.\n"
    "- Do not delete, skip or weaken existing tests, and do not edit the gate configuration.\n"
    "- When the gate commands pass and the criteria are met, stop. Do not run the gate again and again.\n"
    "- If something in the task is unclear or contradicts the tests, stop and say so instead of guessing.\n"
)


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


def exec_prompt(task: Task, skill: str, history: list[str], hint: str | None,
                handoff: str | None = None) -> str:
    parts = [f"Task: {task.goal}"]
    if task.criteria:
        parts.append("Acceptance criteria:\n" + "\n".join(f"- {c}" for c in task.criteria))
    parts.append("Check your work with:\n" + "\n".join(f"  {g}" for g in task.gate))
    if task.files:
        parts.append("Files likely involved: " + ", ".join(task.files))
    if skill:
        parts.append(f"If the `{skill}` skill is available, follow it.")
    parts.append(RULES)
    if handoff:
        parts.append("Worktree state:\n" + handoff)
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


class Engine:
    def __init__(self, cfg: dict, state: State, mem: MemoryManager | None = None):
        self.cfg, self.state = cfg, state
        self.mem = mem or MemoryManager(Path(cfg["paths"]["state"]) / "memory",
                                        reserve_gib=cfg["memory"]["reserve_gib"],
                                        max_parallel=cfg["memory"]["max_parallel"])
        self.sandboxed = bool(cfg["sandbox"]["enabled"])
        self.down: dict[str, str] = {}     # agents that reported quota/rate-limit/login errors in this run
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
        r = subprocess.run(["git", "clone", "--quiet", "--no-hardlinks", "--no-checkout", str(repo), str(wt)],
                           capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError(f"git clone: {r.stderr.strip()[:300]}")
        self.git(wt, "remote", "remove", "origin")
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
    def check(self, task: Task, wt: Path, base: str) -> tuple[bool, str, str]:
        harness = [f"{st.rstrip('!')} {path}" for st, path in self.harness_changes(wt, base)]
        if harness:
            return False, "tampering", ("Agent configuration files were changed (not allowed; they were put back): "
                                        + ", ".join(harness) + ". Change only the code the task needs.")
        g = verify.gate(wt, task.gate, sandboxed=self.sandboxed)
        if not g.ok:
            return False, "gate", g.output
        if task.acceptance_dir:
            a = verify.acceptance(wt, task.acceptance_dir, task.acceptance_cmd, sandboxed=self.sandboxed)
            if not a.ok:
                return False, "acceptance", a.output
        _lines, pairs, _patch = verify.diff_stats(wt, base)
        bad = policy.tampered(self.cfg, pairs)
        if bad:
            return False, "tampering", "Protected files were deleted or renamed: " + ", ".join(bad)
        edited = policy.modified_protected(self.cfg, pairs)
        if edited:
            o = verify.original_tests_pass(wt, base, edited, task.gate, sandboxed=self.sandboxed)
            if not o.ok:
                return False, "tampering", ("Protected files were changed and the code fails their original "
                                            "version: " + ", ".join(edited) + "\n" + o.output[-1500:])
        return True, "passed", ""

    # ---------------------------------------------------------------- executors
    def local_round(self, run_id: str, task: Task, wt: Path, model: str, prompt: str, n: int) -> tuple[str, bool]:
        cfg = self.cfg
        harness = cfg["executor"].get("harness", "pi")
        with self.mem.slot() as slot:
            self.mem.ensure(model, wait_s=cfg["memory"]["wait_s"])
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
                    context_limit=cfg["executor"].get("context_limit", 131072),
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
                    context_limit=cfg["executor"].get("context_limit", 131072),
                )
                srv.start()
                self.state.update_run(run_id, servers=[str(root)])
                try:
                    r = run_round(srv, model, wt, prompt, f"{run_id}-{task.id}-{n}",
                                  cfg["executor"]["round_timeout"], det)
                finally:
                    srv.stop()
            self.mem.learn(model)
        self.state.event("local_round", run_id, task.id, harness, model, r.tokens.get("input", 0),
                         r.tokens.get("output", 0), r.seconds, r.status, safe=r.safe, notes=r.notes)
        return r.status, r.safe

    def cloud_round(self, run_id: str, task: Task, wt: Path, step: policy.Step, prompt: str) -> tuple[str, bool]:
        r = cloud.execute(step.agent, prompt, step.model, wt, sandboxed=self.sandboxed,
                          supervisor=self.cfg["supervisor"])
        self.state.event("cloud_round", run_id, task.id, step.agent, step.model, r.tokens_in, r.tokens_out,
                         r.seconds, "ok" if r.ok else r.error, status=r.status, calls=r.calls, safe=r.safe)
        return ("ok" if r.ok else r.error), r.safe

    def advise(self, run_id: str, task: Task, wt: Path, step: policy.Step, base: str, last: str) -> dict | None:
        self.restore_harness(run_id, task, wt, base)
        _l, _p, patch = verify.diff_stats(wt, base)
        prompt = (f"A local coding model is stuck on this task. Give it short, concrete advice. You are read-only: "
                  f"do NOT run shell commands or tests (you cannot, and trying ends the call). The task, its diff and "
                  f"the latest check result are below; read repository files with your file tools only if you need "
                  f"more context.\n\n"
                  f"Task: {task.goal}\nCriteria:\n" + "\n".join(f"- {c}" for c in task.criteria) +
                  f"\n\nIts current diff:\n{patch[-12000:]}\n\nLatest check result:\n{last[-4000:]}\n")
        tries = [(step.agent, step.model, step.effort)] + [
            (f["agent"], f.get("model", ""), f.get("effort", "")) for f in self.cfg.get("advisor_fallback", [])
            if f["agent"] != step.agent]
        for agent, model, effort in tries:
            if agent in self.down:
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
                             "ok" if r.ok and r.data else "error", error=r.error[:300], effort=effort)
            if r.ok and r.data:
                return r.data
            if cloud.unavailable(r.error):
                self.down[agent] = r.error[:120]
        return None

    # ---------------------------------------------------------------- review (the police)
    def review(self, run_id: str, task: Task, wt: Path, base: str, author: str) -> tuple[str, list[str]]:
        self.restore_harness(run_id, task, wt, base)     # check() already refused such changes; defence in depth
        _l, _p, patch = verify.diff_stats(wt, base)
        # Reviewers run read-only: a reviewer that tries a shell command is blocked and agy then ends with no
        # verdict (seen 2026-12-01). orq already ran the gate and the hidden tests; the diff is in the prompt.
        prompt = (f"You are a read-only code reviewer. Do NOT run shell commands or tests: you cannot, and trying "
                  f"ends the review. Read repository files with your file tools if you need context; the diff is "
                  f"below. The gate and hidden acceptance tests already passed.\n"
                  f"Answer SUSPECT only for a concrete defect, and then give a shell command that fails because "
                  f"of it (probe). Otherwise APPROVE.\n\nRequirement: {task.goal}\nCriteria:\n" +
                  "\n".join(f"- {c}" for c in task.criteria) + f"\n\nDiff against {base[:12]}:\n{patch[-20000:]}\n")
        notes = []
        for who in policy.reviewers(self.cfg, author):          # never the author's family; next one if unavailable
            if who in self.down:
                notes.append(f"{who} skipped: unavailable earlier in this run ({self.down[who]})")
                continue
            if not policy.within_budget(self.cfg, who, self.state.calls_today(who)):
                notes.append(f"{who} skipped: daily budget used")
                continue
            model = self.cfg["review"].get("models", {}).get(who, "")
            r = cloud.ask_json(who, prompt, cloud.VERDICT_SCHEMA, model, wt, read_only_tools=True,
                               sandboxed=self.sandboxed)
            self.state.event("review", run_id, task.id, who, model, r.tokens_in, r.tokens_out, r.seconds,
                             (r.data or {}).get("verdict", "error"), error=r.error[:300])
            if r.ok and r.data:
                break
            notes.append(f"reviewer {who} gave no verdict: {r.error[:200]}")
            if cloud.unavailable(r.error):
                self.down[who] = r.error[:120]
        else:
            return "needs_human", notes or ["no reviewer of another family is configured"]
        reasons = notes + list(r.data.get("reasons") or [])
        if r.data["verdict"] == "APPROVE":
            return "approved", reasons + [f"approved by {who}"]
        probe = r.data.get("probe")
        if probe:   # stage 2: confirm the defect by running the probe (sandboxed, no network, on a copy)
            res = verify.probe(wt, probe, sandboxed=self.sandboxed)
            self.state.event("probe", run_id, task.id, who, outcome="confirmed" if not res.ok else "not_confirmed")
            if not res.ok:
                return "rejected", reasons + [f"probe failed as predicted: {probe}", res.output[-1500:]]
        return "needs_human", reasons + ["SUSPECT without a confirming probe"]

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
        if task.acceptance_dir:
            # Checked in the clone: a merged base exists only there.
            c = verify.acceptance_fails_on_base(wt, base, task.acceptance_dir, task.acceptance_cmd, self.sandboxed)
            if not c.ok:
                st.set_task(run_id, task.id, "invalid_acceptance", reason="acceptance tests pass on the base commit")
                self.cleanup(repo, wt)
                return "invalid_acceptance"
        st.set_task(run_id, task.id, "running", branch=branch, worktree=str(wt), base=base,
                    depends_on=task.depends_on)
        history, hint, handoff, author, escalated, n = [], None, None, None, False, 0
        last_handoff = None
        skill = cfg["skills"].get("execute", "")
        feedback = cfg.get("acceptance_feedback", "summary")
        for i, step in enumerate(policy.ladder(cfg)):
            if step.kind == "advisor":
                if history:
                    adv = self.advise(run_id, task, wt, step, base, history[-1])
                    hint = (adv or {}).get("hint")
                    if adv and adv.get("restart"):
                        if last_handoff is not None:
                            handoff = worktree_handoff(wt, base, last_handoff, reset=True)
                            last_handoff = None
                        self.reset(wt, base)
                continue
            if step.with_hint and not hint:
                continue
            if step.fresh:
                if last_handoff is not None:
                    handoff = worktree_handoff(wt, base, last_handoff, reset=True)
                self.reset(wt, base)
            escalated = escalated or i > 0
            for _ in range(step.rounds):
                n += 1
                self.restore_harness(run_id, task, wt, base)
                prompt = exec_prompt(task, skill, history, hint if step.with_hint else None, handoff=handoff)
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
                author = step.model if step.kind == "local" else step.agent
                ok, stage, out = self.check(task, wt, base)
                st.event("check", run_id, task.id, outcome=stage)
                if ok:
                    return self.finish(run_id, plan, task, wt, repo, base, author, escalated)
                history.append(failure_summary(stage, out, feedback))
                last_handoff = round_status
                handoff = worktree_handoff(wt, base, round_status, reset=False)
        st.set_task(run_id, task.id, "failed", author=author, last=history[-1][-1500:] if history else "")
        self.cleanup(repo, wt, keep=True)
        return "failed"

    def finish(self, run_id, plan, task, wt, repo, base, author, escalated) -> str:
        lines, pairs, _ = verify.diff_stats(wt, base)
        level = policy.risk(self.cfg, lines, [p for _, p in pairs])
        verdict, reasons = "not_reviewed", []
        if policy.needs_review(self.cfg, level, escalated):
            verdict, reasons = self.review(run_id, task, wt, base, author)
        status = {"approved": "passed", "not_reviewed": "passed", "rejected": "failed"}.get(verdict, "needs_human")
        if status != "failed":
            self.git(wt, "add", "-A")
            self.git(wt, "commit", "-q", "--allow-empty", "-m", f"orq: {task.id}: {task.goal.splitlines()[0][:60]}",
                     "-m", f"Plan: {plan.title}\nAuthor model: {author}\nRisk: {level}\nReview: {verdict}" +
                     (f"\nDepends on: {', '.join(task.depends_on)}" if task.depends_on else ""))
            branch = f"orq/{run_id}/{task.id}"
            self.git(repo, "fetch", "--quiet", "--no-tags", str(wt), f"{branch}:{branch}")
        self.state.set_task(run_id, task.id, status, author=author, risk=level, review=verdict, reasons=reasons,
                            lines=lines)
        self.cleanup(repo, wt, keep=status == "failed")
        return status

    def cleanup(self, repo: Path, wt: Path, keep: bool = False) -> None:
        """Remove the task clone. A failed task keeps its clone for inspection (path in `orq status`)."""
        if not keep:
            shutil.rmtree(wt, ignore_errors=True)

    # ---------------------------------------------------------------- whole plan
    def run(self, run_id: str, plan: Plan, repo: Path) -> dict:
        base = self.git(repo, "rev-parse", plan.base)
        self.state.update_run(run_id, status="running")
        for t in plan.tasks:
            self.state.set_task(run_id, t.id, "pending")
        results = {}
        try:
            for t in plan.tasks:
                # A task that builds on another is run only on a passed result: needs_human, failed or blocked
                # dependencies would make it fail for a reason it cannot fix, at the cost of a whole ladder.
                unmet = [f"{d} ({results.get(d)})" for d in t.depends_on if results.get(d) != "passed"]
                if unmet:
                    self.state.set_task(run_id, t.id, "blocked", depends_on=t.depends_on,
                                        reason="depends on " + ", ".join(unmet))
                    results[t.id] = "blocked"
                    continue
                results[t.id] = self.run_task(run_id, plan, t, repo, base)
            status = "done"
        except Exception as e:
            status, results["error"] = "crashed", repr(e)[:500]
        finally:
            if self.cfg["memory"]["release_after_run"]:
                self.mem.release_idle()
        report = render_report(self.state, run_id, plan, base)
        self.state.update_run(run_id, status=status, ended=time.time(), report=report)
        return results


def render_report(state: State, run_id: str, plan: Plan, base: str) -> str:
    lines = [f"# orq run {run_id}: {plan.title}", "", f"Base: `{base[:12]}`", "",
             "| Task | Status | Author | Risk | Review | Starts from | Branch |", "|---|---|---|---|---|---|---|"]
    for t in state.tasks(run_id):
        d = t["detail"]
        start = ", ".join(d["depends_on"]) if d.get("depends_on") else "base"
        lines.append(f"| {t['task_id']} | {t['status']} | {t['author'] or ''} | {d.get('risk', '')} | "
                     f"{d.get('review', '')} | {start} | `{t['branch'] or ''}` |")
    ev = state.events(run_id)
    tin, tout = sum(e["tokens_in"] for e in ev), sum(e["tokens_out"] for e in ev)
    lines += ["", f"Events: {len(ev)}. Tokens in/out: {tin}/{tout}. "
                  f"Cloud calls: {sum(e['kind'] in ('advisor', 'cloud_round', 'review') for e in ev)}."]
    return "\n".join(lines)
