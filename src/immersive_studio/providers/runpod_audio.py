"""Paid remote audio: Qwen3-TTS voices and ACE-Step music on the RunPod audio endpoint.

The endpoint (``IAS_RUNPOD_AUDIO_ENDPOINT``, image ``ias-audio-worker``) speaks job contract 1:

========================  ==========================================================  =========================
task                      input                                                       output
========================  ==========================================================  =========================
``voice_design``          ``description``, ``language``, ``ref_text``, ``seed``        ``audio: {format, b64}``
``tts``                   ``language``, ``seed``, ``ref: {b64, text}``, ``lines``      ``clips: {id: {format, b64}}``
``music``                 ``caption``, ``duration_s``, ``seed``, ``steps``             ``audio: {format, b64}``
========================  ==========================================================  =========================

Every input carries ``"contract": 1``; a handler error ends up as the job's top-level ``error``
(status FAILED); ``info`` reports contract, model, revision, license, compute seconds and worker
version. Voices come back as 24 kHz mono FLAC, music as 48 kHz stereo Opus in Ogg (no tail, no
fade): both are decoded here to 48 kHz WAV. Seed and language are checked before any submit. Every job follows the T1 rules through
:class:`~immersive_studio.cloud.runpod_jobs.RunPodJobClient` (job id on disk before polling,
re-attach on restart, billing settled by remote job id, one attempt per call).

Spending rules (PRD, "T3 – progetto"):

* the voice is designed once into a reference clip, kept on this machine and sent verbatim with
  every ``tts`` job;
* the missing lines of a run go in one ``tts`` job (:meth:`RunPodQwen3TTS.prefetch`), split only to
  keep the request under RunPod's 10 MB limit and the response under the worker's 8 MB cap
  (planned at ~30 KB of base64 per second of speech, at most ~2.5 min of speech per job);
* results are cached per line under ``<workdir>/cache/audio/``, keyed by content (text, voice,
  language, seed, model, contract) and never by run, so editing one line re-pays only that line.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, NoReturn

from ..cloud.runpod_jobs import MAX_RUN_BODY, Http, JobLedger, RunPodError, RunPodJobClient, write_atomic
from .base import Capability, ProviderRequest, ProviderResult
from .local import AceStepMusic, Qwen3TTS

CONTRACT = 1
RATE = 48000
REMOTE_AUDIO_IDS = ("runpod.qwen3_tts", "runpod.ace_step_music")
_FORMAT = re.compile(r"^[a-z0-9]{2,5}$")
SEED_MAX = 2**32 - 1  # worker contract: seed is an integer in 0..2^32-1
MAX_LINES = 2000  # worker contract: lines per tts job
JOB_TIMEOUT_MS = 20 * 60 * 1000  # the audio endpoint's execution timeout (20 min)
INFO_KEYS = ("model", "revision", "license", "worker_version")


def _seed(value: Any) -> int:
    """Seed checked against the worker contract before anything is submitted (a bad one would be billed)."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= SEED_MAX:
        raise ValueError(f"seed must be an integer in 0..{SEED_MAX}, got {value!r}")
    return value


def _language(code: Any) -> str:
    """Language checked against the worker contract (no "Auto" fallback remotely)."""
    if code not in Qwen3TTS.LANGUAGES:
        raise ValueError(f"unsupported language {code!r} for remote voices; supported: {sorted(Qwen3TTS.LANGUAGES)}")
    return code


