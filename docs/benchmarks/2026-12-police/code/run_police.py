#!/usr/bin/env python3
"""F6: run the police over the corpus and write down what it said.

One row per (patch, reviewer family) in data/verdicts.jsonl. The police is orq's own, unchanged: the patch is
committed on a branch and goes through `Engine.review_branch`, the same entry point as `orq review`, so the
prompt, the schema, the family rule and the probe are the ones a real run uses.

Three things this script is careful about, because each one could quietly ruin the measurement:

  Which family answers. `policy.reviewers` drops the reviewers of the patch author's family, and that is the
  only lever there is. So the author is set to a name of the family we do NOT want to hear from. The author
  string never reaches the reviewer's prompt (engine.review builds it from the requirement and the diff only),
  so this picks the reviewer without telling it anything.

  No checks are run. run_checks=False: the gate already passed in build_corpus.py, and running the hidden tests
  here would hand the reviewer the answer. The reviewer is therefore told that the gate was the only check,
  which is exactly the F5 A0 situation this study is about.

  The probe needs the task's toolchain. A probe is a shell command the reviewer writes, and orq runs it in the
  sandbox. Without the task's pinned toolchain, offline cargo registry and a warm build dir, every probe would
  fail for the wrong reason and every SUSPECT would turn into a rejection. Each task gets configure_sandbox and
  a private copy of its warm target dir, as in F5.

Blinding: the reviewer sees the requirement and the diff, never the label, the reference patch or the hidden
tests. The order is shuffled with the seed written in CRITERIA.pt.md, so right and wrong patches are mixed.

  python3 run_police.py --dry-run              # what would be sent, and how many calls, without sending
  python3 run_police.py [--families agy,claude] [--limit N] [task ids...]
"""
from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data"
F5 = HERE.parent.parent / "2026-12-e2e"
sys.path.insert(0, str(F5 / "code"))

from common import WORK, clone_task, configure_sandbox, copy_target, git, tasks  # noqa: E402

from orq import config as orq_config  # noqa: E402
from orq.engine import Engine  # noqa: E402
from orq.plan import Task  # noqa: E402
from orq.state import State  # noqa: E402

SEED = 20261210                      # CRITERIA.pt.md 4
BRANCH = "f6/under-review"

# To hear from one family, name an author of the other: policy.reviewers excludes the author's family.
AUTHOR_FOR = {"agy": "claude", "claude": "gemma4:26b-a4b"}

# A reviewer that was never asked. These are not verdicts and must not be counted as any.
NOT_ASKED = ("daily budget used", "no reviewer of another family", "unavailable earlier in this run",
             "gave no verdict")


def corpus(only: list[str]) -> list[dict]:
    rows = [json.loads(x) for x in (DATA / "corpus.jsonl").read_text().splitlines()]
    rows = [r for r in rows if r.get("accepted") and (not only or r["id"] in only)]
    random.Random(SEED).shuffle(rows)
    return rows


def prepare(tid: str, patch: str, d: Path) -> tuple[Path, str]:
    """A clone of the task base with the patch committed on its own branch. Returns (repo, base sha)."""
    repo = d / "repo"
    clone_task(tid, repo)
    base = git(repo, "rev-parse", "HEAD")
    r = subprocess.run(["git", "-C", str(repo), "apply", "-"], input=patch, text=True, capture_output=True)
    if r.returncode:
        raise RuntimeError("the corpus patch did not apply: " + r.stderr.strip()[:300])
    git(repo, "checkout", "-q", "-b", BRANCH)
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=f6", "-c", "user.email=f6@local", "commit", "-q", "-m", "patch under review")
    return repo, base


