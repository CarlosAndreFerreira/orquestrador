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
        # F3/F4 (2026-12-06): Pi matched OpenCode's pass rate at ~3x lower median wall time (165.8 s vs 488.8 s
        # across 8 qwen4 runs; 4/4 vs 3/4 on kat-coder) and reached 12/12 (pass^3 = 4/4) + 3/3 held-out on qwen4.
        "harness": "pi",
        # The user's choice (2026-12-05, after F2 in ~/AI_PROJECTS/aqp-results/f2-2026-12-05): qwen4 and kat-coder
        # both passed 4/4 real financas-at tasks in one round (median 333 s against 313 s); in F1 qwen4 passed 2/2
        # where kat-coder had a false "done". The F2 rule alone would have kept kat-coder.
        "primary": "qwen4:35b-a3b",
        # kat-coder is the same family as qwen4 (Qwen), so its failures are more correlated with the primary's;
        # gemma4 (Google) comes after it as the different-family attempt. inkling was F1's pick for the backup.
        "backup": "kat-coder:35b",
        "backup2": "gemma4:26b-a4b",
        # qwen4 reasons longer: it hit 600 s on a small F1 task; its longest F2 round was 470 s.
        "round_timeout": 900,
        # Passed into the isolated harness config per model (prevents output truncation). context_limit is an upper
        # limit: a model that Ollama loads with less gets the real value (engine.real_context).
        "context_limit": 131072,
        "output_limit": 16384,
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
        {"kind": "local", "model": "backup2", "rounds": 1, "fresh": True},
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
        # The user's choice (2026-12-05): Chinese flagship models, in this order. Each one answered a live
        # HINT_SCHEMA call with structured output. Not qwen: that is the executors' family. Checked against
        # OpenRouter's live model list at call time; the first one offered is used.
        "preference": ["deepseek/deepseek-v4-pro-0813", "moonshotai/kimi-k3.1-pro", "z-ai/glm-5.4",
                       "deepseek/deepseek-v4-pro"],
        "max_tokens": 4000,
    },
    "review": {
        "when": "high_risk",             # always | high_risk | never
        # With "high_risk": also review a task that has no hidden acceptance tests, whatever its risk. Its gate
        # is then the only check, and a weak gate passes wrong code silently (F5, 2026-12-09: 11 of 38 wrong
        # patches, every one rated low risk, none reviewed). false keeps the earlier behaviour.
        "require_without_acceptance": True,
        # The second control on the hidden tests (PLANO.md 3.2): a model of another family than the local
        # executor reads them against the requirement before the first round. "warn" records the verdict in the
        # task and the report and runs anyway; "block" stops an INVALID task as needs_human before it spends a
        # round; "never" does not ask. Default "warn": the verdict is unproven, so it informs a person instead
        # of deciding. It sends the hidden tests to that reviewer's provider (see Security in the README).
        "acceptance": "warn",           # warn | block | never
        # Seconds a reviewer's probe may take. A probe is usually one test command, but on a large compiled
        # project building the test binary alone can take longer than this, and a probe that does not finish
        # proves nothing: the task then goes to a person, it is not rejected.
        "probe_timeout": 120,
        "models": {"agy": "gemini-4-neon-medium", "claude": "opus"},   # stage 1 reviewer model per agent
        "max_lines": 300,                # more changed lines than this = high risk
        "retry_rejected": 1,             # a rejection confirmed by its probe goes back to the executor this often
        "risk_paths": ["auth", "security", "crypto", "migration", ".github/workflows", "Dockerfile",
                       "requirements", "package.json", "pyproject.toml", "setup.py", "Cargo.toml", "go.mod"],
        "protected": ["tests/", "test/", "gate.json"],   # existing files here must not change
        # Agent configuration that Claude Code, Antigravity, OpenCode and Codex load from the working directory.
        # An executor must not create, edit or delete any of it: the next agent in the same clone (advisor,
        # reviewer, cloud rung) would read it as project instructions, and Claude runs project hooks even in -p.
        # A directory entry ends with "/"; a file entry matches that file name in any directory.
        "harness_paths": [".claude/", "CLAUDE.md", "CLAUDE.local.md", ".agents/", "AGENTS.md", "GEMINI.md",
                          ".gemini/", ".pi/", "opencode.json", "opencode.jsonc", ".opencode/", ".codex/",
                          ".mcp.json", ".cursor/", ".cursorrules"],
    },
    # Family = the company that trained the model: agy runs Google models, so it must never review gemma's work.
    "families": {
        "kat-coder": "qwen", "qwen": "qwen", "gemma": "google", "gemini": "google", "claude": "anthropic",
        "agy": "google", "nemotron": "nvidia", "inkling": "inkling",   # inkling: assumed own family (F1)
        "anthropic/": "anthropic", "openai/": "openai", "google/": "google", "qwen/": "qwen",
        "deepseek/": "deepseek", "moonshotai/": "moonshot", "z-ai/": "zhipu",
    },
    # OpenRouter is paid per token, so it gets the tightest daily limit.
    "budget": {"claude_calls_per_day": 20, "agy_calls_per_day": 30, "openrouter_calls_per_day": 10},
    "memory": {"reserve_gib": 16, "max_parallel": 2, "release_after_run": True, "wait_s": 1800},
    # tasks: independent tasks of a plan run at the same time (1 = one after another). At most
    # memory.max_parallel, and only with the sandbox on. Each running task gets its own "lane" for its whole life:
    # every variable in lane_env (a build directory) gets "-lane<k>" appended for lanes after the first, so two
    # tasks never share a build directory (cargo can then test stale builds). New lane directories start as a
    # reflink copy of the first one where the file system allows it, else empty (a cold build).
    "parallel": {"tasks": 1, "lane_env": ["CARGO_TARGET_DIR"]},
    # stall_s: stream-json executors (pi, claude, agy): stop when the CLI sends no event for this long.
    # first_edit_s: stop a round if no file changes within N s (0 = disabled).
    "supervisor": {"loop_repeat": 3, "idle_s": 240, "first_edit_s": 420, "stall_s": 600},
    # plan: warn when a task names a file longer than this without an anchor (file:LINE or file::symbol). On
    # real tasks (2026-12-01..07) the failures clustered in tasks naming files of 3,000+ lines, and in one of them
    # the executor spent three 900 s rounds reading such a file without an edit. A warning, not a rule.
    "plan": {"max_file_lines": 2000},
    # ro/rw: extra paths visible in the sandbox (toolchains, a shared build cache). env: extra variables.
    # pass_env: names of variables of orq's own environment that checks and probes may see. They start from an
    # empty environment (PATH, the locale and a few others aside), so nothing exported for an agent reaches them.
    # acceptance_rw: directories only the hidden tests see, for example their own build directory. Agents, the gate and
    # probes do not see them.
    # mask: files and directories to hide from agents inside what ro/rw show. A path that does not exist is an error,
    # because a mask with a typing error would hide nothing and say nothing. For a benchmark: later
    # releases of the project under test in ~/.cargo/registry, which hold the fix.
    # network: what the AGENTS reach (checks and probes have no network in either mode).
    #   "open"   the machine's network. Real tasks may need a dependency, a document or an API.
    #   "model"  only the agent's model: Ollama's inference paths, or the API of the cloud CLI. For benchmarks on
    #            public repositories, where the agent could download the fix (F5's erratum, 2026-12-21).
    "sandbox": {"enabled": True, "ro": [], "rw": [], "env": {}, "pass_env": [], "network": "open",
                "mask": [], "acceptance_rw": []},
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


