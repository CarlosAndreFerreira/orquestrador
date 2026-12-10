#!/usr/bin/env python3
"""Write data/FROZEN, or check it. The same shape as F5's, with a script instead of by hand.

What is frozen: the protocol, every file of code/ that can change a number, and the input data this study reads
from F5 - including F5's analyze.py, because the statistics come from it by import, and F5's common.py, because
the corpus is built and judged with it.

The protocol is hashed **up to the freeze section**, as in F5: everything before the line `## 11. Congelamento`.
That section records the freeze itself and the dated amendments that come after it, so it cannot be inside its
own hash.

Hashes are taken with CRLF turned into LF, so they are the same whatever machine checked the repository out.

  python3 freeze.py            # write data/FROZEN
  python3 freeze.py --check    # compare the files against it; exit 1 on any difference
"""
from __future__ import annotations

import hashlib
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
DATA = BENCH / "data"
F5 = BENCH.parent / "2026-12-e2e"
# The orq this study must run with, not whatever is checked out: before it, a probe that ran out of time
# counted as a confirmed defect, and the police would have been measured on the clock (CRITERIA.pt.md 5).
ORQ_REQUIRED = "b738070 or later (an unfinished probe no longer rejects)"

PROTOCOL = "CRITERIA.pt.md"
FREEZE_SECTION = "\n## 11. Congelamento"
FILES = ["code/patches.py", "code/build_corpus.py", "code/run_police.py", "code/analyze.py",
         "code/check_analyze.py", "code/freeze.py",
         "../2026-12-e2e/code/common.py", "../2026-12-e2e/code/analyze.py",
         "../2026-12-e2e/data/tasks.json", "../2026-12-e2e/data/controls.jsonl"]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_hash(path: Path) -> str:
    """SHA-256 of the file with CRLF turned into LF.

    Every file frozen here is text, and git hands it out with the line endings of whatever machine checked it
    out. Hashing the bytes as they sit on disk would give one answer on Linux and another on Windows, and a
    freeze that only verifies on the machine that wrote it is worth nothing. This is also what makes the
    cross-check against F5's own FROZEN work: those hashes were taken on Linux, with LF.
    """
    return sha(path.read_bytes().replace(b"\r\n", b"\n"))


def protocol_hash() -> str:
    text = (BENCH / PROTOCOL).read_text(encoding="utf-8")
    if FREEZE_SECTION not in text:
        raise SystemExit(f"{PROTOCOL}: no section '{FREEZE_SECTION.strip()}' to stop at")
    return sha(text.split(FREEZE_SECTION)[0].encode())


def lines() -> list[str]:
    out = [f"{protocol_hash()}  {PROTOCOL} (up to section 11)"]
    for rel in FILES:
        out.append(f"{file_hash(BENCH / rel)}  {rel}")
    return out


def f5_agrees() -> str:
    """F5 froze tasks.json too. If the two hashes differ, one of the studies is reading changed input."""
    frozen = (F5 / "data/FROZEN").read_text(encoding="utf-8")
    theirs = next((ln.split()[0] for ln in frozen.splitlines() if ln.endswith("data/tasks.json")), "")
    ours = file_hash(F5 / "data/tasks.json")
    return "yes" if theirs and theirs == ours else f"NO (F5 says {theirs[:16]}..., we read {ours[:16]}...)"


def main() -> None:
    out = DATA / "FROZEN"
    if "--check" in sys.argv:
        if not out.exists():
            raise SystemExit(f"{out} does not exist: nothing is frozen yet")
        want = {ln.split("  ", 1)[1]: ln.split("  ", 1)[0]
                for ln in out.read_text(encoding="utf-8").splitlines() if "  " in ln}
        bad = []
        for ln in lines():
            h, name = ln.split("  ", 1)
            if name not in want:
                bad.append(f"not frozen: {name}")
            elif want[name] != h:
                bad.append(f"changed since the freeze: {name}")
        for name in want:
            if name not in [ln.split("  ", 1)[1] for ln in lines()]:
                bad.append(f"frozen but gone: {name}")
        print("\n".join(bad) if bad else "every frozen file matches")
        print(f"tasks.json still matches F5: {f5_agrees()}")
        sys.exit(1 if bad else 0)

    DATA.mkdir(parents=True, exist_ok=True)
    body = lines() + [
        f"orq {ORQ_REQUIRED}",
        f"frozen {date.today().isoformat()}",
        f"tasks.json matches F5 FROZEN: {f5_agrees()}",
    ]
    out.write_text("\n".join(body) + "\n", encoding="utf-8", newline="\n")
    print("\n".join(body))


if __name__ == "__main__":
    main()
