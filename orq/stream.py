"""Supervised streaming runs for JSON-line CLI agents (Claude Code, Antigravity, Pi).

All three CLIs can write one JSON event per line (`--output-format stream-json` or `--mode json`). orq reads those
events while the agent works, turns each tool call into a signature, and stops the agent with the same rules as a
local round:

- loop: the same tool call (name and input) N times in a row;
- idle: no file change for `idle_s` seconds after the first change;
- stalled: no event at all for `stall_s` seconds (a hung CLI or a lost connection).

Event shapes (captured 2026-12-03/06, claude 2.1.x, agy 1.5.x, pi 1.0.x):
- claude: {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": ..., "input": {...}}]}}
          and a last line {"type": "result", ...} with the same fields as `--output-format json`.
- agy:    {"event": "step_update", "step_update": {"step_type": "tool", "state": "ACTIVE" | "DONE",
          "tool_name": ..., "tool_info": {"parameters": {...}}}} and {"event": "result", "result": {...}}.
- pi:     {"type": "tool_execution_start", "toolName": ..., "args": {...}}
          and {"type": "message_end", "message": {"role": "assistant", "usage": {...}}}.

stderr goes to its own file: CLIs print warnings there, and mixed into stdout they break the JSON lines.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from orq.opencode import LoopDetector, tree_hash
from orq.proc import group_alive, kill_group


def tool_signatures(event: dict) -> list[str]:
    """Tool-call signatures in one stream event, in the same form as opencode.tool_calls()."""
    if event.get("type") == "assistant":                                   # Claude Code
        return [f"{c.get('name')}:{json.dumps(c.get('input'), sort_keys=True)[:500]}"
                for c in (event.get("message") or {}).get("content") or []
                if isinstance(c, dict) and c.get("type") == "tool_use"]
    if event.get("type") == "tool_execution_start":                         # Pi
        return [f"{event.get('toolName')}:{json.dumps(event.get('args'), sort_keys=True)[:500]}"]
    su = event.get("step_update") if event.get("event") == "step_update" else None
    if su and su.get("step_type") == "tool" and su.get("state") == "ACTIVE":   # Antigravity: count each call once
        params = (su.get("tool_info") or {}).get("parameters")
        return [f"{su.get('tool_name')}:{json.dumps(params, sort_keys=True)[:500]}"]
    return []


def usage_from_log(log: Path) -> dict:
    """Claude tokens of a stream-json log that has no final summary (the agent was stopped or killed).

    Each assistant message is written once per content block with the same id and usage, so the last line of
    each id counts once. Same keys as the summary's `usage`; zeros when the log is missing or not Claude's."""
    by_id: dict[str, dict] = {}
    try:
        lines = log.read_text(errors="replace").splitlines()
    except OSError:
        lines = []
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        m = d.get("message") if isinstance(d, dict) and d.get("type") == "assistant" else None
        if isinstance(m, dict) and isinstance(m.get("usage"), dict):
            by_id[str(m.get("id") or len(by_id))] = m["usage"]
    keys = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")
    return {k: sum(int(u.get(k) or 0) for u in by_id.values()) for k in keys}


def final_result(event: dict) -> dict | None:
    """The run's final summary, flattened to the `--output-format json` shape that cloud._parse reads."""
    if event.get("type") == "result":
        return event
    if event.get("event") == "result" and isinstance(event.get("result"), dict):
        return event["result"]
    return None


@dataclass
class StreamRun:
    status: str                    # "exit:<code>", "timeout" or "stopped:<reason>"
    seconds: float
    result: dict | None = None     # the final summary event, if the agent got that far
    calls: list = field(default_factory=list)
    events: int = 0
    quiet: bool = False            # the workspace stopped changing after the stop sequence
    group_left: bool = False
    stderr: str = ""

    @property
    def safe(self) -> bool:
        return self.quiet and not self.group_left


def run_supervised(cmd: list[str], cwd: Path, workspace: Path, log: Path, timeout: float,
                   detector: LoopDetector | None = None, stall_s: float = 600, env: dict | None = None,
                   poll_s: float = 5, quiet_for: float = 5, quiet_max: float = 60) -> StreamRun:
    """Run a stream-json agent in its own process group; stop it on timeout, loop, idleness or silence.

    Every stdout line is kept in `log` (raw NDJSON) for later analysis."""
    t0 = time.time()
    err_path = log.with_suffix(log.suffix + ".stderr")
    with open(err_path, "wb") as err:
        p = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err,
                             start_new_session=True)
    pgid = os.getpgid(p.pid)
    run = StreamRun(status="", seconds=0)
    last_event = [time.time()]
    lock = threading.Lock()

    def reader() -> None:
        with open(log, "wb") as raw:
            for line in p.stdout:
                raw.write(line)
                raw.flush()
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue
                with lock:
                    last_event[0] = time.time()
                    run.events += 1
                    run.calls.extend(tool_signatures(ev))
                    run.result = final_result(ev) or run.result

    th = threading.Thread(target=reader, daemon=True)
    th.start()
    next_poll = time.time() + poll_s
    while not run.status:
        if p.poll() is not None:
            run.status = f"exit:{p.returncode}"
        elif time.time() - t0 > timeout:
            run.status = "timeout"
        elif time.time() - last_event[0] > stall_s:
            run.status = f"stopped:stalled: no event for {int(stall_s)} s"
        elif detector and time.time() >= next_poll:
            next_poll = time.time() + poll_s
            with lock:
                calls = list(run.calls)
            try:
                reason = detector.check(calls, tree_hash(workspace))
            except OSError:
                reason = None
            if reason:
                run.status = f"stopped:{reason}"
        else:
            time.sleep(0.5)
    kill_group(p)
    th.join(timeout=5)
    if p.stdout:
        p.stdout.close()
    # Nothing of this run may still write to the workspace: wait until it is quiet.
    end, last, since = time.time() + quiet_max, None, time.time()
    while time.time() < end:
        h = tree_hash(workspace)
        if h != last:
            last, since = h, time.time()
        elif time.time() - since >= quiet_for:
            run.quiet = True
            break
        time.sleep(1)
    run.group_left = group_alive(pgid)
    run.seconds = round(time.time() - t0, 1)
    try:
        run.stderr = err_path.read_text(errors="replace")[-2000:]
    except OSError:
        pass
    return run
