"""`ias serve` 1.3.0: audio destination per run, ledger owner, runpod.status, early refusal, close, late cancel.

RunPod is never called. Keys and endpoints are fake values; in-process tests replace
``urllib.request.urlopen`` with a tripwire that records and refuses every request, subprocess
servers get a dead proxy, and the remote paths run on fake transports only.
"""
from __future__ import annotations

import json
import subprocess
import sys
import textwrap
import threading
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import jsonschema
import pytest

from immersive_studio.cloud.runpod_jobs import JobLedger
from immersive_studio.core.brief import load_brief
from immersive_studio.core.costs import CostGuard
from immersive_studio.core.pipeline import Pipeline, StudioConfig
from immersive_studio.core.store import Store
from immersive_studio.serve import child as child_mod
from immersive_studio.serve import remote as remote_mod
from immersive_studio.serve import runpod_status as rps
from immersive_studio.serve import runs as runs_mod
from immersive_studio.serve.runs import RunHandle, RunManager
from immersive_studio.serve.schema import (CAPABILITIES_1_2, CAPABILITIES_1_3, ERROR_CODES, EVENTS, METHODS,
                                           RUN_STATES, build_schema)
from immersive_studio.serve.server import Server, ServeError

from conftest import FOREST, ROOT, SATURN
from test_remote_audio import Crash, FakeAudio, _forest_with, _pipeline
from test_serve import FAST_RUN, _group_gone, serve  # noqa: F401 (fixture)
from test_serve_1_2 import MAIN_RUN_IDS, FakeRunPod

FAKE_ENV = {"RUNPOD_API_KEY": "fake-key-not-real", "IAS_RUNPOD_ENDPOINT": "fake-render-ep",
            "IAS_RUNPOD_AUDIO_ENDPOINT": "fake-audio-ep", "IAS_DISABLE_QWEN_TTS": "1"}
