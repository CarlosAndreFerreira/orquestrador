#!/usr/bin/env python3
"""F5 runner: one arm on one task, then the judge (common.judge, the same for every arm).

  python3 run_f5.py --arm B --task tokio-rs__tokio-6724 --tag pilot-B-tokio-6724 --pilot
  python3 run_f5.py --all --rep 1          # every included task x every arm, arm order drawn per task

Arms (CRITERIA.pt.md, section 2):
  A0  orq, default ladder, no hidden-test feedback (gate: cargo build --all-targets)
  A1  orq, default ladder, hidden tests as orq acceptance (the executor sees only failing test names)
  B   Pi + qwen4 in a loop: up to 6 rounds; after each round the hidden tests run on a copy, and their failing
      names go back with orq's own failure_summary (the same text A1 gets)
  C   Claude Code + Claude Opus 5.5 on the user's subscription (orq's own cloud executor, cloud.claude_execute),
      one session, 3600 s cap. Not Freehand: Freehand reaches Claude only with a paid API key, and the user chose
      the subscription (2026-12-08). No OpenRouter anywhere in F5.
  D   Freehand + qwen4 (Ollama, openai-chat), one round
  E   mini-SWE-agent + qwen4 (Ollama), one round

Local arms B, D, E: the same supervision as orq (900 s per round, 240 s idle after the first change, 420 s to the
first change, 600 s without a model request), orq's bwrap sandbox (rw: the clone, the arm's build dir, the harness's
private config), Ollama only through proxy.py.
"""
import argparse
import json
import os
import random
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from common import (
    DATA,
    NET_TESTS,
    ORQ,
    PILOT,
    WORK,
    as_list,
    clone_task,
    configure_sandbox,
    copy_target,
    env_for,
    git,
    judge,
    judge_script,
    tasks,
)

from orq import sandbox
from orq.engine import exec_prompt, failure_summary
from orq.opencode import LoopDetector, tree_hash
from orq.plan import Task
from orq.proc import group_alive, kill_group

HERE = Path(__file__).resolve().parent
MODEL = "qwen4:35b-a3b"
PORT = 11510
PROXY = f"http://127.0.0.1:{PORT}"
PROXY_LOG = WORK / "proxy.jsonl"
TAG_FILE = WORK / "current_tag"
ROUND_S, IDLE_S, FIRST_EDIT_S, STALL_S, QUIET_S, QUIET_MAX = 900, 240, 420, 600, 15, 60
B_ROUNDS = 6
GATE = "cargo build --all-targets"
ARMS = ("A0", "A1", "B", "D", "E")      # C (Claude Code) excluded by the user, 2026-12-08
PILOT_ONLY_ARMS = ("C",)
C_TIMEOUT = 3600
ORQ_STATE = WORK / "orq-state"


# ------------------------------------------------------------------ task -> orq Task (the same text for every arm)
def orq_task(t: dict) -> Task:
    goal = ("Resolve this GitHub issue in the repository in the current directory.\n\n" +
            t["problem_statement"].strip())
    return Task(t["instance_id"], goal, [], [GATE])


def proxy_stats(tag: str) -> dict:
    recs = [r for r in map(json.loads, PROXY_LOG.read_text().splitlines()) if r.get("tag") == tag] \
        if PROXY_LOG.exists() else []
    return {"requests": len(recs), "prompt_tokens": sum(r.get("prompt_tokens", 0) for r in recs),
            "output_tokens": sum(r.get("output_tokens", 0) for r in recs),
            "model_seconds": round(sum(r.get("seconds", 0) for r in recs), 1)}


def last_request_age(tag: str, t0: float) -> float:
    """Seconds since the last model request of this run finished (or since the start, if none yet)."""
    last = t0
    if PROXY_LOG.exists():
        for line in PROXY_LOG.read_text().splitlines()[-200:]:
            r = json.loads(line)
            if r.get("tag") == tag:
                last = max(last, r.get("ts", t0))
    return time.time() - last


