"""Run supervision: one child process per run, progress observed from outside.

Progress is derived without hooks in the pipeline, by polling what the run already
persists: the ``stages`` table (a row appears when a stage completes; a stage whose
``(stage, input_hash)`` was in ``stage_cache`` before the run started is reported
as ``cached``), the ``jobs`` table (render job status) and the frame directories
(PNG files written since the run started, per job).

Cancellation terminates the child's whole process group (SIGTERM, then SIGKILL
after a grace period), then cleans up the run's unfinished jobs so that neither a
re-run nor another run's inline worker picks them up:
  * free backends: unfinished job rows are deleted (a re-run re-enqueues them);
  * paid backends: unfinished job rows are marked ``failed`` and never re-queued,
    because a remote job may still be running and must not be paid twice.
What cancel does NOT do yet: it does not cancel an in-flight remote RunPod job
(the remote job id is not persisted by the pipeline before T1), and it leaves any
``reserved`` cost record in place (conservative: it keeps counting against the cap).
"""
from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..core.store import Store

log = logging.getLogger(__name__)
EYE_TAGS = {0: "mono", -1: "left", 1: "right"}
STORE_STATE = {"done": "passed", "done_with_errors": "failed", "cancelled": "cancelled"}
Emit = Callable[[str, dict[str, Any]], None]


@dataclass
class RunHandle:
    run_id: str
    workdir: Path
    proc: subprocess.Popen
    spawned: float
    result_path: Path
    paid: bool
    cache_keys: set[tuple[str, str]]
    state: str = "running"
    finished: dict[str, Any] | None = None  # run.finished event data
    cancel_requested: bool = False
    seen_stages: dict[str, float] = field(default_factory=dict)
    seen_jobs: dict[str, tuple] = field(default_factory=dict)
    done: threading.Event = field(default_factory=threading.Event)
    monitor: threading.Thread | None = None

    @property
    def active(self) -> bool:
        return not self.done.is_set()


def _store(workdir: Path) -> Store | None:
    db = workdir / "studio.db"
    return Store(db) if db.exists() else None


def _count_pngs(out_dir: Path, eyes: list[int], since: float) -> int:
    n = 0
    for eye in eyes:
        d = out_dir / EYE_TAGS.get(eye, "mono")
        try:
            with os.scandir(d) as it:
                for e in it:
                    if e.name.endswith(".png") and e.stat().st_mtime >= since:
                        n += 1
        except FileNotFoundError:
            pass
    return n


def stage_rows(store: Store, run_id: str) -> list[dict[str, Any]]:
    rows = store.q("SELECT stage, status, input_hash, started, finished, error FROM stages WHERE run_id=? "
                   "ORDER BY finished", (run_id,))
    return [dict(stage=r[0], status=r[1], input_hash=r[2], started=r[3], finished=r[4], error=r[5] or None)
            for r in rows]


def job_rows(store: Store, run_id: str, since: float) -> list[dict[str, Any]]:
    rows = store.q("SELECT id, kind, status, payload, attempts, error FROM jobs WHERE run_id=? ORDER BY created, id",
                   (run_id,))
    out = []
    for jid, kind, status, payload, attempts, error in rows:
        p = json.loads(payload or "{}")
        eyes = list(p.get("eyes") or [0])
        total = len(p.get("frames") or []) * len(eyes)
        if status == "done":
            done = total
        elif status == "running":
            done = min(total, _count_pngs(Path(p.get("out_dir", "")), eyes, since))
        else:
            done = 0
        out.append(dict(job_id=jid, kind=kind, backend=p.get("backend", ""), status=status,
                        attempts=int(attempts or 0), frames_done=done, frames_total=total, error=error or None))
    return out


