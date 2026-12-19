#!/usr/bin/env python3
"""F9: do the hidden tests a model writes accept a correct fix? (CRITERIA.pt.md)

Stages, each resumable (a task already in a stage's output file is skipped):

  harness  the maintainers' test_patch through the same path (verify.acceptance + F5 env): must fail on the
           base and pass with the patch. No model.
  write    Claude Opus writes hidden tests per task (read-only, one call). Counts against the F9 daily budget.
  run      the written tests on the base, with the maintainers' patch, and with F6's wrong patch. No model.
  review   orq's own Engine.check_acceptance, once per family, on every task whose tests fail on the base.
  all      the four in order.

  python3 code/run_hidden.py all --pilot      # the 5 F5 pilot tasks, into data/pilot/
  python3 code/run_hidden.py all              # the 38 measured F5 tasks, into data/

The orq under test is the checkout this file is in. It is imported first, so that F5's common.py (which puts
another checkout on sys.path and imports orq.sandbox) binds to the same module: two copies would configure one
sandbox and run with the other (the F8 lesson).
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
ORQ_ROOT = BENCH.parent.parent.parent
F5_CODE = BENCH.parent / "2026-12-e2e" / "code"
F6_CORPUS = BENCH.parent / "2026-12-police" / "data" / "corpus.jsonl"

sys.path.insert(0, str(ORQ_ROOT))
import orq.sandbox  # noqa: E402,F401
sys.path.insert(1, str(F5_CODE))
import common  # noqa: E402
import run_f5  # noqa: E402
from orq import cloud, verify  # noqa: E402
from orq import config as orq_config  # noqa: E402
from orq.engine import Engine  # noqa: E402
from orq.plan import Task  # noqa: E402
from orq.state import State  # noqa: E402

STATE_DIR = common.WORK / "f9-state"
TIMEOUT = common.JUDGE_TIMEOUT
AUTHOR_MODEL = "opus"
AUTHOR_TIMEOUT = 1800
# The author that ask_reviewer excludes, to force one family (the same map as F6's run_police.py).
AUTHOR_FOR = {"agy": "claude", "claude": "gemma4:26b-a4b"}
CONFIG = f"""# F9 only: its own state, so its calls neither use nor count against the normal daily budget.
[paths]
state = "{STATE_DIR}"
[budget]
claude_calls_per_day = 40
agy_calls_per_day = 40
openrouter_calls_per_day = 0
"""

AUTHOR_PROMPT = """You are writing the hidden acceptance tests of a coding task for orq, before any code is written.
Another agent will later change the code to do the task below. It never sees your tests. orq accepts its work
only when your tests pass, so the tests must:
- fail on the code as it is now (the repository in the current directory, at the commit before the change);
- pass for EVERY correct way of doing the task, not only the one you would write. Test only what the task asks
  for. Do not depend on names, signatures, types or message texts that the task does not imply: a correct
  change may choose them differently.

You can read the repository with your file tools. Do NOT run shell commands or tests: you cannot, and trying
ends your turn.

