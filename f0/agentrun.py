"""Run one OpenCode agent round and make sure it has really stopped afterwards.

Lessons from 2026-12-01 (see ../PLANO.md §1):
- killing the direct child is not enough: the client's children survive;
- the OpenCode v2 server keeps the session and resumes it after a restart.

So each round runs in its own process group against a private OpenCode server (own data dir,
own password, so the user's background service is never touched). After the round:
kill the group, interrupt the session through the API, then wait until the session and
the workspace stop changing.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import signal
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path


class OcServer:
    """A private `opencode serve` with its own data directory."""

    def __init__(self, root: Path, port: int = 47811, sandbox: bool = True, binds: tuple = ()):
        self.root, self.port = Path(root).resolve(), port
        self.sandbox = sandbox
        self.binds = tuple(Path(b).resolve() for b in binds)  # read-write paths the agent may use (worktrees)
        self.url = f"http://127.0.0.1:{port}"
        self.proc: subprocess.Popen | None = None
        pw = self.root / "pw"
        if not pw.exists():
            self.root.mkdir(parents=True, exist_ok=True)
            pw.write_text(secrets.token_urlsafe(24))
            pw.chmod(0o600)
        self.password = pw.read_text().strip()

    def env(self) -> dict:
        e = dict(os.environ, OPENCODE_PASSWORD=self.password, OPENCODE_SERVER_PASSWORD=self.password)
        for k in ("DATA", "STATE", "CACHE"):
            d = self.root / k.lower()
            d.mkdir(parents=True, exist_ok=True)
            e[f"XDG_{k}_HOME"] = str(d)
        return e

    def start(self, wait: float = 30) -> None:
        log = open(self.root / "serve.log", "a")
        cmd = ["opencode", "serve", "--hostname", "127.0.0.1", "--port", str(self.port)]
        self.proc = subprocess.Popen(self.sandboxed(cmd) if self.sandbox else cmd,
                                     env=self.env(), stdout=log, stderr=log, start_new_session=True)
        end = time.time() + wait
        while time.time() < end:
            try:
                self.sessions()
                return
            except Exception:
                time.sleep(0.5)
        raise RuntimeError("opencode serve did not start")

    def sandboxed(self, cmd: list) -> list:
        """bubblewrap: the whole system read-only, an empty HOME and /tmp, and read-write access only to the
        server's own data and the worktrees. The network stays (Ollama is on 127.0.0.1). The agent's tools run
        inside this server, so they cannot read ~/.ssh, other projects or hidden acceptance tests."""
        home = Path.home()
        args = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
                "--tmpfs", str(home), "--tmpfs", "/tmp", "--die-with-parent", "--new-session"]
        for ro in (home / ".config/opencode", Path("/usr/lib/ollama")):
            if ro.exists():
                args += ["--ro-bind", str(ro), str(ro)]
        for rw in (self.root, *self.binds):
            rw.mkdir(parents=True, exist_ok=True)
            args += ["--bind", str(rw), str(rw)]
        return args + ["--setenv", "HOME", str(home), "--"] + cmd

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            kill_group(self.proc)
        self.proc = None

    def api(self, method: str, path: str) -> dict:
        r = subprocess.run(["opencode", "api", "--server", self.url, method, path], env=self.env(),
                           capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            raise RuntimeError(f"opencode api {method} {path}: {r.stderr.strip()[:300]}")
        return json.loads(r.stdout) if r.stdout.strip() else {}

    def sessions(self) -> list[dict]:
        return self.api("GET", "/api/session").get("data", [])

    def interrupt(self, session_id: str) -> None:
        self.api("POST", f"/api/session/{session_id}/interrupt")


def kill_group(proc: subprocess.Popen, grace: float = 5) -> None:
    """SIGTERM the whole process group, then SIGKILL what is left."""
    try:
        pgid = os.getpgid(proc.pid)
    except ProcessLookupError:
        return
    for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 2)):
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            break
        end = time.time() + wait
        while time.time() < end:
            if proc.poll() is not None and not group_alive(pgid):
                return
            time.sleep(0.2)
    try:
        proc.wait(timeout=2)  # reap the direct child so it is not left as a zombie
    except subprocess.TimeoutExpired:
        pass


def group_alive(pgid: int) -> bool:
    """True if a live (non-zombie) process is still in the group."""
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = stat.read_text().rsplit(")", 1)[1].split()
        except OSError:
            continue
        if int(fields[2]) == pgid and fields[0] != "Z":
            return True
    return False


def tree_hash(root: Path) -> str:
    """Hash of the files an agent can change (git internals and caches excluded)."""
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_file() and not rel.startswith((".git/", ".agent-memory/")) and "__pycache__" not in rel:
            h.update(rel.encode())
            h.update(p.read_bytes())
    return h.hexdigest()


@dataclass
class RoundResult:
    title: str
    exit: str                      # "exit:<code>" or "timeout"
    seconds: float
    session_id: str | None = None
    tokens: dict = field(default_factory=dict)
    quiet: bool = False            # session and workspace stopped changing after the stop sequence
    group_left: bool = False       # any process of the round's group still alive (must be False)
    notes: list = field(default_factory=list)


def run_round(server: OcServer, model: str, cwd: Path, prompt: str, title: str, timeout: int,
              quiet_for: float = 15, quiet_max: float = 120, interrupt: bool = True) -> RoundResult:
    t0 = time.time()
    proc = subprocess.Popen(["opencode", "run", "--server", server.url, "--title", title, "-m", f"ollama/{model}", "--auto"],
                            cwd=cwd, env=server.env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, start_new_session=True)
    pgid = os.getpgid(proc.pid)
    try:
        out, _ = proc.communicate(prompt.encode(), timeout=timeout)
        exit_ = f"exit:{proc.returncode}"
    except subprocess.TimeoutExpired:
        exit_ = "timeout"
        out = b""
    kill_group(proc)  # also on a normal exit: children may outlive the client
    res = RoundResult(title=title, exit=exit_, seconds=round(time.time() - t0, 1))
    (cwd.parent / f"{cwd.name}.{title}.out").write_bytes(out or b"")
    mine = [s for s in server.sessions() if s.get("title") == title]
    if len(mine) != 1:
        res.notes.append(f"{len(mine)} sessions with title {title}")
    for s in mine if interrupt else []:
        server.interrupt(s["id"])  # harmless when already idle; stops a resumed or still-running session
    res.session_id = mine[0]["id"] if mine else None
    # Quiescence: the session record and the workspace must stay unchanged for `quiet_for` seconds.
    end, last, since = time.time() + quiet_max, None, time.time()
    while time.time() < end:
        upd = tuple(s["time"]["updated"] for s in server.sessions() if s.get("title") == title)
        state = (upd, tree_hash(cwd))
        if state != last:
            last, since = state, time.time()
        elif time.time() - since >= quiet_for:
            res.quiet = True
            break
        time.sleep(2)
    if not res.quiet:
        res.notes.append("session or workspace still changing after the stop sequence")
    res.group_left = group_alive(pgid)
    if mine:
        s = next((x for x in server.sessions() if x["id"] == mine[0]["id"]), mine[0])
        t = s.get("tokens", {})
        res.tokens = {"input": t.get("input", 0), "output": t.get("output", 0),
                      "reasoning": t.get("reasoning", 0), "cache_read": (t.get("cache") or {}).get("read", 0)}
    return res
