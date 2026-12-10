"""F5 analysis, as section 8 of CRITERIA.pt.md says: paired exact McNemar and Newcombe 95% interval for each pair of
arms, H0 (share of A0 tasks that reach round 2), medians of time and cost. Reads data/results.jsonl only; writes
data/summary.json.

  python3 analyze.py
"""
import itertools
import json
import math
import statistics
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
ARMS = ("A0", "A1", "B", "D", "E")


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact McNemar: binomial test of b against b + c at p = 0.5."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    p = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * p)


def wilson(x: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    if n == 0:
        return 0.0, 1.0
    p = x / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return centre - half, centre + half


def newcombe_paired(a: int, b: int, c: int, d: int, z: float = 1.959964) -> tuple[float, float, float]:
    """Difference p1 - p2 of two paired proportions with Newcombe's method 10 (1998).
    a: both solved, b: only arm 1, c: only arm 2, d: neither."""
    n = a + b + c + d
    p1, p2 = (a + b) / n, (a + c) / n
    l1, u1 = wilson(a + b, n, z)
    l2, u2 = wilson(a + c, n, z)
    diff = p1 - p2
    denom = (a + b) * (c + d) * (a + c) * (b + d)
    if denom == 0:
        phi = 0.0
    else:
        num = a * d - b * c
        num = max(num - n / 2, 0) if num > 0 else num
        phi = num / math.sqrt(denom)
    dl = math.sqrt(max((p1 - l1) ** 2 - 2 * phi * (p1 - l1) * (u2 - p2) + (u2 - p2) ** 2, 0))
    du = math.sqrt(max((u1 - p1) ** 2 - 2 * phi * (u1 - p1) * (p2 - l2) + (p2 - l2) ** 2, 0))
    return diff, diff - dl, diff + du


def med(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.median(xs), 1) if xs else None


def main() -> None:
    rows = [json.loads(x) for x in (DATA / "results.jsonl").read_text().splitlines() if x.strip()]
    by = {(r["arm"], r["task"]): r for r in rows}
    tasks = sorted({r["task"] for r in rows if all((a, r["task"]) in by for a in ARMS)})
    n = len(tasks)
    out: dict = {"tasks": n, "arms": {}, "pairs": {}}

    for arm in ARMS:
        rs = [by[(arm, t)] for t in tasks]
        info = {"resolved": sum(r["resolved"] for r in rs), "median_seconds": med([r["seconds"] for r in rs]),
                "median_seconds_resolved": med([r["seconds"] for r in rs if r["resolved"]]),
                "test_files_edited": sum(bool(r.get("test_files_edited")) for r in rs)}
        if arm in ("A0", "A1"):
            info |= {"rounds_hist": dict(sorted({k: sum(r["rounds"] == k for r in rs)
                                                  for k in {r["rounds"] for r in rs}}.items())),
                     "reached_round2": sum(r["rounds"] >= 2 for r in rs),
                     "orq_status": {s: sum(r["orq_status"] == s for r in rs) for s in {r["orq_status"] for r in rs}},
                     "orq_passed_but_judge_failed": sum(r["orq_status"] == "passed" and not r["resolved"] for r in rs),
                     "needs_human_but_judge_resolved": sum(r["orq_status"] == "needs_human" and r["resolved"]
                                                           for r in rs),
                     "tasks_with_cloud": sum(r["cloud_calls"] > 0 for r in rs),
                     "cloud_calls": sum(r["cloud_calls"] for r in rs),
                     "cloud_tokens_in": sum(r["cloud_tokens_in"] for r in rs),
                     "cloud_tokens_out": sum(r["cloud_tokens_out"] for r in rs),
                     "last_rung": {m: sum(r["last_rung"] == m for r in rs) for m in {r["last_rung"] for r in rs}},
                     "reviewed": {v: sum(r["review"] == v for r in rs) for v in {r["review"] for r in rs}}}
        else:
            info |= {"round1_resolved": sum(r["round1_resolved"] for r in rs),
                     "rounds_hist": dict(sorted({k: sum(len(r["rounds"]) == k for r in rs)
                                                  for k in {len(r["rounds"]) for r in rs}}.items())),
                     "false_done": sum(bool(r.get("false_done")) for r in rs),
                     "stop_status": {s: sum(r["rounds"][-1]["status"].split(":")[0] == s for r in rs)
                                     for s in {r["rounds"][-1]["status"].split(":")[0] for r in rs}},
                     "local_prompt_tokens_median": med([sum(x["prompt_tokens"] for x in r["rounds"]) for r in rs]),
                     "local_output_tokens_median": med([sum(x["output_tokens"] for x in r["rounds"]) for r in rs])}
        info["resolved_pct"] = round(100 * info["resolved"] / n, 1)
        info["resolved_ci95"] = [round(100 * v, 1) for v in wilson(info["resolved"], n)]
        out["arms"][arm] = info

    for x, y in itertools.combinations(ARMS, 2):
        a = sum(by[(x, t)]["resolved"] and by[(y, t)]["resolved"] for t in tasks)
        b = sum(by[(x, t)]["resolved"] and not by[(y, t)]["resolved"] for t in tasks)
        c = sum(not by[(x, t)]["resolved"] and by[(y, t)]["resolved"] for t in tasks)
        d = n - a - b - c
        diff, lo, hi = newcombe_paired(a, b, c, d)
        ratio = [by[(x, t)]["seconds"] / by[(y, t)]["seconds"] for t in tasks if by[(y, t)]["seconds"]]
        out["pairs"][f"{x}-{y}"] = {"both": a, f"only_{x}": b, f"only_{y}": c, "neither": d,
                                    "p_mcnemar": round(mcnemar_exact(b, c), 5),
                                    "diff_pp": round(100 * diff, 1), "ci95_pp": [round(100 * lo, 1), round(100 * hi, 1)],
                                    "median_time_ratio": round(statistics.median(ratio), 2)}

    def pair(name, sx, sy):
        a = sum(sx[t] and sy[t] for t in tasks)
        b = sum(sx[t] and not sy[t] for t in tasks)
        c = sum(not sx[t] and sy[t] for t in tasks)
        d = n - a - b - c
        diff, lo, hi = newcombe_paired(a, b, c, d)
        out["pairs"][name] = {"both": a, "only_first": b, "only_second": c, "neither": d,
                              "p_mcnemar": round(mcnemar_exact(b, c), 5), "diff_pp": round(100 * diff, 1),
                              "ci95_pp": [round(100 * lo, 1), round(100 * hi, 1)]}

    # H3 is "one round": D and E had one round and no feedback, so they meet B's first round. CRITERIA 4: the
    # feedback of A1 and B is an information advantage over D and E, so A1 and B are compared only with each other.
    b1 = {t: by[("B", t)]["round1_resolved"] for t in tasks}
    for arm in ("D", "E"):
        pair(f"B_round1-{arm}", b1, {t: by[(arm, t)]["resolved"] for t in tasks})

    # why the one-round arms failed: the supervisor stopped them, or they ended on their own with wrong code
    for arm in ("D", "E"):
        failed = [by[(arm, t)] for t in tasks if not by[(arm, t)]["resolved"]]
        out["arms"][arm]["failures"] = {
            "stopped_by_supervisor": sum(r["rounds"][-1]["status"].split(":")[0] in ("stopped", "timeout")
                                         for r in failed),
            "ended_with_wrong_code": sum(r["rounds"][-1]["status"].startswith("exit") for r in failed),
            "stop_reasons": {s: sum(r["rounds"][-1]["status"] == s for r in failed)
                             for s in {r["rounds"][-1]["status"] for r in failed}}}

    # orq events of the measured runs (data/orq_events.jsonl, exported from orq's state)
    ev_path = DATA / "orq_events.jsonl"
    if ev_path.exists():
        ev = [json.loads(x) for x in ev_path.read_text().splitlines() if x.strip()]
        for arm in ("A0", "A1"):
            e = [x for x in ev if x["arm"] == arm]
            cloud = {}
            for kind in ("advisor", "cloud_round", "review"):
                k = [x for x in e if x["kind"] == kind]
                cloud[kind] = {"calls": len(k), "tasks": len({x["task"] for x in k}),
                               "tokens_in": sum(x["tokens_in"] or 0 for x in k),
                               "tokens_out": sum(x["tokens_out"] or 0 for x in k),
                               "models": sorted({x["model"] for x in k})}
            rv = {}
            for x in e:
                if x["kind"] == "review":
                    rv.setdefault(x["task"], []).append(x["outcome"])
            out["arms"][arm]["cloud_by_kind"] = cloud
            out["arms"][arm]["reviews"] = {
                "tasks_reviewed": len(rv),
                "first_review_suspect": sum(v[0] != "APPROVE" for v in rv.values()),
                "final_approve": sum(v[-1] == "APPROVE" for v in rv.values()),
                "final_approve_judge_failed": sum(v[-1] == "APPROVE" and not by[(arm, t)]["resolved"]
                                                  for t, v in rv.items()),
                "unresolved_never_reviewed": sum(not by[(arm, t)]["resolved"] and t not in rv for t in tasks)}

    # free variance check: round 1 of A0, A1 and B is the same configuration (Pi + qwen4, same prompt)
    r1 = {"A0": sum(by[("A0", t)]["resolved"] and by[("A0", t)]["rounds"] == 1 for t in tasks),
          "A1": sum(by[("A1", t)]["round1_resolved_by_check"] for t in tasks),
          "B": sum(by[("B", t)]["round1_resolved"] for t in tasks)}
    out["round1_same_config"] = r1
    a0 = out["arms"]["A0"]
    out["H0"] = {"reached_round2": a0["reached_round2"], "share": round(a0["reached_round2"] / n, 3),
                 "confirmed": a0["reached_round2"] / n < 0.20}
    p = out["pairs"]["A1-B"]
    out["H1"] = {"confirmed": p["only_A1"] > p["only_B"] and p["p_mcnemar"] < 0.05, **p}
    out["H3"] = out["pairs"]["B_round1-D"]
    (DATA / "summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
