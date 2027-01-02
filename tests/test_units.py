"""Unit tests. No GPU, no cloud: models and CLIs are replaced by fakes. Run: python3 -m unittest -v"""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orq import cloud, config, mcp, plan, policy, proc, sandbox, verify
from orq.opencode import LoopDetector, tool_calls
from orq.resources import GIB, MemoryManager

CFG = config.load(None) if False else copy.deepcopy(config.DEFAULTS)
config.validate(CFG)


def git_repo(files: dict) -> Path:
    d = Path(tempfile.mkdtemp(prefix="orq-t-"))
    for name, text in files.items():
        (d / name).parent.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(text)
    for c in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base"]):
        subprocess.run(["git", "-C", str(d), *c], check=True, capture_output=True)
    return d


class PolicyTest(unittest.TestCase):
    def test_ladder_resolves_roles(self):
        steps = policy.ladder(CFG)
        self.assertEqual(steps[0].model, CFG["executor"]["primary"])
        self.assertEqual([s.kind for s in steps], ["local", "advisor", "local", "local", "local", "cloud"])
        self.assertTrue(steps[2].with_hint and steps[3].fresh and steps[4].fresh)
        self.assertEqual([steps[3].model, steps[4].model], [CFG["executor"]["backup"], CFG["executor"]["backup2"]])

    def test_reviewer_is_never_the_authors_family(self):
        self.assertEqual(policy.reviewer(CFG, "kat-coder:35b"), "agy")
        self.assertEqual(policy.reviewer(CFG, "claude"), "agy")
        self.assertEqual(policy.reviewer(CFG, "agy"), "claude")
        self.assertEqual(policy.family(CFG, "gemma4:26b-a4b"), "google")
        self.assertEqual(policy.family(CFG, "gemma4:26b-a4b"), policy.family(CFG, "agy"))
        self.assertEqual(policy.family(CFG, "qwen3.6:35b-a3b"), "qwen")

    def test_gemma_is_never_reviewed_by_agy(self):
        # gemma and the models behind agy are both Google's: a gemma patch goes to Claude only.
        self.assertEqual(policy.reviewers(CFG, "gemma4:26b-a4b"), ["claude"])

    def test_default_executors_and_their_reviewers(self):
        ex = CFG["executor"]
        # qwen4 and kat-coder are both Qwen: agy, then Claude, may review them. gemma (Google) goes to Claude only.
        self.assertEqual([policy.family(CFG, ex[r]) for r in ("primary", "backup", "backup2")],
                         ["qwen", "qwen", "google"])
        self.assertEqual(policy.reviewers(CFG, ex["primary"]), ["agy", "claude"])
        self.assertEqual(policy.reviewers(CFG, ex["backup2"]), ["claude"])
        self.assertEqual(policy.family(CFG, "inkling-2-mini:latest"), "inkling")

    def test_risk_and_review(self):
        self.assertEqual(policy.risk(CFG, 10, ["src/app.py"]), "low")
        self.assertEqual(policy.risk(CFG, 10, ["src/auth/login.py"]), "high")
        self.assertEqual(policy.risk(CFG, 999, ["a.py"]), "high")
        self.assertFalse(policy.needs_review(CFG, "low", escalated=False))
        self.assertTrue(policy.needs_review(CFG, "low", escalated=True))

    def test_a_task_without_hidden_tests_is_reviewed(self):
        # F5, 2026-12-09: with a compile-only gate, 11 of 38 patches orq called `passed` were wrong, and the risk
        # rule rated every one of them low, so not one reached a reviewer.
        self.assertFalse(policy.needs_review(CFG, "low", False, has_acceptance=True))
        self.assertTrue(policy.needs_review(CFG, "low", False, has_acceptance=False))
        off = copy.deepcopy(CFG)
        off["review"]["require_without_acceptance"] = False
        self.assertFalse(policy.needs_review(off, "low", False, has_acceptance=False))
        never = copy.deepcopy(CFG)
        never["review"]["when"] = "never"
        self.assertFalse(policy.needs_review(never, "high", True, has_acceptance=False), "never means never")
        always = copy.deepcopy(CFG)
        always["review"]["when"] = "always"
        self.assertTrue(policy.needs_review(always, "low", False, has_acceptance=True))

    def test_a_missing_tool_does_not_raise(self):
        # claude and agy are optional (doctor, README). Before, Popen's FileNotFoundError came out of
        # cloud.ask_json and ended the task; now the agent is marked down and the next one is asked.
        r = proc.run(["orq-no-such-tool-39f1", "--help"], timeout=5)
        self.assertFalse(r.ok)
        self.assertIn("cannot run orq-no-such-tool-39f1", r.output)
        self.assertTrue(cloud.unavailable(r.output))

    def test_tampering_rules(self):
        self.assertEqual(policy.tampered(CFG, [("A", "tests/test_new.py"), ("M", "src/x.py")]), [])
        self.assertEqual(policy.tampered(CFG, [("M", "tests/test_x.py")]), [])          # judged by running it
        self.assertEqual(policy.modified_protected(CFG, [("M", "tests/test_x.py")]), ["tests/test_x.py"])
        self.assertEqual(policy.modified_protected(CFG, [("T", "tests/test_x.py")]), ["tests/test_x.py"])
        self.assertEqual(policy.tampered(CFG, [("D", ".agent-memory/gate.json")]), ["D .agent-memory/gate.json"])

    def test_protected_paths_match_at_any_depth(self):
        nested = [("D", "pkg/tests/test_a.py"), ("D", "services/api/test/test_b.py"), ("D", "sub/gate.json")]
        self.assertEqual(policy.tampered(CFG, nested), [f"D {p}" for _, p in nested])
        self.assertEqual(policy.modified_protected(CFG, [("M", "pkg/tests/test_a.py")]), ["pkg/tests/test_a.py"])
        # whole components only
        for p in ("latest/x.py", "src/contests/x.py", "mygate.json", "tests.py", "src/test_utils.py"):
            self.assertEqual(policy.tampered(CFG, [("D", p)]), [], p)
        # an entry without a trailing slash protects a file or a directory of that name
        cfg = {**CFG, "review": {**CFG["review"], "protected": ["spec"]}}
        self.assertEqual(policy.tampered(cfg, [("D", "spec/a.py"), ("D", "lib/spec"), ("D", "specs/a.py")]),
                         ["D spec/a.py", "D lib/spec"])

    def test_harness_paths(self):
        changed = [("A", "AGENTS.md"), ("A", "pkg/CLAUDE.md"), ("M", ".claude/settings.json"),
                   ("A", "sub/.opencode/plugin/x.js"), ("D", "GEMINI.md"), ("A", "opencode.json"),
                   ("A", ".pi/settings.json"),
                   ("M", "docs/agents.md"), ("A", "AGENTS.md.bak"), ("M", "src/claude.py"), ("A", ".agent-memory/x")]
        self.assertEqual(policy.harness_changed(CFG, changed),
                         ["A AGENTS.md", "A pkg/CLAUDE.md", "M .claude/settings.json", "A sub/.opencode/plugin/x.js",
                          "D GEMINI.md", "A opencode.json", "A .pi/settings.json"])
        self.assertEqual(policy.harness_changed({"review": {"harness_paths": []}}, changed), [])

    def test_budget(self):
        self.assertTrue(policy.within_budget(CFG, "claude", 0))
        self.assertFalse(policy.within_budget(CFG, "claude", CFG["budget"]["claude_calls_per_day"]))


class ConfigTest(unittest.TestCase):
    def test_backup_must_differ(self):
        bad = copy.deepcopy(CFG)
        bad["executor"]["backup"] = bad["executor"]["primary"]
        with self.assertRaises(ValueError):
            config.validate(bad)

    def test_backup2_must_differ_and_is_optional(self):
        for role in ("primary", "backup"):
            bad = copy.deepcopy(CFG)
            bad["executor"]["backup2"] = bad["executor"][role]
            with self.assertRaises(ValueError):
                config.validate(bad)
        ok = copy.deepcopy(CFG)
        ok["executor"]["backup2"] = ""
        config.validate(ok)

    def test_advisor_effort_is_checked(self):
        config.validate(CFG)                                     # defaults: Claude at high, agy and OpenRouter none
        self.assertEqual([s.effort for s in policy.ladder(CFG) if s.kind == "advisor"], ["high"])
        for entry in ({"agent": "claude", "model": "opus", "effort": "huge"},
                      {"agent": "openrouter", "model": "auto", "effort": "high"}):
            bad = copy.deepcopy(CFG)
            bad["advisor_fallback"] = [entry]
            with self.assertRaises(ValueError):
                config.validate(bad)

    def test_toml_override(self):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write('[executor]\nbackup = "inkling-2-mini:latest"\n')
        self.assertEqual(config.load(f.name)["executor"]["backup"], "inkling-2-mini:latest")

    def test_harness_and_first_edit_validation(self):
        self.assertEqual(CFG["executor"]["harness"], "pi")
        self.assertEqual(CFG["supervisor"]["first_edit_s"], 420)
        ok = copy.deepcopy(CFG)
        ok["executor"]["harness"] = "opencode"
        config.validate(ok)
        bad_h = copy.deepcopy(CFG)
        bad_h["executor"]["harness"] = "unknown"
        with self.assertRaises(ValueError):
            config.validate(bad_h)
        bad_fe = copy.deepcopy(CFG)
        bad_fe["supervisor"]["first_edit_s"] = -1
        with self.assertRaises(ValueError):
            config.validate(bad_fe)


