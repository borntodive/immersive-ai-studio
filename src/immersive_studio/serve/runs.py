"""Run supervision: one child process per run, progress observed from outside.

Progress is derived without hooks in the pipeline, by polling what the run already
persists: the ``stages`` table (a ``running`` row when a computed stage begins, replaced
by its outcome when it ends; a stage whose ``(stage, input_hash)`` was in ``stage_cache``
before the run started and that never showed as running is reported as ``cached``), the
``jobs`` table (render job status) and the frame directories (PNG files written since the
run started, per job, and the most recent complete one).

The child's stdout and stderr go through a pipe to ``<workdir>/serve/<run_id>.log``
(appended per attempt, secret environment values masked) and on to the server's stderr.

Cancellation terminates the child's whole process group (SIGTERM, then SIGKILL
after a grace period), then:
  * with ``RUNPOD_API_KEY`` set and a paid run: cancels the run's in-flight RunPod jobs
    and settles them by remote id (``serve.remote``), reported in ``run.finished.remote``;
  * cleans up the run's unfinished jobs so that neither a re-run nor another run's inline
    worker picks them up: free backends: rows deleted (a re-run re-enqueues them); paid
    backends: rows marked ``failed`` and never re-queued (a remote job must never be paid twice);
  * marks the stages it left ``running`` as ``interrupted``.
A cancel that arrives after the pipeline finished (the child already wrote a ``passed`` or
``failed`` result, e.g. while archiving) changes nothing: the run keeps its outcome and the store
its status, and nothing remote is touched.

Closing (``shutdown``) cancels every active run and waits long enough for the slowest remote
cancel: every remote cancel gets a common deadline (kill grace + log join + ``remote_budget_s``);
a job whose worst-case cancel no longer fits is left ``submitted`` for the next run to re-attach,
and the settlement of what was cancelled (local, bounded by the store's busy timeout) is waited for.
A stage row still ``running`` that no live process of this server owns (crash, kill) is
reported as ``interrupted`` when read; a run the store still calls ``running`` likewise.
"""
from __future__ import annotations

import json
import logging
import os
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ..core.store import Store
from .redaction import redact, secrets

log = logging.getLogger(__name__)
EYE_TAGS = {0: "mono", -1: "left", 1: "right"}
STORE_STATE = {"done": "passed", "done_with_errors": "failed", "cancelled": "cancelled"}
Emit = Callable[[str, dict[str, Any]], None]
# a PNG modified less than this long ago may still be being written (Blender writes in place)
FRAME_SETTLE_S = 2.0
TEE_JOIN_S = 3.0
# close: time for the remote cancels of the runs being shut down (3 jobs at their worst case), then
# for their settlement (the store waits up to 30 s for another writer)
REMOTE_CANCEL_BUDGET_S = 66.0
SETTLE_GRACE_S = 35.0
WORK_DONE = ("passed", "failed")  # the pipeline finished: a late cancel cannot change the outcome
DEFAULT_LIST_LIMIT: int | None = None  # no limit unless the client sends one (spend sums need every run)
_STAMP = re.compile(r"^(\d{8}-\d{6})(?:-\d+)?$")


@dataclass
class RunHandle:
    run_id: str
    workdir: Path
    proc: subprocess.Popen
    spawned: float
    result_path: Path
    paid: bool
    cache_keys: set[tuple[str, str]]
    log_path: Path | None = None
    state: str = "running"
    finished: dict[str, Any] | None = None  # run.finished event data
    cancel_requested: bool = False
    remote_deadline: float | None = None  # time.monotonic() limit of the remote cancel (server closing)
    seen_stages: dict[str, float] = field(default_factory=dict)
    started_seen: set[tuple[str, float]] = field(default_factory=set)
    seen_jobs: dict[str, tuple] = field(default_factory=dict)
    frame_cache: dict[str, str | None] = field(default_factory=dict)
    done: threading.Event = field(default_factory=threading.Event)
    monitor: threading.Thread | None = None
    tee: threading.Thread | None = None

    @property
    def active(self) -> bool:
        return not self.done.is_set()


def _store(workdir: Path) -> Store | None:
    db = workdir / "studio.db"
    return Store(db) if db.exists() else None


def log_path(workdir: Path, run_id: str) -> Path:
    return workdir / "serve" / f"{run_id}.log"


