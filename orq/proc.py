"""Process control. Every agent runs in its own process group and is stopped as a group.

Killing only the direct child is not enough: its children survive (measured 2026-12-01).
"""
from __future__ import annotations

import os
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path


def group_alive(pgid: int) -> bool:
    """True if a live (non-zombie) process is still in the group."""
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = stat.read_text().rsplit(")", 1)[1].split()
        except (OSError, IndexError):
            continue
        if int(fields[2]) == pgid and fields[0] != "Z":
            return True
    return False


def _wait_until(cond, seconds: float) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.2)
    return cond()


def kill_group(proc: subprocess.Popen, grace: float = 5) -> None:
    """SIGTERM the whole process group, then SIGKILL what is left, then reap the child."""
    try:
        pgid = os.getpgid(proc.pid)
    except ProcessLookupError:
        pgid = None
    if pgid is not None:
        for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 2)):
            try:
                os.killpg(pgid, sig)
            except ProcessLookupError:
                break
            if _wait_until(lambda: proc.poll() is not None and not group_alive(pgid), wait):
                break
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass


def kill_pgid(pgid: int, grace: float = 5) -> bool:
    """Stop a process group we only know by id (for `orq abort`). Returns True when nothing is left."""
    for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 2)):
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            return True
        if _wait_until(lambda: not group_alive(pgid), wait):
            return True
    return not group_alive(pgid)


@dataclass
class Result:
    status: str          # "exit:<code>" or "timeout"
    output: str
    seconds: float
    group_left: bool

    @property
    def ok(self) -> bool:
        return self.status == "exit:0"


def run(cmd: list[str], cwd: Path | None = None, stdin: str | None = None, timeout: float = 600,
        env: dict | None = None) -> Result:
    """Run a command in a new process group; on timeout or exit, stop the whole group."""
    t0 = time.time()
    try:
        p = subprocess.Popen(cmd, cwd=cwd, env=env,
                             stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    except OSError as e:
        # The tool is not installed (claude and agy are optional) or cannot be executed. A caller that cannot
        # run its command is not a caller that should end the run.
        return Result(f"error: {e}", f"cannot run {cmd[0]}: {e}", round(time.time() - t0, 1), False)
    pgid = os.getpgid(p.pid)
    try:
        out, _ = p.communicate(stdin.encode() if stdin is not None else None, timeout=timeout)
        status = f"exit:{p.returncode}"
    except subprocess.TimeoutExpired:
        status, out = "timeout", b""
    kill_group(p)
    for f in (p.stdout, p.stdin):
        if f:
            f.close()
    return Result(status, (out or b"").decode("utf-8", "replace"), round(time.time() - t0, 1), group_alive(pgid))
