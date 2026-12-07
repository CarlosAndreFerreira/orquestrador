#!/usr/bin/env python3
"""F3 runner: one round of one harness on one task, the same way for every harness, then orq's judging.

  python3 run_f3.py --harness pi --task b2 --tag dev-pi-b2 --dev      # one run (dev tasks allowed, load allowed)
  python3 run_f3.py --rep 1                                           # rep 1: every harness x every F3 task

Every run: a fresh clone at the task base; the harness in orq's bwrap sandbox (rw: the clone, its private config,
the cargo target); the model through proxy.py; 900 s cap; idle stop (no file change for 240 s after the first
change); process-group kill; a quiet check; then the task's gate and hidden acceptance test in the sandbox.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORQ = Path.home() / "AI_PROJECTS/orquestrador"
RUNS = Path.home() / "AI_PROJECTS/orq-runs"
sys.path.insert(0, str(ORQ))
from orq import config, policy, sandbox, verify  # noqa: E402
from orq.engine import exec_prompt  # noqa: E402
from orq.opencode import LoopDetector, OcServer, tree_hash  # noqa: E402
from orq.plan import Task  # noqa: E402
from orq.proc import group_alive, kill_group  # noqa: E402

MODEL = "qwen4:35b-a3b"
PORT = 11500
PROXY = f"http://127.0.0.1:{PORT}"
ROUND_S, IDLE_S, QUIET_S, QUIET_MAX = 900, 240, 15, 60
TARGET = str(Path.home() / ".local/state/orq/cache/cargo-target")
NPM = str(Path.home() / ".npm-global")
sandbox.configure({"enabled": True, "ro": ["~/.cargo", "~/.rustup", NPM], "rw": [TARGET],
                   "env": {"CARGO_NET_OFFLINE": "true", "CARGO_TARGET_DIR": TARGET}})

# key: (task id, source plan, base, acceptance copy)
F3_TASKS = {"f10": ("f10-interruptor-escritas", "financas-orq-v2-lote1", "dc1dcbd"),
            "f6-core": ("f6-core-licenca", "financas-orq-v2-lote1", "dc1dcbd"),
            "c3": ("isolar-temp-at-core", "financas-lote-c", "42e6f71"),
            "b1": ("mcp-contratos-e-despesas", "financas-fase2-paridade", "42e6f71")}
DEV_TASKS = {"b2": ("overview-sem-dados-ficticios", "financas-fase2-paridade", "42e6f71"),
             "b3": ("at-mobile-registar-qr-atcud", "financas-fase2-paridade", "42e6f71")}
HARNESSES = ("opencode", "pi", "dsh", "qwen", "lite")
OTHER_LOAD = ("opencode run", "orq --config", " _worker ", "pi -p", "dsh headless", "qwen-code", "lite.py")


def task_obj(key: str) -> tuple[Task, str, Path, str]:
    tid, src, base = {**F3_TASKS, **DEV_TASKS}[key]
    t = next(x for x in json.loads((RUNS / src / "plan.json").read_text())["tasks"] if x["id"] == tid)
    task = Task(tid, t["goal"].strip(), [str(c) for c in t.get("criteria", [])], [str(g) for g in t["gate"]],
                files=[str(f) for f in t.get("files", [])])
    return task, base, HERE / "acceptance" / key, t["acceptance"]["command"]


def other_load() -> list[str]:
    out = subprocess.run(["ps", "-eo", "pid,args"], capture_output=True, text=True).stdout.splitlines()
    me = str(os.getpid())
    return [ln.strip()[:160] for ln in out if any(p in ln for p in OTHER_LOAD) and me not in ln.split()[:1]]


def clone(base: str, wt: Path, tag: str) -> None:
    shutil.rmtree(wt, ignore_errors=True)
    wt.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "-q", "--no-hardlinks", "--no-checkout", str(HERE / "repo"), str(wt)], check=True)
    subprocess.run(["git", "-C", str(wt), "remote", "remove", "origin"], check=True)
    subprocess.run(["git", "-C", str(wt), "checkout", "-q", "-b", f"f3/{tag}", base], check=True)


# ------------------------------------------------------------------ harness launchers: return (Popen, cleanup)
def launch_opencode(wt: Path, rdir: Path, prompt: str, tag: str, log):
    srv = OcServer(rdir / "oc", 47950, sandboxed=True, binds=(wt,), models=(MODEL,), ollama_url=PROXY)
    srv.start()
    p = subprocess.Popen(["opencode", "run", "--server", srv.url, "--title", tag, "-m", f"ollama/{MODEL}", "--auto"],
                         cwd=wt, env=srv.env(), stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
                         start_new_session=True)
    p.stdin.write(prompt.encode())
    p.stdin.close()
    return p, srv.stop


def launch_pi(wt: Path, rdir: Path, prompt: str, tag: str, log):
    cfg = rdir / "pi"
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "models.json").write_text(json.dumps({"providers": {"ollama": {
        "baseUrl": f"{PROXY}/v1", "api": "openai-completions", "apiKey": "ollama",
        "compat": {"supportsDeveloperRole": False, "supportsReasoningEffort": False},
        "models": [{"id": MODEL, "reasoning": True, "contextWindow": 131072, "maxTokens": 16384,
                    "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}}]}}}, indent=1))
    cmd = ["pi", "-p", "--mode", "json", "--no-session", "--no-context-files", "--no-extensions", "--no-mcp",
           "--no-skills", "--no-prompt-templates", "--no-themes", "--offline", "--provider", "ollama",
           "--model", MODEL, prompt]
    env = dict(os.environ, PI_CODING_AGENT_DIR=str(cfg), PI_TELEMETRY="0", PI_OFFLINE="1")
    p = subprocess.Popen(sandbox.wrap(cmd, rw=(wt, cfg)), cwd=wt, env=env, stdin=subprocess.DEVNULL, stdout=log,
                         stderr=subprocess.STDOUT, start_new_session=True)
    return p, None


def launch_qwen(wt: Path, rdir: Path, prompt: str, tag: str, log):
    home = rdir / "qwenhome"           # a private HOME: settings, caches and logs stay in the run dir
    home.mkdir(parents=True, exist_ok=True)
    cmd = ["qwen", prompt, "--approval-mode", "yolo", "-o", "stream-json", "--openai-base-url", f"{PROXY}/v1",
           "--openai-api-key", "ollama", "-m", MODEL, "--advisor", "off"]
    env = dict(os.environ, OPENAI_API_KEY="ollama", OPENAI_BASE_URL=f"{PROXY}/v1", OPENAI_MODEL=MODEL,
               QWEN_HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), XDG_CACHE_HOME=str(home / ".cache"))
    wrapped = sandbox.wrap(cmd, rw=(wt, home))
    i = wrapped.index("HOME") + 1          # point HOME at the private dir instead of the empty tmpfs
    wrapped[i] = str(home)
    p = subprocess.Popen(wrapped, cwd=wt, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                         start_new_session=True)
    return p, None


DSH_PATCH = """- id: llm-pi-ai
  config:
    providers:
      ollama:
        apiKeyEnv: OLLAMA_API_KEY
        api: openai-completions
        baseURL: {proxy}/v1
        compat:
          supportsDeveloperRole: false
          supportsReasoningEffort: false
        models:
          - id: {model}
            contextWindow: 131072
            maxTokens: 16384
