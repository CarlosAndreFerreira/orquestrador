"""Claude Code and Antigravity CLI adapters: executor, advisor (a short hint) and reviewer (a verdict).

Cost and safety rules (measured 2026-12-01):
- `--strict-mcp-config` with an empty MCP config cuts a Claude call from ~110k to ~6k context tokens.
- Advisors and reviewers run read-only (plan mode): the diff and errors are in the prompt, and they may read
  the repository for more context. OpenRouter advisors get no tools at all.
- Every call runs in the sandbox (only the worktree and the CLI's own config are visible) and in its own
  process group with a timeout.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path

from orq import proc, sandbox, stream
from orq.opencode import LoopDetector

AGY = os.environ.get("ORQ_AGY", str(Path.home() / ".gemini/bin/agy"))
NO_MCP = ["--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']

VERDICT_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["APPROVE", "SUSPECT"]},
        "reasons": {"type": "array", "items": {"type": "string"}},
        "probe": {"type": ["string", "null"],
                  "description": "For SUSPECT only: a short shell command that FAILS on the defect, or null"},
        "test_changes": {"type": ["string", "null"], "enum": ["required_by_task", "judgement", "weakened", None],
                         "description": "Only when the prompt lists changed existing tests: their class, else null"},
    },
    "required": ["verdict", "reasons", "probe"],
}
# The hidden acceptance tests are the only ground truth orq has, and nothing checked them but the run on the
# base commit. Deliberately narrow: an LLM asked to improve tests flags correct ones (systematic overcorrection,
# arXiv 2603.00539), so INVALID is reserved for a contradiction, an impossibility or a test that checks nothing.
ACCEPTANCE_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["VALID", "INVALID"]},
        "reasons": {"type": "array", "items": {"type": "string"},
                    "description": "For INVALID: one line per test at fault, naming it"},
    },
    "required": ["verdict", "reasons"],
}
HINT_SCHEMA = {
    "type": "object",
    "properties": {"hint": {"type": "string", "description": "At most 8 lines: what is wrong and what to do"},
                   "restart": {"type": "boolean", "description": "true if the approach is wrong and the work "
                                                                 "should start again from the base commit"},
                   "cause": {"type": "string", "enum": ["code", "test", "spec", "unclear"],
                             "description": "where the problem is: the code, an existing test that the task "
                                            "supersedes, the task itself, or unclear"}},
    "required": ["hint", "restart"],
}


@dataclass
class CloudResult:
    ok: bool
    data: dict | None
    text: str
    seconds: float
    tokens_in: int = 0
    tokens_out: int = 0
    error: str = ""
    status: str = ""          # streaming executors: "exit:<code>", "timeout" or "stopped:<reason>"
    calls: int = 0            # tool calls seen in the stream
    safe: bool = True         # streaming executors: nothing of the run can still change the worktree
    cache_read: int = 0       # the part of tokens_in read from the prompt cache (billed at a fraction)
    log: str = ""             # streaming executors: the raw NDJSON log


def unavailable(error: str) -> bool:
    """Errors that mean "this agent cannot answer now" (quota, rate limit, login), not "bad answer"."""
    e = error.lower()
    return any(k in e for k in ("quota", "rate limit", "429", "not logged in", "resets in", "overloaded",
                                "credits exhausted", "not set", "unreachable", "cannot run ",
                                "no such file", "not found"))


def _claude_env() -> dict:
    env = dict(os.environ)
    env.pop("CLAUDECODE", None)              # allow a nested `claude -p` when orq is started from Claude Code
    env.pop("CLAUDE_CODE_ENTRYPOINT", None)
    return env


def _claude(sandboxed: bool) -> tuple[str, tuple[Path, ...]]:
    return sandbox.program("claude") if sandboxed else ("claude", ())


def claude_starts(sandboxed: bool = True) -> bool | str:
    """Whether `claude` starts the way orq starts it, or why not. No model call. On PATH is not enough: on
    2026-12-21 it moved from /usr/bin to ~/.local/bin, which the sandbox did not show, and doctor still said true."""
    claude, ro = _claude(sandboxed)
    home = Path.home()
    r = proc.run(_wrap([claude, "--version"], rw=(home / ".claude",), ro=ro, sandboxed=sandboxed), timeout=30,
                 env=_claude_env())
    if r.ok:
        return True
    where = " inside the sandbox" if sandboxed else ""
    return f"does not start{where} ({r.status}): {r.output.strip()[-300:]}"


# What each CLI reaches with sandbox.network = "model": its API and its login, found by reading what the relay refused
# (2026-12-22). The rest (telemetry, updates, MCP servers, avatars) fails and does no harm.
CLAUDE_HOSTS = ("api.anthropic.com", "platform.claude.com")
AGY_HOSTS = ("daily-cloudcode-pa.googleapis.com", "oauth2.googleapis.com", "www.googleapis.com")
AGY_BUS = ("org.freedesktop.secrets",)       # agy keeps its login in the desktop keyring


def _no_web_tools() -> list[str]:
    """WebSearch runs on Anthropic's side, so the relay cannot see it: with a closed network, take it away."""
    return ["--disallowedTools", "WebSearch", "WebFetch"] if sandbox.EXTRA["network"] == "model" else []


