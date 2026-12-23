#!/usr/bin/env python3
"""F8-escada runner: does orq's ladder solve more than a plain loop when the feedback gives no hints?

Two arms on the 38 F5 tasks (CRITERIA.pt.md, section 2), with the F5 infrastructure (bases, warm build dirs,
judge, proxy, supervision, sandbox) imported unchanged from ../2026-12-e2e/code:

  L  orq, default ladder, hidden tests as acceptance, acceptance_feedback = "none"
  P  Pi + qwen4 in a loop, up to 6 rounds (the ladder's local rounds: 2 + 1 + 2 + 1), after a failed round
     orq's own failure_summary(..., "none"): the same words L's executor gets

The agents are closed in (amendment 3; closed.py says how and checks it before every run): no network but the model,
no later commit, no later release of the project, no compiled hidden test. After every run the agents' logs are
scanned for lines of the maintainers' fix.

The orq under test is LADDER_ORQ (its own worktree, fixed at freeze time), not the F5 checkout, which stays
pinned for F6. L keeps its state in its own folder, so its cloud calls neither use F6's daily budget nor
enter `orq stats` of normal runs.

  python3 run_ladder.py --prep --pilot      # clean build dirs, leak checks and controls (or --prep --all)
  python3 run_ladder.py --pilot --dry-run   # what would run, in what order; runs nothing
  python3 run_ladder.py --pilot             # the pilot tasks (section 4), not in the results
  python3 run_ladder.py --all               # every task x both arms; resumable
"""
from __future__ import annotations

import argparse
import os
import random
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
DATA = BENCH / "data"
F5_CODE = BENCH.parent / "2026-12-e2e" / "code"
LADDER_ORQ = Path(os.environ.get("LADDER_ORQ", Path.home() / "AI_PROJECTS/orquestrador-ladder2"))
SEED = "f8-escada-2026-12-10"
ARMS = ("L", "P")
PILOT_N = 4

# The ladder orq must be the only orq loaded. common.py puts the F5 checkout first on sys.path and imports
# orq.sandbox; with two copies loaded, common.configure_sandbox would configure one copy while run_f5's launchers
# wrap with the other, unconfigured one, and arm P alone would lose its build dir and toolchains. So import orq
# from LADDER_ORQ first: common's `from orq import sandbox` then binds to the cached ladder module.
sys.path.insert(0, str(LADDER_ORQ))
import orq.sandbox  # noqa: E402,F401

sys.path.insert(1, str(F5_CODE))
import common  # noqa: E402

while str(common.ORQ) in sys.path:
    sys.path.remove(str(common.ORQ))
import run_f5 as f5  # noqa: E402

from orq.engine import failure_summary  # noqa: E402

f5.ORQ = LADDER_ORQ                                      # arm_orq runs LADDER_ORQ/bin/orq
f5.ORQ_STATE = common.WORK / "ladder-state"
f5.B_ROUNDS = 6
import closed  # noqa: E402  (after the orq under test and run_f5 are the ones loaded)

closed.install(f5)
BLIND = failure_summary("acceptance", "", "none")
f5.hidden_feedback = lambda res: BLIND                   # P gets exactly what L's executor gets

_write_text = Path.write_text


def _blind_toml(self: Path, data: str, *a, **kw):
    """arm_orq writes its orq.toml with acceptance_feedback = "summary" and an open sandbox; L runs with "none" and
    closed."""
    if self.name == "orq.toml" and 'acceptance_feedback = "summary"' in data:
        data = data.replace('acceptance_feedback = "summary"', 'acceptance_feedback = "none"')
        data = closed.toml(data)
    return _write_text(self, data, *a, **kw)


Path.write_text = _blind_toml


def orq_head() -> str:
    return subprocess.run(["git", "-C", str(LADDER_ORQ), "rev-parse", "HEAD"], capture_output=True,
                          text=True).stdout.strip()[:12]


def task_ids() -> list[str]:
    return sorted(f5.included())


def pilot_ids() -> list[str]:
    """Drawn by seed, not chosen by how hard F5 found them (that would build in regression to the mean)."""
    return sorted(random.Random(SEED).sample(task_ids(), PILOT_N))


def check_single_orq() -> None:
    import orq
    if common.sandbox is not f5.sandbox or Path(orq.__file__).resolve().parent.parent != LADDER_ORQ.resolve():
        raise SystemExit(f"two copies of orq are loaded ({common.sandbox.__file__}, {f5.sandbox.__file__})")


def run_one(arm: str, tid: str, prefix: str) -> dict:
    """The folder name is a hash: the agent sees its path, and `tokio-7139` in it is the number of the fix."""
    tag = f"{prefix}-{arm}-{closed.alias(tid)}"
    closed.start(tid, common.WORK / "runs" / tag)
    row = f5.run_one("A1" if arm == "L" else "B", tid, tag) | {"arm": arm}
    return row | {"leak": closed.scan(arm, tid, row)}


