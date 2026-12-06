"""orq command line: run, status, abort, report, doctor, mcp."""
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
from orq import proc
from orq.state import State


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
    plan_mod.load(plan_path, repo_p)                    # validate before anything starts
    st, run_id = _state(cfg), new_run_id()
    st.add_run(run_id, str(Path(plan_path).resolve()), str(repo_p))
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
    out = []
    for r in rows:
        if r is None:
            raise SystemExit(f"no run {run_id}")
        if r["status"] in ("starting", "running") and r["pid"] and not _alive(r["pid"]):
            st.update_run(r["id"], status="crashed", ended=time.time())     # the worker died without finishing
            r["status"] = "crashed"
        item = {k: r[k] for k in ("id", "status", "repo", "plan", "started", "ended")}
        if run_id:
            item["tasks"] = [{"task": t["task_id"], "status": t["status"], "author": t["author"],
                              "branch": t["branch"], **{k: t["detail"].get(k) for k in ("risk", "review")}}
                             for t in st.tasks(r["id"])]
        out.append(item)
    return {"runs": out}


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
    return {"run": run_id, "worker_stopped": stopped_worker, "server_processes_killed": len(killed),
            "tasks_aborted": unfinished}


def doctor(cfg: dict) -> dict:
    from orq.resources import GIB, Ollama, mem_available
    checks = {"python>=3.11": sys.version_info >= (3, 11)}
    harness = cfg["executor"].get("harness", "pi")
    for tool in ("git", harness, "bwrap", "claude"):
        checks[tool] = shutil.which(tool) is not None
    checks["agy"] = Path(os.environ.get("ORQ_AGY", Path.home() / ".gemini/bin/agy")).exists()
    try:
        tags = {m["name"] for m in Ollama()._req("/api/tags")["models"]}
        for role in ("primary", "backup", "backup2"):
            if cfg["executor"].get(role):
                checks[f"ollama:{cfg['executor'][role]}"] = cfg["executor"][role] in tags
    except Exception as e:
        checks["ollama"] = f"unreachable: {e}"
    checks["mem_available_gib"] = round(mem_available() / GIB, 1)
    return checks


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="orq", description="Local-first coding orchestrator")
    ap.add_argument("--config", help="extra TOML config file")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run a plan")
    r.add_argument("plan"); r.add_argument("--repo", default=".")
    r.add_argument("--detach", action="store_true", help="run in the background and print the run id")
    s = sub.add_parser("status", help="list runs, or show one"); s.add_argument("run_id", nargs="?")
    a = sub.add_parser("abort", help="stop a run and everything it started"); a.add_argument("run_id")
    rp = sub.add_parser("report", help="print the report of a run"); rp.add_argument("run_id")
    sub.add_parser("doctor", help="check the environment")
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
    elif args.cmd == "report":
        rec = _state(cfg).run(args.run_id)
        print(rec["report"] if rec and rec["report"] else "no report yet")
    elif args.cmd == "doctor":
        res = doctor(cfg)
        print(json.dumps(res, indent=1))
        return 0 if all(v is True or isinstance(v, float) for v in res.values()) else 1
    elif args.cmd == "mcp":
        from orq.mcp import serve
        serve(cfg, args.config)
    return 0