def _scan_pngs(out_dir: Path, eyes: list[int], since: float) -> tuple[int, list[tuple[float, str]]]:
    """(PNGs modified since ``since``, the two most recent PNGs as ``(mtime, path)``, newest first)."""
    n, top = 0, []
    for eye in eyes:
        d = out_dir / EYE_TAGS.get(eye, "mono")
        try:
            with os.scandir(d) as it:
                for e in it:
                    if not e.name.endswith(".png"):
                        continue
                    try:
                        st = e.stat()
                    except FileNotFoundError:
                        continue
                    if st.st_mtime >= since:
                        n += 1
                    if st.st_size > 0:
                        top.append((st.st_mtime, os.path.abspath(e.path)))
                        if len(top) > 2:
                            top.sort(reverse=True)
                            del top[2:]
        except (FileNotFoundError, NotADirectoryError):
            pass
    top.sort(reverse=True)
    return n, top


def _latest(top: list[tuple[float, str]], complete: bool, now: float) -> str | None:
    """Most recent complete frame: the newest PNG once the job is done or it is FRAME_SETTLE_S old,
    otherwise the one before it (the newest may still be being written)."""
    if not top:
        return None
    if complete or now - top[0][0] >= FRAME_SETTLE_S:
        return top[0][1]
    return top[1][1] if len(top) > 1 else None


def stage_rows(store: Store, run_id: str) -> list[dict[str, Any]]:
    rows = store.q("SELECT stage, status, input_hash, started, finished, error FROM stages WHERE run_id=? "
                   "ORDER BY finished IS NULL, finished", (run_id,))
    return [dict(stage=r[0], status=r[1], input_hash=r[2], started=r[3], finished=r[4], error=r[5] or None)
            for r in rows]


def job_rows(store: Store, run_id: str, since: float, cache: dict[str, str | None] | None = None
             ) -> list[dict[str, Any]]:
    rows = store.q("SELECT id, kind, status, payload, attempts, error FROM jobs WHERE run_id=? ORDER BY created, id",
                   (run_id,))
    out = []
    now = time.time()
    for jid, kind, status, payload, attempts, error in rows:
        p = json.loads(payload or "{}")
        eyes = list(p.get("eyes") or [0])
        total = len(p.get("frames") or []) * len(eyes)
        out_dir = Path(p.get("out_dir", ""))
        if status == "done" and cache is not None and jid in cache:
            done, latest = total, cache[jid]
        else:
            n, top = _scan_pngs(out_dir, eyes, since) if p.get("out_dir") else (0, [])
            done = total if status == "done" else (min(total, n) if status == "running" else 0)
            latest = _latest(top, status == "done", now)
            if status == "done" and cache is not None:
                cache[jid] = latest
        out.append(dict(job_id=jid, kind=kind, backend=p.get("backend", ""), status=status,
                        attempts=int(attempts or 0), frames_done=done, frames_total=total, error=error or None,
                        latest_frame=latest))
    return out


def _tee(pipe, path: Path, mask: list[str]) -> None:
    """Child output -> per-run log file (secrets masked) and the server's stderr, line by line."""
    try:
        with open(path, "ab") as fh:
            for line in iter(pipe.readline, b""):
                data = redact(line.decode("utf-8", "replace"), mask).encode("utf-8")
                fh.write(data)
                fh.flush()
                try:
                    os.write(2, data)
                except OSError:
                    pass
    except Exception:  # the log is a convenience: never let it break the run
        log.exception("run log writer failed for %s", path)
    finally:
        try:
            pipe.close()
        except OSError:
            pass


