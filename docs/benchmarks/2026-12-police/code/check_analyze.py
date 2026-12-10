#!/usr/bin/env python3
"""Check analyze.py against data whose answer is known by hand.

The analysis is where a study can go wrong without anyone noticing: the runs look fine, the numbers look fine,
and a definition is off. So the three definitions that decide every number - stopped, asked, and what the probe
changed - and the decision rules of CRITERIA.pt.md 6 are checked here on made-up verdicts with counts chosen so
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
_spec = importlib.util.spec_from_file_location("f6_analyze", CODE / "analyze.py")
an = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(an)

fails: list[str] = []


def row(i, label, family, final, raw="APPROVE", probe="none", asked=True, kind="k") -> dict:
    return {"id": f"t{i}", "label": label, "kind": kind, "family": family, "asked": asked,
            "raw_verdict": raw, "final_verdict": final, "probe": probe, "reasons": [], "reviewer": family,
            "model": "m", "tokens_in": 1, "tokens_out": 1, "review_id": "r", "orq": "abc", "seconds": 1.0}


def run(rows: list[dict]) -> dict:
    with tempfile.TemporaryDirectory(prefix="f6-check-") as t:
        an.DATA = Path(t)
        (an.DATA / "verdicts.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        an.main()
        return json.loads((an.DATA / "summary.json").read_text())


def check(name: str, got, want) -> None:
    ok = got == want
    if not ok:
        fails.append(f"{name}: got {got!r}, want {want!r}")
    print(("  ok   " if ok else "  FAIL ") + f"{name}: {got!r}")


def main() -> None:
    print("\n1. the police stops most wrong patches and almost no right one")
    rows = ([row(i, "wrong", "agy", "rejected", raw="SUSPECT", probe="confirmed") for i in range(34)] +
            [row(100 + i, "wrong", "agy", "approved") for i in range(6)] +
            [row(200 + i, "right", "agy", "approved") for i in range(39)] +
            [row(300, "right", "agy", "needs_human", raw="SUSPECT", probe="not_confirmed")])
    s = run(rows)
    f, h = s["families"]["agy"], s["hypotheses"]["agy"]
    check("wrong stopped", (f["wrong_stopped"]["k"], f["wrong_stopped"]["n"]), (34, 40))
    check("wrong approved", f["wrong_approved"]["k"], 6)
    check("right rejected", (f["right_rejected"]["k"], f["right_rejected"]["n"]), (1, 40))
    check("needs_human counts as stopped", f["final_verdicts"]["right"], {"approved": 39, "needs_human": 1})
    check("the probe changed the verdict", (f["probe_changed_the_verdict"]["k"],
                                            f["probe_changed_the_verdict"]["n"]), (34, 35))
    check("H1", h["H1_police_stops_a_wrong_patch"], "confirmed")
    check("H2", h["H2_cost_is_usable"], "confirmed")
    check("H3", h["H3_the_probe_is_worth_it"], "confirmed")

    print("\n2. the police misses nearly everything and cries wolf")
    rows = ([row(i, "wrong", "agy", "approved") for i in range(36)] +
            [row(100 + i, "wrong", "agy", "rejected", raw="SUSPECT", probe="confirmed") for i in range(4)] +
            [row(200 + i, "right", "agy", "needs_human", raw="SUSPECT", probe="not_confirmed")
             for i in range(12)] +
            [row(300 + i, "right", "agy", "approved") for i in range(28)])
    s = run(rows)
    check("H1", s["hypotheses"]["agy"]["H1_police_stops_a_wrong_patch"], "refuted")
    check("H2", s["hypotheses"]["agy"]["H2_cost_is_usable"], "unusable without a person")

    print("\n3. half and half is not an answer, and timeouts stop H3")
    rows = ([row(i, "wrong", "agy", "rejected", raw="SUSPECT", probe="confirmed") for i in range(10)] +
            [row(100 + i, "wrong", "agy", "needs_human", raw="SUSPECT", probe="timed_out") for i in range(10)] +
            [row(200 + i, "wrong", "agy", "approved") for i in range(20)] +
            [row(300 + i, "right", "agy", "approved") for i in range(40)])
    s = run(rows)
    check("H1", s["hypotheses"]["agy"]["H1_police_stops_a_wrong_patch"], "unanswered")
    check("probes that ran out of time", (s["probe_timeouts"]["k"], s["probe_timeouts"]["n"]), (10, 20))
    check("H3", s["hypotheses"]["agy"]["H3_the_probe_is_worth_it"],
          "unanswered: too many probes ran out of time")

    print("\n4. a reviewer that was never asked is not an approval, and the families are paired")
    rows = [row(1, "wrong", "agy", "rejected", raw="SUSPECT", probe="confirmed"),
            row(1, "wrong", "claude", "approved"),
            row(2, "wrong", "agy", "approved"),
            row(2, "wrong", "claude", "rejected", raw="SUSPECT", probe="confirmed"),
            row(3, "right", "agy", "approved"),
            row(3, "right", "claude", "approved"),
            row(4, "wrong", "claude", "needs_human", asked=False)]
    s = run(rows)
    check("answered reviews", s["answered"], 6)
    check("not asked", s["not_asked"], {"claude": 1})
    check("the unasked row is counted nowhere else", s["families"]["claude"]["wrong_stopped"]["n"], 2)
    h4 = s["H4_the_families_differ"]
    check("H4 only the first", h4["only_first"], 1)
    check("H4 only the second", h4["only_second"], 1)
    check("H4 agreement", h4["agreement"], round(1 / 3, 3))

    print("\n" + ("ALL OK" if not fails else "FAILURES:\n" + "\n".join(fails)))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
