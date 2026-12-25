#!/usr/bin/env python3
"""Write data/FROZEN, or check it (the same scheme as F5 and F6).

Frozen: CRITERIA.pt.md (up to `## 10. Congelamento`, and the amendments after it, as two entries), the runner, the
F5 files it imports, and the git tree of the orq under test (the tree, not the commit: a merge with another commit id
but the same content still counts). Hashes are taken with CRLF turned into LF.

  python3 freeze.py            # write data/FROZEN
  python3 freeze.py --check    # exit 1 on any difference
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
FROZEN = BENCH / "data" / "FROZEN"
LADDER_ORQ = Path(os.environ.get("LADDER_ORQ", Path.home() / "AI_PROJECTS/orquestrador-ladder2"))
PROTOCOL = "CRITERIA.pt.md"
AMENDMENTS = "CRITERIA.pt.md (amendments)"      # amendment 3 changes the protocol, so its text is frozen too
FREEZE_SECTION = "\n## 10. Congelamento"
FILES = ["code/run_ladder.py", "code/closed.py", "code/freeze.py", "../2026-12-e2e/code/upstream_access.py",
         "../2026-12-e2e/code/run_f5.py", "../2026-12-e2e/code/common.py",
         "../2026-12-e2e/code/proxy.py", "../2026-12-e2e/data/tasks.json", "../2026-12-e2e/data/controls.jsonl"]


def sha(data: bytes) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def current() -> tuple[dict[str, str], str | None]:
    """The hashes as they are now, and why `orq-tree` is missing from them when it is.

    A failing git used to leave an empty string in `orq-tree`, and --check then reported a changed tree: run
    anywhere but on the machine that holds the LADDER_ORQ checkout and the answer was that the orq under test
    had been edited. Amendment 1 turned that into an error, which told the truth but gave up on the other nine
    entries, so the frozen files could no longer be checked anywhere else at all. Now an unreadable checkout is
    reported as itself and every other entry is still compared (amendment 2, 2026-12-14).
    """
    text = (BENCH / PROTOCOL).read_text(encoding="utf-8")
    if FREEZE_SECTION not in text:
        raise SystemExit(f"{PROTOCOL}: no section '{FREEZE_SECTION.strip()}'")
    protocol, amendments = text.split(FREEZE_SECTION, 1)
    out = {PROTOCOL: sha(protocol.encode()), AMENDMENTS: sha(amendments.encode())}
    out |= {f: sha((BENCH / f).read_bytes()) for f in FILES}
    tree = subprocess.run(["git", "-C", str(LADDER_ORQ), "rev-parse", "HEAD^{tree}"],
                          capture_output=True, text=True)
    status = subprocess.run(["git", "-C", str(LADDER_ORQ), "status", "--porcelain", "--untracked-files=no"],
                            capture_output=True, text=True)
    for r in (tree, status):
        if r.returncode:
            return out, (f"cannot read the orq under test at {LADDER_ORQ}: {r.stderr.strip()[:200]}\n"
                         f"Set LADDER_ORQ to its checkout. This is not a frozen file that changed.")
    out["orq-tree"] = tree.stdout.strip() + (" (dirty)" if status.stdout.strip() else "")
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
