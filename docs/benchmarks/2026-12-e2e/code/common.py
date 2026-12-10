"""F5 shared code: task list, paths, per-task sandbox settings, and the judge (the same for every arm).

The judge follows each task's own eval_script from SWE-bench Multilingual: restore the test files to the base
version, apply test_patch, run the task's cargo test command, and read the log with the same regex as the
swebench harness (parse_log_cargo). Resolved = every FAIL_TO_PASS and PASS_TO_PASS test passed.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
DATA = BENCH / "data"
ORQ = Path.home() / "AI_PROJECTS/orquestrador"
WORK = Path.home() / "AI_PROJECTS/orq-runs/f5-e2e"
sys.path.insert(0, str(ORQ))
from orq import sandbox  # noqa: E402

DATASET = "SWE-bench/SWE-bench_Multilingual"
REVISION = "846e647b9f33c0b51b739d005d13d85493c9af09"
IDS_SHA256 = "0eb34b134d27dbff989515ee3d4237e8f1835dd522138af7d46de260157d33af"
RUST_REPOS = ("astral-sh/ruff", "burntsushi/ripgrep", "nushell/nushell", "sharkdp/bat", "tokio-rs/axum",
              "tokio-rs/tokio", "uutils/coreutils")
PILOT = ("astral-sh__ruff-15356", "nushell__nushell-12950", "tokio-rs__axum-1730", "tokio-rs__tokio-6551",
         "tokio-rs__tokio-6724")
JUDGE_TIMEOUT = 2400
TEST_LINE = re.compile(r"^test\s+(\S+)\s+\.\.\.\s+(\w+)$")       # swebench parse_log_cargo


# hidden tests of these tasks connect to google.com:80 (tokio rt_metrics io_driver_*): the judge needs network
NET_TESTS = {"tokio-rs__tokio-4898", "tokio-rs__tokio-6551"}


def tasks() -> dict[str, dict]:
    return {t["instance_id"]: t for t in json.loads((DATA / "tasks.json").read_text())}


def as_list(v) -> list[str]:
    return json.loads(v) if isinstance(v, str) else list(v)


def mirror(repo: str) -> Path:
    return WORK / "mirrors" / (repo.replace("/", "__") + ".git")


def base_repo(tid: str) -> Path:
    return WORK / "base" / tid


def target(tid: str) -> Path:
    return WORK / "targets" / tid


def git(cwd: Path, *args: str, check: bool = True, env: dict | None = None) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=env)
    if check and r.returncode:
        raise RuntimeError(f"git {' '.join(args[:3])} in {cwd}: {r.stderr.strip()[:500]}")
    return r.stdout.strip()


def env_for(task: dict, target_dir: Path) -> dict[str, str]:
    """Environment of every cargo command for this task: its pinned toolchain, offline, its build dir."""
    return {"RUSTUP_TOOLCHAIN": task["rust_version"], "CARGO_NET_OFFLINE": "true",
            "CARGO_TARGET_DIR": str(target_dir), "CARGO_TERM_COLOR": "never",
            # the official images are Debian with OpenSSL 3 and GCC < 15; this host has OpenSSL 4.1 and GCC 16.
            # Old openssl-sys rejects OpenSSL 4, and old oniguruma C code does not compile as C23 (GCC 15+ default).
            "OPENSSL_INCLUDE_DIR": "/usr/include/openssl-3", "OPENSSL_LIB_DIR": "/usr/lib/openssl-3",
            "CFLAGS": "-std=gnu17"}


def configure_sandbox(task: dict, target_dir: Path) -> None:
    # read-only: the toolchains, and the harness binaries (uv tools in ~/.local, Pi in ~/.npm-global)
    sandbox.configure({"ro": ["~/.cargo", "~/.rustup", "~/.local/bin", "~/.local/share/uv", "~/.npm-global"],
                       "rw": [str(target_dir)], "env": env_for(task, target_dir)})


def clone_task(tid: str, dest: Path) -> None:
    """A fresh working copy of the task base (the F5 base commit: SWE-bench base + pinned Cargo.lock if any)."""
    shutil.rmtree(dest, ignore_errors=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    # Only the f5/base branch and no tags: the clone holds the base and its ancestors, never the later commits
    # (one of them is the fix).
    subprocess.run(["git", "clone", "-q", "--no-hardlinks", "--single-branch", "--branch", "f5/base", "--no-tags",
                    str(base_repo(tid)), str(dest)], check=True)
    git(dest, "remote", "remove", "origin")


def copy_target(tid: str, dest: Path) -> None:
    """A private copy of the warm build dir of the task (reflink on btrfs: cheap)."""
    shutil.rmtree(dest, ignore_errors=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = target(tid)
    if src.exists():
        subprocess.run(["cp", "-a", "--reflink=auto", str(src), str(dest)], check=True)
    else:
        dest.mkdir()


def judge_script(task: dict, wt: Path) -> str:
    """The task's eval_script, made to run here: cd to the copy, without the Docker-only git lines."""
    out = []
    skip = ("git config --global", "git status", "git show", "git -c core.fileMode=false diff")
    for line in task["eval_script"].splitlines():
        if line.strip() == "cd /testbed":
            out.append(f"cd '{wt}'")
        elif line.startswith(skip):
            continue
        else:
            out.append(line)
    return "\n".join(out) + "\n"