class RunManager:
    def __init__(self, emit: Emit, poll_s: float = 0.3, kill_grace_s: float = 5.0,
                 remote_http=None, remote_prices: dict[str, float] | None = None,
                 remote_budget_s: float = REMOTE_CANCEL_BUDGET_S, settle_grace_s: float = SETTLE_GRACE_S,
                 remote_job_worst_s: float | None = None):
        self._sink = emit
        self.poll_s = poll_s
        self.kill_grace_s = kill_grace_s
        self.remote_budget_s = remote_budget_s
        self.settle_grace_s = settle_grace_s
        self.remote_job_worst_s = remote_job_worst_s  # None: serve.remote.JOB_WORST_S
        self.remote_http = remote_http  # injectable RunPod transport (tests); default: short-timeout urllib
        self.remote_prices = remote_prices
        self.runs: dict[str, RunHandle] = {}
        self._lock = threading.Lock()

    def emit(self, name: str, data: dict[str, Any]) -> None:
        """Events are best effort: a sink that fails (the app went away, a broken pipe) never stops the
        supervision of a run, its remote cancel or its settlement."""
        try:
            self._sink(name, data)
        except Exception as exc:
            try:
                log.warning("event %s not delivered: %s: %s", name, type(exc).__name__, exc)
            except Exception:
                pass

    # ------------------------------------------------------------------ queries
    def get(self, run_id: str) -> RunHandle | None:
        with self._lock:
            return self.runs.get(run_id)

    def active_in(self, workdir: Path) -> RunHandle | None:
        with self._lock:
            return next((h for h in self.runs.values() if h.active and h.workdir == workdir), None)

    def handles(self) -> dict[str, RunHandle]:
        with self._lock:
            return dict(self.runs)

    # ------------------------------------------------------------------ start
    def start(self, *, run_id: str, workdir: Path, config: dict[str, Any], brief: str, paid: bool,
              archive_dir: Path | None = None) -> RunHandle:
        serve_dir = workdir / "serve"
        serve_dir.mkdir(parents=True, exist_ok=True)
        result_path = serve_dir / f"{run_id}.result.json"
        result_path.unlink(missing_ok=True)
        spec_path = serve_dir / f"{run_id}.spec.json"
        spec: dict[str, Any] = {"config": config, "brief": brief, "result": str(result_path), "run_id": run_id}
        if archive_dir is not None:  # outside the config: never part of StudioConfig or the run id
            spec["archive"] = {"dest": str(archive_dir)}
        spec_path.write_text(json.dumps(spec, indent=2))
        lp = log_path(workdir, run_id)
        with open(lp, "ab") as fh:
            stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            fh.write(f"=== ias serve: run {run_id}, attempt started {stamp} ===\n".encode())
        store = Store(workdir / "studio.db")
        cache_keys = {(r[0], r[1]) for r in store.q("SELECT stage, input_hash FROM stage_cache")}
        spawned = time.time()
        proc = subprocess.Popen([sys.executable, "-m", "immersive_studio.serve.child", str(spec_path)],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                start_new_session=True,
                                env={**os.environ, "PYTHONUNBUFFERED": "1"})  # live log lines
        h = RunHandle(run_id=run_id, workdir=workdir, proc=proc, spawned=spawned, result_path=result_path,
                      paid=paid, cache_keys=cache_keys, log_path=lp)
        h.tee = threading.Thread(target=_tee, args=(proc.stdout, lp, secrets()), name=f"log-{run_id}", daemon=True)
        h.tee.start()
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

    def shutdown(self) -> None:
        """Cancel every active run and wait for their terminal event, remote cancels included.

        The wait covers the remote cancel deadline plus the settlement grace. If it still expires
        (e.g. a store locked by another process) the process may exit: jobs not cancelled yet are still
        ``submitted`` and the settlement order of ``serve.remote`` never leaves one half settled.
        """
        with self._lock:
            handles = [h for h in self.runs.values() if h.active]
        deadline = time.monotonic() + self.kill_grace_s + TEE_JOIN_S + self.remote_budget_s
        for h in handles:
            h.remote_deadline = deadline
            self.cancel(h)
        until = deadline + self.settle_grace_s
        for h in handles:
            h.done.wait(max(0.0, until - time.monotonic()))

    # ------------------------------------------------------------------ monitor
    def _monitor(self, h: RunHandle) -> None:
        """Watch the run until its process exits, then emit exactly one ``run.finished``.

        Everything that can fail (opening the store, a poll hitting a locked database) is inside the
        guard: a failing progress poll is skipped (retried next tick), anything else still ends in a
        terminal ``error`` event, after making sure the run's process group is gone.
        """
        store: Store | None = None
        try:
            while h.proc.poll() is None:
                try:
                    store = store or Store(h.workdir / "studio.db")
                    self._poll(h, store)
                except sqlite3.Error as exc:  # progress only: never lose the run for a busy store
                    log.warning("progress poll of %s skipped: %s", h.run_id, exc)
                time.sleep(self.poll_s)
            if h.tee is not None:
                h.tee.join(TEE_JOIN_S)  # a straggler grandchild may hold the pipe: do not wait for it
            store = store or Store(h.workdir / "studio.db")
            try:
                self._poll(h, store)
            except sqlite3.Error as exc:
                log.warning("last progress poll of %s skipped: %s", h.run_id, exc)
            data = self._finish(h, store)
        except Exception as exc:  # never leave a run without a terminal event
            log.exception("monitor of %s failed", h.run_id)
            if h.proc.poll() is None:  # no orphan run behind an "error": stop its whole group
                self._signal(h, signal.SIGKILL)
                try:
                    h.proc.wait(10)
                except subprocess.TimeoutExpired:
                    pass
            data = _finished(h.run_id, "error", message=f"monitor failed: {type(exc).__name__}: {exc}",
                             exit_code=h.proc.poll())
        h.finished = data
        h.state = data["outcome"]
        h.done.set()
        self.emit("run.finished", data)

    def _stage_event(self, h: RunHandle, row: dict, status: str) -> None:
        self.emit("run.stage", {"run_id": h.run_id, "stage": row["stage"], "status": status,
                                "started": row["started"],
                                "finished": None if status == "started" else row["finished"],
                                "error": None if status == "started" else row["error"]})

    def _poll(self, h: RunHandle, store: Store) -> None:
        for row in stage_rows(store, h.run_id):
            start_key = (row["stage"], row["started"])
            if row["status"] == "running":
                if (row["started"] or 0.0) >= h.spawned and start_key not in h.started_seen:
                    h.started_seen.add(start_key)
                    self._stage_event(h, row, "started")
                continue
            fin = row["finished"] or 0.0
            if fin < h.spawned or h.seen_stages.get(row["stage"]) == fin:
                continue  # rows from an earlier attempt of the same (deterministic) run id
            h.seen_stages[row["stage"]] = fin
            if row["status"] == "done":
                computed = start_key in h.started_seen or (row["stage"], row["input_hash"]) not in h.cache_keys
                status = "computed" if computed else "cached"
            else:
                status = "failed"
            if status != "cached" and start_key not in h.started_seen:
                # began and ended between two polls: the start is still announced, before the outcome
                h.started_seen.add(start_key)
                self._stage_event(h, row, "started")
            self._stage_event(h, row, status)
        for job in job_rows(store, h.run_id, h.spawned, h.frame_cache):
            key = (job["status"], job["frames_done"], job["attempts"], job["latest_frame"])
            if h.seen_jobs.get(job["job_id"]) != key:
                h.seen_jobs[job["job_id"]] = key
                self.emit("run.job", {"run_id": h.run_id, **job})

    def _finish(self, h: RunHandle, store: Store) -> dict[str, Any]:
        rc = h.proc.returncode
        try:
            res = json.loads(h.result_path.read_text())
            res = res if isinstance(res, dict) else None
        except (OSError, ValueError):
            res = None
        # a run that completed on its own just before the cancel arrived keeps its real outcome; so does
        # one whose pipeline had finished (result written before archiving) when the cancel stopped it
        work_done = res is not None and res.get("outcome") in WORK_DONE
        if h.cancel_requested and not work_done and (rc is None or rc < 0 or res is None):
            self._signal(h, signal.SIGKILL)  # stragglers in the group (ffmpeg, Blender) if any
            remote = self._cancel_remote(h, store)
            self._cleanup_jobs(h, store, remote)
            with store.tx() as db:  # nothing of this run is running any more
                db.execute("UPDATE stages SET status='interrupted', finished=?, error=? "
                           "WHERE run_id=? AND status='running'", (time.time(), "cancelled", h.run_id))
            store.set_run_status(h.run_id, "cancelled")
            return _finished(h.run_id, "cancelled", message="cancelled by the client", exit_code=rc, remote=remote)
        if res is None:
            return _finished(h.run_id, "error", message=f"run process exited with code {rc} without a result",
                             exit_code=rc)
        msg = res.get("message")
        if res.get("run_id") and res["run_id"] != h.run_id:
            msg = (msg + "; " if msg else "") + f"run id mismatch: pipeline used {res['run_id']}"
            log.error("run id mismatch: expected %s, pipeline used %s", h.run_id, res["run_id"])
        return _finished(h.run_id, res.get("outcome", "error"), result=res.get("result"), message=msg,
                         issues=res.get("issues") or [], exit_code=rc)

    def _cancel_remote(self, h: RunHandle, store: Store) -> dict[str, Any] | None:
        """Paid runs only, and only with RUNPOD_API_KEY: otherwise nothing remote is touched (as in 1.1.0)."""
        key = os.environ.get("RUNPOD_API_KEY")
        if not (h.paid and key):
            return None
        from ..render.base import backends
        from .remote import cancel_remote_jobs
        try:
            paid = {bid for bid, b in backends().items() if getattr(b, "paid", False)}
            kw = {} if self.remote_job_worst_s is None else {"job_worst_s": self.remote_job_worst_s}
            return cancel_remote_jobs(store, h.workdir, h.run_id, api_key=key, http=self.remote_http,
                                      paid_backends=paid, prices=self.remote_prices,
                                      deadline=getattr(h, "remote_deadline", None), **kw)
        except Exception as exc:  # best effort: a cancel never fails because of the remote side
            log.exception("remote cancel of %s failed", h.run_id)
            return {"cancelled": [], "not_cancelled": [{"kind": "remote", "remote_id": None,
                                                        "error": f"{type(exc).__name__}: {exc}"}],
                    "settled_eur": 0.0}

    @staticmethod
    def _cleanup_jobs(h: RunHandle, store: Store, remote: dict[str, Any] | None = None) -> None:
        from ..render.base import backends
        paid = {bid for bid, b in backends().items() if getattr(b, "paid", False)}
        if remote is not None and remote["cancelled"] and not remote["not_cancelled"]:
            note = "cancelled via ias serve; remote job cancelled and settled"
        else:
            note = "cancelled via ias serve; remote job (if any) not cancelled"
        with store.tx() as db:
            rows = db.execute("SELECT id, payload FROM jobs WHERE run_id=? AND status IN ('queued','running')",
                              (h.run_id,)).fetchall()
            for jid, payload in rows:
                if json.loads(payload or "{}").get("backend") in paid:
                    db.execute("UPDATE jobs SET status='failed', error=?, updated=? WHERE id=?",
                               (note, time.time(), jid))
                else:
                    db.execute("DELETE FROM jobs WHERE id=?", (jid,))


