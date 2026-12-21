#!/usr/bin/env python3
"""Read data/pilot.jsonl: one line per cell, then the mechanical checks of RUNBOOK.pt.md.

The pilot answers one question: does the machinery work? So this prints what ran and what did not, and never a
rate of rejection. The pilot patches have no label; a rate from them would mean nothing, and looking at one
before the freeze is exactly what the freeze is there to prevent.

  python3 read_pilot.py [--tails]      # --tails also prints the end of each output, to read failures
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import trees  # noqa: E402

WANT_CALLS = {"A": (1,), "B": (2,), "C": (1, 2)}
# What a sandbox without the task's toolchain prints. Any of these on the BASE tree is the machine, not the patch.
ENVIRONMENT = ("toolchain", "rustup", "command not found", "No such file or directory", "could not find `Cargo.toml`",
               "error: no override", "failed to download", "Blocking waiting")


def main() -> None:
    f = HERE.parent / "data/pilot.jsonl"
    rows = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()]
    problems: list[str] = []
    statuses: Counter = Counter()

    print(f"{len(rows)} cells   orq {sorted({r['orq'] for r in rows})}   models {sorted({r['model'] for r in rows})}"
          f"   probe_timeout {sorted({r['probe_timeout'] for r in rows})}")
    print(f"{'arm':3} {'task':26} {'calls':>5} {'verdict':8} {'base':9} {'patch':9} {'ref':9} {'class':10} {'s':>6}")
    for r in sorted(rows, key=lambda r: (r["id"], r["arm"])):
        name = f"{r['arm']} {r['id']}"
        st = {t: trees.stable(r["runs"].get(t)) for t in trees.TREES}
        print(f"{r['arm']:3} {r['id']:26} {r['calls']:>5} {r['verdict'] or '-':8} {st['base']:9} {st['patch']:9} "
              f"{st['ref']:9} {r['class'] or '-':10} {r['seconds']:>6}")
        if "--tails" in sys.argv and r["probe"]:
            print(f"      $ {r['probe'][:300]}")
            for t in trees.TREES:
                if r["runs"].get(t):
                    print(f"      [{t}] " + r["runs"][t][0]["tail"][-400:].replace("\n", "\n            "))
        for t in trees.TREES:
            if r["runs"].get(t):
                statuses[st[t]] += 1

        if r["calls"] not in WANT_CALLS[r["arm"]]:
            problems.append(f"{name}: {r['calls']} calls, expected {WANT_CALLS[r['arm']]}")
        if r["arm"] == "B" and not r["probe"]:
            problems.append(f"{name}: B1 wrote no command")
        if r["arm"] in ("A", "B") and r["verdict"] not in ("APPROVE", "SUSPECT"):
            problems.append(f"{name}: verdict {r['verdict']!r}")
        if r["arm"] == "A" and r["verdict"] == "SUSPECT" and not r["probe"]:
            problems.append(f"{name}: SUSPECT but the review event holds no command (orq older than f6aecc7?)")
        if r["arm"] == "A" and r["probe"] and (r["orq_verdict"] == "rejected") != trees.rejected(r) \
                and st["patch"] != "unstable":
            problems.append(f"{name}: orq said {r['orq_verdict']}, the study's own runs say "
                            f"rejected={trees.rejected(r)}")
        if r["arm"] == "C" and trees.differs(r["runs"]) != bool(r["class"]):
            problems.append(f"{name}: difference shown is {trees.differs(r['runs'])} but class is {r['class']!r}")
        for t in trees.TREES:
            if st[t] == "could_not_run":
                prog = r["runs"][t][0].get("missing") or "?"
                problems.append(f"{name}: on {t} the command could not run (program {prog!r}). If it is cargo, "
                                "it is the machine; if the reviewer named a program that is not installed, it is "
                                "an answer and stays")
        if r["probe"] and set(r["runs"]) != set(trees.TREES):
            problems.append(f"{name}: ran on {sorted(r['runs'])}, not on the three trees")
        base = (r["runs"].get("base") or [{}])[0].get("tail", "")
        hit = next((w for w in ENVIRONMENT if w in base), "")
        if hit and st["base"] == "fail":
            problems.append(f"{name}: the base tree failed and its output mentions {hit!r}: read it (--tails)")

    ran = sum(statuses.values())
    print(f"\ntrees run: {ran}   " + "   ".join(f"{k} {v}" for k, v in sorted(statuses.items())))
    if ran and statuses["could_not_run"] / ran > 0.2:
        problems.append(f"{statuses['could_not_run']} of {ran} trees could not run: this is the machine (F6's erratum)")
    if ran and statuses["pass"] == 0:
        problems.append("no command passed on any tree: this is the sandbox or the toolchain, not the patches")
    if ran and statuses["timeout"] / ran > 0.2:
        problems.append(f"{statuses['timeout']} of {ran} trees timed out: raise review.probe_timeout before the freeze")
    if ran and statuses["unstable"] / ran > 0.2:
        problems.append(f"{statuses['unstable']} of {ran} trees disagree with themselves: read them (--tails)")
    missing = {(a, f) for a in "ABC" for f in {r["family"] for r in rows}} - {(r["arm"], r["family"]) for r in rows}
    if missing:
        problems.append(f"no cell at all for {sorted(missing)}")

    print()
    print("mechanics: nothing to fix" if not problems else "mechanics: TO READ\n  " + "\n  ".join(problems))
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
