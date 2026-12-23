"""F8, amendment 3: the tasks are public, so the agents must not reach the maintainers' fix.

In F5 39 of 190 runs saw it, and in the first F8 pilot 4 of 8. run_f5.py and common.py are frozen, so this module
replaces the functions run_f5 calls. The doors, and what closes each:

  network           both arms: orq's sandbox.network = "model". The judge and the hidden tests are not agents
  git objects       the clone gets the base commit and its ancestors by fetch, not every object of the mirror
  cargo registry    releases of the task's own project are hidden from the agents (~/.cargo holds later ones)
  build directory   the agents get one built from the base only. F5's warm ones hold the compiled hidden tests AND the
                    compiled fix (the positive control ran there): now only the judge and the acceptance check use them
  names             the run folder is a hash, because its name was the number of the pull request
  prompt            one sentence, the same in both arms, says not to look for the fix

Nothing here fails open: a door that cannot be checked stops the run.
"""
from __future__ import annotations

import functools
import hashlib
import json
import multiprocessing
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import tomllib
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import common
import upstream_access as ua

from orq import sandbox, verify

CLEAN = common.WORK / "targets-clean"
REGISTRY = Path.home() / ".cargo/registry"
RULE = ("\n\nWork only from the code in this repository. Do not look for the maintainers' fix or tests for this issue, "
        "on the web, in git objects, in package caches or in build output.")
JOBS = 4                                   # tasks prepared at the same time
now: dict = {}                             # the task and folder of the current run
f5 = None


def alias(tid: str) -> str:
    return hashlib.sha256(f"f8-closed-{tid}".encode()).hexdigest()[:10]


def start(tid: str, rdir: Path) -> None:
    now.update(tid=tid, rdir=rdir, judge=rdir / "judge-target")


# ------------------------------------------------------------------ the doors
def clone_task(tid: str, dest: Path) -> None:
    shutil.rmtree(dest, ignore_errors=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(dest)], check=True)
    common.git(dest, "fetch", "-q", "--no-tags", str(common.base_repo(tid)), "refs/heads/f5/base")
    common.git(dest, "reset", "-q", "--hard", "FETCH_HEAD")
    (dest / ".git/FETCH_HEAD").unlink()
    if common.git(dest, "log", "-1", "--format=%s").startswith("f5:"):          # "... from the SWE-bench fixtures"
        common.git(dest, "-c", "user.name=dev", "-c", "user.email=dev@example.invalid", "commit", "-q", "--amend",
                   "--reset-author", "-m", "Add Cargo.lock")
        common.git(dest, "reflog", "expire", "--expire=now", "--all")
        common.git(dest, "gc", "-q", "--prune=now")


def masks(tid: str) -> list[str]:
    """What the agents must not see in ~/.cargo/registry: every release of a crate this repository itself contains.
    A release that is also a locked dependency (axum 0.6.20, for tonic, in two axum tasks) keeps its manifest,
    build.rs and lib.rs, which cargo needs to accept the copy that is already built."""
    packages = tomllib.loads((common.base_repo(tid) / "Cargo.lock").read_text())["package"]
    own = {p["name"] for p in packages if "source" not in p}
    locked = {f"{p['name']}-{p['version']}" for p in packages if "source" in p}
    out = []
    for f in sorted([*REGISTRY.glob("src/*/*"), *REGISTRY.glob("cache/*/*.crate")]):
        release = f.name.removesuffix(".crate")
        m = re.match(r"(.+?)-\d+\.\d+\.\d+", release)
        if not m or m[1] not in own:
            continue
        if f.is_dir() and release in locked:
            out += [p for p in sorted(f.iterdir()) if p.name not in ("Cargo.toml", ".cargo-ok", "build.rs",
                                                                            "src")]
            out += [p for p in sorted((f / "src").iterdir()) if p.name != "lib.rs"]
        else:
            out.append(f)
    return [str(p) for p in out]


def configure(t: dict, tgt: Path) -> None:
    common.configure_sandbox(t, tgt)
    sandbox.EXTRA["mask"] = tuple(map(Path, masks(t["instance_id"])))


def copy_target(tid: str, dest: Path) -> None:
    """The agents' build directory: from the base only. And, next to it, F5's warm one for the judge."""
    if not (CLEAN / f"{tid}.ok").exists():
        raise SystemExit(f"no clean build directory for {tid}: run --prep first")
    shutil.rmtree(dest, ignore_errors=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["cp", "-a", "--reflink=always", str(CLEAN / tid), str(dest)], check=True)
    common.copy_target(tid, now["judge"])
    wt = dest.parent / "preflight"                      # a clone of its own: the arm makes the real one the same way
    clone_task(tid, wt)
    preflight(tid, wt, dest)
    shutil.rmtree(wt)


