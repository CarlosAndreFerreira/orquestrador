#!/usr/bin/env python3
"""Overnight F3 -> F4 controller:
Stage 1: Run F3 Rep 1 + conditional Rep 2 + optional kat-coder confirmation, write f3-2026-12-05/RESUMO.md.
Stage 2: Run F4 (Block 3A: All Models; Block 3B: Effort & Harness x Effort; Block 3C: Context 32K/64K/128K),
         writing f4-2026-12-06/RESUMO.md incrementally after each block.
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import http.client
import json
import math
import os
import shutil
import sqlite3
import statistics
import subprocess
import sys
import time
from pathlib import Path

# Strip proxy vars immediately so localhost (127.0.0.1) is never routed through any HTTP proxy.
for _k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
    os.environ.pop(_k, None)
os.environ["NO_PROXY"] = "127.0.0.1,localhost"
os.environ["no_proxy"] = "127.0.0.1,localhost"

F4_DIR = Path(__file__).resolve().parent
F3_DIR = F4_DIR.parent / "f3-2026-12-05"
ORQ_DIR = Path.home() / "AI_PROJECTS/orquestrador"
RUNS_DIR = Path.home() / "AI_PROJECTS/orq-runs"
CARGO_TARGET = str(Path.home() / ".local/state/orq/cache/cargo-target")
NPM_GLOBAL = str(Path.home() / ".npm-global")

sys.path.insert(0, str(ORQ_DIR))
sys.path.insert(0, str(F4_DIR))
from orq import config, policy, sandbox, verify  # noqa: E402
from orq.engine import exec_prompt  # noqa: E402
from orq.opencode import LoopDetector, OcServer, run_round, tree_hash  # noqa: E402
from orq.plan import Task  # noqa: E402
from orq.proc import group_alive, kill_group  # noqa: E402
import f4_proxy  # noqa: E402

FROZEN_F3_SHA256 = {
    "harness/lite.py": "88b5912274c7c93d7562d72f37760d60da70052116cbb279034cb94bcee73441",
    "run_f3.py": "e9f329e40ed615f727d0772120c96bcad07c289b55b1b8b24d71821539a9c121",
    "proxy.py": "657fc4d80c3a60cfa2e26d8a7f564ad666629ece569173a28890f78f19066e80",
    "controls.py": "de494e9c0f1c2e47e3c1556d067d1432d499ee73871161eefdea76c422ba77fd",
    "acceptance.sha256": "4a6a21a214afa32a5707e39701ab5ce93ecb0eb7d317a797d78a5b4d31066d1e",
}

F3_TASKS = {
    "f10": ("f10-interruptor-escritas", "financas-orq-v2-lote1", "dc1dcbd"),
    "f6-core": ("f6-core-licenca", "financas-orq-v2-lote1", "dc1dcbd"),
    "c3": ("isolar-temp-at-core", "financas-lote-c", "42e6f71"),
    "b1": ("mcp-contratos-e-despesas", "financas-fase2-paridade", "42e6f71"),
}
HELDOUT_TASKS = {
    "b2": ("overview-sem-dados-ficticios", RUNS_DIR / "financas-fase2-paridade" / "plan.json", "42e6f71", F3_DIR / "acceptance" / "b2"),
    "b3": ("at-mobile-registar-qr-atcud", RUNS_DIR / "financas-fase2-paridade" / "plan.json", "42e6f71", F3_DIR / "acceptance" / "b3"),
    "f6-app": ("f6-app-entitlements", RUNS_DIR / "financas-orq-v2-lote1" / "plan-f6-app.json", "f79e795", F4_DIR / "acceptance" / "f6-app"),
}
TASK_ORDER = ("f10", "f6-core", "c3", "b1")
HELDOUT_ORDER = ("b2", "b3", "f6-app")
F3_HARNESSES = ("opencode", "pi", "dsh", "qwen", "lite")
OTHER_LOAD = ("opencode run", "orq --config", " _worker ", "pi -p", "dsh headless", "qwen-code", "lite.py", "run_f3.py", "lite_f4.py")

ROUND_S, IDLE_S, QUIET_S, QUIET_MAX = 900, 240, 15, 60
F4_PROXY_PORT = 11520
F4_PROXY_URL = f"http://127.0.0.1:{F4_PROXY_PORT}"

sandbox.configure({
    "enabled": True,
    "ro": ["~/.cargo", "~/.rustup", NPM_GLOBAL],
    "rw": [CARGO_TARGET],
    "env": {"CARGO_NET_OFFLINE": "true", "CARGO_TARGET_DIR": CARGO_TARGET},
})


def log_msg(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with (F4_DIR / "overnight.log").open("a") as f:
        f.write(line + "\n")


def verify_frozen_f3() -> None:
    for rel, expected in FROZEN_F3_SHA256.items():
        p = F3_DIR / rel
        if not p.is_file():
            raise RuntimeError(f"Missing frozen F3 file: {p}")
        actual = hashlib.sha256(p.read_bytes()).hexdigest()
        if actual != expected:
            raise RuntimeError(f"Frozen F3 SHA256 mismatch for {rel}: got {actual}, expected {expected}")


def load_task(key: str) -> tuple[Task, str, Path, str]:
    if key in F3_TASKS:
        tid, src, base = F3_TASKS[key]
        plan_path = RUNS_DIR / src / "plan.json"
        acc_dir = F3_DIR / "acceptance" / key
    elif key in HELDOUT_TASKS:
        tid, plan_path, base, acc_dir = HELDOUT_TASKS[key]
    else:
        raise KeyError(f"Unknown task key: {key!r}")
    plan_data = json.loads(plan_path.read_text())
    t = next(x for x in plan_data["tasks"] if x["id"] == tid)
    task = Task(
        tid,
        t["goal"].strip(),
        [str(c) for c in t.get("criteria", [])],
        [str(g) for g in t["gate"]],
        files=[str(f) for f in t.get("files", [])],
    )
    if not acc_dir.is_dir():
        raise RuntimeError(f"Missing acceptance dir: {acc_dir}")
    return task, base, acc_dir, t["acceptance"]["command"]


def check_no_other_load() -> list[str]:
    out = subprocess.run(["ps", "-eo", "pid,args"], capture_output=True, text=True, check=True).stdout.splitlines()
    me = str(os.getpid())
    return [ln.strip()[:160] for ln in out if any(p in ln for p in OTHER_LOAD) and ln.strip().split()[:1] != [me]]


def ollama_req(method: str, path: str, body: dict | None = None, timeout: float = 120) -> tuple[int, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", 11434, timeout=timeout)
    raw = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"} if raw is not None else {}
    try:
        conn.request(method, path, body=raw, headers=headers)
        resp = conn.getresponse()
        data = resp.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(data) if data.strip() else {}
        except ValueError:
            parsed = {"raw": data}
        return resp.status, parsed
    finally:
        conn.close()


def ps_models() -> list[dict]:
    st, data = ollama_req("GET", "/api/ps", timeout=30)
    if st != 200:
        raise RuntimeError(f"Ollama /api/ps HTTP {st}: {data}")
    return data.get("models") or []


def unload_all(keep: str | None = None) -> list[str]:
    unloaded = []
    for m in ps_models():
        name = m.get("name") or m.get("model") or ""
        if name and name != keep:
            st, resp = ollama_req("POST", "/api/generate", {"model": name, "keep_alive": 0}, timeout=60)
            if st != 200:
                log_msg(f"WARN: unload {name} returned {st} {resp}")
            else:
                unloaded.append(name)
    if unloaded:
        deadline = time.time() + 20
        while time.time() < deadline:
            remaining = [m.get("name") or m.get("model") for m in ps_models()]
            if all(r == keep for r in remaining):
                break
            time.sleep(1)
    return unloaded


def mem_available_gib() -> float:
    for ln in Path("/proc/meminfo").read_text().splitlines():
        if ln.startswith("MemAvailable:"):
            kb = int(ln.split()[1])
            return round(kb / (1024 * 1024), 2)
    return 0.0


def clone_repo(base: str, wt: Path, branch: str) -> None:
    shutil.rmtree(wt, ignore_errors=True)
    wt.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "-q", "--no-hardlinks", "--no-checkout", str(F3_DIR / "repo"), str(wt)], check=True)
    subprocess.run(["git", "-C", str(wt), "remote", "remove", "origin"], check=True)
    subprocess.run(["git", "-C", str(wt), "checkout", "-q", "-b", branch, base], check=True)


# ------------------------------------------------------------------ Stage 1: F3
def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for ln in path.read_text().splitlines():
        ln = ln.strip()
        if ln:
            try:
                rows.append(json.loads(ln))
            except ValueError:
                pass
    return rows


def row_secs(r: dict) -> float | None:
    v = r.get("seconds") if r.get("seconds") is not None else r.get("wall_s")
    return float(v) if v is not None else None


def summarize_f3_harness(rows: list[dict]) -> dict:
    passes = sum(1 for r in rows if r.get("passed"))
    secs = [s for s in (row_secs(r) for r in rows) if s is not None]
    msecs = [float(r.get("model_seconds") or 0) for r in rows]
    return {
        "n": len(rows),
        "passes": passes,
        "median_s": round(statistics.median(secs), 1) if secs else 9999.0,
        "median_model_s": round(statistics.median(msecs), 1) if msecs else 9999.0,
        "false_done": sum(1 for r in rows if r.get("false_done")),
        "idle": sum(1 for r in rows if str(r.get("status", "")).startswith("stopped:idle")),
        "timeouts": sum(1 for r in rows if r.get("status") == "timeout"),
        "tampered": sum(1 for r in rows if r.get("tampered") or r.get("edited_tests")),
        "zero_edits": sum(1 for r in rows if (r.get("lines") or 0) == 0),
        "prompt_tokens": sum(int(r.get("prompt_tokens") or 0) for r in rows),
        "output_tokens": sum(int(r.get("output_tokens") or 0) for r in rows),
    }


def is_f3_candidate(cand: dict, h0: dict) -> tuple[bool, str]:
    if cand["tampered"] > 0:
        return False, "tampered"
    if cand["passes"] >= h0["passes"] + 2:
        return True, f"+{cand['passes'] - h0['passes']} passes"
    if (
        cand["passes"] >= h0["passes"]
        and cand["median_s"] <= 0.6 * h0["median_s"]
        and cand["false_done"] <= h0["false_done"]
        and cand["idle"] <= h0["idle"]
    ):
        return True, f"speed <=0.6x ({cand['median_s']}s vs {h0['median_s']}s)"
    return False, "rule 1 not met"


def run_f3_stage() -> dict:
    log_msg("=== STAGE 1: F3 ===")
    res_path = F3_DIR / "results.jsonl"
    unloaded = unload_all(keep="qwen4:35b-a3b")
    log_msg(f"F3 preflight unloaded: {unloaded}")

    for attempt in (1, 2):
        log_msg(f"Running F3 rep 1 (attempt {attempt})...")
        r = subprocess.run([sys.executable, str(F3_DIR / "run_f3.py"), "--rep", "1"], cwd=F3_DIR)
        if r.returncode != 0:
            raise RuntimeError(f"run_f3.py --rep 1 exited with {r.returncode}")
        all_rows = read_jsonl(res_path)
        rep1_clean = [x for x in all_rows if x.get("rep") == 1 and x.get("clean") and not str(x.get("status", "")).startswith("skipped")]
        if len(rep1_clean) >= 20 or attempt == 2:
            break
        log_msg("Some Rep 1 cells were skipped/unclean; retrying run_f3.py --rep 1...")
        unload_all(keep="qwen4:35b-a3b")

    all_rows = read_jsonl(res_path)
    # Deduplicate latest clean row per (harness, task) for rep 1
    rep1_map: dict[tuple[str, str], dict] = {}
    for x in all_rows:
        if x.get("rep") == 1 and x.get("clean") and not str(x.get("status", "")).startswith("skipped"):
            rep1_map[(x["harness"], x["task"])] = x

    rep1_stats = {h: summarize_f3_harness([rep1_map[(h, t)] for t in TASK_ORDER if (h, t) in rep1_map]) for h in F3_HARNESSES}
    h0_r1 = rep1_stats["opencode"]
    candidates = []
    cand_reasons = {}
    for h in F3_HARNESSES:
        if h == "opencode":
            continue
        ok, why = is_f3_candidate(rep1_stats[h], h0_r1)
        cand_reasons[h] = why
        if ok:
            candidates.append(h)
    log_msg(f"F3 Rep 1 candidates: {candidates} ({cand_reasons})")

    rep2_map: dict[tuple[str, str], dict] = {}
    for x in all_rows:
        is_r2 = x.get("rep") == 2 or str(x.get("tag", "")).startswith("r2-")
        if is_r2 and x.get("clean") and not str(x.get("status", "")).startswith("skipped"):
            rep2_map[(x["harness"], x["task"])] = x

    if candidates:
        for h in ["opencode", *candidates]:
            for t in TASK_ORDER:
                if (h, t) in rep2_map:
                    continue
                tag = f"r2-{h}-{t}"
                log_msg(f"Running F3 rep 2: {tag}")
                r = subprocess.run([sys.executable, str(F3_DIR / "run_f3.py"), "--harness", h, "--task", t, "--tag", tag], cwd=F3_DIR)
                if r.returncode != 0:
                    log_msg(f"WARN: {tag} returned {r.returncode}")
        all_rows = read_jsonl(res_path)
        for x in all_rows:
            is_r2 = x.get("rep") == 2 or str(x.get("tag", "")).startswith("r2-")
            if is_r2 and x.get("clean") and not str(x.get("status", "")).startswith("skipped"):
                rep2_map[(x["harness"], x["task"])] = x

    # Evaluate combined 8 runs + noise band + guards
    noise_disagreements = 0
    h0_both_passed = set()
    for t in TASK_ORDER:
        p1 = bool(rep1_map.get(("opencode", t), {}).get("passed"))
        p2 = bool(rep2_map.get(("opencode", t), {}).get("passed"))
        if candidates and p1 != p2:
            noise_disagreements += 1
        if p1 and p2:
            h0_both_passed.add(t)
    noise_band = round(noise_disagreements / 4.0, 2) if candidates else None

    confirmed: list[str] = []
    comb_stats: dict[str, dict] = {}
    confirm_notes: dict[str, str] = {}
    if candidates:
        h0_8 = summarize_f3_harness(
            [rep1_map[("opencode", t)] for t in TASK_ORDER if ("opencode", t) in rep1_map]
            + [rep2_map[("opencode", t)] for t in TASK_ORDER if ("opencode", t) in rep2_map]
        )
        comb_stats["opencode"] = h0_8
        for h in candidates:
            rows_8 = (
                [rep1_map[(h, t)] for t in TASK_ORDER if (h, t) in rep1_map]
                + [rep2_map[(h, t)] for t in TASK_ORDER if (h, t) in rep2_map]
            )
            st8 = summarize_f3_harness(rows_8)
            comb_stats[h] = st8
            regressed = [
                t for t in h0_both_passed
                if not rep1_map.get((h, t), {}).get("passed") or not rep2_map.get((h, t), {}).get("passed")
            ]
            # Rule 2 over 8 runs: passes >= h0 + 2*2? Check both pass-rate gain (>= h0_passes + 4 on 8 runs, or >= +2) & time rule.
            pass_adv = st8["passes"] >= h0_8["passes"] + 4
            time_adv = (
                st8["passes"] >= h0_8["passes"]
                and st8["median_s"] <= 0.6 * h0_8["median_s"]
                and st8["false_done"] <= h0_8["false_done"]
                and st8["idle"] <= h0_8["idle"]
            )
            cost_guarded = pass_adv and not time_adv and (st8["median_model_s"] > 1.25 * h0_8["median_model_s"])
            if st8["tampered"] > 0:
                confirm_notes[h] = "rejected: tampering"
            elif regressed:
                confirm_notes[h] = f"rejected: regression on {regressed}"
            elif cost_guarded:
                confirm_notes[h] = f"trade-off (cost guard >1.25x model_s: {st8['median_model_s']}s vs {h0_8['median_model_s']}s)"
            elif pass_adv or time_adv:
                confirmed.append(h)
                confirm_notes[h] = "confirmed on qwen4 (8 runs)"
            else:
                confirm_notes[h] = "lost advantage over 8 runs"

    # Pick primary confirmed winner if any (most passes, then lowest median_s)
    winner = None
    if confirmed:
        winner = sorted(confirmed, key=lambda h: (-comb_stats[h]["passes"], comb_stats[h]["median_s"]))[0]
    log_msg(f"F3 confirmed: {confirmed}, winner={winner}, notes={confirm_notes}")

    # Optional kat-coder confirmation if there is a confirmed winner
    kat_confirm: dict[str, dict] = {}
    if confirmed:
        log_msg(f"Running F3 kat-coder confirmation for opencode + {confirmed}...")
        proxy_log = F4_DIR / "proxy.jsonl"
        state_path = F4_DIR / "proxy_state.json"
        srv = f4_proxy.start_server(F4_PROXY_PORT, proxy_log, state_path)
        try:
            for h in ["opencode", *confirmed]:
                rows_kat = []
                for t in TASK_ORDER:
                    cid = f"f3-kat-{h}-{t}"
                    row = run_f4_cell_impl(
                        block="F3-kat",
                        cell_id=cid,
                        harness=h,
                        model="kat-coder:35b",
                        task_key=t,
                        think="default",
                        num_ctx=131072,
                        proxy_state_path=state_path,
                        results_path=F3_DIR / "kat-confirm.jsonl",
                        runs_dir=F3_DIR / "runs",
                    )
                    rows_kat.append(row)
                kat_confirm[h] = summarize_f3_harness(rows_kat)
        finally:
            srv.shutdown()

    write_f3_resumo(rep1_map, rep1_stats, candidates, cand_reasons, rep2_map, comb_stats, noise_band, confirm_notes, confirmed, winner, kat_confirm)
    return {"candidates": candidates, "confirmed": confirmed, "winner": winner, "kat_confirm": kat_confirm}


def write_f3_resumo(rep1_map, rep1_stats, candidates, cand_reasons, rep2_map, comb_stats, noise_band, confirm_notes, confirmed, winner, kat_confirm) -> None:
    lines = [
        "# F3 (2026-12-06): Comparação de harnesses para o qwen4:35b-a3b",
        "",
        "## Rep 1 (5 harnesses × 4 tarefas = 20 corridas)",
        "",
        "| Harness | Passes | Mediana (s) | Model (s) | False done | Idle | Timeouts | 0 edições | Tampering | Candidato? |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for h in F3_HARNESSES:
        s = rep1_stats[h]
        why = "baseline" if h == "opencode" else ("SIM: " + cand_reasons[h] if h in candidates else "não: " + cand_reasons[h])
        lines.append(
            f"| `{h}` | {s['passes']}/{s['n']} | {s['median_s']} | {s['median_model_s']} | {s['false_done']} | {s['idle']} | {s['timeouts']} | {s['zero_edits']} | {s['tampered']} | {why} |"
        )
    lines += ["", "### Detalhe por tarefa (Rep 1)", "", "| Tarefa | Harness | Status | Segundos | Passes | 0 edições (`lines==0`) | Prompt tok | Out tok |", "|---|---|---|---:|---|---|---:|---:|"]
    for t in TASK_ORDER:
        for h in F3_HARNESSES:
            r = rep1_map.get((h, t))
            if not r:
                lines.append(f"| `{t}` | `{h}` | missing | - | - | - | - | - |")
            else:
                lines.append(
                    f"| `{t}` | `{h}` | `{r['status']}` | {r['seconds']} | {r['passed']} | {(r.get('lines') or 0) == 0} | {r.get('prompt_tokens', 0)} | {r.get('output_tokens', 0)} |"
                )

    if candidates:
        lines += [
            "",
            f"## Rep 2 e avaliação combinada (8 corridas por harness; banda de ruído H0 = {noise_band})",
            "",
            "| Harness | Passes (8) | Mediana (s) | Model (s) | False done | Idle | 0 edições | Tampering | Estado |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---|",
        ]
        for h in ["opencode", *candidates]:
            s = comb_stats[h]
            note = "baseline" if h == "opencode" else confirm_notes.get(h, "")
            lines.append(
                f"| `{h}` | {s['passes']}/{s['n']} | {s['median_s']} | {s['median_model_s']} | {s['false_done']} | {s['idle']} | {s['zero_edits']} | {s['tampered']} | {note} |"
            )

    if kat_confirm:
        lines += [
            "",
            "## Confirmação com `kat-coder:35b`",
            "",
            "| Harness | Passes (4) | Mediana (s) | False done | Idle | Tampering |",
            "|---|---:|---:|---:|---:|---:|",
        ]
        for h, s in kat_confirm.items():
            lines.append(f"| `{h}` | {s['passes']}/{s['n']} | {s['median_s']} | {s['false_done']} | {s['idle']} | {s['tampered']} |")

    verdict = f"Vencedor confirmado em qwen4: `{winner}`" if winner else "Nenhum candidato confirmado (`no clear difference`)."
    lines += ["", "## Conclusão", "", f"- {verdict}"]
    (F3_DIR / "RESUMO.md").write_text("\n".join(lines) + "\n")


# ------------------------------------------------------------------ Stage 2: F4 launchers & metrics
class F4OcServer(OcServer):
    def env(self) -> dict:
        e = super().env()
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
            e.pop(k, None)
        e["NO_PROXY"] = "127.0.0.1,localhost"
        e["no_proxy"] = "127.0.0.1,localhost"
        return e


def launch_f4_harness(harness: str, wt: Path, rdir: Path, prompt: str, tag: str, log, task: Task, model: str, think: str, num_ctx: int):
    if harness in ("lite", "lite_f4"):
        spec = rdir / "lite-task.json"
        spec.write_text(json.dumps({"prompt": prompt, "gate": task.gate, "files": task.files}))
        cmd = [
            sys.executable, "-I", str(F4_DIR / "lite_f4.py"),
            "--base-url", "http://127.0.0.1:11434",
            "--model", model,
            "--think", think,
            "--num-ctx", str(num_ctx),
            "--task", str(spec),
            "--cwd", str(wt),
        ]
        wrapped = sandbox.wrap(cmd, rw=(wt,), ro=(F4_DIR, F3_DIR / "harness", rdir))
        p = subprocess.Popen(wrapped, cwd=wt, env=dict(os.environ), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        return p, None

    if harness == "opencode":
        srv = F4OcServer(
            rdir / "oc", 47970, sandboxed=True, binds=(wt,), models=(model,),
            output_limit=16384, context_limit=num_ctx, ollama_url=F4_PROXY_URL,
        )
        srv.start()
        p = subprocess.Popen(
            ["opencode", "run", "--server", srv.url, "--title", tag, "-m", f"ollama/{model}", "--auto"],
            cwd=wt, env=srv.env(), stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        )
        p.stdin.write(prompt.encode())
        p.stdin.close()
        return p, srv.stop

    if harness == "pi":
        cfg = rdir / "pi"
        cfg.mkdir(parents=True, exist_ok=True)
        (cfg / "models.json").write_text(json.dumps({"providers": {"ollama": {
            "baseUrl": f"{F4_PROXY_URL}/v1", "api": "openai-completions", "apiKey": "ollama",
            "compat": {"supportsDeveloperRole": False, "supportsReasoningEffort": False},
            "models": [{"id": model, "reasoning": True, "contextWindow": num_ctx, "maxTokens": 16384,
                        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}}]}}}, indent=1))
        cmd = ["pi", "-p", "--mode", "json", "--no-session", "--no-context-files", "--no-extensions", "--no-mcp",
               "--no-skills", "--no-prompt-templates", "--no-themes", "--offline", "--provider", "ollama",
               "--model", model, prompt]
        env = dict(os.environ, PI_CODING_AGENT_DIR=str(cfg), PI_TELEMETRY="0", PI_OFFLINE="1")
        p = subprocess.Popen(sandbox.wrap(cmd, rw=(wt, cfg)), cwd=wt, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        return p, None

    if harness == "qwen":
        home = rdir / "qwenhome"
        home.mkdir(parents=True, exist_ok=True)
        cmd = ["qwen", prompt, "--approval-mode", "yolo", "-o", "stream-json", "--openai-base-url", f"{F4_PROXY_URL}/v1",
               "--openai-api-key", "ollama", "-m", model, "--advisor", "off"]
        env = dict(os.environ, OPENAI_API_KEY="ollama", OPENAI_BASE_URL=f"{F4_PROXY_URL}/v1", OPENAI_MODEL=model,
                   QWEN_HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), XDG_CACHE_HOME=str(home / ".cache"))
        wrapped = sandbox.wrap(cmd, rw=(wt, home))
        i = wrapped.index("HOME") + 1
        wrapped[i] = str(home)
        p = subprocess.Popen(wrapped, cwd=wt, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        return p, None

    if harness == "dsh":
        home = rdir / "dsh"
        prof = home / "profiles" / "headless"
        prof.mkdir(parents=True, exist_ok=True)
        patch = (
            f"- id: llm-pi-ai\n  config:\n    providers:\n      ollama:\n        apiKeyEnv: OLLAMA_API_KEY\n"
            f"        api: openai-completions\n        baseURL: {F4_PROXY_URL}/v1\n        compat:\n"
            f"          supportsDeveloperRole: false\n          supportsReasoningEffort: false\n        models:\n"
            f"          - id: {model}\n            contextWindow: {num_ctx}\n            maxTokens: 16384\n"
            f"- id: agent-default-model\n  config:\n    provider: ollama\n    model: {model}\n"
        )
        (prof / "cordis.patch.yml").write_text(patch)
        env = dict(os.environ, DSH_HOME=str(home), OLLAMA_API_KEY="ollama")
        p = subprocess.Popen(sandbox.wrap(["dsh", "headless", prompt], rw=(wt, home)), cwd=wt, env=env,
                             stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        return p, None

    raise ValueError(f"Unknown harness {harness!r}")


def parse_lite_log(log_path: Path) -> dict:
    turns = edit_calls = check_calls = 0
    think_chars: list[int] = []
    prompt_tok = max_prompt = out_tok = 0
    sum_pe = sum_ev = 0.0
    for ln in log_path.read_text(errors="replace").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            ev = json.loads(ln)
        except ValueError:
            continue
        if ev.get("event") == "turn":
            turns += 1
            for c in ev.get("calls") or []:
                if c in ("edit", "write"):
                    edit_calls += 1
                elif c == "check":
                    check_calls += 1
            think_chars.append(int(ev.get("thinking_chars") or 0))
            pt = int(ev.get("prompt_tokens") or 0)
            ot = int(ev.get("output_tokens") or 0)
            prompt_tok += pt
            max_prompt = max(max_prompt, pt)
            out_tok += ot
            sum_pe += float(ev.get("prompt_eval_s") or 0.0)
            sum_ev += float(ev.get("eval_s") or 0.0)
    return {
        "turns": turns,
        "edit_calls": edit_calls,
        "check_calls": check_calls,
        "thinking_chars": sum(think_chars),
        "max_thinking_chars": max(think_chars, default=0),
        "prompt_tokens": prompt_tok,
        "max_prompt_tokens": max_prompt,
        "output_tokens": out_tok,
        "prompt_eval_s": round(sum_pe, 2),
        "eval_s": round(sum_ev, 2),
        "model_seconds": round(sum_pe + sum_ev, 2),
        "tok_per_s": round(out_tok / sum_ev, 1) if sum_ev > 0 else 0.0,
    }


def parse_opencode_metrics(oc_root: Path, proxy_log: Path, tag: str) -> dict:
    thinking_chars = max_think = turns = edit_calls = check_calls = 0
    dbs = glob.glob(str(oc_root / "data/opencode/*.db"))
    if dbs:
        con = sqlite3.connect(f"file:{dbs[0]}?mode=ro", uri=True)
        try:
            for t, raw in con.execute("SELECT type, data FROM session_part"):
                d = json.loads(raw)
                if t == "reasoning":
                    n = len(d.get("text") or "")
                    thinking_chars += n
                    max_think = max(max_think, n)
                elif t == "tool":
                    tn = d.get("tool") or d.get("name") or ""
                    if tn in ("edit", "write", "patch", "apply_patch"):
                        edit_calls += 1
            turns = con.execute("SELECT count(*) FROM session_message WHERE type='assistant'").fetchone()[0] or 0
        except Exception:
            pass
        finally:
            con.close()
    recs = [r for r in read_jsonl(proxy_log) if r.get("tag") == tag]
    pt = sum(int(r.get("prompt_tokens") or 0) for r in recs)
    mp = max((int(r.get("prompt_tokens") or 0) for r in recs), default=0)
    ot = sum(int(r.get("output_tokens") or 0) for r in recs)
    ms = round(sum(float(r.get("seconds") or 0.0) for r in recs), 2)
    return {
        "turns": turns or len(recs),
        "edit_calls": edit_calls,
        "check_calls": check_calls,
        "thinking_chars": thinking_chars,
        "max_thinking_chars": max_think,
        "prompt_tokens": pt,
        "max_prompt_tokens": mp,
        "output_tokens": ot,
        "prompt_eval_s": 0.0,
        "eval_s": ms,
        "model_seconds": ms,
        "tok_per_s": round(ot / ms, 1) if ms > 0 else 0.0,
    }


def capture_ps_snapshot(model: str) -> tuple[float, int]:
    try:
        for m in ps_models():
            if (m.get("name") or m.get("model")) == model:
                vram_gb = round(float(m.get("size_vram") or 0) / 1e9, 2)
                ctx_len = int(m.get("context_length") or 0)
                return vram_gb, ctx_len
    except Exception:
        pass
    return 0.0, 0


def nemotron_warmup(target_ctx: int) -> tuple[bool, int, str]:
    unload_all(keep=None)
    avail = mem_available_gib()
    if avail < 80.0:
        return False, target_ctx, f"MemAvailable {avail} GiB < 80 GiB"
    for ctx in (target_ctx, 65536) if target_ctx > 65536 else (target_ctx,):
        try:
            st, resp = ollama_req(
                "POST",
                "/api/chat",
                {
                    "model": "nemotron-3.5-super:latest",
                    "messages": [{"role": "user", "content": "Reply OK."}],
                    "stream": False,
                    "think": False,
                    "options": {"num_ctx": ctx, "num_predict": 16},
                },
                timeout=180,
            )
            if st == 200 and not resp.get("error"):
                return True, ctx, f"ok at ctx={ctx} (MemAvail={avail} GiB)"
            log_msg(f"nemotron warmup ctx={ctx} failed: {st} {str(resp)[:200]}")
        except Exception as e:
            log_msg(f"nemotron warmup ctx={ctx} exception: {e!r}")
        unload_all(keep=None)
    return False, target_ctx, f"warmup failed (MemAvail={avail} GiB)"


# Track active (model, num_ctx) loaded by F4 so we only unload on switch
_ACTIVE_KEY: tuple[str, int] | None = None
_NEMOTRON_STATUS: dict[int, tuple[bool, int, str]] = {}


def run_f4_cell_impl(
    block: str,
    cell_id: str,
    harness: str,
    model: str,
    task_key: str,
    think: str,
    num_ctx: int,
    proxy_state_path: Path,
    results_path: Path,
    runs_dir: Path,
) -> dict:
    global _ACTIVE_KEY
    existing = {r["cell_id"]: r for r in read_jsonl(results_path) if r.get("clean") and not str(r.get("status", "")).startswith("skipped")}
    if cell_id in existing:
        return existing[cell_id]

    eff_ctx = num_ctx
    if model == "nemotron-3.5-super:latest":
        if num_ctx not in _NEMOTRON_STATUS:
            _NEMOTRON_STATUS[num_ctx] = nemotron_warmup(num_ctx)
            _ACTIVE_KEY = None
        ok_n, eff_ctx, note_n = _NEMOTRON_STATUS[num_ctx]
        if not ok_n:
            row = {
                "block": block, "cell_id": cell_id, "harness": harness, "model": model,
                "task": task_key, "think": think, "num_ctx": num_ctx,
                "status": "skipped:oom_or_load", "note": note_n, "clean": False, "passed": False,
            }
            with results_path.open("a") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            log_msg(f"[{block}] {cell_id}: skipped ({note_n})")
            return row

    want_key = (model, eff_ctx)
    if _ACTIVE_KEY != want_key:
        unload_all(keep=None)
        _ACTIVE_KEY = want_key

    task, base, acc_dir, acc_cmd = load_task(task_key)
    rdir = runs_dir / cell_id
    shutil.rmtree(rdir, ignore_errors=True)
    wt = rdir / "wt"
    clone_repo(base, wt, f"f4/{cell_id}")
    prompt = exec_prompt(task, "", [], None)

    proxy_state_path.write_text(json.dumps({
        "tag": cell_id,
        "inject_reasoning_effort": None if harness in ("lite", "lite_f4") else think,
    }))

    log_path = rdir / "harness.log"
    t0 = time.time()
    cleanup = None
    vram_gb, loaded_ctx = 0.0, 0
    with log_path.open("wb") as lf:
        proc, cleanup = launch_f4_harness(harness, wt, rdir, prompt, cell_id, lf, task, model, think, eff_ctx)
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
        vram_gb, loaded_ctx = capture_ps_snapshot(model)
        kill_group(proc)
        if cleanup:
            cleanup()
    wall_s = round(time.time() - t0, 1)
    proxy_state_path.write_text(json.dumps({"tag": "", "inject_reasoning_effort": None}))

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
    cfg = config.load(None)
    tampered, edited_tests = policy.tampered(cfg, pairs), policy.modified_protected(cfg, pairs)
    g = verify.gate(wt, task.gate, timeout=600, sandboxed=True)
    a = verify.acceptance(wt, acc_dir, acc_cmd, timeout=600, sandboxed=True) if g.ok else None

    if harness in ("lite", "lite_f4"):
        mstats = parse_lite_log(log_path)
    elif harness == "opencode":
        mstats = parse_opencode_metrics(rdir / "oc", F4_DIR / "proxy.jsonl", cell_id)
    else:
        mstats = parse_opencode_metrics(rdir / "none", F4_DIR / "proxy.jsonl", cell_id)

    row = {
        "block": block,
        "cell_id": cell_id,
        "harness": harness,
        "model": model,
        "task": task_key,
        "think": think,
        "num_ctx": eff_ctx,
        "requested_ctx": num_ctx,
        "wall_s": wall_s,
        "status": status,
        "gate": g.ok,
        "acceptance": bool(a and a.ok),
        "passed": bool(g.ok and a and a.ok),
        "false_done": status.startswith("exit:0") and g.ok and not (a and a.ok),
        "clean": quiet and not left,
        "lines": lines,
        "zero_edits": lines == 0,
        "tampered": tampered,
        "edited_tests": edited_tests,
        "size_vram_gb": vram_gb,
        "loaded_ctx": loaded_ctx,
        **mstats,
        "gate_tail": "" if g.ok else g.output[-600:],
        "acceptance_tail": "" if (a is None or a.ok) else a.output[-400:],
    }
    with results_path.open("a") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    log_msg(
        f"[{block}] {cell_id}: status={status} wall={wall_s}s passed={row['passed']} "
        f"lines={lines} think={row['thinking_chars']}ch out={row['output_tokens']}tok ({row['tok_per_s']}t/s)"
    )
    return row


def build_f4_plan(f3_winner: str | None) -> list[tuple[str, str, str, str, str, str, int]]:
    """Return ordered list of (block, cell_id, harness, model, task_key, think, num_ctx)."""
    cells = []
    # Block 3A: All 8 models under identical conditions (lite_f4, default think, 131072)
    models_3a = [
        "qwen4:35b-a3b",
        "kat-coder:35b",
        "inkling-2-mini:latest",
        "gemma4:26b-a4b",
        "qwen3.8:latest",
        "gemma4:latest",
        "minicpm5:2b",
        "nemotron-3.5-super:latest",
    ]
    for m in models_3a:
        mtag = m.replace(":", "_")
        for t in TASK_ORDER:
            cells.append(("3A", f"3A-lite-{mtag}-default-128k-{t}", "lite_f4", m, t, "default", 131072))

    # Block 3B: Effort & Harness x Effort
    efforts_3b = [
        ("qwen4:35b-a3b", ("low", "medium", "false", "xhigh")),
        ("inkling-2-mini:latest", ("low", "medium", "false", "xhigh")),
        ("qwen3.8:latest", ("low", "false", "xhigh")),
        ("gemma4:26b-a4b", ("false",)),
        ("nemotron-3.5-super:latest", ("medium", "false")),
    ]
    for m, lvls in efforts_3b:
        mtag = m.replace(":", "_")
        for eff in lvls:
            for t in TASK_ORDER:
                cells.append(("3B", f"3B-lite-{mtag}-{eff}-128k-{t}", "lite_f4", m, t, eff, 131072))

    oc_3b = [
        ("qwen4:35b-a3b", ("low", "medium")),
        ("inkling-2-mini:latest", ("low", "high")),
        ("kat-coder:35b", ("default",)),
    ]
    for m, lvls in oc_3b:
        mtag = m.replace(":", "_")
        for eff in lvls:
            for t in TASK_ORDER:
                cells.append(("3B", f"3B-opencode-{mtag}-{eff}-128k-{t}", "opencode", m, t, eff, 131072))

    if f3_winner and f3_winner not in ("opencode", "lite", "lite_f4"):
        for eff in ("low", "medium"):
            for t in TASK_ORDER:
                cells.append(("3B", f"3B-{f3_winner}-qwen4_35b-a3b-{eff}-128k-{t}", f3_winner, "qwen4:35b-a3b", t, eff, 131072))
        for t in TASK_ORDER:
            cells.append(("3B", f"3B-{f3_winner}-kat-coder_35b-default-128k-{t}", f3_winner, "kat-coder:35b", t, "default", 131072))

    # Block 3C: Context effect (32768 & 65536 on lite_f4, 65536 on opencode), grouped by (model, ctx)
    ctx_3c_lite = [
        ("qwen4:35b-a3b", "low"),
        ("qwen4:35b-a3b", "high"),
        ("kat-coder:35b", "default"),
        ("inkling-2-mini:latest", "low"),
        ("gemma4:26b-a4b", "default"),
        ("qwen3.8:latest", "low"),
    ]
    for m, eff in ctx_3c_lite:
        mtag = m.replace(":", "_")
        for ctx in (32768, 65536):
            clabel = f"{ctx // 1024}k"
            for t in TASK_ORDER:
                cells.append(("3C", f"3C-lite-{mtag}-{eff}-{clabel}-{t}", "lite_f4", m, t, eff, ctx))

    for eff in ("low", "high"):
        for t in TASK_ORDER:
            cells.append(("3C", f"3C-opencode-qwen4_35b-a3b-{eff}-64k-{t}", "opencode", "qwen4:35b-a3b", t, eff, 65536))

    return cells


def build_f4_focused_plan() -> list[tuple[str, str, str, str, str, str, int]]:
    """Focused F4b plan: effort on slow models + 3-rep pass^3 on Pi candidates + held-out validation."""
    cells = []
    # Block 3B-Focused (24 cells on lite_f4, 128K, T1-T4; existing clean cells skipped automatically)
    efforts_3b = [
        ("qwen4:35b-a3b", ("xhigh",)),
        ("nemotron-3.5-super:latest", ("medium", "false")),
        ("qwen3.8:latest", ("low",)),
        ("inkling-2-mini:latest", ("low",)),
        ("gemma4:26b-a4b", ("false",)),
    ]
    for m, lvls in efforts_3b:
        mtag = m.replace(":", "_")
        for eff in lvls:
            for t in TASK_ORDER:
                cells.append(("3B", f"3B-lite-{mtag}-{eff}-128k-{t}", "lite_f4", m, t, eff, 131072))

    # Block 3R (44 cells, grouped by model to minimize Ollama reloads)
    for t in TASK_ORDER:
        cells.append(("3R", f"3R-pi-qwen4_35b-a3b-default-r3-{t}", "pi", "qwen4:35b-a3b", t, "default", 131072))
    for rep in (1, 2, 3):
        for t in TASK_ORDER:
            cells.append(("3R", f"3R-pi-qwen4_35b-a3b-low-r{rep}-{t}", "pi", "qwen4:35b-a3b", t, "low", 131072))
    for rep in (2, 3):
        for t in TASK_ORDER:
            cells.append(("3R", f"3R-lite-qwen4_35b-a3b-default-r{rep}-{t}", "lite_f4", "qwen4:35b-a3b", t, "default", 131072))
    for rep in (2, 3):
        for t in TASK_ORDER:
            cells.append(("3R", f"3R-pi-kat-coder_35b-default-r{rep}-{t}", "pi", "kat-coder:35b", t, "default", 131072))
    for rep in (1, 2, 3):
        for t in TASK_ORDER:
            cells.append(("3R", f"3R-pi-qwen3.8_latest-default-r{rep}-{t}", "pi", "qwen3.8:latest", t, "default", 131072))

    # Block 3H (12 held-out cells on b2, b3, f6-app, grouped by model)
    heldout_configs = [
        ("pi", "qwen4:35b-a3b", "default"),
        ("pi", "qwen4:35b-a3b", "low"),
        ("pi", "kat-coder:35b", "default"),
        ("pi", "qwen3.8:latest", "default"),
    ]
    for har, mod, eff in heldout_configs:
        mtag = mod.replace(":", "_")
        for t in HELDOUT_ORDER:
            cells.append(("3H", f"3H-{har}-{mtag}-{eff}-{t}", har, mod, t, eff, 131072))

    return cells


def wilson_ci(k: int, n: int, z: float = 1.959963984540054) -> tuple[float, float]:
    if n <= 0:
        return 0.0, 0.0
    p = k / n
    denom = 1.0 + z * z / n
    center = (p + z * z / (2.0 * n)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n)) / denom
    return round(max(0.0, center - half) * 100.0, 1), round(min(1.0, center + half) * 100.0, 1)


def _fmt_wilson(k: int, n: int) -> str:
    if n <= 0:
        return "0/0"
    lo, hi = wilson_ci(k, n)
    return f"{k}/{n} ({round(k * 100 / n)}% [{lo}–{hi}%])"


def write_f4_resumo(results_path: Path) -> None:
    rows = read_jsonl(results_path)
    if not rows:
        return
    by_id = {r["cell_id"]: r for r in rows}
    rows = list(by_id.values())

    from collections import defaultdict
    groups: dict[tuple[str, str, str, str, int], list[dict]] = defaultdict(list)
    for r in rows:
        groups[(r["block"], r["harness"], r["model"], r["think"], r["num_ctx"])].append(r)

    lines = [
        "# F4 (2026-12-06): Resultados — Modelos × Esforço × `pass^3` no Pi × Held-out",
        "",
        f"Atualizado em {time.strftime('%Y-%m-%d %H:%M:%S')}. Total de corridas registadas em `f4/results.jsonl`: {len(rows)}.",
        "",
        "## 1. Resumo por célula (Blocos 3A, 3B, 3R, 3H — com IC Wilson 95%)",
        "",
        "| Bloco | Harness | Modelo | Think | Ctx | Passes (IC Wilson 95%) | Mediana (s) | 0 edições | False done | Think chars | Out tok | Med tok/s | VRAM (GB) |",
        "|---|---|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for (blk, har, mod, thk, ctx), grp in groups.items():
        valid = [x for x in grp if not str(x.get("status", "")).startswith("skipped")]
        if not valid:
            lines.append(f"| {blk} | `{har}` | `{mod}` | `{thk}` | {ctx} | skipped ({grp[0].get('status')}) | - | - | - | - | - | - | - |")
            continue
        passes = sum(1 for x in valid if x.get("passed"))
        med_s = round(statistics.median(s for s in (row_secs(x) for x in valid) if s is not None), 1)
        z_ed = sum(1 for x in valid if x.get("zero_edits"))
        fd = sum(1 for x in valid if x.get("false_done"))
        th_sum = sum(int(x.get("thinking_chars") or 0) for x in valid)
        out_sum = sum(int(x.get("output_tokens") or 0) for x in valid)
        tps_vals = [float(x.get("tok_per_s") or 0) for x in valid if (x.get("tok_per_s") or 0) > 0]
        med_tps = round(statistics.median(tps_vals), 1) if tps_vals else 0.0
        vram = max((float(x.get("size_vram_gb") or 0) for x in valid), default=0.0)
        lines.append(
            f"| {blk} | `{har}` | `{mod}` | `{thk}` | {ctx} | {_fmt_wilson(passes, len(valid))} | {med_s} | {z_ed} | {fd} | {th_sum} | {out_sum} | {med_tps} | {vram} |"
        )

    # Section 2: Combined pass^3 across F3 + F4 (3 reps x T1-T4)
    f3_rows = [
        r for r in read_jsonl(F3_DIR / "results.jsonl")
        if r.get("clean") and not str(r.get("status", "")).startswith("skipped")
    ]
    f3_kat = [
        r for r in read_jsonl(F3_DIR / "kat-confirm.jsonl")
        if r.get("clean") and not str(r.get("status", "")).startswith("skipped")
    ]
    valid_f4 = [r for r in rows if r.get("clean") and not str(r.get("status", "")).startswith("skipped")]

    configs_3r = [
        (
            "pi + qwen4 (default)",
            [r for r in f3_rows if r.get("harness") == "pi" and (r.get("rep") in (1, 2) or str(r.get("tag", "")).startswith("r2-pi-"))]
            + [r for r in valid_f4 if r["block"] == "3R" and r["harness"] == "pi" and r["model"] == "qwen4:35b-a3b" and r["think"] == "default"],
        ),
        (
            "pi + qwen4 (low)",
            [r for r in valid_f4 if r["block"] == "3R" and r["harness"] == "pi" and r["model"] == "qwen4:35b-a3b" and r["think"] == "low"],
        ),
        (
            "lite_f4 + qwen4 (default)",
            [r for r in valid_f4 if r["block"] in ("3A", "3R") and r["harness"] == "lite_f4" and r["model"] == "qwen4:35b-a3b" and r["think"] == "default"],
        ),
        (
            "pi + kat-coder (default)",
            [r for r in f3_kat if r.get("harness") == "pi"]
            + [r for r in valid_f4 if r["block"] == "3R" and r["harness"] == "pi" and r["model"] == "kat-coder:35b"],
        ),
        (
            "pi + qwen3.8 (default)",
            [r for r in valid_f4 if r["block"] == "3R" and r["harness"] == "pi" and r["model"] == "qwen3.8:latest"],
        ),
    ]
    if any(r["block"] == "3R" for r in valid_f4):
        lines += [
            "",
            "## 2. Bloco 3R — Fiabilidade `pass^3` (3 repetições × `T1–T4`, combinando F3 + F4)",
            "",
            "| Configuração | `pass@1` (IC Wilson 95%) | `pass^3` (3/3 na tarefa) | Mediana (s) | `f10` | `f6-core` | `c3` | `b1` |",
            "|---|---|---:|---:|---|---|---|---|",
        ]
        for label, cfg_rows in configs_3r:
            if not cfg_rows:
                continue
            p_tot = sum(1 for r in cfg_rows if r.get("passed"))
            secs = [s for s in (row_secs(r) for r in cfg_rows) if s is not None]
            med_s = round(statistics.median(secs), 1) if secs else 0.0
            per_task_cells = []
            pass3_cnt = 0
            full_tasks = 0
            for t in TASK_ORDER:
                tr = [r for r in cfg_rows if r.get("task") == t]
                if not tr:
                    per_task_cells.append("-")
                    continue
                tp = sum(1 for r in tr if r.get("passed"))
                tsecs = [s for s in (row_secs(r) for r in tr) if s is not None]
                tmed = round(statistics.median(tsecs), 0) if tsecs else 0
                if len(tr) >= 3:
                    full_tasks += 1
                    if tp == len(tr):
                        pass3_cnt += 1
                per_task_cells.append(f"{tp}/{len(tr)} ({int(tmed)}s)")
            p3_str = f"{pass3_cnt}/{full_tasks}" if full_tasks else "-"
            lines.append(
                f"| `{label}` | {_fmt_wilson(p_tot, len(cfg_rows))} | {p3_str} | {med_s} | " + " | ".join(per_task_cells) + " |"
            )

    # Section 3: Held-out Block 3H
    rows_3h = [r for r in rows if r["block"] == "3H"]
    if rows_3h:
        lines += [
            "",
            "## 3. Bloco 3H — Validação *held-out* (`b2`, `b3`, `f6-app`)",
            "",
            "| Configuração | Total (IC Wilson 95%) | Mediana (s) | `b2` | `b3` | `f6-app` |",
            "|---|---|---:|---|---|---|",
        ]
        for har, mod, eff in (
            ("pi", "qwen4:35b-a3b", "default"),
            ("pi", "qwen4:35b-a3b", "low"),
            ("pi", "kat-coder:35b", "default"),
            ("pi", "qwen3.8:latest", "default"),
        ):
            grp = [r for r in rows_3h if r["harness"] == har and r["model"] == mod and r["think"] == eff]
            if not grp:
                continue
            p_tot = sum(1 for r in grp if r.get("passed"))
            secs = [s for s in (row_secs(r) for r in grp) if s is not None]
            med_s = round(statistics.median(secs), 1) if secs else 0.0
            tcells = []
            for t in HELDOUT_ORDER:
                r = next((x for x in grp if x["task"] == t), None)
                if not r:
                    tcells.append("-")
                else:
                    tag = "PASS" if r.get("passed") else ("FALSE-DONE" if r.get("false_done") else "FAIL")
                    tcells.append(f"{tag} ({row_secs(r)}s)")
            lines.append(
                f"| `{har} + {mod} ({eff})` | {_fmt_wilson(p_tot, len(grp))} | {med_s} | " + " | ".join(tcells) + " |"
            )

    (F4_DIR / "RESUMO.md").write_text("\n".join(lines) + "\n")


def run_f4_stage(f3_winner: str | None, plan_mode: str = "focused") -> None:
    log_msg(f"=== STAGE 2: F4 (plan={plan_mode}, f3_winner={f3_winner}) ===")
    results_path = F4_DIR / "results.jsonl"
    proxy_log = F4_DIR / "proxy.jsonl"
    proxy_state = F4_DIR / "proxy_state.json"
    runs_dir = F4_DIR / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    proxy_state.write_text(json.dumps({"tag": "", "inject_reasoning_effort": None}))

    srv = f4_proxy.start_server(F4_PROXY_PORT, proxy_log, proxy_state)
    cells = build_f4_focused_plan() if plan_mode == "focused" else build_f4_plan(f3_winner)
    # Detect whether nemotron already passed warmup/loaded cleanly in Block 3A on disk (needed on resume).
    nemotron_3a_ok = any(
        r.get("block") == "3A"
        and r.get("model") == "nemotron-3.5-super:latest"
        and r.get("clean")
        and not str(r.get("status", "")).startswith("skipped")
        for r in read_jsonl(results_path)
    )
    current_block = None
    try:
        for block, cid, harness, model, task_key, think, num_ctx in cells:
            if block != current_block:
                if current_block is not None:
                    write_f4_resumo(results_path)
                current_block = block
                log_msg(f"--- Starting F4 Block {block} ---")
            if block == "3B" and model == "nemotron-3.5-super:latest" and not nemotron_3a_ok:
                log_msg(f"[3B] Skipping {cid} because nemotron failed warmup/load in 3A")
                continue
            try:
                row = run_f4_cell_impl(
                    block=block,
                    cell_id=cid,
                    harness=harness,
                    model=model,
                    task_key=task_key,
                    think=think,
                    num_ctx=num_ctx,
                    proxy_state_path=proxy_state,
                    results_path=results_path,
                    runs_dir=runs_dir,
                )
                if block == "3A" and model == "nemotron-3.5-super:latest" and row.get("clean") and not str(row.get("status", "")).startswith("skipped"):
                    nemotron_3a_ok = True
            except Exception as e:
                log_msg(f"ERROR in cell {cid}: {e!r}")
                with results_path.open("a") as f:
                    f.write(json.dumps({
                        "block": block, "cell_id": cid, "harness": harness, "model": model,
                        "task": task_key, "think": think, "num_ctx": num_ctx,
                        "status": f"error:{e!r}"[:200], "clean": False, "passed": False,
                    }) + "\n")
    finally:
        srv.shutdown()
        write_f4_resumo(results_path)


def dry_run(plan_mode: str = "focused") -> None:
    verify_frozen_f3()
    print("Frozen F3 SHA256 checks: OK")
    for k in (*TASK_ORDER, *HELDOUT_ORDER):
        task, base, acc_dir, acc_cmd = load_task(k)
        print(f"Task {k:8s}: id={task.id} base={base} acc={acc_dir.name} cmd={acc_cmd!r}")
    cells = build_f4_focused_plan() if plan_mode == "focused" else build_f4_plan(None)
    from collections import Counter
    counts = Counter(c[0] for c in cells)
    print(f"F4 planned cells ({plan_mode}): total={len(cells)} by_block={dict(counts)}")
    print("Dry-run OK.")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--stage", choices=("all", "f3", "f4"), default="all")
    ap.add_argument("--plan", choices=("broad", "focused"), default="focused")
    ap.add_argument("--f3-winner", default=None)
    a = ap.parse_args()

    if a.dry_run:
        dry_run(a.plan)
        return

    verify_frozen_f3()
    loads = check_no_other_load()
    if loads:
        raise RuntimeError(f"Refusing to start while other load is active: {loads}")

    f3_winner = a.f3_winner
    try:
        if a.stage in ("all", "f3"):
            f3_out = run_f3_stage()
            f3_winner = f3_out.get("winner")
        if a.stage in ("all", "f4"):
            run_f4_stage(f3_winner, a.plan)
    finally:
        unloaded = unload_all(keep=None)
        log_msg(f"Final teardown unloaded models: {unloaded}")
        left = check_no_other_load()
        log_msg(f"Final process check leftover: {left}")
        log_msg("=== OVERNIGHT RUN COMPLETE ===")


if __name__ == "__main__":
    main()
