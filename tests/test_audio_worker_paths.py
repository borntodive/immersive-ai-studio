"""The audio-worker freshness list must cover every module baked into and run by the audio image."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIST = ROOT / ".github/audio-worker-code-paths.txt"


def _listed(path: Path) -> list[str]:
    return [ln.strip() for ln in path.read_text().splitlines() if ln.strip() and not ln.startswith("#")]


def _covered(rel: str, listed: list[str]) -> bool:
    return any(rel == p or rel.startswith(p.rstrip("/") + "/") for p in listed)


def test_audio_paths_cover_handler_and_engine_imports():
    listed = _listed(LIST)
    # one path per line (JSON), so a repo path with spaces cannot break the parsing
    out = subprocess.run([sys.executable, "-c", (
        "import sys, json, immersive_studio.workers.audio_handler, immersive_studio.workers.audio_engines\n"
        "print(json.dumps([m.__file__ for n, m in sys.modules.items() "
        "if n.startswith('immersive_studio') and getattr(m, '__file__', None)]))")],
        capture_output=True, text=True, check=True, cwd=ROOT).stdout
    files = json.loads(out)
    assert any(f.endswith("audio_engines.py") for f in files)
    for f in files:
        rel = Path(f).resolve().relative_to(ROOT).as_posix()
        assert _covered(rel, listed), rel


def test_audio_paths_cover_child_scripts_and_image_inputs():
    listed = _listed(LIST)
    # run as files by the ACE-Step child process, so not visible to the import scan above
    for rel in ("src/immersive_studio/workers/ace_step_server.py", "src/immersive_studio/workers/ace_step_cli.py",
                "docker/audio-worker/Dockerfile", "docker/audio-worker/models.json",
                "docker/audio-worker/requirements-tts.txt", "pyproject.toml"):
        assert _covered(rel, listed), rel
    # every listed path exists (a renamed module must not silently drop out of the freshness check)
    for p in listed:
        assert (ROOT / p).exists(), p
    # the ACE-Step child imports only the stdlib, acestep and its sibling ace_step_cli
    src = (ROOT / "src/immersive_studio/workers/ace_step_server.py").read_text()
    assert not re.search(r"^\s*(from|import)\s+(immersive_studio|\.)", src, re.M)


def test_workflow_builds_on_every_listed_path():
    wf = (ROOT / ".github/workflows/audio-worker.yml").read_text()
    paths = re.findall(r'^\s+- "([^"]+)"', wf.split("\n    paths:\n", 1)[1].split("\n  workflow_dispatch:", 1)[0], re.M)
    for p in _listed(LIST):
        assert any(p == q or q == p.rstrip("/") + "/**" for q in paths), p


def test_render_worker_list_does_not_cover_the_audio_image():
    # an audio-only change must not mark the Blender render image as stale
    assert not _covered("docker/audio-worker/Dockerfile", _listed(ROOT / ".github/worker-code-paths.txt"))
