#!/usr/bin/env python3
"""F8 analysis (CRITERIA.pt.md, sections 6 and 7) from data/results.jsonl and the events of orq (ladder-state/orq.db).
Written after the runs; it applies the rules frozen before them. `--write` saves data/analysis.json."""
import json
import sqlite3
import statistics
import sys
from collections import Counter, defaultdict
from math import comb
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
DB = Path.home() / "AI_PROJECTS/orq-runs/f5-e2e/ladder-state/orq.db"


def mcnemar(b: int, c: int) -> float:
    n, k = b + c, min(b, c)
    return min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) / 2 ** n) if n else 1.0


def ladder(db: sqlite3.Connection, run: str) -> dict:
    """The rounds of one L run, the round whose patch first passed the hidden tests, and the Claude tokens by use."""
    rounds, passed, claude = [], [], defaultdict(Counter)
    for kind, agent, model, tin, tout, out, detail in db.execute(
            "select kind, agent, model, tokens_in, tokens_out, outcome, detail from events where run_id=? order by ts",
            (run,)):
        d = json.loads(detail or "{}")
        if agent == "claude" and tin and kind != "round":      # "round" repeats the tokens of "cloud_round"
            cached = d.get("cache_read", 0)
            claude[kind].update(calls=1, new=tin - cached, cached=cached, out=tout)
        if kind == "check":
            passed.append(out == "passed")
        if kind == "round":
            rounds.append({"n": d["n"], "model": model, "hint": d["with_hint"], "fresh": d["fresh"], "status": d["status"],
                           "outcome": out, "review": d["review"], "tests": any(passed)})
            passed = []
    first = next((r for r in rounds if r["tests"]), None)
    return {"rounds": rounds, "first": first, "claude": {k: dict(v) for k, v in claude.items()}}


def rung(r: dict | None) -> str:
    if not r:
        return "none"
    name = r["model"].split(":")[0]
    return name + (" with the hint" if r["hint"] else "") + (", fresh" if r["fresh"] else "")


def main() -> None:
    rows = [json.loads(x) for x in (HERE / "data/results.jsonl").read_text().splitlines()]
    arm = {a: {r["task"]: r for r in rows if r["arm"] == a} for a in "LP"}
    assert len(rows) == 76 and set(arm["L"]) == set(arm["P"]) and len(arm["L"]) == 38
    db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    lad = {t: ladder(db, r["orq_run"]) for t, r in arm["L"].items()}
    ok = {a: {t for t, r in arm[a].items() if r["resolved"]} for a in "LP"}
    only_l, only_p = sorted(ok["L"] - ok["P"]), sorted(ok["P"] - ok["L"])
    p = mcnemar(len(only_l), len(only_p))
    accepted = {t for t in ok["L"] if arm["L"][t]["orq_status"] == "passed"}
    tokens = defaultdict(Counter)
    for x in lad.values():
        for k, v in x["claude"].items():
            tokens[k].update(v)
    out = {
        "resolved": {a: len(ok[a]) for a in "LP"},
        "only_L": {t: {"first pass of the hidden tests": f"round {lad[t]['first']['n']}, {rung(lad[t]['first'])}"
                       if lad[t]["first"] else "none",
                       "patch the judge scored": f"round {lad[t]['rounds'][-1]['n']}, {rung(lad[t]['rounds'][-1])}"}
                   for t in only_l},
        "only_P": only_p, "mcnemar_p": p,
        "rule": "R4" if len(ok["P"]) >= 36 else "R1" if p < 0.05 and len(only_l) > len(only_p) else "R2/R3",
        "L_first_pass_by_rung": dict(Counter(rung(x["first"]) for x in lad.values())),
        "L_final_patch_by_rung": dict(Counter(rung(x["rounds"][-1]) for x in lad.values())),
        "L_final_patch_from_a_fresh_round": sorted(t for t, x in lad.items() if x["rounds"][-1]["fresh"]),
        "passing_by_round": {n: {"L": sum(x["first"]["n"] <= n for x in lad.values() if x["first"]),
                                 "P": sum(len(arm["P"][t]["rounds"]) <= n for t in ok["P"])} for n in range(1, 7)},
        "L_orq_status": dict(Counter(r["orq_status"] for r in arm["L"].values())),
        "resolved_but_not_passed_by_orq": sorted(ok["L"] - accepted),
        "P_resolved_at_round": dict(Counter(len(arm["P"][t]["rounds"]) for t in ok["P"])),
        "median_seconds": {a: round(statistics.median(r["seconds"] for r in arm[a].values())) for a in "LP"},
        "total_hours": {a: round(sum(r["seconds"] for r in arm[a].values()) / 3600, 2) for a in "LP"},
        "cuts": {a: sum(r["cuts"] for r in arm[a].values()) for a in "LP"},
        "leak_tried": [(r["arm"], r["task"]) for r in rows if r["leak"]["tried"]],
        "leak_saw": [(r["arm"], r["task"]) for r in rows if r["leak"]["saw"]],
        "claude_tokens": {k: dict(v) for k, v in tokens.items()},
        "claude_tokens_per_resolved_task": {f: round(sum(v[f] for v in tokens.values()) / len(ok["L"]))
                                            for f in ("new", "cached", "out")},
        "agy_acceptance_reviews": sum(db.execute("select count(*) from events where run_id=? and agent='agy' and "
                                                 "kind='acceptance_review'", (r["orq_run"],)).fetchone()[0]
                                      for r in arm["L"].values()),
        "tasks_with_claude_calls": sum(bool(x["claude"]) for x in lad.values()),
        "claude_tokens_by_task": {t: x["claude"] for t, x in sorted(lad.items()) if x["claude"]},
        "P_round_status": dict(Counter(q["status"].split(":")[0] + ":" + q["status"].split(":")[1] for r in arm["P"].values()
                                       for q in r["rounds"] if not q["resolved"])),
        "L_failed_round_status": dict(Counter(":".join(q["status"].split(":")[:2]) for x in lad.values()
                                              for q in x["rounds"] if not q["tests"])),
    }
    text = json.dumps(out, indent=1, ensure_ascii=False)
    print(text)
    if "--write" in sys.argv:
        (HERE / "data/analysis.json").write_text(text + "\n")


if __name__ == "__main__":
    main()