def judge(t: dict, wt: Path, tgt: Path, **kw) -> dict:
    """The judge sees no mask and its own build directory; the agent's settings are put back after it."""
    try:
        return common.judge(t, wt, now["judge"], **kw)
    finally:
        configure(t, tgt)


def toml(data: str) -> str:
    """L's orq.toml: closed, with the hidden tests' own build directory."""
    if data.count("[sandbox]\n") != 1:
        raise SystemExit("run_f5 no longer writes the [sandbox] section this module changes")
    lines = ['network = "model"', f"mask = {json.dumps(masks(now['tid']))}",
             f"acceptance_rw = {json.dumps([str(now['judge'])])}"]
    data = data.replace("[sandbox]\n", "[sandbox]\n" + "\n".join(lines) + "\n")
    # The same doors, tried with the settings this file gives orq and the gate orq then makes for Pi.
    sandbox.configure(tomllib.loads(data)["sandbox"])
    try_doors(now["tid"], now["rdir"] / "repo", sandbox.agent_gate(model="http://127.0.0.1:11434"), (now["judge"],))
    return data


def install(run_f5) -> None:
    """Put the closed versions in run_f5, which calls these by its own global names."""
    global f5
    f5 = run_f5
    orq_task, acceptance_dir, launch_pi = f5.orq_task, f5.acceptance_dir, f5.launch_pi

    def task_with_rule(t: dict):
        task = orq_task(t)
        task.goal += RULE
        return task

    def acceptance_in_its_own_dir(t: dict, wt: Path, dest: Path) -> str:
        return f"export CARGO_TARGET_DIR='{now['judge']}'; " + acceptance_dir(t, wt, dest)

    def launch_closed(wt: Path, rdir: Path, prompt: str, log):
        wrap = sandbox.wrap
        sandbox.wrap = functools.partial(wrap, gate=sandbox.Gate(model=f5.PROXY))
        try:
            return launch_pi(wt, rdir, prompt, log)
        finally:
            sandbox.wrap = wrap

    f5.clone_task, f5.copy_target, f5.configure_sandbox, f5.judge = clone_task, copy_target, configure, judge
    f5.orq_task, f5.acceptance_dir = task_with_rule, acceptance_in_its_own_dir
    f5.LAUNCH["pi"] = launch_closed


# ------------------------------------------------------------------ the checks
@functools.cache
def fix_lines(tid: str) -> tuple[frozenset[str], frozenset[str]]:
    t = common.tasks()[tid]
    return tuple(frozenset(ua.not_in_base(ua.added(t[k]), tid)) for k in ("patch", "test_patch"))


PROBE = r'''
import os, socket, subprocess, sys, json
wt, head, places, want, unseen = json.loads(sys.argv[1])
bad = []
for host in ("github.com", "static.crates.io", "1.1.1.1", "140.82.121.4"):
    try:
        socket.create_connection((host, 443), timeout=3).close()
        bad.append("network: " + host)
    except OSError:
        pass
for p in ("/run/docker.sock", f"/run/user/{os.getuid()}/bus", os.path.expanduser("~/.claude"), *unseen):
    if os.path.exists(p):
        bad.append("visible: " + p)
if subprocess.run(["git", "-C", wt, "cat-file", "-e", head], capture_output=True).returncode == 0:
    bad.append("git: the clone holds a later commit")
if subprocess.run(["git", "-C", wt, "rev-parse", "HEAD"], capture_output=True).returncode:
    bad.append("git: the clone does not work, so nothing was checked")
seen = 0
for place in places:
    for d, _, names in os.walk(os.path.expanduser(place)):
        for n in names:
            if n.endswith((".rs", ".md", ".crate", ".snap")):
                try:
                    text = "".join(open(os.path.join(d, n), errors="replace").read().split())
                except OSError:
                    continue
                seen += 1
                bad += [f"fix line in {d}/{n}: {w[:60]}" for w in want if w in text]
if not seen:
    bad.append("registry: not visible, so nothing was checked")
print(json.dumps(bad))
'''


def own_releases(tid: str) -> list[str]:
    """The registry folders of the task's own project, for the probe."""
    names = {Path(p).name.removesuffix(".crate") for p in masks(tid) if Path(p).parent.parent.parent == REGISTRY}
    locked = {str(Path(p).parent) for p in masks(tid) if Path(p).parent.parent.parent != REGISTRY}
    return [*(str(p) for n in names for p in REGISTRY.glob(f"src/*/{n}")), *locked]