# The CLIs keep the conversations of every project in the directory that also holds their login. An agent works for one
# project: it gets an empty directory in their place. The call's own conversation is kept in TRANSCRIPTS, which the
# engine sets to a directory of the run: it is the only record of the commands an advisor or a reviewer ran.
TRANSCRIPTS: Path | None = None
CLAUDE_PRIVATE = ("projects", "file-history", "paste-cache", "shell-snapshots", "child-logs", "backups", "sessions",
                  "history.jsonl")
AGY_PRIVATE = ("brain", "conversations", "knowledge", "scratch")


def _private(agent: str) -> tuple[Path, ...]:
    home = Path.home()
    if agent == "claude":
        return tuple(home / ".claude" / n for n in CLAUDE_PRIVATE)
    return tuple(d / n for d in sorted((home / ".gemini").glob("antigravity*")) for n in AGY_PRIVATE)


def _wrap(cmd: list[str], rw: tuple, ro: tuple, sandboxed: bool, hosts: tuple = (), bus: tuple = ()) -> list[str]:
    if not sandboxed:
        return cmd
    agent = "agy" if cmd[0] == AGY else "claude"
    kept = [p for p in _private(agent) if p.name in ("projects", "conversations")]
    call = f"{time.strftime('%H%M%S')}.{agent}-{uuid.uuid4().hex[:6]}"
    instead = tuple((p, TRANSCRIPTS / call / p.parent.name.lstrip(".")) for p in kept) if TRANSCRIPTS else ()
    return sandbox.wrap(cmd, rw=rw, ro=ro, gate=sandbox.agent_gate(hosts=hosts, bus=bus), hide=_private(agent),
                        instead=instead)


def _parse(out: str, seconds: float) -> CloudResult:
    """The summary is the last JSON object in the output. stderr is merged here, and a CLI warning can come
    after it (agy prints "jetski: no output produced ..." when plan mode denies a tool), so scan back."""
    for line in reversed(out.strip().splitlines()):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict):
            return _from_summary(stream.final_result(d) or d, seconds)
    # The CLI never started: proc.run's or bwrap's own message. Report it, so that the agent counts as unavailable
    # and the next one is asked, instead of as an agent that gave a bad answer.
    first = (out.strip().splitlines() or [""])[0]
    error = first[:300] if first.startswith(("cannot run ", "bwrap: ")) else "output is not JSON"
    return CloudResult(False, None, out[-2000:], seconds, error=error)


def _from_summary(d: dict, seconds: float) -> CloudResult:
    usage = d.get("usage") or {}
    data = d.get("structured_output")
    if d.get("is_error"):
        err = str(d.get("result") or "error")
    elif d.get("status", "SUCCESS") != "SUCCESS":          # agy: the reason is in "error" (e.g. quota reached)
        err = str(d.get("error") or d.get("status"))
    elif "json_schema" in d and d.get("structured_output") is None:
        denied = ", ".join(a.get("display_name", a.get("action", "?")) for a in d.get("denied_actions") or [])
        err = f"no structured output{f' (denied actions: {denied})' if denied else ''}"
    else:
        err = ""
    tin, tout, cached = _tokens(usage)
    return CloudResult(not err, data, str(d.get("result") or d.get("response") or ""), seconds, tin, tout, err,
                       cache_read=cached)


def _tokens(usage: dict) -> tuple[int, int, int]:
    """(all input, output, cache reads) from a Claude or agy `usage`. Input counts cache reads and writes."""
    cached = int(usage.get("cache_read_input_tokens", 0) or 0)
    tin = int(usage.get("input_tokens", 0) or 0) + cached + int(usage.get("cache_creation_input_tokens", 0) or 0)
    return tin, int(usage.get("output_tokens", 0) or 0), cached


