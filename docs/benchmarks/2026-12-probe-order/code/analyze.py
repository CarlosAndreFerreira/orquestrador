#!/usr/bin/env python3
"""F7 analysis, as sections 2, 4 and 5 of CRITERIA.pt.md fix it. Reads data/cells.jsonl; writes
data/summary.json and prints it.

The statistics are F5's, imported rather than written again, as F6 did: exact McNemar, Wilson, Newcombe paired.

The definitions that decide every number are in trees.py and nowhere else:

  rejected     the patch was rejected with no person looking (trees.rejected). The primary measure is this on
               correct patches ("false confirmation") and on wrong ones ("confirmed detection"). It is NOT F6's
               "stopped": by that definition a probe cannot lower anything (CRITERIA.pt.md 2).
  fairness     why a command failed on a wrong patch, read against the base and the reference (trees.fairness).

Comparisons are paired by patch and use only the patches both arms answered.

  python3 analyze.py
"""
from __future__ import annotations

import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data"
F6 = HERE.parent.parent / "2026-12-police"
F5 = HERE.parent.parent / "2026-12-e2e"
sys.path.insert(0, str(HERE))
import trees  # noqa: E402

_spec = importlib.util.spec_from_file_location("f5_analyze", F5 / "code/analyze.py")
_f5 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_f5)
mcnemar_exact, newcombe_paired, wilson = _f5.mcnemar_exact, _f5.newcombe_paired, _f5.wilson

ALPHA = 0.05                 # CRITERIA 5, after Holm over the two primary comparisons
MAX_DETECTION_DROP = 5       # patches: past this a gain is a trade
REFUTE_BAND = 0.10           # the whole interval of the difference inside +-10 points refutes
# Correct patches whose probe fails on them, of 43, in F6 as rerun with cargo present (its erratum of
# 2026-12-20; the published 16 and 6 include probes that never started). The base arm A must reproduce.
F6_FALSE_CONFIRMATIONS = {"agy": (15, 43), "claude": (5, 43)}
COMPARED = ("B", "C")


def pct(x: int, n: int) -> dict:
    lo, hi = wilson(x, n) if n else (0.0, 1.0)
    return {"n": n, "k": x, "rate": round(x / n, 3) if n else None,
            "ci95": [round(lo, 3), round(hi, 3)] if n else None}


def patch_key(r: dict) -> tuple:
    return r["id"], r["label"], r["kind"]


def arm_summary(rows: list[dict], arm: str) -> dict:
    right = [r for r in rows if r["label"] == "right"]
    wrong = [r for r in rows if r["label"] == "wrong"]
    out = {
        "false_confirmation": pct(sum(trees.rejected(r) for r in right), len(right)),
        "confirmed_detection": pct(sum(trees.rejected(r) for r in wrong), len(wrong)),
        "detection_by_kind": {k: pct(sum(trees.rejected(r) for r in wrong if r["kind"] == k),
                                     sum(1 for r in wrong if r["kind"] == k))
                              for k in sorted({r["kind"] for r in wrong})},
        "commands_written": {"right": sum(bool(r["probe"]) for r in right),
                             "wrong": sum(bool(r["probe"]) for r in wrong)},
        "calls": sum(r.get("calls", 0) for r in rows),
        "tokens_in": sum(r.get("tokens_in", 0) for r in rows),
        "tokens_out": sum(r.get("tokens_out", 0) for r in rows),
    }
    if arm in ("A", "B"):
        out["raw_suspect"] = {"right": pct(sum(r["verdict"] == "SUSPECT" for r in right), len(right)),
                              "wrong": pct(sum(r["verdict"] == "SUSPECT" for r in wrong), len(wrong))}
        # The command alone as the judge, whatever the verdict said. For B this is every patch.
        out["command_fails_on_patch"] = {
            "right": pct(sum(trees.fails_on_patch(r["runs"]) for r in right), len(right)),
            "wrong": pct(sum(trees.fails_on_patch(r["runs"]) for r in wrong), len(wrong))}
        failing = [r for r in wrong if trees.fails_on_patch(r["runs"])]
        out["fairness_on_wrong"] = dict(Counter(trees.fairness(r["runs"]) for r in failing))
        out["unfair_on_wrong"] = pct(sum(trees.fairness(r["runs"]) == "unfair" for r in failing), len(failing))
    else:
        out["shows_a_difference"] = {"right": pct(sum(trees.differs(r["runs"]) for r in right), len(right)),
                                     "wrong": pct(sum(trees.differs(r["runs"]) for r in wrong), len(wrong))}
        out["classes"] = {lab: dict(Counter(r["class"] for r in rows if r["label"] == lab and r["class"]))
                          for lab in ("right", "wrong")}
        out["exposes_defect_on_wrong"] = pct(sum(trees.exposes_defect(r) for r in wrong), len(wrong))
    unstable = sum(1 for r in rows for t in trees.TREES if trees.stable(r["runs"].get(t)) == "unstable")
    timeouts = sum(1 for r in rows for t in trees.TREES if trees.stable(r["runs"].get(t)) == "timeout")
    out["trees_unstable"], out["trees_timed_out"] = unstable, timeouts
    could_not = [r for r in rows for t in trees.TREES if trees.stable(r["runs"].get(t)) == "could_not_run"]
    out["trees_could_not_run"] = len(could_not)
    out["programs_missing"] = dict(Counter(run.get("missing", "") for r in rows for t in trees.TREES
                                           for run in (r["runs"].get(t) or [])[:1]
                                           if run["status"] == "could_not_run"))
    return out


