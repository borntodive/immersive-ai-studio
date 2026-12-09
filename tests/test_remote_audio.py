"""Paid remote voice (Qwen3-TTS) and music (ACE-Step) on RunPod: spend rules of PRD "T3 – progetto".

The audio endpoint is simulated by ``FakeAudio`` (fake ``http`` transport, job contract 1): no real
API call, no credentials. ffmpeg encodes the fake FLAC/Opus outputs and decodes them like real ones.
"""
from __future__ import annotations

import base64
import json
import subprocess
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import yaml

from immersive_studio.core.brief import load_brief, production_from_dict
from immersive_studio.core.costs import BudgetExceeded, CostGuard, CostPolicy
from immersive_studio.core.pipeline import Pipeline, PipelineBlocked
from immersive_studio.core.store import Store
from immersive_studio.providers.runpod_audio import AudioCostModel, RunPodAceStepMusic, RunPodQwen3TTS
from immersive_studio.render.base import BlenderBackend, PreviewBackend
from immersive_studio.render.runpod import RunPodBackend, RunPodError

from conftest import FOREST, make_config
from test_paid_job_safety import FakeServer as FakeRender

PRICE = 0.001  # EUR per billed second of audio in these tests
S_PER_WORD = 0.4
DEAD_PROXY = {"HTTPS_PROXY": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9", "NO_PROXY": ""}


class Crash(BaseException):
    """The local process dying (not an Exception: nothing may swallow it)."""


def _encode(seconds: float, channels: int, codec: list[str]) -> bytes:
    rate = 24000
    t = np.arange(int(seconds * rate)) / rate
    sig = (0.3 * np.sin(2 * np.pi * 220 * t) * 32767).astype("<i2")
    pcm = np.repeat(sig[:, None], channels, axis=1).tobytes()
    r = subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "s16le", "-ar", str(rate), "-ac", str(channels),
                        "-i", "pipe:0", *codec, "pipe:1"], input=pcm, capture_output=True, check=True)
    return r.stdout


def _flac(seconds: float) -> dict:
    return {"format": "flac", "b64": base64.b64encode(_encode(seconds, 1, ["-f", "flac"])).decode()}


class FakeAudio:
    """RunPod audio endpoint state (survives the simulated death of the local process)."""

    def __init__(self, exec_ms: int = 3000):
        self.calls: list[tuple[str, str]] = []
        self.jobs: dict[str, dict] = {}
        self.exec_ms = exec_ms
        self.fail_tasks: set[str] = set()  # next job of these tasks fails remotely (billed)
        self.crash_task: str | None = None  # first poll of the next job of this task kills the client

    def __call__(self, method, url, headers, body):
        assert headers["authorization"] == "Bearer test-key"
        assert "/v2/aud/" in url, url
        self.calls.append((method, url))
        if url.endswith("/run"):
            inp = json.loads(body)["input"]
            assert inp["contract"] == 1
            jid = f"a{len(self.jobs)}"
            self.jobs[jid] = {"inp": inp, "polls": 0, "fail": inp["task"] in self.fail_tasks}
            self.fail_tasks.discard(inp["task"])
            return {"id": jid, "status": "IN_QUEUE"}
        jid = url.rsplit("/", 1)[-1]
        job = self.jobs[jid]
        job["polls"] += 1
        task = job["inp"]["task"]
        if self.crash_task == task:
            self.crash_task = None
            raise Crash()
        if job["polls"] < 2:
            return {"id": jid, "status": "IN_PROGRESS"}
        if job["fail"]:
            job["billed_ms"] = 2000
            return {"id": jid, "status": "FAILED", "error": "cuda oom", "executionTime": 1500, "delayTime": 500}
        job["billed_ms"] = self.exec_ms + 500
        info = {"model": "fake", "revision": "0", "seconds": self.exec_ms / 1000, "contract": 1}
        inp = job["inp"]
        if task == "voice_design":
            out = {"audio": _flac(3.0), "info": info}
        elif task == "tts":
            assert inp["ref"]["text"] and base64.b64decode(inp["ref"]["b64"])
            out = {"clips": {ln["id"]: _flac(S_PER_WORD * len(ln["text"].split())) for ln in inp["lines"]},
                   "info": info}
        else:
            ogg = _encode(float(inp["duration_s"]), 2, ["-c:a", "libopus", "-f", "ogg"])
            out = {"audio": {"format": "ogg", "b64": base64.b64encode(ogg).decode()}, "info": info}
        return {"id": jid, "status": "COMPLETED", "executionTime": self.exec_ms, "delayTime": 500, "output": out}

    def runs(self, task: str | None = None) -> list[dict]:
        return [j["inp"] for j in self.jobs.values() if task is None or j["inp"]["task"] == task]

    def billed_eur(self) -> float:
        return round(sum(j.get("billed_ms", 0) for j in self.jobs.values()) / 1000.0 * PRICE, 4)