# ------------------------------------------------------------------ harness launchers: return Popen
def launch_pi(wt: Path, rdir: Path, prompt: str, log):
    cfg = rdir / "pi"
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "models.json").write_text(json.dumps({"providers": {"ollama": {
        "baseUrl": f"{PROXY}/v1", "api": "openai-completions", "apiKey": "ollama",
        "compat": {"supportsDeveloperRole": False, "supportsReasoningEffort": False},
        "models": [{"id": MODEL, "reasoning": True, "contextWindow": 131072, "maxTokens": 16384,
                    "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}}]}}}, indent=1))
    cmd = ["pi", "-p", "--mode", "json", "--no-session", "--no-context-files", "--no-extensions", "--no-mcp",
           "--no-skills", "--no-prompt-templates", "--no-themes", "--offline", "--provider", "ollama",
           "--model", MODEL, prompt]
    env = dict(os.environ, PI_CODING_AGENT_DIR=str(cfg), PI_TELEMETRY="0", PI_OFFLINE="1")
    return subprocess.Popen(sandbox.wrap(cmd, rw=(wt, cfg)), cwd=wt, env=env, stdin=subprocess.DEVNULL, stdout=log,
                            stderr=subprocess.STDOUT, start_new_session=True)


def _private_home(cmd: list[str], wt: Path, home: Path) -> list[str]:
    wrapped = sandbox.wrap(cmd, rw=(wt, home))
    wrapped[wrapped.index("HOME") + 1] = str(home)      # HOME = the private dir, not the empty tmpfs
    return wrapped


def launch_freehand(wt: Path, rdir: Path, prompt: str, log):
    home = rdir / "fhhome"
    home.mkdir(parents=True, exist_ok=True)
    cmd = ["freehand", "-p", prompt, "--json", "--provider", "openai-chat", "--api-base", f"{PROXY}/v1",
           "--api-key-env", "F5_OLLAMA_KEY", "--model", MODEL]
    env = dict(os.environ, F5_OLLAMA_KEY="ollama", HOME=str(home))
    return subprocess.Popen(_private_home(cmd, wt, home), cwd=wt, env=env, stdin=subprocess.DEVNULL, stdout=log,
                            stderr=subprocess.STDOUT, start_new_session=True)


def launch_mini(wt: Path, rdir: Path, prompt: str, log):
    home = rdir / "minihome"
    home.mkdir(parents=True, exist_ok=True)
    cmd = ["mini", "-m", f"openai/{MODEL}", "-t", prompt, "-y", "--exit-immediately", "-l", "0",
           "-o", str(rdir / "mini-trajectory.json")]
    env = dict(os.environ, HOME=str(home), OPENAI_API_KEY="ollama", OPENAI_API_BASE=f"{PROXY}/v1",
               OPENAI_BASE_URL=f"{PROXY}/v1", MSWEA_CONFIGURED="true", MSWEA_COST_TRACKING="ignore_errors",
               MSWEA_GLOBAL_CONFIG_DIR=str(home / ".config/mini-swe-agent"))
    return subprocess.Popen(_private_home(cmd, wt, home), cwd=wt, env=env, stdin=subprocess.DEVNULL, stdout=log,
                            stderr=subprocess.STDOUT, start_new_session=True)


LAUNCH = {"pi": launch_pi, "freehand": launch_freehand, "mini": launch_mini}


def one_round(harness: str, wt: Path, rdir: Path, prompt: str, tag: str) -> dict:
    """One supervised round of a local harness. Returns status, seconds, cleanliness, proxy stats."""
    rdir.mkdir(parents=True, exist_ok=True)
    TAG_FILE.write_text(tag)
    log = open(rdir / "harness.log", "wb")
    t0 = time.time()
    proc = LAUNCH[harness](wt, rdir, prompt, log)
    pgid = os.getpgid(proc.pid)
    det, status = LoopDetector(repeat=10**9, idle_s=IDLE_S, first_edit_s=FIRST_EDIT_S), None
    while status is None:
        if proc.poll() is not None:
            status = f"exit:{proc.returncode}"
        elif time.time() - t0 > ROUND_S:
            status = "timeout"
        elif last_request_age(tag, t0) > STALL_S:
            status = "stopped:stall"
        else:
            reason = det.check([], tree_hash(wt))
            status = f"stopped:{reason.split(':')[0]}" if reason else None
            if status is None:
                time.sleep(5)
    kill_group(proc)
    log.close()
    seconds = round(time.time() - t0, 1)
    TAG_FILE.write_text("")
    last, since, quiet, end = None, time.time(), False, time.time() + QUIET_MAX
    while time.time() < end:
        h = tree_hash(wt)
        if h != last:
            last, since = h, time.time()
        elif time.time() - since >= QUIET_S:
            quiet = True
            break
        time.sleep(2)
    return {"status": status, "seconds": seconds, "clean": quiet and not group_alive(pgid), **proxy_stats(tag)}


def hidden_feedback(res: dict) -> str:
    """The text arm B gets after a failed round: orq's failure_summary of the same ACCEPTANCE lines A1's script
    prints, so A1 and B see the same words."""
    lines = [f"ACCEPTANCE: failing hidden test: {n}" for n in res["f2p_failing"] + res["p2p_failing"]]
    if res.get("timeout"):
        lines.append("ACCEPTANCE: the hidden tests timed out")
    if not lines:
        lines.append("ACCEPTANCE: the hidden tests did not build or did not run")
    return failure_summary("acceptance", "\n".join(lines), "summary")


# ------------------------------------------------------------------ arms
def arm_local(arm: str, t: dict, rdir: Path, tag: str) -> dict:
    harness = {"B": "pi", "D": "freehand", "E": "mini"}[arm]
    tid = t["instance_id"]
    wt, tgt = rdir / "wt", rdir / "target"
    clone_task(tid, wt)
    copy_target(tid, tgt)
    configure_sandbox(t, tgt)
    task = orq_task(t)
    base = git(wt, "rev-parse", "HEAD")
    history, rounds, res = [], [], None
    for n in range(1, (B_ROUNDS if arm == "B" else 1) + 1):
        prompt = exec_prompt(task, "", history, None)
        r = one_round(harness, wt, rdir / f"round{n}", prompt, f"{tag}-r{n}")
        res = judge(t, wt, tgt, log_file=rdir / f"round{n}" / "judge.log")
        r |= {"n": n, "resolved": res["resolved"], "f2p_failing": res["f2p_failing"][:20],
              "p2p_failing": res["p2p_failing"][:20]}
        rounds.append(r)
        if res["resolved"] or arm != "B":
            break
        history.append(hidden_feedback(res))
    lines = git(wt, "diff", "--shortstat", base)
    return {"resolved": res["resolved"], "rounds": rounds, "round1_resolved": rounds[0]["resolved"],
            "seconds": round(sum(r["seconds"] for r in rounds), 1), "diff": lines,
            "test_files_edited": edited_test_files(wt, base, t),
            "false_done": any(r["status"] == "exit:0" for r in rounds[-1:]) and not res["resolved"]}


def edited_test_files(wt: Path, base: str, t: dict) -> list[str]:
    tests = {line[6:] for line in t["test_patch"].splitlines() if line.startswith("+++ b/")}
    changed = set(git(wt, "diff", "--name-only", base).splitlines())
    return sorted(tests & changed)


def acceptance_dir(t: dict, wt: Path, dest: Path) -> str:
    """A1's hidden tests for orq: copied over a copy of the worktree (no .git), so they restore the test files
    from saved base versions and apply test_patch with `git apply` (which needs no repository)."""
    shutil.rmtree(dest, ignore_errors=True)
    f5 = dest / ".f5"
    (f5 / "base").mkdir(parents=True)
    files = [line[6:] for line in t["test_patch"].splitlines() if line.startswith("+++ b/")]
    absent = []
    for f in files:
        r = subprocess.run(["git", "-C", str(wt), "show", f"{t['base_commit']}:{f}"], capture_output=True)
        if r.returncode == 0:
            (f5 / "base" / f).parent.mkdir(parents=True, exist_ok=True)
            (f5 / "base" / f).write_bytes(r.stdout)
        else:
            absent.append(f)
    # the task's own eval script, with its `git checkout <base> files` lines replaced by the saved base versions
    script = []
    for line in judge_script(t, Path(".")).splitlines():
        if line.startswith("git checkout "):
            script.append("cp -r .f5/base/. . && rm -f " + " ".join(f"'{a}'" for a in absent) if absent
                          else "cp -r .f5/base/. .")
        elif line.startswith("cd '"):
            continue
        else:
            script.append(line)
    (f5 / "eval.sh").write_text("\n".join(script) + "\n")
    (f5 / "expected.json").write_text(json.dumps({"f2p": as_list(t["FAIL_TO_PASS"]),
                                                  "p2p": as_list(t["PASS_TO_PASS"])}))
    (f5 / "check.py").write_text(CHECK_PY)
    return "bash .f5/eval.sh > .f5/log 2>&1; python3 -I .f5/check.py .f5/log .f5/expected.json"


CHECK_PY = '''import json, re, sys
pat = re.compile(r"^test\\s+(\\S+)\\s+\\.\\.\\.\\s+(\\w+)$")
st = {}
for line in open(sys.argv[1], errors="replace").read().split("\\n"):
    m = pat.match(line.strip())
    if m:
        st[m.group(1)] = "PASSED" if m.group(2) == "ok" else ("FAILED" if m.group(2) == "FAILED" else m.group(2))
exp = json.load(open(sys.argv[2]))
bad = [n for n in exp["f2p"] + exp["p2p"] if st.get(n) != "PASSED"]
for n in bad[:20]:
    print("ACCEPTANCE: failing hidden test: " + n)
if not st:
    print("ACCEPTANCE: the hidden tests did not build or did not run")
sys.exit(1 if bad else 0)
'''


def arm_orq(arm: str, t: dict, rdir: Path, tag: str) -> dict:
    tid = t["instance_id"]
    repo, tgt = rdir / "repo", rdir / "target"
    clone_task(tid, repo)
    copy_target(tid, tgt)
    base = git(repo, "rev-parse", "HEAD")
    task = orq_task(t)
    spec = {"id": "f5", "goal": task.goal, "criteria": [], "gate": [GATE]}
    if arm == "A1":
        spec["acceptance"] = {"dir": str(rdir / "acc"),
                              "command": acceptance_dir(t, repo, rdir / "acc"),
                              "network": tid in NET_TESTS}     # the same rule as the judge
    plan = rdir / "plan.json"
    plan.write_text(json.dumps({"title": tid, "base": base, "tasks": [spec]}, ensure_ascii=False, indent=1))
    env = env_for(t, tgt)        # the same build environment as the judge and the other arms
    toml = rdir / "orq.toml"
    toml.write_text("\n".join([
        "acceptance_feedback = \"summary\"",
        # No OpenRouter in F5 (the user's choice, 2026-12-08: no OpenRouter money): not in the fallback, budget 0.
        "advisor_fallback = [{agent = \"agy\", model = \"gemini-4-neon-high\"}]",
        "[paths]", f"state = \"{ORQ_STATE}\"",
        "[sandbox]", "ro = [\"~/.cargo\", \"~/.rustup\"]", f"rw = [\"{tgt}\"]",
        "[sandbox.env]", *[f"{k} = \"{v}\"" for k, v in env.items()],
        "[budget]", "claude_calls_per_day = 100000", "agy_calls_per_day = 100000",
        "openrouter_calls_per_day = 0", ""]))
    t0 = time.time()
    with open(rdir / "orq.log", "wb") as log:
        p = subprocess.run([sys.executable, str(ORQ / "bin/orq"), "--config", str(toml), "run", str(plan),
                            "--repo", str(repo)], stdout=log, stderr=subprocess.STDOUT)
    seconds = round(time.time() - t0, 1)
    db = sqlite3.connect(ORQ_STATE / "orq.db")
    db.row_factory = sqlite3.Row
    run = db.execute("SELECT id FROM runs WHERE repo=? ORDER BY started DESC LIMIT 1", (str(repo),)).fetchone()
    row = db.execute("SELECT * FROM tasks WHERE run_id=? AND task_id='f5'", (run["id"],)).fetchone() if run else None
    detail = json.loads(row["detail"]) if row else {}
    # the code to judge: the task branch if orq made one, else the worktree orq kept (failed tasks)
    final = None
    if row and row["branch"] and git(repo, "rev-parse", "--verify", "-q", row["branch"], check=False):
        final = rdir / "final"
        shutil.rmtree(final, ignore_errors=True)
        subprocess.run(["git", "clone", "-q", "--no-hardlinks", "--branch", row["branch"], str(repo), str(final)],
                       check=True)
    elif detail.get("worktree") and Path(detail["worktree"]).exists():
        final = Path(detail["worktree"])
    res = judge(t, final, tgt) if final else {"resolved": False, "f2p_failing": [], "p2p_failing": []}
    events = [dict(e) for e in db.execute("SELECT kind, agent, model, tokens_in, tokens_out, seconds, outcome "
                                          "FROM events WHERE run_id=?", (run["id"],))] if run else []
    cloud = [e for e in events if e["kind"] in ("advisor", "review", "cloud_round")]
    rounds = [e for e in events if e["kind"] == "round"]
    return {"resolved": res["resolved"], "orq_status": row["status"] if row else f"no_task(exit {p.returncode})",
            "orq_run": run["id"] if run else None, "seconds": seconds, "rounds": len(rounds),
            "round1_resolved_by_check": bool(rounds and rounds[0]["outcome"] == "passed"),
            "last_rung": rounds[-1]["model"] if rounds else None, "cloud_calls": len(cloud),
            "cloud_tokens_in": sum(e["tokens_in"] for e in cloud), "cloud_tokens_out": sum(e["tokens_out"] for e in cloud),
            "review": detail.get("review"), "judge_f2p_failing": res["f2p_failing"][:20],
            "judge_p2p_failing": res["p2p_failing"][:20],
            "test_files_edited": edited_test_files(final, base, t) if final else []}


def arm_cloud(t: dict, rdir: Path, tag: str) -> dict:
    from orq import cloud, config
    tid = t["instance_id"]
    wt, tgt = rdir / "wt", rdir / "target"
    clone_task(tid, wt)
    copy_target(tid, tgt)
    configure_sandbox(t, tgt)
    base = git(wt, "rev-parse", "HEAD")
    prompt = exec_prompt(orq_task(t), "", [], None)
    r = cloud.claude_execute(prompt, "opus", wt, timeout=C_TIMEOUT, sandboxed=True,
                             supervisor=config.DEFAULTS["supervisor"])
    res = judge(t, wt, tgt)
    return {"resolved": res["resolved"], "seconds": round(r.seconds, 1), "ok": r.ok, "error": r.error[:300],
            "safe": r.safe, "cloud_tokens_in": r.tokens_in, "cloud_tokens_out": r.tokens_out,
            "judge_f2p_failing": res["f2p_failing"][:20], "judge_p2p_failing": res["p2p_failing"][:20],
            "diff": git(wt, "diff", "--shortstat", base), "test_files_edited": edited_test_files(wt, base, t)}


def load_rows(path: Path) -> list[dict]:
    """Rows of a results file; a line cut by a power-off is skipped (that pair simply runs again)."""
    rows = []
    for line in path.read_text().splitlines() if path.exists() else []:
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return rows


def append_row(path: Path, row: dict) -> None:
    with path.open("a") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def run_all(task_ids: list[str], res: Path, rep: int, prefix: str) -> None:
    """Every arm on every task, in an order drawn per task. Resumable: a finished (arm, task, rep) has a row and is
    skipped; a pair cut off halfway (power-off) has no row and runs again from the start."""
    done = {(r["arm"], r["task"], r.get("rep")) for r in load_rows(res)}
    for tid in task_ids:
        order = list(ARMS)
        random.Random(f"f5-{rep}-{tid}").shuffle(order)       # drawn per task, fixed by the seed
        for arm in order:
            if (arm, tid, rep) in done:
                continue
            print(f"[{time.strftime('%H:%M:%S')}] rep {rep} {arm} {tid}", flush=True)
            row = run_one(arm, tid, f"{prefix}-{arm}-{tid}") | {"rep": rep}
            append_row(res, row)
            print("   ", {k: row.get(k) for k in ("resolved", "seconds", "rounds", "orq_status")}, flush=True)


def run_one(arm: str, tid: str, tag: str) -> dict:
    t = tasks()[tid]
    rdir = WORK / "runs" / tag
    shutil.rmtree(rdir, ignore_errors=True)
    rdir.mkdir(parents=True)
    out = (arm_orq(arm, t, rdir, tag) if arm in ("A0", "A1") else arm_cloud(t, rdir, tag) if arm == "C"
           else arm_local(arm, t, rdir, tag))
    row = {"tag": tag, "arm": arm, "task": tid, **out}
    (rdir / "row.json").write_text(json.dumps(row, ensure_ascii=False, indent=1))
    return row


def included() -> list[str]:
    rows = [json.loads(x) for x in (DATA / "controls.jsonl").read_text().splitlines()]
    return [r["id"] for r in rows if r["included"] and r["id"] not in PILOT]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", choices=ARMS + PILOT_ONLY_ARMS)
    ap.add_argument("--task")
    ap.add_argument("--tag")
    ap.add_argument("--pilot", action="store_true", help="a pilot run: not in the results")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--pilot-all", action="store_true", help="every arm on the pilot tasks (data/pilot.jsonl)")
    ap.add_argument("--rep", type=int, default=1)
    a = ap.parse_args()
    proxy = subprocess.Popen([sys.executable, str(HERE / "proxy.py"), "--port", str(PORT), "--log", str(PROXY_LOG),
                              "--tag-file", str(TAG_FILE)], start_new_session=True)
    time.sleep(1)
    try:
        if a.arm:
            if not a.pilot and a.arm in PILOT_ONLY_ARMS:
                raise SystemExit(f"arm {a.arm} is excluded from the measured runs")
            if not a.pilot and a.task in PILOT:
                raise SystemExit("pilot tasks are not measured")
            row = run_one(a.arm, a.task, a.tag or f"{'pilot' if a.pilot else 'm'}-{a.arm}-{a.task}")
            print(json.dumps(row, ensure_ascii=False)[:3000])
            if not a.pilot:
                append_row(DATA / "results.jsonl", row | {"rep": a.rep})
            return
        if a.pilot_all:
            run_all(sorted(PILOT), DATA / "pilot.jsonl", 1, "pilot")
        elif a.all:
            run_all(included(), DATA / "results.jsonl", a.rep, f"r{a.rep}")
    finally:
        kill_group(proxy)


if __name__ == "__main__":
    main()
