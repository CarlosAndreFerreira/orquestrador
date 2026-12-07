#!/usr/bin/env python3
"""F4 lite harness: identical loop/tools to F3's harness/lite.py, with explicit --think and --num-ctx controls."""
import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

# Reuse exact SYSTEM, TOOLS, Workspace, call, preload from F3's lite.py without copying logic.
F3_HARNESS_DIR = Path(__file__).resolve().parent.parent / "f3"   # published layout: code/f3/lite.py
sys.path.insert(0, str(F3_HARNESS_DIR))
import lite  # noqa: E402

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def elide_scaled(messages: list, max_chars: int) -> None:
    """Shorten oldest tool results first when conversation exceeds max_chars."""
    total = sum(len(m.get("content") or "") for m in messages)
    for m in messages[2:]:
        if total <= max_chars:
            break
        if m["role"] == "tool" and len(m["content"]) > 200:
            total -= len(m["content"]) - 60
            m["content"] = m["content"][:60] + " ... [older output elided]"


def chat(base: str, model: str, messages: list, tools: list, think_val: str, num_ctx: int) -> dict:
    payload: dict = {
        "model": model,
        "messages": messages,
        "stream": False,
        "options": {"num_ctx": num_ctx},
        "tools": [{"type": "function", "function": t} for t in tools],
    }
    if think_val != "default":
        if think_val == "false":
            payload["think"] = False
        elif think_val == "true":
            payload["think"] = True
        else:
            payload["think"] = think_val
    body = json.dumps(payload).encode()
    req = urllib.request.Request(f"{base}/api/chat", data=body, headers={"Content-Type": "application/json"})
    with _OPENER.open(req, timeout=960) as r:
        return json.loads(r.read())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--think", choices=("default", "false", "true", "low", "medium", "high", "xhigh"), default="default")
    ap.add_argument("--num-ctx", type=int, default=131072)
    ap.add_argument("--task", required=True)
    ap.add_argument("--cwd", required=True)
    a = ap.parse_args()

    spec = json.loads(Path(a.task).read_text())
    ws = lite.Workspace(Path(a.cwd), spec["gate"])
    messages = [
        {"role": "system", "content": lite.SYSTEM},
        {"role": "user", "content": spec["prompt"] + lite.preload(ws, spec.get("files", []))},
    ]
    ctx_chars = min(lite.CONTEXT_CHARS, max(32_000, int(a.num_ctx * 2.8)))
    nudged = False
    for turn in range(1, lite.MAX_TURNS + 1):
        elide_scaled(messages, ctx_chars)
        r = chat(a.base_url, a.model, messages, lite.TOOLS, a.think, a.num_ctx)
        msg = r.get("message") or {}
        calls = msg.get("tool_calls") or []
        messages.append({
            "role": "assistant",
            "content": msg.get("content") or "",
            **({"tool_calls": calls} if calls else {}),
        })
        lite.log(
            "turn",
            n=turn,
            calls=[c.get("function", {}).get("name") for c in calls],
            text=(msg.get("content") or "")[:200],
            prompt_tokens=r.get("prompt_eval_count"),
            output_tokens=r.get("eval_count"),
            thinking_chars=len(msg.get("thinking") or ""),
            prompt_eval_s=round((r.get("prompt_eval_duration") or 0) / 1e9, 2),
            eval_s=round((r.get("eval_duration") or 0) / 1e9, 2),
            total_s=round((r.get("total_duration") or 0) / 1e9, 2),
        )
        if not calls:
            if nudged:
                lite.log("end", reason="no tool call twice")
                return
            nudged = True
            messages.append({
                "role": "user",
                "content": "Use the tools to make the change. Call check() to run the gate and done(summary) when finished.",
            })
            continue
        for c in calls:
            fn = c.get("function") or {}
            out, finished = lite.call(ws, fn.get("name", ""), fn.get("arguments"))
            lite.log("tool", name=fn.get("name"), result=out[:300])
            messages.append({"role": "tool", "content": out, "tool_name": fn.get("name", "")})
            if finished:
                lite.log("end", reason="done", summary=str((fn.get("arguments") or {}).get("summary", ""))[:500])
                return
    lite.log("end", reason=f"turn cap {lite.MAX_TURNS}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        lite.log("crash", error=repr(e)[:500])
        sys.exit(1)