def _providers(srv, workdir: Path):
    kw = dict(endpoint_id="aud", api_key="test-key", http=srv, sleep=lambda s: None, poll_s=0,
              cost=AudioCostModel(price_eur_per_s=PRICE))
    out = (RunPodQwen3TTS(**kw), RunPodAceStepMusic(**kw))
    for p in out:
        p.set_cache_dir(workdir / "cache" / "audio")
    return out


def _pipeline(workdir: Path, srv, render_backends=None, **cfg) -> Pipeline:
    pipe = Pipeline(make_config(workdir, **{"deliveries": ["flat_2d"], "allow_paid": True, **cfg}),
                    render_backends=render_backends)
    for p in _providers(srv, workdir):
        pipe.hub.register(p)  # replaces the unconfigured default instances (same ids)
    return pipe


def _audio_committed(pipe, run_id) -> float:
    return round(sum(r["actual"] for r in pipe.costs.records(run_id)
                     if r["status"] == "committed" and r["capability"] in ("tts", "music")), 4)


def _run_id(pipe) -> str:
    return pipe.store.q("SELECT id FROM runs ORDER BY created DESC")[0][0]


def _rate(path) -> tuple[int, int]:
    with wave.open(str(path), "rb") as w:
        return w.getframerate(), w.getsampwidth()


def _forest_with(text_from: str, text_to: str):
    data = yaml.safe_load(FOREST.read_text())
    for sc in data["scenes"]:
        for n in sc.get("narration", []):
            if n["text"] == text_from:
                n["text"] = text_to
    return production_from_dict(data)


# --------------------------------------------------------------------------- pipeline
def test_paid_voice_and_music_through_the_pipeline(tmp_path):
    srv = FakeAudio()
    pipe = _pipeline(tmp_path, srv)
    res = pipe.run(load_brief(FOREST))
    assert res.report.passed, [i for i in res.report.issues if i.severity == "error"]
    # one designed voice, ONE tts job with every line (narration + dialogue), one music job
    assert [j["task"] for j in srv.runs()] == ["voice_design", "tts", "music"]
    (tts,) = srv.runs("tts")
    assert len(tts["lines"]) == 4 and {ln["text"] for ln in tts["lines"]} >= {"C'e qualcuno?"}
    assert base64.b64decode(tts["ref"]["b64"]) == _ref_bytes(tmp_path)  # the designed clip, sent back verbatim
    assert tts["language"] == "it" and tts["seed"] == 7
    providers = {e["capability"]: e["provider"] for e in res.manifest["providers"] if e["capability"] != "llm"}
    assert providers == {"tts": "runpod.qwen3_tts", "music": "runpod.ace_step_music"}
    for wav in (res.run_dir / "audio" / "voice").glob("*.wav"):
        assert _rate(wav) == (48000, 2)
    assert _rate(next((res.run_dir / "audio" / "music").glob("music-*.wav"))) == (48000, 2)
    # settled by remote job id: what RunPod billed, nothing reserved, each job once
    assert _audio_committed(pipe, res.run_id) == pytest.approx(srv.billed_eur())
    assert not [r for r in pipe.costs.records(res.run_id) if r["status"] == "reserved"]
    assert sorted(b["id"] for b in pipe.store.billed(res.run_id)) == ["aud/a0", "aud/a1", "aud/a2"]
    # the same brief again: everything comes from the cache, nothing is submitted or paid
    n = len(srv.calls)
    again = _pipeline(tmp_path, srv).run(load_brief(FOREST))
    assert len(srv.calls) == n and again.report.passed


