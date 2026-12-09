"""Real GPU engines of the RunPod audio worker (see audio_handler.py for the job contract).

Only the standard library is imported at module level: torch, qwen_tts and soundfile are imported
when an engine is created, so the normal test suite (``.[dev]`` only) can import this module.

* ``QwenDesign`` / ``QwenClone``: Qwen3-TTS 1.7B VoiceDesign / Base, loaded once from the weights
  baked into the image (local directories, never the Hub).
* ``AceStepServer``: ACE-Step 1.5 in its own virtualenv, as a long-lived child process
  (``ace_step_server.py``) that keeps the model loaded between jobs. Closing it kills the child,
  which is the only reliable way to give its VRAM back.
"""
from __future__ import annotations

import gc
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

log = logging.getLogger("ias.audio_worker")


def _torch():
    import torch  # lazy: heavy
    return torch


def free_vram() -> None:
    """Return cached CUDA blocks to the driver after a model was dropped (no-op without torch)."""
    gc.collect()
    torch = sys.modules.get("torch")
    if torch is not None and torch.cuda.is_available():
        torch.cuda.empty_cache()


def _seed(seed: int) -> None:
    torch = _torch()
    torch.manual_seed(seed)  # seeds every CUDA device too


def _load_qwen(path: str):
    from qwen_tts import Qwen3TTSModel  # lazy: torch + transformers
    torch = _torch()
    if not Path(path).is_dir():
        raise RuntimeError(f"Qwen3-TTS weights not found at {path}")
    if torch.cuda.is_available():
        return Qwen3TTSModel.from_pretrained(path, device_map="cuda:0", dtype=torch.bfloat16)
    return Qwen3TTSModel.from_pretrained(path, device_map="cpu", dtype=torch.float32, attn_implementation="sdpa")


def _mono(wavs):
    import numpy as np
    return np.asarray(wavs[0], dtype=np.float32).reshape(-1)


class QwenDesign:
    """Voice described in words -> reference clip (Qwen3-TTS VoiceDesign)."""

    def __init__(self, path: str):
        self.model = _load_qwen(path)

    def generate(self, text: str, language: str, instruct: str, seed: int):
        _seed(seed)
        wavs, sr = self.model.generate_voice_design(text=text, language=language, instruct=instruct)
        return _mono(wavs), int(sr)

    def close(self) -> None:
        self.model = None


class QwenClone:
    """Reference clip + its text -> any line in that voice (Qwen3-TTS Base)."""

    def __init__(self, path: str):
        self.model = _load_qwen(path)

    def prompt(self, ref, sr: int, ref_text: str):
        return self.model.create_voice_clone_prompt(ref_audio=(ref, int(sr)), ref_text=ref_text)

    def generate(self, prompt, text: str, language: str, seed: int):
        _seed(seed)
        wavs, sr = self.model.generate_voice_clone(text=text, language=language, voice_clone_prompt=prompt)
        return _mono(wavs), int(sr)

    def close(self) -> None:
        self.model = None


class AceStepServer:
    """ACE-Step 1.5 kept warm in a child process running in ACE-Step's own environment."""

    def __init__(self, root: str, python: str):
        script = Path(__file__).resolve().parent / "ace_step_server.py"
        env = {**os.environ, "IAS_ACE_STEP_DIR": root}
        # the child's stdout is the protocol channel; its logs go to the inherited stderr (fd 2)
        self.proc = subprocess.Popen([python, str(script)], cwd=root, env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=None, text=True, bufsize=1)
        hello = self._read()
        if not hello.get("ready"):
            self.close()
            raise RuntimeError(hello.get("error") or f"ACE-Step server did not start: {hello}")
        self.load_seconds = hello.get("load_seconds")

    def _read(self) -> dict:
        line = self.proc.stdout.readline()
        if not line:
            code = self.proc.poll()
            raise RuntimeError(f"ACE-Step server exited (code {code})")
        return json.loads(line)

    def generate(self, caption: str, duration_s: int, seed: int, steps: int, out_wav: Path) -> None:
        req = {"caption": caption, "duration_s": int(duration_s), "seed": int(seed), "steps": int(steps),
               "out": str(out_wav)}
        self.proc.stdin.write(json.dumps(req) + "\n")
        self.proc.stdin.flush()
        res = self._read()
        if not res.get("ok"):
            raise RuntimeError(res.get("error") or f"ACE-Step failed: {res}")

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=30)
