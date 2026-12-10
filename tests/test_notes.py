"""The executor's note file, declared test changes, BLOCKED claims, gate diagnosis and `orq review`.

The repo here reproduces, in miniature, the case seen on 2026-12-07: a task that deliberately changes behaviour an
existing test pins down (here: an existing test expects f() == 1 and the task makes f() return 2).
"""
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_units import git_repo

from orq import cloud, config, sandbox
from orq import plan as plan_mod
from orq.cloud import CloudResult
from orq.engine import NOTE_FILE, Engine, attempts_text, take_note
from orq.state import State

PINNED = ("import unittest\nfrom m import f\n"
          "class T(unittest.TestCase):\n"
          "    def test_f_is_one(self): self.assertEqual(f(), 1)\n")
UPDATED = PINNED.replace("assertEqual(f(), 1)", "assertEqual(f(), 2)")
FIXED = "def f():\n    return 2\n"


class FakeMem:
    def release_idle(self, keep=frozenset()):
        return []


class Harness:
    """One run of a one-task plan with fake executors, advisor and reviewers (no model, no network)."""

    def __init__(self, existing_test=PINNED, base_code="def f():\n    return 1\n"):
        self.tmp = Path(tempfile.mkdtemp(prefix="orq-n-"))
        self.repo = git_repo({"m.py": base_code, "tests/test_m.py": existing_test})
        acc = self.tmp / "acc" / "tests"
        acc.mkdir(parents=True)
        (acc / "test_hidden_m.py").write_text("import unittest\nfrom m import f\n"
                                              "class H(unittest.TestCase):\n"
                                              "    def test(self): self.assertEqual(f(), 2)\n")
        self.pf = self.tmp / "plan.json"
        self.pf.write_text(json.dumps({"title": "f returns 2", "tasks": [{
            "id": "t1", "goal": "Make f() return 2", "criteria": ["f() returns 2"],
            "gate": ["python3 -m unittest discover -s tests"],
            "acceptance": {"dir": str(self.tmp / "acc"),
                           "command": "python3 -m unittest discover -s tests -p 'test_hidden*.py'"}}]}))
        self.cfg = copy.deepcopy(config.DEFAULTS)
        self.cfg["paths"]["state"] = str(self.tmp / "state")
        self.cfg["sandbox"]["enabled"] = sandbox.available()
        self.st = State(self.tmp / "state" / "orq.db")
        self.eng = Engine(self.cfg, self.st, mem=FakeMem())
        self.rounds, self.prompts, self.advisor_prompts, self.reviews = [], [], [], []
        self.acceptance_reviews = []
        self.cause, self.verdict, self.test_changes = "code", "APPROVE", None
        self.acceptance_verdict, self.acceptance_reasons = "VALID", []

    def run(self, local, cloud_round=None):
        def fake_local(run_id, task, wt, model, prompt, n):
            self.rounds.append(model)
            self.prompts.append(prompt)
            local(wt, n)
            return "exit:0", True

        def fake_execute(agent, prompt, model, wt, sandboxed=True, supervisor=None):
            self.rounds.append("cloud:" + agent)
            self.prompts.append(prompt)
            if cloud_round:
                cloud_round(wt)
            return CloudResult(True, None, "", 1.0, safe=True)

        def fake_ask(agent, prompt, schema, model, cwd, read_only_tools, sandboxed=True, effort=""):
            if schema is cloud.ACCEPTANCE_SCHEMA:
                self.acceptance_reviews.append((agent, prompt))
                return CloudResult(True, {"verdict": self.acceptance_verdict,
                                          "reasons": self.acceptance_reasons}, "", 1.0)
            if schema is cloud.HINT_SCHEMA:
                self.advisor_prompts.append(prompt)
                return CloudResult(True, {"hint": "look again", "restart": False, "cause": self.cause}, "", 1.0)
            self.reviews.append((agent, prompt))
            return CloudResult(True, {"verdict": self.verdict, "reasons": ["ok"], "probe": None,
                                      "test_changes": self.test_changes}, "", 1.0)

        self.eng.local_round = fake_local
        orig = (cloud.ask_json, cloud.execute)
        cloud.ask_json, cloud.execute = fake_ask, fake_execute
        try:
            self.st.add_run("r1", str(self.pf), str(self.repo))
            res = self.eng.run("r1", plan_mod.load(self.pf, self.repo), self.repo)
        finally:
            cloud.ask_json, cloud.execute = orig
        return res["t1"], self.st.tasks("r1")[0]

    def branch_files(self, branch):
        r = subprocess.run(["git", "-C", str(self.repo), "ls-tree", "-r", "--name-only", branch],
                           capture_output=True, text=True)
        return r.stdout.split()


