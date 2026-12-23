"""What the log says about past runs: per-round records and the counts a decision rule would be built on.

Pure functions over event and task rows from the state database (no I/O). Runs since F0 log one "round" event
per executor round; older runs are rebuilt from their local_round/cloud_round events and the check after each
one, which gives the model and the outcome but not the task features or the repeated-failure flag.
"""
from __future__ import annotations

import json
import statistics
from collections import Counter

ROUND_KINDS = ("local_round", "cloud_round")
KINDS = ("round", "check", "probe") + ROUND_KINDS          # the events rounds() reads
CLOUD_KINDS = ("advisor", "cloud_round", "review", "acceptance_review")   # the events cloud_tokens() reads


def _detail(e: dict) -> dict:
    d = e.get("detail") or "{}"
    return json.loads(d) if isinstance(d, str) else dict(d)


def rounds(events: list[dict]) -> list[dict]:
    """One record per executor round, in the order of the events: task, model, n, outcome, repeated, seconds,
    legacy (True when rebuilt from an older run), plus the logged features."""
    by_task: dict[tuple, list[dict]] = {}
    for e in events:
        by_task.setdefault((e["run_id"], e["task_id"]), []).append(e)
    out = []
    for (run_id, task_id), evs in by_task.items():
        logged = [e for e in evs if e["kind"] == "round"]
        if logged:
            for e in logged:
                d = _detail(e)
                out.append(d | {"run": run_id, "task": task_id, "model": e["model"], "outcome": e["outcome"],
                                "n": d.get("n"), "repeated": d.get("repeated"),
                                "seconds": e["seconds"] or d.get("seconds", 0), "legacy": False})
            continue
        model, secs, n = None, 0.0, 0
        for e in evs:
            if e["kind"] in ROUND_KINDS:
                model, secs = e["model"] or e["agent"], e["seconds"] or 0
            elif e["kind"] == "probe" and e["outcome"] == "confirmed" and out and out[-1]["task"] == task_id \
                    and out[-1]["run"] == run_id and out[-1]["outcome"] == "passed":
                out[-1]["review"] = "rejected"      # the checks passed, then a reviewer's probe confirmed a defect
            elif e["kind"] == "check" and model is not None:
                n += 1
                out.append({"run": run_id, "task": task_id, "model": model, "outcome": e["outcome"], "n": n,
                            "repeated": None, "seconds": secs, "legacy": True})
                model = None
    return out


def success(r: dict) -> bool:
    """The checks passed and no reviewer rejected the change with a confirmed probe."""
    return r["outcome"] == "passed" and r.get("review") != "rejected"


def _rate(tried: int, passed: int) -> dict:
    return {"tried": tried, "passed": passed}


def summarize(rs: list[dict], tasks: list[dict]) -> dict:
    """Counts per model (a pass is success(): checks passed and not rejected), after a repeated failure, and per
    task outcome. Raw counts, not rates: with this little
    data a rate hides how few cases it rests on."""
    by_model: dict[str, dict] = {}
    for r in rs:
        m = by_model.setdefault(r["model"], {"rounds": 0, "passed": 0, "first_round": _rate(0, 0), "_secs": []})
        ok = success(r)
        m["rounds"] += 1
        m["passed"] += ok
        if r["n"] == 1:
            m["first_round"]["tried"] += 1
            m["first_round"]["passed"] += ok
        if r["seconds"]:
            m["_secs"].append(r["seconds"])
    for m in by_model.values():
        secs = m.pop("_secs")
        m["median_seconds"] = round(statistics.median(secs), 1) if secs else None
    after = {"same_model": _rate(0, 0), "other_model": _rate(0, 0)}
    for prev, cur in zip(rs, rs[1:], strict=False):
        if (prev["run"], prev["task"]) != (cur["run"], cur["task"]) or not prev.get("repeated"):
            continue
        k = "same_model" if prev["model"] == cur["model"] else "other_model"
        after[k]["tried"] += 1
        after[k]["passed"] += success(cur)
    return {"rounds": len(rs), "context_limit_rounds": sum(r["outcome"] == "context_limit" for r in rs),
            "legacy_rounds": sum(bool(r["legacy"]) for r in rs),
            "tasks": len({(r["run"], r["task"]) for r in rs}), "by_model": by_model, "after_repeat": after,
            "task_outcomes": dict(Counter(t["status"] for t in tasks))}


def cloud_tokens(events: list[dict], tasks: list[dict]) -> dict:
    """Cloud tokens per agent, and per task that passed: `per_passed_task` is what the passed tasks used,
    `all_per_passed_task` is everything spent (failures included) over the passed tasks: what one delivered
    task cost.

    `fresh_in` is input without cache reads: cache reads are billed at a fraction of fresh input, so totals that
    include them overstate the cost. Events older than the cache split have no `cache_read`; they are counted in
    `tokens_in` but not in `fresh_in`, and `events_without_split` says how many there are."""
    passed = {(t["run_id"], t["task_id"]) for t in tasks if t["status"] == "passed"}
    by_agent: dict[str, dict] = {}
    for e in events:
        if (e["outcome"] or "").startswith("skipped"):
            continue                       # a budget skip made no call
        d = _detail(e)
        a = by_agent.setdefault(e["agent"] or "?", {"calls": 0, "tokens_in": 0, "fresh_in": 0, "tokens_out": 0,
                                                    "events_without_split": 0, "_passed": {}})
        a["calls"] += 1
        a["tokens_in"] += e["tokens_in"] or 0
        a["tokens_out"] += e["tokens_out"] or 0
        if "cache_read" in d:
            a["fresh_in"] += (e["tokens_in"] or 0) - int(d["cache_read"] or 0)
        else:
            a["events_without_split"] += 1
        key = (e["run_id"], e["task_id"])
        if key in passed:
            p = a["_passed"].setdefault(key, [0, 0])
            p[0] += e["tokens_in"] or 0
            p[1] += e["tokens_out"] or 0
    n = len(passed)
    for a in by_agent.values():
        spent = a.pop("_passed")
        a["per_passed_task"] = {"tasks": n,
                                "tokens_in": round(sum(v[0] for v in spent.values()) / n) if n else None,
                                "tokens_out": round(sum(v[1] for v in spent.values()) / n) if n else None}
        a["all_per_passed_task"] = {"tokens_in": round(a["tokens_in"] / n) if n else None,
                                    "tokens_out": round(a["tokens_out"] / n) if n else None}
    return by_agent