def _ref_bytes(workdir: Path) -> bytes:
    (ref,) = (workdir / "cache" / "audio" / "ref").glob("*.flac")
    return ref.read_bytes()


def test_changed_line_repays_only_that_line(tmp_path):
    srv = FakeAudio()
    _pipeline(tmp_path, srv).run(load_brief(FOREST))
    n_jobs = len(srv.jobs)
    # same word count: scene timing and therefore the music stay identical
    prod = _forest_with("Lumo segue la luce della sua lanterna.", "Lumo segue la luce della sua candela.")
    pipe = _pipeline(tmp_path, srv)
    res = pipe.run(prod)
    assert res.report.passed
    new = [j["inp"] for jid, j in srv.jobs.items() if int(jid[1:]) >= n_jobs]
    assert [j["task"] for j in new] == ["tts"]
    assert [ln["text"] for ln in new[0]["lines"]] == ["Lumo segue la luce della sua candela."]
    assert _audio_committed(pipe, res.run_id) == pytest.approx(3.5 * PRICE)  # only that job


def test_crash_after_submit_resumes_and_pays_once(tmp_path):
    srv = FakeAudio()
    srv.crash_task = "tts"  # dies while waiting for the tts job
    pipe = _pipeline(tmp_path, srv)
    with pytest.raises(Crash):
        pipe.run(load_brief(FOREST))
    run_id = _run_id(pipe)
    ledger = json.loads((tmp_path / "cache" / "audio" / "runpod_jobs.json").read_text())
    assert sorted(j["id"] for c in ledger["chunks"].values() for j in c["jobs"]) == ["a0", "a1"]  # saved pre-poll
    assert [r["status"] for r in pipe.costs.records(run_id) if r["capability"] == "tts"] == ["reserved"]
    res = _pipeline(tmp_path, srv).run(load_brief(FOREST))
    assert res.report.passed and res.run_id == run_id
    assert [j["task"] for j in srv.runs()] == ["voice_design", "tts", "music"]  # re-attached, not re-paid
    assert _audio_committed(pipe, run_id) == pytest.approx(srv.billed_eur())
    assert not [r for r in pipe.costs.records(run_id) if r["status"] == "reserved"]


def test_failed_job_with_billed_time_is_recorded_and_not_retried(tmp_path):
    srv = FakeAudio()
    srv.fail_tasks = {"tts"}
    pipe = _pipeline(tmp_path, srv)
    with pytest.raises(RunPodError, match="cuda oom"):
        pipe.run(load_brief(FOREST))
    run_id = _run_id(pipe)
    assert [j["task"] for j in srv.runs()] == ["voice_design", "tts"]  # one attempt per approval
    assert _audio_committed(pipe, run_id) == pytest.approx(srv.billed_eur()) == pytest.approx((3.5 + 2.0) * PRICE)
    # a new explicit run pays for the missing lines once more (the voice reference is reused)
    res = _pipeline(tmp_path, srv).run(load_brief(FOREST))
    assert res.report.passed
    assert [j["task"] for j in srv.runs()] == ["voice_design", "tts", "tts", "music"]
    assert _audio_committed(pipe, run_id) == pytest.approx(srv.billed_eur())