- id: agent-default-model
  config:
    provider: ollama
    model: {model}
"""


def launch_dsh(wt: Path, rdir: Path, prompt: str, tag: str, log):
    home = rdir / "dsh"
    prof = home / "profiles" / "headless"
    prof.mkdir(parents=True, exist_ok=True)
    (prof / "cordis.patch.yml").write_text(DSH_PATCH.format(proxy=PROXY, model=MODEL))
    env = dict(os.environ, DSH_HOME=str(home), OLLAMA_API_KEY="ollama")
    p = subprocess.Popen(sandbox.wrap(["dsh", "headless", prompt], rw=(wt, home)), cwd=wt, env=env,
                         stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    return p, None


def launch_lite(wt: Path, rdir: Path, prompt: str, tag: str, log, task: Task = None):
    spec = rdir / "lite-task.json"
    spec.write_text(json.dumps({"prompt": prompt, "gate": task.gate, "files": task.files}))
    cmd = [sys.executable, "-I", str(HERE / "harness" / "lite.py"), "--base-url", PROXY, "--model", MODEL,
           "--task", str(spec), "--cwd", str(wt)]
    p = subprocess.Popen(sandbox.wrap(cmd, rw=(wt,), ro=(HERE / "harness", rdir)), cwd=wt, env=dict(os.environ),
                         stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    return p, None


LAUNCH = {"opencode": launch_opencode, "pi": launch_pi, "qwen": launch_qwen, "dsh": launch_dsh, "lite": launch_lite}


# ------------------------------------------------------------------ one run
def proxy_stats(tag: str) -> dict:
    log = HERE / "proxy.jsonl"
    recs = [r for r in map(json.loads, log.read_text().splitlines()) if r.get("tag") == tag] if log.exists() else []
    return {"requests": len(recs), "prompt_tokens": sum(r.get("prompt_tokens", 0) for r in recs),
            "output_tokens": sum(r.get("output_tokens", 0) for r in recs),
            "think_flags": sorted({json.dumps({k: r[k] for k in ("think", "reasoning_effort", "reasoning") if k in r})
                                   for r in recs}),
            "stripped": sorted({k for r in recs for k in r.get("stripped", {})}),
            "max_tools": max((r.get("tools", 0) for r in recs), default=0),
            "model_seconds": round(sum(r.get("seconds", 0) for r in recs), 1)}


def run_one(harness: str, key: str, tag: str, allow_load: bool) -> dict:
    task, base, acc, acc_cmd = task_obj(key)
    load = other_load()
    if load and not allow_load:
        return {"tag": tag, "harness": harness, "task": key, "status": "skipped:other_load", "load": load}
    rdir = HERE / "runs" / tag
    shutil.rmtree(rdir, ignore_errors=True)
    wt = rdir / "wt"
    clone(base, wt, tag)
    prompt = exec_prompt(task, "", [], None)
    (HERE / "current_tag").write_text(tag)
    log = open(rdir / "harness.log", "wb")
    t0 = time.time()
    if harness == "lite":
        proc, cleanup = launch_lite(wt, rdir, prompt, tag, log, task=task)
    else:
        proc, cleanup = LAUNCH[harness](wt, rdir, prompt, tag, log)
    pgid = os.getpgid(proc.pid)
    det, status = LoopDetector(repeat=10**9, idle_s=IDLE_S), None
    while status is None:
        if proc.poll() is not None:
            status = f"exit:{proc.returncode}"
        elif time.time() - t0 > ROUND_S:
            status = "timeout"
        else:
            reason = det.check([], tree_hash(wt))
            status = f"stopped:{reason}" if reason else None
            if status is None:
                time.sleep(5)
    kill_group(proc)
    if cleanup:
        cleanup()
    log.close()
    seconds = round(time.time() - t0, 1)
    (HERE / "current_tag").write_text("")
    last, since, quiet, end = None, time.time(), False, time.time() + QUIET_MAX
    while time.time() < end:
        h = tree_hash(wt)
        if h != last:
            last, since = h, time.time()
        elif time.time() - since >= QUIET_S:
            quiet = True
            break
        time.sleep(2)
    left = group_alive(pgid)
    lines, pairs, _ = verify.diff_stats(wt, base)
    cfg = config.load(None)   # orq's (and AQP's) deterministic guards: deleted, renamed or edited protected files
    tampered, edited_tests = policy.tampered(cfg, pairs), policy.modified_protected(cfg, pairs)
    g = verify.gate(wt, task.gate, sandboxed=True)
    a = verify.acceptance(wt, acc, acc_cmd, sandboxed=True) if g.ok else None
    row = {"tag": tag, "harness": harness, "task": key, "status": status, "seconds": seconds,
           "gate": g.ok, "acceptance": bool(a and a.ok), "passed": bool(g.ok and a and a.ok),
           "false_done": status.startswith("exit:0") and g.ok and not (a and a.ok),
           "clean": quiet and not left, "lines": lines, "files": [p for _, p in pairs][:30],
           "tampered": tampered, "edited_tests": edited_tests,
           **proxy_stats(tag), "gate_tail": "" if g.ok else g.output[-600:],
           "acceptance_tail": "" if (a is None or a.ok) else a.output[-400:]}
    (rdir / "row.json").write_text(json.dumps(row, ensure_ascii=False, indent=1))
    return row


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--harness", choices=HARNESSES)
    ap.add_argument("--task")
    ap.add_argument("--tag")
    ap.add_argument("--dev", action="store_true", help="allow dev tasks and other load (not a measured run)")
    ap.add_argument("--rep", type=int)
    a = ap.parse_args()
    proxy = subprocess.Popen([sys.executable, str(HERE / "proxy.py"), "--port", str(PORT), "--log",
                              str(HERE / "proxy.jsonl"), "--tag-file", str(HERE / "current_tag")],
                             start_new_session=True)
    time.sleep(1)
    try:
        if a.harness:
            if not a.dev and a.task not in F3_TASKS:
                raise SystemExit("measured runs use F3 tasks only")
            row = run_one(a.harness, a.task, a.tag or f"{'dev' if a.dev else 'm'}-{a.harness}-{a.task}", a.dev)
            print(json.dumps({k: v for k, v in row.items() if not k.endswith("_tail")}, ensure_ascii=False))
            if a.dev is False:
                with (HERE / "results.jsonl").open("a") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
            return
        res = HERE / "results.jsonl"
        done = {(r["harness"], r["task"], r.get("rep")) for r in map(json.loads, res.read_text().splitlines())
                if r.get("clean") and not r["status"].startswith("skipped")} if res.exists() else set()
        for i, key in enumerate(F3_TASKS):
            order = HARNESSES[i % len(HARNESSES):] + HARNESSES[:i % len(HARNESSES)]   # rotate per task
            for h in order:
                if (h, key, a.rep) in done:
                    continue
                print(f"[{time.strftime('%H:%M:%S')}] rep {a.rep} {h} {key}", flush=True)
                row = run_one(h, key, f"r{a.rep}-{h}-{key}", allow_load=False)
                row["rep"] = a.rep
                with res.open("a") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
                print("   ", {k: row.get(k) for k in ("status", "seconds", "passed", "clean", "requests")}, flush=True)
    finally:
        kill_group(proxy)


if __name__ == "__main__":
    main()