def claude_json(prompt: str, schema: dict, model: str, cwd: Path, timeout: float = 600,
                read_only_tools: bool = False, sandboxed: bool = True, effort: str = "") -> CloudResult:
    claude, claude_ro = _claude(sandboxed)
    cmd = [claude, "-p", prompt, "--model", model, "--output-format", "json", "--json-schema", json.dumps(schema),
           *NO_MCP]
    cmd += ["--permission-mode", "plan"] if read_only_tools else ["--tools", ""]
    cmd += ["--effort", effort] if effort else []
    # Advisors and reviewers get all context in the prompt, so they need no customization. --safe-mode skips
    # CLAUDE.md, skills, plugins and hooks: project hooks otherwise run even in -p (checked 2026-12-03), and this
    # process can write to ~/.claude.
    cmd += ["--safe-mode", *_no_web_tools()]
    home = Path.home()
    r = proc.run(_wrap(cmd, rw=(home / ".claude", home / ".claude.json"), ro=(cwd, *claude_ro), sandboxed=sandboxed,
                       hosts=CLAUDE_HOSTS),
                 cwd=cwd, timeout=timeout, env=_claude_env())
    if r.status == "timeout":
        return CloudResult(False, None, "", r.seconds, error="timeout")
    return _parse(r.output, r.seconds)


def _supervised(agent: str, cmd: list[str], worktree: Path, timeout: float, supervisor: dict | None,
                env: dict | None = None) -> CloudResult:
    """Run a cloud executor with stream-json and the same loop/idle rules as a local round (see stream.py)."""
    sup = supervisor or {}
    det = LoopDetector(sup.get("loop_repeat", 3), sup.get("idle_s", 240))
    log = worktree.parent / f"{worktree.name}.{agent}-{time.strftime('%H%M%S')}.ndjson"
    r = stream.run_supervised(cmd, worktree, worktree, log, timeout, det, stall_s=sup.get("stall_s", 600), env=env,
                              poll_s=sup.get("poll_s", 10))
    if r.result:
        res = _from_summary(r.result, r.seconds)
    else:
        # Stopped before the summary: the tokens are still spent. Count them from the messages in the log.
        tin, tout, cached = _tokens(stream.usage_from_log(log))
        res = CloudResult(False, None, "", r.seconds, tin, tout, cache_read=cached,
                          error=(r.stderr.strip().splitlines() or ["no result event"])[-1][:300])
    res.status, res.calls, res.safe, res.log = r.status, len(r.calls), r.safe, str(log)
    if r.status == "timeout" or r.status.startswith("stopped:"):
        res.ok, res.error = False, r.status
    return res


def claude_execute(prompt: str, model: str, worktree: Path, timeout: float = 1200, sandboxed: bool = True,
                   supervisor: dict | None = None) -> CloudResult:
    """Claude as an executor: may edit the worktree and run commands, inside the sandbox only."""
    claude, claude_ro = _claude(sandboxed)
    cmd = [claude, "-p", prompt, "--model", model, "--output-format", "stream-json", "--verbose", *NO_MCP,
           "--permission-mode", "acceptEdits", "--allowedTools", "Bash", "Edit", "Write", "Read", "Glob", "Grep",
           *_no_web_tools()]
    home = Path.home()
    return _supervised("claude", _wrap(cmd, rw=(worktree, home / ".claude", home / ".claude.json"), ro=claude_ro,
                                       sandboxed=sandboxed, hosts=CLAUDE_HOSTS), worktree, timeout, supervisor,
                       env=_claude_env())


def agy_json(prompt: str, schema: dict, cwd: Path, timeout: float = 900, sandboxed: bool = True,
             model: str = "", effort: str = "") -> CloudResult:
    """Antigravity in plan mode (read-only) with structured output."""
    cmd = [AGY, "-p", prompt, "--mode", "plan", "--output-format", "json", "--json-schema", json.dumps(schema)]
    cmd += ["--model", model] if model else []
    cmd += ["--effort", effort] if effort else []
    home = Path.home()
    r = proc.run(_wrap(cmd, rw=(home / ".gemini",), ro=(cwd,), sandboxed=sandboxed, hosts=AGY_HOSTS, bus=AGY_BUS),
                 cwd=cwd, timeout=timeout)
    if r.status == "timeout":
        return CloudResult(False, None, "", r.seconds, error="timeout")
    return _parse(r.output, r.seconds)