def _key(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()[:24]


def _env_float(name: str, default: float) -> float:
    v = os.environ.get(name)
    return float(v) if v not in (None, "") else default


@dataclass
class AudioCostModel:
    """Cost model of paid audio jobs. NOT calibrated: real costs are unknown until a first paid audition.

    Every parameter can be overridden from the environment; the margin is deliberately wide.
    """
    price_eur_per_s: float = 0.0005  # IAS_RUNPOD_AUDIO_EUR_PER_S (USD counted 1:1 as EUR)
    tts_s_per_char: float = 0.04  # IAS_AUDIO_TTS_S_PER_CHAR: GPU seconds per character of speech
    design_s: float = 30.0  # IAS_AUDIO_DESIGN_S: GPU seconds of one voice_design job
    music_s_per_s: float = 0.5  # IAS_AUDIO_MUSIC_S_PER_S: GPU seconds per second of music
    cold_start_s: float = 90.0  # IAS_AUDIO_COLD_START_S: billed start-up per job (weights in the image)
    margin: float = 2.0  # IAS_AUDIO_MARGIN: multiplier on the whole estimate
    # batching limits: expected response size of a tts job (base64 of 24 kHz mono FLAC). A job whose
    # output crosses the worker's 8 MB cap is billed and returns nothing, so the plan is conservative.
    response_bytes_per_s: float = 30_000.0  # IAS_AUDIO_RESPONSE_BYTES_PER_S
    max_response_bytes: float = 6_000_000.0  # IAS_AUDIO_MAX_RESPONSE_BYTES (worker limit: 8 MB)
    max_job_speech_s: float = 150.0  # IAS_AUDIO_MAX_JOB_SPEECH_S: estimated speech per tts job
    calibrated: bool = field(default=False)

    @classmethod
    def from_env(cls) -> "AudioCostModel":
        d = cls()
        return cls(price_eur_per_s=_env_float("IAS_RUNPOD_AUDIO_EUR_PER_S", d.price_eur_per_s),
                   tts_s_per_char=_env_float("IAS_AUDIO_TTS_S_PER_CHAR", d.tts_s_per_char),
                   design_s=_env_float("IAS_AUDIO_DESIGN_S", d.design_s),
                   music_s_per_s=_env_float("IAS_AUDIO_MUSIC_S_PER_S", d.music_s_per_s),
                   cold_start_s=_env_float("IAS_AUDIO_COLD_START_S", d.cold_start_s),
                   margin=_env_float("IAS_AUDIO_MARGIN", d.margin),
                   response_bytes_per_s=_env_float("IAS_AUDIO_RESPONSE_BYTES_PER_S", d.response_bytes_per_s),
                   max_response_bytes=_env_float("IAS_AUDIO_MAX_RESPONSE_BYTES", d.max_response_bytes),
                   max_job_speech_s=_env_float("IAS_AUDIO_MAX_JOB_SPEECH_S", d.max_job_speech_s))

    def eur(self, gpu_seconds: float) -> float:
        return round(gpu_seconds * self.price_eur_per_s * self.margin, 4)

    @staticmethod
    def speech_s(text: str) -> float:
        """Generous length of a spoken line (10 characters per second), used to size tts jobs."""
        return max(1.0, len(text) / 10.0)


def decode_audio(data: bytes, fmt: str, dest: Path, channels: int) -> Path:
    """Compressed audio -> 16-bit PCM WAV at 48 kHz with ``channels`` channels, written atomically."""
    if not _FORMAT.match(fmt or ""):
        raise RunPodError(f"unexpected audio format {fmt!r}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = dest.with_name(f".{dest.stem}.{os.getpid()}.in.{fmt}")
    tmp = dest.with_name(f".{dest.stem}.{os.getpid()}.tmp.wav")
    try:
        write_atomic(src, data)
        r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-ar", str(RATE),
                            "-ac", str(channels), "-c:a", "pcm_s16le", str(tmp)], capture_output=True, text=True)
        if r.returncode != 0:
            raise RunPodError(f"cannot decode {fmt} audio: {r.stderr.strip()[-300:]}")
        os.replace(tmp, dest)
    finally:
        src.unlink(missing_ok=True)
        tmp.unlink(missing_ok=True)
    return dest


def _copy_atomic(src: Path, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.stem}.{os.getpid()}.tmp{dest.suffix}")
    shutil.copyfile(src, tmp)
    os.replace(tmp, dest)
    return dest


class _NoResubmit(Exception):
    """Raised instead of building a payload when only re-attaching is allowed (recovery)."""