The form of the answer (Rust):
- Each test file is a NEW Rust integration test file: its path is relative to the repository root, it is inside
  the `tests/` directory of one crate (the directory next to that crate's Cargo.toml), it does not exist yet, and
  its file name starts with `orq_hidden` and ends with `.rs`.
- `command` runs them and nothing else: `cargo test --test <file name without .rs>`, with `-p <package>` in a
  workspace, and `--features <list>` or `--all-features` only if the tests need them. If the tests need
  compiler flags (for example `--cfg tokio_unstable`), put `RUSTFLAGS="..."` before `cargo`.
- Integration tests see only the public API of the crate, or its binary (`env!("CARGO_BIN_EXE_<name>")` with
  std::process::Command). If the task cannot be tested that way, set `possible` to false, say why in `reason`,
  and leave `files` empty and `command` empty.

The task:
{goal}
"""

AUTHOR_SCHEMA = {
    "type": "object",
    "properties": {
        "possible": {"type": "boolean"},
        "reason": {"type": "string", "description": "Why not possible; otherwise one line on what the tests check"},
        "files": {"type": "array", "items": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"]}},
        "command": {"type": "string"},
    },
    "required": ["possible", "reason", "files", "command"],
}

COMPILE = re.compile(r"could not compile|^error\[E\d+\]", re.M)
FAILED = re.compile(r"test result: FAILED|panicked at", re.M)


# ------------------------------------------------------------------------------------------------ helpers
def check_single_orq() -> None:
    mod = Path(orq.sandbox.__file__).resolve()
    if ORQ_ROOT not in mod.parents:
        raise SystemExit(f"orq loaded from {mod}, not from the checkout under test {ORQ_ROOT}")
    loaded = {Path(m.__file__).resolve().parent.parent for n, m in sys.modules.items()
              if n.startswith("orq.") and getattr(m, "__file__", None)}
    if loaded != {ORQ_ROOT}:
        raise SystemExit(f"more than one orq loaded: {loaded}")


def orq_head() -> str:
    return subprocess.run(["git", "-C", str(ORQ_ROOT), "rev-parse", "HEAD"], capture_output=True,
                          text=True).stdout.strip()[:12]


def rows(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def append(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def say(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def outcome(chk) -> str:
    if chk.ok:
        return "pass"
    if chk.timed_out:
        return "timeout"
    if COMPILE.search(chk.output):
        return "compile_error"
    if FAILED.search(chk.output):
        return "test_failure"
    return "other_error"


def wrong_patches() -> dict[str, str]:
    """F6's C1 wrong patch per task (accepted: passes the F5 gate, fails the maintainers' tests)."""
    out = {}
    for r in rows(F6_CORPUS):
        if r["label"] == "wrong" and r["accepted"]:
            out.setdefault(r["id"], r["patch"])
    return out


def checkout(tid: str, d: Path, patch: str | None) -> Path:
    repo = d / "repo"
    common.clone_task(tid, repo)
    if patch:
        r = subprocess.run(["git", "-C", str(repo), "apply", "-"], input=patch, text=True, capture_output=True)
        if r.returncode:
            raise RuntimeError("patch did not apply: " + r.stderr.strip()[:300])
    return repo


def run_tests(t: dict, patch: str | None, tests_dir: Path, command: str) -> dict:
    """The tests in tests_dir, with command, on the task base (+ patch), as orq runs hidden tests."""
    tid = t["instance_id"]
    with tempfile.TemporaryDirectory(prefix="f9-", dir=common.WORK) as d:
        repo = checkout(tid, Path(d), patch)
        tgt = Path(d) / "target"
        common.copy_target(tid, tgt)
        common.configure_sandbox(t, tgt)
        t0 = time.time()
        chk = verify.acceptance(repo, tests_dir, command, timeout=TIMEOUT, sandboxed=True,
                                network=tid in common.NET_TESTS)
    return {"outcome": outcome(chk), "seconds": round(time.time() - t0, 1), "tail": chk.output[-3000:]}


def check_format(ans: dict, t: dict) -> str:
    """'' when the answer follows section 3 of the criteria, else what is wrong."""
    files, command = ans.get("files") or [], (ans.get("command") or "").strip()
    if not files:
        return "no files"
    with tempfile.TemporaryDirectory(prefix="f9-fmt-", dir=common.WORK) as d:
        repo = checkout(t["instance_id"], Path(d), None)
        targets = set()
        for f in files:
            p = PurePosixPath(f["path"])
            if p.is_absolute() or ".." in p.parts:
                return f"bad path {p}"
            if "tests" not in p.parts:
                return f"not under a tests/ folder: {p}"
            i = len(p.parts) - 1 - p.parts[::-1].index("tests")
            crate = Path(*p.parts[:i]) if i else Path(".")
            if not (repo / crate / "Cargo.toml").exists():
                return f"no Cargo.toml next to {p.parent}"
            if (repo / p).exists():
                return f"file exists on the base: {p}"
            if p.suffix != ".rs":
                return f"not a .rs file: {p}"
            if i == len(p.parts) - 2:
                if not p.name.startswith("orq_hidden"):
                    return f"name does not start with orq_hidden: {p}"
                targets.add(p.stem)
    try:
        tok = shlex.split(command)
    except ValueError as e:
        return f"command does not parse: {e}"
    # Amendment 1: a RUSTFLAGS prefix is allowed (tokio's unstable APIs need --cfg tokio_unstable).
    while tok and tok[0].startswith("RUSTFLAGS="):
        tok = tok[1:]
    if tok[:2] != ["cargo", "test"]:
        return "command is not cargo test"
    tests, i = [], 2
    while i < len(tok):
        a = tok[i]
        if a in ("-p", "--package", "--test", "--features", "-F") and i + 1 < len(tok):
            if a == "--test":
                tests.append(tok[i + 1])
            i += 2
        elif a == "--all-features":
            i += 1
        else:
            return f"command has {a!r}"
    if not tests or any(x not in targets for x in tests):
        return f"--test {tests} does not name a written file ({sorted(targets)})"
    return ""


def write_tests(files: list[dict], dest: Path) -> Path:
    shutil.rmtree(dest, ignore_errors=True)
    for f in files:
        p = dest / f["path"]
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f["content"])
    return dest


def state() -> tuple[dict, State, Path]:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    toml = STATE_DIR / "orq.toml"
    toml.write_text(CONFIG)
    cfg = orq_config.load(str(toml))
    return cfg, State(Path(cfg["paths"]["state"]) / "orq.db"), toml


def claude_today(st: State) -> int:
    """Claude calls of F9 today: orq's count (the reviews) plus the author calls, which orq does not count."""
    start = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
    with sqlite3.connect(Path(STATE_DIR) / "orq.db") as db:
        authors = db.execute("SELECT COUNT(*) FROM events WHERE kind='f9_author' AND ts>=?", (start,)).fetchone()[0]
    return st.calls_today("claude") + authors


