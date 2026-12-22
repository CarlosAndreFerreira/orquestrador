"""The only way out of a sandbox with its own network namespace, and the filtered session bus for agy.

A namespace made with bwrap's --unshare-net has a loopback interface and nothing else, so an agent in it reaches no
host, no other local port and no DNS. This file runs twice around the agent, as a program:

  outer  on the host. Starts the relays on Unix sockets in a private directory, starts bwrap (which binds that
         directory at /run/orq), and stops everything when bwrap ends.
  inner  in the sandbox. Listens on 127.0.0.1, passes each connection to the matching Unix socket, and runs the agent.

Relays (outer side):
  model  HTTP to ONE fixed address, and only the inference paths. Ollama also offers /api/pull, /api/push and
         /api/experimental/web_fetch, which would be a way to the internet.
  web    an HTTP CONNECT proxy for an exact list of host names, port 443 (the API of a cloud agent). Each refused
         host is written to stderr.
  bus    xdg-dbus-proxy: the desktop session bus with only the named services visible.

Only the standard library, and no import from orq: it is started by path, with `python3 -I`.
"""
from __future__ import annotations

import argparse
import ctypes
import http.client
import os
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler
from pathlib import Path

GATE = "@ORQ_GATE@"                  # in the bwrap command: replaced by the private directory of the sockets
INSIDE = "/run/orq"                  # where that directory is in the sandbox
MODEL_PATHS = {("GET", "/v1/models"), ("POST", "/v1/chat/completions"), ("POST", "/api/chat")}
WEB_PORT = 3128
MAX_BODY = 256 * 1024 * 1024


# ---------------------------------------------------------------- both sides
def pump(a: socket.socket, b: socket.socket) -> None:
    """Copy both ways until both directions end."""
    def one(src: socket.socket, dst: socket.socket) -> None:
        try:
            while data := src.recv(65536):
                dst.sendall(data)
        except OSError:
            pass
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass
    t = threading.Thread(target=one, args=(a, b), daemon=True)
    t.start()
    one(b, a)
    t.join()


# ---------------------------------------------------------------- outer
class _Unix(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def handle_error(self, request, client_address):        # a client that hangs up is not news
        pass


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def address_string(self) -> str:
        return "sandbox"

    def log_message(self, fmt, *args) -> None:
        pass

    def refuse(self, code: int, what: str) -> None:
        print(f"netgate: refused {what}", file=sys.stderr, flush=True)
        body = f"orq sandbox: {what} is not allowed (sandbox.network = \"model\")\n".encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True


def model_handler(url: str):
    u = urllib.parse.urlsplit(url)

    class Model(_Handler):
        def relay(self) -> None:
            path = self.path.split("?", 1)[0]
            if (self.command, path) not in MODEL_PATHS:
                return self.refuse(403, f"{self.command} {path[:200]}")
            size = self.headers.get("Content-Length", "0")
            if self.headers.get("Transfer-Encoding") or not size.isdigit() or int(size) > MAX_BODY:
                return self.refuse(411, f"{self.command} {path} without a valid Content-Length")
            body = self.rfile.read(int(size))
            # http.client writes the Host and Content-Length headers itself: nothing here can name another host.
            up = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=None)
            try:
                try:
                    up.request(self.command, path, body=body or None, headers={
                        k: v for k in ("Content-Type", "Accept", "Authorization") if (v := self.headers.get(k))})
                    r = up.getresponse()
                except OSError as e:
                    return self.refuse(502, f"the model at {url} ({e})")
                self.send_response(r.status)
                self.send_header("Content-Type", r.headers.get("Content-Type", "application/json"))
                self.send_header("Connection", "close")      # the end of the stream is the end of the connection
                self.end_headers()
                while data := r.read1(65536):
                    self.wfile.write(data)
                    self.wfile.flush()
            finally:
                up.close()                                   # also when the agent hung up: the model stops
                self.close_connection = True

        do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = relay

    return Model


