#!/usr/bin/env python3
"""Check trees.py, prompts.py and analyze.py against cases whose answer is known by hand.

No models, no sandbox, no Rust: this runs anywhere. It covers what decides a number - what a command says once
it ran on three trees, what counts as a rejection in each arm, that the requests of B and C are arm A's prompt
with one sentence replaced, and the decision rules of CRITERIA.pt.md 5 - on made-up cells with counts chosen so
the right answer can be worked out on paper.

It writes nothing in data/: analyze.py is pointed at a temporary directory.

  python3 check_analyze.py
"""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
from pathlib import Path

CODE = Path(__file__).resolve().parent
sys.path.insert(0, str(CODE))
import prompts  # noqa: E402
import trees  # noqa: E402

_spec = importlib.util.spec_from_file_location("f7_analyze", CODE / "analyze.py")
an = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(an)

fails: list[str] = []


def check(name: str, got, want) -> None:
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")
    print(f"{'ok  ' if got == want else 'FAIL'} {name}")


def tree(*statuses: str, sig: str | None = None) -> list[dict]:
    return [{"status": s, "sig": sig or s, "tail": ""} for s in statuses]


def runs(base: str, patch: str, ref: str) -> dict:
    """Two runs that agree on each tree; the signature is the status, so trees that differ in status differ."""
    return {"base": tree(base, base), "patch": tree(patch, patch), "ref": tree(ref, ref)}


def cell(i: int, label: str, arm: str, reject: bool, family: str = "agy", kind: str | None = None,
         r: dict | None = None) -> dict:
    """A cell that is rejected or not by the rule of its arm."""
    kind = kind or ("reference" if label == "right" else "drop_hunk")
    if r is None:
        # right patch: the patch is the reference, so a failing command fails on both
        r = (runs("fail", "fail", "fail") if label == "right" else runs("fail", "fail", "pass")) if reject \
            else runs("fail", "pass", "pass")
    row = {"id": f"t{i}", "label": label, "kind": kind, "family": family, "arm": arm, "probe": "cmd",
           "says": "", "reasons": [], "verdict": "", "class": "", "class_reason": "", "orq_verdict": "",
           "runs": r, "calls": 1, "tokens_in": 1, "tokens_out": 1, "model": "m", "orq": "abc"}
    if arm == "C":
        row["class"] = "CONTRARY" if reject else "REQUIRED"
        row["runs"] = runs("pass", "fail", "pass")          # a difference is shown either way
    else:
        row["verdict"] = "SUSPECT" if reject else "APPROVE"
    return row


