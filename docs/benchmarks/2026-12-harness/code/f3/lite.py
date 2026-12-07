#!/usr/bin/env python3
"""orq-lite: a light but structured coding harness for local models (F3 candidate H4; design in DESENHO-orq-lite.md).

Standard library only, so it runs inside orq's sandbox with `python3 -I`. Talks to Ollama's /api/chat with native
tool calls. The orq side decides the flow; the model only reads, searches, edits and asks for the gate.

- Short system prompt and 6 tools: read, search, edit (exact replace), write (whole file), check (the task's gate,
  at most CHECK_BUDGET times), done.
- Localization done for the model: the plan's `files` are in the first message.
- Tolerant tool validation: a malformed call gets an error that says what is missing; a failed edit shows the
  closest lines and the match count.
- No free shell: no rm, no git, no test runner other than the gate.
"""
import argparse
import difflib
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

CHECK_BUDGET = 3
MAX_TURNS = 60
READ_LINES = 400
FILE_PRELOAD_LINES = 400
CONTEXT_CHARS = 360_000          # ~90K tokens: older tool results are elided above this

SYSTEM = """You are a careful software engineer working in a git repository. Make the change the task asks for, \
nothing else.

Tools:
- read(path, start, end): view a file with line numbers.
- search(pattern, path): ripgrep the repository.
- edit(path, old, new): replace text that appears EXACTLY ONCE in the file. Copy `old` from read output, \
without the line numbers.
- write(path, content): write a whole file (new files, or small files you rewrite completely).
- check(): run the task's gate (build, tests, lint). You may call it only %d times, so call it when you believe \
the work is complete or to see a build error.
- done(summary): finish. Call it when the gate passes and every criterion is met, or when you cannot go further.

Rules: keep existing tests; never weaken or delete them; do not edit build or lint configuration to make the gate \
pass; prefer small edits over rewriting large files.""" % CHECK_BUDGET

TOOLS = [
    {"name": "read", "description": "Read a file with line numbers.",
     "parameters": {"type": "object", "required": ["path"], "properties": {
         "path": {"type": "string"}, "start": {"type": "integer"}, "end": {"type": "integer"}}}},
    {"name": "search", "description": "Search the repository with a regular expression (ripgrep).",
     "parameters": {"type": "object", "required": ["pattern"], "properties": {
         "pattern": {"type": "string"}, "path": {"type": "string"}}}},
    {"name": "edit", "description": "Replace `old` (must appear exactly once) with `new` in a file.",
     "parameters": {"type": "object", "required": ["path", "old", "new"], "properties": {
         "path": {"type": "string"}, "old": {"type": "string"}, "new": {"type": "string"}}}},
    {"name": "write", "description": "Write the whole content of a file (creates directories).",
     "parameters": {"type": "object", "required": ["path", "content"], "properties": {
         "path": {"type": "string"}, "content": {"type": "string"}}}},
    {"name": "check", "description": "Run the task's gate commands and return the result.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "done", "description": "Finish the task.",
     "parameters": {"type": "object", "required": ["summary"], "properties": {"summary": {"type": "string"}}}},
]


def log(event: str, **kw) -> None:
    print(json.dumps({"t": round(time.time(), 1), "event": event, **kw}, ensure_ascii=False)[:2000], flush=True)


class Workspace:
    def __init__(self, root: Path, gate: list[str]):
        self.root, self.gate, self.checks = root.resolve(), gate, 0

    def path(self, p: str) -> Path:
        q = (self.root / p).resolve()
        if q != self.root and self.root not in q.parents:
            raise ValueError(f"path {p!r} is outside the repository")
        if ".git" in q.relative_to(self.root).parts:
            raise ValueError("the .git directory is off limits")
        return q

    def read(self, path: str, start: int = 1, end: int | None = None) -> str:
        f = self.path(path)
        if not f.is_file():
            return f"error: {path} does not exist" + self._near(path)
        lines = f.read_text(errors="replace").splitlines()
        start = max(1, int(start or 1))
        end = min(len(lines), int(end) if end else start + READ_LINES - 1, start + READ_LINES - 1)
        body = "\n".join(f"{i:5d}\t{lines[i - 1]}" for i in range(start, end + 1))
        more = f"\n... ({len(lines) - end} more lines; read with start={end + 1})" if end < len(lines) else ""
        return f"{path} (lines {start}-{end} of {len(lines)}):\n{body}{more}"

    def _near(self, path: str) -> str:
        name = Path(path).name
        hits = subprocess.run(["rg", "--files", "-g", f"*{name}*"], cwd=self.root, capture_output=True,
                              text=True).stdout.split()[:5]
        return ("; similar paths: " + ", ".join(hits)) if hits else ""

    def search(self, pattern: str, path: str = ".") -> str:
        self.path(path or ".")
        r = subprocess.run(["rg", "-n", "--no-heading", "-m", "20", "-e", pattern, path or "."], cwd=self.root,
                           capture_output=True, text=True)
        lines = r.stdout.splitlines()
        if not lines:
            return f"no matches for {pattern!r}" + (f" ({r.stderr.strip()[:200]})" if r.stderr.strip() else "")
        return "\n".join(lines[:50]) + (f"\n... ({len(lines) - 50} more)" if len(lines) > 50 else "")

    def edit(self, path: str, old: str, new: str) -> str:
        f = self.path(path)
        if not f.is_file():
            return f"error: {path} does not exist; use write to create it" + self._near(path)
        text = f.read_text()
        n = text.count(old)
        if n == 1:
            f.write_text(text.replace(old, new, 1))
            return f"ok: {path} edited"
        if n > 1:
            return f"error: `old` appears {n} times in {path}; include more surrounding lines so it is unique"
        first = next((ln for ln in old.splitlines() if ln.strip()), "")
        close = difflib.get_close_matches(first, text.splitlines(), n=3, cutoff=0.5)
        hint = ("\nclosest lines in the file:\n" + "\n".join(close)) if close else ""
        return f"error: `old` was not found in {path} (whitespace must match exactly; read the file again){hint}"

    def write(self, path: str, content: str) -> str:
        f = self.path(path)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content)
        return f"ok: wrote {path} ({len(content.splitlines())} lines)"

    def check(self) -> str:
        if self.checks >= CHECK_BUDGET:
            return f"check budget used ({CHECK_BUDGET}); fix what you can and call done"
        self.checks += 1
        out = []
        for cmd in self.gate:
            try:
                r = subprocess.run(cmd, shell=True, cwd=self.root, capture_output=True, text=True, timeout=900)
            except subprocess.TimeoutExpired:
                return f"$ {cmd}\ntimed out after 900 s (check {self.checks}/{CHECK_BUDGET})"
            out.append(f"$ {cmd}\n[exit {r.returncode}]")
            if r.returncode:
                tail = (r.stdout + r.stderr)[-3000:]
                return "\n".join(out) + f"\n{tail}\nGATE FAILED (check {self.checks}/{CHECK_BUDGET})"
        return "\n".join(out) + f"\nGATE PASSED (check {self.checks}/{CHECK_BUDGET}). If every criterion is met, call done."


