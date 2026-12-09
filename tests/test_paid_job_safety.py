"""A paid job is never lost and never paid twice (PRD section 10, constraint 3).

RunPod is simulated by ``FakeServer`` (fake ``http`` transport): no real API call, no credentials.
"""
from __future__ import annotations

import base64
import io
import json
from datetime import datetime, timezone

import numpy as np
import pytest
from PIL import Image

from immersive_studio.core.brief import load_brief
from immersive_studio.core.pipeline import Pipeline, PipelineBlocked
from immersive_studio.core.store import Store
from immersive_studio.delivery.archive import archive_exports
from immersive_studio.render.base import BlenderBackend, PreviewBackend
from immersive_studio.render.runpod import JobLedger, RunPodBackend, RunPodError
from immersive_studio.workers.worker import Worker

from conftest import FOREST, make_config

PRICE = 0.001  # EUR per billed second in these tests
FORMAT = "flat_2d"


class Crash(BaseException):
    """Simulates the local process dying (not an Exception: nothing in the app may swallow it)."""


def _png(w, h) -> str:
    buf = io.BytesIO()
    img = np.full((h, w, 3), 90, np.uint8)
    img[: h // 2, : w // 2] = 200
    Image.fromarray(img).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


class FakeServer:
    """RunPod serverless API state that survives the (simulated) death of the local process."""

    def __init__(self, exec_ms=4000):
        self.calls, self.jobs = [], {}
        self.exec_ms = exec_ms
        self.fail_runs: set[int] = set()  # indexes of /run submissions whose job fails remotely
        self.crash_on_first_poll: str | None = None  # job id whose first poll kills the client
        self.status_error: dict[str, int] = {}  # job id -> HTTP status raised by /status
        self.forget: set[str] = set()  # job ids the server no longer knows (expired results)

    def __call__(self, method, url, headers, body):
        assert headers["authorization"] == "Bearer test-key"
        self.calls.append((method, url))
        if url.endswith("/run"):
            jid = f"job{len(self.jobs)}"
            self.jobs[jid] = {"inp": json.loads(body)["input"], "polls": 0, "fail": len(self.jobs) in self.fail_runs}
            return {"id": jid, "status": "IN_QUEUE"}
        if "/cancel/" in url:
            return {"status": "CANCELLED"}
        jid = url.rsplit("/", 1)[-1]
        if jid in self.forget or jid not in self.jobs:
            raise RunPodError(f"GET {url} -> 404", status=404)
        if jid in self.status_error:
            raise RunPodError(f"GET {url} -> {self.status_error[jid]}", status=self.status_error[jid])
        job = self.jobs[jid]
        job["polls"] += 1
        if self.crash_on_first_poll == jid:
            self.crash_on_first_poll = None
            raise Crash()
        if job["polls"] < 3:
            return {"id": jid, "status": "IN_PROGRESS"}
        if job["fail"]:
            job["billed_ms"] = self.exec_ms // 2 + 1000  # a failed job is billed too
            return {"id": jid, "status": "FAILED", "error": "cuda oom",
                    "executionTime": self.exec_ms // 2, "delayTime": 1000}
        job["billed_ms"] = self.exec_ms + 1000
        inp = job["inp"]
        tags = {0: "mono", -1: "left", 1: "right"}
        frames = {tags[e]: {f"{f:05d}.png": _png(inp["width"], inp["height"]) for f in inp["frames"]}
                  for e in inp["eyes"]}
        return {"id": jid, "status": "COMPLETED", "executionTime": self.exec_ms, "delayTime": 1000,
                "output": {"frames": frames}}

    def runs(self) -> int:
        return sum(1 for _, u in self.calls if u.endswith("/run"))

    def polls(self, jid) -> int:
        return sum(1 for _, u in self.calls if u.endswith(f"/status/{jid}"))

    def billed_eur(self) -> float:
        """What RunPod would really charge: every job that reached a terminal state."""
        return round(sum(j.get("billed_ms", 0) for j in self.jobs.values()) / 1000.0 * PRICE, 4)


def _backend(http, chunk_frames=2):
    return RunPodBackend(endpoint_id="ep", api_key="test-key", price_eur_per_s=PRICE, http=http,
                         poll_s=0, sleep=lambda s: None, chunk_frames=chunk_frames)


@pytest.fixture
def scene(shared_runs):
    return shared_runs[2].specs["sc02-glade"]


def _render(be, scene, out_dir, frames=range(6)):
    return be.render_frames(scene, projection="perspective", eyes=(0,), width=8, height=8,
                            frames=list(frames), out_dir=out_dir, quality={})


# --------------------------------------------------------------------------- backend
def test_job_id_persisted_before_polling_and_resume_reattaches(tmp_path, scene):
    srv = FakeServer()
    srv.crash_on_first_poll = "job1"  # dies while waiting for the 2nd chunk
    with pytest.raises(Crash):
        _render(_backend(srv), scene, tmp_path)
    saved = JobLedger(tmp_path).chunks
    assert [j["id"] for c in saved.values() for j in c["jobs"]] == ["job0", "job1"]
    assert srv.runs() == 2
    # a new process resumes: re-attaches to job1 (no new /run for it), then renders chunk 3
    res = _render(_backend(srv), scene, tmp_path)
    assert srv.runs() == 3
    assert srv.polls("job0") == 3  # chunk 1 already on disk: not even polled again
    assert len(list((tmp_path / "mono").glob("*.png"))) == 6 and len(res["digests"]["mono"]) == 6
    assert not list(tmp_path.rglob("*.tmp"))
    # this call newly saw job1 and job2 billed; the ledger lists all three
    assert res["cost_eur"] == pytest.approx(2 * 5.0 * PRICE)
    assert sorted(b["id"] for b in res["billed"]) == ["ep/job0", "ep/job1", "ep/job2"]


def test_completed_chunks_are_not_resubmitted_and_partial_cost_is_reported(tmp_path, scene):
    srv = FakeServer()
    srv.fail_runs = {1}
    with pytest.raises(RunPodError, match="cuda oom") as err:
        _render(_backend(srv), scene, tmp_path)
    partial = err.value.partial_result
    assert partial["cost_eur"] == pytest.approx((5.0 + 3.0) * PRICE)  # chunk 1 + the failed (billed) chunk 2
    assert {b["id"] for b in partial["billed"]} == {"ep/job0", "ep/job1"}
    n_calls = len(srv.calls)
    res = _render(_backend(srv), scene, tmp_path)  # explicit new attempt
    new_calls = srv.calls[n_calls:]
    assert sum(1 for _, u in new_calls if u.endswith("/run")) == 2  # chunks 2 and 3 only
    assert not any(u.endswith("/status/job0") for _, u in new_calls)  # chunk 1: no HTTP at all
    assert res["cost_eur"] == pytest.approx(2 * 5.0 * PRICE)
    assert sum(b["cost_eur"] for b in res["billed"]) == pytest.approx(srv.billed_eur())


def test_reattach_unknown_job_resubmits_but_transient_error_keeps_id(tmp_path, scene):
    srv = FakeServer()
    srv.crash_on_first_poll = "job0"
    with pytest.raises(Crash):
        _render(_backend(srv), scene, tmp_path, frames=range(2))
    srv.status_error["job0"] = 503
    with pytest.raises(RunPodError, match="503"):
        _render(_backend(srv), scene, tmp_path, frames=range(2))
    assert srv.runs() == 1  # a transient error never triggers a second payment
    assert [j["status"] for c in JobLedger(tmp_path).chunks.values() for j in c["jobs"]] == ["submitted"]
    del srv.status_error["job0"]
    srv.forget.add("job0")  # remote result expired: only now a new job may be paid
    _render(_backend(srv), scene, tmp_path, frames=range(2))
    assert srv.runs() == 2
    assert [j["status"] for c in JobLedger(tmp_path).chunks.values() for j in c["jobs"]] == ["lost", "completed"]


def test_damaged_job_ledger_is_never_treated_as_empty(tmp_path, scene):
    (tmp_path / JobLedger.NAME).write_text("{not json")
    srv = FakeServer()
    with pytest.raises(RunPodError, match="unreadable"):
        _render(_backend(srv), scene, tmp_path)
    assert srv.calls == []


# --------------------------------------------------------------------------- pipeline + worker
def _pipeline(tmp_path, srv):
    backends = {"preview_raycast": PreviewBackend(), "runpod": _backend(srv, chunk_frames=6),
                "blender": BlenderBackend()}
    return Pipeline(make_config(tmp_path, deliveries=[FORMAT], quality="draft", gpu="runpod", allow_paid=True,
                                monthly_cap_eur=100.0), render_backends=backends)


def _render_costs(pipe, run_id):
    return [r for r in pipe.costs.records(run_id) if r["capability"] == "render"]


def _committed(pipe, run_id) -> float:
    return round(sum(r["actual"] for r in _render_costs(pipe, run_id) if r["status"] == "committed"), 4)


def test_paid_failure_is_not_retried_and_partial_cost_is_committed(tmp_path):
    srv = FakeServer()
    srv.fail_runs = {1}  # scene 1 (14 frames = 3 chunks): chunk 2 fails remotely
    pipe = _pipeline(tmp_path, srv)
    with pytest.raises(PipelineBlocked, match="cuda oom"):
        pipe.run(load_brief(FOREST))
    run_id = pipe.store.q("SELECT id FROM runs")[0][0]
    jobs = pipe.store.jobs(run_id)
    assert sorted(j["status"] for j in jobs) == ["done", "failed"]
    # one approval -> one attempt: chunk 2 was paid once, not three times
    assert srv.runs() == 4  # scene 1: chunks 1-2, scene 2: chunks 1-2
    assert not any(j["fail"] for j in list(srv.jobs.values())[2:])
    # what the failed job really spent (its completed chunk + the billed failure) is in the ledger
    assert _committed(pipe, run_id) == pytest.approx(srv.billed_eur())
    assert not [r for r in _render_costs(pipe, run_id) if r["status"] == "reserved"]
    # a later explicit run picks the failed job up again and resumes from the job ledger
    again = _pipeline(tmp_path, srv).run(load_brief(FOREST))
    assert again.report.passed, [i for i in again.report.issues if i.severity == "error"]
    assert srv.runs() == 6  # scene 1: chunk 2 again (it failed) and chunk 3; nothing else
    assert _committed(pipe, run_id) == pytest.approx(srv.billed_eur())
    assert len(pipe.store.billed(run_id)) == len(srv.jobs)


def test_crash_mid_render_resumes_without_paying_twice(tmp_path):
    srv = FakeServer()
    srv.crash_on_first_poll = "job1"  # process dies while waiting for scene 1, chunk 2
    pipe = _pipeline(tmp_path, srv)
    with pytest.raises(Crash):
        pipe.run(load_brief(FOREST))
    run_id = pipe.store.q("SELECT id FROM runs")[0][0]
    assert [j["status"] for j in pipe.store.jobs(run_id)].count("running") == 1  # orphaned by the crash
    assert [r["status"] for r in _render_costs(pipe, run_id)] == ["reserved"]
    res = _pipeline(tmp_path, srv).run(load_brief(FOREST))
    assert res.report.passed
    assert srv.runs() == 5  # 3 + 2 chunks, each paid exactly once
    assert len(srv.jobs) == 5
    # job0 was billed by the dead process and never reported: it is recovered, not dropped
    assert _committed(pipe, run_id) == pytest.approx(srv.billed_eur()) == pytest.approx(5 * 5.0 * PRICE)
    assert [r["status"] for r in _render_costs(pipe, run_id)] == ["released", "committed"]
    assert res.manifest["costs"]["run_total_eur"] == pytest.approx(srv.billed_eur())
    # a third identical run costs nothing and calls nothing
    n = len(srv.calls)
    _pipeline(tmp_path, srv).run(load_brief(FOREST))
    assert len(srv.calls) == n and _committed(pipe, run_id) == pytest.approx(srv.billed_eur())


class FlakyFreeBackend:
    id, paid = "preview_raycast", False

    def __init__(self):
        self.calls = 0

    def available(self):
        return True

    def render_frames(self, *a, **k):
        self.calls += 1
        raise RuntimeError("flaky")


def _queue_one(store, backend_id):
    store.enqueue("job-a", "run-a", "render", {"uss_path": "/nonexistent.json", "backend": backend_id})


def test_free_backend_keeps_three_attempts_and_reenqueue_revives_failed(tmp_path):
    store = Store(tmp_path / "s.db")
    _queue_one(store, "preview_raycast")
    assert Worker(store, name="w", render_backends={"preview_raycast": FlakyFreeBackend()}).drain() == 3
    assert store.jobs("run-a")[0]["status"] == "failed"
    _queue_one(store, "preview_raycast")  # a new explicit request
    assert store.jobs("run-a")[0]["status"] == "queued"


def test_paid_backend_job_fails_on_first_error(tmp_path):
    store = Store(tmp_path / "s.db")
    _queue_one(store, "runpod")
    paid = _backend(FakeServer())
    assert Worker(store, name="w", render_backends={"runpod": paid}).drain() == 1
    assert store.jobs("run-a")[0]["status"] == "failed"


def test_commit_billed_is_idempotent_per_remote_job(tmp_path):
    from immersive_studio.core.costs import CostGuard, CostPolicy
    store = Store(tmp_path / "s.db")
    guard = CostGuard(store, CostPolicy(allow_paid=True))
    items = [{"id": "ep/a", "cost_eur": 0.5, "billed_ms": 500}, {"id": "ep/b", "cost_eur": 0.25, "billed_ms": 250}]
    r1 = guard.authorize(run_id="r", production_id="p", production_budget=10, provider="render.runpod",
                         capability="render", estimate_eur=1, paid=True)
    assert store.commit_billed(r1, "r", items[:1]) == pytest.approx(0.5)
    r2 = guard.authorize(run_id="r", production_id="p", production_budget=10, provider="render.runpod",
                         capability="render", estimate_eur=1, paid=True)
    assert store.commit_billed(r2, "r", items) == pytest.approx(0.25)  # ep/a already settled
    assert guard.spent_production("p") == pytest.approx(0.75)
    r3 = guard.authorize(run_id="r", production_id="p", production_budget=10, provider="render.runpod",
                         capability="render", estimate_eur=1, paid=True)
    assert store.commit_billed(r3, "r", items, release_if_zero=True) == 0
    assert guard.records("r")[-1]["status"] == "released"


# --------------------------------------------------------------------------- archive
def test_archive_exports_never_overwrites(tmp_path):
    run_dir = tmp_path / "runs" / "abc123"
    (run_dir / "deliveries" / "flat_2d").mkdir(parents=True)
    (run_dir / "deliveries" / "interactive" / "assets").mkdir(parents=True)
    mp4 = run_dir / "deliveries" / "flat_2d" / "p-flat_2d.mp4"
    mp4.write_bytes(b"v1")
    pkg = run_dir / "deliveries" / "interactive" / "manifest.json"
    pkg.write_text("{}")
    (pkg.parent / "assets" / "mesh.glb").write_bytes(b"glb")
    (run_dir / "manifest.json").write_text(json.dumps({"run_id": "abc123", "exports": {
        "flat_2d": {"path": str(mp4), "sha256": "x"}, "interactive": {"path": str(pkg), "sha256": "y"}}}))
    (run_dir / "quality_report.md").write_text("# ok\n")
    now = datetime(2026, 12, 9, 10, 11, 12, tzinfo=timezone.utc)
    first = archive_exports(run_dir, tmp_path / "out", now=now)
    assert first == tmp_path / "out" / "abc123" / "20261209-101112"
    assert (first / "flat_2d" / "p-flat_2d.mp4").read_bytes() == b"v1"
    assert (first / "interactive" / "assets" / "mesh.glb").read_bytes() == b"glb"
    assert (first / "manifest.json").exists() and (first / "quality_report.md").exists()
    mp4.write_bytes(b"v2")  # re-render with the same (deterministic) run id
    second = archive_exports(run_dir, tmp_path / "out", now=now)
    third = archive_exports(run_dir, tmp_path / "out", now=now)
    assert second.name == "20261209-101112-1" and third.name == "20261209-101112-2"
    assert (first / "flat_2d" / "p-flat_2d.mp4").read_bytes() == b"v1"
    assert (second / "flat_2d" / "p-flat_2d.mp4").read_bytes() == b"v2"


def test_archive_handles_relative_export_paths_and_missing_exports(tmp_path, monkeypatch):
    # a run made with a relative workdir records cwd-relative export paths
    monkeypatch.chdir(tmp_path)
    run_dir = tmp_path / "wd" / "runs" / "r1"
    (run_dir / "deliveries" / "flat_2d").mkdir(parents=True)
    (run_dir / "deliveries" / "flat_2d" / "p.mp4").write_bytes(b"v")
    (run_dir / "manifest.json").write_text(json.dumps({"run_id": "r1", "exports": {
        "flat_2d": {"path": "wd/runs/r1/deliveries/flat_2d/p.mp4"}}}))
    monkeypatch.chdir(tmp_path / "wd")  # archived later, from elsewhere
    dest = archive_exports(run_dir, tmp_path / "out")
    assert (dest / "flat_2d" / "p.mp4").read_bytes() == b"v"
    (run_dir / "deliveries" / "flat_2d" / "p.mp4").unlink()
    with pytest.raises(FileNotFoundError):
        archive_exports(run_dir, tmp_path / "out2")
    assert not (tmp_path / "out2").exists()  # nothing claimed for an incomplete run
