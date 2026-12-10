#!/usr/bin/env python3
"""F6 C1: build the corpus of right and wrong patches, from the frozen F5 tasks.

A right patch is the task's reference patch, the maintainer's. It is right by construction and the F5 controls
already judged it: it applies to the base and every hidden test passes. Those rows are taken from
../2026-12-e2e/data/controls.jsonl without judging again.

A wrong patch is that same patch broken in one place. Two ways, in this order (CRITERIA.pt.md 3):

  drop_hunk  the reference patch minus one hunk, last hunk first. The plausible, incomplete fix.
  mutate     one textual mutation of one line the patch adds, for the 7 tasks whose patch has a single hunk.

Neither is written by hand: the patch is applied to a clone, the hunk is reversed (or the line edited), and git
writes the resulting diff. A candidate enters the corpus only if it

  compiles   `cargo build --all-targets` passes, the A0 gate. What does not compile never reaches a reviewer.
  is caught  the hidden tests fail on it. A mutant the tests pass is equivalent, and there is no truth to tell
             about it.

Every attempt is written down, accepted or not, so the corpus can be read back without running anything.

  python3 build_corpus.py [task ids...]        # resumable: a task already in data/corpus.jsonl is skipped
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data"
F5 = HERE.parent.parent / "2026-12-e2e"
sys.path.insert(0, str(F5 / "code"))

from common import WORK, clone_task, configure_sandbox, copy_target, git, judge, tasks  # noqa: E402
from patches import added_lines, mutable, mutants_of, single_hunk_patches  # noqa: E402

from orq import sandbox  # noqa: E402

GATE = "cargo build --all-targets"
GATE_TIMEOUT = 1800
MAX_NEGATIVES = 1


def gate(task: dict, wt: Path, target_dir: Path) -> tuple[bool, str]:
    """The A0 gate, in the same sandbox and with the same toolchain the arms used."""
    configure_sandbox(task, target_dir)
    cmd = sandbox.wrap(["bash", "-c", f"cd '{wt}' && {GATE}"], rw=(wt, target_dir), no_network=True)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=GATE_TIMEOUT)
        return r.returncode == 0, (r.stdout + r.stderr)[-2000:]
    except subprocess.TimeoutExpired:
        return False, f"gate timed out after {GATE_TIMEOUT}s"


def candidates(task: dict, wt: Path) -> list[tuple[str, str, str]]:
    """(kind, detail, patch) for every wrong patch to try, in the order CRITERIA.pt.md 3 fixes.

    The patch is never written by hand: the reference patch goes on, one hunk comes back off (or one added line
    is edited), and git writes the diff of what is left.
    """
    out = []
    hunks = single_hunk_patches(task["patch"])
    for i in range(len(hunks) - 1, -1, -1):                  # last hunk first
        if len(hunks) < 2:
            break
        git(wt, "checkout", "--", ".")
        apply_patch(wt, task["patch"])
        if not apply_patch(wt, hunks[i], reverse=True):
            continue
        diff = git(wt, "diff")
        if diff.strip():
            out.append(("drop_hunk", f"hunk {i + 1} of {len(hunks)}", diff + "\n"))
    if len(hunks) == 1:
        for line in added_lines(task["patch"]):
            if not mutable(line):
                continue
            for name, new in mutants_of(line):
                git(wt, "checkout", "--", ".")
                apply_patch(wt, task["patch"])
                if not replace_line(wt, line, new):
                    continue
                diff = git(wt, "diff")
                if diff.strip():
                    out.append(("mutate", f"{name}: {line.strip()[:80]}", diff + "\n"))
    git(wt, "checkout", "--", ".")
    return out


def apply_patch(wt: Path, patch: str, reverse: bool = False) -> bool:
    cmd = ["git", "-C", str(wt), "apply"] + (["-R"] if reverse else []) + ["-"]
    return subprocess.run(cmd, input=patch, text=True, capture_output=True).returncode == 0


def replace_line(wt: Path, old: str, new: str) -> bool:
    """Replace the first occurrence of `old` in the file that holds it. The patch is already applied."""
    for p in sorted(wt.rglob("*")):
        if not p.is_file() or p.is_symlink() or ".git/" in p.as_posix():
            continue
        try:
            body = p.read_text()
        except (OSError, UnicodeDecodeError):
            continue
        if old in body:
            p.write_text(body.replace(old, new, 1))
            return True
    return False


def positives(done: set[str]) -> list[dict]:
    """The reference patches, with the F5 controls as their proof. Not judged again."""
    rows = []
    for line in (F5 / "data/controls.jsonl").read_text().splitlines():
        c = json.loads(line)
        if c["id"] in done or not c.get("included"):
            continue
        rows.append({"id": c["id"], "label": "right", "kind": "reference", "detail": "the maintainer's patch",
                     "patch": tasks()[c["id"]]["patch"], "gate_ok": True, "judge_resolved": True,
                     "accepted": True, "source": "f5 controls.jsonl", "seconds": 0.0})
    return rows


def main(only: list[str]) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    out = DATA / "corpus.jsonl"
    seen = {(json.loads(x)["id"], json.loads(x)["label"]) for x in out.read_text().splitlines()} \
        if out.exists() else set()

    def write(row: dict) -> None:
        with out.open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    for row in positives({i for i, lab in seen if lab == "right"}):
        if not only or row["id"] in only:
            write(row)
            print(f"right  {row['id']}", flush=True)

    for tid, task in tasks().items():
        if (only and tid not in only) or (tid, "wrong") in seen:
            continue
        t0, kept = time.time(), 0
        with tempfile.TemporaryDirectory(dir=WORK) as d:
            wt, target_dir = Path(d) / "wt", Path(d) / "target"
            clone_task(tid, wt)
            copy_target(tid, target_dir)
            for kind, detail, patch in candidates(task, wt):
                if kept >= MAX_NEGATIVES:
                    break
                git(wt, "checkout", "--", ".")
                if not apply_patch(wt, patch):
                    write(row_of(tid, kind, detail, patch, None, None, "the candidate did not apply", t0))
                    continue
                ok, log = gate(task, wt, target_dir)
                if not ok:
                    write(row_of(tid, kind, detail, patch, False, None, log[-600:], t0))
                    print(f"  skip {tid} {kind} ({detail}): does not compile", flush=True)
                    continue
                v = judge(task, wt, target_dir)
                caught = not v["resolved"] and bool(v["f2p_failing"] or v["p2p_failing"])
                r = row_of(tid, kind, detail, patch, True, v["resolved"], "", t0)
                r.update(accepted=caught, f2p_failing=v["f2p_failing"], p2p_failing=v["p2p_failing"],
                         timeout=v.get("timeout", False))
                write(r)
                kept += caught
                print(f"  {'KEEP' if caught else 'equiv'} {tid} {kind} ({detail})", flush=True)
            git(wt, "checkout", "--", ".")
        if not kept:
            print(f"wrong  {tid}: no usable wrong patch", flush=True)


def row_of(tid: str, kind: str, detail: str, patch: str, gate_ok, resolved, note: str, t0: float) -> dict:
    return {"id": tid, "label": "wrong", "kind": kind, "detail": detail, "patch": patch, "gate_ok": gate_ok,
            "judge_resolved": resolved, "accepted": False, "note": note, "seconds": round(time.time() - t0, 1)}


if __name__ == "__main__":
    main(sys.argv[1:])