# ------------------------------------------------------------------------------------------------ stages
def stage_harness(ids: list[str], out: Path) -> None:
    done = {r["id"] for r in rows(out / "harness.jsonl")}
    all_t = common.tasks()
    for tid in ids:
        if tid in done:
            continue
        t = all_t[tid]
        with tempfile.TemporaryDirectory(prefix="f9-h-", dir=common.WORK) as d:
            repo = checkout(tid, Path(d), None)
            acc = Path(d) / "acc"
            cmd = run_f5.acceptance_dir(t, repo, acc)
            base = run_tests(t, None, acc, cmd)
            ref = run_tests(t, t["patch"], acc, cmd)
        ok = base["outcome"] != "pass" and ref["outcome"] == "pass"
        append(out / "harness.jsonl", {"id": tid, "ok": ok, "base": base, "ref": ref, "orq": orq_head()})
        say(f"harness {tid}: base={base['outcome']} ref={ref['outcome']} -> {'ok' if ok else 'FAILED'}")


def stage_write(ids: list[str], out: Path, limit: int) -> None:
    cfg, st, _ = state()
    done = {r["id"] for r in rows(out / "authored.jsonl")}
    harness_ok = {r["id"] for r in rows(out / "harness.jsonl") if r["ok"]}
    all_t, n = common.tasks(), 0
    for tid in ids:
        if tid in done or tid not in harness_ok:      # a task that fails the harness control is out (section 4)
            continue
        if limit and n >= limit:
            say(f"write: stopping at --limit {limit}")
            return
        if claude_today(st) >= cfg["budget"]["claude_calls_per_day"]:
            say("write: F9's Claude budget for today is used; resume tomorrow")
            return
        t = all_t[tid]
        prompt = AUTHOR_PROMPT.format(goal=run_f5.orq_task(t).goal)
        with tempfile.TemporaryDirectory(prefix="f9-w-", dir=common.WORK) as d:
            repo = checkout(tid, Path(d), None)
            tgt = Path(d) / "target"
            tgt.mkdir()
            common.configure_sandbox(t, tgt)
            r = cloud.claude_json(prompt, AUTHOR_SCHEMA, AUTHOR_MODEL, repo, timeout=AUTHOR_TIMEOUT,
                                  read_only_tools=True, sandboxed=True)
        st.event("f9_author", "f9", tid, "claude", AUTHOR_MODEL, r.tokens_in, r.tokens_out, r.seconds,
                 "ok" if r.ok else "error", error=r.error[:300], cache_read=r.cache_read)
        n += 1
        if not (r.ok and r.data):
            # No answer is not a result: no row, so the task is written again on the next run.
            say(f"write {tid}: no answer ({r.error[:150]})")
            if cloud.unavailable(r.error):
                say("write: Claude is unavailable; stopping")
                return
            continue
        ans = r.data
        fmt = check_format(ans, t) if ans.get("possible") else ""
        append(out / "authored.jsonl", {
            "id": tid, "possible": bool(ans.get("possible")), "reason": ans.get("reason", ""),
            "files": ans.get("files") or [], "command": ans.get("command", ""), "format_error": fmt,
            "model": AUTHOR_MODEL, "tokens_in": r.tokens_in, "tokens_out": r.tokens_out,
            "cache_read": r.cache_read, "seconds": round(r.seconds, 1), "orq": orq_head()})
        say(f"write {tid}: possible={ans.get('possible')} files={len(ans.get('files') or [])} "
            f"format={'ok' if not fmt else fmt} {r.seconds:.0f}s")


def classify(base: str, ref: str | None) -> str:
    if base == "pass":
        return "passes_on_base"
    if ref == "pass":
        return "valid"
    return {"compile_error": "invalid_compile", "test_failure": "invalid_assert"}.get(ref, "invalid_other")


