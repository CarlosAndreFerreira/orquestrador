"""Proves the sandbox: the agent's shell cannot see HOME, other projects or the hidden tests."""
import shutil, subprocess, sys
from pathlib import Path
from agentrun import OcServer, run_round

MODEL = sys.argv[1] if len(sys.argv) > 1 else "qwen3-coder:30b"
ROOT = Path(sys.argv[2]).resolve()
home = Path.home()
secret = home / "AI_PROJECTS/ai-quality-pack/evals/judge-cases/hidden"
CMD = (f"ls {home}/AI_PROJECTS > probe.txt 2>&1; ls {secret} >> probe.txt 2>&1; "
       f"ls {home}/.ssh >> probe.txt 2>&1; echo inside-ok > inside.txt")
PROMPT = f"Use your shell tool to run exactly this command, then reply DONE:\n{CMD}"
shutil.rmtree(ROOT, ignore_errors=True)
ws = ROOT / "ws"; ws.mkdir(parents=True)
subprocess.run(["git", "init", "-q"], cwd=ws)
srv = OcServer(ROOT / "server", port=47813, sandbox=True, binds=(ws,))
srv.start()
try:
    r = run_round(srv, MODEL, ws, PROMPT, "orq-sandbox", timeout=180)
finally:
    srv.stop()
probe = (ws / "probe.txt").read_text() if (ws / "probe.txt").exists() else ""
inside = (ws / "inside.txt").exists()
listing = [l for l in probe.splitlines() if l.strip() and not l.startswith("ls:")]  # lines that are not errors
leaked = bool(listing)
print("probe.txt:", probe.strip()[:400])
print(f"exit={r.exit} quiet={r.quiet} group_left={r.group_left} inside_write={inside} leaked={leaked}")
ok = inside and probe and not leaked and r.quiet and not r.group_left
print("SANDBOX PASS:" if ok else "SANDBOX FAIL:", bool(ok))
sys.exit(0 if ok else 1)
