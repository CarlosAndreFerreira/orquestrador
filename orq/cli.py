"""orq command line: run, status, approve, reject, abort, report, review, doctor, mcp."""
from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from orq import config as config_mod
from orq import plan as plan_mod
from orq import policy, proc
from orq.state import State

# Statuses in which a task is waiting for a person. They are listed by `orq status` with no run id,
# because the question from a phone is "what needs me", not "how did run X go".
WAITING = ("needs_human", "invalid_acceptance", "unsafe_stop")


def _state(cfg: dict) -> State:
    return State(Path(cfg["paths"]["state"]) / "orq.db")


def new_run_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)


def worker_cmd(run_id: str, config_path: str | None) -> list[str]:
    """Global options go before the subcommand."""
    return [sys.executable, "-m", "orq"] + (["--config", config_path] if config_path else []) + ["_worker", run_id]


def start_run(cfg: dict, plan_path: str, repo: str, detach: bool, config_path: str | None) -> str:
    repo_p = Path(repo).resolve()
    if subprocess.run(["git", "-C", str(repo_p), "rev-parse", "--git-dir"], capture_output=True).returncode:
        raise SystemExit(f"{repo_p} is not a git repository")
    plan = plan_mod.load(plan_path, repo_p)             # validate before anything starts
    missing = check_programs(cfg, plan.tasks, repo_p)
    if missing:
        raise SystemExit(f"orq: {missing}")
    st, run_id = _state(cfg), new_run_id()
    warn = shared_build_dir_warning(cfg, st, str(repo_p))
    if warn:
        print(warn, file=sys.stderr)
    st.add_run(run_id, str(Path(plan_path).resolve()), str(repo_p))
    for w in plan_mod.lint(plan, repo_p, cfg.get("plan", {}).get("max_file_lines", 2000)):
        print(f"warning: {w}", file=sys.stderr)
        st.event("plan_warning", run_id, w.split(":")[0].removeprefix("task "), outcome=w[:500])
    if not detach:
        _work(cfg, run_id)
        return run_id
    log = Path(cfg["paths"]["state"]) / "runs" / run_id / "worker.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    cmd = worker_cmd(run_id, config_path)
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parent.parent))   # find orq from any cwd
    p = subprocess.Popen(cmd, stdout=open(log, "a"), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         start_new_session=True, cwd=str(repo_p), env=env)
    st.update_run(run_id, pid=p.pid, pgid=os.getpgid(p.pid), status="starting")
    return run_id


def check_programs(cfg: dict, tasks, repo: Path) -> str:
    """"" when the first program of every gate and acceptance command of these tasks resolves inside the sandbox
    (with the sandbox's PATH), else a message naming what is missing and that PATH. Without this, a missing
    runner made every probe "fail as predicted" and every hidden test "fail on the base" (2026-12-19: cargo
    was not on the PATH of runs started as systemd units)."""
    from orq import sandbox, verify
    sandbox.configure(cfg["sandbox"])       # sandbox.ro / sandbox.env decide what the sandbox can see
    try:
        missing, path = verify.preflight(verify.plan_commands(tasks), repo, bool(cfg["sandbox"]["enabled"]))
    except RuntimeError as e:
        return str(e)
    return verify.preflight_message(missing, path) if missing else ""


def shared_build_dir_warning(cfg: dict, st: State, repo: str) -> str:
    """Two runs of the same repo sharing one CARGO_TARGET_DIR can test stale code: cargo keys path dependencies by
    their path relative to the workspace, which is the same in every clone, and trusts file times, so a crate built
    from one clone can count as fresh in another (seen 2026-12-07, by hand, with two concurrent runs)."""
    target = cfg["sandbox"].get("env", {}).get("CARGO_TARGET_DIR")
    active = [r["id"] for r in st.runs(200) if r["repo"] == repo and r["status"] in ("starting", "running")
              and _alive(r.get("pid"))]
    if not target or not active:
        return ""
    return (f"warning: run(s) {', '.join(active)} of this repository are active and share CARGO_TARGET_DIR "
            f"{target}; cargo can then test stale builds. Wait for them, or give this run its own CARGO_TARGET_DIR.")


def _work(cfg: dict, run_id: str) -> None:
    from orq.engine import Engine
    st = _state(cfg)
    r = st.run(run_id)
    st.update_run(run_id, pid=os.getpid(), pgid=os.getpgid(0))
    repo = Path(r["repo"])
    Engine(cfg, st).run(run_id, plan_mod.load(r["plan"], repo), repo)


def _alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    stat = Path(f"/proc/{pid}/stat")
    return stat.exists() and stat.read_text().rsplit(")", 1)[1].split()[0] != "Z"


