#!/usr/bin/env python3
"""C2: the corpus of real executor patches, the arm section 3 of CRITERIA.pt.md calls the deciding one.

C1 seeds defects into a maintainer's patch. C2 takes the patches qwen4 actually wrote: F5's arm A0 is run
again on the 38 measured tasks - gate `cargo build --all-targets`, no hidden tests - and the final diff of each
task is kept with the judge's verdict. The label is the judge's, not anybody's opinion: a task the judge
resolved is a `right` patch, one it failed is a `wrong` patch. That is the distribution the police meets in a
real run, and the question it answers is the one `review.require_without_acceptance` was written for.

Two things this script does NOT do, on purpose:

  It does not re-implement the A0 arm. `run_f5.py` is frozen (its hash is in data/FROZEN) and it is run here
  unchanged, as a subprocess, one task at a time. Anything else would measure a different arm than F5's.

  It does not touch F5's results. `run_f5.py --pilot` skips the append to ../2026-12-e2e/data/results.jsonl,
  which is the only reason that flag is used on tasks that are not pilot tasks: these runs are not F5 results
  and must not land in them. Each run gets the tag `c2-<task>`, so its directory is its own.

The output is data/corpus_c2.jsonl, in the shape run_police.py reads. It is NOT written to data/corpus.jsonl:
putting it there is a step a person does, after moving C1's files aside, and the run-book spells it out. Both
files are outside the freeze, so none of this changes a frozen hash.

Resumable: a task already in data/corpus_c2.jsonl is skipped, and a task whose run left no code to diff is
recorded as skipped with the reason instead of silently vanishing.

  python3 build_corpus_c2.py --dry-run     # what would run, and nothing else
  python3 build_corpus_c2.py --limit 1     # one task first: about 6 minutes, and the row can be read by eye
  python3 build_corpus_c2.py               # the rest
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data"
F5_CODE = HERE.parent.parent / "2026-12-e2e" / "code"
OUT = DATA / "corpus_c2.jsonl"


def f5() -> object:
    """run_f5.py as a module, for the one list that must not be written twice: the 38 measured tasks."""
    sys.path.insert(0, str(F5_CODE))      # run_f5 does `from common import ...`, as if run from its folder
    spec = importlib.util.spec_from_file_location("run_f5", F5_CODE / "run_f5.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def preflight(work: Path) -> list[str]:
    """What this machine is missing to be the one F5 ran on. The run-book (step 0) says why each matters: the
    A0 arm clones from base/<task> and copies the warm build dir from targets/<task>, and its supervisor limits
    were tuned here, so patches produced anywhere else are partly the hardware's and not qwen4's."""
    problems = []
    for name in ("base", "targets"):
        d = work / name
        n = len(list(d.iterdir())) if d.is_dir() else 0
        if n < 43:
            problems.append(f"{d}: {n} of the 43 task folders F5 prepared"
                            if d.is_dir() else f"{d}: missing")
    return problems


def done_ids() -> set[str]:
    if not OUT.exists():
        return set()
    return {json.loads(x)["id"] for x in OUT.read_text(encoding="utf-8").splitlines() if x.strip()}


def run_a0(tid: str, work: Path) -> Path:
    """F5's arm A0 on one task, with run_f5.py unchanged. Returns its run directory."""
    cmd = [sys.executable, str(F5_CODE / "run_f5.py"), "--arm", "A0", "--task", tid,
           "--pilot", "--tag", f"c2-{tid}"]
    print("  " + " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True)
    return Path(work) / "runs" / f"c2-{tid}"


def patch_of(rdir: Path) -> tuple[str, str]:
    """The diff of the code orq ended with, against the task base. Returns (patch, reason it is missing)."""
    plan, final = rdir / "plan.json", rdir / "final"
    if not plan.exists():
        return "", f"no plan.json in {rdir}"
    if not final.exists():
        return "", "orq made no branch: the final code is a kept worktree that this script cannot find"
    base = json.loads(plan.read_text(encoding="utf-8"))["base"]
    r = subprocess.run(["git", "-C", str(final), "diff", base], capture_output=True, text=True)
    if r.returncode:
        return "", f"git diff failed: {r.stderr.strip()[:200]}"
    return r.stdout, "" if r.stdout.strip() else "the executor changed nothing"


def row_for(tid: str, rdir: Path) -> dict:
    row = json.loads((rdir / "row.json").read_text(encoding="utf-8"))
    patch, missing = patch_of(rdir)
    resolved = bool(row.get("resolved"))
    return {"id": tid, "label": "right" if resolved else "wrong", "kind": "executor",
            "detail": f"qwen4 through orq's A0 ladder, orq said {row.get('orq_status')!r}",
            "patch": patch, "gate_ok": row.get("orq_status") == "passed", "judge_resolved": resolved,
            # a patch with no diff is nothing to review, and a run with no code is not a patch at all
            "accepted": bool(patch.strip()) and row.get("orq_status") == "passed",
            "skipped": missing, "rounds": row.get("rounds"), "last_rung": row.get("last_rung"),
            "source": f"C2 rerun of F5 arm A0, tag c2-{tid}", "seconds": row.get("seconds")}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="*", help="only these task ids")
    ap.add_argument("--limit", type=int, default=0, help="stop after this many tasks")
    ap.add_argument("--dry-run", action="store_true", help="say what would run, run nothing")
    args = ap.parse_args()

    mod = f5()
    ids = [i for i in mod.included() if not args.ids or i in args.ids]
    skip = done_ids()
    todo = [i for i in ids if i not in skip]

    missing = preflight(Path(mod.WORK))
    if args.dry_run:
        print(f"{len(ids)} measured tasks, {len(skip)} already in {OUT.name}, {len(todo)} to run")
        for m in missing:
            print(f"  not this machine: {m}")
        for i in todo[:10]:
            print(f"  {i}")
        print("  ..." if len(todo) > 10 else "")
        return 0

    if missing:
        raise SystemExit("this is not the machine F5 ran on, and C2 only means something there:\n  "
                         + "\n  ".join(missing) + "\nSee step 0 of RUNBOOK.pt.md.")

    for n, tid in enumerate(todo, 1):
        if args.limit and n > args.limit:
            print(f"stopping at --limit {args.limit}", flush=True)
            break
        print(f"[{n}/{len(todo)}] {tid}", flush=True)
        t0 = time.time()
        row = row_for(tid, run_a0(tid, mod.WORK))
        with OUT.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        mark = row["skipped"] or ("right" if row["label"] == "right" else "wrong")
        print(f"  {mark}, {len(row['patch'])} chars, {round(time.time() - t0, 1)} s", flush=True)

    rows = [json.loads(x) for x in OUT.read_text(encoding="utf-8").splitlines() if x.strip()]
    kept = [r for r in rows if r["accepted"]]
    print(f"\n{len(kept)} patches in the corpus: "
          f"{sum(r['label'] == 'right' for r in kept)} right, {sum(r['label'] == 'wrong' for r in kept)} wrong")
    for r in rows:
        if r["skipped"]:
            print(f"  skipped {r['id']}: {r['skipped']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