def probe_outcome(reasons: list[str], event: str) -> str:
    """confirmed / not_confirmed / timed_out / none.

    Since orq b738070 the probe event says timed_out itself, and an unfinished probe no longer rejects. Before
    that commit it was written down as confirmed, so a run of this study against an older orq is still read
    correctly, from the `[timeout]` that verify._run_checks writes at the end of the output.
    """
    if not event:
        return "none"
    if event == "confirmed" and any("[timeout]" in r for r in reasons):
        return "timed_out"
    return event


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="*", help="only these task ids")
    ap.add_argument("--families", default="agy,claude")
    ap.add_argument("--limit", type=int, default=0, help="stop after this many reviews")
    ap.add_argument("--config", default=None, help="orq config file (default: the usual one)")
    ap.add_argument("--dry-run", action="store_true", help="say what would be sent, send nothing")
    args = ap.parse_args()

    families = [f for f in args.families.split(",") if f]
    rows, all_tasks = corpus(args.ids), tasks()
    out = DATA / "verdicts.jsonl"
    done = {(json.loads(x)["id"], json.loads(x)["label"], json.loads(x)["kind"], json.loads(x)["family"])
            for x in out.read_text().splitlines()} if out.exists() else set()

    if args.dry_run:
        print(f"{len(rows)} patches x {len(families)} families = {len(rows) * len(families)} reviews, "
              f"{len(done)} already done")
        for r in rows[:10]:
            print(f"  {r['label']:5} {r['kind']:10} {r['id']:28} diff {len(r['patch']):6} chars")
        print("  ..." if len(rows) > 10 else "")
        return

    cfg = orq_config.load(args.config)
    st = State(Path(cfg["paths"]["state"]) / "orq.db")
    eng = Engine(cfg, st)
    orq_head = subprocess.run(["git", "-C", str(Path(orq_config.__file__).parent.parent), "rev-parse", "HEAD"],
                              capture_output=True, text=True).stdout.strip()[:12]
    stop: set[str] = set()
    n = 0

    for r in rows:
        task_row = all_tasks[r["id"]]
        for family in families:
            if family in stop or (r["id"], r["label"], r["kind"], family) in done:
                continue
            if args.limit and n >= args.limit:
                print(f"stopping at --limit {args.limit}", flush=True)
                return
            t0 = time.time()
            with tempfile.TemporaryDirectory(dir=WORK) as d:
                repo, base = prepare(r["id"], r["patch"], Path(d))
                target_dir = Path(d) / "target"
                copy_target(r["id"], target_dir)
                configure_sandbox(task_row, target_dir)
                task = Task(r["id"], task_row["problem_statement"], [], [])    # no gate: run_checks=False
                res = eng.review_branch(repo, base, BRANCH, task, AUTHOR_FOR[family], run_checks=False)
            ev = st.events(res["review_id"])
            reviews = [e for e in ev if e["kind"] == "review"]
            reasons = list(res.get("reasons") or [])
            asked = bool(reviews) and not any(k in " ".join(reasons) for k in NOT_ASKED)
            row = {"id": r["id"], "label": r["label"], "kind": r["kind"], "family": family,
                   "asked": asked,
                   "raw_verdict": reviews[-1]["outcome"] if reviews else "",
                   "final_verdict": res.get("verdict", ""),
                   "probe": probe_outcome(reasons,
                                          next((e["outcome"] for e in ev if e["kind"] == "probe"), "")),
                   "reasons": reasons, "reviewer": reviews[-1]["agent"] if reviews else "",
                   "model": reviews[-1]["model"] if reviews else "",
                   "tokens_in": sum(e["tokens_in"] for e in reviews),
                   "tokens_out": sum(e["tokens_out"] for e in reviews),
                   "review_id": res["review_id"], "orq": orq_head, "seconds": round(time.time() - t0, 1)}
            with out.open("a") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            n += 1
            if not asked:
                # Out of budget or the agent is down: no verdict was given. Stop this family instead of
                # filling the data with rows that look like approvals.
                stop.add(family)
                print(f"!! {family}: not asked ({'; '.join(reasons)[:120]}) - stopping this family", flush=True)
                continue
            print(f"[{time.strftime('%H:%M:%S')}] {r['label']:5} {r['kind']:10} {r['id']:28} {family:6} "
                  f"{row['raw_verdict']:8} -> {row['final_verdict']:12} probe={row['probe']} "
                  f"{row['seconds']}s", flush=True)

    print(f"{n} reviews written to {out}")


if __name__ == "__main__":
    main()