def status(cfg: dict, run_id: str | None) -> dict:
    st = _state(cfg)
    rows = [st.run(run_id)] if run_id else st.runs()
    out, waiting = [], []
    for r in rows:
        if r is None:
            raise SystemExit(f"no run {run_id}")
        if r["status"] in ("starting", "running") and r["pid"] and not _alive(r["pid"]):
            # The worker died without finishing and wrote nothing, so there is no reason to read:
            # say that, rather than leave a bare `crashed`. Its tasks are not running either.
            r["status"] = "crashed"
            r["error"] = r.get("error") or (f"the worker process (pid {r['pid']}) died without finishing "
                                            "and did not say why; the run was not stopped with `orq abort`")
            st.update_run(r["id"], status="crashed", ended=time.time(), error=r["error"])
            for t in st.tasks(r["id"]):
                if t["status"] in ("running", "pending"):
                    st.set_task(r["id"], t["task_id"], "crashed",
                                reason="the worker died; this task has no result")
        item = {k: r[k] for k in ("id", "status", "repo", "plan", "started", "ended")}
        if r.get("error"):
            item["error"] = r["error"]
        if run_id:
            item["tasks"] = [{"task": t["task_id"], "status": t["status"], "author": t["author"],
                              "branch": t["branch"], **{k: t["detail"].get(k) for k in ("risk", "review")}}
                             for t in st.tasks(r["id"])]
        for t in st.tasks(r["id"]):
            if t["status"] in WAITING:
                stage = t["detail"].get("stage", "")
                ok, why = policy.can_approve(t["status"], stage, t["branch"])
                waiting.append({"run": r["id"], "task": t["task_id"], "status": t["status"], "stage": stage,
                                "branch": t["branch"], "can_approve": ok, "why_not": why,
                                "reasons": t["detail"].get("reasons", [])})
        out.append(item)
    return {"runs": out, "waiting": waiting}


def abort(cfg: dict, run_id: str) -> dict:
    """Full stop sequence: the worker's process group, then every private OpenCode server of the run."""
    st = _state(cfg)
    r = st.run(run_id)
    if r is None:
        raise SystemExit(f"no run {run_id}")
    stopped_worker = proc.kill_pgid(r["pgid"]) if r.get("pgid") else True
    run_dir = str(Path(cfg["paths"]["state"]) / "runs" / run_id).encode()
    killed = []
    for env in Path("/proc").glob("[0-9]*/environ"):   # servers run in their own groups; find them by data dir
        try:
            if run_dir in env.read_bytes():
                os.kill(int(env.parent.name), signal.SIGKILL)
                killed.append(int(env.parent.name))
        except (OSError, ValueError):
            pass
    st.update_run(run_id, status="aborted", ended=time.time())
    # Only after the worker is stopped, so it cannot overwrite these. Finished tasks keep their result.
    unfinished = [t["task_id"] for t in st.tasks(run_id) if t["status"] in ("running", "pending")]
    for task_id in unfinished:
        st.set_task(run_id, task_id, "aborted", reason="run aborted with orq abort")
    recovered = record_stopped_cloud_rounds(st, run_id, Path(cfg["paths"]["state"]) / "runs" / run_id)
    return {"run": run_id, "worker_stopped": stopped_worker, "server_processes_killed": len(killed),
            "tasks_aborted": unfinished, "cloud_rounds_recovered": recovered}


def record_stopped_cloud_rounds(st, run_id: str, run_dir: Path) -> int:
    """A cloud round killed with the worker never got its event, but its tokens were spent. Log one
    `cloud_round` event (outcome "aborted") for each stream log of the run that no event names."""
    from orq import cloud, stream
    named = {json.loads(e["detail"] or "{}").get("log") for e in st.events(run_id) if e["kind"] == "cloud_round"}
    n = 0
    for log in sorted(run_dir.rglob("*.ndjson")):
        task_id, sep, rest = log.name.partition(".claude-")
        if not sep or str(log) in named:
            continue                       # agy logs carry no usage until their summary: nothing to count
        tin, tout, cached = cloud._tokens(stream.usage_from_log(log))
        st.event("cloud_round", run_id, task_id, "claude", None, tin, tout, 0, "aborted",
                 cache_read=cached, log=str(log))
        n += 1
    return n