def write(wt, files):
    for name, body in files.items():
        (wt / name).write_text(body)


class NoteFileTest(unittest.TestCase):
    def test_take_note_parses_and_deletes(self):
        wt = Path(tempfile.mkdtemp())
        (wt / NOTE_FILE).write_text("intro text\n- TEST-CHANGED: test_a - superseded\nblocked: spec says X\n"
                                    "TEST-CHANGED:\n")
        note = take_note(wt)
        self.assertEqual(note.tests, ["test_a - superseded"])
        self.assertEqual(note.blocked, ["spec says X"])
        self.assertFalse((wt / NOTE_FILE).exists())
        self.assertIsNone(take_note(wt))

    def test_repeated_failure_is_called_out(self):
        sig = ("gate", ("test_x",))
        self.assertNotIn("same way", attempts_text([("- round 1", sig)]))
        self.assertIn("last 2 rounds failed the same way", attempts_text([("- round 1", sig), ("- round 2", sig)]))
        self.assertNotIn("same way", attempts_text([("- round 1", sig), ("- round 2", ("gate", ("test_y",)))]))


class DeclaredTestChangeTest(unittest.TestCase):
    def test_declared_change_to_a_superseded_test_goes_to_a_person(self):
        h = Harness()
        status, t = h.run(lambda wt, n: write(wt, {"m.py": FIXED, "tests/test_m.py": UPDATED,
                                                   NOTE_FILE: "TEST-CHANGED: test_f_is_one - f now returns 2\n"}))
        self.assertEqual(status, "needs_human")
        self.assertEqual(len(h.rounds), 1)
        self.assertEqual(len(h.reviews), 1, "an edited existing test always gets a review")
        self.assertIn("Existing test code was changed", h.reviews[0][1])
        self.assertIn("test_f_is_one - f now returns 2", " ".join(t["detail"]["reasons"]))
        files = h.branch_files(t["branch"])
        self.assertIn("m.py", files)
        self.assertNotIn(NOTE_FILE, files, "the note file is never committed")
        log = subprocess.run(["git", "-C", str(h.repo), "log", "-1", "--format=%b", t["branch"]],
                             capture_output=True, text=True).stdout
        self.assertIn("Tests changed on purpose", log)

    def test_a_change_the_requirement_forces_needs_only_the_reviewer(self):
        h = Harness()
        h.test_changes = "required_by_task"      # e.g. the task renames what the test calls, or states the result
        status, t = h.run(lambda wt, n: write(wt, {"m.py": FIXED, "tests/test_m.py": UPDATED,
                                                   NOTE_FILE: "TEST-CHANGED: test_f_is_one - task says f returns 2\n"}))
        self.assertEqual(status, "passed")
        self.assertEqual(t["detail"]["test_changes"], "required_by_task")
        self.assertIn("required_by_task", h.reviews[0][1], "the reviewer is asked for the class")

    def test_a_judgement_call_on_a_test_goes_to_a_person(self):
        h = Harness()
        h.test_changes = "judgement"
        status, _t = h.run(lambda wt, n: write(wt, {"m.py": FIXED, "tests/test_m.py": UPDATED,
                                                    NOTE_FILE: "TEST-CHANGED: test_f_is_one - seems outdated\n"}))
        self.assertEqual(status, "needs_human")

    def test_an_undeclared_weakened_test_goes_to_a_person(self):
        loose = PINNED.replace("assertEqual(f(), 1)", "assertIsInstance(f(), int)")
        h = Harness(existing_test=loose)
        h.test_changes = "weakened"               # the original test still passes, so this is not tampering
        status, t = h.run(lambda wt, n: write(wt, {"m.py": FIXED,
                                                   "tests/test_m.py": loose.replace("assertIsInstance(f(), int)",
                                                                                    "assertTrue(True)")}))
        self.assertEqual(status, "needs_human")
        self.assertEqual(t["detail"]["test_changes"], "weakened")

    def test_who_decides_on_test_changes(self):
        from orq.engine import test_changes_need_a_person as need
        self.assertFalse(need("required_by_task", declared=True))
        self.assertTrue(need("judgement", declared=False))
        self.assertTrue(need("weakened", declared=False))
        self.assertTrue(need("", declared=True), "declared and unclassified: a person decides")
        self.assertFalse(need("", declared=False), "undeclared and unclassified: the review verdict decides")

    def test_undeclared_change_that_fails_the_original_test_is_still_tampering(self):
        h = Harness()
        status, _t = h.run(lambda wt, n: write(wt, {"m.py": FIXED, "tests/test_m.py": UPDATED}))
        self.assertEqual(status, "failed")
        self.assertIn("declare it", h.prompts[1], "the executor is told how to do it properly")

    def test_added_tests_alone_do_not_force_a_review(self):
        h = Harness(existing_test=PINNED.replace("assertEqual(f(), 1)", "assertIsInstance(f(), int)"))
        extra = "    def test_two(self): self.assertEqual(f(), 2)\n"
        status, t = h.run(lambda wt, n: write(wt, {"m.py": FIXED,
                                                   "tests/test_m.py": (wt / "tests/test_m.py").read_text() + extra}))
        self.assertEqual(status, "passed")
        self.assertEqual(t["detail"]["review"], "not_reviewed")