def agy_execute(prompt: str, worktree: Path, timeout: float = 1200, sandboxed: bool = True,
                model: str = "", supervisor: dict | None = None) -> CloudResult:
    cmd = [AGY, "-p", prompt, "--mode", "accept-edits", "--output-format", "stream-json"]
    cmd += ["--model", model] if model else []
    home = Path.home()
    return _supervised("agy", _wrap(cmd, rw=(worktree, home / ".gemini"), ro=(), sandboxed=sandboxed, hosts=AGY_HOSTS,
                                    bus=AGY_BUS), worktree, timeout, supervisor)


OPENROUTER = "https://openrouter.ai/api/v1"
_models_cache: dict = {"at": 0.0, "ids": set()}


def openrouter_models() -> set[str]:
    """Ids of the models OpenRouter offers now (public list, cached 1 h)."""
    if time.time() - _models_cache["at"] > 3600:
        with urllib.request.urlopen(f"{OPENROUTER}/models", timeout=30) as r:
            _models_cache["ids"] = {m["id"] for m in json.loads(r.read())["data"]}
            _models_cache["at"] = time.time()
    return _models_cache["ids"]


def openrouter_pick(preference: list[str]) -> str | None:
    """The first model of the ranked preference list that OpenRouter offers now."""
    available = openrouter_models()
    return next((m for m in preference if m in available), None)


def _key_file() -> str | None:
    """~/.config/orq/openrouter.key, accepted only when no other user can read it (mode 600)."""
    p = Path.home() / ".config/orq/openrouter.key"
    try:
        if p.stat().st_mode & 0o077:
            return None
        return p.read_text().strip() or None
    except OSError:
        return None


def openrouter_json(prompt: str, schema: dict, model: str, timeout: float = 300, max_tokens: int = 4000) -> CloudResult:
    """OpenRouter chat completion with a JSON schema. No tools: everything is in the prompt.
    The API key comes from OPENROUTER_API_KEY; it is never logged."""
    key = os.environ.get("OPENROUTER_API_KEY") or _key_file()
    if not key:
        return CloudResult(False, None, "", 0, error="OPENROUTER_API_KEY is not set (nor ~/.config/orq/openrouter.key)")
    body = {"model": model, "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "answer", "strict": True, "schema": schema}}}
    req = urllib.request.Request(f"{OPENROUTER}/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                          "X-Title": "orq"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read())
    except urllib.error.HTTPError as e:
        msg = e.read().decode("utf-8", "replace")[:300]
        kind = {402: "credits exhausted", 429: "rate limit"}.get(e.code, f"HTTP {e.code}")
        return CloudResult(False, None, "", round(time.time() - t0, 1), error=f"openrouter {kind}: {msg}")
    except (urllib.error.URLError, TimeoutError) as e:
        return CloudResult(False, None, "", round(time.time() - t0, 1), error=f"openrouter unreachable: {e}")
    secs = round(time.time() - t0, 1)
    usage = d.get("usage") or {}
    if d.get("error"):
        return CloudResult(False, None, "", secs, error=f"openrouter: {str(d['error'])[:300]}")
    try:
        text = d["choices"][0]["message"]["content"] or ""
        data = json.loads(text)
    except (KeyError, IndexError, ValueError):
        return CloudResult(False, None, str(d)[:500], secs, int(usage.get("prompt_tokens", 0)),
                           int(usage.get("completion_tokens", 0)), error="openrouter: no JSON answer")
    return CloudResult(True, data, text, secs, int(usage.get("prompt_tokens", 0)),
                       int(usage.get("completion_tokens", 0)))


def ask_json(agent: str, prompt: str, schema: dict, model: str, cwd: Path, read_only_tools: bool,
             sandboxed: bool = True, effort: str = "") -> CloudResult:
    """effort ("" = the CLI's default) goes to claude and agy as --effort; config.validate refuses it for
    OpenRouter."""
    if agent == "claude":
        return claude_json(prompt, schema, model or "sonnet", cwd, read_only_tools=read_only_tools, sandboxed=sandboxed,
                           effort=effort)
    if agent == "openrouter":
        return openrouter_json(prompt, schema, model)
    return agy_json(prompt, schema, cwd, sandboxed=sandboxed, model=model, effort=effort)


def execute(agent: str, prompt: str, model: str, worktree: Path, sandboxed: bool = True,
            supervisor: dict | None = None) -> CloudResult:
    if agent == "claude":
        return claude_execute(prompt, model or "sonnet", worktree, sandboxed=sandboxed, supervisor=supervisor)
    return agy_execute(prompt, worktree, sandboxed=sandboxed, model=model, supervisor=supervisor)