def call(ws: Workspace, name: str, args) -> tuple[str, bool]:
    if isinstance(args, str):
        try:
            args = json.loads(args or "{}")
        except ValueError:
            return f"error: arguments for {name} are not valid JSON", False
    args = args or {}
    spec = next((t for t in TOOLS if t["name"] == name), None)
    if spec is None:
        return f"error: unknown tool {name!r}; tools: {', '.join(t['name'] for t in TOOLS)}", False
    missing = [k for k in spec["parameters"].get("required", []) if k not in args]
    if missing:
        return f"error: {name} needs {', '.join(missing)}", False
    if name == "done":
        return "ok", True
    try:
        fn = getattr(ws, name)
        known = {k: v for k, v in args.items() if k in spec["parameters"]["properties"]}
        return fn(**known), False
    except (ValueError, OSError, TypeError) as e:
        return f"error: {e}", False


def chat(base: str, model: str, messages: list, tools: list) -> dict:
    body = json.dumps({"model": model, "messages": messages, "stream": False,
                       "tools": [{"type": "function", "function": t} for t in tools]}).encode()
    req = urllib.request.Request(f"{base}/api/chat", data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=1800) as r:
        return json.loads(r.read())


def elide(messages: list) -> None:
    """Keep the conversation under CONTEXT_CHARS by shortening the oldest tool results first."""
    total = sum(len(m.get("content") or "") for m in messages)
    for m in messages[2:]:
        if total <= CONTEXT_CHARS:
            break
        if m["role"] == "tool" and len(m["content"]) > 200:
            total -= len(m["content"]) - 60
            m["content"] = m["content"][:60] + " ... [older output elided]"


def preload(ws: Workspace, files: list[str]) -> str:
    parts = []
    for p in files[:8]:
        try:
            f = ws.path(p)
        except ValueError:
            continue
        if f.is_file():
            lines = f.read_text(errors="replace").splitlines()
            shown = "\n".join(f"{i:5d}\t{ln}" for i, ln in enumerate(lines[:FILE_PRELOAD_LINES], 1))
            more = f"\n... ({len(lines) - FILE_PRELOAD_LINES} more lines)" if len(lines) > FILE_PRELOAD_LINES else ""
            parts.append(f"=== {p} ({len(lines)} lines) ===\n{shown}{more}")
        else:
            parts.append(f"=== {p} === (does not exist yet)")
    return ("\n\nFiles named by the task:\n" + "\n\n".join(parts)) if parts else ""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--task", required=True)
    ap.add_argument("--cwd", required=True)
    a = ap.parse_args()
    spec = json.loads(Path(a.task).read_text())
    ws = Workspace(Path(a.cwd), spec["gate"])
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": spec["prompt"] + preload(ws, spec.get("files", []))}]
    nudged = False
    for turn in range(1, MAX_TURNS + 1):
        elide(messages)
        r = chat(a.base_url, a.model, messages, TOOLS)
        msg = r.get("message") or {}
        calls = msg.get("tool_calls") or []
        messages.append({"role": "assistant", "content": msg.get("content") or "",
                         **({"tool_calls": calls} if calls else {})})
        log("turn", n=turn, calls=[c.get("function", {}).get("name") for c in calls],
            text=(msg.get("content") or "")[:300], prompt_tokens=r.get("prompt_eval_count"),
            output_tokens=r.get("eval_count"))
        if not calls:
            if nudged:
                log("end", reason="no tool call twice")
                return
            nudged = True
            messages.append({"role": "user", "content": "Use the tools to make the change. Call check() to run "
                                                        "the gate and done(summary) when finished."})
            continue
        for c in calls:
            fn = c.get("function") or {}
            out, finished = call(ws, fn.get("name", ""), fn.get("arguments"))
            log("tool", name=fn.get("name"), result=out[:300])
            messages.append({"role": "tool", "content": out, "tool_name": fn.get("name", "")})
            if finished:
                log("end", reason="done", summary=str((fn.get("arguments") or {}).get("summary", ""))[:500])
                return
    log("end", reason=f"turn cap {MAX_TURNS}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:      # the runner judges the workspace either way; record why the loop stopped
        log("crash", error=repr(e)[:500])
        sys.exit(1)
