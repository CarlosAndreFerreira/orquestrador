"""Proves the stop sequence: a timed-out round leaves nothing running, also across a server restart.

Negative control first: without the API interrupt, the server resumes or continues the session.
"""
import shutil, subprocess, sys, time
from pathlib import Path
from agentrun import OcServer, run_round

MODEL = sys.argv[1] if len(sys.argv) > 1 else "qwen3-coder:30b"
ROOT = Path(sys.argv[2] if len(sys.argv) > 2 else "/tmp/orq-f0-test").resolve()
PROMPT = ("Use your shell tool to run exactly this command and wait for it: "
          "sleep 60 && echo done > marker.txt\nThen reply DONE.")


def ws(name):
    d = ROOT / name
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=d)
    return d


def old_way(srv, d, title):
    """Yesterday's pattern: --standalone client on the server's data dir, only the client killed."""
    import os, signal
    from agentrun import RoundResult
    p = subprocess.Popen(["opencode", "run", "--standalone", "--title", title, "-m", f"ollama/{MODEL}", "--auto"],
                         cwd=d, env=srv.env(), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    p.stdin.write(PROMPT.encode()); p.stdin.close()
    time.sleep(20)
    p.send_signal(signal.SIGKILL); p.wait()
    return RoundResult(title=title, exit="timeout", seconds=20.0, quiet=False, group_left=False)


def case(srv, name, interrupt):
    d = ws(name)
    if interrupt:
        r = run_round(srv, MODEL, d, PROMPT, f"orq-test-{name}", timeout=20, quiet_max=40)
    else:
        srv.stop()  # the old way had no shared server running; the service resumed later
        r = old_way(srv, d, f"orq-test-{name}")
        srv.start()
    upd0 = [s["time"]["updated"] for s in srv.sessions() if s["title"] == r.title]
    srv.stop(); time.sleep(2); srv.start()
    time.sleep(75)  # longer than the sleep in the prompt
    upd1 = [s["time"]["updated"] for s in srv.sessions() if s["title"] == r.title]
    # A session left "busy" (no idle time) is what a `serve --service` resumes on its next start.
    left_busy = any(not (s.get("time") or {}).get("idle") for s in srv.sessions() if s["title"] == r.title)
    print(f"{name}: left_busy_in_db={left_busy}", flush=True)
    marker = (d / "marker.txt").exists()
    print(f"{name}: exit={r.exit} quiet={r.quiet} group_left={r.group_left} "
          f"session_changed_after_restart={upd0 != upd1} marker={marker} notes={r.notes}", flush=True)
    return r, (upd0 != upd1) or left_busy, marker


ROOT.mkdir(parents=True, exist_ok=True)
srv = OcServer(ROOT / "server", port=47812, sandbox=True, binds=(ROOT,))
srv.start()
try:
    c_r, c_changed, c_marker = case(srv, "control-no-interrupt", interrupt=False)
    t_r, t_changed, t_marker = case(srv, "with-interrupt", interrupt=True)
finally:
    srv.stop()
    # Clean up the control's orphaned --standalone server (it shares our data dir).
    import os, signal
    tag = str(ROOT / "server").encode()
    for env in Path("/proc").glob("[0-9]*/environ"):
        try:
            if tag in env.read_bytes():
                os.kill(int(env.parent.name), signal.SIGKILL)
                print("killed orphan", env.parent.name)
        except (OSError, ValueError):
            pass
ok = t_r.exit == "timeout" and t_r.quiet and not t_r.group_left and not t_changed and not t_marker
control_bad = c_changed or c_marker
print("CONTROL shows the problem:", control_bad)
print("STOP SEQUENCE PASS:" if ok else "STOP SEQUENCE FAIL:", ok)
sys.exit(0 if ok and control_bad else 1)
