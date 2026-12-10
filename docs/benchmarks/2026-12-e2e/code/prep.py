#!/usr/bin/env python3
"""F5 preparation (network, outside the sandbox):

  python3 prep.py tasks      # download the dataset rows, keep the 43 Rust tasks, check the id hash -> data/tasks.json
  python3 prep.py repos      # mirror the 7 repositories, make each task's base repo, cargo fetch

The base repo of a task has one branch, f5/base: the SWE-bench base commit, plus one commit with the Cargo.lock
that SWE-bench ships for that task (tokio and axum tasks), as the official images do. Dependencies are fetched for
three states (base; base + test_patch; base + patch + test_patch) so that the controls and the judge run offline.
"""
import hashlib
import json
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from common import DATA, DATASET, IDS_SHA256, RUST_REPOS, WORK, base_repo, env_for, git, mirror, target

ROWS = "https://datasets-server.huggingface.co/rows?dataset={ds}&config=default&split=test&offset={o}&length=100"
FIXTURE = ("https://raw.githubusercontent.com/SWE-bench/SWE-bench/main/swebench/harness/constants/fixtures/"
           "{tid}.Cargo.lock")
KEEP = ("instance_id", "repo", "base_commit", "problem_statement", "patch", "test_patch", "FAIL_TO_PASS",
        "PASS_TO_PASS", "eval_script", "created_at", "version", "image")
FIXED = {"GIT_AUTHOR_NAME": "f5", "GIT_AUTHOR_EMAIL": "f5@localhost", "GIT_COMMITTER_NAME": "f5",
         "GIT_COMMITTER_EMAIL": "f5@localhost", "GIT_AUTHOR_DATE": "2026-12-08T00:00:00Z",
         "GIT_COMMITTER_DATE": "2026-12-08T00:00:00Z"}


def get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "f5-benchmark"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def cmd_tasks(rust_versions: Path) -> None:
    rows = []
    for o in (0, 100, 200):
        rows += [r["row"] for r in json.loads(get(ROWS.format(ds=DATASET, o=o)))["rows"]]
    rust = sorted((r for r in rows if r["repo"] in RUST_REPOS), key=lambda r: r["instance_id"])
    ids = "\n".join(r["instance_id"] for r in rust)
    digest = hashlib.sha256(ids.encode()).hexdigest()
    if digest != IDS_SHA256:
        raise SystemExit(f"task list hash changed: {digest}")
    versions = dict(line.split() for line in rust_versions.read_text().splitlines() if line.strip())
    out = [{k: r[k] for k in KEEP} | {"rust_version": versions[r["instance_id"]]} for r in rust]
    DATA.mkdir(exist_ok=True)
    (DATA / "tasks.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(len(out), "tasks; ids sha256", digest)


def fetch(cwd: Path, task: dict) -> None:
    env = dict(__import__("os").environ, **env_for(task, target(task["instance_id"])))
    env.pop("CARGO_NET_OFFLINE")
    r = subprocess.run(["cargo", "fetch"], cwd=cwd, env=env, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"cargo fetch {task['instance_id']}: {r.stderr[-800:]}")


def cmd_repos(only: list[str]) -> None:
    from common import tasks
    ts = tasks()
    for repo in RUST_REPOS:
        m = mirror(repo)
        if not m.exists():
            m.parent.mkdir(parents=True, exist_ok=True)
            print("mirror", repo, flush=True)
            subprocess.run(["git", "clone", "-q", "--mirror", f"https://github.com/{repo}.git", str(m)], check=True)
    for tid, t in ts.items():
        if only and tid not in only:
            continue
        b = base_repo(tid)
        if not b.exists():
            subprocess.run(["git", "clone", "-q", "--no-checkout", str(mirror(t["repo"])), str(b)], check=True)
            git(b, "checkout", "-q", "-b", "f5/base", t["base_commit"])
            try:
                lock = get(FIXTURE.format(tid=tid))
            except urllib.error.HTTPError:
                lock = None
            if lock:
                (b / "Cargo.lock").write_bytes(lock)
                git(b, "add", "-f", "Cargo.lock")
                git(b, "commit", "-q", "-m", "f5: Cargo.lock from the SWE-bench fixtures",
                    env=dict(__import__("os").environ, **FIXED))
        # dependencies for the three states the controls and the judge build
        fetch(b, t)
        # Each state on a fresh clone, patches first: cargo fetch may rewrite an old Cargo.lock format, and a
        # patch that touches Cargo.lock would then no longer apply (bat-562, 2019).
        for patches in ((t["test_patch"],), (t["patch"], t["test_patch"])):
            with tempfile.TemporaryDirectory(dir=WORK) as d:
                wt = Path(d) / "ws"
                subprocess.run(["git", "clone", "-q", "--single-branch", "--branch", "f5/base", str(b), str(wt)],
                               check=True)
                for patch in patches:
                    subprocess.run(["git", "-C", str(wt), "apply", "-"], input=patch, text=True, check=True)
                fetch(wt, t)
        print(tid, git(b, "rev-parse", "HEAD")[:12], "lock" if (b / "Cargo.lock").exists() else "", flush=True)


if __name__ == "__main__":
    if sys.argv[1] == "tasks":
        cmd_tasks(Path(sys.argv[2]))
    elif sys.argv[1] == "repos":
        cmd_repos(sys.argv[2:])
