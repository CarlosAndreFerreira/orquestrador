#!/usr/bin/env python3
"""F3 Ollama proxy: every harness talks to Ollama through this, so they all get the same model settings and every
request is recorded.

- Removes client-set sampling (temperature, top_p, top_k, min_p, penalties, seed), on the OpenAI-compatible routes
  and in Ollama's `options`, so the model's own defaults apply to every harness.
- Leaves thinking alone, but records what the client asked for (think, reasoning_effort, reasoning).
- Records, per request: run tag, route, think flags, output cap, tool count, prompt and output tokens, seconds.
- Streams responses through unchanged.

  python3 proxy.py --port 11500 --log proxy.jsonl --tag-file current_tag
"""
import argparse
import http.client
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

UPSTREAM = ("127.0.0.1", 11434)
SAMPLING = ("temperature", "top_p", "top_k", "min_p", "presence_penalty", "frequency_penalty", "repeat_penalty",
            "seed", "typical_p")
CHAT_ROUTES = ("/v1/chat/completions", "/api/chat", "/v1/completions", "/api/generate", "/v1/responses")
LOCK = threading.Lock()


def normalise(body: dict) -> dict:
    """Strip sampling; return what was stripped and the think/limit fields seen (for the log)."""
    seen = {"stripped": {}}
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
    for k in ("think", "reasoning_effort", "reasoning", "max_tokens", "max_completion_tokens", "stream"):
        if k in body:
            seen[k] = body[k]
    seen["tools"] = len(body.get("tools") or [])
    seen["messages"] = len(body.get("messages") or [])
    seen["model"] = body.get("model")
    return seen


def usage_from(tail: bytes) -> dict:
    """Prompt/output tokens from the end of a response (OpenAI `usage` or Ollama eval counts)."""
    text = tail.decode("utf-8", "replace")
    out = {}
    for key, rx in (("prompt_tokens", r'"prompt_tokens"\s*:\s*(\d+)'), ("output_tokens", r'"completion_tokens"\s*:\s*(\d+)'),
                    ("prompt_tokens", r'"prompt_eval_count"\s*:\s*(\d+)'), ("output_tokens", r'"eval_count"\s*:\s*(\d+)')):
        m = re.findall(rx, text)
        if m and key not in out:
            out[key] = int(m[-1])
    return out


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "f3-proxy"

    def log_message(self, *a):   # quiet
        pass

    def _forward(self, method: str) -> None:
        t0 = time.time()
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        seen = None
        if method == "POST" and self.path.split("?")[0] in CHAT_ROUTES and raw:
            try:
                body = json.loads(raw)
                seen = normalise(body)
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
                tail = (tail + chunk)[-8192:]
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
            rec = {"ts": round(t0, 3), "tag": TAG_FILE.read_text().strip() if TAG_FILE.exists() else "",
                   "route": self.path.split("?")[0], "status": resp.status, "seconds": round(time.time() - t0, 2),
                   **seen, **usage_from(tail)}
            with LOCK, LOG.open("a") as f:
                f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")

    def do_GET(self):
        self._forward("GET")

    def do_POST(self):
        self._forward("POST")

    def do_HEAD(self):
        self._forward("HEAD")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=11500)
    ap.add_argument("--log", default="proxy.jsonl")
    ap.add_argument("--tag-file", default="current_tag")
    a = ap.parse_args()
    LOG, TAG_FILE = Path(a.log).resolve(), Path(a.tag_file).resolve()
    ThreadingHTTPServer(("127.0.0.1", a.port), Handler).serve_forever()
