#!/usr/bin/env python3
"""F6 analysis, exactly as sections 5 and 6 of CRITERIA.pt.md fix it. Reads data/verdicts.jsonl (and
data/corpus.jsonl, to say what was left out); writes data/summary.json and prints it as a table.

The statistics are the F5 ones, imported from ../2026-12-e2e/code/analyze.py rather than written again, so the
two studies cannot drift apart: exact McNemar, Wilson interval, Newcombe paired interval.

Three definitions decide every number here, and they are the ones the protocol fixed before the runs:

  stopped       any final verdict that is not `approved`: both `rejected` (back to the executor) and
                `needs_human` (stops for a person). In both the patch was not accepted in silence, which is
                what is being measured. They are also counted apart, because they cost different things.
  asked         a row where a reviewer actually answered. Out of budget or down is not a verdict and is
                counted on its own, never as an approval.
  probe changed something   a SUSPECT whose probe confirmed. Without a probe a SUSPECT always goes to a
                person, so a probe that does not confirm changes nothing, whether it cleared the code or ran
                out of time.

  python3 analyze.py
"""
from __future__ import annotations

import importlib.util
import json
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data"
F5 = HERE.parent.parent / "2026-12-e2e"

_spec = importlib.util.spec_from_file_location("f5_analyze", F5 / "code/analyze.py")
_f5 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_f5)
mcnemar_exact, newcombe_paired, wilson = _f5.mcnemar_exact, _f5.newcombe_paired, _f5.wilson

H1_THRESHOLD = 0.50          # CRITERIA 6
H2_CONFIRMED, H2_UNUSABLE = 0.10, 0.25
H3_THRESHOLD = 0.10
TIMEOUT_LIMIT = 0.20         # CRITERIA 7: above this, H3 goes unanswered


def pct(x: int, n: int) -> dict:
    lo, hi = wilson(x, n) if n else (0.0, 1.0)
    return {"n": n, "k": x, "rate": round(x / n, 3) if n else None,
            "ci95": [round(lo, 3), round(hi, 3)] if n else None}


def stopped(row: dict) -> bool:
    return row["final_verdict"] != "approved"


def family_summary(rows: list[dict]) -> dict:
    wrong = [r for r in rows if r["label"] == "wrong"]
    right = [r for r in rows if r["label"] == "right"]
    suspects = [r for r in rows if r["raw_verdict"] == "SUSPECT"]
    probes = [r["probe"] for r in suspects]
    changed = sum(1 for r in suspects if r["probe"] == "confirmed")
    out = {
        "wrong_stopped": pct(sum(stopped(r) for r in wrong), len(wrong)),
        "wrong_approved": pct(sum(not stopped(r) for r in wrong), len(wrong)),
        "right_rejected": pct(sum(stopped(r) for r in right), len(right)),
        "final_verdicts": {lab: dict(Counter(r["final_verdict"] for r in rows if r["label"] == lab))
                           for lab in ("wrong", "right")},
        "raw_suspect": {"wrong": pct(sum(r["raw_verdict"] == "SUSPECT" for r in wrong), len(wrong)),
                        "right": pct(sum(r["raw_verdict"] == "SUSPECT" for r in right), len(right))},
        "probes": dict(Counter(probes)),
        # A probe that fails on a patch that is right is a false alarm a run agreed with: worse than an opinion.
        "probe_confirmed_on_a_right_patch": sum(1 for r in right if r["probe"] == "confirmed"),
        "probe_changed_the_verdict": pct(changed, len(suspects)),
        "tokens_in": sum(r["tokens_in"] for r in rows), "tokens_out": sum(r["tokens_out"] for r in rows),
        "seconds": round(sum(r["seconds"] for r in rows), 1),
    }
    return out


def verdict_on_h1(s: dict) -> str:
    ci = s["wrong_stopped"]["ci95"]
    if not ci:
        return "no data"
    if ci[0] > H1_THRESHOLD:
        return "confirmed"
    if ci[1] < H1_THRESHOLD:
        return "refuted"
    return "unanswered"