class _RemoteAudio(RunPodJobClient):
    """Shared plumbing: configuration, content cache, job ledger and decoding of contract-1 outputs."""
    paid = True
    local = False
    RUN_POLICY = {"executionTimeout": JOB_TIMEOUT_MS}

    def __init__(self, endpoint_id: str | None = None, api_key: str | None = None, http: Http | None = None,
                 sleep: Callable[[float], None] = time.sleep, poll_s: float = 3.0, timeout_s: float = 3600.0,
                 cost: AudioCostModel | None = None, cache_dir: str | Path | None = None):
        self.cost = cost or AudioCostModel.from_env()
        self._init_client(endpoint=endpoint_id or os.environ.get("IAS_RUNPOD_AUDIO_ENDPOINT", ""),
                          api_key=api_key or os.environ.get("RUNPOD_API_KEY", ""),
                          price_eur_per_s=self.cost.price_eur_per_s, http=http, poll_s=poll_s,
                          timeout_s=timeout_s, sleep=sleep)
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.run_id: str | None = None

    # configuration ---------------------------------------------------------------
    def bind_run(self, run_id: str) -> None:
        """Run on whose behalf jobs are submitted or re-attached (recorded in the shared ledger).

        A cancelled run stops and settles only the jobs it owns (``serve.remote``): the audio ledger
        of a workdir is shared by every run, so a job of another (interrupted) run is left for that
        run or the next one to re-attach to.
        """
        self.run_id = run_id

    def _submit_tags(self) -> dict:
        return {"run_id": self.run_id, "owner": self.run_id} if self.run_id else {}

    def _reattach_tags(self) -> dict:
        return {"owner": self.run_id} if self.run_id else {}

    def available(self) -> bool:
        return bool(self.endpoint and self.api_key)

    def set_cache_dir(self, path: str | Path) -> None:
        """Bound by the pipeline to ``<workdir>/cache/audio`` (an explicit ``cache_dir`` wins)."""
        if self.cache_dir is None:
            self.cache_dir = Path(path)

    def _cache(self) -> Path:
        if self.cache_dir is None:
            raise RuntimeError(f"{self.id}: audio cache directory not set")
        return self.cache_dir

    def _ledger(self) -> JobLedger:
        return JobLedger(self._cache())

    # outputs ---------------------------------------------------------------------
    def _blob(self, obj: Any, what: str) -> tuple[bytes, str]:
        if not isinstance(obj, dict) or not isinstance(obj.get("b64"), str):
            raise RunPodError(f"{self.id}: missing {what} in the job output")
        return base64.b64decode(obj["b64"]), str(obj.get("format") or "")

    def _store(self, entry: dict, out: dict) -> None:
        """Write the outputs of a finished unit into the content cache (``entry["outputs"]``: slot -> path)."""
        cache = self._cache()
        task = entry["task"]
        info = {k: (out.get("info") or {}).get(k) for k in INFO_KEYS}
        for slot, rel in entry["outputs"].items():
            if task == "tts":
                data, fmt = self._blob((out.get("clips") or {}).get(slot.split("/", 1)[1]), f"clip {slot}")
                write_atomic(cache / f"{rel}.info.json", json.dumps(info, sort_keys=True).encode())
                decode_audio(data, fmt, cache / f"{rel}.wav", channels=1)  # the wav commits the entry
            elif task == "music":
                data, fmt = self._blob(out.get("audio"), "audio")
                write_atomic(cache / f"{rel}.info.json", json.dumps(info, sort_keys=True).encode())
                decode_audio(data, fmt, cache / f"{rel}.wav", channels=2)
            elif task == "voice_design":
                data, fmt = self._blob(out.get("audio"), "audio")
                if not _FORMAT.match(fmt):
                    raise RunPodError(f"unexpected audio format {fmt!r}")
                # kept verbatim: the contract sends the reference back as is (no format field)
                write_atomic(cache / f"{rel}.{fmt}", data)
                decode_audio(data, fmt, cache / f"{rel}.wav", channels=1)  # proves it decodes; for auditions
                meta = {"format": fmt, "text": entry["meta"]["ref_text"], "info": out.get("info") or {}}
                write_atomic(cache / f"{rel}.json", json.dumps(meta, sort_keys=True).encode())  # commit marker
            else:
                raise RunPodError(f"unknown audio task {task!r}")

    def _run_unit(self, ledger: JobLedger, key: str, task: str, payload: Callable[[], dict],
                  outputs: dict[str, str], touched: set[str], meta: dict | None = None) -> None:
        """One paid job for unit ``key`` (re-attaching to a saved one), outputs decoded into the cache."""
        entry = ledger.chunks.setdefault(key, {"task": task, "status": "pending", "jobs": [], "outputs": outputs,
                                               "meta": meta or {}})
        entry.update(task=task, status="pending", outputs=outputs, meta=meta or {})
        touched.add(key)
        cur, r, _ = self.attach_or_submit(entry["jobs"], payload, ledger.save)
        out = self.finish(cur, r, ledger.save)
        self._check_contract(cur, out)
        self._store(entry, out)
        entry["status"] = "done"
        ledger.save()

    @staticmethod
    def _check_contract(cur: dict, out: dict) -> None:
        contract = (out.get("info") or {}).get("contract")
        if contract != CONTRACT or isinstance(contract, bool):
            raise RunPodError(f"job {cur['id']}: worker reports contract {contract!r}, this client speaks {CONTRACT}")

    def _info(self, rel: str) -> dict:
        """Model, revision, license and worker version of a cached output (for the credits)."""
        p = self._cache() / f"{rel}.info.json"
        try:
            return json.loads(p.read_text())
        except (OSError, ValueError):
            return {}

    def _recover(self, ledger: JobLedger, touched: set[str]) -> None:
        """Re-attach to paid jobs left unfinished by a dead process (never submits anything).

        Their outputs land in the cache under their own content keys and their billing is reported
        with this call, so a crash between submit and result neither loses nor re-pays the work.
        """
        for key, entry in list(ledger.chunks.items()):
            jobs = entry.get("jobs") or []
            if entry.get("status") == "done" or not jobs or jobs[-1]["status"] not in ("submitted", "completed"):
                continue
            touched.add(key)

            def no_payload() -> dict:
                raise _NoResubmit()
            try:
                cur, r, _ = self.attach_or_submit(jobs, no_payload, ledger.save)
                out = self.finish(cur, r, ledger.save)
                self._check_contract(cur, out)
                self._store(entry, out)
                entry["status"] = "done"
            except _NoResubmit:
                entry["status"] = "lost"  # expired remote result: the work is simply missing again
            except RunPodError:
                entry["status"] = "failed"  # billed failure stays in the ledger; the caller may submit anew
            ledger.save()

    def _fail(self, exc: Exception, ledger: JobLedger, touched: set[str]) -> NoReturn:
        """Re-raise ``exc`` as a ``RunPodError`` carrying every billed job touched (the hub records them)."""
        billed = {"billed": ledger.billed()}
        if isinstance(exc, RunPodError):
            exc.partial_result = billed
            raise exc
        raise RunPodError(f"{type(exc).__name__}: {exc}", partial_result=billed) from exc