DEAD_PROXY = {"HTTPS_PROXY": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9", "NO_PROXY": ""}


class Tripwire:
    """Stands in for urllib.request.urlopen: records the URL, never connects, always fails."""

    def __init__(self):
        self.calls: list[str] = []

    def __call__(self, req, *a, **kw):
        self.calls.append(req.full_url if hasattr(req, "full_url") else str(req))
        raise OSError("network disabled in tests")


@pytest.fixture
def tripwire(monkeypatch):
    t = Tripwire()
    monkeypatch.setattr(urllib.request, "urlopen", t)
    with pytest.raises(OSError):  # proves the wire is armed for every urllib user (job client, admin)
        urllib.request.urlopen("https://api.runpod.ai/v2/x/health")
    assert t.calls == ["https://api.runpod.ai/v2/x/health"]
    t.calls.clear()
    return t


def _server(tmp_path, monkeypatch, env: dict | None = None):
    for k in ("RUNPOD_API_KEY", "IAS_RUNPOD_ENDPOINT", "IAS_RUNPOD_AUDIO_ENDPOINT"):
        monkeypatch.delenv(k, raising=False)
    for k, v in (env or {}).items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("IAS_DISABLE_QWEN_TTS", "1")
    server = Server(SimpleNamespace(send=lambda obj: True, close=lambda: None), tmp_path / "studio")
    started: list[dict] = []
    monkeypatch.setattr(server.runs, "start",
                        lambda **kw: started.append(kw) or SimpleNamespace(proc=SimpleNamespace(pid=1)))
    return server, started


def _refused(fn, params) -> ServeError:
    with pytest.raises(ServeError) as exc:
        fn(params)
    return exc.value


# --------------------------------------------------------------------------- run.audio
def test_audio_local_runs_free_with_key_and_endpoints_set(tmp_path, monkeypatch, tripwire):
    """Key and both endpoints configured, gpu local + audio local, no approval: free run, no request."""
    server, started = _server(tmp_path, monkeypatch, FAKE_ENV)
    params = {**FAST_RUN, "gpu": "local", "audio": "local"}
    est = server.estimate(params)
    b = est["breakdown"]
    assert est["paid"] is False and est["total_eur"] == 0.0
    assert not b["voice"]["paid"] and not b["voice"]["provider"].startswith("runpod.")
    assert not b["music"]["paid"] and not b["music"]["provider"].startswith("runpod.")
    res = server.run_start(params)  # no approval needed
    assert res["paid"] is False and res["estimate"] is None
    (spec,) = started
    assert spec["paid"] is False and spec["config"]["audio"] == "local" and spec["config"]["allow_paid"] is False
    # the run child, in-process: passes, costs nothing, makes no request
    out = child_mod.execute({"config": spec["config"], "brief": spec["brief"], "run_id": res["run_id"]})
    assert out["outcome"] == "passed", out
    assert out["result"]["costs"]["run_total_eur"] == 0.0
    providers = json.loads((Path(res["run_dir"]) / "manifest.json").read_text())["providers"]
    assert not [e for e in providers if e["provider"].startswith("runpod.")]
    assert tripwire.calls == []
    # control: the same environment without "audio" (1.2.0 behaviour) selects the paid audio engines
    err = _refused(server.run_start, {**FAST_RUN, "gpu": "local"})
    assert err.code == "approval_required" and err.data["components"] == ["voice", "music"]
    assert tripwire.calls == []
    server.pool.shutdown(wait=True)


def test_audio_option_never_changes_run_ids(tmp_path):
    for audio in (None, "local", "runpod"):
        for (brief, allow_paid), rid in MAIN_RUN_IDS.items():
            assert Pipeline(StudioConfig(workdir=tmp_path, audio=audio)).run_id(load_brief(brief), allow_paid) == rid
    with pytest.raises(ValueError, match="audio"):
        Pipeline(StudioConfig(workdir=tmp_path, audio="cloud"))


def test_audio_local_hides_remote_engines_even_on_an_injected_hub(tmp_path, monkeypatch):
    for k, v in FAKE_ENV.items():
        monkeypatch.setenv(k, v)
    from immersive_studio.providers.base import Capability
    default = Pipeline(StudioConfig(workdir=tmp_path))
    assert default.hub.preferred(Capability.TTS).id == "runpod.qwen3_tts"  # configured: chosen (1.2.0)
    local = Pipeline(StudioConfig(workdir=tmp_path, audio="local"))
    ids = {p.id for p in local.hub.all()}
    assert not {"runpod.qwen3_tts", "runpod.ace_step_music"} & ids
    assert not local.hub.preferred(Capability.TTS).paid and not local.hub.preferred(Capability.MUSIC).paid
    injected = Pipeline(StudioConfig(workdir=tmp_path, audio="local"), hub=default.hub)
    assert not {"runpod.qwen3_tts", "runpod.ace_step_music"} & {p.id for p in injected.hub.all()}
    assert injected.paid_components(load_brief(FOREST)) == []


def test_audio_stage_keys_follow_the_engine(tmp_path, monkeypatch):
    """Caching: the run id ignores ``audio`` but every voice/music stage key names its engine."""
    for k, v in FAKE_ENV.items():
        monkeypatch.setenv(k, v)
    prod = load_brief(FOREST)
    paid = Pipeline(StudioConfig(workdir=tmp_path, audio="runpod"))
    free = Pipeline(StudioConfig(workdir=tmp_path, audio="local"))
    jp, jf = paid._tts_jobs(prod, tmp_path), free._tts_jobs(prod, tmp_path)
    assert set(jp) == set(jf)
    for clip in jp:
        assert jp[clip][1]["engine"] == "runpod.qwen3_tts" and jf[clip][1]["engine"] != "runpod.qwen3_tts"
        assert paid._stage_hash(*jp[clip][:2]) != free._stage_hash(*jf[clip][:2])


# --------------------------------------------------------------------------- run.blocked.early
def test_paid_run_start_is_refused_early_in_order(tmp_path, monkeypatch, tripwire):
    server, started = _server(tmp_path, monkeypatch)  # nothing configured
    draft = {**FAST_RUN, "quality": "draft", "gpu": "runpod", "audio": "local"}
    err = _refused(server.run_start, draft)
    assert err.code == "not_configured"
    assert err.data == {"components": ["render"], "missing": {"render": ["RUNPOD_API_KEY", "IAS_RUNPOD_ENDPOINT"]}}
    # an explicit RunPod audio request never falls back silently to the free engines
    err = _refused(server.run_start, {**FAST_RUN, "audio": "runpod"})
    assert err.code == "not_configured" and err.data["missing"] == {
        "voice": ["RUNPOD_API_KEY", "IAS_RUNPOD_AUDIO_ENDPOINT"], "music": ["RUNPOD_API_KEY", "IAS_RUNPOD_AUDIO_ENDPOINT"]}
    # configuration errors come before brief errors, which come before the approval gate
    cinematic = {**draft, "quality": "cinematic"}
    assert _refused(server.run_start, cinematic).code == "not_configured"
    monkeypatch.setenv("RUNPOD_API_KEY", FAKE_ENV["RUNPOD_API_KEY"])
    err = _refused(server.run_start, {**FAST_RUN, "audio": "runpod"})
    assert err.code == "not_configured" and "RUNPOD_API_KEY" not in json.dumps(err.data["missing"])
    assert FAKE_ENV["RUNPOD_API_KEY"] not in json.dumps(err.data) + err.message  # names only, never values
    monkeypatch.setenv("IAS_RUNPOD_ENDPOINT", "fake-render-ep")
    err = _refused(server.run_start, {**cinematic, "approval": {"approved_total_eur": 100.0}})
    assert err.code == "brief_not_approved" and err.data["quality"] == "cinematic"
    assert _refused(server.run_start, draft).code == "approval_required"
    err = _refused(server.run_start, {**draft, "approval": {"approved_total_eur": 0.0}})
    assert err.code == "approval_exceeded" and err.data["estimate"]["paid"] is True
    assert started == [] and tripwire.calls == []
    # only the estimate's free local steps were ever recorded: nothing paid, nothing left reserved
    assert not Store(tmp_path / "studio" / "studio.db").q(
        "SELECT * FROM costs WHERE status='reserved' OR actual > 0 OR provider LIKE '%runpod%'")
    # the gate accepts the fresh estimate; the RunPod billing read is faked, the run is not started here
    from immersive_studio.cloud import runpod_admin
    monkeypatch.setattr(runpod_admin.RunPodAdmin, "month_spend_usd", lambda self: 0.0)
    ok = server.run_start({**draft, "approval": {"approved_total_eur": err.data["estimate"]["total_eur"]}})
    assert ok["paid"] is True and started[0]["config"]["allow_paid"] is True
    assert tripwire.calls == []
    server.pool.shutdown(wait=True)


def test_free_runs_are_never_refused_early(tmp_path, monkeypatch):
    server, started = _server(tmp_path, monkeypatch)
    for params in (FAST_RUN, {**FAST_RUN, "audio": "local"}, {**FAST_RUN, "quality": "cinematic", "gpu": "local"}):
        assert server.run_start(params)["paid"] is False
    assert len(started) == 3
    server.pool.shutdown(wait=True)


def test_reservation_before_a_block_in_the_child_is_released(tmp_path, monkeypatch, tripwire):
    """allow_paid run whose paid render backend turns out unavailable: the render reservation goes back."""
    for k in ("RUNPOD_API_KEY", "IAS_RUNPOD_ENDPOINT", "IAS_RUNPOD_AUDIO_ENDPOINT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("IAS_DISABLE_QWEN_TTS", "1")
    wd = tmp_path / "studio"
    server = Server(SimpleNamespace(send=lambda obj: True, close=lambda: None), wd)
    cfg = {**server._config({**FAST_RUN, "quality": "draft", "gpu": "runpod", "audio": "local"}, wd),
           "allow_paid": True, "approved_total_eur": 5.0}
    out = child_mod.execute({"config": cfg, "brief": str(FOREST), "run_id": "x"})
    assert out["outcome"] == "blocked" and "not available" in out["message"]
    rows = Store(wd / "studio.db").q("SELECT provider, status, actual FROM costs WHERE provider LIKE '%runpod%'")
    assert [tuple(r) for r in rows] == [("render.runpod", "released", 0.0)]  # reserved before, released
    assert not Store(wd / "studio.db").q("SELECT * FROM costs WHERE status='reserved' OR actual > 0")
    assert CostGuard(Store(wd / "studio.db")).spent_month() == 0.0
    assert tripwire.calls == []
    server.pool.shutdown(wait=True)


# --------------------------------------------------------------------------- ledger.owner
def _ledger(wd: Path) -> dict:
    return json.loads((wd / "cache" / "audio" / "runpod_jobs.json").read_text())


def test_audio_jobs_record_their_owner_and_reattach_moves_it(tmp_path):
    srv = FakeAudio()
    srv.crash_task = "tts"  # run A dies while waiting for its tts job
    pipe_a = _pipeline(tmp_path, srv)
    with pytest.raises(Crash):
        pipe_a.run(load_brief(FOREST))
    run_a = pipe_a.store.q("SELECT id FROM runs ORDER BY created DESC")[0][0]
    jobs = {j["id"]: j for c in _ledger(tmp_path)["chunks"].values() for j in c["jobs"]}
    assert jobs["a1"]["status"] == "submitted"
    assert all(j["run_id"] == j["owner"] == run_a for j in jobs.values())
    # run B (another brief, same workdir) re-attaches A's paid job: B becomes its owner, A stays the submitter
    prod_b = _forest_with("Lumo segue la luce della sua lanterna.", "Lumo segue la luce della sua candela.")
    res_b = _pipeline(tmp_path, srv).run(prod_b)
    assert res_b.run_id != run_a and res_b.report.passed
    jobs = {j["id"]: j for c in _ledger(tmp_path)["chunks"].values() for j in c["jobs"]}
    assert jobs["a1"]["run_id"] == run_a and jobs["a1"]["owner"] == res_b.run_id
    assert jobs["a0"]["owner"] == run_a  # finished before: never re-attached
    assert [j["task"] for j in srv.runs()].count("voice_design") == 1  # nothing paid twice


def test_old_ledger_entries_without_owner_still_load(tmp_path):
    aud = JobLedger(tmp_path)
    aud.chunks["music-k"] = {"task": "music", "status": "pending", "outputs": {}, "meta": {}, "jobs": [
        {"id": "a1", "endpoint": "aud", "status": "submitted", "billed_ms": None, "cost_eur": None}]}
    aud.save()
    assert JobLedger(tmp_path).data["version"] == 1 and JobLedger(tmp_path).chunks["music-k"]["jobs"][0]["id"] == "a1"


def _shared_ledger(wd: Path) -> Store:
    """Run A interrupted with a submitted job and a billed (unsettled) one; an unowned old job; run B's job."""
    store = Store(wd / "studio.db")
    for rid in ("runA", "runB"):
        store.create_run(rid, "prod", {"quality": "preview"})
    guard = CostGuard(store)
    guard.policy.allow_paid = True
    guard.authorize(run_id="runB", production_id="prod", production_budget=10, provider="runpod.qwen3_tts",
                    capability="tts", estimate_eur=1.0, paid=True)
    aud = JobLedger(wd / "cache" / "audio")

    def job(jid, owner, status="submitted", ms=None):
        j = {"id": jid, "endpoint": "aud", "status": status, "billed_ms": ms, "cost_eur": None if ms is None
             else ms / 1000 * 0.001}
        return {**j, "run_id": owner, "owner": owner} if owner else j
    aud.chunks["tts-A"] = {"task": "tts", "status": "pending", "outputs": {}, "meta": {}, "jobs": [job("a1", "runA")]}
    aud.chunks["tts-A2"] = {"task": "tts", "status": "failed", "outputs": {}, "meta": {},
                            "jobs": [job("a2", "runA", "failed", 3000)]}
    aud.chunks["music-old"] = {"task": "music", "status": "pending", "outputs": {}, "meta": {},
                               "jobs": [job("o1", None)]}
    aud.chunks["tts-B"] = {"task": "tts", "status": "pending", "outputs": {}, "meta": {}, "jobs": [job("b1", "runB")]}
    aud.save()
    return store


def test_cancel_touches_only_the_runs_own_audio_jobs(tmp_path):
    wd = tmp_path / "wd"
    store = _shared_ledger(wd)
    http = FakeRunPod()
    rep = remote_mod.cancel_remote_jobs(store, wd, "runB", api_key="fake-key-not-real", http=http,
                                        prices={"render": 0.001, "audio": 0.001}, sleep=lambda s: None)
    assert [c["remote_id"] for c in rep["cancelled"]] == ["aud/b1"] and rep["not_cancelled"] == []
    assert [u for _, u in http.calls if "/a1" in u or "/o1" in u or "/a2" in u] == []  # no /cancel, no /status
    chunks = JobLedger(wd / "cache" / "audio").chunks
    assert chunks["tts-A"]["jobs"][-1]["status"] == "submitted"  # left for A (or the next run) to re-attach
    assert chunks["music-old"]["jobs"][-1]["status"] == "submitted"
    assert chunks["tts-B"]["jobs"][-1]["status"] == "failed"
    assert [b["id"] for b in store.billed("runB")] == ["aud/b1"]  # A's billed job is not attributed to B
    assert store.billed("runA") == [] and CostGuard(store).spent_run("runB") == pytest.approx(0.0025)
    # A's own cancel later settles A's billed job, once
    rep_a = remote_mod.cancel_remote_jobs(store, wd, "runA", api_key="fake-key-not-real", http=FakeRunPod(),
                                          prices={"render": 0.001, "audio": 0.001}, sleep=lambda s: None)
    assert sorted(b["id"] for b in store.billed("runA")) == ["aud/a1", "aud/a2"]
    assert [c["remote_id"] for c in rep_a["cancelled"]] == ["aud/a1"]
    assert JobLedger(wd / "cache" / "audio").chunks["music-old"]["jobs"][-1]["status"] == "submitted"


def test_cancelled_run_b_through_the_supervisor_leaves_run_a_alone(tmp_path, monkeypatch):
    wd = tmp_path / "wd"
    store = _shared_ledger(wd)
    monkeypatch.setenv("RUNPOD_API_KEY", "fake-key-not-real")
    http = FakeRunPod()
    events = []
    rm = RunManager(lambda n, d: events.append((n, d)), poll_s=0.05, kill_grace_s=1.0, remote_http=http,
                    remote_prices={"render": 0.001, "audio": 0.001})
    proc = subprocess.Popen(["sleep", "60"], start_new_session=True)
    h = RunHandle(run_id="runB", workdir=wd, proc=proc, spawned=time.time(), result_path=wd / "serve" / "b.json",
                  paid=True, cache_keys=set())
    rm.runs["runB"] = h
    h.monitor = threading.Thread(target=rm._monitor, args=(h,), daemon=True)
    h.monitor.start()
    assert rm.cancel(h) and h.done.wait(30)
    (fin,) = [d for n, d in events if n == "run.finished"]
    assert fin["outcome"] == "cancelled" and [c["remote_id"] for c in fin["remote"]["cancelled"]] == ["aud/b1"]
    assert not [u for _, u in http.calls if "/b1" not in u]
    assert JobLedger(wd / "cache" / "audio").chunks["tts-A"]["jobs"][-1]["status"] == "submitted"
    assert [b["id"] for b in store.billed("runB")] == ["aud/b1"]


def test_settlement_precedes_the_ledger_write(tmp_path, monkeypatch):
    """Dying (or failing) between settling and saving the ledger leaves the job submitted but counted once."""
    wd = tmp_path / "wd"
    store = _shared_ledger(wd)

    def boom(self):
        raise OSError("disk full")
    monkeypatch.setattr(JobLedger, "save", boom)
    rep = remote_mod.cancel_remote_jobs(store, wd, "runB", api_key="fake-key-not-real", http=FakeRunPod(),
                                        prices={"render": 0.001, "audio": 0.001}, sleep=lambda s: None)
    assert rep["settled_eur"] == pytest.approx(0.0025) and "ledger not saved" in rep["not_cancelled"][0]["error"]
    monkeypatch.undo()
    assert JobLedger(wd / "cache" / "audio").chunks["tts-B"]["jobs"][-1]["status"] == "submitted"
    # the next pass (or a re-attach) sees it again: the settlement by remote id is not repeated
    remote_mod.cancel_remote_jobs(store, wd, "runB", api_key="fake-key-not-real", http=FakeRunPod(),
                                  prices={"render": 0.001, "audio": 0.001}, sleep=lambda s: None)
    assert CostGuard(store).spent_run("runB") == pytest.approx(0.0025)
    assert [b["id"] for b in store.billed("runB")] == ["aud/b1"]


# --------------------------------------------------------------------------- close
class SlowRunPod(FakeRunPod):
    def __init__(self, delay: float):
        super().__init__()
        self.delay = delay

    def __call__(self, method, url, headers, body):
        time.sleep(self.delay)
        return super().__call__(method, url, headers, body)


def _two_owned_jobs(wd: Path) -> Store:
    store = Store(wd / "studio.db")
    store.create_run("run1", "prod", {"quality": "preview"})
    guard = CostGuard(store)
    guard.policy.allow_paid = True
    guard.authorize(run_id="run1", production_id="prod", production_budget=10, provider="runpod.qwen3_tts",
                    capability="tts", estimate_eur=1.0, paid=True)
    aud = JobLedger(wd / "cache" / "audio")
    for k in ("1", "2"):
        aud.chunks[f"tts-{k}"] = {"task": "tts", "status": "pending", "outputs": {}, "meta": {}, "jobs": [
            {"id": f"j{k}", "endpoint": "aud", "status": "submitted", "billed_ms": None, "cost_eur": None,
             "run_id": "run1", "owner": "run1"}]}
    aud.save()
    return store


def _closing(tmp_path, monkeypatch, budget_s: float, delay: float, worst: float):
    wd = tmp_path / "wd"
    store = _two_owned_jobs(wd)
    monkeypatch.setenv("RUNPOD_API_KEY", "fake-key-not-real")
    monkeypatch.setattr(runs_mod, "TEE_JOIN_S", 0.0)
    http = SlowRunPod(delay)
    events = []
    rm = RunManager(lambda n, d: events.append((n, d)), poll_s=0.05, kill_grace_s=0.5, remote_http=http,
                    remote_prices={"render": 0.001, "audio": 0.001}, remote_budget_s=budget_s, settle_grace_s=10.0,
                    remote_job_worst_s=worst)
    proc = subprocess.Popen(["sleep", "60"], start_new_session=True)
    h = RunHandle(run_id="run1", workdir=wd, proc=proc, spawned=time.time(), result_path=wd / "r.json",
                  paid=True, cache_keys=set())
    rm.runs["run1"] = h
    h.monitor = threading.Thread(target=rm._monitor, args=(h,), daemon=True)
    h.monitor.start()
    t0 = time.monotonic()
    rm.shutdown()
    return store, wd, h, events, time.monotonic() - t0


def test_close_waits_for_the_slowest_remote_cancel(tmp_path, monkeypatch):
    # each job: POST /cancel + GET /status at 1 s each; the old fixed 15 s wait is gone: the wait is the deadline
    store, wd, h, events, took = _closing(tmp_path, monkeypatch, budget_s=6.0, delay=1.0, worst=2.5)
    assert h.done.is_set() and took >= 4.0
    (fin,) = [d for n, d in events if n == "run.finished"]
    assert sorted(c["remote_id"] for c in fin["remote"]["cancelled"]) == ["aud/j1", "aud/j2"]
    chunks = JobLedger(wd / "cache" / "audio").chunks
    assert [chunks[k]["jobs"][-1]["status"] for k in ("tts-1", "tts-2")] == ["failed", "failed"]
    assert sorted(b["id"] for b in store.billed("run1")) == ["aud/j1", "aud/j2"]
    # the real budget covers several jobs at their worst case (POST + 3 GET at 5 s, 2 pauses: 22 s each)
    assert remote_mod.JOB_WORST_S == 22.0 and runs_mod.REMOTE_CANCEL_BUDGET_S >= 3 * remote_mod.JOB_WORST_S


def test_close_deadline_leaves_the_rest_submitted_and_unsettled(tmp_path, monkeypatch):
    # room for one job only: the second is never touched and stays submitted for re-attach
    store, wd, h, events, _ = _closing(tmp_path, monkeypatch, budget_s=3.5, delay=1.0, worst=2.5)
    assert h.done.is_set()
    (fin,) = [d for n, d in events if n == "run.finished"]
    assert [c["remote_id"] for c in fin["remote"]["cancelled"]] == ["aud/j1"]
    (left,) = fin["remote"]["not_cancelled"]
    assert left["remote_id"] == "aud/j2" and "server closing" in left["error"]
    chunks = JobLedger(wd / "cache" / "audio").chunks
    assert chunks["tts-1"]["jobs"][-1]["status"] == "failed" and chunks["tts-2"]["jobs"][-1]["status"] == "submitted"
    assert chunks["tts-2"]["jobs"][-1]["billed_ms"] is None
    assert [b["id"] for b in store.billed("run1")] == ["aud/j1"]


# The real server process (Channel.protect_stdio on its real stdio), a paid run with two submitted audio
# jobs and a chatty child whose output goes through the log tee. RunPod is a slow fake transport,
# injected through the RunManager constructor parameter: nothing reaches the network.
ORPHAN_DRIVER = textwrap.dedent('''
    import json, os, subprocess, sys, threading, time
    from pathlib import Path
    from immersive_studio.cloud.runpod_jobs import JobLedger
    from immersive_studio.core.costs import CostGuard
    from immersive_studio.core.store import Store
    from immersive_studio.serve import runs as runs_mod
    from immersive_studio.serve.channel import Channel
    from immersive_studio.serve.runs import RunHandle
    from immersive_studio.serve.server import Server

    wd, out = Path(sys.argv[1]), Path(sys.argv[2])
    calls = []

    def slow_runpod(method, url, headers, body):
        assert headers["authorization"] == "Bearer fake-key-not-real"
        time.sleep(0.5)
        calls.append(url)
        if "/cancel/" in url:
            return {"id": url.rsplit("/", 1)[-1], "status": "CANCELLED"}
        return {"status": "CANCELLED", "executionTime": 2000, "delayTime": 500}

    store = Store(wd / "studio.db")
    store.create_run("run1", "prod", {"quality": "draft", "gpu": "runpod"})
    guard = CostGuard(store)
    guard.policy.allow_paid = True
    guard.authorize(run_id="run1", production_id="prod", production_budget=10, provider="runpod.qwen3_tts",
                    capability="tts", estimate_eur=1.0, paid=True)
    aud = JobLedger(wd / "cache" / "audio")
    for k in ("1", "2"):
        aud.chunks[f"tts-{k}"] = {"task": "tts", "status": "pending", "outputs": {}, "meta": {}, "jobs": [
            {"id": f"j{k}", "endpoint": "aud", "status": "submitted", "billed_ms": None, "cost_eur": None,
             "run_id": "run1", "owner": "run1"}]}
    aud.save()

    channel = Channel.protect_stdio()
    write_errors, sends = [], []
    real = channel._writer

    class Recording:  # the real pipe writer, recording what the dead pipe raised
        def write(self, data):
            try:
                return real.write(data)
            except Exception as exc:
                write_errors.append(type(exc).__name__)
                raise

        def flush(self):
            try:
                return real.flush()
            except Exception as exc:
                write_errors.append(type(exc).__name__)
                raise

        def close(self):
            return real.close()
    channel._writer = Recording()
    real_send = channel.send

    def send(obj):
        ok = real_send(obj)
        sends.append([obj.get("event") or obj.get("id"), ok])
        return ok
    channel.send = send
    server = Server(channel, wd)
    server.runs.remote_http = slow_runpod
    server.runs.remote_prices = {"render": 0.001, "audio": 0.001}
    server.runs.kill_grace_s = 1.0
    child = subprocess.Popen(["sh", "-c", "while :; do echo chatty child output line; sleep 0.02; done"],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    h = RunHandle(run_id="run1", workdir=wd, proc=child, spawned=time.time(), result_path=wd / "r.json",
                  paid=True, cache_keys=set())
    h.tee = threading.Thread(target=runs_mod._tee, args=(child.stdout, wd / "run1.log", []), daemon=True)
    h.tee.start()
    server.runs.runs["run1"] = h
    h.monitor = threading.Thread(target=server.runs._monitor, args=(h,), daemon=True)
    h.monitor.start()

    def on_exit(rc, error=None):
        try:
            os.write(2, b"probe\\n")
            stderr_broken = False
        except OSError:
            stderr_broken = True
        out.write_text(json.dumps({"rc": rc, "error": error, "write_errors": write_errors, "sends": sends,
                                   "stderr_broken": stderr_broken, "calls": calls, "finished": h.finished,
                                   "tee_alive": h.tee.is_alive()}))

    (wd / "ready").write_text(str(os.getpid()))
    try:
        rc = server.serve_forever()
    except BaseException as exc:
        on_exit(None, f"{type(exc).__name__}: {exc}")
        raise
    on_exit(rc)
''')

ORPHAN_LAUNCHER = textwrap.dedent('''
    import os, subprocess, sys, time
    from pathlib import Path
    driver, wd, out = sys.argv[1:4]
    p = subprocess.Popen([sys.executable, driver, wd, out], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, start_new_session=True)
    Path(wd, "pid").write_text(str(p.pid))
    for _ in range(600):
        if Path(wd, "ready").exists():
            break
        time.sleep(0.05)
    time.sleep(0.5)  # the run is active and its log tee is streaming to the server's stderr
    os._exit(0)  # the app goes away: stdin at EOF, stdout/stderr read ends closed, nobody waits
''')


def test_orphaned_server_still_cancels_and_settles_paid_jobs(tmp_path):
    wd = tmp_path / "wd"
    wd.mkdir()
    out = tmp_path / "out.json"
    (tmp_path / "driver.py").write_text(ORPHAN_DRIVER)
    (tmp_path / "launcher.py").write_text(ORPHAN_LAUNCHER)
    env = {**__import__("os").environ, **DEAD_PROXY, "RUNPOD_API_KEY": "fake-key-not-real"}
    pid = None
    try:
        launcher = subprocess.run([sys.executable, str(tmp_path / "launcher.py"), str(tmp_path / "driver.py"),
                                   str(wd), str(out)], env=env, timeout=60)
        assert launcher.returncode == 0
        pid = int((wd / "pid").read_text())
        for _ in range(600):  # the server, now an orphan, works on its own
            if out.exists():
                break
            time.sleep(0.1)
        rep = json.loads(out.read_text())
    finally:
        if pid is not None:
            try:
                __import__("os").kill(pid, 9)
            except ProcessLookupError:
                pass
    assert rep["error"] is None and rep["rc"] == 0
    # the writes really failed: the app's pipes had no reader any more (EPIPE), and the run went on
    assert "BrokenPipeError" in rep["write_errors"] and rep["stderr_broken"]
    assert ["run.finished", False] in rep["sends"]  # the terminal event could not be delivered either
    assert rep["finished"]["outcome"] == "cancelled"
    assert sorted(c["remote_id"] for c in rep["finished"]["remote"]["cancelled"]) == ["aud/j1", "aud/j2"]
    assert rep["finished"]["remote"]["not_cancelled"] == []
    assert sum("/cancel/" in u for u in rep["calls"]) == 2
    chunks = JobLedger(wd / "cache" / "audio").chunks  # ledger saved
    assert [chunks[k]["jobs"][-1]["status"] for k in ("tts-1", "tts-2")] == ["failed", "failed"]
    store = Store(wd / "studio.db")
    assert sorted(b["id"] for b in store.billed("run1")) == ["aud/j1", "aud/j2"]  # each billed once
    assert CostGuard(store).spent_run("run1") == pytest.approx(0.005)
    assert store.q("SELECT status FROM runs WHERE id='run1'")[0][0] == "cancelled"
    assert (wd / "run1.log").read_text().count("chatty child output line") > 3  # the tee kept the log


def test_an_emit_that_raises_never_aborts_the_remote_cancel(tmp_path, monkeypatch):
    """Whatever the event sink does (a broken pipe raised by another channel), the run is cancelled and settled."""
    wd = tmp_path / "wd"
    store = _two_owned_jobs(wd)
    monkeypatch.setenv("RUNPOD_API_KEY", "fake-key-not-real")
    monkeypatch.setattr(runs_mod, "TEE_JOIN_S", 0.0)
    store.start_stage("run1", "screenplay:sc1", "h", time.time() + 1)  # a progress event to emit while polling
    attempts = []

    def broken(name, data):
        attempts.append(name)
        raise BrokenPipeError(32, "Broken pipe")
    http = FakeRunPod()
    rm = RunManager(broken, poll_s=0.05, kill_grace_s=0.5, remote_http=http,
                    remote_prices={"render": 0.001, "audio": 0.001})
    proc = subprocess.Popen(["sleep", "60"], start_new_session=True)
    h = RunHandle(run_id="run1", workdir=wd, proc=proc, spawned=time.time(), result_path=wd / "r.json",
                  paid=True, cache_keys=set())
    rm.runs["run1"] = h
    h.monitor = threading.Thread(target=rm._monitor, args=(h,), daemon=True)
    h.monitor.start()
    deadline = time.monotonic() + 10
    while "run.stage" not in attempts and time.monotonic() < deadline:
        time.sleep(0.05)
    assert "run.stage" in attempts and h.active  # the poll's emit raised and the monitor kept watching
    rm.shutdown()
    assert h.done.is_set() and attempts[-1] == "run.finished"
    assert h.finished["outcome"] == "cancelled"
    assert sorted(c["remote_id"] for c in h.finished["remote"]["cancelled"]) == ["aud/j1", "aud/j2"]
    chunks = JobLedger(wd / "cache" / "audio").chunks
    assert [chunks[k]["jobs"][-1]["status"] for k in ("tts-1", "tts-2")] == ["failed", "failed"]
    assert sorted(b["id"] for b in store.billed("run1")) == ["aud/j1", "aud/j2"]


# --------------------------------------------------------------------------- late cancel
def _slow_archive_plugin(tmp: Path) -> Path:
    """Plugin (entry point via .dist-info) that makes archiving wait, marking when it starts."""
    root = tmp / "slow_site"
    dist = root / "ias_slow_archive-0.0.1.dist-info"
    dist.mkdir(parents=True)
    (dist / "METADATA").write_text("Metadata-Version: 2.1\nName: ias-slow-archive\nVersion: 0.0.1\n")
    (dist / "entry_points.txt").write_text("[immersive_studio.plugins]\nslowarchive = ias_slow_archive:plugin\n")
    (root / "ias_slow_archive.py").write_text(textwrap.dedent("""
        import os, time
        from pathlib import Path
        from immersive_studio.delivery import archive
        from immersive_studio.core.plugins import BasePlugin
        _orig = archive.archive_exports
        def slow(run_dir, dest_root, now=None):
            Path(os.environ["IAS_TEST_ARCHIVE_MARKER"]).write_text("archiving")
            for _ in range(600):
                time.sleep(0.1)
            return _orig(run_dir, dest_root, now)
        archive.archive_exports = slow
        class Slow(BasePlugin):
            id = "slowarchive"
            version = "0.0.1"
            description = "slow archive (test only)"
        plugin = Slow()
    """))
    return root


def test_cancel_during_archive_keeps_the_passed_run(serve, tmp_path):  # noqa: F811
    marker = tmp_path / "archiving"
    s = serve(pythonpath=_slow_archive_plugin(tmp_path), extra_env={"IAS_TEST_ARCHIVE_MARKER": str(marker)})
    start = s.call("run.start", {**FAST_RUN, "archive": True})["result"]
    rid = start["run_id"]
    end = time.monotonic() + 300
    while not marker.exists():
        assert time.monotonic() < end, "the run never reached the archive"
        time.sleep(0.1)
    assert s.call("run.cancel", {"run_id": rid})["result"]["cancelled"] is True
    fin = s.wait_event(lambda e: e["event"] == "run.finished" and e["data"]["run_id"] == rid)["data"]
    assert fin["outcome"] == "passed" and fin["result"]["passed"] is True, fin
    assert fin["result"]["archive"] is None and "cancelled while archiving" in fin["result"]["archive_error"]
    assert fin["remote"] is None
    assert _group_gone(start["pid"])
    status = s.call("run.status", {"run_id": rid})["result"]
    assert status["state"] == "passed" and status["store_status"] == "done"
    assert not list((s.workdir / "exports").glob(f"{rid}/*"))  # no half-copied version left behind
    (row,) = [r for r in s.call("runs.list", {})["result"]["runs"] if r["run_id"] == rid]
    assert row["state"] == "passed" and row["archives"] == []
    # running it again costs nothing and recomputes nothing
    s.events.clear()
    again = s.call("run.start", FAST_RUN)["result"]
    assert again["run_id"] == rid and again["paid"] is False
    fin = s.wait_event(lambda e: e["event"] == "run.finished" and e["data"]["run_id"] == rid)["data"]
    assert fin["outcome"] == "passed" and fin["result"]["costs"]["run_total_eur"] == 0.0
    stages = [e["data"] for e in s.events if e["event"] == "run.stage" and e["data"]["run_id"] == rid]
    assert stages and not [st for st in stages if st["status"] in ("started", "computed")], stages
    assert s.close() == 0


def test_archive_interrupted_leaves_no_partial_version(tmp_path, monkeypatch):
    from immersive_studio.delivery import archive
    run_dir = tmp_path / "runs" / "r1"
    (run_dir / "deliveries" / "flat_2d").mkdir(parents=True)
    (run_dir / "deliveries" / "flat_2d" / "f.mp4").write_bytes(b"x")
    (run_dir / "manifest.json").write_text(json.dumps({"run_id": "r1", "exports": {
        "flat_2d": {"path": str(run_dir / "deliveries" / "flat_2d" / "f.mp4")}}}))
    (run_dir / "quality_report.md").write_text("ok")

    def stop(*a, **kw):
        raise child_mod.ArchiveCancelled()
    real = archive.shutil.copy2
    calls = []
    monkeypatch.setattr(archive.shutil, "copy2", lambda *a, **kw: calls.append(a) or (
        stop() if len(calls) == 2 else real(*a, **kw)))
    res = child_mod._archive_cancellable(True, run_dir, tmp_path / "exports")
    assert res["archive"] is None and "cancelled while archiving" in res["archive_error"]
    assert list((tmp_path / "exports" / "r1").iterdir()) == []


def test_supervisor_keeps_a_finished_result_over_a_signal_exit(tmp_path, monkeypatch):
    """The child wrote its passed result, then died by the cancel signal: the outcome stays passed."""
    monkeypatch.setenv("RUNPOD_API_KEY", "fake-key-not-real")  # with a key, still nothing remote is touched
    wd = tmp_path
    _shared_ledger(wd)  # submitted audio jobs in this workdir's shared ledger: a finished run touches none
    store = Store(wd / "studio.db")
    store.create_run("r", "p", {})
    store.set_run_status("r", "done")
    result = wd / "r.result.json"
    code = (f"import json, time; open({str(result)!r}, 'w').write(json.dumps({{'outcome': 'passed', "
            f"'result': {{'run_id': 'r', 'passed': True, 'exports': {{}}, 'costs': {{}}, 'report': 'x', "
            f"'archive': None, 'archive_error': 'archive not completed'}}, 'run_id': 'r'}})); time.sleep(60)")
    events = []
    http = FakeRunPod()
    rm = RunManager(lambda n, d: events.append((n, d)), poll_s=0.05, kill_grace_s=1.0, remote_http=http,
                    remote_prices={"render": 0.001, "audio": 0.001})
    proc = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
    h = RunHandle(run_id="r", workdir=wd, proc=proc, spawned=time.time(), result_path=result, paid=True,
                  cache_keys=set())
    rm.runs["r"] = h
    end = time.monotonic() + 30
    while not result.exists():
        assert time.monotonic() < end
        time.sleep(0.05)
    h.monitor = threading.Thread(target=rm._monitor, args=(h,), daemon=True)
    h.monitor.start()
    assert rm.cancel(h) and h.done.wait(30)
    (fin,) = [d for n, d in events if n == "run.finished"]
    assert fin["outcome"] == "passed" and fin["remote"] is None and proc.returncode < 0 and http.calls == []
    assert store.q("SELECT status FROM runs WHERE id='r'")[0][0] == "done"


# --------------------------------------------------------------------------- runpod.status
class FakeStatusHttp:
    """GET-only RunPod reads: /health of each endpoint, admin endpoint and template lists."""

    def __init__(self, image="ghcr.io/o/ias-gpu-worker:", health_error=None):
        self.calls, self.image, self.health_error = [], image, health_error

    def __call__(self, method, url, headers, body):
        auth = {k.lower(): v for k, v in headers.items()}["authorization"]  # job API and admin API spellings
        assert method == "GET" and body is None and auth == "Bearer fake-key-not-real"
        self.calls.append(url)
        if url.endswith("/health"):
            if self.health_error:
                raise self.health_error
            return {"jobs": {"completed": 3, "failed": 0, "inProgress": 1, "inQueue": 2, "retried": 0},
                    "workers": {"idle": 1, "initializing": 0, "ready": 1, "running": 1, "throttled": 0}}
        if url.endswith("/serverless"):
            return {"endpoints": [{"id": "fake-render-ep", "name": "ias-gpu-worker", "templateId": "t1"},
                                  {"id": "fake-audio-ep", "name": "ias-audio-worker", "templateId": "t2"}]}
        if url.endswith("/templates"):
            return [{"id": "t1", "name": "ias-gpu-worker", "imageName": self.image + "render"},
                    {"id": "t2", "name": "ias-audio-worker", "imageName": self.image + "audio"}]
        raise AssertionError(url)


def _git_fake(merge_rc: int):
    def git(*args, cwd):
        if args[0] == "log":
            return subprocess.CompletedProcess(args, 0, "c0ffee" * 6 + "abcd\n", "")
        if args[0] == "merge-base":
            return subprocess.CompletedProcess(args, merge_rc, "", "")
        raise AssertionError(args)
    return git


def _status_root(tmp_path) -> Path:
    (tmp_path / ".github").mkdir(exist_ok=True)
    for f in ("worker-code-paths.txt", "audio-worker-code-paths.txt"):
        (tmp_path / ".github" / f).write_text("# code\nsrc/immersive_studio/render\n")
    return tmp_path


def _validate_status(res):
    jsonschema.Draft202012Validator({"$defs": build_schema()["$defs"],
                                     "$ref": "#/$defs/results/runpod.status"}).validate(res)


def test_runpod_status_without_key_is_offline(tripwire):
    http = FakeStatusHttp()
    res = rps.runpod_status(env={}, http=http, root=None)
    _validate_status(res)
    assert res["key"] is False and http.calls == [] and tripwire.calls == []
    for e in (res["render"], res["audio"]):
        assert e["configured"] is False and e["health"]["status"] == "not_configured" and e["fresh"] is None
    assert "RUNPOD_API_KEY" in res["render"]["health"]["error"]


@pytest.mark.parametrize("rc,fresh", [(0, True), (1, False), (128, None)])
def test_runpod_status_health_image_and_freshness(tmp_path, rc, fresh, tripwire):
    env = {k: v for k, v in FAKE_ENV.items() if k != "IAS_DISABLE_QWEN_TTS"}

    class Http(FakeStatusHttp):  # render image tagged with a commit, audio image with a moving tag
        def __call__(self, method, url, headers, body):
            r = super().__call__(method, url, headers, body)
            if url.endswith("/templates"):
                return [{"id": "t1", "imageName": "ghcr.io/o/ias-gpu-worker:ab12cd34"},
                        {"id": "t2", "imageName": "ghcr.io/o/ias-audio-worker:latest"}]
            return r
    http = Http()
    res = rps.runpod_status(env=env, http=http, git=_git_fake(rc), root=_status_root(tmp_path))
    _validate_status(res)
    r, a = res["render"], res["audio"]
    assert res["key"] is True and r["configured"] and r["endpoint"] == "fake-render-ep"
    assert r["health"] == {"status": "ok", "workers": {"idle": 1, "running": 1, "throttled": 0},
                           "jobs": {"in_queue": 2, "in_progress": 1}, "error": None}
    assert r["image"] == "ghcr.io/o/ias-gpu-worker:ab12cd34" and r["fresh"] is fresh and r["fresh_detail"]
    assert a["image"].endswith(":latest") and a["fresh"] is None and "not a commit" in a["fresh_detail"]
    # one read of each admin list for both endpoints, two /health reads; GET only, nothing else
    assert sorted(u.rsplit("/", 1)[-1] for u in http.calls) == ["health", "health", "serverless", "templates"]
    assert tripwire.calls == []


def test_runpod_status_never_raises_and_masks_secrets(tmp_path):
    env = {k: v for k, v in FAKE_ENV.items() if k != "IAS_DISABLE_QWEN_TTS"}
    http = FakeStatusHttp(health_error=OSError("boom with fake-key-not-real inside"))
    res = rps.runpod_status(env=env, http=http, git=_git_fake(0), root=None)
    _validate_status(res)
    for e in (res["render"], res["audio"]):
        assert e["health"]["status"] == "error" and "fake-key-not-real" not in e["health"]["error"]
        assert "***" in e["health"]["error"] and e["fresh"] is None
        assert "not computed" in e["fresh_detail"]
    # a commit tag but no git checkout of the engine: still null, never true by default
    assert rps.freshness("ghcr.io/o/ias-gpu-worker:ab12cd34", "worker-code-paths.txt", None) == (
        None, "engine not running from a git checkout of its sources: freshness not computed")

    def broken(method, url, headers, body):
        raise RuntimeError(f"down {sorted(headers.values())}")
    res = rps.runpod_status(env=env, http=broken, root=None)
    _validate_status(res)
    assert "fake-key-not-real" not in json.dumps(res)
    assert res["render"]["image"] is None and res["render"]["fresh"] is None


def test_runpod_status_freshness_with_real_git(tmp_path):
    """The git rule of gpu-render.yml, with real git on a throwaway repo (CI checkouts are shallow)."""
    def git(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "-c", "commit.gpgsign=false", *args], cwd=tmp_path, capture_output=True, text=True,
                              check=True).stdout.strip()
    git("init", "-q")
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github" / "worker-code-paths.txt").write_text("# worker code\nworker\n")
    (tmp_path / "worker").mkdir()
    (tmp_path / "worker" / "w.py").write_text("v = 1\n")
    git("add", "-A")
    git("commit", "-qm", "worker v1")
    old = git("rev-parse", "HEAD")
    (tmp_path / "worker" / "w.py").write_text("v = 2\n")
    git("commit", "-qam", "worker v2")
    new = git("rev-parse", "HEAD")
    (tmp_path / "README").write_text("docs\n")
    git("add", "-A")
    git("commit", "-qm", "docs only")
    docs = git("rev-parse", "HEAD")
    f = lambda tag: rps.freshness(f"ghcr.io/o/ias-gpu-worker:{tag}", "worker-code-paths.txt", tmp_path)  # noqa: E731
    assert f(new)[0] is True and f(docs)[0] is True and "contains" in f(new)[1]
    assert f(old)[0] is False and "predates" in f(old)[1]
    assert f(new[:12])[0] is True  # short commit tags work too
    assert f("0" * 40)[0] is None and "not in the local history" in f("0" * 40)[1]
    assert f("latest")[0] is None


# --------------------------------------------------------------------------- contract
def test_1_2_0_contract_is_preserved():
    old = json.loads((ROOT / "schemas" / "serve-1.2.0.schema.json").read_text())["$defs"]
    new = build_schema()["$defs"]
    for m, spec in old["params"].items():
        assert set(new["params"][m].get("required", [])) == set(spec.get("required", [])), m
        for k, v in spec["properties"].items():
            assert new["params"][m]["properties"][k] == v, (m, k)
    for group in ("results", "events"):
        for name, spec in old[group].items():
            assert set(spec["properties"]) <= set(new[group][name]["properties"]), name
            assert set(spec.get("required", [])) <= set(new[group][name].get("required", [])), name
    assert set(old["results"]["run.status"]["properties"]["state"]["enum"]) <= set(RUN_STATES)
    assert set(old["error_response"]["properties"]["error"]["properties"]["code"]["enum"]) <= set(ERROR_CODES)
    assert set(old["request"]["properties"]["method"]["enum"]) <= set(METHODS)
    assert set(old["event"]["properties"]["event"]["enum"]) <= set(EVENTS)
    assert {"not_configured", "brief_not_approved"} <= set(ERROR_CODES) and "runpod.status" in METHODS
    for name in ("1.0.0", "1.1.0", "1.2.0"):  # published contracts stay as they were
        assert (ROOT / "schemas" / f"serve-{name}.schema.json").is_file()


def test_bridge_1_3_end_to_end_without_key(serve):  # noqa: F811
    s = serve(extra_env=DEAD_PROXY)
    hello = s.call("hello")["result"]
    assert hello["protocol"] == "1.3.0" and set(CAPABILITIES_1_2 + CAPABILITIES_1_3) <= set(hello["capabilities"])
    st = s.call("runpod.status")["result"]
    assert st["key"] is False and st["render"]["health"]["status"] == "not_configured"
    est = s.call("estimate", {**FAST_RUN, "audio": "local"})["result"]
    assert est["paid"] is False
    err = s.call("run.start", {**FAST_RUN, "quality": "draft", "gpu": "runpod", "audio": "local"})["error"]
    assert err["code"] == "not_configured"
    assert s.call("estimate", {**FAST_RUN, "audio": "cloud"}, valid=False)["error"]["code"] == "invalid_params"
    assert s.close() == 0  # every line matched the 1.3.0 schema


def test_saturn_and_forest_ids_unchanged_through_the_bridge_config(tmp_path, monkeypatch):
    server, started = _server(tmp_path, monkeypatch)
    for brief in (FOREST, SATURN):
        for audio in (None, "local"):
            params = {"brief": str(brief), **({"audio": audio} if audio else {})}
            assert server.run_start(params)["run_id"] == MAIN_RUN_IDS[(brief, None)]
    server.pool.shutdown(wait=True)
