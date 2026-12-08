"""RunPod serverless GPU backend (on-demand, paid, capped).

The local worker submits Blender render jobs to a RunPod Serverless endpoint
running ``immersive_studio.workers.runpod_handler`` (see ``docker/gpu-worker``),
polls until completion and writes the returned frames to disk. Nothing runs and
nothing is spent unless ``RUNPOD_API_KEY`` and ``IAS_RUNPOD_ENDPOINT`` are set
*and* the pipeline's CostGuard authorises the estimate (``allow_paid``).

API: https://docs.runpod.io/serverless/endpoints/operation-reference
  POST /v2/{endpoint}/run  {"input": ...}  -> {"id", "status"}
  GET  /v2/{endpoint}/status/{id}          -> {"status", "output", "executionTime", ...}
  POST /v2/{endpoint}/cancel/{id}
"""
from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from ..core.uss import SceneSpec

Http = Callable[[str, str, dict, bytes | None], dict]
API = "https://api.runpod.ai/v2"
TERMINAL_FAIL = {"FAILED", "CANCELLED", "TIMED_OUT", "ERROR"}


UA = "immersive-ai-studio/0.1 (+https://github.com/borntodive/immersive-ai-studio)"


class RunPodError(RuntimeError):
    pass


def _urllib_http(method: str, url: str, headers: dict, body: bytes | None) -> dict:
    # explicit User-Agent: the default "Python-urllib" one is refused by some CDN edges
    req = urllib.request.Request(url, data=body, method=method, headers={"user-agent": UA, **headers})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        raise RunPodError(f"{method} {url} -> {exc.code}: {exc.read()[:300]!r}") from None


class RunPodBackend:
    id = "runpod"
    paid = True

    def __init__(self, endpoint_id: str | None = None, api_key: str | None = None,
                 price_eur_per_s: float | None = None, http: Http | None = None, poll_s: float = 5.0,
                 timeout_s: float = 3 * 3600, chunk_frames: int = 6, cold_start_s: float = 60.0,
                 s_per_mpix_100spp: float = 1.5, sleep: Callable[[float], None] = time.sleep):
        self.endpoint = endpoint_id or os.environ.get("IAS_RUNPOD_ENDPOINT", "")
        self.api_key = api_key or os.environ.get("RUNPOD_API_KEY", "")
        # Default ~ 24 GB-class flex worker; verify against runpod.io/pricing and set IAS_RUNPOD_EUR_PER_S.
        self.price = float(price_eur_per_s or os.environ.get("IAS_RUNPOD_EUR_PER_S", 0.0005))
        self.http = http or _urllib_http
        self.poll_s, self.timeout_s, self.chunk = poll_s, timeout_s, max(1, chunk_frames)
        self.cold_start_s, self.s_per_mpix_100spp = cold_start_s, s_per_mpix_100spp
        self.sleep = sleep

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

    # transport -------------------------------------------------------------------
    def _headers(self) -> dict:
        return {"authorization": f"Bearer {self.api_key}", "content-type": "application/json"}

    def _submit(self, payload: dict) -> str:
        body = json.dumps({"input": payload}).encode()
        if len(body) > 9_500_000:
            raise RunPodError("job payload exceeds RunPod /run 10 MB limit; reduce scene size or chunk")
        r = self.http("POST", f"{API}/{self.endpoint}/run", self._headers(), body)
        if "id" not in r:
            raise RunPodError(f"unexpected /run response: {r}")
        return r["id"]

    def _wait(self, job_id: str) -> dict:
        t0 = time.monotonic()
        while True:
            r = self.http("GET", f"{API}/{self.endpoint}/status/{job_id}", self._headers(), None)
            st = r.get("status")
            if st == "COMPLETED":
                return r
            if st in TERMINAL_FAIL:
                raise RunPodError(f"job {job_id} {st}: {r.get('error') or r.get('output')}")
            if time.monotonic() - t0 > self.timeout_s:
                self.http("POST", f"{API}/{self.endpoint}/cancel/{job_id}", self._headers(), b"{}")
                raise RunPodError(f"job {job_id} timed out after {self.timeout_s}s (cancelled)")
            self.sleep(self.poll_s)

    # render ----------------------------------------------------------------------
    def render_frames(self, spec: SceneSpec, *, projection, eyes, width, height, frames, out_dir,
                      supersample=1, quality=None, textures=None) -> dict[str, Any]:
        from .base import BlenderBackend, digest_dir
        if not self.available():
            raise RunPodError("RunPod not configured (RUNPOD_API_KEY, IAS_RUNPOD_ENDPOINT)")
        out_dir = Path(out_dir)
        frames = list(frames)
        exec_ms = 0
        for i in range(0, len(frames), self.chunk):
            chunk = frames[i:i + self.chunk]
            job = BlenderBackend.job(spec, projection=projection, eyes=eyes, width=width, height=height,
                                     frames=chunk, out_dir="/tmp/ias-out", quality=quality or {},
                                     textures=textures)
            # local paths mean nothing on the worker: ship the (licensed, hashed) images inline
            job["textures_b64"] = {k: {"name": Path(v).name, "b64": base64.b64encode(Path(v).read_bytes()).decode()}
                                   for k, v in job.pop("textures").items()}
            res = self._wait(self._submit(job))
            # conservative: delayTime includes cold start (billed) and queueing (not billed)
            exec_ms += int(res.get("executionTime", 0)) + int(res.get("delayTime", 0))
            out = res.get("output") or {}
            if "error" in out:
                raise RunPodError(out["error"])
            for eye_tag, files in out.get("frames", {}).items():
                d = out_dir / eye_tag
                d.mkdir(parents=True, exist_ok=True)
                for name, b64 in files.items():
                    (d / name).write_bytes(base64.b64decode(b64))
        cost = round(exec_ms / 1000.0 * self.price, 4)
        return {"backend": self.id, "dir": str(out_dir), "digests": digest_dir(out_dir, eyes),
                "render_seconds": exec_ms / 1000.0, "cost_eur": cost}
