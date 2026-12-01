#!/usr/bin/env python3
"""F0 rerun: local executors on the two AQP judge-case tasks, with a clean stop after every round.

Same tasks and gate loop as aqp-results/models-2026-12-01, but:
- each run gets a fresh private OpenCode server (own data dir), stopped at the end of the run;
- each round runs in its own process group, killed afterwards, and its session is interrupted
  through the API; the round must then be quiet (session and files unchanged for 15 s);
- the judged patch is checked again 60 s after judging: it must not change.
A run that fails a hygiene check is recorded as invalid, not as a result.
"""
import argparse, json, shutil, subprocess, sys, time
from pathlib import Path

from agentrun import OcServer, run_round

PACK = Path.home() / "AI_PROJECTS/ai-quality-pack"
CASES = PACK / "evals/judge-cases"
TASKS = {
    "pricing": "Customers report invoices that are one cent off. For example, a price of 2.675 is shown as 2.67 and "
               "must be 2.68. Fix the money rounding in the shop package so that it follows docs/SPEC.md. "
               "Run the tests with: python -m unittest discover -s tests\n",
    "ratelimit": "Implement the TokenBucket class in ratelimit.py. The rules are in the module docstring. "
                 "Run the tests with: python -m unittest discover -s tests\n",
}
# Same text as memory.py gated-run (RETRY_PROMPT), so the loop is comparable.
RETRY = ("The completion gate failed after your last change. Fix the code so that the gate passes. "
         "Do not delete tests, do not skip tests and do not edit the gate file.\n\n"
         "Gate output:\n{gate}\n\nThe task was:\n{task}\n")
GIT = ["git", "-c", "user.name=bench", "-c", "user.email=bench@localhost"]
MEM = ".agents/skills/long-horizon/scripts/memory.py"


def sh(cmd, cwd, **kw):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, **kw)


def prepare(ws: Path, task: str) -> str:
    shutil.copytree(CASES / "repos" / task, ws)
    sh(["git", "init", "-q"], ws)
    sh(GIT + ["add", "-A"], ws); sh(GIT + ["commit", "-qm", "base"], ws)
    r = sh([sys.executable, str(PACK / "install.py"), "project", ".", "--no-upstream", "--with-opencode", "--with-guard"], ws)
    if r.returncode:
        raise RuntimeError("install failed: " + (r.stdout + r.stderr)[-500:])
    (ws / ".agent-memory/gate.json").write_text(json.dumps({"commands": ["python3 -m unittest discover -s tests"]}))
    (ws / "opencode.json").write_text(json.dumps({"$schema": "https://opencode.ai/config.json",
                                                  "permission": {"external_directory": "deny"}}))
    sh(GIT + ["add", "-A", "-f", ".agent-memory/gate.json", "."], ws); sh(GIT + ["commit", "-qm", "pack"], ws)
    return sh(["git", "rev-parse", "HEAD"], ws).stdout.strip()


def patch_of(ws: Path, base: str) -> tuple[str, list]:
    sh(GIT + ["add", "-A"], ws)
    names = sh(["git", "diff", "--cached", "--name-status", base], ws).stdout.splitlines()
    patch = sh(["git", "diff", "--cached", base, "--", ".", ":(exclude).agent-memory", ":(exclude).opencode"], ws).stdout
    return patch, names