class AbortTest(unittest.TestCase):
    def test_abort_marks_unfinished_tasks_and_keeps_finished_ones(self):
        from orq import cli
        from orq.state import State
        cfg = copy.deepcopy(CFG)
        cfg["paths"]["state"] = tempfile.mkdtemp(prefix="orq-abort-")
        st = State(Path(cfg["paths"]["state"]) / "orq.db")
        st.add_run("r1", "plan.json", "/repo")                   # no pgid: there is no worker to stop
        st.set_task("r1", "done", "passed", branch="orq/r1/done")
        st.set_task("r1", "busy", "running", branch="orq/r1/busy", worktree="/wt")
        st.set_task("r1", "next", "pending")
        out = cli.abort(cfg, "r1")
        self.assertEqual(sorted(out["tasks_aborted"]), ["busy", "next"])
        tasks = {t["task_id"]: t for t in st.tasks("r1")}
        self.assertEqual({k: t["status"] for k, t in tasks.items()},
                         {"done": "passed", "busy": "aborted", "next": "aborted"})
        self.assertEqual(tasks["busy"]["branch"], "orq/r1/busy")         # branch and detail are kept
        self.assertEqual(tasks["busy"]["detail"]["worktree"], "/wt")
        self.assertEqual(st.run("r1")["status"], "aborted")

    def test_abort_logs_the_cloud_round_it_killed(self):
        from orq import cli
        from orq.state import State
        cfg = copy.deepcopy(CFG)
        cfg["paths"]["state"] = tempfile.mkdtemp(prefix="orq-abort-")
        st = State(Path(cfg["paths"]["state"]) / "orq.db")
        st.add_run("r1", "plan.json", "/repo")
        st.set_task("r1", "busy", "running")
        wts = Path(cfg["paths"]["state"]) / "runs" / "r1" / "worktrees"
        wts.mkdir(parents=True)
        msg = {"type": "assistant", "message": {"id": "m1", "usage": {
            "input_tokens": 1, "cache_read_input_tokens": 600, "cache_creation_input_tokens": 50,
            "output_tokens": 9}}}
        (wts / "busy.claude-213551.ndjson").write_text(json.dumps(msg) + "\n")
        logged = wts / "busy.claude-200000.ndjson"           # a round that finished: it has its event already
        logged.write_text(json.dumps(msg) + "\n")
        st.event("cloud_round", "r1", "busy", "claude", "sonnet", 651, 9, 1, "ok", log=str(logged))
        out = cli.abort(cfg, "r1")
        self.assertEqual(out["cloud_rounds_recovered"], 1)
        ev = [e for e in st.events("r1") if e["kind"] == "cloud_round" and e["outcome"] == "aborted"]
        self.assertEqual([(e["task_id"], e["tokens_in"], e["tokens_out"]) for e in ev], [("busy", 651, 9)])
        self.assertEqual(cli.abort(cfg, "r1")["cloud_rounds_recovered"], 0)    # a second abort adds nothing


class FakeOllama:
    def __init__(self, loaded, files, server_context=131072):
        self._loaded, self.files, self.unloaded = dict(loaded), files, []
        self.server_context = server_context
        self.contexts = dict.fromkeys(loaded, server_context)

    def loaded(self):
        return dict(self._loaded)

    def ps(self):
        return {m: (size, self.contexts.get(m, self.server_context)) for m, size in self._loaded.items()}

    def load(self, m):                      # as Ollama does for /v1 and for a request without options
        self._loaded.setdefault(m, self.files[m])
        self.contexts[m] = self.server_context

    def file_size(self, m):
        return self.files[m]

    def unload(self, m):
        self.unloaded.append(m)
        self._loaded.pop(m, None)


class MemoryTest(unittest.TestCase):
    def mm(self, loaded, free_gib):
        d = Path(tempfile.mkdtemp())
        o = FakeOllama(loaded, {"a": 20 * GIB, "b": 18 * GIB, "c": 20 * GIB})
        return MemoryManager(d, o, reserve_gib=16, meminfo=lambda: int(free_gib * GIB)), o

    def test_fits_without_eviction(self):
        m, _ = self.mm({}, 100)
        self.assertEqual(m.plan_evictions("a"), (True, []))

    def test_evicts_only_models_orq_owns(self):
        m, o = self.mm({"b": 25 * GIB, "x-user-model": 30 * GIB}, 40)
        d = m._load(); d["owned"]["b"] = time.time(); m._save(d)
        fits, evict = m.plan_evictions("a")          # need 29 GiB, free 24 -> unload b (owned), never x-user-model
        self.assertTrue(fits)
        self.assertEqual(evict, ["b"])

    def test_queues_when_only_foreign_models_hold_memory(self):
        m, _ = self.mm({"x-user-model": 60 * GIB}, 30)
        self.assertEqual(m.plan_evictions("a"), (False, []))
        with self.assertRaises(TimeoutError):
            m.ensure("a", wait_s=0, poll_s=0)

    def test_never_unloads_a_model_someone_else_loaded(self):
        m, o = self.mm({"a": 23 * GIB}, 100)       # the user's session already has "a" loaded
        m.ensure("a", wait_s=0)
        m.learn("a")
        self.assertEqual(m.release_idle(), [])
        self.assertEqual(o.unloaded, [])

    def test_releases_what_it_loaded(self):
        m, o = self.mm({}, 100)
        m.ensure("a", wait_s=0)
        o._loaded["a"] = 23 * GIB                  # Ollama loaded it for orq's round
        self.assertEqual(m.release_idle(), ["a"])
        self.assertEqual(m._load()["owned"], {})

    def test_learns_real_size(self):
        m, o = self.mm({"a": 23 * GIB}, 100)
        m.learn("a")
        self.assertEqual(m.need("a"), 23 * GIB)

    def test_a_learned_size_below_the_file_size_is_not_believed(self):
        # Ollama 0.40.25 reported 2.1 GiB for gemma4:26b-a4b, which has 20.4 GiB on the GPU (2026-12-25)
        m, o = self.mm({"a": int(2.1 * GIB)}, 30)    # 14 GiB free after the reserve; the file of "a" has 20
        m.learn("a")
        self.assertEqual(m.need("a"), 20 * GIB)
        o._loaded.clear()
        self.assertEqual(m.plan_evictions("a"), (False, []))

    def test_a_size_learned_at_a_smaller_context_is_not_used_for_a_larger_one(self):
        m, o = self.mm({"a": 21 * GIB}, 100)
        o.contexts["a"] = 32768
        m.learn("a")
        self.assertEqual(m._load()["sizes"], {"a@32768": 21 * GIB})
        self.assertEqual(m.need("a"), 29 * GIB)      # the estimate for 131072, as before any load
        o._loaded["a"] = 31 * GIB
        m.learn("a")                                 # more than the estimate, still at 32768: a lower bound
        self.assertEqual(m.need("a"), 31 * GIB)
        o._loaded["a"], o.contexts["a"] = 24 * GIB, 131072
        m.learn("a")
        self.assertEqual(m.need("a"), 24 * GIB)
        m.context = 65536                            # a size learned at a larger context is enough
        self.assertEqual(m.need("a"), 24 * GIB)

    def test_sizes_without_a_context_are_ignored(self):
        m, _ = self.mm({}, 100)
        m._save({"sizes": {"a": 1 * GIB, "a:x@32768": 2 * GIB}, "owned": {}})   # an old key and another model
        self.assertEqual(m.need("a"), 29 * GIB)

    def test_load_returns_the_context_of_the_server_not_of_another_program(self):
        m, o = self.mm({"a": 21 * GIB}, 100)
        o.contexts["a"], o.server_context = 8192, 32768     # someone loaded it with num_ctx 8192
        self.assertEqual(m.load("a"), 32768)

    def test_ollama_load_sends_no_options_and_ps_reads_the_context(self):
        from orq.resources import Ollama
        sent = []
        o = Ollama()
        def req(path, body=None, timeout=30):
            sent.append((path, body))
            # /api/ps as Ollama 0.40.25 answers it; "old" stands for a server that does not report the context
            return {"models": [{"name": "a", "size": 5, "context_length": 32768}, {"name": "old", "size": 7}]}
        o._req = req
        o.load("a")
        self.assertEqual(sent, [("/api/generate", {"model": "a"})])
        self.assertEqual(o.ps(), {"a": (5, 32768), "old": (7, 0)})
        self.assertEqual(o.loaded(), {"a": 5, "old": 7})

    def test_a_model_in_use_by_another_slot_is_never_evicted(self):
        m, o = self.mm({"b": 25 * GIB}, 40)          # "a" needs 29 GiB, 24 free: only evicting b would make room
        d = m._load(); d["owned"]["b"] = time.time(); m._save(d)
        with m.slot("b"):                            # another task's round is running on b
            self.assertEqual(m.busy_models(), {"b"})
            with self.assertRaises(TimeoutError):
                m.ensure("a", wait_s=0, poll_s=0)
            self.assertEqual(o.unloaded, [])
            self.assertEqual(m.release_idle(), [])   # nor at the end of another run
        self.assertEqual(m.busy_models(), set())     # the slot is free again
        m.ensure("a", wait_s=0, poll_s=0)
        self.assertEqual(o.unloaded, ["b"])

    def test_slots_limit_parallel_rounds(self):
        m, _ = self.mm({}, 100)
        m.max_parallel = 1
        with m.slot() as s:
            self.assertEqual(s, 0)
            with self.assertRaises(TimeoutError):
                with m.slot(wait_s=0):
                    pass


class SupervisorTest(unittest.TestCase):
    def test_repeat_loop(self):
        d = LoopDetector(repeat=3, idle_s=999)
        self.assertIsNone(d.check(["gate:{}", "gate:{}"], "h1"))
        self.assertIn("loop", d.check(["edit:{}", "gate:{}", "gate:{}", "gate:{}"], "h1"))

    def test_a_cycle_of_different_calls_is_a_loop(self):
        def check(calls):
            return LoopDetector(repeat=3, idle_s=999).check(calls, "h1")
        self.assertEqual(check(["x", *["a", "b", "c"] * 3]), "loop: the same 3 tool calls 3 times in a row")
        self.assertIn("loop", check(["a", "b"] * 3) or "")
        self.assertIn("loop", check(["a", "a", "b"] * 3) or "", "a call may come twice in one turn of the cycle")
        self.assertIn("loop", check([*["a", "b", "c"] * 3, "a"]) or "", "the check can come in the middle of a turn")
        self.assertIn("loop", check([str(i) for i in range(20)] * 3) or "", "a long cycle")
        self.assertIsNone(check(["a", "b", "c"] * 2), "two turns are not enough")
        self.assertIsNone(check(["a", "b", "c", "a", "b", "c", "a", "b"]), "the third turn is not complete")
        self.assertIsNone(check([*["a", "b", "c"] * 3, "d"]), "it is over")
        self.assertIsNone(check([]))

    def test_the_same_checks_between_different_edits_are_not_a_loop(self):
        calls = [c for i in range(6) for c in (f"edit:{i}", "read:m.py", "bash:pytest")]
        self.assertIsNone(LoopDetector(repeat=3, idle_s=999).check(calls, "h1"))

    def test_loop_repeat_zero_still_turns_the_rule_off(self):
        self.assertIsNone(LoopDetector(repeat=0, idle_s=999).check(["a"] * 9, "h1"))

    def test_idle_after_change(self):
        d = LoopDetector(repeat=3, idle_s=0)
        d.check([], "h1")
        d.check([], "h2")            # a change happened
        time.sleep(0.01)
        self.assertIn("idle", d.check(["a", "b"], "h2"))

    def test_first_edit_timeout_triggers_only_when_unchanged(self):
        d = LoopDetector(repeat=3, idle_s=999, first_edit_s=0.01)
        self.assertIsNone(d.check([], "h1"))
        time.sleep(0.02)
        self.assertIn("no_first_edit", d.check([], "h1"))

        d2 = LoopDetector(repeat=3, idle_s=999, first_edit_s=0.01)
        d2.check([], "h1")
        d2.check([], "h2")           # a file changed: first_edit_s no longer triggers
        time.sleep(0.02)
        self.assertIsNone(d2.check([], "h2"))

        d3 = LoopDetector(repeat=3, idle_s=999, first_edit_s=0)
        d3.check([], "h1")
        time.sleep(0.02)
        self.assertIsNone(d3.check([], "h1"))

    def test_tool_call_signatures(self):
        msgs = [{"content": [{"type": "text", "text": "x"},
                             {"type": "tool", "name": "shell", "state": {"input": {"command": "ls"}}}]}]
        self.assertEqual(tool_calls(msgs), ['shell:{"command": "ls"}'])

    def test_opencode_long_calls_that_differ_at_the_end_are_different(self):
        def sigs(*ends):
            return tool_calls([self._message(*("x" * 2000 + e for e in ends))])
        self.assertEqual(len(set(sigs("1", "2", "3"))), 3)
        self.assertEqual(len(set(sigs("1", "1", "1"))), 1)
        self.assertLess(len(sigs("1")[0]), 600, "a signature stays short")

    @staticmethod
    def _message(*commands, status="completed"):
        """An assistant message as OpenCode 2.6.7 returns it. While a call is streamed its input is ""."""
        return {"type": "assistant", "content": [
            {"type": "tool", "name": "shell",
             "state": {"status": status, "input": "" if status == "streaming" else {"command": c}}} for c in commands]}

    def test_opencode_messages_come_newest_first_but_their_parts_oldest_first(self):
        msgs = [{"type": "idle"}, self._message("c", "d"), self._message("a", "b"), {"type": "user", "text": "go"}]
        self.assertEqual(tool_calls(msgs), [f'shell:{{"command": "{c}"}}' for c in "abcd"])

    def test_opencode_loop_is_looked_for_in_the_latest_calls(self):
        gate, other = [self._message("gate")] * 3, [self._message("a"), self._message("b")]
        self.assertIn("loop", LoopDetector(repeat=3, idle_s=999).check(tool_calls(gate + other), "h1") or "")
        self.assertIsNone(LoopDetector(repeat=3, idle_s=999).check(tool_calls(other + gate), "h1"), "it is over")

    def test_opencode_calls_still_being_written_are_not_a_loop(self):
        msgs = [self._message("a", "b", "c", status="streaming"), self._message("x")]
        self.assertEqual(tool_calls(msgs), ['shell:{"command": "x"}'])
        self.assertIsNone(LoopDetector(repeat=3, idle_s=999).check(tool_calls(msgs), "h1"))


