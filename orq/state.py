"""SQLite state: runs, tasks, and one event per step (model, tokens, time, outcome). WAL mode, one file.

One connection shared by the tasks of a run, which may run in threads: every method holds a lock."""
from __future__ import annotations

import functools
import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, plan TEXT NOT NULL, repo TEXT NOT NULL, status TEXT NOT NULL,
  pid INTEGER, pgid INTEGER, servers TEXT DEFAULT '[]', started REAL, ended REAL, report TEXT,
  error TEXT
);
CREATE TABLE IF NOT EXISTS tasks (
  run_id TEXT NOT NULL, task_id TEXT NOT NULL, status TEXT NOT NULL, author TEXT, branch TEXT,
  detail TEXT DEFAULT '{}', PRIMARY KEY (run_id, task_id)
);
CREATE TABLE IF NOT EXISTS events (
  ts REAL NOT NULL, run_id TEXT, task_id TEXT, kind TEXT NOT NULL, agent TEXT, model TEXT,
  tokens_in INTEGER DEFAULT 0, tokens_out INTEGER DEFAULT 0, seconds REAL DEFAULT 0,
  outcome TEXT, detail TEXT DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS events_by_day ON events (agent, ts);
"""


def _locked(fn):
    @functools.wraps(fn)
    def inner(self, *a, **kw):
        with self._lock:
            return fn(self, *a, **kw)
    return inner


class State:
    def __init__(self, path: Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self._add_columns()

    @_locked
    def _add_columns(self) -> None:
        """A database made before a column existed keeps its old shape: CREATE TABLE IF NOT EXISTS adds
        nothing to a table that is already there. Each missing column is added once, so an older
        ~/.orq/orq.db keeps every run it has instead of being thrown away."""
        have = {r["name"] for r in self.db.execute("PRAGMA table_info(runs)")}
        for name, decl in (("error", "TEXT"),):
            if name not in have:
                self.db.execute(f"ALTER TABLE runs ADD COLUMN {name} {decl}")

    # runs
    @_locked
    def add_run(self, run_id: str, plan: str, repo: str) -> None:
        self.db.execute("INSERT INTO runs (id, plan, repo, status, started) VALUES (?,?,?,?,?)",
                        (run_id, plan, repo, "starting", time.time()))

    @_locked
    def update_run(self, run_id: str, **fields) -> None:
        if "servers" in fields:
            fields["servers"] = json.dumps(fields["servers"])
        cols = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE runs SET {cols} WHERE id=?", (*fields.values(), run_id))

    @_locked
    def run(self, run_id: str) -> dict | None:
        r = self.db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        return dict(r) | {"servers": json.loads(r["servers"] or "[]")} if r else None

    @_locked
    def runs(self, limit: int = 20) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM runs ORDER BY started DESC LIMIT ?", (limit,))]

    # tasks
    @_locked
    def set_task(self, run_id: str, task_id: str, status: str, **detail) -> None:
        old = self.db.execute("SELECT detail, author, branch FROM tasks WHERE run_id=? AND task_id=?",
                              (run_id, task_id)).fetchone()
        d = json.loads(old["detail"]) if old else {}
        author = detail.pop("author", old["author"] if old else None)
        branch = detail.pop("branch", old["branch"] if old else None)
        d.update(detail)
        self.db.execute("INSERT OR REPLACE INTO tasks VALUES (?,?,?,?,?,?)",
                        (run_id, task_id, status, author, branch, json.dumps(d)))

    @_locked
    def tasks(self, run_id: str) -> list[dict]:
        return [dict(r) | {"detail": json.loads(r["detail"])}
                for r in self.db.execute("SELECT * FROM tasks WHERE run_id=? ORDER BY rowid", (run_id,))]

    # events and budgets
    @_locked
    def event(self, kind: str, run_id: str | None = None, task_id: str | None = None, agent: str | None = None,
              model: str | None = None, tokens_in: int = 0, tokens_out: int = 0, seconds: float = 0,
              outcome: str | None = None, **detail) -> None:
        self.db.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (time.time(), run_id, task_id, kind, agent, model, tokens_in, tokens_out, seconds,
                         outcome, json.dumps(detail)))

    @_locked
    def calls_today(self, agent: str) -> int:
        start = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
        return self.db.execute("SELECT COUNT(*) FROM events WHERE agent=? AND ts>=? AND kind IN "
                               "('advisor','cloud_round','review','acceptance_review')",
                               (agent, start)).fetchone()[0]

    @_locked
    def events(self, run_id: str) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM events WHERE run_id=? ORDER BY ts", (run_id,))]

    @_locked
    def cloud_calls(self, run_id: str, task_id: str) -> int:
        """Cloud calls actually made for a task (advisor, review, cloud rung); budget skips do not count."""
        return self.db.execute("SELECT COUNT(*) FROM events WHERE run_id=? AND task_id=? AND kind IN "
                               "('advisor','cloud_round','review','acceptance_review') AND "
                               "COALESCE(outcome,'') NOT LIKE 'skipped%'", (run_id, task_id)).fetchone()[0]

    @_locked
    def all_events(self, kinds: tuple[str, ...]) -> list[dict]:
        marks = ",".join("?" * len(kinds))
        return [dict(r) for r in self.db.execute(f"SELECT * FROM events WHERE kind IN ({marks}) ORDER BY ts, rowid",
                                                 kinds)]

    @_locked
    def all_tasks(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT run_id, task_id, status FROM tasks")]