def compare(a_rows: dict, x_rows: dict) -> dict:
    """Arm A against another arm on the same patches. First = A, second = the other arm, so a positive
    difference means the other arm rejects fewer."""
    def table(label: str) -> tuple[int, int, int, int]:
        keys = sorted(k for k in a_rows if k in x_rows and k[1] == label)
        both = sum(trees.rejected(a_rows[k]) and trees.rejected(x_rows[k]) for k in keys)
        only_a = sum(trees.rejected(a_rows[k]) and not trees.rejected(x_rows[k]) for k in keys)
        only_x = sum(not trees.rejected(a_rows[k]) and trees.rejected(x_rows[k]) for k in keys)
        return both, only_a, only_x, len(keys) - both - only_a - only_x

    a, b, c, d = table("right")
    wa, wb, wc, wd = table("wrong")
    n = a + b + c + d
    diff, lo, hi = newcombe_paired(a, b, c, d) if n else (0.0, -1.0, 1.0)
    return {"right_patches": n, "both": a, "only_A": b, "only_other": c, "neither": d,
            "p_mcnemar": mcnemar_exact(b, c) if n else 1.0,
            "difference": [round(diff, 3), round(lo, 3), round(hi, 3)],
            "wrong_patches": wa + wb + wc + wd, "detection_A": wa + wb, "detection_other": wa + wc,
            "detection_drop": wb - wc}


def holm(ps: dict[str, float]) -> dict[str, float]:
    order = sorted(ps, key=ps.get)
    out, worst = {}, 0.0
    for i, name in enumerate(order):
        worst = max(worst, min(1.0, ps[name] * (len(order) - i)))
        out[name] = worst
    return out


def decide(c: dict, p_holm: float) -> str:
    """The three answers of CRITERIA.pt.md 5, plus the two that are not a plain yes."""
    if not c["right_patches"]:
        return "no data"
    _diff, lo, hi = c["difference"]
    if p_holm < ALPHA and c["only_A"] > c["only_other"]:
        if c["detection_drop"] > MAX_DETECTION_DROP:
            return f"trade: fewer false confirmations, and {c['detection_drop']} fewer wrong patches caught"
        return "confirmed"
    if p_holm < ALPHA:
        return "refuted: the arm confirms more false alarms than A"
    if lo >= -REFUTE_BAND and hi <= REFUTE_BAND:
        return "refuted"
    return "unanswered"


def baseline(family: str, a: dict) -> dict:
    """Arm A has to reproduce F6, or every comparison is read with that warning."""
    if family not in F6_FALSE_CONFIRMATIONS or not a["false_confirmation"]["n"]:
        return {}
    k, n = F6_FALSE_CONFIRMATIONS[family]
    lo, hi = wilson(k, n)
    rate = a["false_confirmation"]["rate"]
    return {"f6": [k, n], "f6_ci95": [round(lo, 3), round(hi, 3)], "now": rate,
            "stable": lo <= rate <= hi}


