"""RunPod Serverless handler of the audio worker (endpoint ``ias-audio-worker``, PRD T3).

Contract version 1. Input ``{"task", "contract": 1, ...}``; any failure is ``{"error": str}``
(the RunPod SDK moves it to the job's top-level ``error`` and marks the job FAILED).

=============  ==================================================  =================================
task           input                                               output
=============  ==================================================  =================================
voice_design   description, language, ref_text, seed               audio {format: flac, b64}, info
tts            language, seed, ref {b64, text}, lines [{id, text}]  clips {id: {format: flac, b64}}, info
music          caption, duration_s, seed, steps                    audio {format: ogg, b64}, info
=============  ==================================================  =================================

* Voice: mono 16-bit FLAC at the model's native rate (24 kHz for Qwen3-TTS 12Hz), peak-normalised
  to 0.9 like the local provider. ``tts`` builds one clone prompt and re-seeds with the same
  ``seed`` before every line, so a line's audio depends only on (ref, text, language, seed), never
  on the other lines of the job: the client may cache per line and split jobs freely.
* Music: ``duration_s`` (number, 10-600) is rounded up to whole seconds, as ACE-Step generates whole
  seconds; the returned ``duration_s`` is the generated length. Opus in an Ogg container (48 kHz stereo). The bitrate adapts to the duration so that any
  duration ACE-Step accepts (10-600 s) fits the output cap: 128 kbps up to ~350 s, ~74 kbps at 600 s.
* The JSON output of one job stays under ``MAX_OUTPUT_BYTES`` (8 MB, PRD); otherwise the job
  fails with an error that says so and the client splits the work. ``tts`` stops generating as
  soon as the cap is crossed, so no GPU time is spent on clips that could not be returned.
* Input is validated (task, contract, fields, reference audio) before any model is touched.
* One model family is resident at a time (Qwen VoiceDesign, Qwen Base or ACE-Step): switching
  frees the previous one first, so the worker fits a 24 GB GPU; consecutive jobs of the same kind
  reuse the warm model.
* Logs go to stderr only; no input text is logged.

Run in the audio image (docker/audio-worker/Dockerfile): ``python -m immersive_studio.workers.audio_handler``.
Heavy imports (torch, qwen_tts) are lazy: this module needs only the standard library and numpy.
"""
from __future__ import annotations

import base64
import binascii
import json
import logging
import math
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np

CONTRACT = 1
MAX_OUTPUT_BYTES = 8_000_000
TASKS = ("voice_design", "tts", "music")
MANIFEST_ENV = "IAS_AUDIO_MODELS"
DEFAULT_MANIFEST = "/opt/ias/models.json"
VERSION_ENV = "IAS_AUDIO_WORKER_VERSION"
REF_SR = 24_000  # reference audio is decoded to Qwen3-TTS's native rate
VOICE_PEAK = 0.9
MUSIC_MIN_S, MUSIC_MAX_S = 10, 600  # ACE-Step 1.5 duration range
MUSIC_MAX_STEPS = 200
MUSIC_RAW_BUDGET = 5_600_000  # bytes of Ogg before base64 (x4/3) and JSON framing: < 8 MB
MUSIC_KBPS_MIN, MUSIC_KBPS_MAX = 48, 128
MAX_LINES = 2000
# Same mapping as providers.local.Qwen3TTS.LANGUAGES (tests keep them equal); duplicated so the
# worker image does not depend on the engine's provider modules.
LANGUAGES = {"it": "Italian", "en": "English", "es": "Spanish", "fr": "French", "de": "German",
             "pt": "Portuguese", "ru": "Russian", "ja": "Japanese", "ko": "Korean", "zh": "Chinese"}

log = logging.getLogger("ias.audio_worker")


class JobError(ValueError):
    """Invalid input or an output that cannot be returned: reported as {"error": ...}."""


# --- validation (no model is touched) -------------------------------------------------------------
def _str(inp: dict, key: str, max_len: int = 4096) -> str:
    v = inp.get(key)
    if not isinstance(v, str) or not v.strip():
        raise JobError(f"'{key}' must be a non-empty string")
    if len(v) > max_len:
        raise JobError(f"'{key}' is longer than {max_len} characters")
    return v