# --------------------------------------------------------------------------- voice
class RunPodQwen3TTS(_RemoteAudio):
    """Qwen3-TTS on RunPod: voice design once, then clone it for every line (same voices as local)."""
    id = "runpod.qwen3_tts"
    capability = Capability.TTS
    DESIGN_MODEL = Qwen3TTS.DESIGN_MODEL
    BASE_MODEL = Qwen3TTS.BASE_MODEL

    # keys ------------------------------------------------------------------------
    def voice(self, req: ProviderRequest) -> dict[str, Any]:
        lang = req.params.get("language", "en")
        design, desc = Qwen3TTS.design_for(req.identity)
        ref_text = Qwen3TTS.REF_TEXT.get(lang, Qwen3TTS.REF_TEXT["en"])
        seed = 0 if req.seed is None else req.seed  # checked by _validate before any submit
        ref_key = _key({"task": "voice_design", "description": desc, "language": lang, "ref_text": ref_text,
                        "seed": seed, "model": self.DESIGN_MODEL, "contract": CONTRACT})
        return {"design": design, "description": desc, "language": lang, "ref_text": ref_text, "seed": seed,
                "ref_key": ref_key}

    def line_key(self, req: ProviderRequest, voice: dict | None = None) -> str:
        v = voice or self.voice(req)
        return _key({"task": "tts", "text": req.prompt, "ref": v["ref_key"], "language": v["language"],
                     "seed": v["seed"], "model": self.BASE_MODEL, "contract": CONTRACT})

    def cached_clip(self, req: ProviderRequest) -> Path | None:
        """The cached 48 kHz WAV of this line, if it was already paid for (no network)."""
        if self.cache_dir is None:
            return None
        p = self.cache_dir / "tts" / f"{self.line_key(req)}.wav"
        return p if p.is_file() else None

    def _ref(self, voice: dict) -> tuple[Path, dict] | None:
        if self.cache_dir is None:
            return None
        meta_path = self.cache_dir / "ref" / f"{voice['ref_key']}.json"
        if not meta_path.is_file():
            return None
        meta = json.loads(meta_path.read_text())
        audio = meta_path.with_suffix(f".{meta['format']}")
        return (audio, meta) if audio.is_file() else None

    # planning --------------------------------------------------------------------
    def _plan(self, reqs: list[ProviderRequest]) -> dict[str, Any]:
        groups: dict[str, dict] = {}
        total, seen = 0, set()
        for req in reqs:
            v = self.voice(req)
            k = self.line_key(req, v)
            if k in seen:
                continue
            seen.add(k)
            total += 1
            if self.cache_dir is not None and (self.cache_dir / "tts" / f"{k}.wav").is_file():
                continue
            g = groups.setdefault(v["ref_key"], {"voice": v, "lines": []})
            g["lines"].append((k, req.prompt))
        for g in groups.values():
            g["jobs"] = self._split(g["lines"])
            g["needs_design"] = self._ref(g["voice"]) is None
        return {"groups": groups, "total": total}

    def _split(self, lines: list[tuple[str, str]]) -> list[list[tuple[str, str]]]:
        """Lines -> tts jobs: one job unless it would grow past the size limits.

        A job is cut before its estimated speech exceeds ``max_job_speech_s``, its expected response
        ``max_response_bytes`` (the worker bills and returns nothing past 8 MB), its request RunPod's
        10 MB, or its line count the worker's ``MAX_LINES``.
        """
        c = self.cost
        jobs: list[list[tuple[str, str]]] = []
        cur: list[tuple[str, str]] = []
        speech = req_bytes = 0.0
        ref_budget = 2_000_000  # a reference clip of a few seconds, base64, with a wide margin
        for k, text in lines:
            s = c.speech_s(text)
            rb = len(text.encode()) * 2 + 64
            if cur and (speech + s > c.max_job_speech_s or (speech + s) * c.response_bytes_per_s > c.max_response_bytes
                        or req_bytes + rb + ref_budget > MAX_RUN_BODY or len(cur) >= MAX_LINES):
                jobs.append(cur)
                cur, speech, req_bytes = [], 0.0, 0.0
            cur.append((k, text))
            speech += s
            req_bytes += rb
        if cur:
            jobs.append(cur)
        return jobs

    def estimate_batch(self, reqs: list[ProviderRequest]) -> dict[str, Any]:
        """Cost of the lines of ``reqs`` that are not cached yet (no network, nothing submitted)."""
        plan = self._plan(reqs)
        c = self.cost
        secs, missing, chars, jobs, designs = 0.0, 0, 0, 0, 0
        for g in plan["groups"].values():
            if g["needs_design"]:
                designs += 1
                secs += c.cold_start_s + c.design_s
            for job in g["jobs"]:
                jobs += 1
                secs += c.cold_start_s + sum(len(t) for _, t in job) * c.tts_s_per_char
            missing += len(g["lines"])
            chars += sum(len(t) for _, t in g["lines"])
        return {"provider": self.id, "paid": True, "eur": c.eur(secs) if missing else 0.0,
                "gpu_seconds": round(secs, 1) if missing else 0.0, "lines_total": plan["total"],
                "lines_cached": plan["total"] - missing, "lines_missing": missing, "chars": chars,
                "jobs": (jobs + designs) if missing else 0, "calibrated": c.calibrated}

    def estimate_eur(self, req: ProviderRequest) -> float:
        return self.estimate_batch([req])["eur"]

    def has_work(self, reqs: list[ProviderRequest]) -> bool:
        """Missing lines, or paid jobs of a dead process to re-attach to."""
        if self.estimate_batch(reqs)["lines_missing"]:
            return True
        if self.cache_dir is None or not (self.cache_dir / JobLedger.NAME).exists():
            return False
        return any(e.get("status") != "done" and e.get("jobs") and e["jobs"][-1]["status"] in ("submitted", "completed")
                   for e in self._ledger().chunks.values())

    # paid work -------------------------------------------------------------------
    def prefetch(self, reqs: list[ProviderRequest]) -> list[dict]:
        """Generate every missing line of ``reqs`` (voice design first if needed) in as few jobs as possible.

        Returns the billed remote jobs touched (``{"id", "cost_eur", "billed_ms"}``) for
        ``Store.commit_billed``; on failure raises ``RunPodError`` whose ``partial_result["billed"]``
        carries the same, so a failed but billed job is still recorded.
        """
        ledger = self._ledger()
        touched: set[str] = set()
        try:
            for req in reqs:  # the worker rejects these only after billing: check them first
                v = self.voice(req)
                _language(v["language"])
                _seed(v["seed"])
            self._recover(ledger, touched)
            for g in self._plan(reqs)["groups"].values():
                v = g["voice"]
                if g["needs_design"]:
                    self._run_unit(ledger, f"voice_design-{v['ref_key']}", "voice_design",
                                   lambda v=v: {"task": "voice_design", "contract": CONTRACT,
                                                "description": v["description"], "language": v["language"],
                                                "ref_text": v["ref_text"], "seed": v["seed"]},
                                   {"audio": f"ref/{v['ref_key']}"}, touched, meta={"ref_text": v["ref_text"]})
                ref = self._ref(v)
                if ref is None:
                    raise RunPodError(f"{self.id}: voice reference {v['ref_key']} missing after design")
                for job in g["jobs"]:
                    ids = sorted(k for k, _ in job)

                    def payload(job=job, ref=ref, v=v) -> dict:
                        return {"task": "tts", "contract": CONTRACT, "language": v["language"], "seed": v["seed"],
                                "ref": {"b64": base64.b64encode(ref[0].read_bytes()).decode(),
                                        "text": ref[1]["text"]},
                                "lines": [{"id": k, "text": t} for k, t in job]}
                    self._run_unit(ledger, "tts-" + _key({"ref": v["ref_key"], "lines": ids}), "tts", payload,
                                   {f"clips/{k}": f"tts/{k}" for k in ids}, touched)
        except Exception as exc:  # (a dying process raises past this: what resuming needs is on disk)
            self._fail(exc, ledger, touched)
        return ledger.billed()

    def run(self, req: ProviderRequest) -> ProviderResult:
        v = self.voice(req)
        billed: list[dict] = []
        if self.cached_clip(req) is None:
            billed = self.prefetch([req])
        src = self.cached_clip(req)
        if src is None:
            raise RunPodError(f"{self.id}: clip {req.params.get('clip_id')} missing after generation",
                              partial_result={"billed": billed})
        out = _copy_atomic(src, Path(req.out_dir) / f"{req.params['clip_id']}.wav")
        with wave.open(str(out), "rb") as w:
            dur = w.getnframes() / float(w.getframerate())
        key = self.line_key(req, v)
        return ProviderResult(outputs=[out], data={"voice": req.identity, "qwen_design": v["design"],
                                                   "reference": v["ref_key"], "cache_key": key,
                                                   "duration_s": round(dur, 3), "worker": self._info(f"tts/{key}")},
                              actual_cost_eur=round(sum(b["cost_eur"] or 0 for b in billed), 6), billed=billed,
                              license_spdx="Apache-2.0")


