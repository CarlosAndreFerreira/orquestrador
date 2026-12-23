#!/usr/bin/env python3
"""F8-escada runner: does orq's ladder solve more than a plain loop when the feedback gives no hints?

Two arms on the 38 F5 tasks (CRITERIA.pt.md, section 2), with the F5 infrastructure (bases, warm build dirs,
judge, proxy, supervision, sandbox) imported unchanged from ../2026-12-e2e/code:

  L  orq, default ladder, hidden tests as acceptance, acceptance_feedback = "none"
  P  Pi + qwen4 in a loop, up to 6 rounds (the ladder's local rounds: 2 + 1 + 2 + 1), after a failed round
     orq's own failure_summary(..., "none"): the same words L's executor gets

The agents are closed in (amendment 3; closed.py says how and checks it before every run): no network but the model,
no later commit, no later release of the project, no compiled hidden test. After every run the agents' logs are
scanned for lines of the maintainers' fix.

The models run with a context of 131072 tokens, checked before every start (amendment 5).

The orq under test is LADDER_ORQ (its own worktree, fixed at freeze time), not the F5 checkout, which stays
pinned for F6. L keeps its state in its own folder, so its cloud calls neither use F6's daily budget nor
enter `orq stats` of normal runs.

  python3 run_ladder.py --prep --pilot      # clean build dirs, leak checks and controls (or --prep --all)
  python3 run_ladder.py --pilot --dry-run   # what would run, in what order; runs nothing
  python3 run_ladder.py --pilot             # the pilot tasks (section 4), not in the results
  python3 run_ladder.py --all               # every task x both arms; resumable
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
DATA = BENCH / "data"
F5_CODE = BENCH.parent / "2026-12-e2e" / "code"
LADDER_ORQ = Path(os.environ.get("LADDER_ORQ", Path.home() / "AI_PROJECTS/orquestrador-ladder2"))
SEED = "f8-escada-2026-12-10"
ARMS = ("L", "P")
PILOT_N = 4

# The ladder orq must be the only orq loaded. common.py puts the F5 checkout first on sys.path and imports
# orq.sandbox; with two copies loaded, common.configure_sandbox would configure one copy while run_f5's launchers
# wrap with the other, unconfigured one, and arm P alone would lose its build dir and toolchains. So import orq
# from LADDER_ORQ first: common's `from orq import sandbox` then binds to the cached ladder module.
sys.path.insert(0, str(LADDER_ORQ))
import orq.sandbox  # noqa: E402,F401

sys.path.insert(1, str(F5_CODE))
import common  # noqa: E402

while str(common.ORQ) in sys.path:
    sys.path.remove(str(common.ORQ))
import run_f5 as f5  # noqa: E402

from orq.engine import failure_summary  # noqa: E402

f5.ORQ = LADDER_ORQ                                      # arm_orq runs LADDER_ORQ/bin/orq
f5.ORQ_STATE = common.WORK / "ladder-state"
f5.B_ROUNDS = 6
import closed  # noqa: E402  (after the orq under test and run_f5 are the ones loaded)

closed.install(f5)

# Amendment 5. Pi and orq count on a context of 131072 tokens, as in F5, but the server's default is 32768 since
# 2026-12-16, and its /v1 route takes no context. So each model runs under a tag that only adds `num_ctx 131072`. The
# tags start with the model's own name: orq finds the family (who may review what) by that.
CTX = 131072
OLLAMA = "http://127.0.0.1:11434"
MODELS = {"primary": ("qwen4:35b-a3b", "2590105c1e3f"), "backup": ("kat-coder:35b", "118935da3fda"),
          "backup2": ("gemma4:26b-a4b", "001e5dafc3c7")}                 # the ladder's models and their digests
TAGS = {rung: f"{model}-f8ctx128k" for rung, (model, _) in MODELS.items()}
SERVER_CONF = Path("/etc/ollama-local.conf")
SERVER = {"OLLAMA_CONTEXT_LENGTH": "32768", "OLLAMA_KV_CACHE_TYPE": "f16", "OLLAMA_NUM_PARALLEL": "1",
          "OLLAMA_MAX_LOADED_MODELS": "1", "OLLAMA_KEEP_ALIVE": "10m", "OLLAMA_FLASH_ATTENTION": "1"}
SERVER_VERSION = "0.40.25"
f5.MODEL = TAGS["primary"]                               # P's model; L's are in its orq.toml
BLIND = failure_summary("acceptance", "", "none")
f5.hidden_feedback = lambda res: BLIND                   # P gets exactly what L's executor gets

_write_text = Path.write_text


def _blind_toml(self: Path, data: str, *a, **kw):
    """arm_orq writes its orq.toml with acceptance_feedback = "summary" and an open sandbox; L runs with "none" and
    closed."""
    if self.name == "orq.toml" and 'acceptance_feedback = "summary"' in data:
        data = data.replace('acceptance_feedback = "summary"', 'acceptance_feedback = "none"')
        if "[executor]" in data:
            raise SystemExit("run_f5 now writes an [executor] section; this module would write a second one")
        data += "[executor]\n" + "".join(f'{rung} = "{tag}"\n' for rung, tag in TAGS.items())
        data = closed.toml(data)
    return _write_text(self, data, *a, **kw)


Path.write_text = _blind_toml


def orq_head() -> str:
    return subprocess.run(["git", "-C", str(LADDER_ORQ), "rev-parse", "HEAD"], capture_output=True,
                          text=True).stdout.strip()[:12]


def task_ids() -> list[str]:
    return sorted(f5.included())


def pilot_ids() -> list[str]:
    """Drawn by seed, not chosen by how hard F5 found them (that would build in regression to the mean)."""
    return sorted(random.Random(SEED).sample(task_ids(), PILOT_N))


def check_single_orq() -> None:
    import orq
    if common.sandbox is not f5.sandbox or Path(orq.__file__).resolve().parent.parent != LADDER_ORQ.resolve():
        raise SystemExit(f"two copies of orq are loaded ({common.sandbox.__file__}, {f5.sandbox.__file__})")


def run_one(arm: str, tid: str, prefix: str) -> dict:
    """The folder name is a hash: the agent sees its path, and `tokio-7139` in it is the number of the fix."""
    tag = f"{prefix}-{arm}-{closed.alias(tid)}"
    closed.start(tid, common.WORK / "runs" / tag)
    row = f5.run_one("A1" if arm == "L" else "B", tid, tag) | {"arm": arm}
    return row | {"leak": closed.scan(arm, tid, row)}


def api(path: str, body: dict | None = None, timeout: float = 600) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(OLLAMA + path, data, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def params(model: str) -> tuple[dict[str, str], int]:
    """(a model's parameters, the longest context it was trained for)"""
    d = api("/api/show", {"model": model})
    trained = [v for k, v in d["model_info"].items() if k.endswith(".context_length")]
    return dict(ln.split(None, 1) for ln in d.get("parameters", "").splitlines() if ln.strip()), max(trained)


def check_server() -> None:
    """The server's settings are the ones amendment 5 states, and the running server has read them."""
    conf = dict(ln.split("=", 1) for ln in SERVER_CONF.read_text().splitlines() if ln.startswith("OLLAMA_"))
    bad = {k: conf.get(k) for k, v in SERVER.items() if conf.get(k) != v}
    if bad:
        raise SystemExit(f"{SERVER_CONF} is not what amendment 5 states: {bad}")
    since = subprocess.run(["systemctl", "show", "ollama", "-p", "ActiveEnterTimestamp", "--value", "--timestamp=unix"],
                           capture_output=True, text=True, check=True).stdout.strip().lstrip("@")
    if int(since) < SERVER_CONF.stat().st_mtime:
        raise SystemExit(f"{SERVER_CONF} changed after the model server started")
    if (v := api("/api/version")["version"]) != SERVER_VERSION:
        raise SystemExit(f"the model server is {v}, not {SERVER_VERSION}")


def check_models() -> None:
    """Every model of the ladder is the frozen one and loads with the whole context. The primary goes last and stays
    loaded."""
    have = {m["name"]: m["digest"] for m in api("/api/tags")["models"]}
    for rung in reversed(MODELS):
        (model, digest), tag = MODELS[rung], TAGS[rung]
        if not have.get(model, "").startswith(digest):
            raise SystemExit(f"{model} is not the frozen one ({have.get(model, 'not installed')[:12]}, not {digest})")
        api("/api/create", {"model": tag, "from": model, "parameters": {"num_ctx": CTX}, "stream": False})
        (base, trained), (ours, _) = params(model), params(tag)
        if trained < CTX or ours != base | {"num_ctx": str(CTX)}:
            raise SystemExit(f"{tag} is not {model} with a context of {CTX}: {ours}")
        api("/v1/chat/completions", {"model": tag, "max_tokens": 1, "messages": [{"role": "user", "content": "hi"}]})
        m = next(m for m in api("/api/ps")["models"] if m["name"] == tag)
        if m["context_length"] != CTX:
            raise SystemExit(f"{tag} loaded with a context of {m['context_length']}, not {CTX}")
        print(f"{tag}: context {m['context_length']}, {m['size'] / 2**30:.1f} GiB", flush=True)


def other_models() -> list[str]:
    return [m["name"] for m in api("/api/ps")["models"] if m["name"] not in TAGS.values()]


def model_log(since: float, until: float) -> dict[str, int]:
    """What the model server logged between two times. `ours`: requests of an agent. `others`: requests of another
    program, seen by their path (agents use only /v1/chat/completions) or by a context that is not the study's. `cuts`:
    answers cut because the conversation filled the context. orq itself ends a run by unloading the models it loaded: a
    POST /api/generate without a prompt, answered in milliseconds. That is not another program (amendment 4)."""
    r = subprocess.run(["journalctl", "-u", "ollama", "--since", f"@{int(since)}", "--until", f"@{int(until) + 1}",
                        "--no-pager", "-o", "cat"], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"cannot read the log of the model server: {r.stderr[-200:]}")
    rows = re.findall(r'\[GIN\].*?\|\s*\d+\s*\|\s*(\S+)\s*\|.*POST\s+"([^"]+)"', r.stdout)
    paths = [p for took, p in rows if not (p == "/api/generate" and took.endswith(("ms", "µs")))]
    ours = paths.count("/v1/chat/completions")
    contexts = re.findall(r"new prompt, n_ctx_slot = (\d+)", r.stdout)
    others = sum(p.startswith(("/api/chat", "/api/generate", "/api/embed", "/v1/")) for p in paths) - ours
    return {"ours": ours, "others": others + sum(int(c) != CTX for c in contexts),
            "cuts": r.stdout.count("truncated = 1")}


def wait_for_model() -> None:
    """A run starts only when no other program uses the model. A request still open is not in the log: look for its
    connection too, and for a model that is not the study's: another program may use the agents' own path."""
    while True:
        r = subprocess.run(["ss", "-Htn", "state", "established", "dport = :11434"], capture_output=True, text=True,
                           check=True)
        if not r.stdout.strip() and not other_models() and not model_log(time.time() - 120, time.time())["others"]:
            return
        print(f"[{time.strftime('%H:%M:%S')}] another program uses the model server; waiting", flush=True)
        time.sleep(60)


def run_alone(arm: str, tid: str, prefix: str, res: Path) -> dict:
    """A run that shared the model server is kept in its own file and runs again: with less than 1 token/s an agent is
    stopped for having made no edit, and that is not the model's failure."""
    for n in range(1, 4):
        wait_for_model()
        t0 = time.time()
        row = run_one(arm, tid, prefix if n == 1 else f"{prefix}{n}") | {"orq": orq_head()}
        seen = model_log(t0, time.time())
        others = seen["others"] + len(other_models())
        if not seen["ours"]:
            raise SystemExit("the log of the model server shows no request of this run: sharing cannot be checked")
        row |= {"cuts": seen["cuts"], "context": CTX}
        if not others:
            return row
        print(f"    shared the model with {others} requests of another program; runs again", flush=True)
        f5.append_row(res.with_name(f"{res.stem}.shared.jsonl"), row | {"others": others})
    raise SystemExit(f"{arm} {tid}: shared the model server 3 times; stop the other program")


def run_all(ids: list[str], res: Path, prefix: str, dry: bool) -> None:
    done = {(r["arm"], r["task"]) for r in f5.load_rows(res)}
    for tid in ids:
        order = list(ARMS)
        random.Random(f"{SEED}-{tid}").shuffle(order)
        for arm in order:
            if (arm, tid) in done:
                continue
            if dry:
                print(f"would run {arm} {tid}")
                continue
            print(f"[{time.strftime('%H:%M:%S')}] {arm} {tid}", flush=True)
            row = run_alone(arm, tid, prefix, res)
            f5.append_row(res, row)
            shown = ("resolved", "seconds", "rounds", "orq_status", "leak", "cuts")
            print("   ", {k: row.get(k) for k in shown}, flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--pilot", action="store_true")
    g.add_argument("--all", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--prep", action="store_true", help="prepare and check the tasks; no model runs")
    a = ap.parse_args()
    if not (LADDER_ORQ / "bin/orq").exists():
        raise SystemExit(f"no orq at {LADDER_ORQ} (set LADDER_ORQ or make the worktree)")
    check_single_orq()
    ids, res, prefix = ((pilot_ids(), DATA / "pilot.jsonl", "cpilot") if a.pilot
                        else (task_ids(), DATA / "results.jsonl", "ctx"))
    print(f"orq {orq_head()} at {LADDER_ORQ}; {len(ids)} tasks; feedback: {BLIND!r}")
    if a.dry_run:
        run_all(ids, res, prefix, dry=True)
        return
    if a.prep:
        raise SystemExit(closed.prep(ids, DATA / "controls-closed.jsonl"))
    check_server()
    wait_for_model()
    check_models()
    proxy = subprocess.Popen([sys.executable, str(F5_CODE / "proxy.py"), "--port", str(f5.PORT), "--log",
                              str(f5.PROXY_LOG), "--tag-file", str(f5.TAG_FILE)], start_new_session=True)
    time.sleep(1)
    try:
        run_all(ids, res, prefix, dry=False)
    finally:
        f5.kill_group(proxy)


if __name__ == "__main__":
    main()
