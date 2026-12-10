#!/usr/bin/env python3
"""F5 controls, before any measured run, with the same judge the arms get:

  negative: the task base, then the judge (which applies test_patch): at least one FAIL_TO_PASS test must not pass;
  positive: the task base + the reference patch, then the judge: every FAIL_TO_PASS and PASS_TO_PASS test passes.

The positive control leaves a warm build dir per task (targets/<id>); each arm later gets a reflink copy of it.
Results go to data/controls.jsonl (one row per task; a task already there is skipped).

  python3 controls.py [task ids...]
"""
import json
import sys
import tempfile
import time
from pathlib import Path

from common import DATA, WORK, clone_task, judge, target, tasks


def main(only: list[str]) -> None:
    out = DATA / "controls.jsonl"
    done = {json.loads(x)["id"] for x in out.read_text().splitlines()} if out.exists() else set()
    for tid, t in tasks().items():
        if (only and tid not in only) or tid in done:
            continue
        t0 = time.time()
        target(tid).mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=WORK) as d:
            wt = Path(d) / "base"
            clone_task(tid, wt)
            neg = judge(t, wt, target(tid))
            pos = judge(t, wt, target(tid), extra_patch=t["patch"])
        row = {"id": tid, "rust": t["rust_version"],
               "negative_ok": not neg["resolved"] and bool(neg["f2p_failing"]),
               "positive_ok": pos["resolved"],
               "negative": {k: neg.get(k) for k in ("resolved", "timeout", "f2p_failing", "error")},
               "positive": {k: pos.get(k) for k in ("resolved", "timeout", "f2p_failing", "p2p_failing", "error")},
               "positive_log_tail": "" if pos["resolved"] else pos.get("log_tail", "")[-1500:],
               "seconds": round(time.time() - t0, 1)}
        row["included"] = row["negative_ok"] and row["positive_ok"]
        with out.open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"[{time.strftime('%H:%M:%S')}] {tid} neg={row['negative_ok']} pos={row['positive_ok']} "
              f"{row['seconds']}s", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
