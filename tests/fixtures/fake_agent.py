"""A fake cloud CLI for stream tests: prints stream-json events in the Claude or Antigravity shape.

usage: fake_agent.py <mode> <workspace>
"""
import json
import subprocess
import sys
import time
from pathlib import Path

mode, ws = sys.argv[1], Path(sys.argv[2])


def out(ev):
    print(json.dumps(ev), flush=True)


if mode == "claude-ok":
    out({"type": "system", "subtype": "init", "model": "claude-haiku-5-5"})
    out({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Write",
                                                       "input": {"file_path": "b.txt", "content": "HELLO"}}]}})
    (ws / "b.txt").write_text("HELLO\n")
    out({"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}})
    print("a warning on stderr", file=sys.stderr, flush=True)
    out({"type": "result", "subtype": "success", "is_error": False, "result": "DONE",
         "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 100}})
elif mode == "agy-loop":
    child = subprocess.Popen(["sleep", "300"])             # a child that must die with the group
    (ws.parent / "child.pid").write_text(str(child.pid))
    out({"event": "init", "conversation_id": "c1"})
    for i in range(20):
        su = {"step_index": i, "step_type": "tool", "tool_name": "run_command",
              "tool_info": {"name": "run_command", "parameters": {"CommandLine": "pytest -q"}}}
        out({"event": "step_update", "step_update": {**su, "state": "ACTIVE"}})
        out({"event": "step_update", "step_update": {**su, "state": "DONE"}})
        time.sleep(0.3)
    time.sleep(300)
elif mode == "agy-ok":
    out({"event": "init", "conversation_id": "c1"})
    out({"event": "step_update", "step_update": {"step_type": "tool", "state": "ACTIVE", "tool_name": "read_file",
                                                  "tool_info": {"parameters": {"Path": "a.txt"}}}})
    out({"event": "result", "result": {"status": "SUCCESS", "response": "DONE",
                                         "usage": {"input_tokens": 7, "output_tokens": 3}}})
elif mode == "stall":
    out({"type": "system", "subtype": "init"})
    time.sleep(300)