class RunManager:
    def __init__(self, emit: Emit, poll_s: float = 0.3, kill_grace_s: float = 5.0):
        self.emit = emit
        self.poll_s = poll_s
        self.kill_grace_s = kill_grace_s
        self.runs: dict[str, RunHandle] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ queries
    def get(self, run_id: str) -> RunHandle | None:
        with self._lock:
            return self.runs.get(run_id)

    def active_in(self, workdir: Path) -> RunHandle | None:
        with self._lock:
            return next((h for h in self.runs.values() if h.active and h.workdir == workdir), None)

    # ------------------------------------------------------------------ start
    def start(self, *, run_id: str, workdir: Path, config: dict[str, Any], brief: str, paid: bool) -> RunHandle:
        serve_dir = workdir / "serve"
        serve_dir.mkdir(parents=True, exist_ok=True)
        result_path = serve_dir / f"{run_id}.result.json"
        result_path.unlink(missing_ok=True)
        spec_path = serve_dir / f"{run_id}.spec.json"
        spec_path.write_text(json.dumps({"config": config, "brief": brief, "result": str(result_path),
                                         "run_id": run_id}, indent=2))
        store = Store(workdir / "studio.db")
        cache_keys = {(r[0], r[1]) for r in store.q("SELECT stage, input_hash FROM stage_cache")}
        spawned = time.time()
        proc = subprocess.Popen([sys.executable, "-m", "immersive_studio.serve.child", str(spec_path)],
                                stdin=subprocess.DEVNULL, stdout=2, stderr=2, start_new_session=True)
        h = RunHandle(run_id=run_id, workdir=workdir, proc=proc, spawned=spawned, result_path=result_path,
                      paid=paid, cache_keys=cache_keys)
        with self._lock:
            self.runs[run_id] = h
        h.monitor = threading.Thread(target=self._monitor, args=(h,), name=f"run-{run_id}", daemon=True)
        h.monitor.start()
        return h

    # ------------------------------------------------------------------ cancel
    def cancel(self, h: RunHandle) -> bool:
        if not h.active:
            return False
        h.cancel_requested = True
        h.state = "cancelling"
        self._signal(h, signal.SIGTERM)

        def escalate():
            try:
                h.proc.wait(self.kill_grace_s)
            except subprocess.TimeoutExpired:
                self._signal(h, signal.SIGKILL)
        threading.Thread(target=escalate, daemon=True).start()
        return True

    @staticmethod
    def _signal(h: RunHandle, sig: int) -> None:
        try:
            os.killpg(h.proc.pid, sig)  # the child leads its own session/process group
        except (ProcessLookupError, PermissionError):
            pass

    def shutdown(self, timeout_s: float = 15.0) -> None:
        with self._lock:
            handles = [h for h in self.runs.values() if h.active]
        for h in handles:
            self.cancel(h)
        for h in handles:
            h.done.wait(timeout_s)

    # ------------------------------------------------------------------ monitor
    def _monitor(self, h: RunHandle) -> None:
        store = Store(h.workdir / "studio.db")
        try:
            while h.proc.poll() is None:
                self._poll(h, store)
                time.sleep(self.poll_s)
            self._poll(h, store)
            data = self._finish(h, store)
        except Exception as exc:  # never leave a run without a terminal event
            log.exception("monitor of %s failed", h.run_id)
            data = {"run_id": h.run_id, "outcome": "error", "result": None, "issues": [],
                    "message": f"monitor failed: {type(exc).__name__}: {exc}", "exit_code": h.proc.poll()}
        h.finished = data
        h.state = data["outcome"]
        h.done.set()
        self.emit("run.finished", data)

    def _poll(self, h: RunHandle, store: Store) -> None:
        for row in stage_rows(store, h.run_id):
            fin = row["finished"] or 0.0
            if fin < h.spawned or h.seen_stages.get(row["stage"]) == fin:
                continue  # rows from an earlier attempt of the same (deterministic) run id
            h.seen_stages[row["stage"]] = fin
            if row["status"] == "done":
                status = "cached" if (row["stage"], row["input_hash"]) in h.cache_keys else "computed"
            else:
                status = "failed"
            self.emit("run.stage", {"run_id": h.run_id, "stage": row["stage"], "status": status,
                                    "started": row["started"], "finished": row["finished"], "error": row["error"]})
        for job in job_rows(store, h.run_id, h.spawned):
            key = (job["status"], job["frames_done"], job["attempts"])
            if h.seen_jobs.get(job["job_id"]) != key:
                h.seen_jobs[job["job_id"]] = key
                self.emit("run.job", {"run_id": h.run_id, **job})

    def _finish(self, h: RunHandle, store: Store) -> dict[str, Any]:
        rc = h.proc.returncode
        # a run that completed on its own just before the cancel arrived keeps its real outcome
        if h.cancel_requested and (rc is None or rc < 0 or not h.result_path.exists()):
            self._signal(h, signal.SIGKILL)  # stragglers in the group (ffmpeg, Blender) if any
            self._cleanup_jobs(h, store)
            store.set_run_status(h.run_id, "cancelled")
            return {"run_id": h.run_id, "outcome": "cancelled", "result": None, "issues": [],
                    "message": "cancelled by the client", "exit_code": rc}
        try:
            res = json.loads(h.result_path.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return {"run_id": h.run_id, "outcome": "error", "result": None, "issues": [],
                    "message": f"run process exited with code {rc} without a result", "exit_code": rc}
        msg = res.get("message")
        if res.get("run_id") and res["run_id"] != h.run_id:
            msg = (msg + "; " if msg else "") + f"run id mismatch: pipeline used {res['run_id']}"
            log.error("run id mismatch: expected %s, pipeline used %s", h.run_id, res["run_id"])
        return {"run_id": h.run_id, "outcome": res.get("outcome", "error"), "result": res.get("result"),
                "message": msg, "issues": res.get("issues") or [], "exit_code": rc}

    @staticmethod
    def _cleanup_jobs(h: RunHandle, store: Store) -> None:
        from ..render.base import backends
        paid = {bid for bid, b in backends().items() if getattr(b, "paid", False)}
        with store.tx() as db:
            rows = db.execute("SELECT id, payload FROM jobs WHERE run_id=? AND status IN ('queued','running')",
                              (h.run_id,)).fetchall()
            for jid, payload in rows:
                if json.loads(payload or "{}").get("backend") in paid:
                    db.execute("UPDATE jobs SET status='failed', error=?, updated=? WHERE id=?",
                               ("cancelled via ias serve; remote job (if any) not cancelled", time.time(), jid))
                else:
                    db.execute("DELETE FROM jobs WHERE id=?", (jid,))


def describe(run_id: str, workdir: Path, h: RunHandle | None) -> dict[str, Any]:
    """``run.status`` payload: live state for runs of this server, store state otherwise."""
    store = _store(workdir)
    store_status = None
    stages: list[dict] = []
    jobs: list[dict] = []
    if store is not None:
        rows = store.q("SELECT status FROM runs WHERE id=?", (run_id,))
        store_status = rows[0][0] if rows else None
        since = h.spawned if h else 0.0
        stages = [{k: r[k] for k in ("stage", "status", "started", "finished", "error")}
                  for r in stage_rows(store, run_id)]
        jobs = job_rows(store, run_id, since)
    if h is not None:
        state = h.state
        result = (h.finished or {}).get("result")
    else:
        state = STORE_STATE.get(store_status or "", "unknown")
        result = _result_from_manifest(workdir / "runs" / run_id, store_status)
    return {"run_id": run_id, "state": state, "active": bool(h and h.active), "store_status": store_status,
            "stages": stages, "jobs": jobs, "result": result}


def _result_from_manifest(run_dir: Path, store_status: str | None) -> dict[str, Any] | None:
    try:
        man = json.loads((run_dir / "manifest.json").read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    return {"run_id": man.get("run_id", run_dir.name), "passed": store_status == "done",
            "exports": {k: v.get("path", "") for k, v in (man.get("exports") or {}).items()},
            "costs": man.get("costs") or {}, "report": str(run_dir / "quality_report.md")}