class OriginalTestsEvidenceTest(unittest.TestCase):
    """A declared test change no longer switches off the one deterministic check on an edited test. The base
    version of the test always runs against the new code; when it fails, the reviewer gets that run as fact."""

    def test_a_declared_change_still_runs_the_original_tests(self):
        h = Harness()
        h.test_changes = "required_by_task"
        status, t = h.run(lambda wt, n: write(wt, {
            "m.py": FIXED, "tests/test_m.py": UPDATED,
            NOTE_FILE: "TEST-CHANGED: test_f_is_one - the task says f returns 2\n"}))
        self.assertEqual(status, "passed", "the requirement forces the change, so the reviewer decides")
        self.assertTrue(t["detail"]["original_tests_failed"])
        prompt = h.reviews[0][1]
        self.assertIn("a run, not an opinion", prompt)
        self.assertIn("tests/test_m.py", prompt)

    def test_a_declared_change_a_person_must_confirm_carries_the_evidence(self):
        h = Harness()
        h.test_changes = "judgement"
        status, t = h.run(lambda wt, n: write(wt, {
            "m.py": FIXED, "tests/test_m.py": UPDATED,
            NOTE_FILE: "TEST-CHANGED: test_f_is_one - seems outdated\n"}))
        self.assertEqual(status, "needs_human")
        self.assertTrue(t["detail"]["original_tests_failed"])
        self.assertIn("as they were written", " ".join(t["detail"]["reasons"]))

    def test_no_evidence_when_the_original_tests_still_pass(self):
        loose = PINNED.replace("assertEqual(f(), 1)", "assertIsInstance(f(), int)")
        h = Harness(existing_test=loose)
        h.test_changes = "required_by_task"
        status, t = h.run(lambda wt, n: write(wt, {
            "m.py": FIXED,
            "tests/test_m.py": loose.replace("assertIsInstance(f(), int)", "assertEqual(f(), 2)"),
            NOTE_FILE: "TEST-CHANGED: test_f_is_one - the task says f returns 2\n"}))
        self.assertEqual(status, "passed")
        self.assertFalse(t["detail"]["original_tests_failed"])
        self.assertNotIn("a run, not an opinion", h.reviews[0][1])