def _num(inp: dict, key: str, lo: float, hi: float, integer: bool) -> float:
    v = inp.get(key)
    ok = (not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v) and lo <= v <= hi
          and (not integer or float(v).is_integer()))
    if not ok:
        raise JobError(f"'{key}' must be {'an integer' if integer else 'a number'} in [{lo}, {hi}]")
    return v


def _int(inp: dict, key: str, lo: int, hi: int) -> int:
    return int(_num(inp, key, lo, hi, integer=True))


def _seed(inp: dict) -> int:
    return _int(inp, "seed", 0, 2**32 - 1)


def _language(inp: dict) -> str:
    code = _str(inp, "language", 16)
    if code not in LANGUAGES:
        raise JobError(f"unsupported language {code!r}; supported: {sorted(LANGUAGES)}")
    return LANGUAGES[code]


def _b64(data: Any, what: str) -> bytes:
    if not isinstance(data, str) or not data:
        raise JobError(f"'{what}' must be a non-empty base64 string")
    try:
        return base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise JobError(f"'{what}' is not valid base64") from None


def validate(inp: Any) -> dict:
    """Normalised job input, or JobError. Cheap: runs before any model is loaded."""
    if not isinstance(inp, dict):
        raise JobError("job input must be an object")
    # contract first: a newer client on an older image must read "contract mismatch"
    if inp.get("contract") != CONTRACT or isinstance(inp.get("contract"), bool):
        raise JobError(f"contract mismatch: worker speaks contract {CONTRACT}, job has {inp.get('contract')!r}")
    task = inp.get("task")
    if task not in TASKS:
        raise JobError(f"unknown task {task!r}; supported: {list(TASKS)}")
    if task == "voice_design":
        return {"task": task, "description": _str(inp, "description"), "language": _language(inp),
                "ref_text": _str(inp, "ref_text"), "seed": _seed(inp)}
    if task == "tts":
        ref = inp.get("ref")
        if not isinstance(ref, dict):
            raise JobError("'ref' must be an object {b64, text}")
        lines = inp.get("lines")
        if not isinstance(lines, list) or not lines:
            raise JobError("'lines' must be a non-empty list of {id, text}")
        if len(lines) > MAX_LINES:
            raise JobError(f"too many lines ({len(lines)} > {MAX_LINES}); split the job")
        seen, norm = set(), []
        for i, ln in enumerate(lines):
            if not isinstance(ln, dict):
                raise JobError(f"lines[{i}] must be an object {{id, text}}")
            lid, text = _str(ln, "id", 256), _str(ln, "text")
            if lid in seen:
                raise JobError(f"duplicate line id {lid!r}")
            seen.add(lid)
            norm.append({"id": lid, "text": text})
        return {"task": task, "language": _language(inp), "seed": _seed(inp),
                "ref_audio": _b64(ref.get("b64"), "ref.b64"), "ref_text": _str(ref, "text"), "lines": norm}
    return {"task": task, "caption": _str(inp, "caption"),
            "duration_s": math.ceil(_num(inp, "duration_s", MUSIC_MIN_S, MUSIC_MAX_S, integer=False)),
            "seed": _seed(inp),
            "steps": _int(inp, "steps", 1, MUSIC_MAX_STEPS)}


# --- audio codecs (ffmpeg, present in the image and in CI) ------------------------------------------
def _ffmpeg(args: list[str], data: bytes | None = None) -> bytes:
    res = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", *args],
                         input=data, capture_output=True)
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {res.stderr.decode(errors='replace')[-300:]}")
    return res.stdout


def decode_mono(data: bytes, sr: int = REF_SR) -> np.ndarray:
    """Any audio file (FLAC, WAV, OGG, MP3...) -> float32 mono at ``sr``."""
    with tempfile.NamedTemporaryFile(suffix=".audio") as f:  # a file lets ffmpeg probe any container
        f.write(data)
        f.flush()
        raw = _ffmpeg(["-i", f.name, "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"])
    return np.frombuffer(raw, dtype="<f4").copy()


