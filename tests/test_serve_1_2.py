"""`ias serve` 1.2.0 additions: runs.list, run.archive, stage start, run log, latest frame, remote cancel.

RunPod is never called: the remote cancel is exercised only with fake HTTP transports and fake
key values; nothing here can spend money.
"""
from __future__ import annotations

import json
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from immersive_studio.cli import main as cli_main
from immersive_studio.cloud.runpod_jobs import JobLedger
from immersive_studio.core.brief import load_brief
from immersive_studio.core.costs import CostGuard
from immersive_studio.core.pipeline import Pipeline, StudioConfig
from immersive_studio.core.store import Store
from immersive_studio.serve import remote as remote_mod
from immersive_studio.serve.runs import (FRAME_SETTLE_S, RunHandle, RunManager, _latest, _scan_pngs, _tee,
                                         describe, list_runs)
from immersive_studio.serve.schema import CAPABILITIES_1_2, ERROR_CODES, EVENTS, METHODS, RUN_STATES, build_schema

from conftest import FOREST, ROOT, SATURN, make_config
from test_serve import FAST_RUN, PAID_RUN, _group_gone, _noise_plugin, serve  # noqa: F401 (fixture)

# Computed on origin/main (0d27421, before any T5a change) with the default StudioConfig.
# A different value would make cached (possibly paid) work be paid again: never update these.
MAIN_RUN_IDS = {
    (SATURN, None): "saturn-lotr-0af0a2336b", (SATURN, False): "saturn-lotr-0af0a2336b",
    (SATURN, True): "saturn-lotr-df03c8fe77",
    (FOREST, None): "enchanted-forest-ad0d5a8e55", (FOREST, False): "enchanted-forest-ad0d5a8e55",
    (FOREST, True): "enchanted-forest-1f7633c30b",
}


# --------------------------------------------------------------------------- invariants
@pytest.mark.parametrize("brief,allow_paid", list(MAIN_RUN_IDS))
def test_run_ids_are_byte_identical_to_main(tmp_path, brief, allow_paid):
    pipe = Pipeline(StudioConfig(workdir=tmp_path))
    assert pipe.run_id(load_brief(brief), allow_paid) == MAIN_RUN_IDS[(brief, allow_paid)]


def test_archive_option_never_enters_config_or_run_id(tmp_path, monkeypatch):
    from immersive_studio.serve.server import Server
    server = Server(SimpleNamespace(send=lambda obj: True, close=lambda: None), tmp_path / "studio")
    started = []
    monkeypatch.setattr(server.runs, "start",
                        lambda **kw: started.append(kw) or SimpleNamespace(proc=SimpleNamespace(pid=1)))
    plain = server.run_start({"brief": str(FOREST)})
    arch = server.run_start({"brief": str(FOREST), "archive": True, "archive_dir": str(tmp_path / "a")})
    assert plain["run_id"] == arch["run_id"] == MAIN_RUN_IDS[(FOREST, None)]
    assert started[0]["config"] == started[1]["config"]
    assert started[0]["archive_dir"] is None and started[1]["archive_dir"] == (tmp_path / "a").resolve()
    assert not [k for k in started[1]["config"] if "archive" in k]
    assert arch["log"].endswith(f"serve/{arch['run_id']}.log")
    server.pool.shutdown(wait=True)


def test_1_1_0_contract_is_preserved():
    """Everything a 1.1.0 client sends or reads keeps its meaning; additions are optional for it."""
    old = json.loads((ROOT / "schemas" / "serve-1.1.0.schema.json").read_text())["$defs"]
    new = build_schema()["$defs"]
    for m, spec in old["params"].items():  # requests: no new required param, old ones unchanged
        assert set(new["params"][m].get("required", [])) == set(spec.get("required", [])), m
        for k, v in spec["properties"].items():
            assert new["params"][m]["properties"][k] == v, (m, k)
    for group in ("results", "events"):  # responses: old fields kept and still required
        for name, spec in old[group].items():
            assert set(spec["properties"]) <= set(new[group][name]["properties"]), name
            assert set(spec.get("required", [])) <= set(new[group][name].get("required", [])), name
    assert set(old["events"]["run.stage"]["properties"]["status"]["enum"]) <= set(
        new["events"]["run.stage"]["properties"]["status"]["enum"])
    assert set(old["results"]["run.status"]["properties"]["state"]["enum"]) <= set(RUN_STATES)
    assert set(old["error_response"]["properties"]["error"]["properties"]["code"]["enum"]) <= set(ERROR_CODES)
    assert set(old["request"]["properties"]["method"]["enum"]) <= set(METHODS)
    assert set(old["event"]["properties"]["event"]["enum"]) <= set(EVENTS)
    assert {"runs.list", "run.archive"} <= set(METHODS) and "not_archivable" in ERROR_CODES
    assert "interrupted" in RUN_STATES


