"""The doors out of the sandbox: /run, and the network of the agents (sandbox.network)."""
import copy
import http.server
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orq import cloud, config, policy, proc, sandbox, verify


def cfg(**over):
    return config._merge(copy.deepcopy(config.DEFAULTS), over)


class FakeModel(http.server.BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        self.answer(b'{"data": []}')

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.answer(b"data: " + body + b"\n\ndata: [DONE]\n\n")

    def answer(self, body: bytes):
        self.seen.append((self.command, self.path, self.headers.get("Host")))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(body)


CLIENT = """
import http.client, socket, sys
def ask(method, path, port, body=None, headers={}):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        c.request(method, path, body=body, headers=headers); r = c.getresponse(); return r.status, r.read().decode()
    except OSError as e:
        return type(e).__name__, ""
def reach(host, port):
    try:
        socket.create_connection((host, port), timeout=3).close(); return "open"
    except OSError as e:
        return "closed"
"""


@unittest.skipUnless(sandbox.available(), "needs bwrap")
class NetworkOfTheAgents(unittest.TestCase):
    def setUp(self):
        FakeModel.seen = []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.wt = Path(tempfile.mkdtemp(prefix="orq-net-"))
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(sandbox.configure, {})

    def run_py(self, code: str, **kw):
        cmd = sandbox.wrap(["/usr/bin/python3", "-c", CLIENT + code], rw=(self.wt,), **kw)
        return proc.run(cmd, cwd=self.wt, timeout=30)

    def model(self) -> sandbox.Gate:
        return sandbox.Gate(model=f"http://127.0.0.1:{self.port}")

    def test_only_the_inference_paths_of_the_model_answer(self):
        r = self.run_py(f"p = {self.port}\n"
                        "print(ask('GET', '/v1/models', p)); print(ask('POST', '/v1/chat/completions', p, 'hello'))\n"
                        "for m, u in (('POST', '/api/pull'), ('POST', '/api/experimental/web_fetch'),\n"
                        "             ('GET', '/x/@v/list'), ('GET', 'http://github.com/')):\n"
                        "    print(ask(m, u, p, '{}', {'Host': 'github.com'})[0])\n", gate=self.model())
        self.assertTrue(r.ok, r.output)
        out = [x for x in r.output.splitlines() if not x.startswith("netgate:")]
        self.assertEqual(out[0], str((200, '{"data": []}')))
        self.assertIn("data: hello", out[1])
        self.assertEqual(out[2:], ["403"] * 4)
        self.assertEqual([x[:2] for x in FakeModel.seen], [("GET", "/v1/models"), ("POST", "/v1/chat/completions")])
        self.assertIn("netgate: refused POST /api/pull", r.output)

    def test_no_other_host_or_local_port(self):
        other = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(other.close)
        r = self.run_py(f"print(reach('127.0.0.1', {other.getsockname()[1]}), reach('1.1.1.1', 443))\n"
                        "print(reach('github.com', 443))", gate=self.model())
        self.assertEqual(r.output.split(), ["closed"] * 3, r.output)

    def test_a_cloud_cli_reaches_its_own_api_only(self):
        r = self.run_py("import os\nprint(os.environ['HTTPS_PROXY'])\n"
                        "c = http.client.HTTPConnection('127.0.0.1', 3128, timeout=5)\n"
                        "for h in ('github.com:443', 'api.example.com:22', 'api.example.com.evil.org:443'):\n"
                        "    s = socket.create_connection(('127.0.0.1', 3128), timeout=5)\n"
                        "    s.sendall(f'CONNECT {h} HTTP/1.1\\r\\nHost: {h}\\r\\n\\r\\n'.encode())\n"
                        "    print(s.recv(100).split()[1].decode())\n", gate=sandbox.Gate(hosts=("api.example.com",)))
        out = [x for x in r.output.splitlines() if not x.startswith("netgate:")]
        self.assertEqual(out, ["http://127.0.0.1:3128", "403", "403", "403"], r.output)

    def test_no_session_bus_and_no_docker_socket_in_any_mode(self):
        for kw in ({}, {"no_network": True, "clean_env": True}, {"gate": self.model()}):
            r = proc.run(sandbox.wrap(["sh", "-c", "ls /run/user /run/docker.sock /var/run/docker.sock /run/dbus"],
                                      **kw), timeout=20)
            self.assertFalse(r.ok, f"{kw}: {r.output}")
            self.assertNotIn("bus\n", r.output.replace("/run/dbus", ""))

    def test_a_masked_path_is_hidden_inside_a_bound_one(self):
        for n in ("crate-1.0", "crate-1.1"):
            (self.wt / n).mkdir()
            (self.wt / n / "lib.rs").write_text(n)
        (self.wt / "crate-1.1.crate").write_text("packed")
        sandbox.configure({"mask": [str(self.wt / "crate-1.1"), str(self.wt / "crate-1.1.crate")]})
        r = proc.run(sandbox.wrap(["sh", "-c", "cat crate-1.0/lib.rs; ls -A crate-1.1 | wc -l; "
                                   "cat crate-1.1.crate"], rw=(self.wt,)), cwd=self.wt, timeout=20)
        self.assertTrue(r.output.startswith("crate-1.00\n"), r.output)
        self.assertNotIn("packed", r.output)

    def test_a_mask_that_would_hide_nothing_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "does not exist"):
            config.validate(cfg(sandbox={"mask": ["/no/such/path"]}))

    def test_masks_are_for_agents_and_acceptance_rw_is_for_the_hidden_tests(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:          # neither HOME nor /tmp: visible through /
            build, secret = Path(d) / "build", self.wt / "secret"
            build.mkdir()
            (build / "bin").write_text("compiled hidden test")
            secret.mkdir()
            (secret / "fix").write_text("the fix")
            sandbox.configure({"mask": [str(secret)], "acceptance_rw": [str(build)]})
            show = f"cat {build}/bin; cat {secret}/fix"
            agent = proc.run(sandbox.wrap(["sh", "-c", show], rw=(self.wt,)), cwd=self.wt, timeout=20).output
            self.assertNotIn("hidden", agent)
            self.assertNotIn("the fix", agent)
            gate = verify.gate(self.wt, [f"cat {secret}/fix", f"! cat {build}/bin"])
            self.assertTrue(gate.ok, gate.output)
            (self.wt / "acc").mkdir()
            a = verify.acceptance(self.wt, self.wt / "acc", f"cat {build}/bin && touch {build}/new")
            self.assertTrue(a.ok and (build / "new").exists(), a.output)

    @unittest.skipUnless(shutil.which("cargo"), "needs cargo")
    def test_a_compiled_test_reads_the_hidden_data_file(self):
        """The path of the crate is compiled into the test, and here only a data file is hidden: cargo has no reason to
        build again. The gate has built the crate first, as in a real round, and the check runs twice."""
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            wt, acc, shared, build = (Path(d) / x for x in ("wt", "acc", "shared", "build"))
            for p in (wt / "src", acc, shared, build):
                p.mkdir(parents=True)
            (wt / "Cargo.toml").write_text('[package]\nname = "k"\nversion = "0.1.0"\nedition = "2021"\n')
            (wt / "src/lib.rs").write_text('#[test]\nfn data() {\n    let p = concat!(env!("CARGO_MANIFEST_DIR"), '
                                           '"/data.txt");\n    assert_eq!(std::fs::read_to_string(p).expect(p), '
                                           '"hidden");\n}\n')
            (wt / "data.txt").write_text("agent")
            (acc / "data.txt").write_text("hidden")
            rust = {"ro": ["~/.cargo", "~/.rustup"], "rw": [str(shared)], "env": {"CARGO_TARGET_DIR": str(shared)}}
            for own, cmd in ((True, f"CARGO_TARGET_DIR={build} cargo test --offline"), (False, "cargo test --offline")):
                sandbox.configure(rust | ({"acceptance_rw": [str(build)]} if own else {}))
                gate = verify.gate(wt, ["cargo test --offline --no-run"])
                self.assertTrue(gate.ok, gate.output)
                for n in (1, 2):
                    with self.subTest(own_build_directory=own, n=n):
                        a = verify.acceptance(wt, acc, cmd)
                        self.assertTrue(a.ok, a.output)
            self.assertEqual((wt / "data.txt").read_text(), "agent")

    def test_the_agent_writes_its_conversation_in_the_folder_of_the_run(self):
        old, own = self.wt / "projects", self.wt / "run" / "claude"
        old.mkdir()
        (old / "other-project").write_text("private")
        cmd = ["sh", "-c", f"ls {old}; echo mine > {old}/new"]
        r = proc.run(sandbox.wrap(cmd, rw=(self.wt,), hide=(old,), instead=((old, own),)), cwd=self.wt, timeout=20)
        self.assertEqual((r.status, r.output.strip()), ("exit:0", ""))
        self.assertEqual((own / "new").read_text(), "mine\n")
        self.assertFalse((old / "new").exists())

    def test_a_closed_workspace_has_no_later_commit(self):
        from orq.engine import Engine
        repo = self.wt / "repo"

        def git(*a, at=repo):
            return subprocess.run(["git", "-C", str(at), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a],
                                  capture_output=True, text=True)
        repo.mkdir()
        git("init", "-q", "-b", "main")
        shas = []
        for text in ("old", "base", "fix"):
            (repo / "f").write_text(text)
            git("add", "f")
            git("commit", "-qm", text)
            shas.append(git("rev-parse", "HEAD").stdout.strip())
        for network, seen in (("model", False), ("open", True)):
            eng = Engine(cfg(sandbox={"network": network}, paths={"state": tempfile.mkdtemp()}), mock.Mock(),
                         mem=mock.Mock())
            self.addCleanup(sandbox.configure, {})
            wt = self.wt / f"wt-{network}"
            eng.workspace(repo, wt, shas[1], "orq/x")
            self.assertEqual((wt / "f").read_text(), "base")
            self.assertEqual(git("log", "--format=%s", at=wt).stdout.split(), ["base", "old"])
            self.assertEqual(git("cat-file", "-e", shas[2], at=wt).returncode == 0, seen)
            self.assertEqual(git("remote", at=wt).stdout, "")

    def test_exit_code_and_output_pass_through(self):
        r = proc.run(sandbox.wrap(["sh", "-c", "echo out; exit 7"], gate=self.model()), timeout=20)
        self.assertEqual((r.status, r.output.strip()), ("exit:7", "out"))
        r = proc.run(sandbox.wrap(["/no/such/program"], gate=self.model()), timeout=20)
        self.assertEqual(r.status, "exit:127")

    def test_nothing_is_left_when_orq_stops_the_group(self):
        mark = f"31.{os.getpid()}"
        p = subprocess.Popen(sandbox.wrap(["sleep", mark], gate=self.model()), start_new_session=True)

        def alive() -> bool:
            return subprocess.run(["pgrep", "-f", f"^sleep {mark}"], capture_output=True).returncode == 0
        end = time.time() + 10
        while not alive() and time.time() < end:
            time.sleep(0.05)
        self.assertTrue(alive())
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(p.pid, sig)
            except ProcessLookupError:
                pass
            time.sleep(0.3)
        p.wait(timeout=10)
        self.assertFalse(alive())

    def test_the_config_decides_and_checks_are_not_affected(self):
        self.assertFalse(sandbox.agent_gate(model="http://127.0.0.1:1").closed)            # open by default
        sandbox.configure({"network": "model"})
        self.assertTrue(sandbox.agent_gate(model="http://127.0.0.1:1").closed)
        self.assertNotIn("--unshare-net", sandbox.wrap(["true"]))      # acceptance with "network": true keeps it


class ClosedNetworkRules(unittest.TestCase):
    def test_the_default_is_open(self):
        self.assertEqual(config.DEFAULTS["sandbox"]["network"], "open")

    def test_what_cannot_be_closed_is_refused(self):
        config.validate(cfg(sandbox={"network": "model"}))
        for bad in ({"sandbox": {"network": "off"}},
                    {"sandbox": {"network": "model", "enabled": False}},
                    {"sandbox": {"network": "model"}, "executor": {"harness": "opencode"}},
                    {"sandbox": {"network": "model"}, "ladder": [{"kind": "cloud", "agent": "agy", "rounds": 1}]}):
            with self.assertRaises(ValueError, msg=json.dumps(bad)):
                config.validate(cfg(**bad))

    def test_agents_with_a_web_search_stay_out_of_the_executors_loop(self):
        closed = cfg(sandbox={"network": "model"})
        self.assertTrue(policy.searches_the_web(closed, "agy"))
        self.assertFalse(policy.searches_the_web(closed, "claude"))
        self.assertFalse(policy.searches_the_web(cfg(), "agy"))

    def test_agy_reads_the_hidden_tests_but_does_not_review_or_advise(self):
        from orq.engine import Engine
        asked = []

        def fake(agent, *a, **kw):
            asked.append(agent)
            return cloud.CloudResult(True, {"verdict": "APPROVE", "hint": "h", "reasons": []}, "", 1.0)
        eng = Engine(cfg(sandbox={"network": "model"}, paths={"state": tempfile.mkdtemp()}),
                     mock.Mock(calls_today=lambda a: 0), mem=mock.Mock())
        self.addCleanup(sandbox.configure, {})
        with mock.patch.object(cloud, "ask_json", fake):
            for kind in ("review", "acceptance_review"):
                eng.ask_reviewer("r", "t", kind, "p", {}, Path("."), "qwen4:35b-a3b")
        self.assertEqual(asked, ["claude", "agy"])

    def test_claude_loses_its_web_tools_only_when_closed(self):
        seen = []
        self.addCleanup(sandbox.configure, {})

        def fake(cmd, **kw):
            seen.append(cmd)
            return mock.Mock(status="timeout", seconds=1)
        with mock.patch.object(proc, "run", fake):
            cloud.claude_json("x", {}, "opus", Path("."), read_only_tools=True, sandboxed=False)
            sandbox.configure({"network": "model"})
            cloud.claude_json("x", {}, "opus", Path("."), read_only_tools=True, sandboxed=False)
        self.assertNotIn("WebSearch", seen[0])
        self.assertIn("WebSearch", seen[1])


if __name__ == "__main__":
    unittest.main()
