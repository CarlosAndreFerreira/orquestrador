"""bubblewrap wrapper. Agents see the system read-only, an empty HOME and /tmp, and only the paths we bind.

The network stays: Ollama is on 127.0.0.1 and cloud CLIs need their APIs. This is a containment layer for
files (other projects, ~/.ssh, hidden acceptance tests), not a network firewall.

Processes: every sandbox has its own PID and IPC namespaces, so /proc shows only its own processes and a command
cannot read another process's environment or signal it.

Environment: checks and probes (`clean_env`) start from an empty environment and get only CLEAN_ENV, the names in
`sandbox.pass_env` and `sandbox.env`. They run commands a model wrote, and they need no credentials. Agents keep
the caller's environment: their CLIs need the provider settings, so a key exported for an agent is visible to the
commands that agent runs.
"""
from __future__ import annotations

import os
import shutil
import threading
from contextlib import contextmanager
from pathlib import Path

# Set once from the config by the engine/CLI: toolchains the agents and checks need (e.g. ~/.cargo, ~/.rustup
# read-only, a shared build cache read-write) and environment variables (e.g. CARGO_NET_OFFLINE=true).
EXTRA = {"ro": (), "rw": (), "env": {}, "pass_env": ()}
# What a check needs to find its tools and print text. Nothing here is a credential.
CLEAN_ENV = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ", "USER", "LOGNAME", "SHELL")
# Set once per run by the engine: the plan's hidden acceptance directories. HOME and /tmp are already empty in the
# sandbox; a directory anywhere else (/srv, /mnt, /opt, ...) would be readable through the read-only bind of /.
_HIDDEN: tuple[Path, ...] = ()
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
    EXTRA["pass_env"] = tuple(str(n) for n in cfg_sandbox.get("pass_env") or ())


def hide(paths) -> None:
    """Directories no sandboxed command may read (the hidden acceptance tests of the running plan)."""
    global _HIDDEN
    _HIDDEN = tuple(dict.fromkeys(Path(p).resolve() for p in paths if p))


def _already_empty(p: Path, home: Path) -> bool:
    return any(p == base or base in p.parents for base in (home.resolve(), Path("/tmp").resolve()))


def program(name: str) -> tuple[str, tuple[Path, ...]]:
    """(the program to start, the paths to bind read-only) for a CLI that may be installed in the home directory,
    which the sandbox empties. The official Claude installer puts a link in ~/.local/bin to a binary in
    ~/.local/share/claude/versions, and npm puts one in its prefix. Start the link's target and bind only the
    directory that holds it: the top directory (~/.local) also holds the desktop keyrings."""
    found = shutil.which(name)
    if not found:
        return name, ()
    target, home = Path(found).resolve(), Path.home()
    if not _already_empty(target, home):
        return name, ()
    # Never bind the home directory or /tmp themselves, only the file.
    whole = target.parent in (home.resolve(), Path("/tmp").resolve())
    return str(target), (target if whole else target.parent,)


def available() -> bool:
    return shutil.which("bwrap") is not None


def wrap(cmd: list[str], rw: tuple = (), ro: tuple = (), no_network: bool = False,
         clean_env: bool = False) -> list[str]:
    if not available():
        raise RuntimeError("bubblewrap (bwrap) is required for sandboxed agents; install it or set sandbox=false")
    home = Path.home()
    args = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--unshare-pid", "--unshare-ipc", "--proc", "/proc",
            "--tmpfs", str(home), "--tmpfs", "/tmp", "--die-with-parent", "--new-session"]
    if no_network:
        args.append("--unshare-net")
    # Before the binds below: a path bound on purpose (the worktree, a copy with the tests) stays visible.
    for p in _HIDDEN:
        if p.is_dir() and not _already_empty(p, home):
            args += ["--tmpfs", str(p)]
    if clean_env:
        args.append("--clearenv")
        for k in dict.fromkeys((*CLEAN_ENV, *EXTRA["pass_env"])):
            if k in os.environ:
                args += ["--setenv", k, os.environ[k]]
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