def run(rows: list[dict]) -> dict:
    with tempfile.TemporaryDirectory(prefix="f7-check-") as t:
        an.DATA = Path(t)
        an.F6 = Path(t) / "no-f6"                           # no retest against real data from here
        (an.DATA / "cells.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        an.main()
        return json.loads((an.DATA / "summary.json").read_text(encoding="utf-8"))


def corpus(reject: dict[str, tuple[set, set]], right: int = 20, wrong: int = 10) -> list[dict]:
    """reject[arm] = (indices of right patches rejected, indices of wrong patches rejected)."""
    rows = []
    for arm, (r_idx, w_idx) in reject.items():
        rows += [cell(i, "right", arm, i in r_idx) for i in range(right)]
        rows += [cell(100 + i, "wrong", arm, i in w_idx) for i in range(wrong)]
    return rows


# --- trees: the oracle -----------------------------------------------------------------------------------------
check("fails on base and patch, passes on reference: a test of the requirement",
      trees.fairness(runs("fail", "fail", "pass")), "requirement_test")
check("passes on base, fails on patch, passes on reference: a regression",
      trees.fairness(runs("pass", "fail", "pass")), "regression")
check("fails on the reference too: unfair", trees.fairness(runs("pass", "fail", "fail")), "unfair")
check("passes on the patch: confirms nothing", trees.fairness(runs("fail", "pass", "pass")), "not_confirmed")
check("the reference ran out of time: undetermined",
      trees.fairness(runs("fail", "fail", "timeout")), "undetermined")
check("two runs on the patch disagree: confirms nothing",
      trees.fails_on_patch({"patch": tree("fail", "pass")}), False)
check("a timeout on the patch confirms nothing", trees.fails_on_patch({"patch": tree("timeout", "timeout")}), False)
check("no runs at all confirm nothing", trees.fails_on_patch({}), False)
check("a command that could not run on the patch confirms nothing (F6's erratum)",
      trees.fails_on_patch({"patch": tree("could_not_run", "could_not_run")}), False)
check("so a SUSPECT whose command could not run is not a rejection", trees.rejected(
    dict(cell(1, "right", "A", True), runs=runs("could_not_run", "could_not_run", "could_not_run"))), False)
check("it could not run on the reference: undetermined, not fair",
      trees.fairness(runs("fail", "fail", "could_not_run")), "undetermined")
check("C: it ran on the base and could not run on the patch: no difference in behaviour",
      trees.differs(runs("pass", "could_not_run", "pass")), False)
check("C: it timed out on the patch: no difference in behaviour", trees.differs(runs("pass", "timeout", "pass")),
      False)

check("same exit status, different output: a difference",
      trees.differs({"base": tree("pass", "pass", sig="x"), "patch": tree("pass", "pass", sig="y")}), True)
check("same behaviour: no difference",
      trees.differs({"base": tree("pass", "pass", sig="x"), "patch": tree("pass", "pass", sig="x")}), False)
check("a tree that disagrees with itself shows no difference",
      trees.differs({"base": [{"status": "pass", "sig": "x"}, {"status": "pass", "sig": "z"}],
                     "patch": tree("pass", "pass", sig="y")}), False)

check("A: SUSPECT and the command fails", trees.rejected(cell(1, "wrong", "A", True)), True)
check("A: SUSPECT but the command passes", trees.rejected(
    dict(cell(1, "wrong", "A", True), runs=runs("fail", "pass", "pass"))), False)
check("B: the command fails but the verdict is APPROVE", trees.rejected(
    dict(cell(1, "wrong", "B", False), runs=runs("fail", "fail", "pass"))), False)
check("C: a difference called CONTRARY", trees.rejected(cell(1, "wrong", "C", True)), True)
check("C: a difference called NOT_STATED", trees.rejected(dict(cell(1, "wrong", "C", True), **{"class": "NOT_STATED"})),
      False)
check("C: CONTRARY with no difference shown", trees.rejected(
    dict(cell(1, "wrong", "C", True), runs=runs("pass", "pass", "pass"))), False)

a = "$ cargo test x\n   Compiling foo v0.1.0 (/tmp/orq-probe-ab12/ws)\ntest b ... ok\ntest a ... ok\n" \
    "    Finished test in 3.21s\ntest result: ok. 2 passed; finished in 0.04s\n[exit:0]"
b = "$ cargo test x\n   Compiling foo v0.1.0 (/tmp/orq-probe-zz99/ws)\ntest a ... ok\ntest b ... ok\n" \
    "    Finished test in 9.90s\ntest result: ok. 2 passed; finished in 1.50s\n[exit:0]"
check("copy path, timings, cargo progress and test order do not make two runs differ",
      trees.signature("pass", a), trees.signature("pass", b))
check("a test that fails does",
      trees.signature("pass", a) == trees.signature("pass", a.replace("b ... ok", "b ... FAILED")), False)

# --- prompts: one sentence replaced, nothing else ---------------------------------------------------------------
PROMPT_A = f"You are a read-only code reviewer. The gate passed.\n{prompts.ASK_A}\n\nRequirement: R\n\nDiff:\n+x\n"
for name, ask in (("B1", prompts.ASK_B1), ("B2", prompts.ASK_B2), ("C1", prompts.ASK_C1)):
    got = prompts.swap(PROMPT_A, ask)
    check(f"{name}: the rest of the prompt is arm A's, character for character",
          got.replace(ask, prompts.ASK_A), PROMPT_A)
    check(f"{name}: arm A's request is gone", prompts.ASK_A in got, False)
check("B1 and C1 ask for no verdict", any(w in prompts.ASK_B1 + prompts.ASK_C1 for w in ("SUSPECT", "APPROVE")),
      False)
try:
    prompts.swap("a prompt orq changed", prompts.ASK_B1)
    check("a prompt without the sentence is refused", "accepted", "refused")
except RuntimeError:
    check("a prompt without the sentence is refused", "refused", "refused")
c2 = prompts.classify("R", ["c"], "cmd", "before", "after")
check("the classifier of C is not shown a diff", "Diff" in c2 or "+x" in c2, False)

# --- analysis ---------------------------------------------------------------------------------------------------
check("Holm, both pass", an.holm({"B": 0.01, "C": 0.04}), {"B": 0.02, "C": 0.04})
check("Holm, the smaller drags the larger up", an.holm({"B": 0.03, "C": 0.04}), {"B": 0.06, "C": 0.06})

# A rejects 10 of 20 correct patches and all 10 wrong. B rejects 1 of those 10 and 8 wrong.
# C rejects the same 10 correct patches as A and all 10 wrong.
s = run(corpus({"A": (set(range(10)), set(range(10))), "B": ({0}, set(range(8))),
                "C": (set(range(10)), set(range(10)))}))["families"]["agy"]
check("A: false confirmation 10/20", s["arms"]["A"]["false_confirmation"]["k"], 10)
check("B: false confirmation 1/20", s["arms"]["B"]["false_confirmation"]["k"], 1)
check("A vs B table", [s["comparisons"]["A_vs_B"][k] for k in ("both", "only_A", "only_other", "neither")],
      [1, 9, 0, 10])
check("A vs B: exact McNemar on 9 against 0", s["comparisons"]["A_vs_B"]["p_mcnemar"], round(2 / 512, 4))
check("A vs B: Holm doubles the smaller p", s["comparisons"]["A_vs_B"]["p_holm"], round(4 / 512, 4))
check("A vs B: the difference is A minus B", s["comparisons"]["A_vs_B"]["difference"][0], 0.45)
check("A vs B: detection fell by 2", s["comparisons"]["A_vs_B"]["detection_drop"], 2)
check("H1 confirmed: significant, and detection fell by no more than 5",
      s["hypotheses"]["H1_asking_blind_confirms_fewer_false_alarms"], "confirmed")
check("H2 refuted: C rejects exactly what A rejects",
      s["hypotheses"]["H2_the_differential_request_confirms_fewer_false_alarms"], "refuted")
check("arm A at 50% is just outside F6's interval for agy (15 of 43 after the erratum: 22% to 50%)",
      s["baseline_reproduces_F6"]["stable"], False)
check("F6's base is the rerun with cargo present", s["baseline_reproduces_F6"]["f6"], [15, 43])
check("A: every command that failed on a wrong patch tested the requirement",
      s["arms"]["A"]["fairness_on_wrong"], {"requirement_test": 10})

# The same, but B catches only 4 wrong patches: 6 fewer than A.
s = run(corpus({"A": (set(range(10)), set(range(10))), "B": ({0}, set(range(4)))}))["families"]["agy"]
check("H1 is a trade when detection falls by more than 5",
      s["hypotheses"]["H1_asking_blind_confirms_fewer_false_alarms"].startswith("trade"), True)

# A rejects 5 of 20, B rejects 2 of those: 3 against 0 is not significant and the interval is wide.
s = run(corpus({"A": (set(range(5)), set(range(10))), "B": ({0, 1}, set(range(10)))}))["families"]["agy"]
check("H1 unanswered on 3 against 0", s["hypotheses"]["H1_asking_blind_confirms_fewer_false_alarms"],
      "unanswered")
check("arm A at 25% is inside F6's interval", s["baseline_reproduces_F6"]["stable"], True)

# B rejects more correct patches than A.
s = run(corpus({"A": ({0}, set(range(10))), "B": (set(range(10)), set(range(10)))}))["families"]["agy"]
check("H1 refuted when the blind arm confirms more",
      s["hypotheses"]["H1_asking_blind_confirms_fewer_false_alarms"].startswith("refuted"), True)
check("arm A at 5% is outside F6's interval", s["baseline_reproduces_F6"]["stable"], False)

# Three commands that failed on a wrong patch fail on the reference too.
rows = corpus({"A": (set(), set(range(10)))})
for r in rows:
    if r["label"] == "wrong" and r["id"] in ("t100", "t101", "t102"):
        r["runs"] = runs("pass", "fail", "fail")
s = run(rows)["families"]["agy"]
check("A: 3 of 10 commands on wrong patches are unfair", [s["arms"]["A"]["unfair_on_wrong"][k] for k in ("k", "n")],
      [3, 10])
check("an unfair command still rejects: the rule is orq's, the oracle only reads it",
      s["arms"]["A"]["confirmed_detection"]["k"], 10)

# A patch only one arm answered is left out of the comparison, not counted as approved.
rows = corpus({"A": (set(range(10)), set()), "B": (set(), set())})
rows = [r for r in rows if not (r["arm"] == "B" and r["id"] in ("t0", "t1"))]
s = run(rows)["families"]["agy"]
check("pairs are the patches both arms answered", s["comparisons"]["A_vs_B"]["right_patches"], 18)
check("and only those are compared", s["comparisons"]["A_vs_B"]["only_A"], 8)

# Every command of arm A could not run: nothing is rejected, and the summary says how many and which program.
rows = corpus({"A": (set(range(10)), set(range(10)))})
for r in rows:
    if r["verdict"] == "SUSPECT":
        r["runs"] = {t: [{"status": "could_not_run", "sig": "x", "tail": "", "missing": "cargo"}] * 2
                     for t in trees.TREES}
s = run(rows)["families"]["agy"]["arms"]["A"]
check("commands that could not run reject nothing",
      [s["false_confirmation"]["k"], s["confirmed_detection"]["k"]], [0, 0])
check("and are counted, with the program", [s["trees_could_not_run"], s["programs_missing"]], [60, {"cargo": 60}])

print()
print("ALL OK" if not fails else f"{len(fails)} FAILED:\n" + "\n".join(fails))
sys.exit(1 if fails else 0)
