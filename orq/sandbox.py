"""bubblewrap wrapper. Agents see the system read-only, an empty HOME, /tmp and /run, and only the paths we bind.

/run is empty because its sockets are doors out of the sandbox, with or without a network: through the session bus
(/run/user/<uid>/bus) `systemd-run --user` starts any command outside it, and /run/docker.sock is root for a member
of the docker group (found on 2026-12-21). What name resolution needs is bound back when there is a network. agy
keeps its login in the desktop keyring, so it gets a filtered bus with that one service (see netgate.py).

Network of the agents (`sandbox.network`): "open" keeps the machine's network, because real tasks may need it: a
dependency, a document, an API. "model" leaves only the model's endpoint. Use it for benchmarks on public
repositories, where an agent with a network can download the fix it is asked to write. Checks and probes never have
a network, unless a task's acceptance asks for it.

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
import sys
import threading
import urllib.parse
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from orq import netgate

# Set once from the config by the engine/CLI: toolchains the agents and checks need (e.g. ~/.cargo, ~/.rustup
# read-only, a shared build cache read-write) and environment variables (e.g. CARGO_NET_OFFLINE=true).
EXTRA = {"ro": (), "rw": (), "env": {}, "pass_env": (), "network": "open", "mask": (), "acceptance_rw": ()}
NETWORKS = ("open", "model")
# What a check needs to find its tools and print text. Nothing here is a credential.
CLEAN_ENV = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ", "USER", "LOGNAME", "SHELL")
# Set once per run by the engine: the plan's hidden acceptance directories. HOME and /tmp are already empty in the
# sandbox; a directory anywhere else (/srv, /mnt, /opt, ...) would be readable through the read-only bind of /.
_HIDDEN: tuple[Path, ...] = ()
# Per thread: the build lane of the task this thread runs (parallel tasks), on top of EXTRA.
_LANE = threading.local()


@dataclass(frozen=True)
class Gate:
    """What one agent may reach. With `model` or `hosts` the sandbox has no network, only these relays."""
    model: str = ""                  # base URL of the local model server; the agent uses the same port as always
    hosts: tuple[str, ...] = ()      # exact names of an API the agent's CLI reaches through HTTPS_PROXY
    bus: tuple[str, ...] = ()        # services of the desktop session bus

    @property
    def closed(self) -> bool:
        return bool(self.model or self.hosts)


def agent_gate(model: str = "", hosts: tuple[str, ...] = (), bus: tuple[str, ...] = ()) -> Gate:
    """The Gate of an agent, by `sandbox.network`. Callers say what the agent needs; only "model" enforces it."""
    if EXTRA["network"] == "model":
        return Gate(model, tuple(hosts), tuple(bus))
    return Gate(bus=tuple(bus))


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
    EXTRA["network"] = cfg_sandbox.get("network", "open")
    EXTRA["mask"] = tuple(Path(p).expanduser() for p in cfg_sandbox.get("mask") or ())
    EXTRA["acceptance_rw"] = tuple(Path(p).expanduser() for p in cfg_sandbox.get("acceptance_rw") or ())


def hide(paths) -> None:
    """Directories no sandboxed command may read (the hidden acceptance tests of the running plan)."""
    global _HIDDEN
    _HIDDEN = tuple(dict.fromkeys(Path(p).resolve() for p in paths if p))


def _already_empty(p: Path, home: Path) -> bool:
    return any(p == base or base in p.parents for base in (home.resolve(), Path("/tmp").resolve(), Path("/run")))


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


def _name_resolution() -> list[str]:
    """/run is empty: bind back the resolv.conf a manager keeps there and the socket of systemd-resolved."""
    args, conf = [], Path("/etc/resolv.conf").resolve()
    if Path("/run") in conf.parents and conf.is_file():
        args += ["--ro-bind", str(conf), str(conf)]
    if Path("/run/systemd/resolve").is_dir():
        args += ["--ro-bind", "/run/systemd/resolve", "/run/systemd/resolve"]
    return args


def _python() -> tuple[str, list[str]]:
    """The Python that runs the relay inside, and its bind when it is installed in the home directory."""
    exe, prefix = Path(sys.executable).resolve(), Path(sys.base_prefix).resolve()
    return str(exe), ["--ro-bind", str(prefix), str(prefix)] if _already_empty(exe, Path.home()) else []


def _through(gate: Gate, args: list[str], cmd: list[str]) -> list[str]:
    """The bwrap command `args` with `cmd` in it, and the relays of `gate` around both."""
    py, bind = _python()
    here = str(Path(netgate.__file__).resolve())
    outer = [sys.executable, "-I", here, "outer"]
    if not gate.closed:
        return [*outer, *(x for n in gate.bus for x in ("--bus", n)), "--", *args, "--", *cmd]
    script, listen = f"{netgate.INSIDE}-netgate.py", []
    if gate.model:
        outer += ["--model", gate.model]
        listen += ["--listen", f"{urllib.parse.urlsplit(gate.model).port or 80}=model"]
    if gate.hosts:
        listen += ["--listen", f"{netgate.WEB_PORT}=web"]
    outer += [x for h in gate.hosts for x in ("--host", h)] + [x for n in gate.bus for x in ("--bus", n)]
    return [*outer, "--", *args, *bind, "--ro-bind", here, script, "--",
            py, "-I", script, "inner", *listen, "--", *cmd]


def wrap(cmd: list[str], rw: tuple = (), ro: tuple = (), no_network: bool = False,
         clean_env: bool = False, gate: Gate = Gate(), hide: tuple = (), instead: tuple = ()) -> list[str]:
    """clean_env marks a check (gate, acceptance, probe); every other command is an agent, and only agents get the
    masks: `sandbox.mask` and `hide` (parts of `rw` this one agent has no need to read).
    instead: (path, directory) pairs; the agent sees and writes that directory in the place of the path."""
    if not available():
        raise RuntimeError("bubblewrap (bwrap) is required for sandboxed agents; install it or set sandbox=false")
    home = Path.home()
    args = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--unshare-pid", "--unshare-ipc", "--proc", "/proc",
            "--tmpfs", str(home), "--tmpfs", "/tmp", "--tmpfs", "/run", "--die-with-parent", "--new-session"]
    args += ["--unshare-net"] if no_network or gate.closed else _name_resolution()
    # Before the binds below: a path bound on purpose (the worktree, a copy with the tests) stays visible.
    for p in (*_HIDDEN, *EXTRA["acceptance_rw"]):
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
    for p in () if clean_env else (*EXTRA["mask"], *hide):      # after the binds: hides a part of what they show
        if p.exists():
            args += ["--tmpfs", str(p)] if p.is_dir() else ["--ro-bind", "/dev/null", str(p)]
    for p, own in instead:
        if p.exists():
            own.mkdir(parents=True, exist_ok=True)
            args += ["--bind", str(own), str(p)]
    for k, v in (EXTRA["env"] | lane_env).items():
        args += ["--setenv", k, v]
    args += ["--setenv", "HOME", str(home)]
    if not (gate.closed or gate.bus):
        return args + ["--", *cmd]
    args += ["--ro-bind", netgate.GATE, netgate.INSIDE]
    if gate.bus:
        args += ["--setenv", "DBUS_SESSION_BUS_ADDRESS", f"unix:path={netgate.INSIDE}/bus"]
    if gate.hosts:
        proxy = f"http://127.0.0.1:{netgate.WEB_PORT}"
        for k, v in (("HTTPS_PROXY", proxy), ("https_proxy", proxy), ("NO_PROXY", "127.0.0.1")):
            args += ["--setenv", k, v]
    return _through(gate, args, list(cmd))
