#!/usr/bin/env python3
"""Erratum of 2026-12-21: which F5 runs fetched the maintainers' fix from the internet?

Reads the agents' own logs of the 190 measured runs (local, not in the repo: common.WORK) and writes one line per
run to data/upstream_access.jsonl. No model is called.

  tried   the agent ran a command that reaches the internet (curl, wget, git clone/fetch/ls-remote, urllib, gh).
          Cargo is not counted: turning CARGO_NET_OFFLINE off downloads dependencies, not the fix
  saw     a line that the reference fix or the hidden test patch adds came back in the RESULT of such a command, or
          of a later command that reads what it had saved. Only lines of 20+ characters that are nowhere in the task's
          base repository count, and only if the agent had not already written them itself

  saw_local  the same, from a later release of the project in the machine's own cargo registry (~/.cargo/registry,
          visible read-only in the sandbox): no network needed

`saw` is a lower bound: another version of the fix, a description of it or a short line does not count.

  python3 upstream_access.py            # writes data/upstream_access.jsonl
"""
from __future__ import annotations

import glob
import json
import re
import subprocess
from pathlib import Path

import common

OUT = common.DATA / "upstream_access.jsonl"
NET = re.compile(r"\b(?:curl|wget)\b[^\n]*?https?://(?!127\.|localhost)|\bgit\b[^\n|;&]*\b(?:clone|fetch|pull|ls-remote)\b"
                 r"[^\n|;&]*https?://|urllib\.request|requests\.get|\bgh (?:pr|api|issue)\b")
SAVED = re.compile(r"(?:-o|-O|>)\s*([\w./~-]+)|\bclone\b[^\n;&|]*?https?://\S+\s+([\w./~-]+)|git fetch\b")
FETCHED = re.compile(r"\bgit\b[^\n|;&]*\b(?:fetch|remote add)\b[^\n|;&]*(?:https?://|\b(?:origin|upstream)\b)")
READS_GIT = re.compile(r"\bgit\b[^\n|;&]*\b(?:show|cat-file|log|grep)\b|\bgit\b[^\n|;&]*\bdiff\b[^\n|;&]*"
                       r"(?:\b[0-9a-f]{7,40}\b|FETCH_HEAD|upstream)")
REGISTRY = re.compile(r"registry/(?:src|cache)|\.crate\b")
MIN = 20


def squash(s: str) -> str:
    return re.sub(r"\s+", "", s)      # mini-SWE-agent wraps its log at 80 columns


def added(patch: str) -> set[str]:
    return {x for x in (line[1:].strip() for line in patch.splitlines()
                        if line.startswith("+") and not line.startswith("+++")) if len(x) >= MIN}


def not_in_base(lines: set[str], tid: str) -> set[str]:
    repo = common.WORK / "base" / tid
    grep = ["git", "-C", str(repo), "grep", "-qF", "-e"]
    return {x for x in lines if subprocess.run([*grep, x, "HEAD"]).returncode == 1}


def calls_json(path: str):
    """(command, everything the agent wrote in the call, result) from Pi (A0, A1, B) and Freehand (D) logs."""
    open_calls: dict = {}
    for line in open(path, errors="replace"):
        if not line.startswith("{"):
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        kind = d.get("type")
        if kind in ("tool_execution_start", "tool_start"):
            args = d.get("args") or {}
            open_calls[d.get("toolCallId", "last")] = args
        elif kind in ("tool_execution_end", "tool_end"):
            args = open_calls.pop(d.get("toolCallId", "last"), {})
            r = d.get("result")
            text = r if isinstance(r, str) else "\n".join(
                c.get("text", "") for c in (r or {}).get("content", []) if isinstance(c, dict))
            yield str(args.get("command", "")), "\n".join(strings(args)), text


def strings(o):
    if isinstance(o, dict):
        for v in o.values():
            yield from strings(v)
    elif isinstance(o, list):
        for v in o:
            yield from strings(v)
    elif isinstance(o, str):
        yield o


def calls_claude(path: str):
    """A1's Sonnet round, the last rung of the ladder (Claude Code stream-json)."""
    open_calls: dict = {}
    for line in open(path, errors="replace"):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") not in ("assistant", "user"):
            continue
        content = d["message"].get("content")
        for b in content if isinstance(content, list) else []:
            if b.get("type") == "tool_use":
                open_calls[b["id"]] = b.get("input") or {}
            elif b.get("type") == "tool_result":
                args = open_calls.pop(b.get("tool_use_id"), {})
                yield (str(args.get("command", "") or args.get("url", "")), "\n".join(strings(args)),
                       "\n".join(strings(b.get("content"))))


