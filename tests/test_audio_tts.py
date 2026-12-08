"""Neural TTS provider (Kokoro) with a fake engine, narration timing QA, and a real-engine CI sample."""
from __future__ import annotations

import base64
import importlib.machinery
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path

import numpy as np
import pytest

from immersive_studio.core.brief import load_brief
from immersive_studio.core.pipeline import Pipeline
from immersive_studio.providers.local import KokoroTTS

from conftest import SATURN, make_config


def _fake_kokoro(monkeypatch, seconds_per_word=0.3):
    calls = []

    class KPipeline:
        def __init__(self, lang_code, repo_id=None):
            self.lang = lang_code

        def __call__(self, text, voice, speed=1.0):
            calls.append((self.lang, voice, text))
            n = int(24000 * seconds_per_word * len(text.split()))
            yield text, "", np.sin(np.arange(n) / 10.0).astype(np.float32) * 0.5

    mod = types.ModuleType("kokoro")
    mod.KPipeline = KPipeline
    mod.__spec__ = importlib.machinery.ModuleSpec("kokoro", None)
    monkeypatch.setitem(sys.modules, "kokoro", mod)
    return calls


def test_voice_mapping_is_stable_and_pinnable():
    a = KokoroTTS.voice_for("narrator-it-01", "it")
    assert a == KokoroTTS.voice_for("narrator-it-01", "it") and a in KokoroTTS.VOICES["it"]
    assert KokoroTTS.voice_for("kokoro:if_sara", "it") == "if_sara"
    assert KokoroTTS.voice_for("x", "xx") in KokoroTTS.VOICES["en"]


def test_pipeline_uses_kokoro_for_narration(tmp_path, monkeypatch):
    calls = _fake_kokoro(monkeypatch)
    res = Pipeline(make_config(tmp_path, deliveries=["flat_2d"])).run(load_brief(SATURN))
    tts = [e for e in res.manifest["providers"] if e["capability"] == "tts"]
    assert tts and all(e["provider"] == "local.kokoro_tts" and not e["placeholder"] for e in tts)
    assert {c[0] for c in calls} == {"i"} and len({c[1] for c in calls}) == 1  # Italian, one narrator voice
    assert not [i for i in res.report.issues if i.code == "asset.placeholder" and i.subject == "tts"]


def test_screenplay_is_timed_on_the_real_voice(tmp_path, monkeypatch):
    _fake_kokoro(monkeypatch, seconds_per_word=1.5)  # much slower than the word-rate estimate
    res = Pipeline(make_config(tmp_path, deliveries=["flat_2d"])).run(load_brief(SATURN))
    assert not any(i.code == "audio.narration_overrun" for i in res.report.issues)
    brief = load_brief(SATURN)
    for sc in brief.iter_scenes():
        words = sum(len(n.text.split()) for n in sc.narration)
        assert res.specs[sc.id].duration_s >= 1.5 * words  # the scene stretched to fit the voice-over


def test_disabled_kokoro_falls_back(tmp_path, monkeypatch):
    _fake_kokoro(monkeypatch)
    monkeypatch.setenv("IAS_DISABLE_KOKORO", "1")
    res = Pipeline(make_config(tmp_path, deliveries=["flat_2d"])).run(load_brief(SATURN))
    assert all(e["provider"] != "local.kokoro_tts" for e in res.manifest["providers"])


@pytest.mark.skipif(os.environ.get("IAS_REAL_TTS") != "1", reason="real Kokoro model (CI audio job only)")
def test_real_kokoro_italian_sample(tmp_path):
    root = Path(os.environ.get("IAS_ARTIFACTS") or tmp_path)
    res = Pipeline(make_config(root / "wd", deliveries=["flat_2d"])).run(load_brief(SATURN))
    tts = [e for e in res.manifest["providers"] if e["capability"] == "tts"]
    assert tts and all(e["provider"] == "local.kokoro_tts" for e in tts), tts
    assert (res.run_dir / "audio" / "master.wav").exists()
    overruns = [i.message for i in res.report.issues if i.code == "audio.narration_overrun"]
    print("OVERRUNS", overruns)
    if shutil.which("ffmpeg"):
        mp3 = root / "saturn-voice.mp3"
        voice_only = sorted((res.run_dir / "audio" / "voice").glob("*.wav"))
        lst = root / "voice.txt"
        lst.write_text("".join(f"file '{p}'\n" for p in voice_only))
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                        "-ac", "1", "-b:a", "64k", str(mp3)], check=True)
        print("VOICE_MP3_B64_BEGIN")
        print(base64.b64encode(mp3.read_bytes()).decode())
        print("VOICE_MP3_B64_END")
