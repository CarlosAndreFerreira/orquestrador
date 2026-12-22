"""Pi coding agent adapter for local (Ollama) executors.

Each round runs `pi -p --mode json` in an isolated config directory (`PI_CODING_AGENT_DIR`) with no host
sessions, extensions, skills, context files or MCP servers, inside the bwrap sandbox. The stream supervisor
reads Pi's NDJSON events to enforce loop, idleness, first-edit and stall limits cleanly.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from orq import sandbox, stream
from orq.opencode import LoopDetector, Round


def write_models_config(
    cfg_dir: Path,
    model: str,
    context_limit: int = 131072,
    output_limit: int = 16384,
    ollama_url: str = "http://127.0.0.1:11434",
) -> Path:
    """Write an isolated models.json pointing Pi at local Ollama without touching ~/.pi."""
    cfg_dir = Path(cfg_dir)
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg = {
        "providers": {
            "ollama": {
                "baseUrl": f"{ollama_url.rstrip('/')}/v1",
                "api": "openai-completions",
                "apiKey": "ollama",
                "compat": {"supportsDeveloperRole": False, "supportsReasoningEffort": False},
                "models": [
                    {
                        "id": model,
                        "reasoning": True,
                        "contextWindow": int(context_limit),
                        "maxTokens": int(output_limit),
                        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
                    }
                ],
            }
        }
    }
    out = cfg_dir / "models.json"
    out.write_text(json.dumps(cfg, indent=1))
    return out


def pi_ro_paths(pi_bin: str | None = None) -> tuple[Path, ...]:
    """Return any $HOME-scoped prefix (e.g. ~/.npm-global) needed to execute `pi` under --tmpfs $HOME."""
    found = pi_bin or shutil.which("pi")
    if not found:
        return ()
    home = Path.home().resolve()
    paths: list[Path] = []
    for candidate in (Path(found), Path(found).resolve()):
        for root in (Path.home(), home):
            try:
                rel = candidate.relative_to(root)
            except ValueError:
                continue
            if rel.parts:
                top = root / rel.parts[0]
                if top not in paths:
                    paths.append(top)
    return tuple(paths)


def clean_env(cfg_dir: Path) -> dict[str, str]:
    """Build an isolated subprocess environment without outbound proxy interference on 127.0.0.1."""
    env = dict(os.environ)
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        env.pop(k, None)
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    env["PI_CODING_AGENT_DIR"] = str(Path(cfg_dir).resolve())
    env["PI_TELEMETRY"] = "0"
    env["PI_OFFLINE"] = "1"
    return env


def parse_usage(log_path: Path) -> dict[str, int]:
    """Sum input, output and cacheRead tokens from Pi's NDJSON message_end events."""
    inp = out = cache = 0
    if not log_path.exists():
        return {"input": 0, "output": 0, "cache_read": 0}
    for line in log_path.read_text(errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict) or ev.get("type") != "message_end":
            continue
        msg = ev.get("message") or {}
        if msg.get("role") != "assistant":
            continue
        usage = msg.get("usage") or {}
        inp += int(usage.get("input") or 0)
        out += int(usage.get("output") or 0)
        cache += int(usage.get("cacheRead") or 0)
    return {"input": inp, "output": out, "cache_read": cache}


def run_round(
    cfg_root: Path,
    model: str,
    cwd: Path,
    prompt: str,
    title: str,
    timeout: float,
    detector: LoopDetector | None = None,
    stall_s: float = 600,
    context_limit: int = 131072,
    output_limit: int = 16384,
    ollama_url: str = "http://127.0.0.1:11434",
    sandboxed: bool = True,
    poll_s: float = 5,
    quiet_for: float = 5,
    quiet_max: float = 60,
) -> Round:
    """Run one isolated Pi coding round inside bwrap and return the Round contract."""
    cfg_dir = Path(cfg_root).resolve() / "pi"
    write_models_config(cfg_dir, model, context_limit=context_limit, output_limit=output_limit, ollama_url=ollama_url)
    cmd = [
        "pi", "-p", "--mode", "json", "--no-session", "--no-context-files", "--no-extensions",
        "--no-mcp", "--no-skills", "--no-prompt-templates", "--no-themes", "--offline",
        "--provider", "ollama", "--model", model, prompt,
    ]
    if sandboxed:
        cmd = sandbox.wrap(cmd, rw=(cwd, cfg_dir), ro=pi_ro_paths(), gate=sandbox.agent_gate(model=ollama_url))
    log_path = cwd.parent / f"{cwd.name}.{title}.ndjson"
    sr = stream.run_supervised(
        cmd, cwd, cwd, log_path, timeout, detector=detector, stall_s=stall_s,
        env=clean_env(cfg_dir), poll_s=poll_s, quiet_for=quiet_for, quiet_max=quiet_max,
    )
    notes: list[str] = []
    if sr.stderr.strip() and sr.status != "exit:0":
        notes.append(f"stderr: {sr.stderr.strip()[-400:]}")
    if not sr.quiet:
        notes.append("workspace still changing after the stop sequence")
    return Round(
        title=title,
        model=model,
        status=sr.status,
        seconds=sr.seconds,
        tokens=parse_usage(log_path),
        quiet=sr.quiet,
        group_left=sr.group_left,
        notes=notes,
    )