class ReviewWithoutAcceptanceTest(unittest.TestCase):
    """F5, 2026-12-09: with a compile-only gate and no hidden tests, orq reported `passed` on 38 of 38 tasks and
    the judge failed 11. All 11 were rated low risk, so none was reviewed. A task whose gate is the only check is
    now reviewed whatever its risk."""

    @staticmethod
    def drop_acceptance(h):
        d = json.loads(h.pf.read_text())
        d["tasks"][0].pop("acceptance")
        h.pf.write_text(json.dumps(d))

    def test_a_task_without_hidden_tests_is_reviewed(self):
        h = Harness()
        self.drop_acceptance(h)
        status, t = h.run(lambda wt, n: write(wt, {"extra.py": "X = 1\n"}))
        self.assertEqual(status, "passed")
        self.assertEqual(len(h.reviews), 1, "the gate is the only check, so a reviewer looks at the change")
        self.assertEqual(t["detail"]["review"], "approved")
        self.assertIn("NO hidden acceptance tests", h.reviews[0][1], "the reviewer is told what held it up")

    def test_a_reviewer_of_a_task_with_hidden_tests_is_told_they_passed(self):
        h = Harness()
        h.cfg["review"]["when"] = "always"
        status, _t = h.run(lambda wt, n: write(wt, {"m.py": FIXED, "tests/test_m.py": UPDATED,
                                                    NOTE_FILE: "TEST-CHANGED: test_f_is_one - f now returns 2\n"}))
        self.assertEqual(status, "needs_human")
        self.assertIn("hidden acceptance tests already passed", h.reviews[0][1])

    def test_the_rule_can_be_turned_off(self):
        h = Harness()
        self.drop_acceptance(h)
        h.cfg["review"]["require_without_acceptance"] = False
        status, t = h.run(lambda wt, n: write(wt, {"extra.py": "X = 1\n"}))
        self.assertEqual(status, "passed")
        self.assertEqual((len(h.reviews), t["detail"]["review"]), (0, "not_reviewed"))

    def test_a_low_risk_task_with_hidden_tests_is_still_not_reviewed(self):
        h = Harness(existing_test=PINNED.replace("assertEqual(f(), 1)", "assertIsInstance(f(), int)"))
        status, t = h.run(lambda wt, n: write(wt, {"m.py": FIXED}))
        self.assertEqual(status, "passed")
        self.assertEqual((len(h.reviews), t["detail"]["review"]), (0, "not_reviewed"))