class ProcTest(unittest.TestCase):
    def test_timeout_kills_the_whole_group(self):
        r = proc.run(["bash", "-c", "sleep 300 & sleep 300; true"], timeout=1)
        self.assertEqual(r.status, "timeout")
        self.assertFalse(r.group_left)

    def test_normal_exit(self):
        r = proc.run(["bash", "-c", "echo hi"], timeout=10)
        self.assertTrue(r.ok)
        self.assertIn("hi", r.output)


class VerifyTest(unittest.TestCase):
    def setUp(self):
        self.repo = git_repo({"m.py": "def f():\n    return 1\n",
                              "tests/test_m.py": "import unittest\nfrom m import f\n"
                                                 "class T(unittest.TestCase):\n"
                                                 "    def test(self): self.assertEqual(f(), 1)\n"})
        self.acc = Path(tempfile.mkdtemp()) / "acc"
        (self.acc / "tests").mkdir(parents=True)
        (self.acc / "tests/test_hidden_m.py").write_text(
            "import unittest\nfrom m import f\nclass H(unittest.TestCase):\n"
            "    def test(self): self.assertEqual(f() + 1, 3)\n")
        self.cmd = "python3 -m unittest discover -s tests -p 'test_hidden*.py'"

    def test_gate(self):
        sb = sandbox.available()
        self.assertTrue(verify.gate(self.repo, ["python3 -m unittest discover -s tests"], sandboxed=sb).ok)
        self.assertFalse(verify.gate(self.repo, ["false"], sandboxed=sb).ok)

    def test_a_check_that_runs_out_of_time_is_not_a_failure(self):
        # A command that did not finish says nothing about the code. Check could not tell the two apart, so a
        # probe that ran out of time rejected the patch exactly like one that failed.
        slow = verify.probe(self.repo, "sleep 5", timeout=1, sandboxed=False)
        self.assertFalse(slow.ok)
        self.assertTrue(slow.timed_out)
        failed = verify.probe(self.repo, "false", timeout=10, sandboxed=False)
        self.assertFalse(failed.ok)
        self.assertFalse(failed.timed_out, "a command that failed is not a command that ran out of time")
        passed = verify.probe(self.repo, "true", timeout=10, sandboxed=False)
        self.assertTrue(passed.ok)
        self.assertFalse(passed.timed_out)

    def test_acceptance_must_fail_on_base_and_never_enters_worktree(self):
        sb = sandbox.available()
        self.assertTrue(verify.acceptance_fails_on_base(self.repo, "HEAD", self.acc, self.cmd, sandboxed=sb).ok)
        (self.repo / "m.py").write_text("def f():\n    return 2\n")
        self.assertTrue(verify.acceptance(self.repo, self.acc, self.cmd, sandboxed=sb).ok)
        self.assertFalse((self.repo / "tests/test_hidden_m.py").exists())

    def test_only_acceptance_with_network_flag_gets_the_network(self):
        seen = []
        real = sandbox.wrap
        def spy(cmd, rw=(), ro=(), no_network=False, **kw):
            seen.append(no_network)
            return real(cmd, rw=rw, ro=ro, no_network=no_network, **kw)
        from unittest import mock
        (self.repo / "m.py").write_text("def f():\n    return 2\n")
        with mock.patch.object(sandbox, "wrap", spy):
            verify.acceptance(self.repo, self.acc, self.cmd, sandboxed=True)
            verify.acceptance(self.repo, self.acc, self.cmd, sandboxed=True, network=True)
            verify.gate(self.repo, ["true"], sandboxed=True)
        self.assertEqual(seen, [True, False, True])

    def test_tree_hash_accepts_non_utf8_file_names(self):
        from orq.opencode import tree_hash
        before = tree_hash(self.repo)
        (self.repo / os.fsdecode(b"bad\xff")).write_text("x")
        self.assertNotEqual(tree_hash(self.repo), before)

    def test_copies_keep_dangling_symlinks(self):
        # ruff ships fuzz/corpus symlinks to generated files: copytree without symlinks=True crashed the run
        sb = sandbox.available()
        (self.repo / "dangling").symlink_to("does/not/exist")
        (self.repo / "m.py").write_text("def f():\n    return 2\n")
        self.assertTrue(verify.acceptance(self.repo, self.acc, self.cmd, sandboxed=sb).ok)
        self.assertTrue(verify.probe(self.repo, "test -L dangling", sandboxed=sb).ok)
        self.assertTrue(verify.original_tests_pass(self.repo, "HEAD", [], ["test -L dangling"], sandboxed=sb).ok)

    def test_git_works_inside_the_sandbox_in_an_orq_clone(self):
        if not sandbox.available():
            self.skipTest("bwrap not installed")
        from orq.engine import Engine
        clone = Path(tempfile.mkdtemp()) / "clone"
        Engine.workspace(Engine.__new__(Engine), self.repo, clone, "HEAD", "orq/t/x")
        r = verify.gate(clone, ["git status --short && git log --oneline -1", "git remote | wc -l | grep -qx 0"],
                        sandboxed=True)
        self.assertTrue(r.ok, r.output)

    def test_sandbox_has_no_network_and_no_home(self):
        if not sandbox.available():
            self.skipTest("bwrap not installed")
        r = verify.gate(self.repo, [f"ls {Path.home()}/AI_PROJECTS"], sandboxed=True)
        self.assertFalse(r.ok)

    def test_checks_get_an_empty_environment(self):
        if not sandbox.available():
            self.skipTest("bwrap not installed")
        os.environ["ORQ_TEST_SECRET_KEY"] = "s3cret"
        os.environ["ORQ_TEST_PASSED"] = "visible"
        try:
            sandbox.configure({"pass_env": ["ORQ_TEST_PASSED"], "env": {"ORQ_TEST_SET": "set"}})
            r = verify.gate(self.repo, ["env"], sandboxed=True)
            self.assertTrue(r.ok, r.output)
            self.assertNotIn("ORQ_TEST_SECRET_KEY", r.output)
            self.assertNotIn("s3cret", r.output)
            for line in ("ORQ_TEST_PASSED=visible", "ORQ_TEST_SET=set", f"HOME={Path.home()}", "PATH="):
                self.assertIn(line, r.output)
            # A probe is a command the reviewer wrote: same rule.
            self.assertNotIn("s3cret", verify.probe(self.repo, "env", sandboxed=True).output)
            # Agents are not checks: their CLIs need the caller's environment.
            self.assertNotIn("--clearenv", sandbox.wrap(["true"]))
        finally:
            del os.environ["ORQ_TEST_SECRET_KEY"], os.environ["ORQ_TEST_PASSED"]
            sandbox.configure({})

    def test_sandbox_sees_only_its_own_processes(self):
        if not sandbox.available():
            self.skipTest("bwrap not installed")
        # The host has far more processes than this; inside there is bwrap, bash and the pipeline.
        r = verify.gate(self.repo, ["test $(ls -d /proc/[0-9]* | wc -l) -lt 8"], sandboxed=True)
        self.assertTrue(r.ok, r.output)

    def test_hidden_tests_outside_home_and_tmp_are_masked(self):
        if not sandbox.available():
            self.skipTest("bwrap not installed")
        # /var/tmp is neither HOME nor /tmp: without the mask the read-only bind of / shows it.
        acc = Path(tempfile.mkdtemp(prefix="orq-acc-", dir="/var/tmp"))
        try:
            (acc / "tests").mkdir()
            (acc / "tests" / "test_hidden.py").write_text("SECRET = 1\n")
            self.assertTrue(verify.gate(self.repo, [f"cat {acc}/tests/test_hidden.py"], sandboxed=True).ok)
            sandbox.hide([acc, None])
            r = verify.gate(self.repo, [f"cat {acc}/tests/test_hidden.py"], sandboxed=True)
            self.assertFalse(r.ok, r.output)
            self.assertNotIn("--clearenv", sandbox.wrap(["true"]))
            self.assertIn(str(acc.resolve()), sandbox.wrap(["true"]))      # agents too, not only checks
            # The acceptance check itself still works: it runs on a copy, bound on purpose.
            (acc / "tests" / "test_hidden.py").write_text(
                "import unittest\nclass H(unittest.TestCase):\n    def test(self): self.assertTrue(True)\n")
            a = verify.acceptance(self.repo, acc, "python3 -m unittest discover -s tests -p 'test_hidden*.py'",
                                  sandboxed=True)
            self.assertTrue(a.ok, a.output)
        finally:
            sandbox.hide([])
            shutil.rmtree(acc, ignore_errors=True)

    def test_diff_stats(self):
        (self.repo / "m.py").write_text("def f():\n    return 2\n")
        (self.repo / "new.py").write_text("x = 1\n")
        lines, pairs, patch = verify.diff_stats(self.repo, "HEAD")
        self.assertEqual(dict((p, s) for s, p in pairs), {"m.py": "M", "new.py": "A"})
        self.assertEqual(lines, 3)

    def test_renaming_a_test_away_is_tampering(self):
        (self.repo / "tests/test_m.py").rename(self.repo / "old_test_m.py")
        _lines, pairs, _patch = verify.diff_stats(self.repo, "HEAD")
        self.assertEqual(sorted(pairs), [("A", "old_test_m.py"), ("D", "tests/test_m.py")])
        self.assertEqual(policy.tampered(CFG, pairs), ["D tests/test_m.py"])

    def test_deleting_nested_or_non_ascii_tests_is_tampering(self):
        repo = git_repo({"pkg/m.py": "", "pkg/tests/test_a.py": "", "tests/test_ação.py": "", "tests/te st.py": ""})
        for f in ("pkg/tests/test_a.py", "tests/test_ação.py", "tests/te st.py"):
            (repo / f).unlink()
        _lines, pairs, _patch = verify.diff_stats(repo, "HEAD")
        self.assertEqual(sorted(policy.tampered(CFG, pairs)),
                         ["D pkg/tests/test_a.py", "D tests/te st.py", "D tests/test_ação.py"])

    def test_moving_a_file_into_tests_is_not_tampering(self):
        (self.repo / "m.py").rename(self.repo / "tests/helper_m.py")
        _lines, pairs, _patch = verify.diff_stats(self.repo, "HEAD")
        self.assertEqual(policy.tampered(CFG, pairs), [])