# --------------------------------------------------------------------------- stage start (core)
def test_stage_start_is_persisted_and_caching_is_unchanged(tmp_path):
    pipe = Pipeline(make_config(tmp_path))
    seen = {}

    def work():
        seen["row"] = pipe.store.q("SELECT status, finished FROM stages WHERE run_id='r' AND stage='s'")[0]
        assert pipe.store.cached_stage("s", pipe._stage_hash("s", {"x": 1})) is None  # never cached while running
        return {"v": 1}
    assert pipe._stage("r", "s", {"x": 1}, work) == {"v": 1}
    assert tuple(seen["row"]) == ("running", None)
    assert [r["status"] for r in pipe.store.stages("r")] == ["done"]
    # cached: no running row, no call
    assert pipe._stage("r2", "s", {"x": 1}, lambda: pytest.fail("recomputed")) == {"v": 1}
    assert pipe.events[-1] == ("s", "cached")
    with pytest.raises(RuntimeError):
        pipe._stage("r3", "boom", {}, lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert [(r["stage"], r["status"]) for r in pipe.store.stages("r3")] == [("boom", "failed")]
    assert pipe.store.cached_stage("boom", pipe._stage_hash("boom", {})) is None


def test_dead_running_stage_and_run_are_reported_interrupted(tmp_path):
    wd = tmp_path / "wd"
    store = Store(wd / "studio.db")
    store.create_run("r1", "prod", {"quality": "draft", "gpu": "local", "deliveries": ["flat_2d"]})
    store.start_stage("r1", "render:x", "h", time.time())
    st = describe("r1", wd, None)
    assert st["state"] == "interrupted" and [s["status"] for s in st["stages"]] == ["interrupted"]
    (row,) = list_runs(wd, {})
    assert row["state"] == "interrupted" and row["finished"] is None
    assert row["quality"] == "draft" and row["backend"] == "blender" and row["deliveries"] == ["flat_2d"]
    # the last `ias serve` attempt recorded how it ended: that wins over "interrupted"
    (wd / "serve").mkdir()
    (wd / "serve" / "r1.result.json").write_text(json.dumps({"outcome": "blocked"}))
    assert describe("r1", wd, None)["state"] == "blocked"
    (row,) = list_runs(wd, {})
    assert row["state"] == "blocked" and row["finished"] is not None


def test_runs_list_never_raises_on_damaged_runs(tmp_path):
    wd = tmp_path / "wd"
    store = Store(wd / "studio.db")
    assert list_runs(tmp_path / "nothing", {}) == [] and not (tmp_path / "nothing").exists()
    for i, rid in enumerate(["a", "b", "c"]):
        store.create_run(rid, "p" if rid != "c" else "q", {})
        store.set_run_status(rid, "done")
        time.sleep(0.01)
    (wd / "runs" / "a").mkdir(parents=True)
    (wd / "runs" / "a" / "manifest.json").write_text("{not json")
    (wd / "runs" / "b").mkdir(parents=True)
    (wd / "runs" / "b" / "manifest.json").write_text(json.dumps({"exports": {"flat_2d": {"path": "/nope.mp4"}}}))
    (wd / "serve").mkdir()
    (wd / "serve" / "b.spec.json").write_text("[]")
    (wd / "exports" / "b" / "20261209-101112-1").mkdir(parents=True)
    (wd / "exports" / "b" / "20261209-101112").mkdir(parents=True)
    (wd / "exports" / "b" / "README").write_text("not a version")
    rows = {r["run_id"]: r for r in list_runs(wd, {})}
    assert set(rows) == {"a", "b", "c"}
    assert rows["a"]["state"] == "passed" and rows["a"]["exports"] == {}
    assert rows["b"]["exports"] == {} and [Path(a["path"]).name for a in rows["b"]["archives"]] == [
        "20261209-101112", "20261209-101112-1"]
    assert rows["b"]["archives"][0]["created"] == datetime(2026, 12, 9, 10, 11, 12, tzinfo=timezone.utc).timestamp()
    assert [r["run_id"] for r in list_runs(wd, {}, production_id="q")] == ["c"]
    assert len(list_runs(wd, {}, limit=1)) == 1
    # newest activity first: b's spec file (an `ias serve` attempt) was written after c was created
    assert [r["run_id"] for r in list_runs(wd, {})] == ["b", "c", "a"]


# --------------------------------------------------------------------------- latest frame
def test_latest_frame_skips_a_png_still_being_written(tmp_path):
    d = tmp_path / "mono"
    d.mkdir()
    now = time.time()
    for i, age in enumerate([30, 20, 0.1]):
        f = d / f"{i:05d}.png"
        f.write_bytes(b"png")
        os.utime(f, (now - age, now - age))
    (d / "00009.png.123.tmp").write_bytes(b"x")
    (d / "00010.png").write_bytes(b"")  # empty: never returned
    os.utime(d / "00010.png", (now - 50, now - 50))
    n, top = _scan_pngs(tmp_path, [0], now - 25)
    assert n == 2  # modified since now-25: 00001 and 00002
    assert _latest(top, False, now).endswith("00001.png")  # the newest may be half written
    assert _latest(top, True, now).endswith("00002.png")  # job done: every file is complete
    assert _latest(top, False, now + FRAME_SETTLE_S + 1).endswith("00002.png")  # settled
    assert _latest([], False, now) is None


def test_run_log_masks_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("IAS_TEST_TOKEN", "tok-test-not-a-real-secret-42")
    from immersive_studio.serve.redaction import secrets
    r, w = os.pipe()
    os.write(w, b"using tok-test-not-a-real-secret-42 now\nsecond line\n")
    os.close(w)
    _tee(os.fdopen(r, "rb"), tmp_path / "run.log", secrets())
    assert (tmp_path / "run.log").read_text() == "using *** now\nsecond line\n"


# --------------------------------------------------------------------------- serve end to end
def test_run_archive_log_stage_start_latest_frame_and_runs_list(serve, tmp_path):  # noqa: F811
    s = serve(pythonpath=_noise_plugin(tmp_path))
    hello = s.call("hello")["result"]
    assert set(CAPABILITIES_1_2) <= set(hello["capabilities"]) and hello["protocol"] >= "1.2.0"
    start = s.call("run.start", {**FAST_RUN, "archive": True})["result"]
    rid = start["run_id"]
    assert Path(start["log"]) == s.workdir / "serve" / f"{rid}.log"
    fin = s.wait_event(lambda e: e["event"] == "run.finished" and e["data"]["run_id"] == rid)["data"]
    assert fin["outcome"] == "passed", fin
    first = Path(fin["result"]["archive"])
    assert fin["result"]["archive_error"] is None and first.parent == s.workdir / "exports" / rid
    assert (first / "flat_2d").is_dir() and (first / "manifest.json").is_file()
    assert fin["remote"] is None

    stages = [e["data"] for e in s.events if e["event"] == "run.stage" and e["data"]["run_id"] == rid]
    computed = [st for st in stages if st["status"] == "computed"]
    assert computed
    for st in computed:  # every computed stage was announced first
        k = stages.index(st)
        assert any(o["stage"] == st["stage"] and o["status"] == "started" and o["finished"] is None
                   for o in stages[:k]), st["stage"]
    assert not [st for st in stages if st["status"] == "cached" and
                any(o["stage"] == st["stage"] and o["status"] == "started" for o in stages)]
    jobs = [e["data"] for e in s.events if e["event"] == "run.job" and e["data"]["run_id"] == rid]
    done = [j for j in jobs if j["status"] == "done"]
    assert done and all(j["latest_frame"] and Path(j["latest_frame"]).is_file() for j in done)

    status = s.call("run.status", {"run_id": rid})["result"]
    assert status["log"] == start["log"] and not [x for x in status["stages"] if x["status"] == "running"]
    log_text = Path(start["log"]).read_text()
    assert log_text.startswith(f"=== ias serve: run {rid}, attempt started") and "NOISE-CHILD" in log_text

    second = s.call("run.archive", {"run_id": rid})["result"]["path"]
    assert Path(second) != first and Path(second).parent == first.parent  # never overwritten
    assert s.call("run.archive", {"run_id": "nope"})["error"]["code"] == "run_not_found"

    (row,) = [r for r in s.call("runs.list", {})["result"]["runs"] if r["run_id"] == rid]
    assert row["state"] == "passed" and row["production_id"] == "enchanted-forest"
    assert row["quality"] == "preview" and row["backend"] == "preview_raycast" and row["deliveries"] == ["flat_2d"]
    assert Path(row["exports"]["flat_2d"]).is_file() and row["cost_eur"] == 0.0
    assert [a["path"] for a in row["archives"]] == sorted([str(first), second])
    assert row["started"] <= row["finished"]
    assert s.call("runs.list", {"production_id": "nope"})["result"]["runs"] == []

    # an archive failure never turns a passed run into an error
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    s.events.clear()
    again = s.call("run.start", {**FAST_RUN, "archive": True, "archive_dir": str(blocker)})["result"]
    assert again["run_id"] == rid
    fin = s.wait_event(lambda e: e["event"] == "run.finished" and e["data"]["run_id"] == rid)["data"]
    assert fin["outcome"] == "passed" and fin["result"]["passed"] is True
    assert fin["result"]["archive"] is None and fin["result"]["archive_error"]
    assert Path(start["log"]).read_text().count("=== ias serve: run") == 2  # appended per attempt
    assert s.close() == 0


def test_run_archive_refuses_a_run_without_outputs(serve):  # noqa: F811
    s = serve()
    # a free run that blocks in its child (cinematic needs an approved brief; a paid run without RunPod
    # configuration no longer gets that far in 1.3.0: it is refused with not_configured)
    start = s.call("run.start", {**FAST_RUN, "quality": "cinematic"})["result"]
    assert start["paid"] is False
    fin = s.wait_event(lambda e: e["event"] == "run.finished" and e["data"]["run_id"] == start["run_id"])["data"]
    assert fin["outcome"] == "blocked" and fin["remote"] is None  # no key: nothing remote touched
    err = s.call("run.archive", {"run_id": start["run_id"]})["error"]
    assert err["code"] == "not_archivable"
    (row,) = s.call("runs.list", {})["result"]["runs"]
    assert row["state"] == "blocked" and row["backend"] == "blender" and row["cost_eur"] == 0.0
    assert s.close() == 0


# --------------------------------------------------------------------------- remote cancel
class FakeRunPod:
    """Fake RunPod transport: records every call, never touches the network."""

    def __init__(self, status="CANCELLED", cancel_error=None, status_error=None):
        self.calls, self.status, self.cancel_error, self.status_error = [], status, cancel_error, status_error

    def __call__(self, method, url, headers, body):
        assert headers["authorization"] == "Bearer fake-key-not-real"
        self.calls.append((method, url))
        if "/cancel/" in url:
            if self.cancel_error:
                raise self.cancel_error
            return {"id": url.rsplit("/", 1)[-1], "status": "CANCELLED"}
        if self.status_error:
            raise self.status_error
        return {"status": self.status, "executionTime": 2000, "delayTime": 500}


def _paid_run(wd: Path) -> tuple[Store, Path]:
    """A paid run caught mid-render: one chunk done and billed, one remote job in flight; one audio job in flight."""
    store = Store(wd / "studio.db")
    store.create_run("run1", "prod", {"quality": "draft", "gpu": "runpod"})
    guard = CostGuard(store)
    guard.policy.allow_paid = True
    for prov, cap in (("render.runpod", "render"), ("runpod.ace_step_music", "music")):
        guard.authorize(run_id="run1", production_id="prod", production_budget=10, provider=prov, capability=cap,
                        estimate_eur=1.0, paid=True)
    out = wd / "runs" / "run1" / "frames" / "flat_2d" / "sc1"
    store.enqueue("render-1", "run1", "render", {"backend": "runpod", "out_dir": str(out), "frames": [0, 1],
                                                 "eyes": [0]})
    store.claim_job("inline")
    led = JobLedger(out)
    led.chunks["a"] = {"status": "done", "files": {}, "jobs": [
        {"id": "j0", "endpoint": "ep", "status": "completed", "billed_ms": 4000, "cost_eur": 0.004}]}
    led.chunks["b"] = {"status": "pending", "files": {}, "jobs": [
        {"id": "j1", "endpoint": "ep", "status": "submitted", "billed_ms": None, "cost_eur": None}]}
    led.save()
    aud = JobLedger(wd / "cache" / "audio")
    # 1.3.0 (ledger.owner): the shared audio ledger records the run owning each job; only owned jobs are
    # cancelled and settled by a run's cancel (test_serve_1_3.py covers foreign and unowned jobs)
    aud.chunks["music-k"] = {"task": "music", "status": "pending", "outputs": {}, "meta": {}, "jobs": [
        {"id": "a1", "endpoint": "aud", "status": "submitted", "billed_ms": None, "cost_eur": None,
         "run_id": "run1", "owner": "run1"}]}
    aud.save()
    return store, out


def _cancel(store, wd, http):
    return remote_mod.cancel_remote_jobs(store, wd, "run1", api_key="fake-key-not-real", http=http,
                                         prices={"render": 0.001, "audio": 0.001}, sleep=lambda s: None)


def test_remote_cancel_settles_billed_time_once_and_never_requeues(tmp_path):
    wd = tmp_path / "wd"
    store, out = _paid_run(wd)
    http = FakeRunPod()
    rep = _cancel(store, wd, http)
    assert sorted(c["remote_id"] for c in rep["cancelled"]) == ["aud/a1", "ep/j1"] and rep["not_cancelled"] == []
    assert ("POST", "https://api.runpod.ai/v2/ep/cancel/j1") in http.calls
    job = JobLedger(out).chunks["b"]["jobs"][-1]
    assert job["status"] == "failed" and job["billed_ms"] == 2500  # never re-attached nor re-queued
    assert JobLedger(wd / "cache" / "audio").chunks["music-k"]["status"] == "failed"
    recs = {r["provider"]: r for r in CostGuard(store).records("run1")}
    assert recs["render.runpod"]["status"] == "committed"
    assert recs["render.runpod"]["actual"] == pytest.approx(0.0065)  # done chunk + cancelled job
    assert recs["runpod.ace_step_music"]["actual"] == pytest.approx(0.0025)
    assert rep["settled_eur"] == pytest.approx(0.009)
    # counted once: a second pass (or the re-run's settlement) adds nothing
    assert _cancel(store, wd, FakeRunPod()) is None
    assert CostGuard(store).spent_run("run1") == pytest.approx(0.009)
    assert sorted(b["id"] for b in store.billed("run1")) == ["aud/a1", "ep/j0", "ep/j1"]


@pytest.mark.parametrize("http,reason", [
    (FakeRunPod(cancel_error=OSError("timed out")), "cancel request failed"),
    (FakeRunPod(status_error=OSError("reset")), "status unreadable"),
    (FakeRunPod(status="COMPLETED"), "re-attaches to its result"),
    (FakeRunPod(status="IN_PROGRESS"), "still IN_PROGRESS"),
])
def test_remote_cancel_failure_keeps_the_job_for_reattach(tmp_path, http, reason):
    wd = tmp_path / "wd"
    store, out = _paid_run(wd)
    rep = _cancel(store, wd, http)
    assert rep["cancelled"] == [] and len(rep["not_cancelled"]) == 2
    assert all(reason in n["error"] for n in rep["not_cancelled"])
    assert JobLedger(out).chunks["b"]["jobs"][-1]["status"] == "submitted"  # the next run re-attaches
    assert [b["id"] for b in store.billed("run1")] == ["ep/j0"]  # what was billed is still recorded


def test_cancel_without_key_makes_no_remote_call(tmp_path, monkeypatch):
    wd = tmp_path / "wd"
    store, _ = _paid_run(wd)
    http = FakeRunPod()
    rm = RunManager(lambda *a: None, remote_http=http, remote_prices={"render": 0.001, "audio": 0.001})
    h = SimpleNamespace(paid=True, workdir=wd, run_id="run1")
    monkeypatch.delenv("RUNPOD_API_KEY", raising=False)
    assert rm._cancel_remote(h, store) is None and http.calls == []
    monkeypatch.setenv("RUNPOD_API_KEY", "fake-key-not-real")
    assert rm._cancel_remote(SimpleNamespace(paid=False, workdir=wd, run_id="run1"), store) is None
    assert http.calls == []  # a free run never has remote jobs


def test_cancel_of_a_paid_run_cancels_remote_jobs_and_interrupts_stages(tmp_path, monkeypatch):
    wd = tmp_path / "wd"
    store, out = _paid_run(wd)
    store.start_stage("run1", "render:flat_2d", "h", time.time())
    monkeypatch.setenv("RUNPOD_API_KEY", "fake-key-not-real")
    http = FakeRunPod()
    events = []
    rm = RunManager(lambda name, data: events.append((name, data)), poll_s=0.05, kill_grace_s=1.0,
                    remote_http=http, remote_prices={"render": 0.001, "audio": 0.001})
    proc = subprocess.Popen(["sleep", "60"], start_new_session=True)
    h = RunHandle(run_id="run1", workdir=wd, proc=proc, spawned=time.time() - 60,
                  result_path=wd / "serve" / "run1.result.json", paid=True, cache_keys=set())
    rm.runs["run1"] = h
    h.monitor = threading.Thread(target=rm._monitor, args=(h,), daemon=True)
    h.monitor.start()
    assert rm.cancel(h)
    assert h.done.wait(30)
    (fin,) = [d for n, d in events if n == "run.finished"]
    assert fin["outcome"] == "cancelled" and len(fin["remote"]["cancelled"]) == 2
    assert _group_gone(proc.pid)
    with sqlite3.connect(wd / "studio.db") as db:
        (status, err), = db.execute("SELECT status, error FROM jobs WHERE id='render-1'").fetchall()
        (stage,), = db.execute("SELECT status FROM stages WHERE run_id='run1'").fetchall()
    assert status == "failed" and "remote job cancelled and settled" in err
    assert stage == "interrupted"
    st = describe("run1", wd, h)
    assert st["state"] == "cancelled" and st["stages"][0]["status"] == "interrupted"
    assert proc.returncode == -signal.SIGTERM


# --------------------------------------------------------------------------- CLI
def _cli(capsys, *args) -> dict:
    rc = cli_main(["run", *args])
    out = capsys.readouterr().out
    return {"rc": rc, **json.loads(out[out.index("{\n"):])}


def test_cli_archive_flag(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("IAS_DISABLE_QWEN_TTS", "1")
    wd = tmp_path / "wd"
    common = ["--workdir", str(wd), "--scale", "0.1", "--fps", "2", "--aa", "1", "--deliveries", "flat_2d"]
    plain = _cli(capsys, str(FOREST), *common)
    assert plain["rc"] == 0 and "archive" not in plain
    a = _cli(capsys, str(FOREST), *common, "--archive")
    assert a["rc"] == 0 and a["run_id"] == plain["run_id"] and a["archive_error"] is None
    assert Path(a["archive"]).parent == wd / "exports" / a["run_id"]
    b = _cli(capsys, "--archive", str(tmp_path / "mine"), str(FOREST), *common)
    assert b["run_id"] == plain["run_id"] and Path(b["archive"]).parent == tmp_path / "mine" / b["run_id"]
    blocker = tmp_path / "file"
    blocker.write_text("x")
    c = _cli(capsys, str(FOREST), *common, f"--archive={blocker}")
    assert c["rc"] == 0 and c["passed"] and c["archive"] is None and c["archive_error"]


# --------------------------------------------------------------------------- concurrency / terminal event
def _send(s, method: str, params: dict) -> int:
    s._next += 1
    s.sent[s._next] = method
    s.send_raw((json.dumps({"id": s._next, "method": method, "params": params}) + "\n").encode())
    return s._next


def test_concurrent_estimate_and_run_start_never_lock_or_hang(serve, tmp_path):  # noqa: F811
    s = serve()
    for i in range(3):  # a fresh store each time: the first opens race on creating it
        run = {**FAST_RUN, "workdir": str(tmp_path / f"wd{i}")}
        a, b, c = _send(s, "estimate", run), _send(s, "run.start", run), _send(s, "estimate", run)
        got: dict = {}
        end = time.monotonic() + 300
        while len(got) < 3:  # responses may come in any order
            msg = s._pump(max(0.1, end - time.monotonic()))
            if msg.get("id") in (a, b, c):
                got[msg["id"]] = msg
        est, start, est2 = got[a], got[b], got[c]
        assert "result" in est and "result" in est2, (est, est2)
        assert "result" in start, start
        rid = start["result"]["run_id"]
        busy = s.call("estimate", run)  # estimate while the run is active
        assert "result" in busy, busy
        fin = s.wait_event(lambda e: e["event"] == "run.finished" and e["data"]["run_id"] == rid, timeout=300)
        assert fin["data"]["outcome"] == "passed", fin
        s.events.clear()
    assert "database is locked" not in s.stderr()
    assert s.close() == 0


def test_store_survives_concurrent_first_open_and_writes(tmp_path):
    """Bridge, estimate and run child open the same (possibly new) store at the same moment."""
    code = ("import sys, time\nfrom immersive_studio.core.store import Store\n"
            "s = Store(sys.argv[1])\n"
            "for i in range(30):\n"
            "    s.create_run(f'r{sys.argv[2]}-{i}', 'p', {})\n"
            "    s.record_stage(f'r{sys.argv[2]}-{i}', 'st', 'h', 'done', {'i': i})\n")
    for attempt in range(3):
        db = tmp_path / f"a{attempt}" / "studio.db"
        procs = [subprocess.Popen([sys.executable, "-c", code, str(db), str(k)], stderr=subprocess.PIPE)
                 for k in range(8)]
        errs = [p.communicate(timeout=120)[1].decode() for p in procs]
        assert all(p.returncode == 0 for p in procs), [e for e in errs if e][:1]
        assert len(Store(db).q("SELECT id FROM runs")) == 8 * 30


def _manager_run(tmp_path, argv, events):
    rm = RunManager(lambda name, data: events.append((name, data)), poll_s=0.05, kill_grace_s=1.0)
    proc = subprocess.Popen(argv, start_new_session=True)
    h = RunHandle(run_id="r", workdir=tmp_path, proc=proc, spawned=time.time(),
                  result_path=tmp_path / "r.result.json", paid=False, cache_keys=set())
    rm.runs["r"] = h
    h.monitor = threading.Thread(target=rm._monitor, args=(h,), daemon=True)
    h.monitor.start()
    return rm, h


def test_child_dying_at_start_still_gets_a_terminal_event(tmp_path):
    events = []
    _, h = _manager_run(tmp_path, [sys.executable, "-c", "import sys; sys.exit(3)"], events)
    assert h.done.wait(30)
    (fin,) = [d for n, d in events if n == "run.finished"]
    assert fin["outcome"] == "error" and "code 3" in fin["message"] and fin["exit_code"] == 3


def test_unusable_store_still_gets_a_terminal_event_and_no_orphan(tmp_path, monkeypatch):
    from immersive_studio.serve import runs as runs_mod

    def locked(*a, **kw):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(runs_mod, "Store", locked)
    events = []
    _, h = _manager_run(tmp_path, ["sleep", "0.5"], events)
    assert h.done.wait(30)  # progress polls are skipped while locked; the end still reports
    (fin,) = [d for n, d in events if n == "run.finished"]
    assert fin["outcome"] == "error" and "locked" in fin["message"]
    assert _group_gone(h.proc.pid)