def _finished(run_id: str, outcome: str, *, result: dict | None = None, message: str | None = None,
              issues: list | None = None, exit_code: int | None = None, remote: dict | None = None) -> dict[str, Any]:
    return {"run_id": run_id, "outcome": outcome, "result": result, "message": message, "issues": issues or [],
            "exit_code": exit_code, "remote": remote}


# ---------------------------------------------------------------------- state from outside
def _owned(h: RunHandle | None, started: float | None) -> bool:
    """A ``running`` stage row is live only if a live run of this server started it."""
    return bool(h is not None and h.active and (started or 0.0) >= h.spawned)


def _result_outcome(workdir: Path, run_id: str, newer_than: float) -> tuple[str | None, float | None]:
    """Outcome recorded by the last ``ias serve`` attempt, if it is the latest activity of the run."""
    p = workdir / "serve" / f"{run_id}.result.json"
    try:
        mtime = p.stat().st_mtime
        if mtime + 1e-3 < newer_than:
            return None, None
        return json.loads(p.read_text()).get("outcome"), mtime
    except (OSError, ValueError, AttributeError):
        return None, None


def run_state(workdir: Path, run_id: str, h: RunHandle | None, store_status: str | None,
              last_activity: float = 0.0) -> tuple[str, float | None]:
    """State in the ``run.status`` vocabulary and, for an ended attempt known only from its result
    file, when it ended. A run the store still calls ``running`` that no live process of this server
    owns ended without recording it: its serve result says how, otherwise it is ``interrupted``."""
    if h is not None:
        return h.state, None
    if store_status in STORE_STATE:
        return STORE_STATE[store_status], None
    if store_status == "running":
        outcome, at = _result_outcome(workdir, run_id, last_activity)
        if outcome in ("passed", "failed", "blocked", "error", "cancelled"):
            return outcome, at
        return "interrupted", None
    return "unknown", None


