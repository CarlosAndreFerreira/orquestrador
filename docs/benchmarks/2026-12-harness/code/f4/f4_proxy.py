#!/usr/bin/env python3
"""F4 Ollama proxy: strips sampling, optionally injects reasoning_effort/think, and logs every request."""
import argparse
import http.client
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

UPSTREAM = ("127.0.0.1", 11434)
SAMPLING = (
    "temperature", "top_p", "top_k", "min_p",
    "presence_penalty", "frequency_penalty", "repeat_penalty",
    "seed", "typical_p",
)
CHAT_ROUTES = ("/v1/chat/completions", "/api/chat", "/v1/completions", "/api/generate", "/v1/responses")
LOCK = threading.Lock()
LOG = Path("proxy.jsonl")
STATE_FILE = Path("proxy_state.json")


def read_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    except (OSError, ValueError):
        return {}


def normalise(body: dict, state: dict, route: str) -> dict:
    """Strip sampling, apply optional effort injection from state, and return telemetry fields."""
    seen: dict = {"stripped": {}, "injected": False}
    for k in SAMPLING:
        if k in body:
            seen["stripped"][k] = body.pop(k)
    opts = body.get("options")
    if isinstance(opts, dict):
        for k in SAMPLING:
            if k in opts:
                seen["stripped"]["options." + k] = opts.pop(k)
        if "num_predict" in opts:
            seen["num_predict"] = opts["num_predict"]
        if "num_ctx" in opts:
            seen["num_ctx"] = opts["num_ctx"]

    eff = state.get("inject_reasoning_effort")
    if eff is not None and eff != "default":
        if route.startswith("/v1/"):
            val = "none" if eff == "false" else eff
            if body.get("reasoning_effort") != val:
                body["reasoning_effort"] = val
                seen["injected"] = True
        else:
            val = False if eff == "false" else (True if eff == "true" else eff)
            if body.get("think") != val:
                body["think"] = val
                seen["injected"] = True

    for k in ("think", "reasoning_effort", "reasoning", "max_tokens", "max_completion_tokens", "stream"):
        if k in body:
            seen[k] = body[k]
    seen["tools"] = len(body.get("tools") or [])
    seen["messages"] = len(body.get("messages") or [])
    seen["model"] = body.get("model")
    return seen


def usage_from(tail: bytes) -> dict:
    text = tail.decode("utf-8", "replace")
    out = {}
    for key, rx in (
        ("prompt_tokens", r'"prompt_tokens"\s*:\s*(\d+)'),
        ("output_tokens", r'"completion_tokens"\s*:\s*(\d+)'),
        ("prompt_tokens", r'"prompt_eval_count"\s*:\s*(\d+)'),
        ("output_tokens", r'"eval_count"\s*:\s*(\d+)'),
    ):
        m = re.findall(rx, text)
        if m and key not in out:
            out[key] = int(m[-1])
    return out


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "f4-proxy"

    def log_message(self, *a):
        pass

    def _forward(self, method: str) -> None:
        t0 = time.time()
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        state = read_state()
        seen = None
        route = self.path.split("?")[0]
        if method == "POST" and route in CHAT_ROUTES and raw:
            try:
                body = json.loads(raw)
                seen = normalise(body, state, route)
                raw = json.dumps(body).encode()
            except ValueError:
                pass
        conn = http.client.HTTPConnection(*UPSTREAM, timeout=3600)
        headers = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "content-length", "connection")}
        headers["Content-Length"] = str(len(raw))
        conn.request(method, self.path, body=raw if raw else None, headers=headers)
        resp = conn.getresponse()
        self.send_response(resp.status)
        chunked = resp.getheader("Transfer-Encoding", "").lower() == "chunked" or resp.getheader("Content-Length") is None
        for k, v in resp.getheaders():
            if k.lower() in ("transfer-encoding", "connection", "content-length"):
                continue
            self.send_header(k, v)
        if chunked:
            self.send_header("Transfer-Encoding", "chunked")
        else:
            self.send_header("Content-Length", resp.getheader("Content-Length"))
        self.send_header("Connection", "close")
        self.end_headers()
        tail = b""
        try:
            while True:
                chunk = resp.read1(65536) if hasattr(resp, "read1") else resp.read(65536)
                if not chunk:
                    break
                tail = (tail + chunk)[-16384:]
                if chunked:
                    self.wfile.write(f"{len(chunk):X}\r\n".encode() + chunk + b"\r\n")
                else:
                    self.wfile.write(chunk)
                self.wfile.flush()
            if chunked:
                self.wfile.write(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            conn.close()
            self.close_connection = True
        if seen is not None:
            rec = {
                "ts": round(t0, 3),
                "tag": state.get("tag", ""),
                "route": self.path.split("?")[0],
                "status": resp.status,
                "seconds": round(time.time() - t0, 2),
                **seen,
                **usage_from(tail),
            }
            with LOCK, LOG.open("a") as f:
                f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")

    def do_GET(self):
        self._forward("GET")

    def do_POST(self):
        self._forward("POST")

    def do_HEAD(self):
        self._forward("HEAD")


def start_server(port: int, log_path: Path, state_path: Path) -> ThreadingHTTPServer:
    global LOG, STATE_FILE
    LOG = log_path.resolve()
    STATE_FILE = state_path.resolve()
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=11520)
    ap.add_argument("--log", default="proxy.jsonl")
    ap.add_argument("--state-file", default="proxy_state.json")
    a = ap.parse_args()
    LOG = Path(a.log).resolve()
    STATE_FILE = Path(a.state_file).resolve()
    ThreadingHTTPServer(("127.0.0.1", a.port), Handler).serve_forever()