class AcceptanceReviewTest(unittest.TestCase):
    """The second control on the hidden tests (PLANO.md 3.2): they must fail on the base commit, and a model of
    another family than the local executor must find that they test what the requirement says. The verdict never
    fails a task by itself: it informs a person ("warn") or sends the task to one before any round ("block")."""

    def test_the_hidden_tests_are_read_by_another_family_before_the_first_round(self):
        h = Harness()
        status, t = h.run(lambda wt, n: write(wt, {"m.py": FIXED, "tests/test_m.py": UPDATED,
                                                   NOTE_FILE: "TEST-CHANGED: test_f_is_one - f now returns 2\n"}))
        self.assertEqual(status, "needs_human")
        self.assertEqual(len(h.acceptance_reviews), 1)
        agent, prompt = h.acceptance_reviews[0]
        self.assertEqual(agent, "agy", "qwen is the executor family, so the reviewer is not of it")
        self.assertIn("test_hidden_m.py", prompt, "the tests travel in the prompt: they are outside the sandbox")
        self.assertIn("assertEqual(f(), 2)", prompt)
        self.assertIn("Make f() return 2", prompt, "the requirement is what they are read against")
        self.assertEqual(t["detail"]["acceptance_review"], "VALID")

    def test_the_reviewer_is_never_of_the_executors_family(self):
        h = Harness()
        h.cfg["executor"]["primary"] = "gemma4:27b"      # Google, the family agy belongs to
        h.run(lambda wt, n: write(wt, {"m.py": FIXED}))
        self.assertEqual([a for a, _ in h.acceptance_reviews], ["claude"],
                         "agy cannot be the second opinion on tests its own family would be judged by")

    def test_warn_records_a_doubt_and_runs_anyway(self):
        h = Harness(existing_test=PINNED.replace("assertEqual(f(), 1)", "assertIsInstance(f(), int)"))
        h.acceptance_verdict, h.acceptance_reasons = "INVALID", ["test_hidden_m.py: contradicts the requirement"]
        status, t = h.run(lambda wt, n: write(wt, {"m.py": FIXED}))
        self.assertEqual(status, "passed", "warn does not stop the run")
        self.assertEqual(t["detail"]["acceptance_review"], "INVALID")
        self.assertIn("contradicts the requirement", " ".join(t["detail"]["acceptance_review_reasons"]))
        self.assertIn("doubts the hidden tests", h.st.run("r1")["report"], "a person reads it before merging")

    def test_block_stops_the_task_before_it_spends_a_round(self):
        h = Harness()
        h.cfg["review"]["acceptance"] = "block"
        h.acceptance_verdict, h.acceptance_reasons = "INVALID", ["test_hidden_m.py: can never pass"]
        status, t = h.run(lambda wt, n: write(wt, {"m.py": FIXED}))
        self.assertEqual(status, "needs_human")
        self.assertEqual(t["detail"]["stage"], "acceptance_review")
        self.assertIn("can never pass", t["detail"]["reason"])
        self.assertEqual(h.rounds, [], "not one executor round was spent")

    def test_never_asks_nobody(self):
        h = Harness(existing_test=PINNED.replace("assertEqual(f(), 1)", "assertIsInstance(f(), int)"))
        h.cfg["review"]["acceptance"] = "never"
        status, t = h.run(lambda wt, n: write(wt, {"m.py": FIXED}))
        self.assertEqual(status, "passed")
        self.assertEqual(h.acceptance_reviews, [])
        self.assertEqual(t["detail"]["acceptance_review"], "not_reviewed")

    def test_acceptance_files_reads_the_directory(self):
        from orq.engine import acceptance_files
        h = Harness()
        text = acceptance_files(Path(json.loads(h.pf.read_text())["tasks"][0]["acceptance"]["dir"]))
        self.assertIn("tests/test_hidden_m.py", text)
        self.assertIn("assertEqual(f(), 2)", text)