def describe(run_id: str, workdir: Path, h: RunHandle | None) -> dict[str, Any]:
    """``run.status`` payload: live state for runs of this server, store state otherwise."""
    store = _store(workdir)
    store_status = None
    stages: list[dict] = []
    jobs: list[dict] = []
    last = 0.0
    if store is not None:
        rows = store.q("SELECT status FROM runs WHERE id=?", (run_id,))
        store_status = rows[0][0] if rows else None
        since = h.spawned if h else 0.0
        for r in stage_rows(store, run_id):
            st = r["status"]
            if st == "running" and not _owned(h, r["started"]):
                st = "interrupted"  # its process is gone (crash, kill): it will never complete
            stages.append({"stage": r["stage"], "status": st, "started": r["started"], "finished": r["finished"],
                           "error": r["error"]})
            last = max(last, r["finished"] or 0.0, r["started"] or 0.0)
        jobs = job_rows(store, run_id, since, h.frame_cache if h else None)
    state, _ = run_state(workdir, run_id, h, store_status, last)
    if h is not None:
        result = (h.finished or {}).get("result")
    else:
        result = _result_from_manifest(workdir / "runs" / run_id, store_status)
    lp = log_path(workdir, run_id)
    return {"run_id": run_id, "state": state, "active": bool(h and h.active), "store_status": store_status,
            "stages": stages, "jobs": jobs, "result": result, "log": str(lp) if lp.is_file() else None}


