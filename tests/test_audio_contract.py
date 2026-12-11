"""Client and worker halves of the audio contract, wired together.

The real client providers (``providers/runpod_audio.py``) talk through a fake RunPod transport to
the real worker handler (``workers/audio_handler.py``) running fake engines. Each half has its own
tests against a hand-written fake of the other; this one fails if the two drift apart.
No network, no GPU, no credentials.
"""
from __future__ import annotations

import json
import shutil

import pytest

from immersive_studio.core.brief import load_brief
from immersive_studio.render.runpod import RunPodError
from immersive_studio.workers.audio_handler import AudioWorker, handler

from conftest import FOREST
from test_audio_worker import MANIFEST, FakeClone, FakeDesign, FakeMusic
from test_remote_audio import _audio_committed, _pipeline, _rate

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


class RealWorkerEndpoint:
    """RunPod queue endpoint whose jobs are executed by the real audio handler (fake engines)."""

    def __init__(self, clone_kw: dict | None = None):
        self.log: list[tuple] = []
        factories = {"voice_design": lambda: FakeDesign(self.log),
                     "tts": lambda: FakeClone(self.log, **(clone_kw or {})),
                     "music": lambda: FakeMusic(self.log)}
        self.worker = AudioWorker(factories=factories, manifest=MANIFEST, free=lambda: None)
        self.jobs: dict[str, dict] = {}
        self.inputs: list[dict] = []

    def __call__(self, method, url, headers, body):
        if url.endswith("/run"):
            inp = json.loads(body)["input"]
            self.inputs.append(inp)
            jid = f"j{len(self.jobs)}"
            out = handler({"id": jid, "input": inp}, worker=self.worker)
            # the RunPod SDK turns a handler's {"error"} into a FAILED job with a top-level error
            if isinstance(out, dict) and "error" in out:
                self.jobs[jid] = {"id": jid, "status": "FAILED", "error": out["error"],
                                  "executionTime": 1000, "delayTime": 0}
            else:
                self.jobs[jid] = {"id": jid, "status": "COMPLETED", "output": out,
                                  "executionTime": 2000, "delayTime": 500}
            return {"id": jid, "status": "IN_QUEUE"}
        return self.jobs[url.rsplit("/", 1)[-1]]


def test_client_and_worker_agree_on_contract_1(tmp_path):
    srv = RealWorkerEndpoint()
    pipe = _pipeline(tmp_path, srv)
    res = pipe.run(load_brief(FOREST))
    assert res.report.passed, [i for i in res.report.issues if i.severity == "error"]
    assert [i["task"] for i in srv.inputs] == ["voice_design", "tts", "music"]
    # every request passed the worker's own validation and every job completed
    assert all(j["status"] == "COMPLETED" for j in srv.jobs.values())
    # the worker cloned from the reference the client sent back, then spoke every line once
    kinds = [e[0] for e in srv.log]
    assert kinds.count("design") == 1 and kinds.count("prompt") == 1 and kinds.count("music") == 1
    assert kinds.count("line") == len(srv.inputs[1]["lines"]) == 4
    voice_wavs = list((res.run_dir / "audio" / "voice-runpod.qwen3_tts").glob("*.wav"))
    assert len(voice_wavs) == 4
    for wav in voice_wavs:
        assert _rate(wav) == (48000, 2)
    assert _rate(next((res.run_dir / "audio" / "music-runpod.ace_step_music").glob("music-*.wav"))) == (48000, 2)
    assert _audio_committed(pipe, res.run_id) > 0
    assert len(pipe.store.billed(res.run_id)) == 3
    # secrets never reach the disk: not in the job ledgers, the cache, the store or the manifest
    leaks = [str(f) for f in tmp_path.rglob("*") if f.is_file() and b"test-key" in f.read_bytes()]
    assert not leaks, leaks


def test_worker_error_reaches_the_client_as_a_billed_failure(tmp_path):
    line = "C'e qualcuno?"
    srv = RealWorkerEndpoint(clone_kw={"fail_on": line})
    pipe = _pipeline(tmp_path, srv)
    with pytest.raises(RunPodError, match="CUDA out of memory"):
        pipe.run(load_brief(FOREST))
    run_id = pipe.store.q("SELECT id FROM runs ORDER BY created DESC")[0][0]
    # the designed voice and the failed tts job were both billed and both recorded, once each
    assert len(pipe.store.billed(run_id)) == 2
    assert not [r for r in pipe.costs.records(run_id) if r["status"] == "reserved"]