def retest(family: str, a_rows: dict) -> dict:
    """The same patch, the same reviewer family, the same request, weeks apart: F6's run against arm A.

    F6's own `rejected` cannot be used: most of its probes never started (erratum of 2026-12-20). What a patch
    got then is read from the rerun with cargo present: rejected when its probe was rerun and failed. A patch
    with no recorded probe was approved, or was a SUSPECT whose probe passed."""
    f, rerun = F6 / "data/verdicts.jsonl", F6 / "data/probe_rerun.jsonl"
    if not f.exists() or not rerun.exists():
        return {}
    failed = {(r["id"], r["label"], r["kind"]) for r in map(json.loads, rerun.read_text(encoding="utf-8").splitlines())
              if r["family"] == family and r["patch"]["outcome"] == "failed"}
    then = {(r["id"], r["label"], r["kind"]): (r["id"], r["label"], r["kind"]) in failed
            for r in map(json.loads, f.read_text(encoding="utf-8").splitlines())
            if r.get("asked") and r["family"] == family}
    keys = sorted(set(then) & set(a_rows))
    same = sum(then[k] == trees.rejected(a_rows[k]) for k in keys)
    return {"patches": len(keys), "same": same, "agreement": round(same / len(keys), 3) if keys else None,
            "rejected_then_not_now": sum(then[k] and not trees.rejected(a_rows[k]) for k in keys),
            "rejected_now_not_then": sum(not then[k] and trees.rejected(a_rows[k]) for k in keys)}


def main() -> None:
    rows = [json.loads(x) for x in (DATA / "cells.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    out: dict = {"cells": len(rows), "orq": sorted({r.get("orq", "") for r in rows}),
                 "models": sorted({r.get("model", "") for r in rows}), "families": {}}
    for family in sorted({r["family"] for r in rows}):
        by_arm = {arm: {patch_key(r): r for r in rows if r["family"] == family and r["arm"] == arm}
                  for arm in ("A", "B", "C")}
        f: dict = {"arms": {arm: arm_summary(list(by_arm[arm].values()), arm)
                            for arm in by_arm if by_arm[arm]}}
        comps = {x: compare(by_arm["A"], by_arm[x]) for x in COMPARED if by_arm["A"] and by_arm[x]}
        adjusted = holm({x: c["p_mcnemar"] for x, c in comps.items()})
        names = {"B": "H1_asking_blind_confirms_fewer_false_alarms",
                 "C": "H2_the_differential_request_confirms_fewer_false_alarms"}
        f["comparisons"], f["hypotheses"] = {}, {}
        for x, c in comps.items():
            c["p_mcnemar"], c["p_holm"] = round(c["p_mcnemar"], 4), round(adjusted[x], 4)
            f["comparisons"][f"A_vs_{x}"] = c
            f["hypotheses"][names[x]] = decide(c, adjusted[x])
        if "A" in f["arms"]:
            f["baseline_reproduces_F6"] = baseline(family, f["arms"]["A"])
            f["retest_against_F6"] = retest(family, by_arm["A"])
        out["families"][family] = f

    (DATA / "summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    report(out)


def cell(d: dict) -> str:
    return f"{d['k']}/{d['n']} ({d['ci95'][0]:.2f}-{d['ci95'][1]:.2f})" if d["n"] else "-"


def report(out: dict) -> None:
    print(f"{out['cells']} cells, orq {out['orq']}, models {out['models']}")
    for family, f in out["families"].items():
        print(f"\n{family}")
        head = f"  {'arm':4} {'false confirmation':>24} {'confirmed detection':>24} {'calls':>6}"
        print(head)
        for arm, s in f["arms"].items():
            print(f"  {arm:4} {cell(s['false_confirmation']):>24} {cell(s['confirmed_detection']):>24} "
                  f"{s['calls']:>6}")
        for name, c in f["comparisons"].items():
            print(f"  {name}: only A {c['only_A']}, only the other {c['only_other']}, "
                  f"p = {c['p_mcnemar']} (Holm {c['p_holm']}), difference {c['difference']}, "
                  f"detection drop {c['detection_drop']}")
        for name, v in f["hypotheses"].items():
            print(f"  {name}: {v}")
        for arm in ("A", "B"):
            if arm in f["arms"]:
                print(f"  {arm} commands that failed on a wrong patch: {f['arms'][arm]['fairness_on_wrong']}")
        b = f.get("baseline_reproduces_F6")
        if b:
            print(f"  arm A against F6: {b['now']} now, F6 interval {b['f6_ci95']}: "
                  f"{'stable' if b['stable'] else 'NOT STABLE - read every comparison with this'}")


if __name__ == "__main__":
    main()