def encode_flac(sig: np.ndarray, sr: int) -> bytes:
    sig = np.asarray(sig, dtype="<f4").reshape(-1)
    return _ffmpeg(["-f", "f32le", "-ar", str(int(sr)), "-ac", "1", "-i", "-", "-c:a", "flac",
                    "-sample_fmt", "s16", "-f", "flac", "-"], sig.tobytes())


def music_kbps(duration_s: float) -> int:
    return int(max(MUSIC_KBPS_MIN, min(MUSIC_KBPS_MAX, MUSIC_RAW_BUDGET * 8 / duration_s / 1000)))


def encode_ogg(wav: Path, kbps: int) -> bytes:
    return _ffmpeg(["-i", str(wav), "-ac", "2", "-ar", "48000", "-c:a", "libopus", "-b:a", f"{kbps}k",
                    "-vbr", "constrained", "-f", "ogg", "-"])


def _normalise(sig: np.ndarray) -> np.ndarray:
    sig = np.asarray(sig, dtype=np.float32).reshape(-1)
    if not sig.size or not np.isfinite(sig).all():
        raise RuntimeError("the model produced no audio" if not sig.size else "the model produced non-finite audio")
    return VOICE_PEAK * sig / max(1e-6, float(np.abs(sig).max()))


def _clip(sig: np.ndarray, sr: int) -> dict:
    sig = _normalise(sig)
    return {"format": "flac", "b64": base64.b64encode(encode_flac(sig, sr)).decode(),
            "sample_rate": int(sr), "duration_s": round(sig.size / sr, 3)}


def _size(obj: Any) -> int:
    return len(json.dumps(obj, separators=(",", ":")).encode())


def _cap_error(n: int) -> JobError:
    return JobError(f"output too large: {n} bytes exceeds the {MAX_OUTPUT_BYTES}-byte cap per job; "
                    "split the job (fewer lines or a shorter track)")


# --- model residency ---------------------------------------------------------------------------------
def load_manifest(path: str | None = None) -> dict:
    p = Path(path or os.environ.get(MANIFEST_ENV, DEFAULT_MANIFEST))
    if not p.is_file():
        raise RuntimeError(f"model manifest not found at {p}")
    return json.loads(p.read_text())


def default_factories(manifest: dict) -> dict[str, Callable[[], Any]]:
    from . import audio_engines as eng  # stdlib-only at import; torch/qwen load inside the engines
    m = manifest["models"]
    ace_root = os.environ.get("IAS_ACE_STEP_DIR", str(Path(m["music"]["path"]).parent))
    ace_python = os.environ.get("IAS_ACE_PYTHON", str(Path(ace_root) / ".venv/bin/python"))
    return {"voice_design": lambda: eng.QwenDesign(m["voice_design"]["path"]),
            "tts": lambda: eng.QwenClone(m["tts"]["path"]),
            "music": lambda: eng.AceStepServer(ace_root, ace_python)}


def _free_vram() -> None:
    from .audio_engines import free_vram
    free_vram()