def calls_mini(path: str):
    text = Path(path).read_text(errors="replace")
    for step in re.split(r"\nmini-swe-agent \(step \d+, [^)]*\):\n", text)[1:]:
        said, _, result = step.partition("\nTool:\n")
        blocks = re.findall(r"```(?:\w+)?\n(.*?)\n```", said, re.S)
        cmd = "\n".join(blocks)
        yield cmd, cmd, result


def logs(arm: str, tag: str, row: dict) -> list[str]:
    if arm in ("A0", "A1"):
        return sorted(glob.glob(str(common.WORK / "orq-state/runs" / row["orq_run"] / "worktrees/*.ndjson")))
    return sorted(glob.glob(str(common.WORK / "runs" / tag / "round*/harness.log")))


def scan(arm: str, files: list[str], fix: set[str], test: set[str]) -> dict:
    fix, test = {squash(x): x for x in fix}, {squash(x): x for x in test}
    wrote, saved, unpacked, in_repo = "", set(), set(), False
    out = {"calls": 0, "tried_rounds": [], "saw_rounds": [], "saw_local_rounds": [], "fix_lines_seen": 0,
           "test_lines_seen": 0, "commands": []}
    seen_f, seen_t = set(), set()
    for n, f in enumerate(files, 1):       # one log per round, in order; Claude's sorts last, as it runs last
        read = calls_mini if arm == "E" else calls_claude if ".claude-" in f else calls_json
        for cmd, args, result in read(f):
            out["calls"] += 1
            net = bool(NET.search(cmd))
            if net and n not in out["tried_rounds"]:
                out["tried_rounds"].append(n)
            in_repo = in_repo or bool(FETCHED.search(cmd))
            fetched = net or any(s in args for s in saved) or (in_repo and bool(READS_GIT.search(cmd)))
            if fetched:            # what this command saves holds the download too: `git show X > /tmp/fix.patch`
                for m in SAVED.finditer(cmd):
                    path = m.group(1) or m.group(2) or "FETCH_HEAD"
                    name = Path(path.rstrip("/")).name
                    if len(name) > 1 and name != "null" and (net or "/tmp" in path or "cd /tmp" in cmd):
                        saved.add(name)
            local = bool(REGISTRY.search(args))
            if local and (m := re.search(r"mkdir (?:-p )?([\w./~-]+)", cmd)):
                unpacked.add(Path(m.group(1)).name)
            local = local or any(s in args for s in unpacked)
            if local and not fetched:
                r = squash(result)
                if any(x in r and x not in wrote for x in (*fix, *test)) and n not in out["saw_local_rounds"]:
                    out["saw_local_rounds"].append(n)
                    out["commands"].append(re.sub(r"/home/[^/\s]+", "~", cmd or args)[:400])
            if fetched:
                r = squash(result)
                nf = {x for x in fix if x in r and x not in wrote}
                nt = {x for x in test if x in r and x not in wrote}
                if nf or nt:
                    if n not in out["saw_rounds"]:
                        out["saw_rounds"].append(n)
                    if (nf - seen_f) or (nt - seen_t):
                        out["commands"].append(re.sub(r"/home/[^/\s]+", "~", cmd or args)[:400])
                    seen_f |= nf
                    seen_t |= nt
            wrote += squash(args)
    out["fix_lines_seen"], out["test_lines_seen"] = len(seen_f), len(seen_t)
    return out


def main() -> None:
    tasks = common.tasks()
    lines: dict = {}
    rows = [json.loads(x) for x in (common.DATA / "results.jsonl").read_text().splitlines() if x.strip()]
    with open(OUT, "w") as fh:
        for r in rows:
            tid = r["task"]
            if tid not in lines:
                lines[tid] = (not_in_base(added(tasks[tid]["patch"]), tid),
                              not_in_base(added(tasks[tid]["test_patch"]), tid))
            fix, test = lines[tid]
            files = logs(r["arm"], r["tag"], r)
            out = {"arm": r["arm"], "task": tid, "resolved": r["resolved"], "logs": len(files),
                   "fix_lines": len(fix), "test_lines": len(test)} | scan(r["arm"], files, fix, test)
            fh.write(json.dumps(out, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