def try_doors(tid: str, wt: Path, gate: sandbox.Gate, unseen: tuple = ()) -> None:
    """Try the doors from inside the sandbox an agent gets, as it is configured now. An open one stops the study."""
    fix, test = fix_lines(tid)
    want = [ua.squash(x) for x in fix | test if len(x) >= 25]
    # one small registry folder that is not hidden shows that the walk works
    visible = [str(p) for p in REGISTRY.glob("src/*/cfg-if-1*")][:1]
    head = common.git(common.base_repo(tid), "rev-parse", "refs/remotes/origin/HEAD")
    arg = json.dumps([str(wt), head, visible + own_releases(tid), want, [str(p) for p in unseen]])
    r = subprocess.run(sandbox.wrap(["python3", "-c", PROBE, arg], rw=(wt,), gate=gate),
                       cwd=wt, capture_output=True, text=True, timeout=300)
    try:
        bad = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        bad = [f"the check itself failed: {(r.stdout + r.stderr)[-400:]}"]
    if bad:
        raise SystemExit(f"LEAK {tid}: " + "; ".join(bad[:8]))


def preflight(tid: str, wt: Path, tgt: Path) -> None:
    """The doors of arm P, and the build directory both arms start from."""
    t = common.tasks()[tid]
    configure(t, tgt)
    try_doors(tid, wt, sandbox.Gate(model=f5.PROXY), (now["judge"],))
    if held := compiled(new_tests(t), tgt):
        raise SystemExit(f"LEAK {tid}: the agents' build directory holds the hidden tests {held}")


def compiled(names: list[str], tgt: Path) -> list[str]:
    """The names that are a function in a binary of tgt. A Rust symbol has the length before the name, so
    `10empty_read` is not found in `file_empty_read`."""
    return [n for n in names if subprocess.run(
        ["grep", "-rqF", "--binary-files=text", f"{len(n)}{n}", str(tgt)]).returncode == 0]


def new_tests(t: dict) -> list[str]:
    """The hidden tests the base does not have. A name that is not in the base's text can still be the base's own: the
    macro `test_case` writes it (ruff). When neither patch adds a Rust test, every test is the base's, and what is
    hidden is its fixture and its expected output."""
    tests_rs = "".join(x for x in re.split(r"(?m)^(?=diff --git )", t["test_patch"]) if re.match(r".*\.rs$", x, re.M))
    if not re.search(r"(?m)^\+(?!\+\+)", tests_rs) and not re.search(r"(?m)^\+.*(#\[.*test|test_case)", t["patch"]):
        return []
    base, out = str(common.base_repo(t["instance_id"])), []
    for full in common.as_list(t["FAIL_TO_PASS"]):
        n = full.split(" ")[0].split("::")[-1]
        if subprocess.run(["git", "-C", base, "grep", "-qwF", n, "f5/base"]).returncode == 1:
            out.append(n)
    return out


def scan(arm: str, tid: str, row: dict) -> dict:
    """What the agents' logs of this run show. `saw` not empty: read the log by hand before the run counts."""
    if arm == "L":
        run = f5.ORQ_STATE / "runs" / str(row["orq_run"])        # the executors, then the advisor and the reviewers
        files = [*sorted(map(str, (run / "worktrees").glob("*.ndjson"))),
                 *sorted(map(str, (run / "transcripts").glob("*.claude-*/**/*.jsonl")))]
    else:
        files = sorted(map(str, (common.WORK / "runs" / row["tag"]).glob("round*/harness.log")))
    if not files:
        raise SystemExit(f"no agent log for {row['tag']}: the leak scan has nothing to read")
    out = ua.scan("B", files, *map(set, fix_lines(tid)))
    return {"tried": out["tried_rounds"], "saw": sorted({*out["saw_rounds"], *out["saw_local_rounds"]}),
            "commands": out["commands"][:3]}


