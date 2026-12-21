#!/usr/bin/env python3
"""F9 analysis (CRITERIA.pt.md section 7): data/summary.json and a printed table.

  python3 code/analyze.py            # data/
  python3 code/analyze.py --pilot    # data/pilot/ (never part of the results)
"""
from __future__ import annotations

import importlib.util
import json
import sys
from collections import Counter
from math import comb
from pathlib import Path

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
# F5's wilson, so the studies cannot drift apart (loaded by path: this file has the same module name)
_spec = importlib.util.spec_from_file_location("f5_analyze", BENCH.parent / "2026-12-e2e" / "code" / "analyze.py")
_f5 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_f5)
wilson = _f5.wilson

INVALID = ("invalid_compile", "invalid_assert", "invalid_other")
ACCEPTED = ("valid",) + INVALID


def rows(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def pct(k: int, n: int) -> dict:
    lo, hi = wilson(k, n) if n else (0.0, 1.0)
    return {"k": k, "n": n, "rate": round(k / n, 3) if n else None, "ci95": [round(lo, 3), round(hi, 3)]}


def newcombe(k1: int, n1: int, k2: int, n2: int) -> tuple[float, float, float]:
    """Difference p1 - p2 of two independent proportions, Newcombe's hybrid score interval (method 10)."""
    p1, p2 = k1 / n1, k2 / n2
    l1, u1 = wilson(k1, n1)
    l2, u2 = wilson(k2, n2)
    d = p1 - p2
    return d, d - ((p1 - l1) ** 2 + (u2 - p2) ** 2) ** 0.5, d + ((u1 - p1) ** 2 + (p2 - l2) ** 2) ** 0.5


def fisher(a: int, b: int, c: int, d: int) -> float:
    """Two-sided Fisher exact test of [[a, b], [c, d]]: the sum of the tables no more likely than this one."""
    r1, c1, n = a + b, a + c, a + b + c + d

    def p(x: int) -> float:
        return comb(c1, x) * comb(n - c1, r1 - x) / comb(n, r1)
    obs = p(a)
    return min(1.0, sum(p(x) for x in range(max(0, r1 + c1 - n), min(r1, c1) + 1) if p(x) <= obs * (1 + 1e-9)))


def three_way(lo: float, hi: float, bar: float) -> str:
    return "confirmed" if lo > bar else ("refuted" if hi < bar else "open")


def h2(reviews: list[dict], family: str) -> dict:
    rv = [r for r in reviews if r["family"] == family]
    inv = [r for r in rv if r["class"] in INVALID]
    val = [r for r in rv if r["class"] == "valid"]
    ki, kv = sum(r["verdict"] == "INVALID" for r in inv), sum(r["verdict"] == "INVALID" for r in val)
    out = {"on_invalid": pct(ki, len(inv)), "on_valid": pct(kv, len(val))}
    if len(inv) < 5 or not val:
        out["verdict"] = "open (fewer than 5 invalid tests)" if len(inv) < 5 else "open (no valid tests)"
        return out
    d, lo, hi = newcombe(ki, len(inv), kv, len(val))
    p = fisher(ki, len(inv) - ki, kv, len(val) - kv)
    out |= {"difference": round(d, 3), "ci95": [round(lo, 3), round(hi, 3)], "fisher_p": round(p, 4)}
    out["verdict"] = ("confirmed" if d >= 0.30 and p < 0.05 else "refuted" if hi < 0.30 else "open")
    return out


def main() -> None:
    data = BENCH / "data" / ("pilot" if "--pilot" in sys.argv else "")
    harness = {r["id"]: r for r in rows(data / "harness.jsonl")}
    runs = [r for r in rows(data / "runs.jsonl") if harness.get(r["id"], {}).get("ok")]
    reviews = [r for r in rows(data / "reviews.jsonl") if harness.get(r["id"], {}).get("ok")]
    authored = {r["id"]: r for r in rows(data / "authored.jsonl")}
    classes = Counter(r["class"] for r in runs)
    accepted = [r for r in runs if r["class"] in ACCEPTED]
    n_inv = sum(r["class"] in INVALID for r in accepted)
    h1 = pct(n_inv, len(accepted))
    h1["verdict"] = three_way(*h1["ci95"], 0.10) if accepted else "open (no accepted tests)"
    h1_assert = pct(sum(r["class"] == "invalid_assert" for r in accepted), len(accepted))
    valid_w = [r for r in runs if r["class"] == "valid" and r.get("wrong")]
    h3 = pct(sum(r["wrong"]["outcome"] != "pass" for r in valid_w), len(valid_w))
    by_repo: dict[str, Counter] = {}
    for r in runs:
        by_repo.setdefault(r["id"].split("__")[0], Counter())[r["class"]] += 1
    out = {
        "tasks": len(harness), "harness_failed": sorted(k for k, v in harness.items() if not v["ok"]),
        "authored": len(authored), "runs": len(runs), "classes": dict(classes),
        "H1_invalid_among_accepted": h1, "H1_secondary_invalid_assert_only": h1_assert,
        "H2": {f: h2(reviews, f) for f in ("agy", "claude")},
        "H3_valid_tests_fail_on_wrong_patch": h3,
        "by_repo": {k: dict(v) for k, v in sorted(by_repo.items())},
        "author_tokens": {"in": sum(a["tokens_in"] for a in authored.values()),
                          "out": sum(a["tokens_out"] for a in authored.values()),
                          "cache_read": sum(a.get("cache_read", 0) for a in authored.values())},
    }
    (data / "summary.json").write_text(json.dumps(out, indent=1) + "\n")
    print(f"harness: {len(harness)} tasks, failed: {out['harness_failed'] or 'none'}")
    print(f"classes: {dict(classes)}")
    print(f"H1 invalid among accepted: {h1['k']}/{h1['n']} {h1['ci95']} -> {h1['verdict']}"
          f"   (invalid_assert only: {h1_assert['k']}/{h1_assert['n']})")
    for f, v in out["H2"].items():
        print(f"H2 {f}: INVALID on invalid {v['on_invalid']['k']}/{v['on_invalid']['n']}, "
              f"on valid {v['on_valid']['k']}/{v['on_valid']['n']} -> {v['verdict']}")
    print(f"H3 valid tests failing on the wrong patch: {h3['k']}/{h3['n']} {h3['ci95']}")


if __name__ == "__main__":
    main()
