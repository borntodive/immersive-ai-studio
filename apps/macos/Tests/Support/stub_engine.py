#!/usr/bin/env python3
"""Stub `ias serve` for checks without spend (PRD "T6 – progetto", "Verifica senza spesa").

Speaks the JSON-lines bridge protocol 1.3.0 (or 1.2.0) on stdin/stdout and recites scripted
scenarios. It never contacts any network service and never spends: there is no RunPod client here.

Usage (as the app or the tests start it):  stub_engine.py serve --workdir DIR
Select it with IAS_ENGINE=<path of this file>.

Environment (IAS_STUB_* survives the app's stripping of RunPod variables):
  IAS_STUB_SCENARIO   paid_ok (default) | not_configured | over_budget | billing_unavailable |
                      approval_exceeded | over_caps | billing_error | cancel
                      A brief may override it with a comment line `# stub-scenario: <name>`.
  IAS_STUB_PROTOCOL   1.3.0 (default) | 1.2.0 (no run.audio, no runpod.status: `audio` refused)
  IAS_STUB_STEP_S     seconds between progress events (default 0.25)
  IAS_STUB_SETTLE_S   seconds a cancelled paid run takes to settle its remote jobs before its
                      run.finished (default 0): like the real 1.3.0 server, EOF or `shutdown` waits
                      for every run.finished before exiting, so a slow settle delays the exit

Like the real engine, `hello` announces `render.runpod` / `audio.runpod` only when RUNPOD_API_KEY and
the endpoint variable are in its environment, and `spend.runpod_billing` only with the key.

Every request is appended to <workdir>/stub-requests.jsonl as {"method", "params", "key_present"}
and every launch as {"launch": true, "protocol", "key_present", "endpoints"}: tests read the exact
wire JSON from there. The key value itself is never written anywhere.
"""
import json
import os
import re
import sys
import threading
import time

PROTOCOL = os.environ.get("IAS_STUB_PROTOCOL", "1.3.0")
STEP = float(os.environ.get("IAS_STUB_STEP_S", "0.25"))
SETTLE = float(os.environ.get("IAS_STUB_SETTLE_S", "0"))
KEY = bool(os.environ.get("RUNPOD_API_KEY"))
RENDER_EP = os.environ.get("IAS_RUNPOD_ENDPOINT") or None
AUDIO_EP = os.environ.get("IAS_RUNPOD_AUDIO_ENDPOINT") or None
APPROVAL_TOLERANCE_REL, APPROVAL_TOLERANCE_EUR = 0.01, 0.01
RUN_OPTION_KEYS = {"brief", "brief_text", "workdir", "quality", "gpu", "deliveries", "fps", "scale", "aa",
                   "plugins", "monthly_cap"}

out_lock = threading.Lock()
state_lock = threading.Lock()
runs = {}          # run_id -> {"cancel": Event, "paid": bool, "state": str, "production": str, "thread"}
counter = [0]


def workdir_from_argv() -> str:
    args = sys.argv[1:]
    if "--workdir" in args:
        return args[args.index("--workdir") + 1]
    return os.path.join(os.getcwd(), "studio-data")


WORKDIR = workdir_from_argv()
os.makedirs(os.path.join(WORKDIR, "serve"), exist_ok=True)
RECORD = os.path.join(WORKDIR, "stub-requests.jsonl")


def record(obj: dict) -> None:
    with state_lock:
        with open(RECORD, "a", encoding="utf-8") as f:
            f.write(json.dumps(obj, sort_keys=True) + "\n")


def send(obj: dict) -> None:
    line = json.dumps(obj, separators=(",", ":")) + "\n"
    with out_lock:
        sys.stdout.write(line)
        sys.stdout.flush()


def event(name: str, data: dict) -> None:
    send({"event": name, "data": data})


