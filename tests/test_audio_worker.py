"""RunPod audio worker handler (contract 1) with fake engines: no torch, no GPU, no network."""
from __future__ import annotations

import base64
import importlib.util
import json
import re
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import pytest

from immersive_studio.workers import audio_handler as ah
from immersive_studio.workers.audio_handler import AudioWorker, handler

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads((ROOT / "docker/audio-worker/models.json").read_text())


def _tone(seconds: float, sr: int = 24000, freq: float = 220.0, noise: bool = False) -> np.ndarray:
    t = np.arange(int(seconds * sr)) / sr
    if noise:
        return np.random.default_rng(0).uniform(-0.5, 0.5, t.size).astype(np.float32)
    return (0.3 * np.sin(2 * np.pi * freq * t)).astype(np.float32)


REF_B64 = base64.b64encode(ah.encode_flac(_tone(1.5), 24000)).decode()


class FakeDesign:
    def __init__(self, log):
        self.log = log

    def generate(self, text, language, instruct, seed):
        self.log.append(("design", text, language, instruct, seed))
        return _tone(1.0, freq=200 + seed % 100), 24000

    def close(self):
        self.log.append(("close", "voice_design"))


class FakeClone:
    def __init__(self, log, seconds=0.5, noise=False, fail_on=None):
        self.log, self.seconds, self.noise, self.fail_on = log, seconds, noise, fail_on

    def prompt(self, ref, sr, ref_text):
        self.log.append(("prompt", ref.size, sr, ref_text))
        return {"ref_text": ref_text}

    def generate(self, prompt, text, language, seed):
        self.log.append(("line", text, language, seed))
        if text == self.fail_on:
            raise RuntimeError("CUDA out of memory")
        # deterministic in (text, seed) only, like the real engine re-seeded per line
        return _tone(self.seconds, freq=100 + (len(text) * 7 + seed) % 400, noise=self.noise), 24000

    def close(self):
        self.log.append(("close", "tts"))


