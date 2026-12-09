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
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from ..core.uss import SceneSpec

Http = Callable[[str, str, dict, bytes | None], dict]
API = "https://api.runpod.ai/v2"
TERMINAL_FAIL = {"FAILED", "CANCELLED", "TIMED_OUT", "ERROR"}
EYE_TAGS = {0: "mono", -1: "left", 1: "right"}


UA = "immersive-ai-studio/0.1 (+https://github.com/borntodive/immersive-ai-studio)"


class RunPodError(RuntimeError):
    """A RunPod failure. ``partial_result`` carries the cost already incurred (see ``render_frames``)."""

    def __init__(self, msg: str, *, status: int | None = None, partial_result: dict | None = None):
        super().__init__(msg)
        self.status = status  # HTTP status code, when the error comes from the transport
        self.partial_result = partial_result


def _urllib_http(method: str, url: str, headers: dict, body: bytes | None) -> dict:
    # explicit User-Agent: the default "Python-urllib" one is refused by some CDN edges
    req = urllib.request.Request(url, data=body, method=method, headers={"user-agent": UA, **headers})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        raise RunPodError(f"{method} {url} -> {exc.code}: {exc.read()[:300]!r}", status=exc.code) from None


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_atomic(path: Path, data: bytes) -> None:
    """Write via a sibling temp file + os.replace (never named ``*.png``, so frame globs ignore it)."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


class JobLedger:
    """Per-chunk record of paid RunPod jobs, persisted next to the frames (``runpod_jobs.json``).

    A remote job id is written *before* polling starts, its billed time as soon as a terminal
    status reports it, and the chunk is marked ``done`` only once all its frames are on disk. A
    restarted process therefore re-attaches to running jobs, skips finished chunks and never loses
    the record of a paid job.
    """

    NAME = "runpod_jobs.json"
    VERSION = 1

    def __init__(self, out_dir: Path):
        self.path = Path(out_dir) / self.NAME
        self.data: dict[str, Any] = {"version": self.VERSION, "chunks": {}}
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text())
            except (OSError, ValueError) as exc:  # never treat a damaged ledger as empty: it would re-pay
                raise RunPodError(f"unreadable RunPod job ledger {self.path}: {exc}") from None
            if not isinstance(data, dict) or data.get("version") != self.VERSION:
                raise RunPodError(f"unsupported RunPod job ledger {self.path}")
            self.data = data

    @property
    def chunks(self) -> dict[str, dict]:
        return self.data["chunks"]

    def save(self) -> None:
        _write_atomic(self.path, json.dumps(self.data, indent=1, sort_keys=True).encode())

    def billed(self) -> list[dict]:
        """Every remote job ever billed for this output dir: ``{"id", "cost_eur", "billed_ms"}``."""
        return [{"id": f"{j['endpoint']}/{j['id']}", "cost_eur": j["cost_eur"], "billed_ms": j["billed_ms"]}
                for c in self.chunks.values() for j in c["jobs"] if j.get("billed_ms") is not None]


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

    def _poll(self, endpoint: str, job_id: str) -> dict:
        """Poll until the job is terminal; returns the final status response (COMPLETED or a failure)."""
        t0 = time.monotonic()
        while True:
            r = self.http("GET", f"{API}/{endpoint}/status/{job_id}", self._headers(), None)
            st = r.get("status")
            if st == "COMPLETED" or st in TERMINAL_FAIL:
                return r
            if time.monotonic() - t0 > self.timeout_s:
                self.http("POST", f"{API}/{endpoint}/cancel/{job_id}", self._headers(), b"{}")
                return {"status": "TIMED_OUT", "error": f"timed out after {self.timeout_s}s (cancelled)"}
            self.sleep(self.poll_s)

    @staticmethod
    def _billed_ms(r: dict) -> int:
        # conservative: delayTime includes cold start (billed) and queueing (not billed)
        return int(r.get("executionTime") or 0) + int(r.get("delayTime") or 0)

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
                cur = entry["jobs"][-1] if entry["jobs"] else None
                r = None
                if cur is not None and cur["status"] in ("submitted", "completed"):
                    # re-attach to the saved remote job instead of paying for a new one
                    try:
                        r = self._poll(cur["endpoint"], cur["id"])
                    except RunPodError as exc:
                        if exc.status != 404:
                            raise  # transient or unknown error: keep the saved id for the next attempt
                        cur["status"] = "lost"  # unknown/expired remote job: only now may a new one be paid
                        ledger.save()
                if r is None:
                    cur = {"id": self._submit(job), "endpoint": self.endpoint, "status": "submitted",
                           "billed_ms": None, "cost_eur": None}
                    entry["jobs"].append(cur)
                    ledger.save()  # job id on disk BEFORE waiting: a crash can no longer orphan it
                    r = self._poll(self.endpoint, cur["id"])
                st = r.get("status")
                if cur.get("billed_ms") is None:
                    ms = self._billed_ms(r)
                    cur["billed_ms"], cur["cost_eur"] = ms, round(ms / 1000.0 * self.price, 6)
                    new_ms += ms
                    new_cost += cur["cost_eur"]
                out = r.get("output") or {}
                if st != "COMPLETED" or not isinstance(out, dict) or "error" in out:
                    cur["status"] = "failed"
                    ledger.save()
                    err = r.get("error") or (out.get("error") if isinstance(out, dict) else out)
                    raise RunPodError(f"job {cur['id']} {st}: {err}")
                cur["status"] = "completed"
                ledger.save()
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
