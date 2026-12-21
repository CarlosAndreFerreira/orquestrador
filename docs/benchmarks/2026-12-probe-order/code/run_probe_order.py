#!/usr/bin/env python3
"""F7: ask for the executable evidence in three ways, and run what comes back on three trees.

One row per (patch, reviewer family, arm) in data/cells.jsonl. The corpus is F6's, read where it is. The
engine is orq's, unchanged.

  A  orq's review as it is: `Engine.review_branch`, the entry point of `orq review` and of F6.
  B  two calls: a check of the requirement with no verdict, then the verdict with no request for a command.
  C  a command that tells the code before from the code after, with no verdict; when it does, a second
     reviewer that never sees the diff says whether the requirement asks for the difference.

The requests of B and C are arm A's own prompt with one sentence replaced (prompts.py). The prompt is taken
from the engine by calling `Engine.review` with the reviewer switched off, so nothing is retyped here and
nothing is sent by that call.

Every command, from any arm, then runs twice on the base, on the patch and on the reference patch
(CRITERIA.pt.md 4). Each tree has its own copy of the warm build dir.

What this script is careful about:

  Which family answers, and blinding: as in F6's run_police.py. The author is named from the other family;
  the name never reaches a prompt. The reviewer never sees the label, the reference patch or the hidden tests.

  A cell is written only when it is complete. If a reviewer is out of budget or down in the middle of a cell,
  nothing is written for it, the family stops for this run, and the cell is done again from its first call
  on the next one. At most one call a day is lost that way; a half-filled row would be worse.

  Every call is recorded as a `review` event, because that is the kind orq's daily budget counts.

  The order is (patch, arm) shuffled with the seed of CRITERIA.pt.md 7, so the arms are mixed within a day.

  python3 run_probe_order.py --dry-run
  python3 run_probe_order.py --pilot 5 --families agy      # mechanics only, on patches outside the corpus
  python3 run_probe_order.py [--families agy,claude] [--arms A,B,C] [--limit N] [task ids...]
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
F6 = HERE.parent.parent / "2026-12-police"
F5 = HERE.parent.parent / "2026-12-e2e"
sys.path.insert(0, str(F5 / "code"))
sys.path.insert(0, str(HERE))

import prompts  # noqa: E402
import trees  # noqa: E402

SEED = 20261217                      # CRITERIA.pt.md 7
BRANCH = "f7/under-review"
REPEATS = 2                          # CRITERIA.pt.md 4
TAIL = 4000                          # characters of each output kept in the data
AUTHOR_FOR = {"agy": "claude", "claude": "gemma4:26b-a4b"}      # as in F6: names the family NOT to hear from
NOT_ASKED = ("daily budget used", "no reviewer of another family", "unavailable earlier in this run",
             "gave no verdict")


class NotAsked(Exception):
    """No reviewer answered: out of budget or down. Not a verdict, and never written as one."""


def corpus() -> list[dict]:
    return [json.loads(x) for x in (F6 / "data/corpus.jsonl").read_text(encoding="utf-8").splitlines()
            if x.strip()]


def references(rows: list[dict]) -> dict[str, str]:
    return {r["id"]: r["patch"] for r in rows if r["kind"] == "reference" and r.get("accepted")}


def study_rows(rows: list[dict], only: list[str]) -> list[dict]:
    return [r for r in rows if r.get("accepted") and (not only or r["id"] in only)]


def pilot_rows(rows: list[dict], n: int) -> list[dict]:
    """Candidates F6 refused because they compile and the hidden tests do not catch them. They have no label
    and are not in the corpus, so the pilot spends no patch of the study."""
    out = [dict(r, label="unlabelled") for r in rows
           if not r.get("accepted") and r.get("gate_ok") and r.get("judge_resolved") and r.get("patch")]
    random.Random(SEED).shuffle(out)
    return out[:n]


def schedule(rows: list[dict], arms: list[str]) -> list[tuple[dict, str]]:
    cells = [(r, a) for r in rows for a in arms]
    random.Random(SEED).shuffle(cells)
    return cells


def key(r: dict, family: str, arm: str) -> tuple:
    return r["id"], r["label"], r["kind"], family, arm


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="*", help="only these task ids")
    ap.add_argument("--families", default="agy")
    ap.add_argument("--arms", default="A,B,C")
    ap.add_argument("--limit", type=int, default=0, help="stop after this many cells")
    ap.add_argument("--pilot", type=int, default=0, help="N patches from outside the corpus, to data/pilot.jsonl")
    ap.add_argument("--config", default=None, help="orq config file (default: the usual one)")
    ap.add_argument("--dry-run", action="store_true", help="say what would be sent, send nothing")
    args = ap.parse_args()

    families = [f for f in args.families.split(",") if f]
    arms = [a for a in args.arms.split(",") if a]
    all_rows = corpus()
    refs = references(all_rows)
    rows = pilot_rows(all_rows, args.pilot) if args.pilot else study_rows(all_rows, args.ids)
    cells = schedule(rows, arms)
    out = DATA / ("pilot.jsonl" if args.pilot else "cells.jsonl")
    done = set()
    if out.exists():
        for x in out.read_text(encoding="utf-8").splitlines():
            d = json.loads(x)
            done.add((d["id"], d["label"], d["kind"], d["family"], d["arm"]))

    if args.dry_run:
        calls = {"A": 1, "B": 2, "C": 2}
        most = sum(calls[a] for _, a in cells) * len(families)
        print(f"{len(rows)} patches x {len(arms)} arms x {len(families)} families = "
              f"{len(cells) * len(families)} cells, at most {most} calls, {len(done)} cells already done")
        for r, a in cells[:12]:
            print(f"  {a}  {r['label']:10} {r['kind']:10} {r['id']:28} diff {len(r['patch']):6} chars")
        return

    if not args.pilot and not (DATA / "FROZEN").exists():
        # The easy mistake: forgetting --pilot spends patches of the corpus before the protocol is fixed.
        raise SystemExit("nothing is frozen yet (data/FROZEN): only --pilot may run before the freeze")

    # Only now the machine-bound imports: --dry-run works anywhere.
    import common  # noqa: E402  (F5: worktrees, toolchains, sandbox settings)
    from orq import config as orq_config
    from orq import verify
    from orq.engine import Engine
    from orq.plan import Task
    from orq.state import State

    cfg = orq_config.load(args.config)
    st = State(Path(cfg["paths"]["state"]) / "orq.db")
    eng = Engine(cfg, st)
    timeout = cfg["review"].get("probe_timeout", 120)
    orq_head = subprocess.run(["git", "-C", str(Path(orq_config.__file__).parent.parent), "rev-parse", "HEAD"],
                              capture_output=True, text=True).stdout.strip()[:12]
    all_tasks = common.tasks()
    DATA.mkdir(parents=True, exist_ok=True)

    def tree(tid: str, patch: str | None, dest: Path, commit: bool = False) -> str:
        """A clone of the task base, with a patch applied if one is given. Returns the base sha."""
        common.clone_task(tid, dest)
        base = common.git(dest, "rev-parse", "HEAD")
        if patch:
            r = subprocess.run(["git", "-C", str(dest), "apply", "-"], input=patch, text=True, capture_output=True)
            if r.returncode:
                raise RuntimeError(f"{tid}: a corpus patch did not apply: " + r.stderr.strip()[:300])
        if commit:
            common.git(dest, "checkout", "-q", "-b", BRANCH)
            common.git(dest, "add", "-A")
            common.git(dest, "-c", "user.name=f7", "-c", "user.email=f7@local", "commit", "-q", "-m",
                       "patch under review")
        return base

    def run_on_trees(command: str, where: dict[str, Path], task_row: dict, d: Path) -> dict:
        """The command, REPEATS times on each tree, each tree with its own warm build dir."""
        runs: dict = {}
        for name, wt in where.items():
            target_dir = d / f"target-{name}"
            common.copy_target(task_row["instance_id"], target_dir)
            common.configure_sandbox(task_row, target_dir)
            runs[name] = []
            for _ in range(REPEATS):
                res = verify.probe(wt, command, timeout=timeout, sandboxed=eng.sandboxed)
                status = ("timeout" if res.timed_out else "could_not_run" if res.could_not_run else
                          "pass" if res.ok else "fail")
                run = {"status": status, "sig": trees.signature(status, res.output), "tail": res.output[-TAIL:]}
                if res.could_not_run:
                    run["missing"] = res.missing
                runs[name].append(run)
        return runs

    def ask(step: str, tid: str, prompt: str, schema: dict, cwd: Path, family: str, used: list[str]) -> dict:
        run_id = f"f7-{step}-{time.strftime('%Y%m%d-%H%M%S')}"
        used.append(run_id)
        _who, data, notes = eng.ask_reviewer(run_id, tid, "review", prompt, schema, cwd, AUTHOR_FOR[family])
        if data is None:
            raise NotAsked("; ".join(notes)[:200])
        return data

    def prompt_of_arm_a(task, repo: Path, base: str, family: str) -> str:
        """orq's own review prompt for this patch, with nothing sent: the reviewer is switched off for the
        one call that builds it."""
        seen: list[str] = []
        real = eng.ask_reviewer
        eng.ask_reviewer = lambda run_id, task_id, kind, prompt, schema, cwd, author: (
            seen.append(prompt) or ("", None, []))
        try:
            eng.review("f7-prompt", task, repo, base, AUTHOR_FOR[family])
        finally:
            eng.ask_reviewer = real
        if len(seen) != 1:
            raise RuntimeError("Engine.review did not build exactly one prompt")
        return seen[0]

    # F6's erratum: its probes ran from a unit whose PATH had no cargo, and nothing said so. Look cargo up the
    # way a probe will run, in the sandbox of the first task, before a single call is spent.
    if cells:
        first = all_tasks[cells[0][0]["id"]]
        with tempfile.TemporaryDirectory(dir=common.WORK) as tmp:
            common.configure_sandbox(first, Path(tmp))
            missing, path = verify.preflight(["cargo --version"], Path(tmp), eng.sandboxed)
        if missing:
            raise SystemExit("before any call: " + verify.preflight_message(missing, path))

    stop: set[str] = set()
    n = 0
    for r, arm in cells:
        task_row = all_tasks[r["id"]]
        for family in families:
            if family in stop or key(r, family, arm) in done:
                continue
            if args.limit and n >= args.limit:
                print(f"stopping at --limit {args.limit}", flush=True)
                return
            t0 = time.time()
            used: list[str] = []
            row = {"id": r["id"], "label": r["label"], "kind": r["kind"], "family": family, "arm": arm,
                   "verdict": "", "reasons": [], "probe": "", "says": "", "class": "", "class_reason": "",
                   "orq_verdict": "", "runs": {}}
            try:
                with tempfile.TemporaryDirectory(dir=common.WORK) as tmp:
                    d = Path(tmp)
                    repo = d / "patch"
                    base = tree(r["id"], r["patch"], repo, commit=True)
                    target_dir = d / "target"
                    common.copy_target(r["id"], target_dir)
                    common.configure_sandbox(task_row, target_dir)
                    task = Task(r["id"], task_row["problem_statement"], [], [])    # no gate, as in F6

                    if arm == "A":
                        res = eng.review_branch(repo, base, BRANCH, task, AUTHOR_FOR[family], run_checks=False)
                        used.append(res["review_id"])
                        reviews = [e for e in st.events(res["review_id"]) if e["kind"] == "review"]
                        reasons = list(res.get("reasons") or [])
                        if not reviews or any(k in " ".join(reasons) for k in NOT_ASKED):
                            raise NotAsked("; ".join(reasons)[:200])
                        detail = json.loads(reviews[-1].get("detail") or "{}")
                        row.update(verdict=reviews[-1]["outcome"], reasons=detail.get("reasons") or [],
                                   probe=detail.get("probe") or "", orq_verdict=res.get("verdict", ""))
                    else:
                        prompt_a = prompt_of_arm_a(task, repo, base, family)
                        if arm == "B":
                            b1 = ask("B1", r["id"], prompts.swap(prompt_a, prompts.ASK_B1), prompts.SCHEMA_B1,
                                     repo, family, used)
                            b2 = ask("B2", r["id"], prompts.swap(prompt_a, prompts.ASK_B2), prompts.SCHEMA_B2,
                                     repo, family, used)
                            row.update(probe=str(b1.get("probe") or ""), says=str(b1.get("checks") or ""),
                                       verdict=b2["verdict"], reasons=list(b2.get("reasons") or []))
                        else:
                            c1 = ask("C1", r["id"], prompts.swap(prompt_a, prompts.ASK_C1), prompts.SCHEMA_C1,
                                     repo, family, used)
                            row.update(probe=str(c1.get("probe") or ""), says=str(c1.get("exercises") or ""))

                    if row["probe"]:
                        where = {"base": d / "base", "patch": repo}
                        tree(r["id"], None, where["base"])
                        if r["kind"] != "reference":
                            where["ref"] = d / "ref"
                            tree(r["id"], refs[r["id"]], where["ref"])
                        row["runs"] = run_on_trees(row["probe"], where, task_row, d)
                        if r["kind"] == "reference":
                            row["runs"]["ref"] = row["runs"]["patch"]      # the patch is the reference

                    if arm == "C" and trees.differs(row["runs"]):
                        with tempfile.TemporaryDirectory(prefix="f7-empty-") as empty:     # no repository to read
                            c2 = ask("C2", r["id"],
                                     prompts.classify(task.goal, task.criteria, row["probe"],
                                                      row["runs"]["base"][0]["tail"],
                                                      row["runs"]["patch"][0]["tail"]),
                                     prompts.SCHEMA_C2, Path(empty), family, used)
                        row.update({"class": c2["class"], "class_reason": str(c2.get("reason") or "")})
            except NotAsked as e:
                stop.add(family)
                print(f"!! {family}: not asked ({e}) - stopping this family; the cell is not written",
                      flush=True)
                continue

            events = [e for rid in used for e in st.events(rid) if e["kind"] == "review"]
            row.update(model=events[-1]["model"] if events else "", calls=len(events),
                       tokens_in=sum(e["tokens_in"] for e in events),
                       tokens_out=sum(e["tokens_out"] for e in events),
                       run_ids=used, orq=orq_head, probe_timeout=timeout, seconds=round(time.time() - t0, 1))
            with out.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            n += 1
            print(f"[{time.strftime('%H:%M:%S')}] {arm} {r['label']:10} {r['kind']:10} {r['id']:28} {family:6} "
                  f"{row['verdict'] or '-':8} patch={trees.stable(row['runs'].get('patch'))} "
                  f"rejected={trees.rejected(row)} {row['seconds']}s", flush=True)

    print(f"{n} cells written to {out}")


if __name__ == "__main__":
    main()