def model_log(since: float, until: float) -> tuple[int, int]:
    """(requests of an agent, requests of another program) that the model server ended between two times. Agents use
    only /v1/chat/completions, so a second program on that same path is not seen here. orq itself ends a run by
    unloading the models it loaded: a POST /api/generate without a prompt, answered in milliseconds. That is not
    another program (amendment 4)."""
    r = subprocess.run(["journalctl", "-u", "ollama", "--since", f"@{int(since)}", "--until", f"@{int(until) + 1}",
                        "--no-pager", "-o", "cat"], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"cannot read the log of the model server: {r.stderr[-200:]}")
    rows = re.findall(r'\[GIN\].*?\|\s*\d+\s*\|\s*(\S+)\s*\|.*POST\s+"([^"]+)"', r.stdout)
    paths = [p for took, p in rows if not (p == "/api/generate" and took.endswith(("ms", "µs")))]
    ours = paths.count("/v1/chat/completions")
    return ours, sum(p.startswith(("/api/chat", "/api/generate", "/api/embed", "/v1/")) for p in paths) - ours


def wait_for_model() -> None:
    """A run starts only when no other program uses the model. A request still open is not in the log: look for its
    connection too."""
    while True:
        r = subprocess.run(["ss", "-Htn", "state", "established", "dport = :11434"], capture_output=True, text=True,
                           check=True)
        if not r.stdout.strip() and not model_log(time.time() - 120, time.time())[1]:
            return
        print(f"[{time.strftime('%H:%M:%S')}] another program uses the model server; waiting", flush=True)
        time.sleep(60)


def run_alone(arm: str, tid: str, prefix: str, res: Path) -> dict:
    """A run that shared the model server is kept in its own file and runs again: with less than 1 token/s an agent is
    stopped for having made no edit, and that is not the model's failure."""
    for n in range(1, 4):
        wait_for_model()
        t0 = time.time()
        row = run_one(arm, tid, prefix if n == 1 else f"{prefix}{n}") | {"orq": orq_head()}
        ours, others = model_log(t0, time.time())
        if not ours:
            raise SystemExit("the log of the model server shows no request of this run: sharing cannot be checked")
        if not others:
            return row
        print(f"    shared the model with {others} requests of another program; runs again", flush=True)
        f5.append_row(res.with_name(f"{res.stem}.shared.jsonl"), row | {"others": others})
    raise SystemExit(f"{arm} {tid}: shared the model server 3 times; stop the other program")


def run_all(ids: list[str], res: Path, prefix: str, dry: bool) -> None:
    done = {(r["arm"], r["task"]) for r in f5.load_rows(res)}
    for tid in ids:
        order = list(ARMS)
        random.Random(f"{SEED}-{tid}").shuffle(order)
        for arm in order:
            if (arm, tid) in done:
                continue
            if dry:
                print(f"would run {arm} {tid}")
                continue
            print(f"[{time.strftime('%H:%M:%S')}] {arm} {tid}", flush=True)
            row = run_alone(arm, tid, prefix, res)
            f5.append_row(res, row)
            print("   ", {k: row.get(k) for k in ("resolved", "seconds", "rounds", "orq_status", "leak")}, flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--pilot", action="store_true")
    g.add_argument("--all", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--prep", action="store_true", help="prepare and check the tasks; no model runs")
    a = ap.parse_args()
    if not (LADDER_ORQ / "bin/orq").exists():
        raise SystemExit(f"no orq at {LADDER_ORQ} (set LADDER_ORQ or make the worktree)")
    check_single_orq()
    ids, res, prefix = ((pilot_ids(), DATA / "pilot.jsonl", "cpilot") if a.pilot
                        else (task_ids(), DATA / "results.jsonl", "clad"))
    print(f"orq {orq_head()} at {LADDER_ORQ}; {len(ids)} tasks; feedback: {BLIND!r}")
    if a.dry_run:
        run_all(ids, res, prefix, dry=True)
        return
    if a.prep:
        raise SystemExit(closed.prep(ids, DATA / "controls-closed.jsonl"))
    proxy = subprocess.Popen([sys.executable, str(F5_CODE / "proxy.py"), "--port", str(f5.PORT), "--log",
                              str(f5.PROXY_LOG), "--tag-file", str(f5.TAG_FILE)], start_new_session=True)
    time.sleep(1)
    try:
        run_all(ids, res, prefix, dry=False)
    finally:
        f5.kill_group(proxy)


if __name__ == "__main__":
    main()
