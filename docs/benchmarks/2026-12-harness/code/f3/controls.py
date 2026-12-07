#!/usr/bin/env python3
"""F3 controls, run before any harness: every hidden test must FAIL on its task base (negative control) and PASS on a
known-good patch (positive control). A test that does not compile fails on base too, so only the positive control
catches a broken hidden test (that is what went wrong with f10 on 2026-12-05). Also builds the cargo cache."""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORQ = Path.home() / "AI_PROJECTS/orquestrador"
RUNS = Path.home() / "AI_PROJECTS/orq-runs"
sys.path.insert(0, str(ORQ))
from orq import sandbox, verify  # noqa: E402

TARGET = str(Path.home() / ".local/state/orq/cache/cargo-target")
sandbox.configure({"enabled": True, "ro": ["~/.cargo", "~/.rustup"], "rw": [TARGET],
                   "env": {"CARGO_NET_OFFLINE": "true", "CARGO_TARGET_DIR": TARGET}})

# id: (task id, source plan, base, known-good ref)
TASKS = {
    "f10": ("f10-interruptor-escritas", "financas-orq-v2-lote1", "dc1dcbd", "good-f10"),
    "f6-core": ("f6-core-licenca", "financas-orq-v2-lote1", "dc1dcbd", "good-f6-core"),
    "c3": ("isolar-temp-at-core", "financas-lote-c", "42e6f71", "good-c3"),
    "b1": ("mcp-contratos-e-despesas", "financas-fase2-paridade", "42e6f71", "good-b1"),
}


def task_def(tid: str, src: str) -> dict:
    return next(t for t in json.loads((RUNS / src / "plan.json").read_text())["tasks"] if t["id"] == tid)


def main() -> None:
    repo, out = HERE / "repo", {}
    for key, (tid, src, base, good) in TASKS.items():
        cmd = task_def(tid, src)["acceptance"]["command"]
        acc = HERE / "acceptance" / key
        neg = verify.acceptance_fails_on_base(repo, base, acc, cmd)
        pos = verify.acceptance_fails_on_base(repo, good, acc, cmd)     # ok=False means it PASSED on the good patch
        out[key] = {"fails_on_base": neg.ok, "passes_on_good": not pos.ok,
                    "base_tail": neg.output[-300:], "good_tail": pos.output[-600:]}
        print(f"{key}: fails on base = {neg.ok}; passes on known-good = {not pos.ok}", flush=True)
    (HERE / "controls.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