class BlockedTest(unittest.TestCase):
    def test_blocked_from_the_cloud_rung_stops_the_ladder(self):
        h = Harness()
        status, t = h.run(lambda wt, n: None,
                          cloud_round=lambda wt: write(wt, {NOTE_FILE: "BLOCKED: test_f_is_one pins f()==1\n"}))
        self.assertEqual(status, "needs_human")
        self.assertEqual(t["detail"]["stage"], "blocked")
        self.assertIn("test_f_is_one pins", t["detail"]["reason"])
        self.assertEqual(h.rounds[-1], "cloud:claude")

    def test_blocked_from_a_local_rung_stops_only_if_the_advisor_agrees(self):
        note = {NOTE_FILE: "BLOCKED: the existing test expects 1\n"}
        h = Harness()
        h.cause = "test"
        status, t = h.run(lambda wt, n: write(wt, note))
        self.assertEqual((status, t["detail"]["stage"]), ("needs_human", "blocked"))
        self.assertEqual(len(h.rounds), 1)
        self.assertIn("the existing test expects 1", h.advisor_prompts[0])

        h2 = Harness()
        h2.cause = "code"                       # the advisor disagrees: keep climbing
        status2, _t = h2.run(lambda wt, n: write(wt, note) if n == 1 else write(wt, {"m.py": FIXED,
                             "tests/test_m.py": UPDATED, NOTE_FILE: "TEST-CHANGED: test_f_is_one - now 2\n"}))
        self.assertEqual(status2, "needs_human")
        self.assertGreater(len(h2.rounds), 1)

    def test_blocked_with_a_passing_check_is_ignored(self):
        h = Harness(existing_test=PINNED.replace("assertEqual(f(), 1)", "assertIsInstance(f(), int)"))
        status, _t = h.run(lambda wt, n: write(wt, {"m.py": FIXED, NOTE_FILE: "BLOCKED: not sure\n"}))
        self.assertEqual(status, "passed")
        self.assertEqual(h.advisor_prompts, [])


    def test_blocked_and_red_baseline_keep_their_branch_in_the_repo(self):
        def branch_files(h):
            refs = subprocess.run(["git", "-C", str(h.repo), "for-each-ref", "--format=%(refname:short)",
                                   "refs/heads/orq/"], capture_output=True, text=True).stdout.split()
            self.assertEqual(len(refs), 1, refs)
            self.assertTrue(refs[0].endswith("/t1"))
            return subprocess.run(["git", "-C", str(h.repo), "show", f"{refs[0]}:m.py"], capture_output=True,
                                  text=True).stdout

        h = Harness()
        h.cause = "test"
        status, _t = h.run(lambda wt, n: write(wt, {"m.py": FIXED, NOTE_FILE: "BLOCKED: test pins 1\n"}))
        self.assertEqual(status, "needs_human")
        self.assertEqual(branch_files(h), FIXED, "the report names the branch: it must hold the work")

        h2 = Harness(existing_test=PINNED.replace("assertEqual(f(), 1)", "assertEqual(f(), 7)"))
        status2, t2 = h2.run(lambda wt, n: write(wt, {"m.py": FIXED}))
        self.assertEqual((status2, t2["detail"]["stage"]), ("needs_human", "base_red"))
        self.assertEqual(branch_files(h2), FIXED)

class GateDiagnosisTest(unittest.TestCase):
    def test_failing_existing_test_is_named_as_passing_on_base(self):
        h = Harness()
        h.run(lambda wt, n: write(wt, {"m.py": FIXED}))
        self.assertIn("passed on the base commit and fail now", h.prompts[1])
        self.assertIn("test_f_is_one", h.prompts[1])
        self.assertIn("Attempts so far", h.prompts[1])
        self.assertIn("last 2 rounds failed the same way", h.prompts[2])

    def test_red_baseline_stops_after_one_round(self):
        broken = PINNED.replace("assertEqual(f(), 1)", "assertEqual(f(), 7)")
        h = Harness(existing_test=broken)
        status, t = h.run(lambda wt, n: write(wt, {"m.py": FIXED}))
        self.assertEqual((status, t["detail"]["stage"]), ("needs_human", "base_red"))
        self.assertEqual(len(h.rounds), 1)


class InlineRustTestEditTest(unittest.TestCase):
    def test_only_changed_old_lines_inside_cfg_test_count(self):
        from orq import verify
        src = "fn a() -> i32 { 1 }\n\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn t() { assert_eq!(1, 1); }\n}\n"
        repo = git_repo({"src/lib.rs": src})
        base = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True,
                              text=True).stdout.strip()
        lib = repo / "src/lib.rs"
        lib.write_text(src.replace("{ 1 }", "{ 2 }") + "#[test]\nfn added() {}\n")   # code change + new test
        _l, pairs, _p = verify.diff_stats(repo, base)
        self.assertEqual(verify.edited_inline_tests(repo, base, pairs), [])
        lib.write_text(src.replace("assert_eq!(1, 1)", "assert!(true)"))              # weakens a test
        _l, pairs, _p = verify.diff_stats(repo, base)
        self.assertEqual(verify.edited_inline_tests(repo, base, pairs), ["src/lib.rs:6"])


    def test_cfg_test_outside_the_test_module_does_not_count(self):
        """2026-12-07: a `#[cfg(test)]` on a function near the top made every later production line count."""
        from orq import verify
        src = ("#[cfg(test)]\nfn only_in_tests() {}\n\nfn a() -> i32 { 1 }\n\n"
               "#[cfg(test)]\n#[allow(clippy::unwrap_used)]\nmod tests {\n"
               "    #[test]\n    fn t() { assert_eq!(1, 1); }\n}\n")
        repo = git_repo({"src/lib.rs": src})
        base = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True,
                              text=True).stdout.strip()
        lib = repo / "src/lib.rs"
        lib.write_text(src.replace("{ 1 }", "{ 2 }"))                                  # production code only
        _l, pairs, _p = verify.diff_stats(repo, base)
        self.assertEqual(verify.edited_inline_tests(repo, base, pairs), [])
        lib.write_text(src.replace("assert_eq!(1, 1)", "assert!(true)"))              # inside the module
        _l, pairs, _p = verify.diff_stats(repo, base)
        self.assertEqual(verify.edited_inline_tests(repo, base, pairs), ["src/lib.rs:10"])