class AudioWorker:
    """Validates a job, keeps one model family warm, runs the task and enforces the output cap."""

    def __init__(self, factories: dict[str, Callable[[], Any]] | None = None, manifest: dict | None = None,
                 free: Callable[[], None] = _free_vram, clock: Callable[[], float] = time.monotonic):
        self._manifest = manifest
        self._factories = factories
        self._free, self._clock = free, clock
        self._resident: tuple[str, Any] | None = None
        self.loads: dict[str, int] = {}

    @property
    def manifest(self) -> dict:
        if self._manifest is None:
            self._manifest = load_manifest()
        return self._manifest

    def _engine(self, kind: str) -> tuple[Any, bool]:
        if self._resident and self._resident[0] == kind:
            return self._resident[1], False
        self.release()
        if self._factories is None:
            self._factories = default_factories(self.manifest)
        log.info("loading %s model", kind)
        engine = self._factories[kind]()
        self._resident = (kind, engine)
        self.loads[kind] = self.loads.get(kind, 0) + 1
        return engine, True

    def release(self) -> None:
        if self._resident is None:
            return
        kind, engine = self._resident
        self._resident = None
        log.info("releasing %s model", kind)
        try:
            engine.close()
        finally:
            del engine
            self._free()

    def _info(self, task: str, t0: float, load_s: float, cold: bool, **extra) -> dict:
        m = self.manifest["models"][task]
        info = {"contract": CONTRACT, "task": task, "model": m["repo"], "revision": m["revision"],
                "license": m["license"], "compute_seconds": round(self._clock() - t0, 3),
                "load_seconds": round(load_s, 3), "cold_load": cold,
                "worker_version": os.environ.get(VERSION_ENV, "unknown")}
        if "code" in m:
            info["code_revision"] = m["code"]["revision"]
        info.update(extra)
        return info

    def handle(self, inp: Any) -> dict:
        t0 = self._clock()
        job = validate(inp)
        task = job["task"]
        ref = None
        if task == "tts":  # decode the reference before paying for a model load
            try:
                ref = decode_mono(job["ref_audio"])
            except RuntimeError:
                raise JobError("'ref.b64' is not a decodable audio file") from None
            if ref.size < REF_SR // 2:
                raise JobError("'ref.b64' holds less than 0.5 s of audio")
        self.manifest  # fail before any model load if the image has no manifest
        log.info("job task=%s", task)
        tl = self._clock()
        try:
            engine, cold = self._engine(task)
            load_s = self._clock() - tl
            if task == "voice_design":
                sig, sr = engine.generate(job["ref_text"], job["language"], job["description"], job["seed"])
                out = {"audio": _clip(sig, sr)}
            elif task == "tts":
                out = {"clips": self._tts(engine, job, ref)}
            else:
                out = {"audio": self._music(engine, job)}
        except JobError:
            raise
        except Exception:
            if self._resident:
                self.release()  # a failed engine (OOM, dead child) is never reused
            else:
                self._free()  # a load that failed half-way may still hold VRAM
            raise
        extra = {"lines": len(job["lines"])} if task == "tts" else {}
        if task == "music":
            extra = {"bitrate_kbps": music_kbps(job["duration_s"]), "codec": "opus"}
        out["info"] = self._info(task, t0, load_s, cold, **extra)
        n = _size(out)
        if n > MAX_OUTPUT_BYTES:
            raise _cap_error(n)
        log.info("job task=%s done in %.1fs (%d bytes)", task, out["info"]["compute_seconds"], n)
        return out

    def _tts(self, engine, job: dict, ref: np.ndarray) -> dict:
        prompt = engine.prompt(ref, REF_SR, job["ref_text"])
        clips, total = {}, 2048  # room for the info block and JSON framing
        for ln in job["lines"]:
            sig, sr = engine.generate(prompt, ln["text"], job["language"], job["seed"])
            clip = _clip(sig, sr)
            total += _size({ln["id"]: clip})
            if total > MAX_OUTPUT_BYTES:  # stop paying for clips that cannot be returned
                raise _cap_error(total)
            clips[ln["id"]] = clip
        return clips

    def _music(self, engine, job: dict) -> dict:
        kbps = music_kbps(job["duration_s"])
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "music.wav"
            engine.generate(job["caption"], job["duration_s"], job["seed"], job["steps"], wav)
            data = encode_ogg(wav, kbps)
        return {"format": "ogg", "b64": base64.b64encode(data).decode(), "codec": "opus",
                "sample_rate": 48000, "duration_s": job["duration_s"]}


_WORKER: AudioWorker | None = None


def handler(job: dict, worker: AudioWorker | None = None) -> dict:
    """RunPod entry point: never raises, every failure is {"error": message}."""
    global _WORKER
    if worker is None:
        if _WORKER is None:
            _WORKER = AudioWorker()
        worker = _WORKER
    try:
        return worker.handle((job or {}).get("input"))
    except JobError as exc:
        log.warning("job rejected: %s", exc)
        return {"error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - reported to the client, traceback to stderr
        log.exception("job failed")
        return {"error": f"{type(exc).__name__}: {exc}"}


def main() -> None:  # pragma: no cover - runs inside the audio container
    sys.stdout = sys.stderr  # logs on stderr only; the SDK talks to RunPod over HTTP
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s")
    import runpod

    runpod.serverless.start({"handler": handler})


if __name__ == "__main__":  # pragma: no cover
    main()