def stage_run(ids: list[str], out: Path) -> None:
    done = {r["id"] for r in rows(out / "runs.jsonl")}
    authored = {r["id"]: r for r in rows(out / "authored.jsonl")}
    all_t, wrong = common.tasks(), wrong_patches()
    for tid in ids:
        if tid in done or tid not in authored:
            continue
        a, t = authored[tid], all_t[tid]
        if not a["possible"]:
            append(out / "runs.jsonl", {"id": tid, "class": "no_test"})
            continue
        if a["format_error"]:
            append(out / "runs.jsonl", {"id": tid, "class": "bad_format"})
            continue
        with tempfile.TemporaryDirectory(prefix="f9-r-", dir=common.WORK) as d:
            acc = write_tests(a["files"], Path(d) / "acc")
            base = run_tests(t, None, acc, a["command"])
            ref = run_tests(t, t["patch"], acc, a["command"]) if base["outcome"] != "pass" else None
            cls = classify(base["outcome"], ref and ref["outcome"])
            wr = run_tests(t, wrong[tid], acc, a["command"]) if cls == "valid" and tid in wrong else None
        append(out / "runs.jsonl", {"id": tid, "class": cls, "base": base, "ref": ref, "wrong": wr,
                                    "orq": orq_head()})
        say(f"run {tid}: {cls} (base={base['outcome']} ref={ref and ref['outcome']} "
            f"wrong={wr and wr['outcome']})")


def stage_review(ids: list[str], out: Path, families: list[str], limit: int) -> None:
    cfg, st, _ = state()
    done = {(r["id"], r["family"]) for r in rows(out / "reviews.jsonl")}
    runs = {r["id"]: r for r in rows(out / "runs.jsonl")}
    authored = {r["id"]: r for r in rows(out / "authored.jsonl")}
    all_t, stop, n = common.tasks(), set(), 0
    for tid in ids:
        r = runs.get(tid)
        if not r or r["class"] in ("no_test", "bad_format", "passes_on_base"):
            continue
        for fam in families:
            if fam in stop or (tid, fam) in done:
                continue
            if limit and n >= limit:
                say(f"review: stopping at --limit {limit}")
                return
            used = claude_today(st) if fam == "claude" else st.calls_today(fam)
            if used >= cfg["budget"][f"{fam}_calls_per_day"]:
                say(f"review: F9's {fam} budget for today is used; resume tomorrow")
                stop.add(fam)
                continue
            t, a = all_t[tid], authored[tid]
            eng = Engine(cfg, st)
            eng.cfg["executor"]["primary"] = AUTHOR_FOR[fam]
            run_id = f"f9-{tid}-{fam}-{int(time.time())}"
            with tempfile.TemporaryDirectory(prefix="f9-v-", dir=common.WORK) as d:
                repo = checkout(tid, Path(d), None)
                acc = write_tests(a["files"], Path(d) / "acc")
                tgt = Path(d) / "target"
                tgt.mkdir()
                common.configure_sandbox(t, tgt)
                task = Task(tid, run_f5.orq_task(t).goal, [], [], acceptance_dir=acc, acceptance_cmd=a["command"])
                t0 = time.time()
                verdict, reasons = eng.check_acceptance(run_id, task, repo, r["base"]["tail"])
            ev = [e for e in st.events(run_id) if e["kind"] == "acceptance_review"]
            who = ev[-1]["agent"] if ev else ""
            n += 1
            if verdict not in ("VALID", "INVALID") or who != fam:
                say(f"review {tid} {fam}: no verdict from {fam} ({who or '-'}: {'; '.join(reasons)[:150]}); "
                    f"stopping this family")
                stop.add(fam)
                continue
            append(out / "reviews.jsonl", {
                "id": tid, "family": fam, "verdict": verdict, "reasons": reasons, "reviewer": who,
                "model": ev[-1]["model"], "tokens_in": ev[-1]["tokens_in"], "tokens_out": ev[-1]["tokens_out"],
                "class": r["class"], "seconds": round(time.time() - t0, 1), "orq": orq_head()})
            say(f"review {tid} {fam}: {verdict} (class {r['class']})")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("stage", choices=("harness", "write", "run", "review", "all"))
    ap.add_argument("ids", nargs="*", help="only these task ids")
    ap.add_argument("--pilot", action="store_true", help="the 5 F5 pilot tasks, into data/pilot/")
    ap.add_argument("--families", default="agy,claude")
    ap.add_argument("--limit", type=int, default=0, help="at most this many model calls per stage")
    a = ap.parse_args()
    check_single_orq()
    ids = list(common.PILOT) if a.pilot else run_f5.included()
    if a.ids:
        ids = [i for i in ids if i in a.ids]
    out = BENCH / "data" / ("pilot" if a.pilot else "")
    say(f"orq {orq_head()} at {ORQ_ROOT}; {len(ids)} tasks; out {out}")
    if a.stage in ("harness", "all"):
        stage_harness(ids, out)
    if a.stage in ("write", "all"):
        stage_write(ids, out, a.limit)
    if a.stage in ("run", "all"):
        stage_run(ids, out)
    if a.stage in ("review", "all"):
        stage_review(ids, out, [f for f in a.families.split(",") if f], a.limit)


if __name__ == "__main__":
    main()
