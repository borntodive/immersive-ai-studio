"""Switching ``audio`` (local <-> runpod) on the SAME run id (bridge 1.3.0, app Audio picker).

A paid run keeps its run id whatever the audio choice, so both engines' clips live in one run dir.
Proven here, with fake RunPod transports only (no network, fake key):

- the paid clips just paid for reach the mix, the delivered video and the manifest;
- no cached stage ever points at a file holding the other engine's audio;
- clips already paid for are reused from the audio cache: switching back costs 0 and submits nothing.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

from immersive_studio.core.brief import load_brief
from immersive_studio.core.pipeline import Pipeline
from immersive_studio.core.store import file_sha256

from conftest import FOREST, make_config
from test_paid_job_safety import FakeServer as FakeRender
from test_remote_audio import FakeAudio, _audio_committed, _paid_render, _pipeline

CFG = dict(quality="draft", gpu="runpod", allow_paid=True)  # paid render (fake): the paid run id


def _leg(tmp_path: Path, srv, render, audio: str):
    if audio == "runpod":
        pipe = _pipeline(tmp_path, srv, _paid_render(render), audio="runpod", **CFG)
    else:
        pipe = Pipeline(make_config(tmp_path, deliveries=["flat_2d"], audio="local", **CFG),
                        render_backends=_paid_render(render))
    res = pipe.run(load_brief(FOREST))
    assert res.report.passed, [i for i in res.report.issues if i.severity == "error"]
    return pipe, res


def _audio_stages(pipe, run_id) -> dict[str, dict]:
    rows = pipe.store.q("SELECT stage, output FROM stages WHERE run_id=? AND status='done' "
                        "AND (stage LIKE 'tts:%' OR stage IN ('music', 'mix'))", (run_id,))
    return {r[0]: json.loads(r[1]) for r in rows}


def _paid_clip_shas(tmp_path: Path) -> set[str]:
    return {file_sha256(p) for p in (tmp_path / "cache" / "audio" / "tts").glob("*.wav")}


def _muxed_audio(mp4: str) -> str:
    """Digest of the audio stream inside the delivered video (container timestamps excluded)."""
    pcm = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", mp4, "-map", "0:a", "-f", "s16le", "pipe:1"],
                         capture_output=True, check=True).stdout
    assert pcm
    return hashlib.sha256(pcm).hexdigest()


def _computed(res) -> set[str]:
    return {name for name, status in res.manifest["stages"] if status == "computed"}


def _snapshot(pipe, res) -> dict:
    st = _audio_stages(pipe, res.run_id)
    export = res.manifest["exports"]["flat_2d"]
    return {"tts": {k: v["sha256"] for k, v in st.items() if k.startswith("tts:")},
            "tts_paths": {k: v["path"] for k, v in st.items() if k.startswith("tts:")},
            "music": st["music"]["sha256"], "master": file_sha256(st["mix"]["master"]),
            "manifest_master": res.manifest["audio"]["master"], "export": export["sha256"],
            "export_file": file_sha256(export["path"]), "muxed": _muxed_audio(export["path"]),
            "providers": {e["capability"]: e["provider"] for e in res.manifest["providers"]
                          if e["capability"] in ("tts", "music")}}


def _assert_consistent(pipe, tmp_path: Path) -> None:
    """Every cached audio stage of the workdir still holds what its stage made (engine and content)."""
    rows = pipe.store.q("SELECT stage, output FROM stage_cache WHERE stage LIKE 'tts:%' OR stage IN ('music', 'mix')")
    assert rows
    for stage, raw in rows:
        out = json.loads(raw)
        if stage == "mix":
            continue  # one master per run dir: checked by sha on reuse (_mix_ok), re-mixed when stale
        assert file_sha256(out["path"]) == out["sha256"], (stage, out["path"])
        engine_dir = Path(out["path"]).parent.name
        paid = engine_dir.endswith(("runpod.qwen3_tts", "runpod.ace_step_music"))
        if stage.startswith("tts:"):
            assert (out["sha256"] in _paid_clip_shas(tmp_path)) == paid, (stage, engine_dir)


def _assert_delivered(snap: dict, res) -> None:
    """The master of the mix is the one muxed into the export and recorded by the manifest."""
    assert snap["manifest_master"] == snap["master"]
    assert snap["export_file"] == snap["export"]
    assert Path(res.manifest["exports"]["flat_2d"]["path"]).is_file()


def test_audio_local_then_runpod_on_the_same_run_uses_the_paid_voice_downstream(tmp_path):
    srv, render = FakeAudio(), FakeRender()
    pipe1, r1 = _leg(tmp_path, srv, render, "local")
    s1 = _snapshot(pipe1, r1)
    assert srv.calls == [] and s1["providers"]["tts"].startswith("local.")
    assert all("/voice-local." in p for p in s1["tts_paths"].values())

    pipe2, r2 = _leg(tmp_path, srv, render, "runpod")
    s2 = _snapshot(pipe2, r2)
    assert r2.run_id == r1.run_id  # same paid run, audio is not in the fingerprint
    assert [j["task"] for j in srv.runs()] == ["voice_design", "tts", "music"]
    assert s2["providers"] == {"tts": "runpod.qwen3_tts", "music": "runpod.ace_step_music"}
    # every voice stage of this run now holds the clip RunPod made (the one billed), not the local one
    assert set(s2["tts"]) == set(s1["tts"]) and set(s2["tts"].values()) == _paid_clip_shas(tmp_path)
    assert all("/voice-runpod.qwen3_tts/" in p for p in s2["tts_paths"].values())
    assert not set(s2["tts"].values()) & set(s1["tts"].values())
    assert s2["music"] != s1["music"]
    # ... and it is what was mixed, muxed and delivered: new master, new export, manifest agrees
    assert {"mix", "music", *s2["tts"]} <= _computed(r2)
    assert s2["master"] != s1["master"] and s2["muxed"] != s1["muxed"] and s2["export"] != s1["export"]
    _assert_delivered(s2, r2)
    assert _audio_committed(pipe2, r2.run_id) == srv.billed_eur() > 0
    _assert_consistent(pipe2, tmp_path)

    # back to local: the local clips come from cache, the master is the local one again, nothing paid
    calls, audio_paid, renders = len(srv.calls), srv.billed_eur(), render.runs()
    pipe3, r3 = _leg(tmp_path, srv, render, "local")
    s3 = _snapshot(pipe3, r3)
    assert len(srv.calls) == calls and srv.billed_eur() == audio_paid
    assert s3["tts"] == s1["tts"] and s3["music"] == s1["music"]
    assert s3["master"] == s1["master"] and s3["muxed"] == s1["muxed"]  # stale master.wav re-mixed
    assert "mix" in _computed(r3) and not {"music", *s3["tts"]} & _computed(r3)
    assert render.runs() == renders  # same voice length as leg 1: its paid frames are reused
    _assert_delivered(s3, r3)
    _assert_consistent(pipe3, tmp_path)


def test_audio_runpod_then_local_then_runpod_reuses_the_paid_clips_for_free(tmp_path):
    srv, render = FakeAudio(), FakeRender()
    pipe1, r1 = _leg(tmp_path, srv, render, "runpod")
    s1 = _snapshot(pipe1, r1)
    paid_runs, paid_eur = len(srv.runs()), srv.billed_eur()
    assert paid_runs == 3 and set(s1["tts"].values()) == _paid_clip_shas(tmp_path)

    pipe2, r2 = _leg(tmp_path, srv, render, "local")
    s2 = _snapshot(pipe2, r2)
    assert r2.run_id == r1.run_id and len(srv.runs()) == paid_runs
    assert s2["providers"]["tts"].startswith("local.") and s2["providers"]["music"].startswith("local.")
    # the local stages hold local audio: no paid clip behind a local key, and the output is the local voice
    assert not set(s2["tts"].values()) & _paid_clip_shas(tmp_path)
    assert all("/voice-local." in p for p in s2["tts_paths"].values())
    assert s2["master"] != s1["master"] and s2["muxed"] != s1["muxed"]
    _assert_delivered(s2, r2)
    _assert_consistent(pipe2, tmp_path)
    # the paid clips are still in their own folder, untouched
    assert {file_sha256(p) for p in s1["tts_paths"].values()} == set(s1["tts"].values())

    # back to runpod: nothing submitted, nothing billed, the paid voice is delivered again
    audio_spent = _audio_committed(pipe2, r2.run_id)
    spent = pipe2.costs.spent_run(r2.run_id)
    renders = render.runs()
    pipe3, r3 = _leg(tmp_path, srv, render, "runpod")
    s3 = _snapshot(pipe3, r3)
    assert len(srv.runs()) == paid_runs and srv.billed_eur() == paid_eur
    assert _audio_committed(pipe3, r3.run_id) == audio_spent == paid_eur
    assert render.runs() == renders  # same voice as leg 1: its paid frames are reused
    assert pipe3.costs.spent_run(r3.run_id) == spent  # this leg cost 0
    assert s3["tts"] == s1["tts"] and s3["music"] == s1["music"]
    assert s3["master"] == s1["master"] and s3["muxed"] == s1["muxed"]
    assert all("/voice-runpod.qwen3_tts/" in p for p in s3["tts_paths"].values())
    _assert_delivered(s3, r3)
    _assert_consistent(pipe3, tmp_path)


def test_a_cached_clip_whose_file_changed_is_made_again(tmp_path):
    """A stage entry is reused only while its file still holds what the stage made."""
    srv, render = FakeAudio(), FakeRender()
    pipe1, r1 = _leg(tmp_path, srv, render, "local")
    s1 = _snapshot(pipe1, r1)
    stage, path = sorted(s1["tts_paths"].items())[0]
    Path(path).write_bytes(Path(path).read_bytes()[:-2] + b"\x01\x01")  # someone else's bytes
    pipe2, r2 = _leg(tmp_path, srv, render, "local")
    assert stage in _computed(r2)
    assert _snapshot(pipe2, r2)["tts"][stage] == s1["tts"][stage]
    assert srv.calls == []
