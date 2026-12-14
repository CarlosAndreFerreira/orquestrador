#!/usr/bin/env python3
"""What orq's risk gate would do with a corpus: the question F6 measures the answer to but never asks.

F6 measures the reviewer once it is called. Whether it is called at all is a different decision, taken by
`policy.needs_review` with `policy.risk`, and with the default `review.when = "high_risk"` a patch is reviewed
only when its risk is high, when the task escalated, or when there are no acceptance tests. So a corpus can
have an excellent detection rate and still never reach a reviewer in a real run.

This runs orq's own `policy.risk` and `policy.needs_review` over a corpus file - no models, no sandbox, no
network, a second to run - and prints what each configuration would let through. It decides nothing and
measures the gate, not the police.

The two columns that matter are the two real situations:

  acceptance tests present   `needs_review` is the risk rule alone, which is the default a user ends up with
                             once a task has acceptance tests.
  no acceptance tests        `review.require_without_acceptance` forces the review whatever the risk. This is
                             the F6 situation, and the one the C1 verdicts were taken under.

  python3 risk_gate.py                       # data/corpus.jsonl
  python3 risk_gate.py data/corpus_c2.jsonl  # or any other corpus in the same shape
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data"
ORQ = Path.home() / "AI_PROJECTS/orquestrador"
for candidate in (ORQ, HERE.parent.parent.parent.parent):     # installed checkout, or this repository
    if (candidate / "orq" / "policy.py").exists():
        sys.path.insert(0, str(candidate))
        break

from orq import config as orq_config  # noqa: E402
from orq import policy  # noqa: E402


def diff_stats(patch: str) -> tuple[int, list[str]]:
    """Changed lines and touched paths of a unified diff, the way verify.diff_stats counts them: added plus
    deleted lines, both sides, headers excluded."""
    paths, lines = [], []
    for ln in patch.splitlines():
        if ln.startswith("+++ b/"):
            paths.append(ln[6:])
        elif ln.startswith(("+", "-")) and not ln.startswith(("+++", "---")):
            lines.append(ln)
    return len(lines), paths


def main() -> int:
    cfg = orq_config.DEFAULTS
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DATA / "corpus.jsonl"
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    rows = [r for r in rows if r.get("accepted")]
    if not rows:
        raise SystemExit(f"{path}: no accepted patches")

    r = cfg["review"]
    print(f"{path.name}: {len(rows)} patches, with orq's defaults "
          f"(when={r['when']!r}, max_lines={r['max_lines']})\n")

    seen: Counter = Counter()
    sizes: dict[str, list[int]] = {}
    for row in rows:
        n, paths = diff_stats(row["patch"])
        level = policy.risk(cfg, n, paths)
        with_acc = policy.needs_review(cfg, level, escalated=False, has_acceptance=True)
        without = policy.needs_review(cfg, level, escalated=False, has_acceptance=False)
        seen[(row["label"], level, with_acc, without)] += 1
        sizes.setdefault(row["label"], []).append(n)

    print("| label | patches | high risk | reviewed, acceptance tests present | reviewed, none |")
    print("|---|---|---|---|---|")
    for label in sorted(sizes):
        rs = [k for k in seen if k[0] == label]
        n = sum(seen[k] for k in rs)
        print(f"| {label} | {n} | {sum(seen[k] for k in rs if k[1] == 'high')} "
              f"| {sum(seen[k] for k in rs if k[2])} | {sum(seen[k] for k in rs if k[3])} |")

    print("\nchanged lines, against the max_lines threshold:")
    for label, s in sorted(sizes.items()):
        s = sorted(s)
        over = sum(1 for x in s if x > r["max_lines"])
        print(f"  {label:6} min {s[0]:4}  median {s[len(s) // 2]:4}  max {s[-1]:4}"
              f"   over {r['max_lines']}: {over}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