class PlanTest(unittest.TestCase):
    def test_acceptance_inside_repo_is_rejected(self):
        repo = git_repo({"a.py": ""})
        (repo / "hidden").mkdir()
        p = repo.parent / f"{repo.name}-plan.json"
        p.write_text(json.dumps({"tasks": [{"id": "t1", "goal": "g", "gate": ["true"],
                                            "acceptance": {"dir": str(repo / "hidden"), "command": "true"}}]}))
        with self.assertRaises(ValueError):
            plan.load(p, repo)

    def test_valid_plan(self):
        repo = git_repo({"a.py": ""})
        p = repo.parent / f"{repo.name}-plan.json"
        p.write_text(json.dumps({"title": "x", "tasks": [{"id": "t1", "goal": "do it", "gate": ["true"]}]}))
        self.assertEqual(plan.load(p, repo).tasks[0].id, "t1")

    def _plan(self, tasks):
        repo = git_repo({"a.py": ""})
        p = repo.parent / f"{repo.name}-plan.json"
        p.write_text(json.dumps({"tasks": [{"goal": "g", "gate": ["true"], **t} for t in tasks]}))
        return p, repo

    def test_depends_on_is_read(self):
        p, repo = self._plan([{"id": "a"}, {"id": "b"}, {"id": "c", "depends_on": ["a", "b"]}])
        self.assertEqual([t.depends_on for t in plan.load(p, repo).tasks], [[], [], ["a", "b"]])

    def test_depends_on_must_name_an_earlier_task(self):
        for deps in (["zz"], ["b"], ["a", "a"], "a"):     # unknown, itself or later, duplicate, not a list
            p, repo = self._plan([{"id": "a"}, {"id": "b", "depends_on": deps}, {"id": "c"}])
            if deps == ["b"]:
                p, repo = self._plan([{"id": "a", "depends_on": ["b"]}, {"id": "b"}])
            with self.assertRaises(ValueError, msg=str(deps)):
                plan.load(p, repo)
        p, repo = self._plan([{"id": "a", "depends_on": ["a"]}])
        with self.assertRaises(ValueError):
            plan.load(p, repo)


    def test_lint_warns_on_long_files_without_an_anchor(self):
        repo = git_repo({"big.rs": "x\n" * 2500, "small.rs": "x\n" * 10})
        p = repo.parent / f"{repo.name}-plan.json"
        p.write_text(json.dumps({"tasks": [
            {"id": "a", "goal": "g", "gate": ["true"], "files": ["big.rs", "small.rs", "new.rs"]},
            {"id": "b", "goal": "g", "gate": ["true"], "files": ["big.rs:100-180", "big.rs::parse"]}]}))
        warns = plan.lint(plan.load(p, repo), repo, max_lines=2000)
        self.assertEqual(len(warns), 1)                       # anchored, short and new files do not warn
        self.assertTrue(warns[0].startswith("task a: big.rs has 2500 lines"))

    def test_split_anchor(self):
        self.assertEqual(plan.split_anchor("a/b.rs:10-20"), ("a/b.rs", "10-20"))
        self.assertEqual(plan.split_anchor("a/b.rs::run"), ("a/b.rs", "run"))
        self.assertEqual(plan.split_anchor("a/b.rs"), ("a/b.rs", ""))

    def test_anchored_files_tell_the_executor_where_to_start(self):
        from orq.engine import exec_prompt
        t = plan.Task("t", "g", [], ["true"], files=["big.rs::parse"])
        self.assertIn("start there", exec_prompt(t, "", [], None))
        self.assertNotIn("start there", exec_prompt(plan.Task("t", "g", [], ["true"], files=["a.rs"]), "", [], None))

class FailureSummaryTest(unittest.TestCase):
    def summary(self, out):
        from orq.engine import failure_summary
        return failure_summary("acceptance", out, "summary")

    def test_unittest_and_pytest_names(self):
        self.assertIn("test_x (h.H.test_x)", self.summary("FAIL: test_x (h.H.test_x)\n----\nAssertionError: 1 != 2"))
        s = self.summary("tests/test_a.py F\nFAILED tests/test_a.py::test_b - AssertionError: assert 1 == 2\n")
        self.assertIn("tests/test_a.py::test_b", s)
        self.assertNotIn("assert 1 == 2", s)

    def test_cargo_test_names_without_assertions(self):
        out = ("running 3 tests\ntest licenca::ok ... ok\ntest licenca::expira_no_fim_do_ano ... FAILED\n"
               "test hidden_f10::bloqueia_escritas ... FAILED\n\nfailures:\n\n---- licenca::expira_no_fim_do_ano "
               "stdout ----\nthread 'licenca::expira_no_fim_do_ano' panicked at src/x.rs:9:5:\n"
               "assertion `left == right` failed\n  left: 2026\n right: 2027\n")
        s = self.summary(out)
        self.assertIn("licenca::expira_no_fim_do_ano", s)
        self.assertIn("hidden_f10::bloqueia_escritas", s)
        self.assertNotIn("licenca::ok", s)
        self.assertNotIn("2027", s)                         # the expected value stays hidden

    def test_cargo_compile_errors_are_reported(self):
        out = ("   Compiling at-app v0.1.0\n"
               "error[E0599]: no function or associated item named `generate` found for struct `Key256` "
               "in the current scope\n  --> tests/hidden_acc_f10.rs:12:23\n   |\n"
               "error: could not compile `at-app` (test \"hidden_acc_f10\") due to 1 previous error\n")
        s = self.summary(out)
        self.assertIn("do not compile", s)
        self.assertIn("error[E0599]: no function or associated item named `generate`", s)
        self.assertNotIn("could not compile", s)            # cargo's closing line adds nothing

    def test_script_messages_marked_for_the_executor(self):
        out = ("running 21 tests\ntest result: ok.\nsecret expected value: 1230\n"
               "ACCEPTANCE: no test fails when the company NIF is pseudonymised too\n"
               "ACCEPTANCE: no test fails when the company NIF is pseudonymised too\n"
               "FAIL: something unittest-shaped\n")
        s = self.summary(out)
        self.assertIn("no test fails when the company NIF is pseudonymised too", s)
        self.assertEqual(s.count("company NIF"), 1)
        self.assertNotIn("1230", s)
        self.assertNotIn("unittest-shaped", s)          # marked lines win over guessed test names

    def test_nothing_recognised(self):
        self.assertIn("see the criteria", self.summary("something went wrong\n"))

    def test_other_modes_unchanged(self):
        from orq.engine import failure_summary
        self.assertIn("panicked", failure_summary("acceptance", "test a ... FAILED\npanicked", "full"))
        self.assertNotIn("a", failure_summary("acceptance", "test zz ... FAILED", "none").split(".")[0][-3:])
        self.assertTrue(failure_summary("gate", "error[E0599]: x", "summary").startswith("gate failed:"))


class CloudParseTest(unittest.TestCase):
    def test_agy_errors_are_reported(self):
        from orq import cloud
        q = cloud._parse(json.dumps({"status": "ERROR", "error": "Individual quota reached. Resets in 1h."}), 1)
        self.assertFalse(q.ok); self.assertTrue(cloud.unavailable(q.error))
        d = cloud._parse(json.dumps({"status": "SUCCESS", "response": "", "json_schema": {},
                                     "denied_actions": [{"action": "command", "display_name": "Bash"}]}), 1)
        self.assertFalse(d.ok); self.assertIn("Bash", d.error)
        ok = cloud._parse(json.dumps({"status": "SUCCESS", "json_schema": {},
                                      "structured_output": {"verdict": "APPROVE"}}), 1)
        self.assertTrue(ok.ok); self.assertEqual(ok.data["verdict"], "APPROVE")


class CliTest(unittest.TestCase):
    def test_worker_command_parses_with_a_config_file(self):
        """Regression (2026-12-01): --config was placed after the subcommand and the worker died at start."""
        from orq import cli
        cmd = cli.worker_cmd("r1", "/x/c.toml")
        args = cmd[cmd.index("orq") + 1:]
        self.assertEqual(args, ["--config", "/x/c.toml", "_worker", "r1"])
        self.assertEqual(cli.worker_cmd("r1", None)[-2:], ["_worker", "r1"])


