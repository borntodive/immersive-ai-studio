"""The real warm ACE-Step child (ace_step_server.py) and its parent (AceStepServer), run against a
stub ``acestep`` package: protocol, warm reuse, clean stdout channel, no download, parameters."""
from __future__ import annotations

import json
import sys

import pytest

from immersive_studio.workers.audio_engines import AceStepServer

STUB = {
    "torch.py": "class cuda:\n    @staticmethod\n    def is_available():\n        return False\n",
    "acestep/__init__.py": "",
    "acestep/llm_inference.py": "class LLMHandler:\n    llm_initialized = False\n",
    "acestep/handler.py": """
import os
class AceStepHandler:
    def _ensure_models_present(self, **kw):
        raise AssertionError('the real check would download missing checkpoints')
    def initialize_service(self, project_root, config_path, device):
        print('ACE-Step chatter on stdout')
        assert self._ensure_models_present(checkpoint_path=project_root, config_path=config_path,
                                           prefer_source=None, vae_variant='official') is None
        with open(os.environ['STUB_LOG'], 'a') as f:
            f.write('{"init": "%s", "device": "%s"}\\n' % (config_path, device))
        if os.environ.get('STUB_INIT_FAIL'):
            return 'ERROR: no GPU', False
        return 'ok', True
""",
    "acestep/inference.py": """
import json, os, wave
class GenerationParams:
    def __init__(self, **kw):
        self.use_cot_caption = self.use_cot_metas = self.use_cot_language = True
        self.__dict__.update(kw)
class GenerationConfig(GenerationParams):
    pass
class R:
    pass
def generate_music(dit, llm, params, config, save_dir):
    print('more chatter')
    r = R()
    if params.caption == 'fail':
        r.success, r.error = False, 'bad caption'
        return r
    os.makedirs(save_dir, exist_ok=True)
    p = os.path.join(save_dir, 'a.wav')
    with wave.open(p, 'wb') as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(48000)
        w.writeframes(b'\\x00\\x00' * 2 * 48000 * int(params.duration))
    with open(os.environ['STUB_LOG'], 'a') as f:
        f.write(json.dumps({'params': params.__dict__, 'config': config.__dict__,
                            'llm_initialized': llm.llm_initialized}) + '\\n')
    r.success, r.audios = True, [{'path': p}]
    return r
""",
}


@pytest.fixture
def ace(tmp_path, monkeypatch):
    stub = tmp_path / "stub"
    for rel, src in STUB.items():
        (stub / rel).parent.mkdir(parents=True, exist_ok=True)
        (stub / rel).write_text(src)
    log = tmp_path / "log.jsonl"
    monkeypatch.setenv("PYTHONPATH", str(stub))
    monkeypatch.setenv("STUB_LOG", str(log))

    def make(weights=True):
        root = tmp_path / f"ace{len(list(tmp_path.glob('ace*')))}"
        for c in ("acestep-v15-turbo", "vae", "Qwen3-Embedding-0.6B"):
            (root / "checkpoints" / c).mkdir(parents=True)
            if weights:
                (root / "checkpoints" / c / "model.safetensors").touch()
        return root

    def entries():
        return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []

    return make, entries


def test_child_stays_warm_and_survives_a_failed_take(ace, tmp_path):
    make, entries = ace
    srv = AceStepServer(str(make()), sys.executable)
    try:
        srv.generate("calm piano", 12, 42, 8, tmp_path / "a.wav")
        srv.generate("calm piano", 10, 7, 16, tmp_path / "b.wav")
        with pytest.raises(RuntimeError, match="bad caption"):
            srv.generate("fail", 10, 1, 8, tmp_path / "x.wav")
        srv.generate("calm", 10, 3, 8, tmp_path / "c.wav")  # still alive after an error
    finally:
        srv.close()
    assert srv.proc.poll() is not None
    assert (tmp_path / "a.wav").stat().st_size > 48000 * 4 * 12  # moved out of ACE's temp dir
    log = entries()
    assert [e for e in log if "init" in e] == [{"init": "acestep-v15-turbo", "device": "cpu"}]  # loaded once
    takes = [e for e in log if "params" in e]
    assert len(takes) == 3
    p, c = takes[0]["params"], takes[0]["config"]
    assert (p["caption"], p["duration"], p["seed"], p["inference_steps"]) == ("calm piano", 12, 42, 8)
    assert p["instrumental"] is True and p["lyrics"] == "[Instrumental]" and p["thinking"] is False
    assert p["shift"] == 3.0 and not (p["use_cot_caption"] or p["use_cot_metas"] or p["use_cot_language"])
    assert c == {"batch_size": 1, "use_random_seed": False, "audio_format": "wav",
                 "use_cot_caption": True, "use_cot_metas": True, "use_cot_language": True}
    assert takes[0]["llm_initialized"] is False  # DiT only, like the local provider
    assert takes[1]["params"]["seed"] == 7 and takes[1]["params"]["inference_steps"] == 16


def test_child_refuses_missing_weights_instead_of_downloading(ace):
    make, entries = ace
    with pytest.raises(RuntimeError, match="checkpoints missing"):
        AceStepServer(str(make(weights=False)), sys.executable)
    assert entries() == []  # ACE-Step was never initialised


def test_child_reports_failed_init(ace, monkeypatch):
    make, _ = ace
    monkeypatch.setenv("STUB_INIT_FAIL", "1")
    with pytest.raises(RuntimeError, match="init failed: ERROR: no GPU"):
        AceStepServer(str(make()), sys.executable)