def test_estimate_with_paid_audio_never_calls_the_endpoint(tmp_path):
    srv = FakeAudio()
    pipe = _pipeline(tmp_path, srv, allow_paid=False)
    est = pipe.estimate(load_brief(FOREST))
    assert srv.calls == []
    b = est["breakdown"]
    assert b["voice"]["paid"] and b["voice"]["eur"] > 0 and b["voice"]["lines_missing"] == 4
    assert b["music"]["paid"] and b["music"]["eur"] > 0 and b["render"]["paid"] is False
    assert est["paid"] is True and est["audio_uncalibrated"] is True
    assert est["total_eur"] == pytest.approx(b["voice"]["eur"] + b["music"]["eur"] + b["render"]["eur"])
    assert est["deliveries"]["flat_2d"]["eur"] == 0.0  # existing keys still there
    assert not [r for r in pipe.costs.records(pipe.run_id(load_brief(FOREST)) + "-estimate")
                if r["provider"].startswith("runpod")]  # no paid reservation at all
    # after a paid run the estimate uses the cached clips and track: nothing left to pay
    _pipeline(tmp_path, srv).run(load_brief(FOREST))
    n = len(srv.calls)
    est = _pipeline(tmp_path, srv, allow_paid=False).estimate(load_brief(FOREST))
    assert len(srv.calls) == n
    assert est["breakdown"]["voice"]["lines_cached"] == 4 and est["breakdown"]["voice"]["eur"] == 0.0
    assert est["breakdown"]["music"]["cached"] and est["total_eur"] == 0.0


def test_paid_audio_without_approval_stops_instead_of_falling_back(tmp_path):
    srv = FakeAudio()
    pipe = _pipeline(tmp_path, srv, allow_paid=False)
    with pytest.raises(PipelineBlocked, match="voice and music provider is paid"):
        pipe.run(load_brief(FOREST))
    assert srv.calls == [] and not list((tmp_path / "runs").rglob("*.wav"))
    assert pipe.paid_components(load_brief(FOREST)) == ["voice", "music"]


def test_unconfigured_endpoint_keeps_the_free_engines(tmp_path):
    pipe = Pipeline(make_config(tmp_path, deliveries=["flat_2d"]))
    assert not pipe.paid_components(load_brief(FOREST))
    est = pipe.estimate(load_brief(FOREST))
    assert est["paid"] is False and est["total_eur"] == 0.0 and est["audio_uncalibrated"] is False


# --------------------------------------------------------------------------- approved cap
def test_cost_guard_caps_the_run_across_attempts(tmp_path):
    store = Store(tmp_path / "s.db")
    g1 = CostGuard(store, CostPolicy(allow_paid=True, approved_run_eur=1.0))
    rid = g1.authorize(run_id="r", production_id="p", production_budget=10, provider="x", capability="tts",
                       estimate_eur=0.7, paid=True)
    g1.commit(rid, 0.6)
    g2 = CostGuard(store, CostPolicy(allow_paid=True, approved_run_eur=1.0))  # a resumed attempt
    with pytest.raises(BudgetExceeded, match="approved total"):
        g2.authorize(run_id="r", production_id="p", production_budget=10, provider="y", capability="render",
                     estimate_eur=0.5, paid=True)
    g2.authorize(run_id="r", production_id="p", production_budget=10, provider="y", capability="render",
                 estimate_eur=0.4, paid=True)
    g2.authorize(run_id="other", production_id="p", production_budget=10, provider="y", capability="render",
                 estimate_eur=0.9, paid=True)  # another run id has its own cap


def _paid_render(render_http):
    return {"preview_raycast": PreviewBackend(), "blender": BlenderBackend(),
            "runpod": RunPodBackend(endpoint_id="ep", api_key="test-key", price_eur_per_s=0.01, http=render_http,
                                    poll_s=0, sleep=lambda s: None, chunk_frames=6)}