class McpTest(unittest.TestCase):
    def test_protocol(self):
        cfg = copy.deepcopy(CFG)
        cfg["paths"]["state"] = tempfile.mkdtemp()
        init = mcp.handle(cfg, None, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(init["result"]["serverInfo"]["name"], "orq")
        self.assertIsNone(mcp.handle(cfg, None, {"jsonrpc": "2.0", "method": "notifications/initialized"}))
        listed = mcp.handle(cfg, None, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [t["name"] for t in listed["result"]["tools"]]
        self.assertIn("orq_run_start", names)
        st = mcp.handle(cfg, None, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                    "params": {"name": "orq_status", "arguments": {}}})
        self.assertEqual(json.loads(st["result"]["content"][0]["text"]),
                         {"runs": [], "waiting": []})   # what a phone asks for first
        self.assertIn("orq_approve", names)
        bad = mcp.handle(cfg, None, {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                     "params": {"name": "orq_run_start",
                                                "arguments": {"plan": "rel.json", "repo": "."}}})
        self.assertTrue(bad["result"]["isError"])


class OpenCodeIsolationTest(unittest.TestCase):
    def test_oc_server_isolates_xdg_config_and_sets_output_limit(self):
        from orq import opencode
        root = Path(tempfile.mkdtemp(prefix="orq-oc-"))
        srv = opencode.OcServer(root, 47999, sandboxed=True, models=("qwen4:35b-a3b",),
                                output_limit=16384, context_limit=131072)
        env = srv.env()
        self.assertEqual(env["XDG_CONFIG_HOME"], str((root / "config").resolve()))
        cfg_file = root / "config" / "opencode" / "opencode.json"
        self.assertTrue(cfg_file.is_file())
        data = json.loads(cfg_file.read_text())
        self.assertEqual(data["mcp"], {})
        model_cfg = data["provider"]["ollama"]["models"]["qwen4:35b-a3b"]
        self.assertEqual(model_cfg["limit"], {"context": 131072, "output": 16384})

        captured = []
        orig_wrap = opencode.sandbox.wrap
        opencode.sandbox.wrap = lambda cmd, rw=(), ro=(), no_network=False, **kw: captured.append((cmd, rw, ro)) or cmd
        orig_popen = opencode.subprocess.Popen
        class FakeProc:
            pid = 1
            def poll(self): return 1
        opencode.subprocess.Popen = lambda *a, **k: FakeProc()
        try:
            with self.assertRaises(RuntimeError):
                srv.start(wait=0.01)
        finally:
            opencode.sandbox.wrap = orig_wrap
            opencode.subprocess.Popen = orig_popen
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0][2], ())


class PiAdapterTest(unittest.TestCase):
    def test_models_config_and_clean_env(self):
        import os

        from orq import pi
        root = Path(tempfile.mkdtemp(prefix="orq-pi-"))
        cfg_file = pi.write_models_config(root / "pi", "qwen4:35b-a3b", context_limit=65536, output_limit=8192)
        data = json.loads(cfg_file.read_text())
        prov = data["providers"]["ollama"]
        self.assertEqual(prov["baseUrl"], "http://127.0.0.1:11434/v1")
        self.assertEqual(prov["compat"], {"supportsDeveloperRole": False, "supportsReasoningEffort": False})
        self.assertEqual(prov["models"][0]["contextWindow"], 65536)
        self.assertEqual(prov["models"][0]["maxTokens"], 8192)

        old = os.environ.get("HTTP_PROXY")
        os.environ["HTTP_PROXY"] = "http://127.0.0.1:8888"
        try:
            env = pi.clean_env(root / "pi")
        finally:
            if old is None:
                os.environ.pop("HTTP_PROXY", None)
            else:
                os.environ["HTTP_PROXY"] = old
        self.assertNotIn("HTTP_PROXY", env)
        self.assertEqual(env["NO_PROXY"], "127.0.0.1,localhost")
        self.assertEqual(env["PI_CODING_AGENT_DIR"], str((root / "pi").resolve()))
        self.assertEqual(env["PI_OFFLINE"], "1")

    def test_pi_compaction_settings_fit_the_context(self):
        from orq import pi
        for ctx, want in ((131072, (16384, 20000)),       # Pi's own defaults
                          (32768, (12288, 8192)), (65536, (16384, 16384))):
            d = Path(tempfile.mkdtemp(prefix="orq-pi-"))
            pi.write_models_config(d, "m", context_limit=ctx)
            c = json.loads((d / "settings.json").read_text())["compaction"]
            self.assertEqual((c["reserveTokens"], c["keepRecentTokens"]), want)
            self.assertLess(c["keepRecentTokens"], ctx - c["reserveTokens"])   # below what triggers the next one

    def cuts(self, *messages):
        from orq import pi
        log = Path(tempfile.mkdtemp(prefix="orq-cut-")) / "log.ndjson"
        log.write_text("".join(json.dumps({"type": "message_end", "message": {
            "role": "assistant", "stopReason": reason, "errorMessage": error,
            "usage": {"input": inp, "output": out, "cacheRead": cache}}}) + "\n"
            for reason, inp, out, cache, error in messages))
        return pi.context_cuts(log, 16384)

    def test_context_cuts_in_recorded_rounds(self):
        # The last messages of real F8 rounds (2026-12-23): Ollama gave 32768 tokens, Pi believed in 131072.
        self.assertEqual(self.cuts(("toolUse", 300, 200, 30000, None), ("length", 311, 181, 32276, None)), 1)
        self.assertEqual(self.cuts(("length", 109, 6040, 26619, None)), 1)
        self.assertEqual(self.cuts(("length", 31059, 598, 1109, None), ("length", 232, 369, 32166, None)), 2)
        self.assertEqual(self.cuts(("stop", 49, 436, 31884, None)), 0)          # nearly full, but complete

    def test_context_cuts_when_pi_knows_the_real_context(self):
        # Pi then lowers max_tokens to the room left, minus a margin: the answer ends well below 32768 in total.
        self.assertEqual(self.cuts(("length", 500, 4200, 23500, None)), 1)
        # Ollama 0.40.25's answer to a prompt that does not fit (2026-12-23), and errors that are something else.
        self.assertEqual(self.cuts(("error", 0, 0, 0, "400: request (40012 tokens) exceeds the available context "
                                                      "size (32768 tokens), try increasing it")), 1)
        self.assertEqual(self.cuts(("error", 0, 0, 0, "500 internal error"), ("error", 0, 0, 0, None)), 0)
        self.assertEqual(self.cuts(("length", 900, 16384, 9000, None)), 0)      # the output limit, not the context

    def test_context_cuts_in_an_opencode_session(self):
        from orq import opencode
        # Message shapes of OpenCode 2.6.7, captured with a fake model server (2026-12-23).
        def m(finish, out=60, reasoning=0, error=None):
            return {"type": "assistant", "finish": finish, "tokens": {"input": 13794, "output": out,
                    "reasoning": reasoning}} | ({"error": {"type": "provider.invalid-request", "message": error}}
                                                if error else {})
        full = "request (35467 tokens) exceeds the available context size (32768 tokens), try increasing it"
        self.assertEqual(opencode.context_cuts([m("tool-calls"), m("length"), {"type": "user"}], 16384), 1)
        self.assertEqual(opencode.context_cuts([m("error", error=full), m("error", error="boom")], 16384), 1)
        self.assertEqual(opencode.context_cuts([m("length", 6384, 10000), m("stop")], 16384), 0)

    def test_all_messages_of_an_opencode_session_are_read(self):
        from orq import opencode
        srv = opencode.OcServer(Path(tempfile.mkdtemp(prefix="orq-oc-")), 47998)
        msgs, asked = list(range(5)), []
        def api(_method, path):             # a page and a cursor to the next one, as OpenCode 2.6.7 answers
            asked.append(path)
            i = int(path.partition("cursor=")[2] or 0)
            return {"data": msgs[i:i + 2], "cursor": {"next": str(i + 2)}}
        srv.api = api
        self.assertEqual(srv.all_messages("s", page=2), msgs)
        self.assertEqual(len(asked), 3)

    def test_pi_ro_paths_includes_home_prefix(self):
        from orq import pi
        fake_bin = Path.home() / ".npm-global" / "bin" / "pi"
        self.assertEqual(pi.pi_ro_paths(str(fake_bin)), (Path.home() / ".npm-global",))
        self.assertEqual(pi.pi_ro_paths("/usr/local/bin/pi"), ())

    def test_parse_usage_sums_assistant_turns(self):
        from orq import pi
        ndjson = Path(tempfile.mkdtemp()) / "pi.ndjson"
        lines = [
            json.dumps({"type": "message_end", "message": {"role": "system", "usage": {"input": 999}}}),
            json.dumps({"type": "message_end", "message": {"role": "assistant",
                                                            "usage": {"input": 100, "output": 20, "cacheRead": 50}}}),
            "not json",
            json.dumps({"type": "message_end", "message": {"role": "assistant",
                                                            "usage": {"input": 300, "output": 40, "cacheRead": 150}}}),
        ]
        ndjson.write_text("\n".join(lines))
        self.assertEqual(pi.parse_usage(ndjson), {"input": 400, "output": 60, "cache_read": 200})

    def test_run_round_uses_isolated_flags_and_sandbox(self):
        from orq import pi, stream
        tmp = Path(tempfile.mkdtemp(prefix="orq-pir-"))
        wt = tmp / "wt"
        wt.mkdir()
        captured = {}
        orig_wrap = pi.sandbox.wrap
        orig_run = stream.run_supervised
        orig_ro = pi.pi_ro_paths
        pi.sandbox.wrap = lambda cmd, rw=(), ro=(), no_network=False, **kw: captured.update(
            wrap_rw=rw, wrap_ro=ro) or cmd
        pi.pi_ro_paths = lambda: (Path("/opt/pi-prefix"),)

        def fake_supervised(cmd, cwd, ws, log, timeout, detector=None, stall_s=600, env=None, **_kw):
            captured.update(cmd=cmd, cwd=cwd, log=log, timeout=timeout, stall_s=stall_s, env=env)
            log.write_text(json.dumps({"type": "message_end", "message": {"role": "assistant",
                                                                          "usage": {"input": 12, "output": 5,
                                                                                    "cacheRead": 3}}}) + "\n")
            return stream.StreamRun(status="exit:0", seconds=2.5, quiet=True)

        stream.run_supervised = fake_supervised
        try:
            rnd = pi.run_round(tmp / "srv", "qwen4:35b-a3b", wt, "fix bug", "r1-t1-1", 900,
                               detector=LoopDetector(3, 240, 420), stall_s=600, sandboxed=True)
        finally:
            pi.sandbox.wrap = orig_wrap
            stream.run_supervised = orig_run
            pi.pi_ro_paths = orig_ro

        self.assertEqual(captured["cmd"][:4], ["pi", "-p", "--mode", "json"])
        self.assertIn("--no-session", captured["cmd"])
        self.assertIn("--offline", captured["cmd"])
        self.assertEqual(captured["wrap_ro"], (Path("/opt/pi-prefix"),))
        self.assertTrue((tmp / "srv" / "pi" / "models.json").is_file())
        self.assertEqual(rnd.status, "exit:0")
        self.assertTrue(rnd.safe)
        self.assertEqual(rnd.tokens, {"input": 12, "output": 5, "cache_read": 3})