# --------------------------------------------------------------------------- music
class RunPodAceStepMusic(_RemoteAudio):
    """ACE-Step 1.5 score on RunPod: same captions as the local engine, trimmed with a fade to the film."""
    id = "runpod.ace_step_music"
    capability = Capability.MUSIC
    MODEL = "ACE-Step/acestep-v15-turbo"
    STEPS = 8

    def spec(self, req: ProviderRequest) -> dict[str, Any]:
        dur = float(req.params.get("duration_s", 10))
        gen = int(min(AceStepMusic.MAX_S, max(AceStepMusic.MIN_S, math.ceil(dur) + AceStepMusic.TAIL_S)))
        caption = AceStepMusic().caption_for(req.params)
        seed, steps = (req.seed or 42), int(req.params.get("steps", self.STEPS))  # seed: as local, checked in run
        key = _key({"task": "music", "caption": caption, "duration_s": gen, "seed": seed, "steps": steps,
                    "model": self.MODEL, "contract": CONTRACT})
        return {"duration_s": dur, "generate_s": gen, "caption": caption, "seed": seed, "steps": steps, "key": key}

    def cached_track(self, req: ProviderRequest) -> Path | None:
        if self.cache_dir is None:
            return None
        p = self.cache_dir / "music" / f"{self.spec(req)['key']}.wav"
        return p if p.is_file() else None

    def estimate_detail(self, req: ProviderRequest) -> dict[str, Any]:
        s = self.spec(req)
        cached = self.cached_track(req) is not None
        secs = 0.0 if cached else self.cost.cold_start_s + s["generate_s"] * self.cost.music_s_per_s
        return {"provider": self.id, "paid": True, "eur": self.cost.eur(secs), "gpu_seconds": round(secs, 1),
                "cached": cached, "duration_s": round(s["duration_s"], 3), "generate_s": s["generate_s"],
                "calibrated": self.cost.calibrated}

    def estimate_eur(self, req: ProviderRequest) -> float:
        return self.estimate_detail(req)["eur"]

    def run(self, req: ProviderRequest) -> ProviderResult:
        s = self.spec(req)
        billed: list[dict] = []
        if self.cached_track(req) is None:
            ledger = self._ledger()
            touched: set[str] = set()
            try:
                _seed(s["seed"])  # the worker would reject it only after billing
                if not 1 <= s["steps"] <= 200:
                    raise ValueError(f"steps must be in 1..200, got {s['steps']}")
                self._recover(ledger, touched)
                if self.cached_track(req) is None:
                    self._run_unit(ledger, f"music-{s['key']}", "music",
                                   lambda: {"task": "music", "contract": CONTRACT, "caption": s["caption"],
                                            "duration_s": s["generate_s"], "seed": s["seed"], "steps": s["steps"]},
                                   {"audio": f"music/{s['key']}"}, touched)
            except Exception as exc:
                self._fail(exc, ledger, touched)
            billed = ledger.billed()
        src = self.cached_track(req)
        out_dir = Path(req.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"music-{req.params.get('mood', 'score')}.wav"
        tmp = out.with_name(f".{out.stem}.{os.getpid()}.tmp.wav")
        fade_at = max(0.0, s["duration_s"] - AceStepMusic.FADE_S)
        r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-t", f"{s['duration_s']:.3f}",
                            "-af", f"afade=t=out:st={fade_at:.3f}:d={AceStepMusic.FADE_S}", "-ar", str(RATE),
                            "-ac", "2", "-c:a", "pcm_s16le", str(tmp)], capture_output=True, text=True)
        if r.returncode != 0:
            tmp.unlink(missing_ok=True)
            raise RunPodError(f"cannot trim the music track: {r.stderr.strip()[-300:]}",
                              partial_result={"billed": billed})
        os.replace(tmp, out)
        return ProviderResult(outputs=[out], data={"mood": req.params.get("mood"), "caption": s["caption"],
                                                   "generated_s": s["generate_s"], "cache_key": s["key"],
                                                   "worker": self._info(f"music/{s['key']}")},
                              actual_cost_eur=round(sum(b["cost_eur"] or 0 for b in billed), 6), billed=billed,
                              license_spdx="MIT")


def remote_audio_providers() -> list[_RemoteAudio]:
    return [RunPodQwen3TTS(), RunPodAceStepMusic()]
