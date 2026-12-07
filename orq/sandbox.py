"""bubblewrap wrapper. Agents see the system read-only, an empty HOME and /tmp, and only the paths we bind.

The network stays: Ollama is on 127.0.0.1 and cloud CLIs need their APIs. This is a containment layer for
files (other projects, ~/.ssh, hidden acceptance tests), not a network firewall.
"""
from __future__ import annotations

import shutil
import threading
from contextlib import contextmanager
from pathlib import Path

# Set once from the config by the engine/CLI: toolchains the agents and checks need (e.g. ~/.cargo, ~/.rustup
# read-only, a shared build cache read-write) and environment variables (e.g. CARGO_NET_OFFLINE=true).
EXTRA = {"ro": (), "rw": (), "env": {}}
# Per thread: the build lane of the task this thread runs (parallel tasks), on top of EXTRA.
_LANE = threading.local()


@contextmanager
def lane(env: dict[str, str], rw: tuple = ()):
    """Inside this block, sandboxed commands of this thread get these variables (replacing EXTRA's) and binds."""
    old = getattr(_LANE, "v", None)
    _LANE.v = (dict(env), tuple(rw))
    try:
        yield
    finally:
        _LANE.v = old


def configure(cfg_sandbox: dict) -> None:
    EXTRA["ro"] = tuple(Path(p).expanduser() for p in cfg_sandbox.get("ro", []))
    EXTRA["rw"] = tuple(Path(p).expanduser() for p in cfg_sandbox.get("rw", []))
    EXTRA["env"] = {k: str(Path(v).expanduser()) if str(v).startswith("~") else str(v)
                    for k, v in (cfg_sandbox.get("env") or {}).items()}


def available() -> bool:
    return shutil.which("bwrap") is not None


def wrap(cmd: list[str], rw: tuple = (), ro: tuple = (), no_network: bool = False) -> list[str]:
    if not available():
        raise RuntimeError("bubblewrap (bwrap) is required for sandboxed agents; install it or set sandbox=false")
    home = Path.home()
    args = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
            "--tmpfs", str(home), "--tmpfs", "/tmp", "--die-with-parent", "--new-session"]
    if no_network:
        args.append("--unshare-net")
    for p in (*ro, *EXTRA["ro"]):
        p = Path(p).expanduser()
        if p.exists():
            args += ["--ro-bind", str(p), str(p)]
    lane_env, lane_rw = getattr(_LANE, "v", None) or ({}, ())
    for p in (*rw, *EXTRA["rw"], *lane_rw):
        p = Path(p).expanduser()
        if not p.exists():
            if p.suffix:          # a file such as ~/.claude.json: bind only if it exists
                continue
            p.mkdir(parents=True, exist_ok=True)
        args += ["--bind", str(p), str(p)]
    for k, v in (EXTRA["env"] | lane_env).items():
        args += ["--setenv", k, v]
    return args + ["--setenv", "HOME", str(home), "--"] + list(cmd)