HARNESSES = ("pi", "opencode")
EFFORTS = ("", "low", "medium", "high", "xhigh", "max")


def _check_effort(entry: dict) -> None:
    effort = entry.get("effort", "")
    if effort not in EFFORTS:
        raise ValueError(f"effort must be one of {', '.join(EFFORTS[1:])}: {entry}")
    if effort and entry.get("agent") == "openrouter":
        raise ValueError(f"effort is not supported for openrouter advisors: {entry}")


def validate(cfg: dict) -> None:
    ex = cfg["executor"]
    if ex.get("harness", "pi") not in HARNESSES:
        raise ValueError(f"executor.harness must be one of {', '.join(HARNESSES)}: {ex.get('harness')!r}")
    if not ex.get("primary") or not ex.get("backup"):
        raise ValueError("executor.primary and executor.backup are required")
    if ex["primary"] == ex["backup"]:
        raise ValueError("executor.backup must differ from executor.primary")
    if ex.get("backup2") and ex["backup2"] in (ex["primary"], ex["backup"]):
        raise ValueError("executor.backup2 must differ from executor.primary and executor.backup")
    if cfg["supervisor"].get("first_edit_s", 0) < 0:
        raise ValueError("supervisor.first_edit_s must be 0 or more")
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
    if cfg["review"].get("acceptance", "warn") not in ("warn", "block", "never"):
        raise ValueError("review.acceptance must be warn, block or never")
    if cfg["memory"]["max_parallel"] < 1:
        raise ValueError("memory.max_parallel must be 1 or more")
    if cfg["parallel"]["tasks"] < 1:
        raise ValueError("parallel.tasks must be 1 or more")
    pass_env = cfg["sandbox"].get("pass_env", [])
    if not isinstance(pass_env, list) or not all(isinstance(n, str) and n for n in pass_env):
        raise ValueError("sandbox.pass_env must be a list of variable names")
    for key in ("mask", "acceptance_rw"):
        paths = cfg["sandbox"].get(key, [])
        if not isinstance(paths, list) or not all(isinstance(p, str) and p.startswith(("/", "~/")) for p in paths):
            raise ValueError(f"sandbox.{key} must be a list of absolute paths")
    for p in cfg["sandbox"].get("mask", []):
        if not Path(p).expanduser().exists():
            raise ValueError(f"sandbox.mask: {p} does not exist, so it would hide nothing")
    net = cfg["sandbox"].get("network", "open")
    if net not in ("open", "model"):
        raise ValueError(f'sandbox.network must be "open" or "model": {net!r}')
    if net == "model" and not cfg["sandbox"]["enabled"]:
        raise ValueError('sandbox.network = "model" needs the sandbox (sandbox.enabled = true)')
    if net == "model" and cfg["executor"].get("harness", "pi") != "pi":
        raise ValueError('sandbox.network = "model" works only with executor.harness = "pi": orq drives OpenCode '
                         "through a port that a closed sandbox does not have")
    if net == "model" and any(s.get("agent") == "agy" for s in cfg["ladder"]):
        raise ValueError('sandbox.network = "model" does not allow agy in the ladder: its web search runs at Google')
    if cfg["parallel"]["tasks"] > 1 and not cfg["sandbox"]["enabled"]:
        raise ValueError("parallel.tasks > 1 needs the sandbox: build lanes are set through it")


def load(path: str | None = None) -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    for p in (Path("~/.config/orq/orq.toml").expanduser(), Path(path).expanduser() if path else None):
        if p and p.exists():
            with open(p, "rb") as f:
                cfg = _merge(cfg, tomllib.load(f))
    validate(cfg)
    cfg["paths"]["state"] = str(Path(cfg["paths"]["state"]).expanduser())
    return cfg
