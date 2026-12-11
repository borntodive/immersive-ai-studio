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
from immersive_studio.providers.local import KokoroTTS, Qwen3TTS

from conftest import SATURN, make_config


def _fake_kokoro(monkeypatch, seconds_per_word=0.3):
    monkeypatch.setenv("IAS_DISABLE_QWEN_TTS", "1")  # Qwen3-TTS is preferred when installed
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
def test_real_kokoro_italian_sample(tmp_path, monkeypatch):
    monkeypatch.setenv("IAS_DISABLE_QWEN_TTS", "1")  # Kokoro is the fallback engine now
    root = Path(os.environ.get("IAS_ARTIFACTS") or tmp_path)
    res = Pipeline(make_config(root / "wd", deliveries=["flat_2d"])).run(load_brief(SATURN))
    tts = [e for e in res.manifest["providers"] if e["capability"] == "tts"]
    assert tts and all(e["provider"] == "local.kokoro_tts" for e in tts), tts
    assert (res.run_dir / "audio" / "master.wav").exists()
    overruns = [i.message for i in res.report.issues if i.code == "audio.narration_overrun"]
    print("OVERRUNS", overruns)
    if shutil.which("ffmpeg"):
        mp3 = root / "saturn-voice.mp3"
        voice_only = sorted((res.run_dir / "audio" / "voice-local.kokoro_tts").glob("*.wav"))
        lst = root / "voice.txt"
        lst.write_text("".join(f"file '{p}'\n" for p in voice_only))
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                        "-ac", "1", "-b:a", "64k", str(mp3)], check=True)
        print("VOICE_MP3_B64_BEGIN")
        print(base64.b64encode(mp3.read_bytes()).decode())
        print("VOICE_MP3_B64_END")


def _fake_qwen(monkeypatch, seconds_per_word=0.4):
    log = {"loads": [], "design": [], "clone": [], "prompts": 0}

    class Model:
        def __init__(self, repo):
            self.repo = repo

        @classmethod
        def from_pretrained(cls, repo, **kw):
            log["loads"].append(repo)
            return cls(repo)

        def generate_voice_design(self, text, language, instruct):
            assert "VoiceDesign" in self.repo
            log["design"].append((language, instruct))
            return [np.sin(np.arange(24000) / 7.0).astype(np.float32)], 24000

        def create_voice_clone_prompt(self, ref_audio, ref_text):
            assert "Base" in self.repo and Path(ref_audio).exists()
            log["prompts"] += 1
            return {"ref": ref_audio}

        def generate_voice_clone(self, text, language, voice_clone_prompt):
            log["clone"].append((language, voice_clone_prompt["ref"], text))
            n = int(24000 * seconds_per_word * len(text.split()))
            return [np.sin(np.arange(n) / 9.0).astype(np.float32) * 0.5], 24000

    mod = types.ModuleType("qwen_tts")
    mod.Qwen3TTSModel = Model
    mod.__spec__ = importlib.machinery.ModuleSpec("qwen_tts", None)
    monkeypatch.setitem(sys.modules, "qwen_tts", mod)
    return log


def test_qwen_design_presets():
    assert Qwen3TTS.design_for("narrator-it-01")[0] == "narratore"
    assert Qwen3TTS.design_for("qwen:narratrice")[0] == "narratrice"
    k, d = Qwen3TTS.design_for("qwen-design:voce giovane e brillante")
    assert k.startswith("custom-") and d == "voce giovane e brillante"
    with pytest.raises(ValueError):
        Qwen3TTS.design_for("qwen:nessuno")


def test_pipeline_narrates_with_qwen_design_then_clone(tmp_path, monkeypatch):
    log = _fake_qwen(monkeypatch)
    res = Pipeline(make_config(tmp_path, deliveries=["flat_2d"])).run(load_brief(SATURN))
    tts = [e for e in res.manifest["providers"] if e["capability"] == "tts"]
    assert tts and all(e["provider"] == "local.qwen3_tts" and not e["placeholder"] for e in tts)
    # one designed voice, rendered once into a reference, cloned for every line in Italian
    assert len(log["design"]) == 1 and log["design"][0][0] == "Italian"
    assert log["prompts"] == 1 and len({c[1] for c in log["clone"]}) == 1
    assert len(log["clone"]) == len(tts) and {c[0] for c in log["clone"]} == {"Italian"}
    assert not any(i.code == "audio.narration_overrun" for i in res.report.issues)
    # numbers and lone letters reach the voice as Italian words (subtitles keep the digits)
    spoken = " ".join(c[2] for c in log["clone"])
    assert not any(ch.isdigit() for ch in spoken) and "sessantamila" in spoken and "anello bi" in spoken


@pytest.mark.skipif(os.environ.get("IAS_REAL_QWEN") != "1", reason="real Qwen3-TTS model (audio workflow only)")
def test_real_qwen_italian_sample(tmp_path):
    root = Path(os.environ.get("IAS_ARTIFACTS") or tmp_path)
    res = Pipeline(make_config(root / "wd-qwen", deliveries=["flat_2d"])).run(load_brief(SATURN))
    tts = [e for e in res.manifest["providers"] if e["capability"] == "tts"]
    assert tts and all(e["provider"] == "local.qwen3_tts" for e in tts), tts
    print("OVERRUNS", [i.message for i in res.report.issues if i.code == "audio.narration_overrun"])
    if shutil.which("ffmpeg"):
        mp3 = root / "saturn-voice-qwen.mp3"
        voice_only = sorted((res.run_dir / "audio" / "voice-local.qwen3_tts").glob("*.wav"))
        lst = root / "voice-qwen.txt"
        lst.write_text("".join(f"file '{p}'\n" for p in voice_only))
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                        "-ac", "1", "-b:a", "96k", str(mp3)], check=True)
        print("QWEN_MP3_B64_BEGIN")
        print(base64.b64encode(mp3.read_bytes()).decode())
        print("QWEN_MP3_B64_END")
