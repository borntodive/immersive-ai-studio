"""Persistent pipeline store (SQLite).

Holds runs, stage checkpoints (content-addressed by input hash, so re-running a
pipeline resumes instead of recomputing), the render job queue consumed by
separate workers, artifacts and cost records. SQLite keeps P0 local-capable and
free; the interface is small enough to move to Postgres for the cloud profile.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, production_id TEXT, config TEXT, status TEXT,
  created REAL, updated REAL
);
CREATE TABLE IF NOT EXISTS stages (
  run_id TEXT, stage TEXT, input_hash TEXT, status TEXT, output TEXT,
  started REAL, finished REAL, error TEXT,
  PRIMARY KEY (run_id, stage)
);
CREATE TABLE IF NOT EXISTS stage_cache (
  stage TEXT, input_hash TEXT, output TEXT, PRIMARY KEY (stage, input_hash)
);
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, run_id TEXT, kind TEXT, payload TEXT, status TEXT,
  attempts INTEGER DEFAULT 0, worker TEXT, result TEXT, error TEXT,
  created REAL, updated REAL
);
CREATE TABLE IF NOT EXISTS artifacts (
  id TEXT PRIMARY KEY, run_id TEXT, kind TEXT, uri TEXT, sha256 TEXT, meta TEXT
);
CREATE TABLE IF NOT EXISTS costs (
  id TEXT PRIMARY KEY, run_id TEXT, production_id TEXT, provider TEXT, capability TEXT,
  estimated REAL, actual REAL, status TEXT, month TEXT, created REAL
);
"""


def stable_hash(obj: Any) -> str:
    data = json.dumps(obj, sort_keys=True, default=str).encode()
    return hashlib.sha256(data).hexdigest()


def file_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            cur = self._db.execute(sql, args)
            return cur.fetchall()

    # runs --------------------------------------------------------------------
    def create_run(self, run_id: str, production_id: str, config: dict) -> None:
        now = time.time()
        with self.tx() as db:
            db.execute(
                "INSERT OR IGNORE INTO runs VALUES (?,?,?,?,?,?)",
                (run_id, production_id, json.dumps(config, default=str), "running", now, now),
            )

    def set_run_status(self, run_id: str, status: str) -> None:
        with self.tx() as db:
            db.execute("UPDATE runs SET status=?, updated=? WHERE id=?", (status, time.time(), run_id))

    # stages --------------------------------------------------------------------
    def cached_stage(self, stage: str, input_hash: str) -> Any | None:
        rows = self.q("SELECT output FROM stage_cache WHERE stage=? AND input_hash=?", (stage, input_hash))
        return json.loads(rows[0][0]) if rows else None

    def record_stage(self, run_id: str, stage: str, input_hash: str, status: str,
                     output: Any = None, error: str = "", started: float = 0.0) -> None:
        out = json.dumps(output, default=str) if output is not None else None
        with self.tx() as db:
            db.execute(
                "INSERT OR REPLACE INTO stages VALUES (?,?,?,?,?,?,?,?)",
                (run_id, stage, input_hash, status, out, started or time.time(), time.time(), error),
            )
            if status == "done" and out is not None:
                db.execute("INSERT OR REPLACE INTO stage_cache VALUES (?,?,?)", (stage, input_hash, out))

    def stages(self, run_id: str) -> list[dict]:
        rows = self.q("SELECT stage, status, input_hash, error FROM stages WHERE run_id=? ORDER BY started", (run_id,))
        return [dict(stage=r[0], status=r[1], input_hash=r[2], error=r[3]) for r in rows]

    # jobs (worker queue) -----------------------------------------------------
    def enqueue(self, job_id: str, run_id: str, kind: str, payload: dict) -> None:
        now = time.time()
        with self.tx() as db:
            db.execute(
                "INSERT OR IGNORE INTO jobs (id, run_id, kind, payload, status, created, updated) "
                "VALUES (?,?,?,?,?,?,?)",
                (job_id, run_id, kind, json.dumps(payload, default=str), "queued", now, now),
            )

    def claim_job(self, worker: str, kinds: list[str] | None = None) -> dict | None:
        with self.tx() as db:
            sql = "SELECT id, run_id, kind, payload, attempts FROM jobs WHERE status='queued'"
            args: tuple = ()
            if kinds:
                sql += f" AND kind IN ({','.join('?' * len(kinds))})"
                args = tuple(kinds)
            row = db.execute(sql + " ORDER BY created LIMIT 1", args).fetchone()
            if not row:
                return None
            db.execute(
                "UPDATE jobs SET status='running', worker=?, attempts=attempts+1, updated=? WHERE id=?",
                (worker, time.time(), row[0]),
            )
        return dict(id=row[0], run_id=row[1], kind=row[2], payload=json.loads(row[3]), attempts=row[4] + 1)

    def finish_job(self, job_id: str, result: dict | None = None, error: str = "", max_attempts: int = 3) -> None:
        with self.tx() as db:
            if error:
                attempts = db.execute("SELECT attempts FROM jobs WHERE id=?", (job_id,)).fetchone()[0]
                status = "queued" if attempts < max_attempts else "failed"
            else:
                status = "done"
            db.execute(
                "UPDATE jobs SET status=?, result=?, error=?, updated=? WHERE id=?",
                (status, json.dumps(result or {}, default=str), error, time.time(), job_id),
            )

    def jobs(self, run_id: str) -> list[dict]:
        rows = self.q("SELECT id, kind, status, result, error FROM jobs WHERE run_id=? ORDER BY created, id", (run_id,))
        return [dict(id=r[0], kind=r[1], status=r[2], result=json.loads(r[3] or "{}"), error=r[4]) for r in rows]

    def jobs_by_ids(self, ids: list[str]) -> list[dict]:
        if not ids:
            return []
        rows = self.q(f"SELECT id, kind, status, result, error FROM jobs WHERE id IN ({','.join('?' * len(ids))})",
                      tuple(ids))
        return [dict(id=r[0], kind=r[1], status=r[2], result=json.loads(r[3] or "{}"), error=r[4]) for r in rows]

    # artifacts ---------------------------------------------------------------
    def add_artifact(self, art_id: str, run_id: str, kind: str, uri: str, sha256: str, meta: dict | None = None) -> None:
        with self.tx() as db:
            db.execute(
                "INSERT OR REPLACE INTO artifacts VALUES (?,?,?,?,?,?)",
                (art_id, run_id, kind, uri, sha256, json.dumps(meta or {}, default=str)),
            )

    def artifacts(self, run_id: str) -> list[dict]:
        rows = self.q("SELECT id, kind, uri, sha256, meta FROM artifacts WHERE run_id=? ORDER BY id", (run_id,))
        return [dict(id=r[0], kind=r[1], uri=r[2], sha256=r[3], meta=json.loads(r[4])) for r in rows]
