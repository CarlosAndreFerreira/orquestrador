#!/usr/bin/env python3
"""Write data/FROZEN, or check it (the same scheme as F5 and F6).

Frozen: CRITERIA.pt.md up to `## 10. Congelamento`, the runner, the F5 and F6 files it uses, and the git
trees of orq/ and bin/ in this checkout (trees, not the commit: a merge with another commit id but the same
content still counts).
Hashes are taken with CRLF turned into LF.

  python3 freeze.py            # write data/FROZEN
  python3 freeze.py --check    # exit 1 on any difference
"""
from __future__ import annotations

import hashlib
import subprocess
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
FROZEN = BENCH / "data" / "FROZEN"
ORQ_UNDER_TEST = BENCH.parent.parent.parent
PROTOCOL = "CRITERIA.pt.md"
FREEZE_SECTION = "\n## 10. Congelamento"
FILES = ["code/run_hidden.py", "code/analyze.py", "code/freeze.py", "../2026-12-e2e/code/run_f5.py",
         "../2026-12-e2e/code/common.py", "../2026-12-e2e/code/analyze.py", "../2026-12-e2e/data/tasks.json",
         "../2026-12-e2e/data/controls.jsonl", "../2026-12-police/data/corpus.jsonl"]


def sha(data: bytes) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def current() -> tuple[dict[str, str], str | None]:
    """The hashes as they are now, and why the orq entries are missing from them when they are.

    The orq under test is the checkout this file is in. Its whole tree changes with every commit of this study,
    so what is frozen is the tree of orq/ and bin/ (the code that runs), and "dirty" means uncommitted edits there.
    """
    text = (BENCH / PROTOCOL).read_text(encoding="utf-8")
    if FREEZE_SECTION not in text:
        raise SystemExit(f"{PROTOCOL}: no section '{FREEZE_SECTION.strip()}'")
    out = {PROTOCOL: sha(text.split(FREEZE_SECTION)[0].encode())}
    out |= {f: sha((BENCH / f).read_bytes()) for f in FILES}
    for sub in ("orq", "bin"):
        tree = subprocess.run(["git", "-C", str(ORQ_UNDER_TEST), "rev-parse", f"HEAD:{sub}"],
                              capture_output=True, text=True)
        status = subprocess.run(["git", "-C", str(ORQ_UNDER_TEST), "status", "--porcelain", "--untracked-files=no",
                                 "--", sub], capture_output=True, text=True)
        for r in (tree, status):
            if r.returncode:
                return out, f"cannot read the orq under test at {ORQ_UNDER_TEST}: {r.stderr.strip()[:200]}"
        out[f"orq-tree:{sub}"] = tree.stdout.strip() + (" (dirty)" if status.stdout.strip() else "")
    return out, None


def main() -> int:
    cur, unreadable = current()
    if "--check" not in sys.argv:
        if unreadable:        # a FROZEN without the pin would be worse than none
            raise SystemExit(unreadable)
        FROZEN.parent.mkdir(exist_ok=True)
        FROZEN.write_text(f"# frozen {date.today()}\n" + "".join(f"{v}  {k}\n" for k, v in cur.items()))
        print(f"wrote {FROZEN}")
        return 0
    lines = [ln for ln in FROZEN.read_text().splitlines() if ln and not ln.startswith("#")]
    want = {k: v for v, k in (ln.split("  ", 1) for ln in lines)}
    bad = [k for k in want if k in cur and want[k] != cur[k]]
    gone = [k for k in want if k not in cur]      # only orq-tree, and only when the checkout is unreadable
    for k in bad:
        print(f"CHANGED  {k}")
    for k in gone:
        print(f"UNREADABLE  {k}")
    if unreadable:
        print(unreadable)
    if bad:
        print(f"{len(bad)} changed")
    else:
        print("every other frozen file matches" if gone else "every frozen file matches")
    return 1 if bad or gone else 0


if __name__ == "__main__":
    sys.exit(main())
