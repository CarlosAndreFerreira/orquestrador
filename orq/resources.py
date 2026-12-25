"""Dynamic memory management for local models on a unified-memory machine (Strix Halo: CPU and GPU share RAM).

Rules:
- Gate every model load on MemAvailable (/proc/meminfo), not on VRAM figures: on unified memory the GPU
  "VRAM" is ordinary RAM.
- The memory a model needs = what it used last time it was loaded with the same context (learned from /api/ps),
  or an estimate (file size x 1.25 + 4 GiB for the KV cache at 64k context) before the first such load. Never less
  than the file size: /api/ps can report far too little (see `need`).
- The context a model gets is the server's decision, not orq's: it is read after the load (see `load`).
- Evict only models that orq itself loaded and that are idle. Open WebUI and the user's own OpenCode share
  this Ollama: their models are never unloaded. If memory is still short, the caller waits (queues).
- At most `max_parallel` local agent rounds at the same time, across processes (file lock slots). Memory
  bandwidth (~256 GB/s), not memory size, is the limit for two decoding models at once.
- A model that a held slot is using is never evicted, even if orq owns it: with tasks in parallel, one task's
  escalation to another model must not unload the model of a round still running.
- models.json is changed only under a file lock (threads and processes).
"""
from __future__ import annotations

import fcntl
import json
import os
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

GIB = 1024 ** 3


def mem_available() -> int:
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) * 1024
    raise RuntimeError("MemAvailable not found in /proc/meminfo")


class Ollama:
    def __init__(self, url: str = "http://127.0.0.1:11434"):
        self.url = url.rstrip("/")

    def _req(self, path: str, body: dict | None = None, timeout: float = 30) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:  # local Ollama only (127.0.0.1)
            return json.loads(r.read() or b"{}")

    def loaded(self) -> dict[str, int]:
        """Loaded model name -> bytes in memory."""
        return {name: size for name, (size, _ctx) in self.ps().items()}

    def ps(self) -> dict[str, tuple[int, int]]:
        """Loaded model name -> (bytes in memory, context length; 0 = not reported)."""
        return {m["name"]: (int(m.get("size", 0)), int(m.get("context_length") or 0))
                for m in self._req("/api/ps").get("models", [])}

    def load(self, model: str, timeout: float = 600) -> None:
        """Load `model` as a /v1 request would: with no options. /v1 cannot carry `num_ctx`, so it always gets the
        server's context for the model (OLLAMA_CONTEXT_LENGTH, or `num_ctx` in the model tag), and reloads a model
        that was loaded with another one (checked on Ollama 0.40.25, 2026-12-23). Asking for a `num_ctx` here would
        only be undone by the agent's first request."""
        self._req("/api/generate", {"model": model}, timeout=timeout)

    def file_size(self, model: str) -> int:
        for m in self._req("/api/tags").get("models", []):
            if m["name"] == model:
                return int(m.get("size", 0))
        raise KeyError(f"model {model} is not installed in Ollama")

    def unload(self, model: str) -> None:
        self._req("/api/generate", {"model": model, "keep_alive": 0})