def review_cmd(cfg: dict, repo: str, head: str, author: str, base: str | None, plan_path: str | None,
               task_id: str | None, goal: str | None, checks: bool) -> dict:
    """Review a branch made outside a run with the run's reviewer and family rule (`orq review`)."""
    from orq.engine import Engine
    from orq.plan import Task
    repo_p = Path(repo).resolve()
    if plan_path:
        plan = plan_mod.load(plan_path, repo_p)
        task = next((t for t in plan.tasks if t.id == task_id), None) if task_id else \
            (plan.tasks[0] if len(plan.tasks) == 1 else None)
        if task is None:
            raise SystemExit("--task: give the id of a task in the plan")
        base = base or plan.base
    elif goal:
        task = Task("manual", goal, [], [])
        checks = False                          # no gate or hidden tests without a plan
    else:
        raise SystemExit("give --plan (and --task) or --goal")
    if not base:
        raise SystemExit("--base is required without a plan")
    if not task.gate:
        checks = False
    if checks:
        missing = check_programs(cfg, [task], repo_p)
        if missing:
            raise SystemExit(f"orq: {missing}")
    return Engine(cfg, _state(cfg)).review_branch(repo_p, base, head, task, author, run_checks=checks)


def _record_in_report(st: State, run_id: str, line: str) -> None:
    """The report is written when the run ends, so a decision taken afterwards is appended to it, dated,
    rather than rewriting what the run itself reported."""
    rep = (st.run(run_id) or {}).get("report") or ""
    if "## Decisions" not in rep:
        rep += "\n\n## Decisions\n"
    st.update_run(run_id, report=rep + line + "\n")


def decide(cfg: dict, run_id: str, task_id: str, verdict: str, note: str = "", via: str = "cli") -> dict:
    """Record a person's decision on a task that stopped for them. It merges nothing and re-runs nothing:
    the branch stays where it is, and the decision is written down as a decision. An approved task does not
    become `passed`, because a task a person waved through is not a task that passed its checks, and the
    report and `orq stats` must not say otherwise."""
    st = _state(cfg)
    if st.run(run_id) is None:
        raise SystemExit(f"no run {run_id}")
    found = [t for t in st.tasks(run_id) if t["task_id"] == task_id]
    if not found:
        raise SystemExit(f"run {run_id} has no task {task_id}")
    t = found[0]
    stage = t["detail"].get("stage", "")
    rule = policy.can_approve if verdict == "approved" else policy.can_reject
    allowed, why = rule(t["status"], stage, t["branch"])
    if not allowed:
        raise SystemExit(f"{task_id}: {why}")
    when = time.time()
    st.set_task(run_id, task_id, verdict, decided=when, decided_via=via, decision_note=note,
                stopped_as=t["status"], stopped_at_stage=stage)
    st.event("decision", run_id, task_id, agent=via, outcome=verdict, note=note[:500])
    at = f" ({stage})" if stage else ""
    said = (" Note: " + chr(34) + note + chr(34)) if note else ""
    _record_in_report(st, run_id, f"- {time.strftime('%Y-%m-%d %H:%M', time.localtime(when))}: `{task_id}` "
                                  f"{verdict} by a person, via {via}, after stopping as {t['status']}{at}."
                                  f"{said}")
    return {"run": run_id, "task": task_id, "decision": verdict, "stopped_as": t["status"], "stage": stage,
            "branch": t["branch"], "note": note, "merged": False,
            "next": "orq never merges: the branch is yours to merge, or to delete"}


# Keys of `orq doctor` that inform and decide nothing: they do not make it fail.
DOCTOR_INFO = ("sandbox_path",)


def doctor(cfg: dict, plan_path: str | None = None, repo: str = ".") -> dict:
    """With a plan: also whether every gate and acceptance command's program resolves inside the sandbox."""
    from orq import cloud, sandbox, verify
    from orq.resources import GIB, Ollama, mem_available
    checks = {"python>=3.11": sys.version_info >= (3, 11)}
    harness = cfg["executor"].get("harness", "pi")
    for tool in ("git", harness, "bwrap", "claude"):
        checks[tool] = shutil.which(tool) is not None
    checks["agy"] = Path(os.environ.get("ORQ_AGY", Path.home() / ".gemini/bin/agy")).exists()
    if checks["agy"] and os.environ.get("DBUS_SESSION_BUS_ADDRESS") and not shutil.which("xdg-dbus-proxy"):
        checks["agy"] = "xdg-dbus-proxy is not installed: in the sandbox agy cannot read its login from the keyring"
    try:
        tags = {m["name"] for m in Ollama()._req("/api/tags")["models"]}
        for role in ("primary", "backup", "backup2"):
            if cfg["executor"].get(role):
                checks[f"ollama:{cfg['executor'][role]}"] = cfg["executor"][role] in tags
    except Exception as e:
        checks["ollama"] = f"unreachable: {e}"
    checks["mem_available_gib"] = round(mem_available() / GIB, 1)
    sandbox.configure(cfg["sandbox"])
    if checks["claude"]:
        try:
            checks["claude"] = cloud.claude_starts(bool(cfg["sandbox"]["enabled"]))
        except RuntimeError as e:            # no bwrap
            checks["claude"] = f"not checked: {e}"
    repo_p = Path(repo).resolve()
    commands = verify.plan_commands(plan_mod.load(plan_path, repo_p).tasks) if plan_path else []
    try:
        missing, checks["sandbox_path"] = verify.preflight(commands, repo_p, bool(cfg["sandbox"]["enabled"]))
        if plan_path:
            checks["plan_programs"] = verify.preflight_message(missing, checks["sandbox_path"]) if missing else True
    except RuntimeError as e:
        checks["sandbox_path"] = f"unknown: {e}"
        if plan_path:
            checks["plan_programs"] = f"not checked: {e}"
    return checks


