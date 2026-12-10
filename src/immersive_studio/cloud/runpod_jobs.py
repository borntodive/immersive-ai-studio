"""Shared client for paid RunPod serverless jobs (render and audio endpoints).

One place implements the T1 rules every paid remote job follows:

* the remote job id is written to an on-disk ledger (atomically) BEFORE polling starts,
  so a crash can never orphan a paid job;
* a restarted process re-attaches to the saved job instead of submitting (and paying) again;
  only a 404 on ``/status`` (job unknown or its result expired) allows a new submission;
* the billed time of every terminal job (failed ones included) is kept, so the caller can
  settle its cost ledger idempotently by remote job id (``Store.commit_billed``);
* there is no retry loop: one call submits at most one job.

API: https://docs.runpod.io/serverless/endpoints/operation-reference
  POST /v2/{endpoint}/run  {"input": ...}  -> {"id", "status"}
  GET  /v2/{endpoint}/status/{id}          -> {"status", "output", "executionTime", "delayTime", ...}
  POST /v2/{endpoint}/cancel/{id}
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

Http = Callable[[str, str, dict, bytes | None], dict]
API = "https://api.runpod.ai/v2"
TERMINAL_FAIL = {"FAILED", "CANCELLED", "TIMED_OUT", "ERROR"}
UA = "immersive-ai-studio/0.1 (+https://github.com/borntodive/immersive-ai-studio)"
# RunPod refuses /run bodies above 10 MB; keep a margin for headers and encoding
MAX_RUN_BODY = 9_500_000


class RunPodError(RuntimeError):
    """A RunPod failure. ``partial_result`` carries the cost already incurred (``{"billed": [...], ...}``)."""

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


def write_atomic(path: Path, data: bytes) -> None:
    """Write via a sibling temp file + fsync + os.replace (the temp name never ends like the target)."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


class JobLedger:
    """Per-unit record of paid RunPod jobs, persisted as ``runpod_jobs.json`` in a directory.

    A unit (a render chunk, an audio batch) is keyed by a deterministic content key and holds
    ``jobs``: every remote job submitted for it, ``{"id", "endpoint", "status", "billed_ms",
    "cost_eur"}`` plus optional client tags (the shared audio ledger adds ``run_id``, the run that
    submitted the job, and ``owner``, the run that last submitted or re-attached to it; entries
    written before these tags existed simply lack them). The remote job id is written *before* polling starts and its billed time as
    soon as a terminal status reports it. A restarted process therefore re-attaches to running
    jobs, skips finished units and never loses the record of a paid job.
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
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(self.path, json.dumps(self.data, indent=1, sort_keys=True).encode())

    def billed(self, keys: list[str] | set[str] | None = None) -> list[dict]:
        """Every remote job billed for this ledger (or only for units ``keys``): ``{"id", "cost_eur", "billed_ms"}``."""
        return [{"id": f"{j['endpoint']}/{j['id']}", "cost_eur": j["cost_eur"], "billed_ms": j["billed_ms"]}
                for k, c in self.chunks.items() if keys is None or k in keys
                for j in c["jobs"] if j.get("billed_ms") is not None]


class RunPodJobClient:
    """Submit / poll / re-attach / bill paid jobs on one RunPod serverless endpoint.

    Subclasses (``RunPodBackend``, the remote audio providers) set ``endpoint``, ``api_key``,
    ``price`` (EUR per billed second), ``http``, ``poll_s``, ``timeout_s`` and ``sleep``.
    """

    RUN_POLICY: dict | None = None  # optional ``policy`` of every /run body (e.g. executionTimeout in ms)
    endpoint: str
    api_key: str
    price: float
    http: Http
    poll_s: float
    timeout_s: float
    sleep: Callable[[float], None]

    def _init_client(self, *, endpoint: str, api_key: str, price_eur_per_s: float, http: Http | None,
                     poll_s: float, timeout_s: float, sleep: Callable[[float], None]) -> None:
        self.endpoint, self.api_key, self.price = endpoint, api_key, float(price_eur_per_s)
        self.http = http or _urllib_http
        self.poll_s, self.timeout_s, self.sleep = poll_s, timeout_s, sleep

    # transport -------------------------------------------------------------------
    def _headers(self) -> dict:
        return {"authorization": f"Bearer {self.api_key}", "content-type": "application/json"}

    def _submit(self, payload: dict) -> str:
        req: dict[str, Any] = {"input": payload}
        if self.RUN_POLICY:
            req["policy"] = dict(self.RUN_POLICY)
        body = json.dumps(req).encode()
        if len(body) > MAX_RUN_BODY:
            raise RunPodError("job payload exceeds RunPod /run 10 MB limit; reduce the job size or split it")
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

    # job ownership ---------------------------------------------------------------
    def _submit_tags(self) -> dict:
        """Extra fields stamped on a job entry this client submits (none by default)."""
        return {}

    def _reattach_tags(self) -> dict:
        """Extra fields written on a saved job entry before re-attaching to it (none by default)."""
        return {}

    # one paid unit ---------------------------------------------------------------
    def attach_or_submit(self, jobs: list[dict], payload: dict | Callable[[], dict],
                         save: Callable[[], None]) -> tuple[dict, dict, int]:
        """Wait for the unit's saved remote job, or submit one new job if there is none to re-attach to.

        ``jobs`` is the unit's job list inside a ledger and ``save`` persists that ledger; the new
        job id is saved before polling. Returns ``(job entry, final status response, newly billed
        ms)``; billing is recorded on the entry (``billed_ms``, ``cost_eur``) but the entry status is
        left to :meth:`finish`. ``payload`` may be a callable, so it is built only when needed.
        """
        cur = jobs[-1] if jobs else None
        r = None
        if cur is not None and cur["status"] in ("submitted", "completed"):
            # re-attach to the saved remote job instead of paying for a new one
            tags = self._reattach_tags()
            if tags and any(cur.get(k) != v for k, v in tags.items()):
                cur.update(tags)
                save()  # the new owner is on disk before waiting
            try:
                r = self._poll(cur["endpoint"], cur["id"])
            except RunPodError as exc:
                if exc.status != 404:
                    raise  # transient or unknown error: keep the saved id for the next attempt
                cur["status"] = "lost"  # unknown/expired remote job: only now may a new one be paid
                save()
        if r is None:
            body = payload() if callable(payload) else payload
            cur = {"id": self._submit(body), "endpoint": self.endpoint, "status": "submitted",
                   "billed_ms": None, "cost_eur": None, **self._submit_tags()}
            jobs.append(cur)
            save()  # job id on disk BEFORE waiting: a crash can no longer orphan it
            r = self._poll(self.endpoint, cur["id"])
        new_ms = 0
        if cur.get("billed_ms") is None:
            new_ms = self._billed_ms(r)
            cur["billed_ms"], cur["cost_eur"] = new_ms, round(new_ms / 1000.0 * self.price, 6)
        return cur, r, new_ms

    @staticmethod
    def finish(cur: dict, r: dict, save: Callable[[], None]) -> dict:
        """Mark the job ``completed`` and return its output, or ``failed`` and raise (billing stays recorded)."""
        st = r.get("status")
        out = r.get("output") or {}
        if st != "COMPLETED" or not isinstance(out, dict) or "error" in out:
            cur["status"] = "failed"
            save()
            err = r.get("error") or (out.get("error") if isinstance(out, dict) else out)
            raise RunPodError(f"job {cur['id']} {st}: {err}")
        cur["status"] = "completed"
        save()
        return out