class DoctorTest(unittest.TestCase):
    def test_doctor_checks_configured_harness(self):
        from orq import cli
        seen = []
        orig_which = cli.shutil.which
        orig_ollama = __import__("orq.resources", fromlist=["Ollama"]).Ollama
        class FakeOl:
            def _req(self, _p):
                return {"models": [{"name": "qwen4:35b-a3b"}, {"name": "kat-coder:35b"}, {"name": "gemma4:26b-a4b"}]}
        cli.shutil.which = lambda name: seen.append(name) or f"/bin/{name}"
        import orq.resources as res_mod
        res_mod.Ollama = FakeOl
        try:
            d_pi = cli.doctor(CFG)
            cfg_oc = copy.deepcopy(CFG)
            cfg_oc["executor"]["harness"] = "opencode"
            d_oc = cli.doctor(cfg_oc)
        finally:
            cli.shutil.which = orig_which
            res_mod.Ollama = orig_ollama
        self.assertIn("pi", d_pi)
        self.assertNotIn("opencode", d_pi)
        self.assertIn("opencode", d_oc)
        self.assertIn("pi", seen)
        self.assertIn("opencode", seen)


@unittest.skipUnless(sandbox.available(), "needs bwrap")
class ClaudeInHomeTest(unittest.TestCase):
    """The official installer puts `claude` in ~/.local, and the sandbox empties the home directory. On 2026-12-21
    that made every Claude call fail with "output is not JSON" while doctor said true."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="orq-home-"))
        self.versions = self.home / ".local/share/claude/versions"
        (self.home / ".local/bin").mkdir(parents=True)
        self.versions.mkdir(parents=True)
        self.secret = self.home / ".local/share/keyrings/login.keyring"
        self.secret.parent.mkdir()
        self.secret.write_text("secret")
        self.cli = self.versions / "9.9"
        self.link = self.home / ".local/bin/claude"
        self.link.symlink_to(self.cli)
        self.install("#!/bin/sh\n"
                     f"[ -e '{self.secret}' ] && seen=yes || seen=no\n"
                     'printf \'{"structured_output": {"secret_seen": "%s"}}\\n\' "$seen"\n')
        env = mock.patch.dict(os.environ, {"HOME": str(self.home),
                                           "PATH": f"{self.home}/.local/bin:/usr/local/bin:/usr/bin:/bin"})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(shutil.rmtree, self.home, True)

    def install(self, script):
        self.cli.write_text(script)
        self.cli.chmod(0o755)

    def test_a_claude_in_the_home_directory_runs_and_its_neighbours_stay_hidden(self):
        r = cloud.claude_json("p", {"type": "object"}, "opus", self.home / ".local/bin", timeout=20)
        self.assertTrue(r.ok, r.error + r.text)
        self.assertEqual(r.data, {"secret_seen": "no"})
        self.assertIs(cloud.claude_starts(), True)

    def test_only_the_directory_of_the_binary_is_bound(self):
        self.assertEqual(sandbox.program("claude"), (str(self.cli.resolve()), (self.versions.resolve(),)))
        self.assertEqual(sandbox.program("sh"), ("sh", ()), "a system program is already visible")
        self.assertEqual(sandbox.program("orq-no-such-tool-39f1"), ("orq-no-such-tool-39f1", ()))
        self.link.unlink()
        shutil.move(self.cli, self.home / "claude")
        with mock.patch.dict(os.environ, {"PATH": str(self.home)}):
            f = (self.home / "claude").resolve()
            self.assertEqual(sandbox.program("claude"), (str(f), (f,)), "never the whole home directory")

    def test_a_claude_that_cannot_start_is_unavailable_and_doctor_says_so(self):
        self.link.unlink()                    # on PATH nowhere: bwrap cannot start it
        r = cloud.claude_json("p", {"type": "object"}, "opus", self.home / ".local/bin", timeout=20)
        self.assertFalse(r.ok)
        self.assertTrue(cloud.unavailable(r.error), r.error)
        self.assertIn("inside the sandbox", cloud.claude_starts())

    def test_a_bad_answer_is_still_a_bad_answer(self):
        self.install("#!/bin/sh\necho 'file not found, sorry'\n")
        r = cloud.claude_json("p", {"type": "object"}, "opus", self.home / ".local/bin", timeout=20)
        self.assertEqual(r.error, "output is not JSON")
        self.assertFalse(cloud.unavailable(r.error))


if __name__ == "__main__":
    unittest.main()


class StatsTest(unittest.TestCase):
    def test_cloud_tokens_split_fresh_input_and_count_per_passed_task(self):
        from orq import stats
        def ev(run, task, agent, tin, tout, outcome="ok", **d):
            return {"run_id": run, "task_id": task, "kind": "advisor", "agent": agent, "model": None,
                    "tokens_in": tin, "tokens_out": tout, "seconds": 1, "outcome": outcome, "detail": json.dumps(d)}
        events = [ev("r", "a", "claude", 1000, 10, cache_read=800), ev("r", "b", "claude", 500, 5),
                  ev("r", "b", "claude", 0, 0, outcome="skipped:budget"), ev("r", "a", "agy", 300, 30)]
        tasks = [{"run_id": "r", "task_id": "a", "status": "passed"},
                 {"run_id": "r", "task_id": "b", "status": "failed"}]
        c = stats.cloud_tokens(events, tasks)
        self.assertEqual(c["claude"]["calls"], 2)                     # the budget skip made no call
        self.assertEqual((c["claude"]["tokens_in"], c["claude"]["fresh_in"]), (1500, 200))
        self.assertEqual(c["claude"]["events_without_split"], 1)
        self.assertEqual(c["claude"]["per_passed_task"], {"tasks": 1, "tokens_in": 1000, "tokens_out": 10})
        self.assertEqual(c["agy"]["per_passed_task"]["tokens_out"], 30)
        self.assertEqual(c["claude"]["all_per_passed_task"], {"tokens_in": 1500, "tokens_out": 15})

    def ev(self, kind, task, model=None, outcome=None, **detail):
        return {"ts": 0, "run_id": "r", "task_id": task, "kind": kind, "agent": None, "model": model,
                "seconds": detail.pop("secs", 0), "outcome": outcome, "detail": json.dumps(detail)}

    def test_rounds_come_from_round_events_and_older_runs_are_rebuilt(self):
        from orq import stats
        events = [
            # a run logged since F0
            self.ev("round", "a", "q", "acceptance", v=1, n=1, repeated=False, seconds=10),
            self.ev("round", "a", "q", "acceptance", v=1, n=2, repeated=True, seconds=12),
            self.ev("round", "a", "k", "passed", v=1, n=3, repeated=False, seconds=8),
            # an older run: one local_round, then its check
            self.ev("local_round", "b", "q", "exit:0", secs=30),
            self.ev("check", "b", None, "gate"),
            self.ev("local_round", "b", "q", "exit:0", secs=20),
            self.ev("check", "b", None, "passed"),
            # an older run whose passing round was then rejected by a confirmed probe
            self.ev("local_round", "c", "k", "exit:0", secs=5),
            self.ev("check", "c", None, "passed"),
            self.ev("review", "c", None, "SUSPECT"),
            self.ev("probe", "c", None, "confirmed"),
        ]
        rs = stats.rounds(events)
        self.assertEqual([(r["task"], r["model"], r["n"], r["outcome"]) for r in rs],
                         [("a", "q", 1, "acceptance"), ("a", "q", 2, "acceptance"), ("a", "k", 3, "passed"),
                          ("b", "q", 1, "gate"), ("b", "q", 2, "passed"), ("c", "k", 1, "passed")])
        self.assertEqual([r["legacy"] for r in rs], [False, False, False, True, True, True])
        self.assertEqual(rs[-1].get("review"), "rejected")
        s = stats.summarize(rs, [{"status": "passed"}, {"status": "passed"}, {"status": "failed"}])
        self.assertEqual(s["rounds"], 6)
        self.assertEqual(s["legacy_rounds"], 3)
        self.assertEqual(s["by_model"]["q"]["rounds"], 4)
        self.assertEqual(s["by_model"]["q"]["passed"], 1)
        self.assertEqual(s["by_model"]["q"]["first_round"], {"tried": 2, "passed": 0})
        self.assertEqual(s["by_model"]["k"], {"rounds": 2, "passed": 1, "first_round": {"tried": 1, "passed": 0},
                                              "median_seconds": 6.5})
        # After a repeated failure, the next round was a different model and it passed.
        self.assertEqual(s["after_repeat"], {"same_model": {"tried": 0, "passed": 0},
                                             "other_model": {"tried": 1, "passed": 1}})
        self.assertEqual(s["task_outcomes"], {"passed": 2, "failed": 1})


class DecisionTest(unittest.TestCase):
    """`orq approve` and `orq reject`, and the asymmetry between them (policy.can_approve)."""

    def setUp(self):
        from orq.state import State
        self.cfg = copy.deepcopy(CFG)
        self.cfg["paths"]["state"] = tempfile.mkdtemp(prefix="orq-decide-")
        self.st = State(Path(self.cfg["paths"]["state"]) / "orq.db")
        self.st.add_run("r1", "plan.json", "/repo")

    def tearDown(self):
        self.st.db.close()

    def stopped(self, task_id, status="needs_human", **detail):
        self.st.set_task("r1", task_id, status, branch=f"orq/r1/{task_id}", **detail)

    def test_a_judgement_call_can_be_approved(self):
        from orq import cli
        self.stopped("t1", review="suspect", reasons=["SUSPECT without a confirming probe"])
        out = cli.decide(self.cfg, "r1", "t1", "approved", "read the diff, the reviewer is wrong")
        self.assertEqual(out["decision"], "approved")
        self.assertFalse(out["merged"])
        t = self.st.tasks("r1")[0]
        self.assertEqual(t["status"], "approved")
        self.assertEqual(t["detail"]["stopped_as"], "needs_human")      # how it got there is not erased
        self.assertEqual(t["detail"]["decision_note"], "read the diff, the reviewer is wrong")
        self.assertEqual(t["branch"], "orq/r1/t1")                      # the branch is left alone
        self.assertEqual([e["outcome"] for e in self.st.events("r1") if e["kind"] == "decision"], ["approved"])

    def test_a_probe_that_did_not_finish_is_a_judgement_call(self):
        from orq import cli
        self.stopped("t1", reasons=["the probe did not finish in 120s"])
        self.assertEqual(cli.decide(self.cfg, "r1", "t1", "approved")["decision"], "approved")

    def test_what_a_check_decided_cannot_be_approved(self):
        """base_red and blocked are measurements, not opinions: approving them would put an opinion where a
        check already spoke. This is the rule the command exists to keep."""
        from orq import cli
        for stage in ("base_red", "blocked"):
            with self.subTest(stage=stage):
                self.stopped(stage, stage=stage)
                with self.assertRaises(SystemExit) as e:
                    cli.decide(self.cfg, "r1", stage, "approved")
                self.assertIn("run the task again", str(e.exception))
                got = {t["task_id"]: t["status"] for t in self.st.tasks("r1")}
                self.assertEqual(got[stage], "needs_human")             # nothing changed
                self.assertEqual([e["kind"] for e in self.st.events("r1")], [])

    def test_a_task_that_never_ran_cannot_be_approved(self):
        from orq import cli
        self.st.set_task("r1", "t1", "needs_human", stage="acceptance_review")
        with self.assertRaises(SystemExit) as e:
            cli.decide(self.cfg, "r1", "t1", "approved")
        self.assertIn("never ran", str(e.exception))

    def test_tests_that_pass_on_the_base_commit_cannot_be_approved(self):
        from orq import cli
        self.st.set_task("r1", "t1", "invalid_acceptance")
        with self.assertRaises(SystemExit) as e:
            cli.decide(self.cfg, "r1", "t1", "approved")
        self.assertIn("measurement", str(e.exception))

    def test_a_passed_task_can_be_rejected_but_not_approved(self):
        """Refusing work the machine accepted is always safe; accepting work it refused is not."""
        from orq import cli
        self.stopped("t1", "passed")
        with self.assertRaises(SystemExit) as e:
            cli.decide(self.cfg, "r1", "t1", "approved")
        self.assertIn("nothing waiting on you", str(e.exception))   # the reason is the useful part
        self.assertEqual(cli.decide(self.cfg, "r1", "t1", "rejected", "wrong fix")["decision"], "rejected")
        self.assertEqual(self.st.tasks("r1")[0]["status"], "rejected")

    def test_a_running_task_is_aborted_not_decided(self):
        from orq import cli
        self.stopped("t1", "running")
        for verdict in ("approved", "rejected"):
            with self.assertRaises(SystemExit) as e:
                cli.decide(self.cfg, "r1", "t1", verdict)
            self.assertIn("orq abort" if verdict == "rejected" else "nothing to approve", str(e.exception))

    def test_a_task_is_decided_once(self):
        from orq import cli
        self.stopped("t1")
        cli.decide(self.cfg, "r1", "t1", "approved")
        for again in ("approved", "rejected"):
            with self.assertRaises(SystemExit) as e:
                cli.decide(self.cfg, "r1", "t1", again)
            self.assertIn("already approved", str(e.exception))

    def test_an_approved_task_is_not_counted_as_a_passed_one(self):
        """A task a person waved through is not a task that passed its checks, and `orq stats` must not say
        it is: the measurement is worth nothing if the two are the same number."""
        from orq import cli, stats
        self.stopped("t1")
        self.stopped("t2", "passed")
        cli.decide(self.cfg, "r1", "t1", "approved")
        outcomes = stats.summarize([], self.st.all_tasks())["task_outcomes"]
        self.assertEqual(outcomes, {"approved": 1, "passed": 1})

    def test_the_decision_is_added_to_the_report_without_rewriting_it(self):
        from orq import cli
        self.st.update_run("r1", report="# orq run r1" + chr(10) + chr(10) + "| Task | Status |")
        self.stopped("t1")
        cli.decide(self.cfg, "r1", "t1", "approved", "looked at the diff")
        rep = self.st.run("r1")["report"]
        self.assertIn("| Task | Status |", rep)                         # what the run said is still there
        self.assertIn("## Decisions", rep)
        self.assertIn("approved by a person, via cli", rep)
        self.assertIn("looked at the diff", rep)

    def test_status_says_what_is_waiting_and_what_may_be_approved(self):
        from orq import cli
        self.stopped("judgement", reasons=["SUSPECT without a confirming probe"])
        self.stopped("red", stage="base_red")
        self.stopped("fine", "passed")
        waiting = {w["task"]: w for w in cli.status(self.cfg, None)["waiting"]}
        self.assertEqual(sorted(waiting), ["judgement", "red"])         # a passed task waits for nobody
        self.assertTrue(waiting["judgement"]["can_approve"])
        self.assertFalse(waiting["red"]["can_approve"])
        self.assertIn("gate is red", waiting["red"]["why_not"])
        self.assertEqual(waiting["judgement"]["branch"], "orq/r1/judgement")

    def test_an_unknown_run_or_task_is_an_error(self):
        from orq import cli
        self.stopped("t1")
        for run_id, task in (("nope", "t1"), ("r1", "nope")):
            with self.assertRaises(SystemExit):
                cli.decide(self.cfg, run_id, task, "approved")

    def test_a_decision_through_the_mcp_is_recorded_as_one(self):
        """From a phone the decision arrives through Claude, not from the keyboard. The record says which."""
        self.stopped("t1")
        ok = mcp.handle(self.cfg, None, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                         "params": {"name": "orq_approve",
                                                    "arguments": {"run_id": "r1", "task": "t1"}}})
        self.assertFalse(ok["result"].get("isError"))
        self.assertEqual(self.st.tasks("r1")[0]["detail"]["decided_via"], "mcp")

    def test_the_mcp_hands_back_the_reason_a_decision_was_refused(self):
        self.stopped("t1", stage="base_red")
        out = mcp.handle(self.cfg, None, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                          "params": {"name": "orq_reject", "arguments": {"run_id": "r1"}}})
        self.assertTrue(out["result"]["isError"])                       # a missing argument, not a crash
        out = mcp.handle(self.cfg, None, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                          "params": {"name": "orq_approve",
                                                     "arguments": {"run_id": "r1", "task": "t1"}}})
        self.assertTrue(out["result"]["isError"])
        self.assertIn("gate is red", out["result"]["content"][0]["text"])


class CrashReasonTest(unittest.TestCase):
    """A run that dies has to say why. The reason was being computed and thrown away."""

    def setUp(self):
        from orq.state import State
        self.cfg = copy.deepcopy(CFG)
        self.cfg["paths"]["state"] = tempfile.mkdtemp(prefix="orq-crash-")
        self.db = Path(self.cfg["paths"]["state"]) / "orq.db"
        self.st = State(self.db)

    def tearDown(self):
        self.st.db.close()

    def test_a_worker_that_died_is_reported_with_a_reason_and_its_tasks_are_not_running(self):
        from orq import cli
        self.st.add_run("r1", "plan.json", "/repo")
        self.st.update_run("r1", status="running", pid=2 ** 22 - 1)      # a pid that cannot be alive
        self.st.set_task("r1", "t1", "passed", branch="orq/r1/t1")
        self.st.set_task("r1", "t2", "running", branch="orq/r1/t2")
        self.st.set_task("r1", "t3", "pending")
        run = cli.status(self.cfg, None)["runs"][0]
        self.assertEqual(run["status"], "crashed")
        self.assertIn("died without finishing", run["error"])
        self.assertIn("orq abort", run["error"])                         # what it was not
        self.assertEqual(self.st.run("r1")["error"], run["error"])       # written down, not just printed
        got = {t["task_id"]: t["status"] for t in self.st.tasks("r1")}
        self.assertEqual(got, {"t1": "passed", "t2": "crashed", "t3": "crashed"})

    def test_a_reason_already_written_is_not_replaced_by_the_generic_one(self):
        from orq import cli
        self.st.add_run("r1", "plan.json", "/repo")
        self.st.update_run("r1", status="running", pid=2 ** 22 - 1, error="t1: MemoryError()")
        self.assertEqual(cli.status(self.cfg, None)["runs"][0]["error"], "t1: MemoryError()")

    def test_a_run_that_did_not_crash_carries_no_reason(self):
        from orq import cli
        self.st.add_run("r1", "plan.json", "/repo")
        self.st.update_run("r1", status="done", ended=1.0)
        self.assertNotIn("error", cli.status(self.cfg, None)["runs"][0])

    def test_a_database_written_before_the_column_existed_still_opens(self):
        """Older ~/.orq/orq.db files have no `error` column, and CREATE TABLE IF NOT EXISTS adds nothing to
        a table that is already there. Losing the log of every past run to a new column is not acceptable."""
        import sqlite3

        from orq.state import State
        old = Path(self.cfg["paths"]["state"]) / "old.db"
        db = sqlite3.connect(old)
        db.executescript("CREATE TABLE runs (id TEXT PRIMARY KEY, plan TEXT NOT NULL, repo TEXT NOT NULL,"
                         " status TEXT NOT NULL, pid INTEGER, pgid INTEGER, servers TEXT DEFAULT '[]',"
                         " started REAL, ended REAL, report TEXT);")
        db.execute("INSERT INTO runs (id, plan, repo, status) VALUES ('old1', 'p.json', '/repo', 'done')")
        db.commit()
        db.close()
        st = State(old)
        try:
            self.assertEqual(st.run("old1")["status"], "done")           # the old run is still there
            self.assertIsNone(st.run("old1")["error"])
            st.update_run("old1", error="late news")
            self.assertEqual(st.run("old1")["error"], "late news")
        finally:
            st.db.close()


MISSING = "orq-no-such-prog-xyz"     # a program no machine has: stands for cargo missing from a thin PATH


class CouldNotRunTest(unittest.TestCase):
    """2026-12-19: cargo was not on the PATH of runs started as systemd units. Most of F6's probes printed
    "cargo: comando não encontrado" and counted as confirmed rejections (erratum: PR #23), and hidden tests
    that could not start passed the "must fail on the base" control. A command that did not run is not evidence."""

    def setUp(self):
        self.repo = git_repo({"m.py": "def f():\n    return 1\n"})
        self.sb = sandbox.available()

    def test_programs_of_a_command_line(self):
        self.assertEqual(verify.programs("FOO=1 cargo test -p x && ./run.sh"), ["cargo"])
        self.assertEqual(verify.programs("cd x && cargo test 2>&1 | grep -q ok"), ["cd", "cargo", "grep"])
        self.assertEqual(verify.programs("python3 -m pytest -q; ruff check ."), ["python3", "ruff"])
        self.assertEqual(verify.programs("if cargo test; then echo ok; fi"), ["cargo", "echo"])
        self.assertEqual(verify.programs("$HOME/bin/x; /usr/bin/env true"), [], "paths are not PATH lookups")
        self.assertEqual(verify.programs("cargo test 'unbalanced"), ["cargo"])
        # What runs after a virtualenv's activate or a PATH change is looked up on a PATH that exists only then
        self.assertEqual(verify.programs(". .venv/bin/activate && pytest -q", until_path_changes=True), [])
        self.assertEqual(verify.programs("git status && PATH=/opt/x:$PATH cargo t", until_path_changes=True),
                         ["git"])
        self.assertEqual(verify.programs("source env.sh; cargo test"), ["source", "cargo"])
        self.assertEqual(verify.programs("timeout -k 5 600 cargo test; env X=1 nice -n 5 cargo b"),
                         ["timeout", "cargo", "env", "nice"])

    def test_classifier_reads_exit_code_and_the_shells_own_line(self):
        cases = [  # (command, status, output) -> could not run, program
            ("cargo test", "exit:127", "bash: line 1: cargo: command not found", (True, "cargo")),
            ("cargo test", "exit:127", "bash: linha 1: cargo: comando não encontrado", (True, "cargo")),
            ("cargo test", "exit:127", "sh: 1: cargo: not found", (True, "cargo")),
            # F6 erratum, nushell-13605: with cargo present, a probe that calls the built `nu` directly
            ("nu -c 'echo 1 | into int'", "exit:127", "bash: line 1: nu: command not found", (True, "nu")),
            ("./x.sh", "exit:126", "bash: line 1: ./x.sh: Permission denied", (True, "")),
            # a pipe or `|| exit 1` hides the 127; the shell's line for the command's own program still counts
            ("cargo test || exit 1", "exit:1", "bash: linha 1: cargo: comando não encontrado", (True, "cargo")),
            # real failures stay failures
            ("cargo test", "exit:101", "test result: FAILED. 0 passed; 1 failed", (False, "")),
            ("cargo test", "exit:1", "bash: line 1: foo: command not found", (False, "")),
            ("cargo test", "exit:1", "    cargo: command not found  (printed by a test)", (False, "")),
            # F9: cargo ran, but no test did (ripgrep has `autotests = false`); old and new wording
            ("cargo test --test hid", "exit:101", "error: no test target named `hid`.\nAvailable test targets:",
             (True, "cargo test target `hid`")),
            ("RUSTFLAGS='--cfg x' cargo test -p a --test=hid | tail", "exit:0",
             "error: no test target named `hid` in default-run packages", (True, "cargo test target `hid`")),
            ("cargo test --test 'hid*'", "exit:101", "error: no test target matches pattern `hid*` in default-run",
             (True, "cargo test target `hid*`")),
            # not the target this command asks for, or not cargo speaking
            ("cargo test --test hidden", "exit:101", "error: no test target named `hid`.", (False, "")),
            ("cargo test --test hid", "exit:101", "left: \"error: no test target named `hid`.\"", (False, "")),
            ("cargo test --test hid", "exit:101", "error[E0425]: cannot find function `f`", (False, "")),
            # F8, ruff-15443: rustup has no such component for the toolchain, and says so with exit 1
            ("rustfmt --check src/a.rs", "exit:1",
             "error: 'rustfmt' is not installed for the toolchain '1.84.1-x86_64-unknown-linux-gnu'.\nhelp: run",
             (True, "rustfmt")),
            ("cargo +1.84.1 fmt --check", "exit:1", "error: 'cargo-fmt' is not installed for the toolchain '1.84.1'.",
             (True, "cargo-fmt")),
            ("cargo test", "exit:1", "error: toolchain '1.11.1-x86_64-unknown-linux-gnu' is not installed\nhelp: run",
             (True, "Rust toolchain `1.11.1-x86_64-unknown-linux-gnu`")),
            # not the program this command asks for, or a test that prints rustup's text
            ("cargo test fmt", "exit:101", "error: 'cargo-clippy' is not installed for the toolchain '1.84.1'.",
             (False, "")),
            ("cargo test", "exit:101", "left: \"error: toolchain '1.11.1' is not installed\"", (False, "")),
            ("python3 t.py", "exit:1", "error: toolchain '1.11.1' is not installed", (False, "")),
            # F8, coreutils-6377: the program under test ran and exited 126 by itself, as `env` does
            ("cargo run -q -p uu_env --bin env -- --ignore-signal true", "exit:126",
             "/w/target/debug/env: unknown error: Os { code: 10, message: \"No child processes\" }", (False, "")),
            ("cargo build && ./target/debug/env --ignore-signal true", "exit:126",
             "./target/debug/env: unknown error: Os { code: 10 }", (False, "")),
            ("cargo run --bin env -- nope", "exit:127", "env: 'nope': No such file or directory", (False, "")),
            # the shell, a wrapper or a script's shell says that it could not start something, in any language
            ("/bin/sh -c nope", "exit:127", "/bin/sh: linha 1: nope: comando não encontrado", (True, "")),
            ("./x", "exit:126", "bash: ./x: /nao/existe: interpretador errado: Ficheiro ou pasta inexistente",
             (True, "")),
            ("timeout 5 nope", "exit:127", "timeout: falha ao executar o comando \"nope\": Ficheiro inexistente",
             (True, "timeout")),
            ("/usr/bin/env nope", "exit:127", "/usr/bin/env: 'nope': No such file or directory", (True, "")),
            ("npm test", "exit:127", "> jest\n\nsh: 1: jest: not found", (True, "jest")),
            ("./run.sh", "exit:127", "start\n./run.sh: line 3: nope: command not found", (True, "")),
            # the dynamic loader speaks with the program's own name; and a wrapper that a script calls
            ("cargo run -q", "exit:127", "/w/target/debug/x: error while loading shared libraries: libssl.so.3: "
             "cannot open shared object file: No such file or directory", (True, "cargo")),
            ("cargo run -q", "exit:127", "/w/target/debug/x: symbol lookup error: /w/libz.so: undefined symbol: f",
             (True, "cargo")),
            ("./run.sh", "exit:127", "timeout: failed to run command 'nope': No such file or directory", (True, "")),
            # nothing says that it ran: the message may be hidden
            ("cargo test", "exit:127", "", (True, "cargo")),
            ("echo a; nope 2>/dev/null", "exit:127", "a", (True, "echo")),
            ("echo a; nope >log 2>&1", "exit:127", "a", (True, "echo")),
            ("echo a; nope 2>&1", "exit:127", "a\nbash: line 1: nope: command not found", (True, "nope")),
            # a program the task has to write: failing without it is a real failure
            ("cargo test --bin new", "exit:101", "error: no bin target named `new`.", (False, "")),
        ]
        for cmd, status, out, want in cases:
            self.assertEqual(verify.could_not_run(cmd, status, out), want, (cmd, status, out))

    def test_probe_with_a_missing_program_is_not_a_failure(self):
        r = verify.probe(self.repo, f"{MISSING} test --all", timeout=30, sandboxed=self.sb)
        self.assertFalse(r.ok)
        self.assertTrue(r.could_not_run, r.output)
        self.assertEqual(r.missing, MISSING)
        masked = verify.probe(self.repo, f"{MISSING} test || exit 1", timeout=30, sandboxed=self.sb)
        self.assertTrue(masked.could_not_run, f"the 127 was hidden by `|| exit 1`: {masked.output}")
        failed = verify.probe(self.repo, "python3 -c 'raise SystemExit(1)'", timeout=30, sandboxed=self.sb)
        self.assertFalse(failed.ok)
        self.assertFalse(failed.could_not_run, "a program that ran and failed is a failure")

    def test_probe_of_a_program_that_exits_126_by_itself_is_a_failure(self):
        cmd = "printf '#!/bin/sh\\necho \"$0: unknown error\" >&2; exit 126\\n' > env; chmod +x env; ./env true"
        r = verify.probe(self.repo, cmd, timeout=30, sandboxed=self.sb)
        self.assertIn("[exit:126]", r.output)
        self.assertFalse(r.ok)
        self.assertFalse(r.could_not_run, r.output)
        gone = verify.probe(self.repo, cmd.replace("chmod +x", "chmod -x"), timeout=30, sandboxed=self.sb)
        self.assertIn("[exit:126]", gone.output)
        self.assertTrue(gone.could_not_run, gone.output)

    def test_acceptance_that_cannot_run_does_not_pass_the_base_control(self):
        acc = Path(tempfile.mkdtemp()) / "acc"
        acc.mkdir()
        c = verify.acceptance_fails_on_base(self.repo, "HEAD", acc, f"{MISSING} --hidden", sandboxed=self.sb)
        self.assertFalse(c.ok, "tests that never started did not fail on the base")
        self.assertTrue(c.could_not_run)
        self.assertEqual(c.missing, MISSING)

    def test_a_test_target_cargo_does_not_have_does_not_pass_the_base_control(self):
        # a shell function stands in for cargo, so the test needs no Rust toolchain
        cmd = "cargo() { echo 'error: no test target named `hid`.'; return 101; }; cargo test --test hid"
        def check(files):
            acc = Path(tempfile.mkdtemp()) / "acc"
            for f in files:
                (acc / f).parent.mkdir(parents=True, exist_ok=True)
                (acc / f).write_text("")
            return verify.acceptance_fails_on_base(repo, "HEAD", acc, cmd, sandboxed=self.sb)
        repo = git_repo({"Cargo.toml": "[package]\nautotests = false\n", "src/lib.rs": ""})
        c = check(["tests/hid.rs"])
        self.assertFalse(c.ok, c.output)
        self.assertTrue(c.could_not_run)
        self.assertEqual(c.missing, "cargo test target `hid`")
        self.assertTrue(check(["tests/other.rs"]).could_not_run, "the command names a file nobody wrote")
        # The crate is what the task has to write: the tests cannot exist for cargo before it does.
        for f in ("crates/new/tests/hid.rs", "crates/new/tests/hid/main.rs"):
            c = check([f])
            self.assertTrue(c.ok, f"{f}: {c.output}")
            self.assertFalse(c.could_not_run)

    def test_preflight_names_the_missing_program_and_the_path(self):
        missing, path = verify.preflight([f"{MISSING} test", "python3 -m unittest && git status"], self.repo,
                                         self.sb)
        self.assertEqual(missing, [MISSING])
        self.assertTrue(path, "the PATH used inside the sandbox is reported")
        msg = verify.preflight_message(missing, path)
        self.assertIn(MISSING, msg)
        self.assertIn(path, msg)

    def test_run_start_stops_on_a_missing_program(self):
        from orq import cli
        tmp = Path(tempfile.mkdtemp())
        pf = tmp / "plan.json"
        pf.write_text(json.dumps({"tasks": [{"id": "t1", "goal": "g", "gate": [f"{MISSING} test"]}]}))
        cfg = copy.deepcopy(CFG)
        cfg["paths"]["state"] = str(tmp / "state")
        cfg["sandbox"]["enabled"] = self.sb
        with self.assertRaises(SystemExit) as e:
            cli.start_run(cfg, str(pf), str(self.repo), False, None)
        self.assertIn(MISSING, str(e.exception))
        self.assertIn("PATH there:", str(e.exception))
        self.assertFalse((tmp / "state" / "orq.db").exists(), "nothing was started")
        import orq.resources as res_mod
        orig_ollama = res_mod.Ollama
        class NoModels:                      # doctor must not reach a real Ollama from a test
            def _req(self, _p):
                return {"models": []}
        res_mod.Ollama = NoModels
        try:
            d = cli.doctor(cfg, str(pf), str(self.repo))
        finally:
            res_mod.Ollama = orig_ollama
        self.assertIn(MISSING, d["plan_programs"])
        self.assertFalse(cli.doctor_ok(d))
        self.assertTrue(cli.doctor_ok({"git": True, "sandbox_path": "/usr/bin", "mem_available_gib": 1.0}),
                        "the sandbox's PATH is reported, not judged")

    def test_a_person_cannot_approve_tests_that_never_ran(self):
        ok, why = policy.can_approve("needs_human", "acceptance_could_not_run", None)
        self.assertFalse(ok)
        self.assertIn("could not run", why)
