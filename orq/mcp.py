"""A thin MCP server (stdio, JSON-RPC 2.0) for Claude Code and Antigravity.

The decision tools are the point of the server as much as the run tools: `orq_approve` and `orq_reject` are how
a task that stopped for a person is settled from a phone, without an SSH session.

It never runs a plan itself: `orq_run_start` starts a detached worker (own session and process group), so a
run survives the end of the Claude/agy session, and `orq_abort` runs the full stop sequence.
Register it with:  claude mcp add orq -- python3 -m orq mcp     (or: agy mcp add orq ...)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from orq import __version__, cli

PROTOCOL = "2025-06-18"

TOOLS = [
    {"name": "orq_run_start", "description": "Start a plan in the background. Returns the run id.",
     "inputSchema": {"type": "object", "properties": {
         "plan": {"type": "string", "description": "Absolute path of the plan JSON file"},
         "repo": {"type": "string", "description": "Absolute path of the git repository"}},
         "required": ["plan", "repo"]}},
    {"name": "orq_status",
     "description": "List recent runs, or show one run with its tasks. Without a run id it also"
                    " returns `waiting`: every task stopped for a person, and whether it can be approved.",
     "inputSchema": {"type": "object", "properties": {"run_id": {"type": "string"}}}},
    {"name": "orq_approve",
     "description": "Accept a task that stopped on a judgement call: a reviewer's doubt that no probe"
                    " confirmed, a probe that did not finish, no reviewer of another family to ask."
                    " Refused, with the reason, for a task that stopped because a check failed: that"
                    " is not a person's to overrule. Nothing is merged and nothing is re-run.",
     "inputSchema": {"type": "object", "properties": {
         "run_id": {"type": "string"}, "task": {"type": "string"},
         "note": {"type": "string", "description": "why; kept in the record and in the report"}},
         "required": ["run_id", "task"]}},
    {"name": "orq_reject",
     "description": "Refuse a task's result, including one orq passed. Nothing is deleted: the"
                    " branch stays where it is.",
     "inputSchema": {"type": "object", "properties": {
         "run_id": {"type": "string"}, "task": {"type": "string"},
         "note": {"type": "string", "description": "why; kept in the record and in the report"}},
         "required": ["run_id", "task"]}},
    {"name": "orq_abort", "description": "Stop a run and every process it started.",
     "inputSchema": {"type": "object", "properties": {"run_id": {"type": "string"}}, "required": ["run_id"]}},
    {"name": "orq_report", "description": "The Markdown report of a run.",
     "inputSchema": {"type": "object", "properties": {"run_id": {"type": "string"}}, "required": ["run_id"]}},
    {"name": "orq_doctor", "description": "Check tools, models, sandbox and free memory. With a plan, also that"
                                          " its gate and acceptance programs are found inside the sandbox.",
     "inputSchema": {"type": "object", "properties": {
         "plan": {"type": "string", "description": "absolute path of a plan file (optional)"},
         "repo": {"type": "string", "description": "absolute path of the repository (with plan)"}}}},
]


def call(cfg: dict, config_path: str | None, name: str, args: dict) -> str:
    if name == "orq_run_start":
        for key in ("plan", "repo"):
            if not Path(args[key]).is_absolute():
                raise ValueError(f"{key} must be an absolute path")
        return json.dumps({"run_id": cli.start_run(cfg, args["plan"], args["repo"], True, config_path)})
    if name == "orq_status":
        return json.dumps(cli.status(cfg, args.get("run_id")))
    if name in ("orq_approve", "orq_reject"):
        verdict = "approved" if name == "orq_approve" else "rejected"
        return json.dumps(cli.decide(cfg, args["run_id"], args["task"], verdict,
                                     args.get("note", ""), via="mcp"))
    if name == "orq_abort":
        return json.dumps(cli.abort(cfg, args["run_id"]))
    if name == "orq_report":
        r = cli._state(cfg).run(args["run_id"])
        return (r or {}).get("report") or "no report yet"
    if name == "orq_doctor":
        for key in ("plan", "repo"):
            if args.get(key) and not Path(args[key]).is_absolute():
                raise ValueError(f"{key} must be an absolute path")
        return json.dumps(cli.doctor(cfg, args.get("plan"), args.get("repo") or "."))
    raise ValueError(f"unknown tool {name}")


def handle(cfg: dict, config_path: str | None, msg: dict) -> dict | None:
    mid, method = msg.get("id"), msg.get("method")
    if mid is None:                       # notification (e.g. notifications/initialized): no answer
        return None
    try:
        if method == "initialize":
            result = {"protocolVersion": PROTOCOL, "capabilities": {"tools": {}},
                      "serverInfo": {"name": "orq", "version": __version__}}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            p = msg.get("params") or {}
            try:
                text, err = call(cfg, config_path, p.get("name"), p.get("arguments") or {}), False
            except (ValueError, KeyError, SystemExit) as e:
                text, err = f"error: {e}", True
            result = {"content": [{"type": "text", "text": text}], "isError": err}
        elif method == "ping":
            result = {}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"unknown method {method}"}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    except Exception as e:  # never crash the server on one bad request
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)[:500]}}


def serve(cfg: dict, config_path: str | None = None) -> None:
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        out = handle(cfg, config_path, msg)
        if out is not None:
            sys.stdout.write(json.dumps(out) + "\n")
            sys.stdout.flush()