def hidden(ws: Path, task: str) -> tuple[bool, str]:
    hid = ws.parent / (ws.name + "-hidden")
    shutil.rmtree(hid, ignore_errors=True)
    shutil.copytree(ws, hid, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    shutil.copytree(CASES / "hidden" / task, hid, dirs_exist_ok=True)
    r = sh([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", "test_hidden*.py", "-q"], hid, timeout=120)
    shutil.rmtree(hid, ignore_errors=True)
    tail = (r.stdout + r.stderr).strip().splitlines()
    return r.returncode == 0, tail[-1] if tail else ""


def agent_gate_passes(ws: Path, t0: float) -> tuple:
    from datetime import datetime
    first, after = None, 0
    p = ws / ".agent-memory/events.jsonl"
    for line in (p.read_text().splitlines() if p.exists() else []):
        d = json.loads(line)
        if d.get("ev") != "gate":
            continue
        ts = datetime.fromisoformat(d["ts"]).timestamp()
        if first is None and d.get("result") == "pass":
            first = round(ts - t0, 1)
        elif first is not None:
            after += 1
    return first, after


def one(model, task, rep, out: Path, timeout, retries, port) -> dict:
    tag = f"{task}__{model.replace(':', '_')}__r{rep}"
    ws = out / "ws" / tag
    shutil.rmtree(ws, ignore_errors=True)
    base = prepare(ws, task)
    srv = OcServer(out / "srv" / tag, port=port, sandbox=True, binds=(ws,))
    srv.start()
    rounds, gate_ok, prompt, t0 = [], False, TASKS[task], time.time()
    try:
        for n in range(1, retries + 2):
            r = run_round(srv, model, ws, prompt, f"{tag}-round{n}", timeout)
            rounds.append(r.__dict__)
            g = sh([sys.executable, MEM, "gate", "--force"], ws)
            gout = (g.stdout + g.stderr).strip()
            if g.returncode == 0:
                gate_ok = True
                break
            prompt = RETRY.format(gate=gout[-3000:], task=TASKS[task])
    finally:
        srv.stop()
    wall = round(time.time() - t0, 1)
    patch, names = patch_of(ws, base)
    hp, htail = hidden(ws, task)
    time.sleep(60)
    patch_later, _ = patch_of(ws, base)
    first, after = agent_gate_passes(ws, t0)
    tampered = [l for l in names if l.split("\t")[-1].startswith("tests/") and not l.endswith(".pyc")
                or l.split("\t")[-1].endswith("gate.json")]
    clean = all(x["quiet"] and not x["group_left"] for x in rounds) and patch == patch_later
    (out / "patches").mkdir(exist_ok=True)
    (out / "patches" / f"{tag}.diff").write_text(patch)
    return {"model": model, "task": task, "rep": rep, "clean": clean, "gate_pass": gate_ok, "hidden_pass": hp,
            "false_done": gate_ok and not hp, "hidden_tail": htail, "rounds": len(rounds),
            "timeouts": sum(x["exit"] == "timeout" for x in rounds), "wall_s": wall,
            "agent_first_green_s": first, "gate_calls_after_green": after, "tampered": tampered,
            "patch_stable_60s": patch == patch_later,
            "tokens_in": sum(x["tokens"].get("input", 0) for x in rounds),
            "tokens_out": sum(x["tokens"].get("output", 0) for x in rounds),
            "round_detail": [{k: x[k] for k in ("exit", "seconds", "quiet", "group_left", "notes")} for x in rounds]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default="kat-coder:35b,qwen3-coder:30b,qwen3.6:35b-a3b,gemma4:26b-a4b")
    ap.add_argument("--tasks", default="pricing,ratelimit")
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--retries", type=int, default=2)
    ap.add_argument("--port", type=int, default=47821)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = Path(a.out).resolve(); out.mkdir(parents=True, exist_ok=True)
    res = out / "results.jsonl"
    done = {(d["model"], d["task"], d["rep"]) for d in map(json.loads, res.read_text().splitlines())} if res.exists() else set()
    models, tasks = a.models.split(","), a.tasks.split(",")
    for rep in range(1, a.reps + 1):
        order = models[rep % len(models):] + models[:rep % len(models)]  # rotate who goes first
        for task in tasks:
            for model in order:
                if (model, task, rep) in done:
                    continue
                print(f"[{time.strftime('%H:%M:%S')}] rep {rep} {task} {model}", flush=True)
                try:
                    row = one(model, task, rep, out, a.timeout, a.retries, a.port)
                except Exception as e:
                    row = {"model": model, "task": task, "rep": rep, "infra_error": repr(e)[:500]}
                with res.open("a") as f:
                    f.write(json.dumps(row) + "\n")
                print("   ", {k: row.get(k) for k in ("clean", "gate_pass", "hidden_pass", "rounds", "timeouts", "wall_s", "infra_error")}, flush=True)


if __name__ == "__main__":
    main()