class FakeMusic:
    def __init__(self, log):
        self.log = log

    def generate(self, caption, duration_s, seed, steps, out_wav):
        self.log.append(("music", caption, duration_s, seed, steps))
        sr = 48000
        sig = (0.2 * np.sin(2 * np.pi * 330 * np.arange(int(duration_s * sr)) / sr) * 32767).astype("<i2")
        with wave.open(str(out_wav), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(sr)
            w.writeframes(np.repeat(sig, 2).tobytes())

    def close(self):
        self.log.append(("close", "music"))


def _worker(**clone_kw):
    log, freed = [], []
    factories = {"voice_design": lambda: FakeDesign(log), "tts": lambda: FakeClone(log, **clone_kw),
                 "music": lambda: FakeMusic(log)}
    w = AudioWorker(factories=factories, manifest=MANIFEST, free=lambda: freed.append(1))
    return w, log, freed


def _tts_job(lines=("Ciao.", "Benvenuti nel cosmo."), seed=7, **kw):
    return {"input": {"task": "tts", "contract": 1, "language": "it", "seed": seed,
                      "ref": {"b64": REF_B64, "text": "Testo di riferimento."},
                      "lines": [{"id": f"l{i}", "text": t} for i, t in enumerate(lines)], **kw}}


DESIGN = {"input": {"task": "voice_design", "contract": 1, "description": "voce calda", "language": "it",
                    "ref_text": "Benvenuti.", "seed": 3}}
MUSIC = {"input": {"task": "music", "contract": 1, "caption": "calm ambient", "duration_s": 10, "seed": 42,
                   "steps": 8}}


def _info_ok(info, task):
    assert info["contract"] == 1 and info["task"] == task
    model = MANIFEST["models"][task]
    assert info["model"] == model["repo"] and info["revision"] == model["revision"]
    assert info["compute_seconds"] >= 0 and isinstance(info["cold_load"], bool)
    assert "worker_version" in info


def test_voice_design_returns_one_flac(monkeypatch):
    monkeypatch.setenv(ah.VERSION_ENV, "abc123")
    w, log, _ = _worker()
    out = handler(DESIGN, worker=w)
    assert set(out) == {"audio", "info"}
    audio = out["audio"]
    assert audio["format"] == "flac" and audio["sample_rate"] == 24000
    data = base64.b64decode(audio["b64"])
    assert data[:4] == b"fLaC"
    sig = ah.decode_mono(data)
    assert abs(sig.size / 24000 - 1.0) < 0.05 and abs(float(np.abs(sig).max()) - ah.VOICE_PEAK) < 0.01
    _info_ok(out["info"], "voice_design")
    assert out["info"]["worker_version"] == "abc123" and out["info"]["cold_load"] is True
    assert log[0] == ("design", "Benvenuti.", "Italian", "voce calda", 3)


def test_tts_one_prompt_all_lines_seeded_per_line():
    w, log, _ = _worker()
    out = handler(_tts_job(), worker=w)
    assert set(out) == {"clips", "info"}
    assert list(out["clips"]) == ["l0", "l1"]
    for clip in out["clips"].values():
        assert clip["format"] == "flac" and base64.b64decode(clip["b64"])[:4] == b"fLaC"
    assert [e[0] for e in log] == ["prompt", "line", "line"]
    assert log[0][2] == ah.REF_SR and log[0][3] == "Testo di riferimento."
    assert all(e[3] == 7 and e[2] == "Italian" for e in log if e[0] == "line")
    _info_ok(out["info"], "tts")
    assert out["info"]["lines"] == 2
    # a line's audio does not depend on the other lines of the job (client caches per line)
    alone = handler(_tts_job(lines=("Benvenuti nel cosmo.",)), worker=w)
    assert alone["clips"]["l0"]["b64"] == out["clips"]["l1"]["b64"]


def test_music_returns_ogg_opus_within_cap():
    w, log, _ = _worker()
    out = handler(MUSIC, worker=w)
    assert set(out) == {"audio", "info"}
    assert out["audio"]["format"] == "ogg" and base64.b64decode(out["audio"]["b64"])[:4] == b"OggS"
    assert log == [("music", "calm ambient", 10, 42, 8)]
    _info_ok(out["info"], "music")
    assert out["info"]["code_revision"] == MANIFEST["models"]["music"]["code"]["revision"]
    assert out["info"]["bitrate_kbps"] == 128


def test_music_duration_rounds_up_and_bitrate_fits_longest_track():
    w, log, _ = _worker()
    job = {"input": {**MUSIC["input"], "duration_s": 10.2}}
    assert handler(job, worker=w)["audio"]["duration_s"] == 11
    assert log[-1][2] == 11
    # worst case: 600 s at the chosen bitrate, base64 and constrained-VBR margin included
    kbps = ah.music_kbps(ah.MUSIC_MAX_S)
    assert kbps >= ah.MUSIC_KBPS_MIN
    assert ah.MUSIC_MAX_S * kbps * 1000 / 8 * 1.05 * 4 / 3 < ah.MAX_OUTPUT_BYTES


@pytest.mark.parametrize("patch, msg", [
    ({"contract": 2}, "contract mismatch"),
    ({"contract": None}, "contract mismatch"),
    ({"contract": True}, "contract mismatch"),
    ({"task": "sing"}, "unknown task"),
    ({"task": None}, "unknown task"),
    ({"task": "sing_v2", "contract": 2}, "contract mismatch"),  # newer client, older image
])
def test_bad_task_or_contract_rejected_before_any_model(patch, msg):
    w, log, _ = _worker()
    for job in (DESIGN, _tts_job(), MUSIC):
        out = handler({"input": {**job["input"], **patch}}, worker=w)
        assert set(out) == {"error"} and msg in out["error"]
    assert log == [] and w.loads == {}


@pytest.mark.parametrize("job, msg", [
    ({"input": {**MUSIC["input"], "duration_s": 5}}, "duration_s"),
    ({"input": {**MUSIC["input"], "duration_s": float("nan")}}, "duration_s"),
    ({"input": {**MUSIC["input"], "steps": 0}}, "steps"),
    ({"input": {**MUSIC["input"], "seed": -1}}, "seed"),
    ({"input": {**MUSIC["input"], "seed": 1.5}}, "seed"),
    ({"input": {**DESIGN["input"], "language": "xx"}}, "unsupported language"),
    ({"input": {**DESIGN["input"], "description": ""}}, "description"),
    (_tts_job(lines=()), "lines"),
    ({"input": {**_tts_job()["input"], "lines": [{"id": "x", "text": "a"}] * 2}}, "duplicate line id"),
    ({"input": {**_tts_job()["input"], "ref": {"b64": "not base64!", "text": "t"}}}, "base64"),
    ({"input": {**_tts_job()["input"], "ref": {"b64": base64.b64encode(b"garbage").decode(), "text": "t"}}},
     "decodable audio"),
    ({"input": "nope"}, "object"),
    ({}, "object"),
])
def test_invalid_input_is_an_error_without_loading(job, msg):
    w, log, _ = _worker()
    out = handler(job, worker=w)
    assert set(out) == {"error"} and msg in out["error"], out
    assert w.loads == {}


def test_tts_over_cap_fails_and_stops_generating(monkeypatch):
    monkeypatch.setattr(ah, "MAX_OUTPUT_BYTES", 300_000)
    w, log, _ = _worker(seconds=2.0, noise=True)  # noise compresses badly: ~140 KB of base64 FLAC per line
    out = handler(_tts_job(lines=[f"riga {i}" for i in range(10)]), worker=w)
    assert set(out) == {"error"}
    assert "exceeds the 300000-byte cap" in out["error"] and "split" in out["error"]
    assert sum(e[0] == "line" for e in log) == 3  # stopped as soon as the cap was crossed
    assert w.loads == {"tts": 1}
    assert handler(_tts_job(lines=("una",)), worker=w).get("clips")  # the warm model is still usable


def test_music_over_cap_is_an_error(monkeypatch):
    monkeypatch.setattr(ah, "MAX_OUTPUT_BYTES", 10_000)
    w, _, _ = _worker()
    out = handler(MUSIC, worker=w)
    assert set(out) == {"error"} and "cap" in out["error"]


def test_models_stay_warm_and_switching_frees_the_other():
    w, log, freed = _worker()
    handler(_tts_job(), worker=w)
    second = handler(_tts_job(), worker=w)
    assert w.loads == {"tts": 1} and second["info"]["cold_load"] is False and freed == []
    handler(MUSIC, worker=w)
    assert ("close", "tts") in log and freed == [1] and w.loads == {"tts": 1, "music": 1}
    handler(MUSIC, worker=w)
    assert w.loads["music"] == 1
    handler(_tts_job(), worker=w)
    assert ("close", "music") in log and w.loads == {"tts": 2, "music": 1} and len(freed) == 2


def test_engine_failure_is_an_error_and_drops_the_model():
    w, log, freed = _worker(fail_on="boom")
    out = handler(_tts_job(lines=("ok", "boom")), worker=w)
    assert out == {"error": "RuntimeError: CUDA out of memory"}
    assert ("close", "tts") in log and freed == [1]
    assert handler(_tts_job(), worker=w)["info"]["cold_load"] is True


def test_factory_failure_is_an_error():
    def broken():
        raise RuntimeError("Qwen3-TTS weights not found at /opt/models/x")
    w = AudioWorker(factories={"voice_design": broken}, manifest=MANIFEST, free=lambda: None)
    out = handler(DESIGN, worker=w)
    assert out == {"error": "RuntimeError: Qwen3-TTS weights not found at /opt/models/x"}


def test_missing_manifest_is_an_error(monkeypatch, tmp_path):
    monkeypatch.setenv(ah.MANIFEST_ENV, str(tmp_path / "nope.json"))
    out = handler(DESIGN, worker=AudioWorker(factories={"voice_design": lambda: FakeDesign([])}))
    assert "error" in out and "manifest" in out["error"]


def test_handler_import_is_light():
    code = ("import sys, immersive_studio.workers.audio_handler, immersive_studio.workers.audio_engines\n"
            "bad = [m for m in ('torch', 'qwen_tts', 'runpod', 'soundfile', 'acestep') if m in sys.modules]\n"
            "assert not bad, bad")
    subprocess.run([sys.executable, "-c", code], check=True, cwd=ROOT)


def test_languages_match_the_local_provider():
    from immersive_studio.providers.local import Qwen3TTS
    assert ah.LANGUAGES == Qwen3TTS.LANGUAGES


def test_model_manifest_pins_commercial_models():
    models = MANIFEST["models"]
    assert set(models) == set(ah.TASKS)
    for task, m in models.items():
        assert re.fullmatch(r"[0-9a-f]{40}", m["revision"]), task
        assert m["license"] in {"Apache-2.0", "MIT"}, task
        assert m["url"] == f"https://huggingface.co/{m['repo']}" and m["path"].startswith("/opt/")
    code = models["music"]["code"]
    assert re.fullmatch(r"[0-9a-f]{40}", code["revision"]) and code["license"] == "MIT"
    dockerfile = (ROOT / "docker/audio-worker/Dockerfile").read_text()
    assert f"ACE_STEP_COMMIT={code['revision']}" in dockerfile  # the code baked is the code declared
    for task in ("voice_design", "tts"):  # the build-time weight check looks where the worker loads
        assert models[task]["path"] in dockerfile, task
    assert models["music"]["path"] in dockerfile
    reqs = (ROOT / "docker/audio-worker/requirements-tts.txt").read_text()
    for name, pkg in MANIFEST["packages"].items():
        assert f"\n{name}=={pkg['version']} " in reqs, name


def test_ace_step_server_checks_baked_checkpoints(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "ace_step_server", ROOT / "src/immersive_studio/workers/ace_step_server.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # stdlib-only at import: runs in ACE-Step's own env
    assert mod.missing_components(tmp_path) == list(mod.REQUIRED)
    for c in mod.REQUIRED:
        (tmp_path / c).mkdir()
        (tmp_path / c / ("diffusion_pytorch_model.safetensors" if c == "vae" else "model.safetensors")).touch()
    assert mod.missing_components(tmp_path) == []
    assert set(MANIFEST["models"]["music"]["allow_patterns"]) == {f"{c}/*" for c in mod.REQUIRED}
