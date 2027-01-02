"""OpenCode adapter for local (Ollama) executors.

Each run gets a private `opencode serve` (own data dir and password, sandboxed), so the user's own OpenCode
service is never touched and no session can be resumed later by another server. Each round:
1. `opencode run --server … --title <unique>` in its own process group;
2. a supervisor polls the session while it runs and stops it on a loop or on idleness;
3. afterwards: kill the group, interrupt the session through the API, and wait until the session record
   and the workspace stop changing (quiescence). A round that is not quiet is reported as unsafe.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from orq import sandbox
from orq.proc import group_alive, kill_group


class OcServer:
    def __init__(self, root: Path, port: int, sandboxed: bool = True, binds: tuple = (),
                 models: tuple[str, ...] = (), output_limit: int = 16384, context_limit: int = 131072,
                 ollama_url: str = "http://127.0.0.1:11434"):
        self.root, self.port = Path(root).resolve(), port
        self.url = f"http://127.0.0.1:{port}"
        self.sandboxed, self.binds = sandboxed, tuple(Path(b).resolve() for b in binds)
        self.models = tuple(dict.fromkeys(m for m in models if m))
        self.output_limit, self.context_limit = int(output_limit), int(context_limit)
        self.ollama_url = ollama_url.rstrip("/")
        self.proc: subprocess.Popen | None = None
        self.root.mkdir(parents=True, exist_ok=True)
        pw = self.root / "pw"
        if not pw.exists():
            pw.touch(mode=0o600)
            pw.write_text(secrets.token_urlsafe(24))
        self.password = pw.read_text().strip()
        self._write_config()

    def _write_config(self) -> None:
        """Write an isolated minimal opencode.json so host MCPs/settings never leak into executor runs."""
        cfg_dir = self.root / "config" / "opencode"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        cfg: dict = {"$schema": "https://opencode.ai/config.json", "mcp": {}}
        if self.models:
            cfg["provider"] = {
                "ollama": {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": "Ollama (Local)",
                    "options": {"baseURL": f"{self.ollama_url}/v1"},
                    "models": {
                        m: {"name": m, "limit": {"context": self.context_limit, "output": self.output_limit}}
                        for m in self.models
                    },
                }
            }
        (cfg_dir / "opencode.json").write_text(json.dumps(cfg, indent=2))

    def env(self) -> dict:
        e = dict(os.environ, OPENCODE_PASSWORD=self.password, OPENCODE_SERVER_PASSWORD=self.password)
        for k in ("DATA", "STATE", "CACHE", "CONFIG"):
            d = self.root / k.lower()
            d.mkdir(parents=True, exist_ok=True)
            e[f"XDG_{k}_HOME"] = str(d)
        return e

    def start(self, wait: float = 30) -> None:
        cmd = ["opencode", "serve", "--hostname", "127.0.0.1", "--port", str(self.port)]
        if self.sandboxed:
            cmd = sandbox.wrap(cmd, rw=(self.root, *self.binds))
        with open(self.root / "serve.log", "a") as log:
            self.proc = subprocess.Popen(cmd, env=self.env(), stdout=log, stderr=log, start_new_session=True)
        end = time.time() + wait
        while time.time() < end:
            try:
                self.sessions()
                return
            except Exception:
                if self.proc.poll() is not None:
                    break
                time.sleep(0.5)
        self.stop()
        raise RuntimeError(f"opencode serve did not start (see {self.root / 'serve.log'})")

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            kill_group(self.proc)
        self.proc = None

    @property
    def pgid(self) -> int | None:
        try:
            return os.getpgid(self.proc.pid) if self.proc else None
        except ProcessLookupError:
            return None

    def api(self, method: str, path: str) -> dict:
        r = subprocess.run(["opencode", "api", "--server", self.url, method, path], env=self.env(),
                           capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            raise RuntimeError(f"opencode api {method} {path}: {r.stderr.strip()[:300]}")
        return json.loads(r.stdout) if r.stdout.strip() else {}

    def sessions(self) -> list[dict]:
        return self.api("GET", "/api/session").get("data", [])

    def messages(self, session_id: str) -> list[dict]:
        return self.api("GET", f"/api/session/{session_id}/message").get("data", [])

    def all_messages(self, session_id: str, page: int = 200) -> list[dict]:
        """Every message of a session, newest first. `messages` gets one page only: the newest 50."""
        out, query = [], f"?limit={page}"       # 200 is the most OpenCode 2.6.7 accepts
        while True:
            r = self.api("GET", f"/api/session/{session_id}/message{query}")
            data, after = r.get("data", []), (r.get("cursor") or {}).get("next")
            out += data
            if len(data) < page or not after:
                return out
            query = f"?limit={page}&cursor={after}"

    def interrupt(self, session_id: str) -> None:
        self.api("POST", f"/api/session/{session_id}/interrupt")


def tree_hash(root: Path) -> str:
    """Hash of the files an agent can change (git internals, memory and caches excluded)."""
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_file() and not rel.startswith((".git/", ".agent-memory/")) and "__pycache__" not in rel:
            h.update(os.fsencode(rel))      # file names need not be UTF-8 (coreutils tests make such files)
            try:
                h.update(p.read_bytes())
            except OSError:
                pass
    return h.hexdigest()


def signature(name, args) -> str:
    """One tool call as a short text: two calls have the same one only when name and input are the same. A long
    input is cut, with a hash of all of it: two writes of one file often begin with the same lines."""
    text = json.dumps(args, sort_keys=True)
    if len(text) > 500:
        text = f"{text[:500]}#{hashlib.sha256(text.encode()).hexdigest()[:16]}"
    return f"{name}:{text}"


def tool_calls(messages: list[dict]) -> list[str]:
    """Signatures (tool name + input) of the tool calls in a session, oldest first.

    `messages` is newest first, as OpenCode returns it; the parts inside one message are oldest first. A call
    still being streamed has the input "", so several different ones would look like a loop: they are left out."""
    sigs = []
    for m in reversed(messages):
        for part in m.get("content") or m.get("parts") or []:
            if isinstance(part, dict) and part.get("type") == "tool":
                state = part.get("state") or {}
                if state.get("status") == "streaming":
                    continue
                inp = state.get("input", part.get("input"))
                sigs.append(signature(part.get("name"), inp))
    return sigs


# Ollama's 400 for a prompt that does not fit, as llama.cpp words it and as Ollama did before.
_OVERFLOW_RE = re.compile(r"exceeds the available context size|prompt too long; exceeded", re.I)


def cut_at_context(finish: str | None, output: int, error: str | None, output_limit: int) -> bool:
    """Was this model request cut at the context limit?

    Ollama ends an answer with "length" for two reasons only: the request's max_tokens, or no room left in the
    context. The harness asks for `output_limit`, or for less when the context has no room for that. So "length"
    with fewer output tokens than `output_limit` is the context, whichever of the two stopped it. The total is not
    used as the signal: it equals the context only when the harness believes in a larger one (F8, 2026-12-23).
    A prompt that does not fit at all is refused with an error."""
    if finish == "length":
        return int(output) < output_limit
    return finish == "error" and bool(_OVERFLOW_RE.search(str(error or "")))


def context_cuts(messages: list[dict], output_limit: int) -> int:
    """How many requests of a session were cut at the context limit. OpenCode removes a refused prompt from the
    session when it recovers from it, so those are not counted."""
    n = 0
    for m in messages:
        t = m.get("tokens") or {}
        n += cut_at_context(m.get("finish"), (t.get("output") or 0) + (t.get("reasoning") or 0),
                            (m.get("error") or {}).get("message"), output_limit)
    return n


class LoopDetector:
    """Stops a round that repeats itself or does nothing.

    - `repeat`: the same tool call (same name and input) N times in a row. Local models loop like this, for
      example calling the gate again and again after it passed (seen with qwen3-coder on 2026-12-01). Also a
      cycle of different calls (A, B, C, A, B, C, ...) that comes N times in a row: an agent whose context is
      compacted can read the same files again and again (arXiv 2612.29384). One new call ends the cycle.
    - `idle`: no change to the workspace for `idle_s` seconds after the first file change.
    - `first_edit_s`: stop if no file changes at all within `first_edit_s` seconds (0 = disabled).
    """

    def __init__(self, repeat: int = 3, idle_s: float = 240, first_edit_s: float = 0):
        self.repeat, self.idle_s, self.first_edit_s = repeat, idle_s, first_edit_s
        now = time.time()
        self.last_hash, self.last_change, self.changed, self.started = None, now, False, now

    def check(self, calls: list[str], workspace_hash: str) -> str | None:
        now = time.time()
        if workspace_hash != self.last_hash:
            if self.last_hash is not None:
                self.changed = True
            self.last_hash, self.last_change = workspace_hash, now
        size = self._cycle(calls)
        if size:
            what = "tool call" if size == 1 else f"{size} tool calls"
            return f"loop: the same {what} {self.repeat} times in a row"
        if self.changed and now - self.last_change > self.idle_s:
            return f"idle: no file change for {int(self.idle_s)} s"
        if self.first_edit_s > 0 and not self.changed and now - self.started > self.first_edit_s:
            return f"no_first_edit: no file change for {int(self.first_edit_s)} s"
        return None

    def _cycle(self, calls: list[str]) -> int:
        """Length of the shortest series of calls that the list ends with `repeat` times in a row, or 0."""
        if self.repeat < 1:
            return 0
        for size in range(1, len(calls) // self.repeat + 1):
            tail = calls[-size * self.repeat:]
            if tail[size:] == tail[:-size]:
                return size
        return 0


@dataclass
class Round:
    title: str
    model: str
    status: str                    # "exit:<code>", "timeout" or "stopped:<reason>"
    seconds: float
    session_id: str | None = None
    tokens: dict = field(default_factory=dict)
    quiet: bool = False
    group_left: bool = False
    notes: list = field(default_factory=list)
    context_cuts: int = 0          # requests cut at the model's context limit

    @property
    def safe(self) -> bool:
        """The stop sequence worked: nothing of this round can still change the workspace."""
        return self.quiet and not self.group_left


def run_round(server: OcServer, model: str, cwd: Path, prompt: str, title: str, timeout: float,
              detector: LoopDetector | None = None, poll_s: float = 10, quiet_for: float = 15,
              quiet_max: float = 120) -> Round:
    t0 = time.time()
    # Output goes straight to a file: a pipe nobody reads fills up and blocks the client.
    log = open(cwd.parent / f"{cwd.name}.{title}.log", "wb")
    proc = subprocess.Popen(["opencode", "run", "--server", server.url, "--title", title, "-m", f"ollama/{model}",
                             "--auto"],
                            cwd=cwd, env=server.env(), stdin=subprocess.PIPE, stdout=log,
                            stderr=subprocess.STDOUT, start_new_session=True)
    pgid = os.getpgid(proc.pid)
    proc.stdin.write(prompt.encode()); proc.stdin.close()
    status, sid, next_poll = None, None, time.time() + poll_s
    while status is None:
        if proc.poll() is not None:
            status = f"exit:{proc.returncode}"
        elif time.time() - t0 > timeout:
            status = "timeout"
        elif detector and time.time() >= next_poll:
            next_poll = time.time() + poll_s
            try:
                sid = sid or next((s["id"] for s in server.sessions() if s.get("title") == title), None)
                reason = detector.check(tool_calls(server.messages(sid)) if sid else [], tree_hash(cwd))
            except Exception:
                reason = None
            if reason:
                status = f"stopped:{reason}"
        else:
            time.sleep(1)
    kill_group(proc)
    log.close()
    rnd = Round(title=title, model=model, status=status, seconds=round(time.time() - t0, 1))
    mine = [s for s in server.sessions() if s.get("title") == title]
    if len(mine) != 1:
        rnd.notes.append(f"{len(mine)} sessions with title {title}")
    for s in mine:
        server.interrupt(s["id"])
    rnd.session_id = mine[0]["id"] if mine else None
    end, last, since = time.time() + quiet_max, None, time.time()
    while time.time() < end:
        state = (tuple(s["time"]["updated"] for s in server.sessions() if s.get("title") == title), tree_hash(cwd))
        if state != last:
            last, since = state, time.time()
        elif time.time() - since >= quiet_for:
            rnd.quiet = True
            break
        time.sleep(2)
    if not rnd.quiet:
        rnd.notes.append("session or workspace still changing after the stop sequence")
    rnd.group_left = group_alive(pgid)
    if mine:
        s = next((x for x in server.sessions() if x["id"] == mine[0]["id"]), mine[0])
        t = s.get("tokens") or {}
        rnd.tokens = {"input": t.get("input", 0), "output": t.get("output", 0),
                      "cache_read": (t.get("cache") or {}).get("read", 0)}
        try:
            rnd.context_cuts = context_cuts(server.all_messages(mine[0]["id"]), server.output_limit)
        except Exception as e:      # the round is over: not knowing this must not lose its result
            rnd.notes.append(f"context cuts unknown: {e}"[:300])
    return rnd