def web_handler(hosts: frozenset[str]):
    class Web(_Handler):
        def do_CONNECT(self) -> None:
            host, _, port = self.path.rpartition(":")
            if host.lower() not in hosts or port != "443":
                return self.refuse(403, self.path[:200])
            try:
                up = socket.create_connection((host, 443), timeout=30)
            except OSError as e:
                return self.refuse(502, f"{self.path} ({e})")
            up.settimeout(None)
            with up:
                self.send_response(200, "Connection established")
                self.end_headers()
                self.wfile.flush()
                pump(self.connection, up)
            self.close_connection = True

        def other(self) -> None:
            self.refuse(403, f"{self.command} {self.path[:200]}")

        do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = other

    return Web


def _serve(path: Path, handler) -> None:
    threading.Thread(target=_Unix(str(path), handler).serve_forever, daemon=True).start()


def _bus(path: Path, names: list[str]) -> int | None:
    """Start xdg-dbus-proxy and wait until it listens. It ends when the returned descriptor is closed."""
    address, tool = os.environ.get("DBUS_SESSION_BUS_ADDRESS"), shutil.which("xdg-dbus-proxy")
    if not address or not tool:
        return None
    ours, its = os.pipe()
    subprocess.Popen([tool, f"--fd={its}", address, str(path), "--filter", *(f"--talk={n}" for n in names)],
                     pass_fds=(its,), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    os.close(its)
    os.read(ours, 1)
    return ours


def outer(a: argparse.Namespace) -> int:
    # bwrap dies with this process (--die-with-parent); this process must die with orq in the same way.
    ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM)       # PR_SET_PDEATHSIG
    child: list[subprocess.Popen] = []

    def stop(sig, _frame) -> None:
        if child and child[0].poll() is None:
            child[0].kill()
        else:
            raise SystemExit(128 + sig)

    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, stop)
    # Not TMPDIR: the path of a Unix socket has at most 107 characters.
    short = os.environ.get("XDG_RUNTIME_DIR", "")
    with tempfile.TemporaryDirectory(prefix="orq-gate-", ignore_cleanup_errors=True,
                                     dir=short if os.access(short, os.W_OK) else "/tmp") as d:
        if a.model:
            _serve(Path(d) / "model", model_handler(a.model))
        if a.host:
            _serve(Path(d) / "web", web_handler(frozenset(h.lower() for h in a.host)))
        keep = _bus(Path(d) / "bus", a.bus) if a.bus else None       # noqa: F841 (open until this function ends)
        child.append(subprocess.Popen([x.replace(GATE, d) for x in a.cmd]))
        code = child[0].wait()
    return 128 - code if code < 0 else code


# ---------------------------------------------------------------- inner
def _listen(port: int, sock: str) -> None:
    server = socket.create_server(("127.0.0.1", port), backlog=64)

    def one(c: socket.socket) -> None:
        with c, socket.socket(socket.AF_UNIX) as u:
            try:
                u.connect(sock)
            except OSError:
                return
            pump(c, u)

    def loop() -> None:
        while True:
            c, _ = server.accept()
            threading.Thread(target=one, args=(c,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()


def inner(a: argparse.Namespace) -> int:
    for spec in a.listen:                    # listening before the agent starts: its first request cannot be early
        port, name = spec.split("=", 1)
        _listen(int(port), f"{INSIDE}/{name}")
    try:
        code = subprocess.Popen(a.cmd).wait()
    except OSError as e:
        print(f"netgate: cannot start {a.cmd[0]}: {e}", file=sys.stderr)
        return 127
    return 128 - code if code < 0 else code


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="side", required=True)
    o = sub.add_parser("outer")
    o.add_argument("--model")
    o.add_argument("--host", action="append", default=[])
    o.add_argument("--bus", action="append", default=[])
    i = sub.add_parser("inner")
    i.add_argument("--listen", action="append", default=[], help="PORT=SOCKET")
    argv = sys.argv[1:]
    cut = argv.index("--")
    a = ap.parse_args(argv[:cut])
    a.cmd = argv[cut + 1:]
    return outer(a) if a.side == "outer" else inner(a)


if __name__ == "__main__":
    sys.exit(main())