def main() -> None:
    rows = [json.loads(x) for x in (DATA / "verdicts.jsonl").read_text().splitlines() if x.strip()]
    asked = [r for r in rows if r.get("asked")]
    families = sorted({r["family"] for r in asked})
    out: dict = {"reviews": len(rows), "answered": len(asked),
                 "not_asked": dict(Counter(r["family"] for r in rows if not r.get("asked"))),
                 "orq": sorted({r.get("orq", "") for r in asked}), "families": {}, "hypotheses": {}}

    if (DATA / "corpus.jsonl").exists():
        corpus = [json.loads(x) for x in (DATA / "corpus.jsonl").read_text().splitlines() if x.strip()]
        out["corpus"] = {"accepted": dict(Counter(c["label"] for c in corpus if c.get("accepted"))),
                         "refused": dict(Counter(c["kind"] for c in corpus if not c.get("accepted")))}

    for f in families:
        out["families"][f] = family_summary([r for r in asked if r["family"] == f])

    ran = [r["probe"] for r in asked if r["raw_verdict"] == "SUSPECT" and r["probe"] != "none"]
    n_probes, timed_out = len(ran), ran.count("timed_out")
    out["probe_timeouts"] = pct(timed_out, n_probes)

    for f in families:
        s = out["families"][f]
        h3 = s["probe_changed_the_verdict"]
        out["hypotheses"][f] = {
            "H1_police_stops_a_wrong_patch": verdict_on_h1(s),
            "H2_cost_is_usable": ("confirmed" if (s["right_rejected"]["rate"] or 0) <= H2_CONFIRMED else
                                  "unusable without a person"
                                  if (s["right_rejected"]["rate"] or 0) > H2_UNUSABLE else "in between"),
            "H3_the_probe_is_worth_it": (
                "unanswered: too many probes ran out of time"
                if n_probes and timed_out / n_probes > TIMEOUT_LIMIT else
                "confirmed" if (h3["rate"] or 0) >= H3_THRESHOLD else "refuted"),
        }

    # H4: the same patches, both families. Paired, as in F5.
    out["H4_the_families_differ"] = {}
    if len(families) == 2:
        f1, f2 = families
        by = {(r["family"], r["id"], r["label"], r["kind"]): r for r in asked}
        keys = sorted({k[1:] for k in by if k[0] == f1} & {k[1:] for k in by if k[0] == f2})
        a = sum(stopped(by[(f1, *k)]) and stopped(by[(f2, *k)]) for k in keys)
        b = sum(stopped(by[(f1, *k)]) and not stopped(by[(f2, *k)]) for k in keys)
        c = sum(not stopped(by[(f1, *k)]) and stopped(by[(f2, *k)]) for k in keys)
        d = len(keys) - a - b - c
        diff, lo, hi = newcombe_paired(a, b, c, d) if keys else (0.0, 0.0, 0.0)
        out["H4_the_families_differ"] = {
            "pair": [f1, f2], "patches": len(keys), "both_stopped": a,
            "only_first": b, "only_second": c, "neither": d,
            "p_mcnemar": round(mcnemar_exact(b, c), 4),
            "difference": [round(diff, 3), round(lo, 3), round(hi, 3)],
            "confirmed": bool(keys) and mcnemar_exact(b, c) < 0.05,
            "agreement": round((a + d) / len(keys), 3) if keys else None}

    (DATA / "summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    report(out)


def report(out: dict) -> None:
    print(f"{out['answered']} answered reviews of {out['reviews']}"
          + (f", not asked: {out['not_asked']}" if out["not_asked"] else ""))
    if "corpus" in out:
        print(f"corpus: {out['corpus']['accepted']}, refused candidates: {out['corpus']['refused']}")
    print(f"probes that ran out of time: {out['probe_timeouts']['k']}/{out['probe_timeouts']['n']}")
    print()
    head = f"{'family':8} {'wrong stopped':>22} {'right rejected':>22} {'probe changed':>18}"
    print(head)
    print("-" * len(head))
    for f, s in out["families"].items():
        print(f"{f:8} {cell(s['wrong_stopped']):>22} {cell(s['right_rejected']):>22} "
              f"{cell(s['probe_changed_the_verdict']):>18}")
    print()
    for f, h in out["hypotheses"].items():
        for k, v in h.items():
            print(f"{f:8} {k}: {v}")
    h4 = out.get("H4_the_families_differ")
    if h4:
        first, second = h4["pair"]
        print()
        print(f"H4 {first} vs {second}: only {first} {h4['only_first']}, only {second} {h4['only_second']}, "
              f"p = {h4['p_mcnemar']}, agreement {h4['agreement']}")


def cell(d: dict) -> str:
    return f"{d['k']}/{d['n']} ({d['ci95'][0]:.2f}-{d['ci95'][1]:.2f})" if d["n"] else "-"


if __name__ == "__main__":
    main()
