#!/usr/bin/env python3
"""F6 erratum: run every recorded probe again, this time with cargo inside the sandbox.

Most F6 reviews ran from a systemd unit whose PATH had no ~/.cargo/bin. orq's sandbox inherits PATH, so a probe
such as `cargo test ...` exited 127 ("cargo: comando não encontrado"), and orq 19eb6d2 counted any failure as
"probe failed as predicted". This script takes the 79 probe commands from data/verdicts.jsonl (the reason line
"probe failed as predicted: <command>") and runs each one, with orq 19eb6d2's verify.probe and F5's sandbox
settings, as F6 did, on:

  patch      the patch the reviewer saw (the corpus patch, committed on the task base)
  reference  the maintainers' fix, for rows whose patch is a wrong one (a probe that also fails there
             shows nothing about the defect)
  base       with --base: the task base with no patch, for the rows whose patch is a correct one and whose
             probe still failed on it (a probe that also fails on the base tests something that was already
             there, not the patch); written to data/probe_rerun_base.jsonl

The limit is 600 s; F6's was 180 s (amendment 2), so a run that took longer than 180 s is also marked as one
that orq would have called timed out. The 3 probes that passed in F6 are not in verdicts.jsonl (orq records
the command only when it fails), so they cannot be rerun.

  python3 code/rerun_probes.py          # resumable: rows already in data/probe_rerun.jsonl are skipped
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ORQ_F6 = Path.home() / "AI_PROJECTS/orq-runs/orq-19eb6d2"      # the orq F6 ran with (main checkout, pinned)
sys.path.insert(0, str(ORQ_F6))
import orq.sandbox  # noqa: E402,F401   (first: F5's common.py then binds to this copy)
sys.path.insert(1, str(ORQ_F6 / "docs/benchmarks/2026-12-e2e/code"))
import common  # noqa: E402
from orq import verify  # noqa: E402

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data"
OUT = DATA / "probe_rerun.jsonl"
TIMEOUT, F6_TIMEOUT = 600, 180
PREFIX = "probe failed as predicted: "
NOT_FOUND = re.compile(r"(command not found|comando não encontrado)")


def run(tid: str, patch: str, probe: str) -> dict:
    t = common.tasks()[tid]
    with tempfile.TemporaryDirectory(prefix="f6r-", dir=common.WORK) as d:
        repo = Path(d) / "repo"
        common.clone_task(tid, repo)
        r = subprocess.run(["git", "-C", str(repo), "apply", "-"], input=patch, text=True, capture_output=True) \
            if patch else None
        if r is not None and r.returncode:
            return {"outcome": "patch_did_not_apply", "seconds": 0, "tail": r.stderr[-500:]}
        tgt = Path(d) / "target"
        common.copy_target(tid, tgt)
        common.configure_sandbox(t, tgt)
        t0 = time.time()
        res = verify.probe(repo, probe, timeout=TIMEOUT, sandboxed=True)
        secs = round(time.time() - t0, 1)
    out = res.output
    if res.timed_out:
        o = "timed_out"
    elif res.ok:
        o = "passed"
    elif NOT_FOUND.search(out):
        o = "command_not_found"
    else:
        o = "failed"
    return {"outcome": o, "seconds": secs, "over_f6_limit": secs > F6_TIMEOUT, "tail": out[-1500:]}


def base_control() -> None:
    out = DATA / "probe_rerun_base.jsonl"
    done = {(r["id"], r["family"]) for r in map(json.loads, out.open())} if out.exists() else set()
    for r in map(json.loads, OUT.open()):
        if r["label"] != "right" or r["patch"]["outcome"] != "failed" or (r["id"], r["family"]) in done:
            continue
        b = run(r["id"], "", r["probe"])
        with out.open("a") as f:
            f.write(json.dumps({"id": r["id"], "family": r["family"], "probe": r["probe"], "base": b},
                               ensure_ascii=False) + "\n")
        print(f"[{time.strftime('%H:%M:%S')}] base {r['id']:28} {r['family']:6} {b['outcome']} ({b['seconds']}s)",
              flush=True)


def main() -> None:
    if subprocess.run(["bash", "-c", "command -v cargo"], capture_output=True).returncode:
        raise SystemExit("cargo is not on PATH: that is the bug this script corrects")
    if "--base" in sys.argv:
        return base_control()
    corpus = {(r["id"], r["label"], r["kind"]): r for r in map(json.loads, (DATA / "corpus.jsonl").open())
              if r.get("accepted")}
    tasks = common.tasks()
    done = {(r["id"], r["label"], r["kind"], r["family"]) for r in map(json.loads, OUT.open())} \
        if OUT.exists() else set()
    for line in (DATA / "verdicts.jsonl").open():
        v = json.loads(line)
        key = (v["id"], v["label"], v["kind"], v["family"])
        probe = next((x[len(PREFIX):] for x in v["reasons"] if x.startswith(PREFIX)), None)
        if probe is None or key in done:
            continue
        f6_out = next((x for x in v["reasons"][v["reasons"].index(PREFIX + probe) + 1:]), "")
        row = {"id": v["id"], "label": v["label"], "kind": v["kind"], "family": v["family"], "probe": probe,
               "f6_cargo_missing": bool(NOT_FOUND.search(f6_out)),
               "patch": run(v["id"], corpus[key[:3]]["patch"], probe)}
        row["reference"] = run(v["id"], tasks[v["id"]]["patch"], probe) if v["label"] == "wrong" else None
        with OUT.open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        ref = row["reference"]["outcome"] if row["reference"] else "-"
        print(f"[{time.strftime('%H:%M:%S')}] {v['label']:5} {v['id']:28} {v['family']:6} "
              f"f6_cargo_missing={row['f6_cargo_missing']!s:5} patch={row['patch']['outcome']:17} "
              f"({row['patch']['seconds']}s) reference={ref}", flush=True)


if __name__ == "__main__":
    main()
