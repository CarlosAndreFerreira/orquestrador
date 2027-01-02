"""Supervised stream-json runs for cloud executors, with a fake CLI (no real model is called)."""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orq import cloud, stream
from orq.opencode import LoopDetector

FAKE = Path(__file__).resolve().parent / "fixtures" / "fake_agent.py"


def alive(pid: int) -> bool:
    """True if the process exists and is not a zombie."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return False


class NormalizeTest(unittest.TestCase):
    def test_claude_tool_use(self):
        ev = {"type": "assistant", "message": {"content": [
            {"type": "thinking", "thinking": ""},
            {"type": "tool_use", "name": "Bash", "input": {"command": "pytest -q"}}]}}
        self.assertEqual(stream.tool_signatures(ev), ['Bash:{"command": "pytest -q"}'])

    def test_pi_tool_execution_start(self):
        ev = {"type": "tool_execution_start", "toolCallId": "c1", "toolName": "bash", "args": {"command": "ls"}}
        self.assertEqual(stream.tool_signatures(ev), ['bash:{"command": "ls"}'])

    def test_agy_counts_each_call_once(self):
        su = {"step_type": "tool", "tool_name": "run_command", "tool_info": {"parameters": {"CommandLine": "ls"}}}
        self.assertEqual(stream.tool_signatures({"event": "step_update", "step_update": {**su, "state": "ACTIVE"}}),
                         ['run_command:{"CommandLine": "ls"}'])
        self.assertEqual(stream.tool_signatures({"event": "step_update", "step_update": {**su, "state": "DONE"}}), [])
        self.assertEqual(stream.tool_signatures({"event": "step_update", "step_update": {
            "step_type": "agent_response", "state": "DONE"}}), [])

    def test_long_calls_that_differ_at_the_end_are_different(self):
        def claude(c):
            return {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Write", "input": c}]}}

        def pi(c):
            return {"type": "tool_execution_start", "toolName": "write", "args": c}

        def agy(c):
            return {"event": "step_update", "step_update": {
                "step_type": "tool", "state": "ACTIVE", "tool_name": "write", "tool_info": {"parameters": c}}}
        for event in (claude, pi, agy):
            with self.subTest(event.__name__):
                def sigs(*ends, event=event):
                    return [s for e in ends for s in
                            stream.tool_signatures(event({"content": "x" * 2000 + e, "path": "m.py"}))]
                self.assertIsNone(LoopDetector(3, 999).check(sigs("1", "2", "3"), "h1"), "three different writes")
                self.assertIn("loop", LoopDetector(3, 999).check(sigs("1", "1", "1"), "h1") or "", "the same write")

    def test_final_result_is_flattened(self):
        self.assertEqual(stream.final_result({"type": "result", "result": "x"})["result"], "x")
        self.assertEqual(stream.final_result({"event": "result", "result": {"status": "SUCCESS"}}),
                         {"status": "SUCCESS"})
        self.assertIsNone(stream.final_result({"type": "assistant"}))

    def test_parse_reads_an_agy_stream_result_line(self):
        line = json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "ok",
                                                           "usage": {"input_tokens": 4, "output_tokens": 2}}})
        r = cloud._parse("noise\n" + line, 1.0)
        self.assertTrue(r.ok)
        self.assertEqual((r.text, r.tokens_in, r.tokens_out), ("ok", 4, 2))


    def test_parse_skips_a_warning_after_the_summary(self):
        out = '{"structured_output": {"verdict": "APPROVE"}, "usage": {}}\njetski: no output produced\n'
        r = cloud._parse(out, 1.0)
        self.assertTrue(r.ok)
        self.assertEqual(r.data, {"verdict": "APPROVE"})
        self.assertEqual(cloud._parse("not json at all", 1.0).error, "output is not JSON")


class SupervisedRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="orq-s-"))
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        (self.ws / "a.txt").write_text("hello\n")

    def run_fake(self, mode, **kw):
        kw.setdefault("timeout", 30)
        return stream.run_supervised([sys.executable, str(FAKE), mode, str(self.ws)], self.ws, self.ws,
                                     self.tmp / "run.ndjson", detector=LoopDetector(3, 240), poll_s=0.2,
                                     quiet_for=0.5, quiet_max=5, **kw)

    def test_normal_run_keeps_result_and_stderr_apart(self):
        r = self.run_fake("claude-ok")
        self.assertEqual(r.status, "exit:0")
        self.assertEqual(r.result["result"], "DONE")
        self.assertEqual(len(r.calls), 1)
        self.assertIn("a warning on stderr", r.stderr)
        self.assertTrue(r.safe)
        self.assertEqual(len((self.tmp / "run.ndjson").read_text().splitlines()), 4)   # raw log kept

    def test_loop_is_stopped_and_the_whole_group_dies(self):
        t0 = time.time()
        r = self.run_fake("agy-loop")
        self.assertTrue(r.status.startswith("stopped:loop"), r.status)
        self.assertLess(time.time() - t0, 20)
        self.assertTrue(r.safe)
        self.assertFalse(alive(int((self.tmp / "child.pid").read_text())), "a child of the agent is still running")

    def test_silence_is_stopped(self):
        r = self.run_fake("stall", stall_s=1)
        self.assertTrue(r.status.startswith("stopped:stalled"), r.status)
        self.assertTrue(r.safe)

    def test_timeout(self):
        r = self.run_fake("stall", timeout=1, stall_s=60)
        self.assertEqual(r.status, "timeout")


def _assistant(mid: str, cache_read: int, out: int) -> str:
    return json.dumps({"type": "assistant", "message": {"id": mid, "usage": {
        "input_tokens": 2, "cache_read_input_tokens": cache_read, "cache_creation_input_tokens": 10,
        "output_tokens": out}}})


class UsageFromLogTest(unittest.TestCase):
    def test_each_message_counts_once(self):
        log = Path(tempfile.mkdtemp(prefix="orq-u-")) / "t.claude-1.ndjson"
        # one message per content block: the same id twice must count once
        log.write_text("\n".join([_assistant("m1", 100, 5), _assistant("m1", 100, 5), "not json",
                                  _assistant("m2", 300, 7), json.dumps({"type": "user"})]))
        self.assertEqual(stream.usage_from_log(log), {"input_tokens": 4, "cache_read_input_tokens": 400,
                                                      "cache_creation_input_tokens": 20, "output_tokens": 12})

    def test_missing_log_is_zero(self):
        self.assertEqual(sum(stream.usage_from_log(Path("/nonexistent/x.ndjson")).values()), 0)


class CloudExecuteTest(unittest.TestCase):
    def test_execute_uses_stream_json_and_reports_a_stop(self):
        tmp = Path(tempfile.mkdtemp(prefix="orq-c-"))
        wt = tmp / "wt"
        wt.mkdir()
        seen = {}
        orig = stream.run_supervised

        def fake(cmd, cwd, workspace, log, timeout, det, stall_s=600, env=None, poll_s=10):
            seen.update(cmd=cmd, stall_s=stall_s, repeat=det.repeat, log=log)
            return stream.StreamRun(status="stopped:loop: the same tool call 3 times in a row", seconds=1.0,
                                    calls=["x"] * 3, quiet=True)
        stream.run_supervised = fake
        try:
            r = cloud.execute("claude", "p", "sonnet", wt, sandboxed=False,
                              supervisor={"loop_repeat": 3, "idle_s": 240, "stall_s": 600})
            a = cloud.execute("agy", "p", "", wt, sandboxed=False, supervisor={"stall_s": 99})
        finally:
            stream.run_supervised = orig
        self.assertFalse(r.ok)
        self.assertTrue(r.error.startswith("stopped:loop"))
        self.assertEqual((r.calls, r.safe), (3, True))
        self.assertIn("stream-json", seen["cmd"])
        self.assertEqual(seen["stall_s"], 99)
        self.assertEqual(seen["log"].parent, tmp)          # the raw log sits next to the clone, not inside it
        self.assertFalse(a.ok)

    def test_a_stopped_run_still_counts_its_tokens(self):
        tmp = Path(tempfile.mkdtemp(prefix="orq-c-"))
        wt = tmp / "wt"
        wt.mkdir()
        orig = stream.run_supervised

        def fake(cmd, cwd, workspace, log, timeout, det, stall_s=600, env=None, poll_s=10):
            log.write_text(_assistant("m1", 1000, 30) + "\n")       # no final summary: it was stopped
            return stream.StreamRun(status="timeout", seconds=5.0, quiet=True)
        stream.run_supervised = fake
        try:
            r = cloud.execute("claude", "p", "sonnet", wt, sandboxed=False, supervisor={})
        finally:
            stream.run_supervised = orig
        self.assertFalse(r.ok)
        self.assertEqual((r.tokens_in, r.tokens_out, r.cache_read), (1012, 30, 1000))
        self.assertTrue(r.log.endswith(".ndjson"))


if __name__ == "__main__":
    unittest.main()
