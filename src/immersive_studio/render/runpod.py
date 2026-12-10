"""RunPod serverless GPU backend (on-demand, paid, capped).

The local worker submits Blender render jobs to a RunPod Serverless endpoint
running ``immersive_studio.workers.runpod_handler`` (see ``docker/gpu-worker``),
polls until completion and writes the returned frames to disk. Nothing runs and
nothing is spent unless ``RUNPOD_API_KEY`` and ``IAS_RUNPOD_ENDPOINT`` are set
*and* the pipeline's CostGuard authorises the estimate (``allow_paid``).

A paid job is never lost and never paid twice: each chunk's remote job id is
persisted (``runpod_jobs.json`` in the output dir) before polling, a restarted
render re-attaches to it, chunks already on disk are skipped, and the billed time
of every remote job is kept so the caller can reconcile its cost ledger.

API: https://docs.runpod.io/serverless/endpoints/operation-reference
  POST /v2/{endpoint}/run  {"input": ...}  -> {"id", "status"}
  GET  /v2/{endpoint}/status/{id}          -> {"status", "output", "executionTime", ...}
  POST /v2/{endpoint}/cancel/{id}
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Callable

from ..cloud.runpod_jobs import (API, TERMINAL_FAIL, UA, Http, JobLedger, RunPodError,  # noqa: F401 (re-exported)
                                 RunPodJobClient, _urllib_http)
from ..cloud.runpod_jobs import write_atomic as _write_atomic
from ..core.uss import SceneSpec

EYE_TAGS = {0: "mono", -1: "left", 1: "right"}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class RunPodBackend(RunPodJobClient):
    id = "runpod"
    paid = True

    def __init__(self, endpoint_id: str | None = None, api_key: str | None = None,
                 price_eur_per_s: float | None = None, http: Http | None = None, poll_s: float = 5.0,
                 timeout_s: float = 3 * 3600, chunk_frames: int = 6, cold_start_s: float = 60.0,
                 s_per_mpix_100spp: float = 1.5, sleep: Callable[[float], None] = time.sleep):
        # Default ~ 24 GB-class flex worker; verify against runpod.io/pricing and set IAS_RUNPOD_EUR_PER_S.
        self._init_client(endpoint=endpoint_id or os.environ.get("IAS_RUNPOD_ENDPOINT", ""),
                          api_key=api_key or os.environ.get("RUNPOD_API_KEY", ""),
                          price_eur_per_s=float(price_eur_per_s or os.environ.get("IAS_RUNPOD_EUR_PER_S", 0.0005)),
                          http=http, poll_s=poll_s, timeout_s=timeout_s, sleep=sleep)
        self.chunk = max(1, chunk_frames)
        self.cold_start_s, self.s_per_mpix_100spp = cold_start_s, s_per_mpix_100spp

    # contract ------------------------------------------------------------------
    def available(self) -> bool:
        return bool(self.endpoint and self.api_key)

    def supports(self, projection: str) -> bool:
        return projection in ("perspective", "equirect360", "equirect180", "fisheye180")

    def estimate_seconds(self, *, width: int, height: int, frames: int, eyes: int, quality: dict) -> float:
        mpix = width * height / 1e6
        per_frame = self.s_per_mpix_100spp * mpix * max(quality.get("samples", 32), 1) / 100.0 + 1.0
        chunks = -(-frames // self.chunk)
        return chunks * 5.0 + self.cold_start_s + frames * eyes * per_frame

    def estimate_eur(self, *, width: int, height: int, frames: int, eyes: int, quality: dict) -> float:
        secs = self.estimate_seconds(width=width, height=height, frames=frames, eyes=eyes, quality=quality)
        return round(secs * self.price * 1.2, 4)  # 20 % safety margin

    def health(self) -> dict:
        """GET /health: worker and queue counts (free, runs no job)."""
        return self.http("GET", f"{API}/{self.endpoint}/health", self._headers(), None)

    # render ----------------------------------------------------------------------
    @staticmethod
    def _chunk_job(spec, chunk, *, projection, eyes, width, height, quality, textures) -> tuple[str, dict]:
        """The /run payload for one chunk and its deterministic key (local paths are not hashed)."""
        from .base import BlenderBackend
        job = BlenderBackend.job(spec, projection=projection, eyes=eyes, width=width, height=height,
                                 frames=chunk, out_dir="/tmp/ias-out", quality=quality or {}, textures=textures)
        # local paths mean nothing on the worker: ship the (licensed, hashed) images inline
        blobs = {k: (Path(v).name, Path(v).read_bytes()) for k, v in job.pop("textures").items()}
        key = _sha256(json.dumps({"job": job, "textures": {k: _sha256(b) for k, (_, b) in blobs.items()}},
                                 sort_keys=True, default=str).encode())[:24]
        job["textures_b64"] = {k: {"name": n, "b64": base64.b64encode(b).decode()} for k, (n, b) in blobs.items()}
        return key, job

    @staticmethod
    def _frames_on_disk(out_dir: Path, entry: dict) -> bool:
        files = entry.get("files") or {}
        return bool(files) and all((out_dir / rel).is_file() and _sha256((out_dir / rel).read_bytes()) == digest
                                   for rel, digest in files.items())

    def render_frames(self, spec: SceneSpec, *, projection, eyes, width, height, frames, out_dir,
                      supersample=1, quality=None, textures=None) -> dict[str, Any]:
        """Render ``frames`` in chunks on RunPod, resumable and never paying twice for a chunk.

        ``cost_eur``/``render_seconds`` cover only the remote jobs whose billing *this call* observed;
        ``billed`` lists every remote job ever billed for ``out_dir`` (``{"id", "cost_eur",
        "billed_ms"}``) so the caller can reconcile its cost ledger idempotently by remote job id,
        including jobs billed by an earlier process that died before reporting them. On failure the
        raised ``RunPodError.partial_result`` carries the same fields.
        """
        from .base import digest_dir
        if not self.available():
            raise RunPodError("RunPod not configured (RUNPOD_API_KEY, IAS_RUNPOD_ENDPOINT)")
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        ledger = JobLedger(out_dir)
        frames = list(frames)
        new_ms, new_cost = 0, 0.0

        def summary() -> dict[str, Any]:
            return {"backend": self.id, "dir": str(out_dir), "render_seconds": new_ms / 1000.0,
                    "cost_eur": round(new_cost, 4), "billed": ledger.billed()}

        try:
            for i in range(0, len(frames), self.chunk):
                chunk = frames[i:i + self.chunk]
                key, job = self._chunk_job(spec, chunk, projection=projection, eyes=eyes, width=width,
                                           height=height, quality=quality, textures=textures)
                entry = ledger.chunks.setdefault(key, {"frames": chunk, "eyes": list(eyes), "status": "pending",
                                                       "jobs": [], "files": {}})
                if entry["status"] == "done" and self._frames_on_disk(out_dir, entry):
                    continue  # paid for and on disk: no HTTP call at all
                entry["status"] = "pending"
                # re-attach to the chunk's saved remote job, or pay for exactly one new job
                cur, r, ms = self.attach_or_submit(entry["jobs"], job, ledger.save)
                new_ms += ms
                new_cost += round(ms / 1000.0 * self.price, 6)
                out = self.finish(cur, r, ledger.save)
                files: dict[str, str] = {}
                for eye_tag, eye_files in (out.get("frames") or {}).items():
                    if eye_tag not in EYE_TAGS.values():
                        raise RunPodError(f"job {cur['id']}: unexpected eye {eye_tag!r}")
                    d = out_dir / eye_tag
                    d.mkdir(parents=True, exist_ok=True)
                    for name, b64 in eye_files.items():
                        if Path(name).name != name or not name.endswith(".png"):
                            raise RunPodError(f"job {cur['id']}: unexpected frame name {name!r}")
                        data = base64.b64decode(b64)
                        _write_atomic(d / name, data)
                        files[f"{eye_tag}/{name}"] = _sha256(data)
                for e in eyes:  # "done" means every requested frame of every eye is on disk
                    got = sum(1 for rel in files if rel.startswith(EYE_TAGS[e] + "/"))
                    if got != len(chunk):
                        raise RunPodError(f"job {cur['id']}: {got}/{len(chunk)} {EYE_TAGS[e]} frames returned")
                entry["files"], entry["status"] = files, "done"
                ledger.save()
        except RunPodError as exc:
            if exc.partial_result is None:
                exc.partial_result = summary()
            raise
        except Exception as exc:
            raise RunPodError(f"{type(exc).__name__}: {exc}", partial_result=summary()) from exc
        return {**summary(), "digests": digest_dir(out_dir, eyes)}