class Fail(Exception):
    def __init__(self, code: str, message: str, data=None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


def capabilities() -> list:
    caps = ["brief.validate.positions", "run.progress", "run.cancel", "approval.paid", "approval.run_cap",
            "estimate.breakdown", "runs.list", "run.archive", "run.stage.started", "run.log",
            "run.job.latest_frame", "run.cancel.remote"]
    if PROTOCOL >= "1.3.0":
        caps += ["run.audio", "ledger.owner", "runpod.status", "run.blocked.early"]
    if KEY and RENDER_EP:
        caps.append("render.runpod")
    if KEY and AUDIO_EP:
        caps.append("audio.runpod")
    if KEY:
        caps.append("spend.runpod_billing")
    return caps


def brief_text(p: dict) -> str:
    if "brief_text" in p:
        return p["brief_text"]
    try:
        with open(p["brief"], encoding="utf-8") as f:
            return f.read()
    except (OSError, KeyError) as exc:
        raise Fail("invalid_params", f"cannot read brief: {exc}") from None


def production_id(text: str) -> str:
    m = re.search(r"^id:\s*['\"]?([A-Za-z0-9_.-]+)", text, re.M)
    return m.group(1) if m else "stub"


def scenario(text: str) -> str:
    m = re.search(r"^#\s*stub-scenario:\s*([a-z_]+)", text, re.M)
    return m.group(1) if m else os.environ.get("IAS_STUB_SCENARIO", "paid_ok")


def approval_of(text: str) -> str:
    m = re.search(r"^approval:\s*['\"]?([a-z_]+)['\"]?\s*$", text, re.M)
    return m.group(1) if m else "draft"


def check_options(p: dict) -> None:
    allowed = set(RUN_OPTION_KEYS)
    if PROTOCOL >= "1.3.0":
        allowed.add("audio")
    unknown = sorted(set(p) - allowed - {"approval", "archive", "archive_dir"})
    if unknown:  # like the real server: the schema refuses unknown parameters
        raise Fail("invalid_params", f"unknown parameters: {', '.join(unknown)}", {"errors": unknown})


def estimate_for(p: dict, scen: str) -> dict:
    gpu = p.get("gpu", "local")
    audio = p.get("audio", "runpod" if (KEY and AUDIO_EP) else "local")
    voice_paid = audio == "runpod"
    render_paid = gpu == "runpod"
    voice = {"provider": "runpod.qwen3_tts" if voice_paid else "macos.say", "paid": voice_paid,
             "eur": 0.0123 if voice_paid else 0.0, "gpu_seconds": 24.6 if voice_paid else 0.0,
             "calibrated": False if voice_paid else True}
    music = {"provider": "runpod.ace_step_music" if voice_paid else "procedural", "paid": voice_paid,
             "eur": 0.0456 if voice_paid else 0.0, "gpu_seconds": 91.2 if voice_paid else 0.0,
             "calibrated": False if voice_paid else True}
    render = {"backend": "runpod" if render_paid else ("blender" if p.get("quality") != "preview" else "preview_raycast"),
              "paid": render_paid, "eur": 0.42 if render_paid else 0.0}
    if render_paid:
        render["gpu_seconds"] = 840.0
    if scen == "approval_exceeded" and p.get("approval"):
        render["eur"] = round(render["eur"] * 2 + 0.5, 4)  # the engine's fresh estimate went up
    total = round(voice["eur"] + music["eur"] + render["eur"], 4)
    cap = float(p.get("monthly_cap", 100.0))
    month = 1.5
    within = scen != "over_caps" and month + total <= cap
    return {"backend": render["backend"], "paid": voice_paid or render_paid, "quality": p.get("quality", "preview"),
            "frames": 48, "fps": 12, "deliveries": {d: {"eur": render["eur"]} for d in p.get("deliveries", ["flat_2d"])},
            "breakdown": {"voice": voice, "music": music, "render": render},
            "audio_uncalibrated": voice_paid, "total_eur": total, "run_spent_eur": 0.0,
            "month_spent_eur": month, "monthly_cap_eur": cap, "production_budget_eur": 50.0,
            "within_caps": within}


NEEDS = {"render": "IAS_RUNPOD_ENDPOINT", "voice": "IAS_RUNPOD_AUDIO_ENDPOINT", "music": "IAS_RUNPOD_AUDIO_ENDPOINT"}


def refuse_early(comps: list, scen: str, quality: str, text: str) -> None:
    """Same order, data and message as the real server (serve/server.py `_refuse_early`)."""
    endpoints = {"IAS_RUNPOD_ENDPOINT": RENDER_EP, "IAS_RUNPOD_AUDIO_ENDPOINT": AUDIO_EP}
    if scen == "not_configured":  # forced: as if no endpoint were set
        endpoints = {k: None for k in endpoints}
    missing = {c: [v for v, ok in (("RUNPOD_API_KEY", KEY), (NEEDS[c], bool(endpoints[NEEDS[c]]))) if not ok]
               for c in comps}
    missing = {c: v for c, v in missing.items() if v}
    if missing:
        names = sorted({v for vs in missing.values() for v in vs})
        raise Fail("not_configured", f"RunPod is not configured for {', '.join(sorted(missing))}: set {', '.join(names)}",
                   {"components": sorted(comps), "missing": missing})
    approval = approval_of(text)
    if quality == "cinematic" and approval != "approved":
        raise Fail("brief_not_approved", "cinematic renders require an approved brief: set approval: approved in the "
                   "brief after review", {"quality": quality, "approval": approval})


def paid_components(p: dict) -> list:
    comps = []
    audio = p.get("audio", "runpod" if (KEY and AUDIO_EP) else "local")
    if audio == "runpod":
        comps += ["voice", "music"]
    if p.get("gpu") == "runpod":
        comps.append("render")
    return comps


# ---------------------------------------------------------------- methods
def m_hello(p):
    return {"protocol": PROTOCOL, "engine": "stub", "capabilities": capabilities(),
            "methods": sorted(METHODS), "events": ["server.ready", "run.stage", "run.job", "run.finished"],
            "pid": os.getpid()}


def m_plugins(p):
    return {"plugins": []}


def m_validate(p):
    text = brief_text(p)
    return {"valid": True, "production_id": production_id(text), "issues": []}


def m_estimate(p):
    check_options(p)
    text = brief_text(p)
    return estimate_for(p, scenario(text))


def m_start(p):
    check_options(p)
    text = brief_text(p)
    scen = scenario(text)
    with state_lock:
        if any(r["state"] in ("running", "cancelling") for r in runs.values()):
            busy = next(k for k, r in runs.items() if r["state"] in ("running", "cancelling"))
            raise Fail("run_active", f"run {busy} is still active in this workdir", {"run_id": busy})
    comps = paid_components(p)
    paid = bool(comps)
    est = None
    if paid:
        if PROTOCOL >= "1.3.0":
            refuse_early(comps, scen, p.get("quality", "preview"), text)
        approval = p.get("approval")
        if not approval:
            raise Fail("approval_required", f"this run spends money ({', '.join(comps)})",
                       {"backend": "runpod", "paid": True, "components": comps})
        approved = float(approval["approved_total_eur"])
        est = estimate_for(p, scen)
        if est["total_eur"] > approved * (1 + APPROVAL_TOLERANCE_REL) + APPROVAL_TOLERANCE_EUR:
            raise Fail("approval_exceeded", f"fresh estimate {est['total_eur']:.4f} EUR exceeds the approved "
                       f"{approved:.4f} EUR", {"approved_total_eur": approved, "estimate": est})
        if not est["within_caps"]:
            raise Fail("over_budget", "estimate exceeds the monthly cap or the production budget", {"estimate": est})
        if scen == "billing_unavailable":
            raise Fail("billing_unavailable", "cannot read RunPod spend: stub")
        if scen == "over_budget":
            raise Fail("over_budget", "monthly cap would be exceeded including RunPod billing",
                       {"estimate": est, "runpod_month_usd": 99.0})
    elif p.get("approval"):
        pass  # a free run ignores an approval (the app never sends one there)
    prod = production_id(text)
    with state_lock:
        counter[0] += 1
        run_id = f"{prod}-stub{counter[0]}"
        runs[run_id] = {"cancel": threading.Event(), "paid": paid, "state": "running", "production": prod,
                        "quality": p.get("quality", "preview"), "started": time.time(), "thread": None}
    log = os.path.join(WORKDIR, "serve", f"{run_id}.log")
    with open(log, "a", encoding="utf-8") as f:
        f.write(f"== stub run {run_id} (paid={paid}, scenario={scen})\n")
    thread = threading.Thread(target=run_body, args=(run_id, paid, scen, comps), daemon=True)
    runs[run_id]["thread"] = thread
    thread.start()
    return {"run_id": run_id, "workdir": WORKDIR, "run_dir": os.path.join(WORKDIR, "runs", run_id),
            "state": "running", "paid": paid, "estimate": est, "pid": os.getpid(), "log": log}


def run_body(run_id: str, paid: bool, scen: str, comps: list) -> None:
    r = runs[run_id]
    log = os.path.join(WORKDIR, "serve", f"{run_id}.log")

    def logline(text: str) -> None:
        with open(log, "a", encoding="utf-8") as f:
            f.write(text + "\n")

    def wait(seconds: float) -> bool:
        return r["cancel"].wait(seconds)

    stages = ["tts:sc01-n0", "music", "scenes"]
    cancelled = False
    for st in stages:
        event("run.stage", {"run_id": run_id, "stage": st, "status": "started", "started": time.time(),
                            "finished": None, "error": None})
        logline(f"stage {st} started")
        if wait(STEP):
            cancelled = True
            break
        event("run.stage", {"run_id": run_id, "stage": st, "status": "computed", "started": time.time() - STEP,
                            "finished": time.time(), "error": None})
    total = 48 if scen != "cancel" else 4800
    done = 0
    backend = "runpod" if "render" in comps else "preview_raycast"
    while not cancelled and done < total:
        done = min(total, done + 6)
        event("run.job", {"run_id": run_id, "job_id": "render-stub", "kind": "render", "backend": backend,
                          "status": "running" if done < total else "done", "attempts": 1, "frames_done": done,
                          "frames_total": total, "error": None, "latest_frame": None})
        logline(f"frames {done}/{total}")
        if wait(STEP if scen != "cancel" else 1.0):
            cancelled = True
    if cancelled:
        remote = None
        if paid:
            remote = {"cancelled": [{"kind": "render" if "render" in comps else "tts", "remote_id": "stub-job-1",
                                     "status": "CANCELLED", "billed_ms": 12000, "cost_eur": 0.006}],
                      "not_cancelled": [{"kind": "music", "remote_id": "stub-job-2",
                                         "error": "COMPLETED before the cancel: re-attached next run"}]
                      if "voice" in comps else [],
                      "settled_eur": 0.006}
        if paid and SETTLE > 0:
            logline(f"settling remote jobs ({SETTLE:g} s)")
            time.sleep(SETTLE)
        r["state"] = "cancelled"
        logline("cancelled")
        event("run.finished", {"run_id": run_id, "outcome": "cancelled", "result": None,
                               "message": "run cancelled", "issues": [], "exit_code": None, "remote": remote})
        return
    r["state"] = "passed"
    logline("passed")
    event("run.finished", {"run_id": run_id, "outcome": "passed",
                           "result": {"run_id": run_id, "passed": True, "exports": {}, "costs": {},
                                      "report": os.path.join(WORKDIR, "runs", run_id, "quality_report.md"),
                                      "archive": None, "archive_error": None},
                           "message": None, "issues": [], "exit_code": 0, "remote": None})


def m_status(p):
    r = runs.get(p.get("run_id"))
    if r is None:
        raise Fail("run_not_found", f"unknown run {p.get('run_id')!r}")
    return {"run_id": p["run_id"], "state": r["state"], "active": r["state"] in ("running", "cancelling"),
            "store_status": None, "stages": [], "jobs": [], "result": None,
            "log": os.path.join(WORKDIR, "serve", f"{p['run_id']}.log")}


def m_cancel(p):
    r = runs.get(p.get("run_id"))
    if r is None:
        raise Fail("run_not_found", f"run {p.get('run_id')!r} was not started by this server")
    if r["state"] != "running":
        return {"run_id": p["run_id"], "cancelled": False, "state": r["state"]}
    r["state"] = "cancelling"
    r["cancel"].set()
    return {"run_id": p["run_id"], "cancelled": True, "state": "cancelling"}


def m_outputs(p):
    rid = p.get("run_id")
    if rid not in runs:
        raise Fail("run_not_found", f"unknown run {rid!r}")
    return {"run_id": rid, "run_dir": os.path.join(WORKDIR, "runs", rid), "exists": False, "exports": {},
            "report": None, "report_json": None, "manifest": None, "credits": None}


def m_runs_list(p):
    out = []
    for rid, r in sorted(runs.items(), key=lambda kv: -kv[1]["started"]):
        if p.get("production_id") and r["production"] != p["production_id"]:
            continue
        out.append({"run_id": rid, "production_id": r["production"], "state": r["state"], "started": r["started"],
                    "finished": None, "quality": r["quality"], "backend": None, "deliveries": ["flat_2d"],
                    "exports": {}, "cost_eur": 0.006 if r["paid"] else 0.0, "archives": []})
    return {"runs": out[: p.get("limit") or None]}


def m_archive(p):
    raise Fail("not_archivable", "the stub has no outputs to archive", {"run_id": p.get("run_id")})


def m_spend(p):
    cap = float(p.get("monthly_cap", 100.0))
    ledger = 1.5
    scen = os.environ.get("IAS_STUB_SCENARIO", "paid_ok")
    usd, status, error = None, "no_key", None
    if KEY:
        if scen == "billing_error":
            status, error = "error", "HTTPError: stub billing failure"
        else:
            usd, status = 2.25, "ok"
    total = round(ledger + (usd or 0.0), 4)
    return {"month": time.strftime("%Y-%m"), "ledger_eur": ledger, "runpod_usd": usd, "runpod_status": status,
            "runpod_error": error, "total_eur": total, "monthly_cap_eur": cap, "remaining_eur": round(cap - total, 4)}


def m_runpod_status(p):
    if PROTOCOL < "1.3.0":
        raise Fail("method_not_found", "runpod.status")

    def endpoint(var, ep, fresh, detail):
        if not (KEY and ep):
            missing = [v for v, ok in (("RUNPOD_API_KEY", KEY), (var, ep)) if not ok]
            return {"configured": False, "endpoint": ep,
                    "health": {"status": "not_configured", "workers": None, "jobs": None,
                               "error": f"missing {', '.join(missing)}"},
                    "image": None, "fresh": None, "fresh_detail": "not configured: freshness not computed"}
        return {"configured": True, "endpoint": ep,
                "health": {"status": "ok", "workers": {"idle": 1, "running": 0, "throttled": 0},
                           "jobs": {"in_queue": 0, "in_progress": 0}, "error": None},
                "image": f"ghcr.io/example/stub-worker:{'abc1234' if fresh else 'latest'}",
                "fresh": fresh, "fresh_detail": detail}

    return {"key": KEY, "render": endpoint("IAS_RUNPOD_ENDPOINT", RENDER_EP, None, "image without a commit tag"),
            "audio": endpoint("IAS_RUNPOD_AUDIO_ENDPOINT", AUDIO_EP, True, "abc1234 = engine HEAD")}


METHODS = {"hello": m_hello, "plugins.list": m_plugins, "brief.validate": m_validate, "estimate": m_estimate,
           "run.start": m_start, "run.status": m_status, "run.cancel": m_cancel, "run.outputs": m_outputs,
           "runs.list": m_runs_list, "run.archive": m_archive, "spend.month": m_spend}
if PROTOCOL >= "1.3.0":
    METHODS["runpod.status"] = m_runpod_status


def handle(line: str) -> bool:
    try:
        req = json.loads(line)
    except json.JSONDecodeError:
        send({"id": None, "error": {"code": "parse_error", "message": "invalid JSON", "data": None}})
        return True
    rid, method, params = req.get("id"), req.get("method"), req.get("params") or {}
    record({"method": method, "params": params, "key_present": KEY})
    if method == "shutdown":
        send({"id": rid, "result": {"ok": True}})
        return False
    fn = METHODS.get(method)
    if fn is None:
        send({"id": rid, "error": {"code": "method_not_found", "message": f"unknown method {method}", "data": None}})
        return True
    try:
        send({"id": rid, "result": fn(params)})
    except Fail as f:
        send({"id": rid, "error": {"code": f.code, "message": f.message, "data": f.data}})
    except Exception as exc:  # never crash the channel
        send({"id": rid, "error": {"code": "internal_error", "message": f"{type(exc).__name__}: {exc}", "data": None}})
    return True


def main() -> int:
    record({"launch": True, "protocol": PROTOCOL, "key_present": KEY,
            "endpoints": {"render": RENDER_EP, "audio": AUDIO_EP}})
    event("server.ready", {"protocol": PROTOCOL, "engine": "stub", "pid": os.getpid()})
    for line in sys.stdin:
        if line.strip() and not handle(line):
            break
    # Like the real 1.3.0 server: cancel the active runs and wait for every run.finished (remote
    # settle included) before exiting with 0.
    with state_lock:
        active = list(runs.values())
    for r in active:
        r["cancel"].set()
    for r in active:
        if r["thread"] is not None:
            r["thread"].join(timeout=600)
    record({"exit": True})
    return 0


if __name__ == "__main__":
    sys.exit(main())
