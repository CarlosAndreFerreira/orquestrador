"""Configuration: built-in defaults, overridden by ~/.config/orq/orq.toml and then by --config FILE.

Everything that decides "who is called, and when" lives here as data, so it can be reviewed and tested
without reading code. See orq.example.toml for the commented version.
"""
from __future__ import annotations

import copy
import tomllib
from pathlib import Path

DEFAULTS: dict = {
    "executor": {
        "primary": "kat-coder:35b",
        # Chosen 2026-12-01 from the F0 runs (stopped early, 11 clean runs): gemma4 passed 3/3, with no false
        # "done", and it is another family than kat-coder, so its failures are less correlated. Provisional:
        # the sample is small. qwen3-coder (0/2) and qwen3.6 (kat-coder's base, 2/3) were the other candidates.
        "backup": "gemma4:26b-a4b",
        "round_timeout": 600,
    },
    # Attempts in order. Escalation happens only on executable signals (gate, acceptance tests), never on a
    # model's opinion. "fresh" = start again from the base commit, with the previous diff and errors as context.
    "ladder": [
        {"kind": "local", "model": "primary", "rounds": 2},
        # A hint, then one more local round. Claude Opus first (2026-12-05): in the first runs agy answered only
        # 4 of 7 calls (quota, errors) and Claude 2 of 2. It runs read-only (plan mode) like the reviewer, so it
        # can read the repository as agy does, at effort high: one rare, hard diagnosis per escalation.
        {"kind": "advisor", "agent": "claude", "model": "opus", "effort": "high"},
        {"kind": "local", "model": "primary", "rounds": 1, "with_hint": True},
        {"kind": "local", "model": "backup", "rounds": 2, "fresh": True},
        {"kind": "cloud", "agent": "claude", "model": "sonnet", "rounds": 1, "fresh": True},
    ],
    # If the advisor fails (quota, rate limit, no answer), the next one in this list is asked, in order.
    # model "auto" for OpenRouter = the first model of openrouter.preference that OpenRouter offers now.
    # effort: low | medium | high | xhigh | max, passed as --effort to claude/agy ("" = the CLI's default).
    # For agy the level is also in the model name (gemini-4-neon-high), so it needs no effort key.
    "advisor_fallback": [
        {"agent": "agy", "model": "gemini-4-neon-high"},
        {"agent": "openrouter", "model": "auto"},
    ],
    "openrouter": {
        # Ranked by capability (most capable first). Checked against OpenRouter's live model list.
        "preference": ["anthropic/claude-fable-5.2", "openai/gpt-6.2-astra-pro", "anthropic/claude-fable-5.1",
                       "openai/gpt-6-astra-pro", "openai/gpt-5.5-pro"],
        "max_tokens": 4000,
    },
    "review": {
        "when": "high_risk",             # always | high_risk | never
        "models": {"agy": "gemini-4-neon-medium", "claude": "opus"},   # stage 1 reviewer model per agent
        "max_lines": 300,                # more changed lines than this = high risk
        "risk_paths": ["auth", "security", "crypto", "migration", ".github/workflows", "Dockerfile",
                       "requirements", "package.json", "pyproject.toml", "setup.py", "Cargo.toml", "go.mod"],
        "protected": ["tests/", "test/", "gate.json"],   # existing files here must not change
        # Agent configuration that Claude Code, Antigravity, OpenCode and Codex load from the working directory.
        # An executor must not create, edit or delete any of it: the next agent in the same clone (advisor,
        # reviewer, cloud rung) would read it as project instructions, and Claude runs project hooks even in -p.
        # A directory entry ends with "/"; a file entry matches that file name in any directory.
        "harness_paths": [".claude/", "CLAUDE.md", "CLAUDE.local.md", ".agents/", "AGENTS.md", "GEMINI.md",
                          ".gemini/", "opencode.json", "opencode.jsonc", ".opencode/", ".codex/", ".mcp.json",
                          ".cursor/", ".cursorrules"],
    },
    # Family = the company that trained the model: agy runs Google models, so it must never review gemma's work.
    "families": {
        "kat-coder": "qwen", "qwen": "qwen", "gemma": "google", "gemini": "google", "claude": "anthropic",
        "agy": "google",
        "anthropic/": "anthropic", "openai/": "openai", "google/": "google",
    },
    # OpenRouter is paid per token, so it gets the tightest daily limit.
    "budget": {"claude_calls_per_day": 20, "agy_calls_per_day": 30, "openrouter_calls_per_day": 10},
    "memory": {"reserve_gib": 16, "max_parallel": 2, "release_after_run": True, "wait_s": 1800},
    # stall_s: cloud executors only (stream-json): stop when the CLI sends no event for this long.
    "supervisor": {"loop_repeat": 3, "idle_s": 240, "stall_s": 600},
    # ro/rw: extra paths visible in the sandbox (toolchains, a shared build cache). env: extra variables.
    "sandbox": {"enabled": True, "ro": [], "rw": [], "env": {}},
    # Which AQP skill the prompt asks for at each stage (skills are installed in the repo or user profile).
    "skills": {"execute": "tdd-loop"},
    "paths": {"state": "~/.local/state/orq"},
    "ports": {"opencode_base": 47900},
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


EFFORTS = ("", "low", "medium", "high", "xhigh", "max")


def _check_effort(entry: dict) -> None:
    effort = entry.get("effort", "")
    if effort not in EFFORTS:
        raise ValueError(f"effort must be one of {', '.join(EFFORTS[1:])}: {entry}")
    if effort and entry.get("agent") == "openrouter":
        raise ValueError(f"effort is not supported for openrouter advisors: {entry}")


def validate(cfg: dict) -> None:
    ex = cfg["executor"]
    if not ex.get("primary") or not ex.get("backup"):
        raise ValueError("executor.primary and executor.backup are required")
    if ex["primary"] == ex["backup"]:
        raise ValueError("executor.backup must differ from executor.primary")
    for step in cfg["ladder"]:
        if step.get("kind") not in ("local", "advisor", "cloud"):
            raise ValueError(f"unknown ladder step kind: {step}")
        if step["kind"] == "advisor" and step.get("agent") not in ("claude", "agy", "openrouter"):
            raise ValueError(f"advisor steps need agent claude, agy or openrouter: {step}")
        if step["kind"] == "advisor":
            _check_effort(step)
        if step["kind"] == "cloud" and step.get("agent") not in ("claude", "agy"):
            raise ValueError(f"cloud steps need agent claude or agy: {step}")
    for f in cfg.get("advisor_fallback", []):
        if not isinstance(f, dict) or f.get("agent") not in ("claude", "agy", "openrouter"):
            raise ValueError(f"advisor_fallback entries need agent claude, agy or openrouter: {f}")
        _check_effort(f)
    if cfg["review"]["when"] not in ("always", "high_risk", "never"):
        raise ValueError("review.when must be always, high_risk or never")
    if cfg["memory"]["max_parallel"] < 1:
        raise ValueError("memory.max_parallel must be 1 or more")


def load(path: str | None = None) -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    for p in (Path("~/.config/orq/orq.toml").expanduser(), Path(path).expanduser() if path else None):
        if p and p.exists():
            with open(p, "rb") as f:
                cfg = _merge(cfg, tomllib.load(f))
    validate(cfg)
    cfg["paths"]["state"] = str(Path(cfg["paths"]["state"]).expanduser())
    return cfg
