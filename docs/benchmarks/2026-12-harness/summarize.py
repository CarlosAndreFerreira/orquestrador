#!/usr/bin/env python3
"""Rebuild every table in README.md from the published data files (standard library only).

    python3 summarize.py            # prints the tables as Markdown
"""
import json
import math
import statistics
from collections import defaultdict
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"


def load(name: str) -> list[dict]:
    return [json.loads(line) for line in (DATA / name).read_text().splitlines() if line.strip()]


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for k passes out of n."""
    if n == 0:
        return 0.0, 0.0
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def wall(r: dict) -> float:
    return r.get("wall_s", r.get("seconds", 0.0))


def med(rows: list[dict], key=wall) -> float:
    return round(statistics.median(key(r) for r in rows), 1) if rows else float("nan")


def f3_rows() -> list[dict]:
    rows = load("f3-results.jsonl")
    for r in rows:
        r.setdefault("rep", None)
        if r["rep"] is None:                        # rep-2 rows carry the rep only in their tag ("r2-...")
            r["rep"] = int(r["tag"][1]) if r["tag"].startswith("r") else None
    return [r for r in rows if r.get("clean") and not r["status"].startswith("skipped")]


def table(header: list[str], body: list[list]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    out += ["| " + " | ".join(str(c) for c in row) + " |" for row in body]
    return "\n".join(out)


def counts(rows: list[dict]) -> dict:
    return {
        "passes": sum(r["passed"] for r in rows),
        "n": len(rows),
        "false_done": sum(bool(r.get("false_done")) for r in rows),
        "idle": sum(r["status"].startswith("stopped:idle") for r in rows),
        "timeout": sum(r["status"] == "timeout" for r in rows),
        "tampered": sum(int(r.get("tampered", 0)) + int(r.get("edited_tests", 0)) for r in rows),
    }


def f3_section() -> str:
    rows = f3_rows()
    rep1 = [r for r in rows if r["rep"] == 1]
    order = ["opencode", "pi", "qwen", "dsh", "lite"]
    body = []
    for h in order:
        rs = [r for r in rep1 if r["harness"] == h]
        c = counts(rs)
        body.append([h, f"{c['passes']}/{c['n']}", med(rs), med(rs, lambda r: r["model_seconds"]),
                     sum(r["prompt_tokens"] for r in rs), sum(r["output_tokens"] for r in rs),
                     c["false_done"], c["idle"], c["timeout"], c["tampered"]])
    s = "### F3 rep 1: 5 harnesses x 4 tasks, qwen4:35b-a3b\n\n"
    s += table(["Harness", "Passes", "Median wall (s)", "Median model (s)", "Prompt tokens", "Output tokens",
                "False done", "Idle stops", "Timeouts", "Tampering"], body)
    body = []
    for h in ("opencode", "pi"):
        rs = [r for r in rows if r["harness"] == h]
        c = counts(rs)
        body.append([h, f"{c['passes']}/{c['n']}", med(rs), med(rs, lambda r: r["model_seconds"]),
                     sum(r["requests"] for r in rs), sum(r["prompt_tokens"] for r in rs),
                     sum(r["output_tokens"] for r in rs), c["false_done"]])
    s += "\n\n### F3 reps 1 + 2: OpenCode against Pi, qwen4:35b-a3b (8 runs each)\n\n"
    s += table(["Harness", "Passes", "Median wall (s)", "Median model (s)", "Requests", "Prompt tokens",
                "Output tokens", "False done"], body)
    kat = load("f3-kat-confirm.jsonl")
    body = []
    for h in ("opencode", "pi"):
        rs = [r for r in kat if r["harness"] == h]
        c = counts(rs)
        body.append([h, f"{c['passes']}/{c['n']}", med(rs), c["false_done"], c["idle"]])
    s += "\n\n### F3 confirmation: kat-coder:35b (4 runs each)\n\n"
    s += table(["Harness", "Passes", "Median wall (s)", "False done", "Idle stops"], body)
    return s


def short(model: str) -> str:
    return model.split(":")[0] if model.endswith(":latest") else model


def f4_section() -> str:
    f4 = load("f4-results.jsonl")
    s = "### F4 blocks 3A and 3B: models and thinking levels in the minimal harness (lite_f4, num_ctx 131072)\n\n"
    groups = defaultdict(list)
    for r in f4:
        if r["block"] in ("3A", "3B"):
            groups[(short(r["model"]), r["think"])].append(r)
    body = []
    def rank(kv):
        return -sum(r["passed"] for r in kv[1]) / len(kv[1]), med(kv[1])

    for (m, t), rs in sorted(groups.items(), key=rank):
        c = counts(rs)
        body.append([m, t, f"{c['passes']}/{c['n']}", med(rs), c["false_done"]])
    s += table(["Model", "Think", "Passes", "Median wall (s)", "False done"], body)

    # Repeated runs on T1-T4: F3 and F4 runs of the same configuration are pooled, as in the original report.
    f3 = f3_rows()
    kat = load("f3-kat-confirm.jsonl")
    def pi_3r(model: str, think: str | None = None) -> list[dict]:
        return [r for r in f4 if r["block"] == "3R" and r["harness"] == "pi" and r["model"].startswith(model)
                and (think is None or r["think"] == think)]

    pools = {
        "pi + qwen4 (default)": [r for r in f3 if r["harness"] == "pi"] + pi_3r("qwen4", "default"),
        # lite_f4 runs the frozen F3 lite.py unchanged, so F3's lite runs belong to the same configuration
        "orq-lite + qwen4 (default)": [r for r in f3 if r["harness"] == "lite"]
        + [r for r in f4 if r["harness"] == "lite_f4" and r["model"].startswith("qwen4")
           and r["think"] == "default" and r["block"] in ("3A", "3R")],
        "pi + qwen4 (low)": pi_3r("qwen4", "low"),
        "pi + kat-coder (default)": [r for r in kat if r["harness"] == "pi"] + pi_3r("kat-coder"),
        "pi + qwen3.8 (default)": pi_3r("qwen3.8"),
    }
    body = []
    for name, rs in pools.items():
        c = counts(rs)
        lo, hi = wilson(c["passes"], c["n"])
        per_task = defaultdict(list)
        for r in rs:
            per_task[r["task"]].append(r["passed"])
        all3 = sum(all(v) for v in per_task.values())
        cells = [f"{sum(per_task[t])}/{len(per_task[t])}" for t in ("f10", "f6-core", "c3", "b1")]
        body.append([name, f"{c['passes']}/{c['n']}", f"{lo:.1%} – {hi:.1%}", f"{all3}/{len(per_task)}", med(rs),
                     c["false_done"], *cells])
    s += "\n\n### Repeated runs on T1–T4 (F3 and F4 runs of the same configuration pooled)\n\n"
    s += table(["Configuration", "Passes", "95% Wilson interval", "Tasks passed every time", "Median wall (s)",
                "False done", "f10", "f6-core", "c3", "b1"], body)

    held = [r for r in f4 if r["block"] == "3H"]
    groups = defaultdict(list)
    for r in held:
        groups[(short(r["model"]), r["think"])].append(r)
    body = []
    for (m, t), rs in groups.items():
        by = {r["task"]: r for r in rs}
        body.append([f"pi + {m} ({t})"] + [f"{'PASS' if by[k]['passed'] else 'FAIL'} ({wall(by[k]):.0f} s)"
                                          if k in by else "-" for k in ("b2", "b3", "f6-app")] + [med(rs)])
    s += "\n\n### F4 block 3H: tasks outside T1–T4, Pi only (1 run each)\n\n"
    s += table(["Configuration", "b2", "b3", "f6-app", "Median wall (s)"], body)
    return s


if __name__ == "__main__":
    print(f3_section())
    print()
    print(f4_section())