def _result_from_manifest(run_dir: Path, store_status: str | None) -> dict[str, Any] | None:
    try:
        man = json.loads((run_dir / "manifest.json").read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    return {"run_id": man.get("run_id", run_dir.name), "passed": store_status == "done",
            "exports": {k: v.get("path", "") for k, v in (man.get("exports") or {}).items()},
            "costs": man.get("costs") or {}, "report": str(run_dir / "quality_report.md")}


# ---------------------------------------------------------------------- runs.list
def _mtime(p: Path) -> float | None:
    try:
        return p.stat().st_mtime
    except OSError:
        return None


def _exports(run_dir: Path, manifest: dict | None, store: Store, run_id: str) -> dict[str, str]:
    """``{format: absolute path}`` of the exports that exist on disk."""
    out: dict[str, str] = {}
    recorded: dict[str, str] = {}
    if manifest:
        recorded = {k: (v.get("path", "") if isinstance(v, dict) else str(v))
                    for k, v in (manifest.get("exports") or {}).items()}
    else:
        for a in store.artifacts(run_id):
            if a["kind"] == "export":
                recorded[a["meta"].get("format", a["id"])] = a["uri"]
    for fmt, path in recorded.items():
        if not path:
            continue
        # the recorded path may be relative to the cwd of the run that wrote it (as in delivery.archive)
        for cand in (run_dir / "deliveries" / fmt / Path(path).name, Path(path)):
            if cand.is_file():
                out[fmt] = str(cand.resolve())
                break
    return out


def archives(workdir: Path, run_id: str, root: Path | None = None) -> list[dict[str, Any]]:
    """Version folders of ``run_id`` under the archive root (default ``<workdir>/exports``), oldest first."""
    d = (root or workdir / "exports") / run_id
    out = []
    try:
        entries = sorted(e for e in d.iterdir() if e.is_dir())
    except OSError:
        return []
    for e in entries:
        m = _STAMP.match(e.name)
        created = None
        if m:
            try:
                created = datetime.strptime(m.group(1), "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc).timestamp()
            except ValueError:
                created = None
        out.append({"path": str(e.resolve()), "created": created if created is not None else _mtime(e)})
    out.sort(key=lambda a: (a["created"] or 0.0, a["path"]))
    return out


def _backend(cfg: dict, jobs_backend: str | None) -> str | None:
    if jobs_backend:
        return jobs_backend
    q = cfg.get("quality")
    if not q:
        return None
    from ..render.quality import PROFILES
    prof = PROFILES.get(q)
    if prof is None:
        return None
    if prof.backend == "preview_raycast":  # the pipeline's backend rule (Pipeline._backend_id)
        return "preview_raycast"
    return "runpod" if cfg.get("gpu") == "runpod" else "blender"


def list_runs(workdir: Path, handles: dict[str, RunHandle], production_id: str | None = None,
              limit: int | None = DEFAULT_LIST_LIMIT) -> list[dict[str, Any]]:
    """``runs.list`` rows, newest activity first. Read-only; a damaged run dir degrades to nulls."""
    store = _store(workdir)
    if store is None:
        return []
    sql = "SELECT id, production_id, config, status, created, updated FROM runs"
    args: tuple = ()
    if production_id:
        sql += " WHERE production_id=?"
        args = (production_id,)
    rows = store.q(sql, args)
    activity = {r[0]: (r[1], r[2]) for r in store.q(
        "SELECT run_id, MAX(COALESCE(finished, started)), MAX(CASE WHEN status='running' THEN 1 ELSE 0 END) "
        "FROM stages GROUP BY run_id")}
    spent = {r[0]: float(r[1] or 0.0) for r in store.q(
        "SELECT run_id, SUM(actual) FROM costs WHERE status='committed' GROUP BY run_id")}
    job_backend = {}
    for rid, payload in store.q("SELECT run_id, payload FROM jobs ORDER BY created DESC"):
        try:
            job_backend.setdefault(rid, json.loads(payload or "{}").get("backend") or None)
        except ValueError:
            pass
    out = []
    for rid, prod_id, cfg_text, status, created, updated in rows:
        try:
            out.append(_run_row(workdir, store, handles.get(rid), rid, prod_id, cfg_text, status, created, updated,
                                activity.get(rid, (None, 0))[0], spent.get(rid, 0.0), job_backend.get(rid)))
        except Exception:  # never let one damaged run hide the others
            log.exception("runs.list: cannot describe %s", rid)
            out.append({"run_id": rid, "production_id": prod_id, "state": "unknown", "started": created,
                        "finished": None, "quality": None, "backend": None, "deliveries": None, "exports": {},
                        "cost_eur": round(spent.get(rid, 0.0), 4), "archives": [], "_sort": created or 0.0})
    out.sort(key=lambda r: r.pop("_sort"), reverse=True)
    return out if limit is None else out[:limit]


def _run_row(workdir: Path, store: Store, h: RunHandle | None, rid: str, prod_id: str, cfg_text: str | None,
             status: str | None, created: float | None, updated: float | None, last_stage: float | None,
             spent: float, jobs_backend: str | None) -> dict[str, Any]:
    run_dir = workdir / "runs" / rid
    try:
        cfg = json.loads(cfg_text or "{}")
        cfg = cfg if isinstance(cfg, dict) else {}
    except ValueError:
        cfg = {}
    try:
        spec = json.loads((workdir / "serve" / f"{rid}.spec.json").read_text()).get("config") or {}
    except (OSError, ValueError, AttributeError):
        spec = {}
    try:
        manifest = json.loads((run_dir / "manifest.json").read_text())
        manifest = manifest if isinstance(manifest, dict) else None
    except (OSError, ValueError):
        manifest = None
    spec_at = _mtime(workdir / "serve" / f"{rid}.spec.json")
    # start of the latest attempt: this server's spawn, else the last `ias serve` spec write, else creation
    started = h.spawned if h is not None else max(x for x in (created, spec_at) if x is not None) \
        if (created is not None or spec_at is not None) else None
    last = max(x or 0.0 for x in (started, last_stage, updated))
    state, ended = run_state(workdir, rid, h, status, last_stage or 0.0)
    if state in ("running", "cancelling", "interrupted", "unknown"):
        finished = None
    elif h is not None:
        finished = _mtime(h.result_path) if state != "cancelled" else (updated or None)
    elif status in STORE_STATE:
        finished = updated
    else:
        finished = ended
    deliveries = cfg.get("deliveries") or spec.get("deliveries") or \
        (sorted((manifest or {}).get("exports") or {}) or None)
    q = cfg.get("quality") or spec.get("quality")
    return {"run_id": rid, "production_id": prod_id, "state": state, "started": started, "finished": finished,
            "quality": q, "backend": _backend({"quality": q, "gpu": cfg.get("gpu") or spec.get("gpu")}, jobs_backend),
            "deliveries": list(deliveries) if deliveries else None,
            "exports": _exports(run_dir, manifest, store, rid), "cost_eur": round(spent, 4),
            "archives": archives(workdir, rid), "_sort": max(last, finished or 0.0)}