class MemoryManager:
    def __init__(self, state_dir: Path, ollama: Ollama | None = None, reserve_gib: float = 16,
                 max_parallel: int = 2, meminfo=mem_available, context: int = 131072):
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.ollama = ollama or Ollama()
        self.reserve = int(reserve_gib * GIB)
        self.max_parallel = max_parallel
        self.meminfo = meminfo
        self.context = int(context)          # the context orq asks for: executor.context_limit
        self.db = self.dir / "models.json"   # learned sizes and the models orq owns

    @contextmanager
    def _db_lock(self):
        with open(self.dir / "models.lock", "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    def busy_models(self, except_slot: int | None = None) -> set[str]:
        """Models of the local rounds running now in other slots (a slot's model file counts only while its lock
        is held: a file left by a crashed process is ignored)."""
        busy = set()
        for i in range(self.max_parallel):
            mf = self.dir / f"slot{i}.model"
            if i == except_slot or not mf.exists():
                continue
            with open(self.dir / f"slot{i}.lock", "w") as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:          # held: the round is running
                    try:
                        busy.add(mf.read_text().strip())
                    except OSError:
                        pass
                else:
                    fcntl.flock(f, fcntl.LOCK_UN)
        return busy

    def _load(self) -> dict:
        try:
            return json.loads(self.db.read_text())
        except (OSError, ValueError):
            return {"sizes": {}, "owned": {}}

    def _save(self, d: dict) -> None:
        tmp = self.db.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=1))
        os.replace(tmp, self.db)

    def need(self, model: str) -> int:
        """Bytes to keep free for `model` at `self.context`. Sizes are learned per context ("model@context"). One
        learned at a larger context is enough; one learned at a smaller context is only a lower bound for the
        estimate. Keys without a context (written before 2026-12-23) are ignored: nothing says what they measured.

        The file size is the floor. Ollama 0.40.25 leaves the main model out of the size of a model that comes with a
        draft model: 2.1 GiB for gemma4:26b-a4b, which has 20.4 GiB on the GPU and a file of 17 (2026-12-25)."""
        sizes = {}
        for key, size in self._load()["sizes"].items():
            name, _, ctx = key.rpartition("@")
            if name == model and ctx.isdigit():
                sizes[int(ctx)] = int(size)
        enough = [ctx for ctx in sizes if ctx >= self.context]
        file_size = self.ollama.file_size(model)
        if enough:
            return max(sizes[min(enough)], file_size)
        return max([int(file_size * 1.25 + 4 * GIB), *sizes.values()])

    def load(self, model: str) -> int:
        """Load `model` and return the context length Ollama gave it (0 = not reported). Call after `ensure`.

        /api/ps alone is not enough: another program may have loaded the model with its own context, which the
        agent's first /v1 request would change."""
        self.ollama.load(model)
        return self.ollama.ps().get(model, (0, 0))[1]

    def plan_evictions(self, model: str, busy: set[str] = frozenset()) -> tuple[bool, list[str]]:
        """(fits, models to unload first). Pure decision, no side effects. `busy` models are never evicted."""
        loaded = self.ollama.loaded()
        if model in loaded:
            return True, []
        free = self.meminfo() - self.reserve
        need = self.need(model)
        if need <= free:
            return True, []
        owned = self._load()["owned"]
        evict = []
        for name, _last in sorted(owned.items(), key=lambda kv: kv[1]):   # oldest use first
            if name in loaded and name != model and name not in busy:
                evict.append(name)
                free += loaded[name]
                if need <= free:
                    return True, evict
        return False, evict

    def ensure(self, model: str, wait_s: float = 1800, poll_s: float = 15, slot: int | None = None) -> None:
        """Make room for `model` or wait until there is room. Raises TimeoutError after `wait_s`."""
        end = time.time() + wait_s
        while True:
            with self._db_lock():
                already = model in self.ollama.loaded()    # loaded by someone else (or by us earlier): not ours
                fits, evict = self.plan_evictions(model, self.busy_models(except_slot=slot))
                for m in evict:
                    self.ollama.unload(m)
                    d = self._load(); d["owned"].pop(m, None); self._save(d)
                if fits:
                    d = self._load()
                    if not already:
                        d["owned"][model] = time.time()  # orq will load it, so orq may unload it later
                    elif model in d["owned"]:
                        d["owned"][model] = time.time()
                    self._save(d)
                    return
            if time.time() > end:
                raise TimeoutError(f"not enough memory for {model} after {wait_s} s (other programs hold it)")
            time.sleep(poll_s)

    def learn(self, model: str) -> None:
        """Call after a round: record how much memory the model really used."""
        size, ctx = self.ollama.ps().get(model, (0, 0))
        if size:
            with self._db_lock():
                self._learn(model, size, ctx)

    def _learn(self, model: str, size: int, ctx: int) -> None:
        if size:
            d = self._load()
            if ctx:
                d["sizes"][f"{model}@{ctx}"] = size
            if model in d["owned"]:          # refresh last use only; never take ownership here
                d["owned"][model] = time.time()
            self._save(d)

    def release_idle(self, keep: set[str] = frozenset()) -> list[str]:
        """Unload the models orq loaded that no task needs now (end of a run)."""
        with self._db_lock():
            return self._release_idle(set(keep) | self.busy_models())

    def _release_idle(self, keep: set[str]) -> list[str]:
        loaded, d, done = self.ollama.loaded(), self._load(), []
        for name in list(d["owned"]):
            if name in keep:
                continue
            if name in loaded:
                self.ollama.unload(name)
                done.append(name)
            d["owned"].pop(name)               # ownership ends with the release
        self._save(d)
        return done

    @contextmanager
    def slot(self, model: str | None = None, wait_s: float = 3600):
        """One of `max_parallel` local agent slots, shared by all orq processes on this machine. While held, the
        slot's model is written to `slot<i>.model`, so no other slot evicts it."""
        end = time.time() + wait_s
        while True:
            for i in range(self.max_parallel):
                f = open(self.dir / f"slot{i}.lock", "w")
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    f.close()
                    continue
                mf = self.dir / f"slot{i}.model"
                try:
                    if model:
                        mf.write_text(model)
                    yield i
                finally:
                    mf.unlink(missing_ok=True)
                    fcntl.flock(f, fcntl.LOCK_UN)
                    f.close()
                return
            if time.time() > end:
                raise TimeoutError("no free local agent slot")
            time.sleep(5)