def parse(log: str) -> dict[str, str]:
    status = {}
    for line in log.split("\n"):
        m = TEST_LINE.match(line.strip())
        if m:
            name, outcome = m.groups()
            if outcome == "ok":
                status[name] = "PASSED"
            elif outcome == "FAILED":
                status[name] = "FAILED"
    return status


def judge(task: dict, worktree: Path, target_dir: Path, extra_patch: str | None = None,
          log_file: Path | None = None) -> dict:
    """Run the hidden tests of the task on a copy of worktree. extra_patch: applied first (the controls)."""
    configure_sandbox(task, target_dir)
    with tempfile.TemporaryDirectory(prefix="f5-judge-", dir=WORK) as t:
        wt = Path(t) / "ws"
        # fresh mtimes (copy, not copy2): otherwise cargo can reuse test binaries built in the agent's worktree,
        # whose env!("CARGO_MANIFEST_DIR") points at a path the judge sandbox cannot see (insta then panics)
        shutil.copytree(worktree, wt, symlinks=True, copy_function=shutil.copy)
        if extra_patch:
            r = subprocess.run(["git", "-C", str(wt), "apply", "-"], input=extra_patch, text=True,
                               capture_output=True)
            if r.returncode:
                return {"resolved": False, "error": "patch_apply: " + r.stderr[:300], "f2p": {}, "p2p": {}}
        script = Path(t) / "eval.sh"
        script.write_text(judge_script(task, wt))
        cmd = sandbox.wrap(["bash", str(script)], rw=(wt, Path(t)), no_network=task["instance_id"] not in NET_TESTS)
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=JUDGE_TIMEOUT)
            log, timeout = r.stdout + r.stderr, False
        except subprocess.TimeoutExpired as e:
            log, timeout = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (
                e.stdout or ""), True
        st = parse(log)
        if log_file:
            Path(log_file).write_text(log)
    f2p = {n: st.get(n, "MISSING") for n in as_list(task["FAIL_TO_PASS"])}
    p2p = {n: st.get(n, "MISSING") for n in as_list(task["PASS_TO_PASS"])}
    ok = all(v == "PASSED" for v in (*f2p.values(), *p2p.values()))
    return {"resolved": ok and not timeout, "timeout": timeout, "f2p": f2p, "p2p": p2p,
            "f2p_failing": [n for n, v in f2p.items() if v != "PASSED"],
            "p2p_failing": [n for n, v in p2p.items() if v != "PASSED"], "log_tail": log[-3000:]}