# ------------------------------------------------------------------ --prep
def build_clean(tid: str) -> str:
    """The build directory of the base, with the flags of the gate and with those of the task's own test command."""
    if (CLEAN / f"{tid}.ok").exists():
        return "kept"
    t, tgt = common.tasks()[tid], CLEAN / tid
    shutil.rmtree(tgt, ignore_errors=True)
    tgt.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix="f8-prep-", dir=common.WORK) as d:
        wt = Path(d) / "ws"
        clone_task(tid, wt)
        env = common.env_for(t, tgt) | {"CARGO_BUILD_JOBS": str((os.cpu_count() or 8) // JOBS)}
        cmd = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/run", "--unshare-net",
               "--bind", str(wt), str(wt), "--bind", str(tgt), str(tgt), "--tmpfs", "/tmp", "--die-with-parent",
               *(x for k, v in env.items() for x in ("--setenv", k, v)),
               "bash", "-c", " ; ".join([f"{f5.GATE} && echo GATE-OK", *tests_of(t)])]
        r = subprocess.run(cmd, cwd=wt, capture_output=True, text=True)
        (CLEAN / f"{tid}.log").write_text(r.stdout + r.stderr)
        if "GATE-OK" not in r.stdout:
            return "the gate does not build on the base"
    (CLEAN / f"{tid}.ok").write_text("")
    return "built"


def tests_of(t: dict) -> list[str]:
    """The task's own cargo commands, building the tests without running them. A test file that only the hidden tests
    have is not a target of the base (tokio-4384): the library is built in its place, with the same features."""
    new = re.findall(r"(?m)^--- /dev/null\n\+\+\+ b/(?:.*/)?tests/(\w+)\.rs$", t["test_patch"])
    out = [x.replace("cargo test", "cargo test --no-run") for x in t["eval_script"].splitlines() if "cargo" in x]
    for n in new:
        out = [re.sub(rf"--test[= ]{n}\b", "--lib", x) for x in out]
    return out


def agent_builds(t: dict, wt: Path, tgt: Path) -> bool:
    """Can an agent still build, with its masks and no network, after it changes a file? The judge and the gate have
    no masks, so they cannot tell: a cargo that fails only for the agent looks like a weak model."""
    configure(t, tgt)
    changed = "git ls-files '*.rs' | grep -E '(^|/)src/' | xargs touch"
    cmd = " && ".join([changed, f5.GATE, *(f"bash -o pipefail -c {shlex.quote(x)}" for x in tests_of(t))])
    r = subprocess.run(sandbox.wrap(["bash", "-c", cmd], rw=(wt,), gate=sandbox.Gate(model=f5.PROXY)), cwd=wt,
                       capture_output=True, text=True)
    (CLEAN / f"{t['instance_id']}.agent.log").write_text(r.stdout + r.stderr)
    return r.returncode == 0


def controls(tid: str) -> dict:
    """Base fails, reference fix passes: by the judge, and by the acceptance check as L's orq runs it. And the agent,
    closed in, can build the base."""
    t, rdir = common.tasks()[tid], common.WORK / "runs" / f"cprep-{alias(tid)}"
    shutil.rmtree(rdir, ignore_errors=True)
    start(tid, rdir)
    tgt, wt = rdir / "target", rdir / "wt"
    copy_target(tid, tgt)                                    # runs the leak check
    out = {"task": tid, "preflight": "closed"}
    clone_task(tid, wt)
    out["agent_builds"] = agent_builds(t, wt, tgt)
    for name, patch in (("negative", None), ("positive", t["patch"])):
        clone_task(tid, wt)
        if patch:
            subprocess.run(["git", "-C", str(wt), "apply", "-"], input=patch, text=True, check=True)
        out[name] = judge(t, wt, tgt)["resolved"]
        cmd = f5.acceptance_dir(t, wt, rdir / "acc")
        sandbox.EXTRA["acceptance_rw"] = (now["judge"],)
        a = verify.acceptance(wt, rdir / "acc", cmd, timeout=common.JUDGE_TIMEOUT, network=tid in common.NET_TESTS)
        out[f"{name}_acceptance"] = a.ok
    out["ok"] = (out["agent_builds"] and out["positive"] and out["positive_acceptance"]
                 and not out["negative"] and not out["negative_acceptance"])
    shutil.rmtree(rdir)
    return out


def prep(ids: list[str], out: Path) -> int:
    CLEAN.mkdir(exist_ok=True)
    with ThreadPoolExecutor(JOBS) as ex:
        built = dict(zip(ids, ex.map(build_clean, ids), strict=True))
    bad = [f"{t}: {b}" for t, b in built.items() if b not in ("built", "kept")]
    done = {json.loads(x)["task"] for x in out.read_text().splitlines()} if out.exists() else set()
    todo = [t for t in ids if t not in done and built[t] in ("built", "kept")]
    # processes, not threads: the sandbox settings and `now` are global. An open door in one (SystemExit) stops all
    with ProcessPoolExecutor(JOBS, mp_context=multiprocessing.get_context("fork")) as ex:
        for row in ex.map(controls, todo):
            print(row, flush=True)
            if row["ok"]:
                with out.open("a") as fh:
                    fh.write(json.dumps(row) + "\n")
            else:
                bad.append(f"{row['task']}: controls {row}")
    print(f"{len(ids) - len(bad)} of {len(ids)} tasks ready" + "".join(f"\n  {b}" for b in bad))
    return 1 if bad else 0