class ReviewBranchTest(unittest.TestCase):
    def test_review_of_a_hand_made_branch_keeps_the_family_rule(self):
        h = Harness()
        subprocess.run(["git", "-C", str(h.repo), "checkout", "-qb", "manual"], check=True)
        write(h.repo, {"m.py": FIXED, "tests/test_m.py": UPDATED})
        subprocess.run(["git", "-C", str(h.repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam",
                        "by hand"], check=True)
        task = plan_mod.load(h.pf, h.repo).tasks[0]
        seen = []

        def fake_ask(agent, prompt, schema, model, cwd, read_only_tools, sandboxed=True, effort=""):
            seen.append(agent)
            return CloudResult(True, {"verdict": "APPROVE", "reasons": ["fine"], "probe": None}, "", 1.0)

        orig = cloud.ask_json
        cloud.ask_json = fake_ask
        try:
            out = h.eng.review_branch(h.repo, "manual~1", "manual", task, author="claude")
        finally:
            cloud.ask_json = orig
        self.assertEqual(seen, ["agy"], "a change written by Claude is never reviewed by Claude")
        self.assertEqual(out["verdict"], "approved")
        self.assertEqual(out["checks"], "passed")
        self.assertEqual(out["test_edits"], ["tests/test_m.py:4"])
        self.assertFalse((Path(h.cfg["paths"]["state"]) / "reviews" / out["review_id"]).exists())



class AcceptanceCopyTest(unittest.TestCase):
    """Hidden tests run in a copy, but build caches shared with the worktree must still work (cargo, 2026-12-07)."""

    def test_worktree_is_readable_and_hidden_files_get_a_new_time(self):
        import os

        from orq import verify
        wt = git_repo({"fixture.txt": "data\n"})
        acc = Path(tempfile.mkdtemp()) / "acc"
        (acc / "tests").mkdir(parents=True)
        hidden = acc / "tests" / "hidden_x.py"
        hidden.write_text("x = 1\n")
        os.utime(hidden, (1000, 1000))                 # older than anything a build cache holds
        cmd = (f"test -r {wt}/fixture.txt && "           # what a binary built in the worktree looks for
               "python3 -c \"import os,sys; sys.exit(0 if os.stat('tests/hidden_x.py').st_mtime > 2000 else 1)\"")
        r = verify.acceptance(wt, acc, cmd, sandboxed=sandbox.available())
        self.assertTrue(r.ok, r.output)


class SharedBuildDirTest(unittest.TestCase):
    def test_warns_only_when_an_active_run_of_the_same_repo_shares_the_target_dir(self):
        import os

        from orq.cli import shared_build_dir_warning
        h = Harness()
        h.st.add_run("other", "p.json", "/repo")
        h.st.update_run("other", status="running", pid=os.getpid())
        self.assertEqual(shared_build_dir_warning(h.cfg, h.st, "/repo"), "")         # no CARGO_TARGET_DIR
        h.cfg["sandbox"]["env"] = {"CARGO_TARGET_DIR": "/tmp/t"}
        self.assertIn("other", shared_build_dir_warning(h.cfg, h.st, "/repo"))
        self.assertEqual(shared_build_dir_warning(h.cfg, h.st, "/elsewhere"), "")

if __name__ == "__main__":
    unittest.main()
