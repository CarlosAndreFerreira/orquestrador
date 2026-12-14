#!/usr/bin/env python3
"""The contamination split that section 7 of CRITERIA.pt.md promised: the same numbers by repository and by
the date of the task.

Section 7 names contamination as the threat that is worse here than in F5 - the reference patches are in the
public history of these repositories, so a reviewer may be recognising the maintainer's fix rather than
reasoning about the diff - and its mitigation is to break the numbers out by repository and by the date of
the task. `analyze.py` does not produce that split, so this does; it was written after the run, it decides
nothing, and it changes no number in data/summary.json.

Reads data/verdicts.jsonl and ../2026-12-e2e/data/tasks.json (both frozen, hashes in data/FROZEN). Writes
data/by_repo.json and prints it.

  python3 by_repo.py
"""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data"
TASKS = HERE.parent.parent / "2026-12-e2e" / "data" / "tasks.json"


def split(rows: list[dict], key: dict[str, str]) -> dict:
    """Per group and family: wrong patches stopped, correct patches rejected."""
    out: dict = defaultdict(lambda: defaultdict(lambda: {"wrong": [0, 0], "right": [0, 0]}))
    for r in rows:
        if not r.get("asked", True):
            continue
        group = key.get(r["id"])
        if group is None:
            raise SystemExit(f"{r['id']} is not in {TASKS.name}")
        cell = out[group][r["family"]][r["label"]]
        cell[0] += r["final_verdict"] != "approved"
        cell[1] += 1
    return {g: {f: dict(v) for f, v in fams.items()} for g, fams in sorted(out.items())}


def table(title: str, data: dict) -> str:
    lines = [f"| {title} | patches | agy stopped wrong | agy rejected right | claude stopped wrong "
             "| claude rejected right |", "|---|---|---|---|---|---|"]
    for group, fams in data.items():
        agy, cla = fams.get("agy", {}), fams.get("claude", {})
        n = sum(agy.get(lbl, [0, 0])[1] for lbl in ("wrong", "right"))
        cells = [f"{f.get(lbl, [0, 0])[0]}/{f.get(lbl, [0, 0])[1]}"
                 for f in (agy, cla) for lbl in ("wrong", "right")]
        lines.append(f"| {group} | {n} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def main() -> int:
    tasks = json.loads(TASKS.read_text(encoding="utf-8"))
    repo = {t["instance_id"]: t["repo"].split("/")[-1] for t in tasks}
    year = {t["instance_id"]: str(t["created_at"])[:4] for t in tasks}
    rows = [json.loads(ln) for ln in (DATA / "verdicts.jsonl").read_text(encoding="utf-8").splitlines() if ln]

    out = {"by_repo": split(rows, repo), "by_year": split(rows, year)}
    (DATA / "by_repo.json").write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    print(table("Repository", out["by_repo"]))
    print()
    print(table("Task year", out["by_year"]))
    print(f"\nwrote {DATA / 'by_repo.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