def test_approved_cap_stops_before_render_and_keeps_the_paid_voice(tmp_path):
    srv, render = FakeAudio(), FakeRender()
    cfg = dict(quality="draft", gpu="runpod")
    est = _pipeline(tmp_path, srv, _paid_render(render), allow_paid=False, **cfg).estimate(load_brief(FOREST))
    b = est["breakdown"]
    assert b["render"]["paid"] and b["render"]["eur"] > 0
    cap = b["voice"]["eur"] + 0.1 * (b["music"]["eur"] + b["render"]["eur"])  # voice fits, the rest does not
    pipe = _pipeline(tmp_path, srv, _paid_render(render), approved_total_eur=cap, **cfg)
    with pytest.raises(PipelineBlocked, match="approved total"):
        pipe.run(load_brief(FOREST))
    assert [j["task"] for j in srv.runs()] == ["voice_design", "tts"]  # stopped before music
    assert render.calls == []  # and before any render job
    run_id = _run_id(pipe)
    assert len(list((tmp_path / "cache" / "audio" / "tts").glob("*.wav"))) == 4  # paid voice kept
    assert pipe.costs.spent_run(run_id) == pytest.approx(srv.billed_eur())

    # a new approval of the fresh estimate (voice now cached) on top of what was spent: it runs
    est2 = _pipeline(tmp_path, srv, _paid_render(render), allow_paid=False, **cfg).estimate(load_brief(FOREST))
    assert est2["breakdown"]["voice"]["eur"] == 0.0
    assert est2["run_spent_eur"] == pytest.approx(srv.billed_eur())
    cap2 = est2["run_spent_eur"] + est2["total_eur"] * 1.01 + 0.01
    res = _pipeline(tmp_path, srv, _paid_render(render), approved_total_eur=cap2, **cfg).run(load_brief(FOREST))
    assert res.report.passed and res.run_id == run_id
    assert [j["task"] for j in srv.runs()] == ["voice_design", "tts", "music"]
    assert pipe.costs.spent_run(run_id) <= cap2 + 1e-9


# --------------------------------------------------------------------------- bridge
def test_bridge_passes_the_approved_amount_as_run_cap(tmp_path, monkeypatch):
    from immersive_studio.cloud import runpod_admin
    from immersive_studio.serve.server import Server
    for k, v in {"IAS_RUNPOD_AUDIO_ENDPOINT": "aud", "RUNPOD_API_KEY": "test-key-not-real",
                 "IAS_DISABLE_QWEN_TTS": "1", **DEAD_PROXY}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(runpod_admin.RunPodAdmin, "month_spend_usd", lambda self: 0.0)
    server = Server(SimpleNamespace(send=lambda obj: True, close=lambda: None), tmp_path / "studio")
    started = {}

    def fake_start(**kw):
        started.update(kw)
        return SimpleNamespace(proc=SimpleNamespace(pid=1))
    monkeypatch.setattr(server.runs, "start", fake_start)
    run = {"brief": str(FOREST), "scale": 0.1, "fps": 2, "aa": 1, "deliveries": ["flat_2d"]}
    est = server.estimate(run)
    assert est["breakdown"]["voice"]["paid"] and est["breakdown"]["render"]["paid"] is False
    res = server.run_start({**run, "approval": {"approved_total_eur": est["total_eur"]}})
    assert res["paid"] is True
    cfg = started["config"]
    assert cfg["allow_paid"] is True and started["paid"] is True
    assert cfg["approved_total_eur"] == pytest.approx(est["total_eur"] * 1.01 + 0.01)
    server.pool.shutdown(wait=True)


def test_bridge_gate_fires_for_paid_audio_with_free_render(tmp_path):
    from test_serve import FAST_RUN, Serve
    s = Serve(tmp_path, extra_env={"IAS_RUNPOD_AUDIO_ENDPOINT": "aud", "RUNPOD_API_KEY": "test-key-not-real",
                                   **DEAD_PROXY})
    try:
        assert "audio.runpod" in s.call("hello")["result"]["capabilities"]
        err = s.call("run.start", FAST_RUN)["error"]
        assert err["code"] == "approval_required"
        assert err["data"]["components"] == ["voice", "music"] and err["data"]["backend"] == "preview_raycast"
        assert not (s.workdir / "runs").exists()  # refused before estimating or calling anything
        est = s.call("estimate", FAST_RUN)["result"]  # no network: the proxy is dead, a call would fail
        b = est["breakdown"]
        assert est["paid"] and b["voice"]["paid"] and b["music"]["paid"] and not b["render"]["paid"]
        assert est["total_eur"] == pytest.approx(b["voice"]["eur"] + b["music"]["eur"]) and est["total_eur"] > 0
        assert est["audio_uncalibrated"] is True
        err = s.call("run.start", {**FAST_RUN, "approval": {"approved_total_eur": 0.0}})["error"]
        assert err["code"] == "approval_exceeded"
        assert s.close() == 0  # every line on stdout matched the 1.1.0 schema
    finally:
        if s.proc.poll() is None:
            s.proc.kill()