def doctor_ok(res: dict) -> bool:
    return all(v is True or isinstance(v, float) for k, v in res.items() if k not in DOCTOR_INFO)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="orq", description="Local-first coding orchestrator")
    ap.add_argument("--config", help="extra TOML config file")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run a plan")
    r.add_argument("plan"); r.add_argument("--repo", default=".")
    r.add_argument("--detach", action="store_true", help="run in the background and print the run id")
    s = sub.add_parser("status", help="list runs, or show one"); s.add_argument("run_id", nargs="?")
    a = sub.add_parser("abort", help="stop a run and everything it started"); a.add_argument("run_id")
    for name, what in (("approve", "accept a task that stopped on a judgement call"),
                       ("reject", "refuse a task's result, including one orq passed")):
        d = sub.add_parser(name, help=what)
        d.add_argument("run_id"); d.add_argument("task")
        d.add_argument("-m", "--note", default="", help="why; kept in the record and in the report")
    rp = sub.add_parser("report", help="print the report of a run"); rp.add_argument("run_id")
    rv = sub.add_parser("review", help="review a branch made outside a run (e.g. finished by hand)")
    rv.add_argument("head", help="branch or commit to review")
    rv.add_argument("--repo", default=".")
    rv.add_argument("--author", required=True,
                    help="who wrote the change (model or agent name, e.g. claude, qwen4:35b-a3b, human); "
                         "the reviewer is never of the same family")
    rv.add_argument("--base", help="commit the change starts from (default: the plan's base)")
    rv.add_argument("--plan", help="plan file with the task's goal, criteria, gate and hidden tests")
    rv.add_argument("--task", help="task id in the plan")
    rv.add_argument("--goal", help="requirement text, when there is no plan")
    rv.add_argument("--no-checks", action="store_true", help="skip the gate and hidden tests")
    sub.add_parser("stats", help="counts per model and per outcome from all logged runs")
    dr = sub.add_parser("doctor", help="check the environment")
    dr.add_argument("--plan", help="also check that the plan's gate and acceptance programs are found in the "
                                   "sandbox")
    dr.add_argument("--repo", default=".")
    sub.add_parser("mcp", help="serve the MCP tools on stdio (for Claude Code / Antigravity)")
    w = sub.add_parser("_worker", help=argparse.SUPPRESS); w.add_argument("run_id")
    args = ap.parse_args(argv)
    cfg = config_mod.load(args.config)
    if args.cmd == "run":
        print(start_run(cfg, args.plan, args.repo, args.detach, args.config))
    elif args.cmd == "_worker":
        _work(cfg, args.run_id)
    elif args.cmd == "status":
        print(json.dumps(status(cfg, args.run_id), indent=1))
    elif args.cmd == "abort":
        print(json.dumps(abort(cfg, args.run_id)))
    elif args.cmd in ("approve", "reject"):
        print(json.dumps(decide(cfg, args.run_id, args.task,
                                "approved" if args.cmd == "approve" else "rejected", args.note), indent=1))
    elif args.cmd == "report":
        rec = _state(cfg).run(args.run_id)
        print(rec["report"] if rec and rec["report"] else "no report yet")
    elif args.cmd == "review":
        res = review_cmd(cfg, args.repo, args.head, args.author, args.base, args.plan, args.task, args.goal,
                         not args.no_checks)
        print(json.dumps(res, indent=1, ensure_ascii=False))
        return 0 if res["verdict"] == "approved" and res.get("checks", "passed") == "passed" else 1
    elif args.cmd == "stats":
        from orq import stats
        st = _state(cfg)
        out = stats.summarize(stats.rounds(st.all_events(stats.KINDS)), st.all_tasks())
        out["cloud_tokens"] = stats.cloud_tokens(st.all_events(stats.CLOUD_KINDS), st.all_tasks())
        print(json.dumps(out, indent=1))
    elif args.cmd == "doctor":
        res = doctor(cfg, args.plan, args.repo)
        print(json.dumps(res, indent=1, ensure_ascii=False))
        return 0 if doctor_ok(res) else 1
    elif args.cmd == "mcp":
        from orq.mcp import serve
        serve(cfg, args.config)
    return 0
