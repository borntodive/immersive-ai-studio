"""ACE-Step music provider: subprocess contract with a fake `uv`, trimming, caption, fallback; real run gated."""
from __future__ import annotations

import base64
import json
import os
import shutil
import stat
import subprocess
import sys
import wave
from pathlib import Path

import pytest

from immersive_studio.core.brief import load_brief
from immersive_studio.core.pipeline import Pipeline

from conftest import SATURN, make_config

FAKE_UV = f"""#!{sys.executable}
import json, sys, wave, math, struct
from pathlib import Path
assert sys.argv[1:3] == ["run", "python"], sys.argv
job = json.loads(Path(sys.argv[4]).read_text())
log = Path(job["root"]) / "calls.jsonl"
print("ACE-Step chatter on stdout")
with log.open("a") as f:
    f.write(json.dumps(job) + "\\n")
out = Path(job["out"]); out.parent.mkdir(parents=True, exist_ok=True)
rate = 48000
with wave.open(str(out), "wb") as w:
    w.setnchannels(2); w.setsampwidth(2); w.setframerate(rate)
    frames = b"".join(struct.pack("<hh", int(8000 * math.sin(i / 20)), 0) for i in range(rate * job["duration_s"]))
    w.writeframes(frames)
"""


@pytest.fixture
def fake_ace(tmp_path, monkeypatch):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg needed")
    root = tmp_path / "ace"
    bindir = tmp_path / "bin"
    root.mkdir()
    bindir.mkdir()
    uv = bindir / "uv"
    uv.write_text(FAKE_UV)
    uv.chmod(uv.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("IAS_ACE_STEP_DIR", str(root))
    return root


def _dur(p):
    with wave.open(str(p)) as w:
        return w.getnframes() / w.getframerate()


def test_pipeline_scores_with_ace_step(tmp_path, fake_ace):
    res = Pipeline(make_config(tmp_path / "wd", deliveries=["flat_2d"])).run(load_brief(SATURN))
    music = [e for e in res.manifest["providers"] if e["capability"] == "music"]
    assert music and music[0]["provider"] == "local.ace_step_music" and not music[0]["placeholder"]
    calls = [json.loads(x) for x in (fake_ace / "calls.jsonl").read_text().splitlines()]
    assert len(calls) == 1 and "orchestral" in calls[0]["caption"]  # Saturn brief mood: epic
    total = sum(s.duration_s for s in res.specs.values())
    assert calls[0]["duration_s"] >= total  # generated a little longer than the film...
    wav = next((res.run_dir / "audio" / "music-local.ace_step_music").glob("music-*.wav"))
    assert abs(_dur(wav) - total) < 0.05  # ...then trimmed to it


def test_without_ace_step_falls_back_to_procedural(tmp_path, monkeypatch):
    monkeypatch.delenv("IAS_ACE_STEP_DIR", raising=False)
    res = Pipeline(make_config(tmp_path, deliveries=["flat_2d"])).run(load_brief(SATURN))
    music = [e for e in res.manifest["providers"] if e["capability"] == "music"]
    assert music and music[0]["provider"] == "local.procedural_music"


@pytest.mark.skipif(os.environ.get("IAS_REAL_MUSIC") != "1", reason="real ACE-Step model (music workflow only)")
def test_real_ace_step_score(tmp_path):
    root = Path(os.environ.get("IAS_ARTIFACTS") or tmp_path)
    res = Pipeline(make_config(root / "wd-music", deliveries=["flat_2d"])).run(load_brief(SATURN))
    music = [e for e in res.manifest["providers"] if e["capability"] == "music"]
    assert music and music[0]["provider"] == "local.ace_step_music", music
    mp3 = root / "saturn-mix.mp3"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(res.run_dir / "audio" / "master.wav"),
                    "-b:a", "192k", str(mp3)], check=True)
    print("MIX_MP3_B64_BEGIN")
    print(base64.b64encode(mp3.read_bytes()).decode())
    print("MIX_MP3_B64_END")


def test_relative_workdir_reaches_the_subprocess(tmp_path, fake_ace, monkeypatch):
    monkeypatch.chdir(tmp_path)  # gpu-render uses a relative --workdir; ACE-Step runs with another cwd
    res = Pipeline(make_config(Path("wd-rel"), deliveries=["flat_2d"])).run(load_brief(SATURN))
    music = [e for e in res.manifest["providers"] if e["capability"] == "music"]
    assert music and music[0]["provider"] == "local.ace_step_music"


def test_ace_step_logs_stay_off_stdout(tmp_path, fake_ace, capfd):
    Pipeline(make_config(tmp_path / "wd", deliveries=["flat_2d"])).run(load_brief(SATURN))
    out, err = capfd.readouterr()
    assert "ACE-Step chatter" not in out and "ACE-Step chatter" in err
