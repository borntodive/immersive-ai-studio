"""Cancel the paid RunPod jobs of a cancelled run and settle them (T1 rules), best effort.

Called by the run supervisor only after the run's whole process group is dead, so this is the
only writer of the job ledgers. A unit is "in flight" when its last remote job is ``submitted``
in a ledger written by T1/T3:

* render: ``runpod_jobs.json`` in the frame directory of each paid render job of the run;
* audio: ``<workdir>/cache/audio/runpod_jobs.json``, shared by every run of the workdir. Only jobs
  whose ``owner`` is the cancelled run (it submitted them or re-attached to them) are touched; a job
  without an owner (written before 1.3.0) or owned by another run is left ``submitted`` for that run
  or the next one to re-attach to, and its billing is never attributed to the cancelled run.

For each one: ``POST /cancel/{id}``, then ``GET /status/{id}`` (short timeouts, a few tries).
* terminal failure (``CANCELLED`` and the like): billed time recorded on the ledger entry, which is
  marked ``failed`` (a re-run never re-attaches to it and never re-queues it: a new job needs a new
  approval), then settled by remote id;
* ``COMPLETED`` (finished before the cancel) or status unreadable: left as is, so the next run
  re-attaches to it and records its billing then (never paid twice, never lost).
Settlement commits every billed remote job of the run's ledgers not yet in ``billed_jobs``
(``Store.commit_billed``: once per remote id) into the run's open reservation of that provider,
releasing the reservation when nothing new was billed.

Order: cancel (in memory) -> settle in the store -> save the ledgers. A process that dies between
the last two steps leaves the job ``submitted`` on disk but already settled by id: the next run
re-attaches, reads the terminal status and the settlement stays counted once. With a ``deadline``
(server closing) a job is only cancelled if its worst-case cancel still fits: the others stay
``submitted`` and are re-attached by the next run. Nothing is ever half settled.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable

from ..cloud.runpod_jobs import API, TERMINAL_FAIL, UA, Http, JobLedger, RunPodError
from ..core.store import Store

HTTP_TIMEOUT_S = 5.0
STATUS_TRIES = 3
STATUS_PAUSE_S = 1.0
# longest one job's cancel can take: POST /cancel + STATUS_TRIES x GET /status, pauses in between
JOB_WORST_S = HTTP_TIMEOUT_S * (1 + STATUS_TRIES) + STATUS_PAUSE_S * (STATUS_TRIES - 1)
RENDER_PROVIDER = "render.runpod"
AUDIO_PROVIDERS = {"tts": "runpod.qwen3_tts", "voice_design": "runpod.qwen3_tts", "music": "runpod.ace_step_music"}


def short_http(timeout_s: float = HTTP_TIMEOUT_S) -> Http:
    """urllib transport with a short timeout (the job client's one waits up to 120 s)."""
    def call(method: str, url: str, headers: dict, body: bytes | None) -> dict:
        req = urllib.request.Request(url, data=body, method=method, headers={"user-agent": UA, **headers})
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as exc:
            raise RunPodError(f"{method} {url} -> {exc.code}", status=exc.code) from None
    return call


def _prices() -> dict[str, float]:
    from ..providers.runpod_audio import AudioCostModel
    from ..render.runpod import RunPodBackend
    return {"render": float(RunPodBackend().price),  # IAS_RUNPOD_EUR_PER_S, as the render client
            "audio": float(AudioCostModel.from_env().price_eur_per_s)}


def _ledgers(store: Store, workdir: Path, run_id: str, paid_backends: set[str]) -> list[tuple[str, Path]]:
    out: list[tuple[str, Path]] = []
    for jid, payload in store.q("SELECT id, payload FROM jobs WHERE run_id=? ORDER BY created, id", (run_id,)):
        p = json.loads(payload or "{}")
        if p.get("backend") in paid_backends and p.get("out_dir"):
            d = Path(p["out_dir"])
            if (d / JobLedger.NAME).exists():
                out.append(("render", d))
    audio = workdir / "cache" / "audio"
    if (audio / JobLedger.NAME).exists():
        out.append(("audio", audio))
    return out


def _owned(kind: str, job: dict, run_id: str) -> bool:
    """Render ledgers live in the run's own frame dirs; the shared audio ledger says who owns a job."""
    return kind == "render" or job.get("owner") == run_id


def _owned_billed(ledger: JobLedger, key: str, run_id: str) -> list[dict]:
    """Billed jobs of audio unit ``key`` owned by ``run_id`` (``JobLedger.billed`` item shape)."""
    return [{"id": f"{j['endpoint']}/{j['id']}", "cost_eur": j["cost_eur"], "billed_ms": j["billed_ms"]}
            for j in ledger.chunks[key].get("jobs") or []
            if j.get("billed_ms") is not None and j.get("owner") == run_id]


def cancel_remote_jobs(store: Store, workdir: Path, run_id: str, *, api_key: str, http: Http | None = None,
                       paid_backends: set[str] | None = None, prices: dict[str, float] | None = None,
                       sleep: Callable[[float], None] = time.sleep, deadline: float | None = None,
                       job_worst_s: float = JOB_WORST_S) -> dict[str, Any] | None:
    """Cancel and settle the run's in-flight paid jobs; ``None`` when there was nothing remote to do.

    ``deadline`` (``time.monotonic()`` value): a job whose worst-case cancel (``job_worst_s``) would
    end after it is not touched and stays ``submitted`` for re-attach. Never raises: every failure
    ends up in ``not_cancelled``.
    """
    http = http or short_http()
    prices = prices or _prices()
    headers = {"authorization": f"Bearer {api_key}", "content-type": "application/json"}
    paid_backends = {"runpod"} if paid_backends is None else paid_backends
    cancelled: list[dict] = []
    not_cancelled: list[dict] = []
    settle: dict[str, list[dict]] = {}  # cost provider -> billed items of the ledgers read
    to_save: list[tuple[str, JobLedger]] = []
    for kind, d in _ledgers(store, workdir, run_id, paid_backends):
        try:
            ledger = JobLedger(d)
        except RunPodError as exc:  # damaged ledger: never guess, never touch it
            not_cancelled.append({"kind": kind, "remote_id": None, "error": str(exc)})
            continue
        dirty = False
        for key, entry in ledger.chunks.items():
            jobs = entry.get("jobs") or []
            if not jobs or jobs[-1].get("status") != "submitted" or not _owned(kind, jobs[-1], run_id):
                continue  # not in flight, or another run's job: that run (or the next) re-attaches
            job = jobs[-1]
            rid = f"{job.get('endpoint')}/{job.get('id')}"
            if deadline is not None and time.monotonic() + job_worst_s > deadline:
                not_cancelled.append({"kind": kind, "remote_id": rid,
                                      "error": "server closing: no time left to cancel it; left submitted, "
                                               "re-attached by the next run"})
                continue
            res = _cancel_one(http, headers, job, sleep)
            if "error" in res:
                not_cancelled.append({"kind": kind, "remote_id": rid, "error": res["error"]})
                continue
            if job.get("billed_ms") is None:
                ms = res["billed_ms"]
                job["billed_ms"], job["cost_eur"] = ms, round(ms / 1000.0 * prices[kind], 6)
            job["status"] = "failed"  # billed failure: kept in the ledger, never re-attached or re-queued
            job["cancelled"] = True
            if kind == "audio":
                entry["status"] = "failed"
            dirty = True
            cancelled.append({"kind": kind, "remote_id": rid, "status": res["status"],
                              "billed_ms": job["billed_ms"], "cost_eur": job["cost_eur"]})
        if dirty:
            to_save.append((kind, ledger))
        if kind == "render":
            settle.setdefault(RENDER_PROVIDER, []).extend(ledger.billed())
        else:
            for key, entry in ledger.chunks.items():
                prov = AUDIO_PROVIDERS.get(entry.get("task", ""))
                if prov:  # never another run's (or an unowned) billed job
                    settle.setdefault(prov, []).extend(_owned_billed(ledger, key, run_id))
    settled = 0.0
    for provider, items in settle.items():  # settled by remote id BEFORE the ledgers say "failed"
        try:
            settled += _settle(store, run_id, provider, items)
        except Exception as exc:  # the ledgers keep the billing: the next run settles it
            not_cancelled.append({"kind": "settlement", "remote_id": None, "error": f"{provider}: {exc}"})
    for kind, ledger in to_save:
        try:
            ledger.save()
        except OSError as exc:  # still "submitted" on disk: re-attached, and already settled by id
            not_cancelled.append({"kind": kind, "remote_id": None, "error": f"ledger not saved: {exc}"})
    if not cancelled and not not_cancelled and settled == 0:
        return None
    return {"cancelled": cancelled, "not_cancelled": not_cancelled, "settled_eur": round(settled, 4)}


def _cancel_one(http: Http, headers: dict, job: dict, sleep: Callable[[float], None]) -> dict:
    ep, jid = job.get("endpoint"), job.get("id")
    try:
        http("POST", f"{API}/{ep}/cancel/{jid}", headers, b"{}")
    except Exception as exc:
        return {"error": f"cancel request failed ({type(exc).__name__}: {exc}); the remote job may still run "
                         "and is re-attached by the next run"}
    last = None
    for i in range(STATUS_TRIES):
        try:
            r = http("GET", f"{API}/{ep}/status/{jid}", headers, None)
        except Exception as exc:
            return {"error": f"cancel sent but status unreadable ({type(exc).__name__}: {exc}); "
                             "settled when the next run re-attaches"}
        last = r.get("status")
        if last in TERMINAL_FAIL:
            return {"status": last, "billed_ms": int(r.get("executionTime") or 0) + int(r.get("delayTime") or 0)}
        if last == "COMPLETED":
            return {"error": "completed before the cancel: the next run re-attaches to its result"}
        if i + 1 < STATUS_TRIES:
            sleep(STATUS_PAUSE_S)
    return {"error": f"cancel sent but the job is still {last}; settled when the next run re-attaches"}


def _settle(store: Store, run_id: str, provider: str, items: list[dict]) -> float:
    """Commit ``items`` (billed remote jobs, by id) into the run's open reservation of ``provider``."""
    from ..core.costs import _month
    reserved = [r[0] for r in store.q("SELECT id FROM costs WHERE run_id=? AND provider=? AND status='reserved' "
                                      "ORDER BY created", (run_id, provider))]
    ids = [str(i["id"]) for i in items]
    known = {r[0] for r in store.q(f"SELECT remote_id FROM billed_jobs WHERE remote_id IN "
                                   f"({','.join('?' * len(ids))})", tuple(ids))} if ids else set()
    fresh = [i for i in items if str(i["id"]) not in known]
    if not reserved and not fresh:
        return 0.0
    if reserved:
        rec, extra = reserved[0], reserved[1:]
    else:  # billed work without a reservation (e.g. a dead earlier attempt released it): record it anyway
        rec, extra = f"cost-{uuid.uuid4().hex[:12]}", []
        row = store.q("SELECT production_id FROM runs WHERE id=?", (run_id,))
        with store.tx() as db:
            db.execute("INSERT INTO costs VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (rec, run_id, row[0][0] if row else "", provider,
                        "render" if provider == RENDER_PROVIDER else "audio", 0.0, 0.0, "reserved", _month(),
                        time.time()))
    total = store.commit_billed(rec, run_id, items, release_if_zero=True)  # ONE call per record
    if extra:
        with store.tx() as db:
            db.executemany("UPDATE costs SET status='released' WHERE id=?", [(r,) for r in extra])
    return total
