"""JSON Schema of the ``ias serve`` contract (the single source of truth).

The published file ``schemas/serve-<PROTOCOL_VERSION>.schema.json`` is generated
from :func:`build_schema` (``ias serve --write-schema PATH``); CI and the tests
fail when the checked-in copy drifts. The server validates request params against
the same definitions.

Layout:
  * ``$defs.request``   client -> server line (``id``, ``method``, ``params``)
  * ``$defs.message``   server -> client line: response, error response or event
  * ``$defs.params.<method>`` / ``$defs.results.<method>`` / ``$defs.events.<event>``
Result payloads cannot be tied to a request id by JSON Schema itself: clients pick
``$defs.results.<method>`` by the method of the request they sent.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..core.model import DeliveryFormat
from ..render.quality import PROFILES

# 1.1.0 (compatible addition): estimate breakdown voice/music/render, approval gate for any paid
# component, approved amount enforced as a per-run cap in the engine
# 1.2.0 (compatible addition): runs.list, run.archive (+ run.start archive), run.stage "started",
# per-run log file, latest_frame of render jobs, remote cancel of paid RunPod jobs
# 1.3.0 (compatible addition): audio destination per run (run.start / estimate "audio"), owner of the
# jobs in the shared audio ledger (remote cancel touches only its own run's jobs), runpod.status,
# early refusal of a paid run.start (not_configured, brief_not_approved)
PROTOCOL_VERSION = "1.3.0"
# announced in hello.capabilities, one per 1.2.0 addition
CAPABILITIES_1_2 = ["runs.list", "run.archive", "run.stage.started", "run.log", "run.job.latest_frame",
                    "run.cancel.remote"]
# announced in hello.capabilities, one per 1.3.0 addition
CAPABILITIES_1_3 = ["run.audio", "ledger.owner", "runpod.status", "run.blocked.early"]

METHODS = ["hello", "plugins.list", "brief.validate", "estimate", "run.start", "run.status", "run.cancel",
           "run.outputs", "spend.month", "shutdown", "runs.list", "run.archive", "runpod.status"]
EVENTS = ["server.ready", "run.stage", "run.job", "run.finished"]
ERROR_CODES = ["parse_error", "invalid_request", "method_not_found", "invalid_params", "internal_error",
               "brief_invalid", "plugin_error", "approval_required", "approval_exceeded", "over_budget",
               "billing_unavailable", "run_active", "run_not_found", "not_archivable", "not_configured",
               "brief_not_approved"]
RUN_OUTCOMES = ["passed", "failed", "blocked", "cancelled", "error"]
# interrupted (1.2.0): the store says running but no live process of this server owns the run
RUN_STATES = ["running", "cancelling", *RUN_OUTCOMES, "interrupted", "unknown"]
STAGE_EVENTS = ["started", "computed", "cached", "failed"]

_STR = {"type": "string"}
_NUM = {"type": "number"}
_INT = {"type": "integer"}
_BOOL = {"type": "boolean"}
_NSTR = {"type": ["string", "null"]}
_ID = {"type": ["string", "integer"]}


def _obj(props: dict[str, Any], required: list[str] | None = None, extra: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "object", "properties": props, "additionalProperties": extra}
    if required:
        out["required"] = required
    return out


def _ref(*parts: str) -> dict[str, str]:
    return {"$ref": "#/$defs/" + "/".join(parts)}


def _brief_source() -> dict[str, Any]:
    return {"brief": {**_STR, "description": "path of a YAML brief (relative to the server cwd)"},
            "brief_text": {**_STR, "description": "inline YAML brief"}}


_ONE_BRIEF = {"oneOf": [{"required": ["brief"]}, {"required": ["brief_text"]}]}


def _run_options() -> dict[str, Any]:
    return {
        **_brief_source(),
        "workdir": {**_STR, "description": "studio data directory (default: the server --workdir)"},
        "quality": {"enum": sorted(PROFILES)},
        "gpu": {"enum": ["local", "runpod"]},
        "deliveries": {"type": "array", "items": {"enum": [d.value for d in DeliveryFormat]}, "minItems": 1},
        "fps": {**_INT, "minimum": 1},
        "scale": {**_NUM, "exclusiveMinimum": 0},
        "aa": {**_INT, "minimum": 1},
        "plugins": {"type": "array", "items": _STR},
        "monthly_cap": {**_NUM, "minimum": 0},
        "audio": {"enum": ["local", "runpod"],
                  "description": "1.3.0: where voices and music are made. local: free engines only, a paid "
                                 "remote audio engine is never chosen even when configured; runpod: the "
                                 "RunPod audio endpoint (paid, needs approval); omitted: as 1.2.0 (RunPod "
                                 "whenever key and audio endpoint are set). Not part of the run id"},
    }


def _defs() -> dict[str, Any]:
    run_opts = _run_options()
    issue = _obj({"severity": {"enum": ["info", "warning", "error"]}, "code": _STR, "message": _STR,
                  "path": {**_STR, "description": "JSON pointer into the brief ('' = whole document)"},
                  "line": {"type": ["integer", "null"], "minimum": 1},
                  "column": {"type": ["integer", "null"], "minimum": 1},
                  "origin": _STR},
                 ["severity", "code", "message", "path", "line", "column", "origin"])
    quality_issue = _obj({"severity": {"enum": ["info", "warning", "error"]}, "code": _STR, "message": _STR,
                          "origin": _STR, "subject": _STR}, ["severity", "code", "message"], extra=True)
    run_payload = _obj({"run_id": _STR, "passed": _BOOL, "exports": {"type": "object",
                                                                     "additionalProperties": _STR},
                        "costs": {"type": "object"}, "report": _STR,
                        "archive": {**_NSTR, "description": "1.2.0, with run.start archive: version folder of "
                                                            "the archived exports (null: not archived)"},
                        "archive_error": {**_NSTR, "description": "1.2.0: why archiving failed (the run keeps "
                                                                  "its outcome)"}},
                       ["run_id", "passed", "exports", "costs", "report"], extra=True)
    stage = _obj({"stage": _STR,
                  "status": {**_STR, "description": "done, failed, running (a live run is computing it) or "
                                                    "interrupted (its process is gone)"},
                  "started": {"type": ["number", "null"]},
                  "finished": {"type": ["number", "null"]}, "error": _NSTR},
                 ["stage", "status", "started", "finished", "error"])
    job = _obj({"job_id": _STR, "kind": _STR, "backend": _STR, "status": _STR, "attempts": _INT,
                "frames_done": _INT, "frames_total": _INT, "error": _NSTR,
                "latest_frame": {**_NSTR, "description": "1.2.0: absolute path of the most recent complete PNG "
                                                         "of the job (null if none)"}},
               ["job_id", "kind", "backend", "status", "attempts", "frames_done", "frames_total", "error",
                "latest_frame"])
    run_ref = {"run_id": _STR, "workdir": _STR}
    _TS = {"type": ["number", "null"], "description": "epoch seconds"}
    run_summary = _obj({
        "run_id": _STR, "production_id": _NSTR, "state": {"enum": RUN_STATES},
        "started": {**_TS, "description": "epoch seconds: start of the latest attempt known"},
        "finished": {**_TS, "description": "epoch seconds: end of the latest attempt (null while running "
                                           "or when unknown)"},
        "quality": _NSTR, "backend": _NSTR,
        "deliveries": {"type": ["array", "null"], "items": _STR},
        "exports": {"type": "object", "additionalProperties": _STR,
                    "description": "format -> absolute path, only files that exist"},
        "cost_eur": {**_NUM, "description": "committed spend of the run (ledger), all attempts"},
        "archives": {"type": "array", "items": _obj({"path": _STR, "created": _TS}, ["path", "created"])}},
        ["run_id", "production_id", "state", "started", "finished", "quality", "backend", "deliveries", "exports",
         "cost_eur", "archives"])
    remote_job = _obj({"kind": _STR, "remote_id": _NSTR, "status": _STR, "billed_ms": _INT, "cost_eur": _NUM,
                       "error": _STR}, ["kind", "remote_id"])
    remote = _obj({"cancelled": {"type": "array", "items": remote_job},
                   "not_cancelled": {"type": "array", "items": remote_job},
                   "settled_eur": {**_NUM, "description": "newly committed to the ledger by the cancel"}},
                  ["cancelled", "not_cancelled", "settled_eur"])

    params = {
        "hello": _obj({"client": _STR}),
        "plugins.list": _obj({}),
        "brief.validate": {**_obj({**_brief_source(), "plugins": {"type": "array", "items": _STR}}), **_ONE_BRIEF},
        "estimate": {**_obj(run_opts), **_ONE_BRIEF},
        "run.start": {**_obj({**run_opts, "approval": _obj(
            {"approved_total_eur": {**_NUM, "minimum": 0,
                                    "description": "estimate total_eur (EUR, new spend of this attempt) the user "
                                                   "saw and approved; the engine caps the run at what earlier "
                                                   "attempts already spent plus this amount (1 % + 0.01 EUR "
                                                   "tolerance)"}},
            ["approved_total_eur"]),
            "archive": {**_BOOL, "description": "1.2.0: archive the exports of a run that passed "
                                                "(run.finished.result.archive); not part of the run id"},
            "archive_dir": {**_STR, "description": "1.2.0: archive root (default <workdir>/exports)"}}),
            **_ONE_BRIEF},
        "run.status": _obj(run_ref, ["run_id"]),
        "run.cancel": _obj(run_ref, ["run_id"]),
        "run.outputs": _obj(run_ref, ["run_id"]),
        "spend.month": _obj({"workdir": _STR, "monthly_cap": {**_NUM, "minimum": 0}}),
        "shutdown": _obj({}),
        "runs.list": _obj({"production_id": _STR, "workdir": _STR, "limit": {**_INT, "minimum": 1}}),
        "run.archive": _obj({**run_ref, "dest": {**_STR, "description": "archive root (default "
                                                                        "<workdir>/exports)"}}, ["run_id"]),
        "runpod.status": _obj({}),
    }
    _NINT = {"type": ["integer", "null"]}
    endpoint_status = _obj({
        "configured": {**_BOOL, "description": "RUNPOD_API_KEY and the endpoint id are both set"},
        "endpoint": {**_NSTR, "description": "endpoint id from the environment (not a secret)"},
        "health": _obj({
            "status": {"enum": ["ok", "error", "not_configured"]},
            "workers": {"anyOf": [_obj({"idle": _NINT, "running": _NINT, "throttled": _NINT},
                                       ["idle", "running", "throttled"]), {"type": "null"}]},
            "jobs": {"anyOf": [_obj({"in_queue": _NINT, "in_progress": _NINT}, ["in_queue", "in_progress"]),
                               {"type": "null"}]},
            "error": {**_NSTR, "description": "why the free GET /health failed (secrets masked)"}},
            ["status", "workers", "jobs", "error"]),
        "image": {**_NSTR, "description": "image of the endpoint's template (null: unknown)"},
        "fresh": {"type": ["boolean", "null"],
                  "description": "image tag commit contains the last commit touching the worker code; "
                                 "null when it cannot be computed (never true by default)"},
        "fresh_detail": {**_NSTR, "description": "how fresh was computed, or why it could not be"}},
        ["configured", "endpoint", "health", "image", "fresh", "fresh_detail"])
    component = _obj({"provider": _NSTR, "backend": _STR, "paid": _BOOL, "eur": {**_NUM, "minimum": 0},
                      "gpu_seconds": _NUM, "calibrated": _BOOL},
                     ["paid", "eur"], extra=True)
    estimate = _obj({"backend": _STR, "paid": {**_BOOL, "description": "true if any component spends money"},
                     "quality": _STR, "frames": _INT, "fps": _INT,
                     "deliveries": {"type": "object"},
                     "breakdown": _obj({"voice": component, "music": component, "render": component},
                                       ["voice", "music", "render"]),
                     "audio_uncalibrated": {**_BOOL, "description": "paid audio cost is a model, not yet "
                                                                   "calibrated on a real paid job"},
                     "total_eur": {**_NUM, "description": "sum of the paid components (voice + music + render)"},
                     "run_spent_eur": {**_NUM, "description": "already settled by earlier attempts of this run"},
                     "month_spent_eur": _NUM,
                     "monthly_cap_eur": _NUM, "production_budget_eur": _NUM, "within_caps": _BOOL},
                    ["backend", "paid", "quality", "frames", "fps", "deliveries", "breakdown", "audio_uncalibrated",
                     "total_eur", "run_spent_eur", "month_spent_eur", "monthly_cap_eur", "within_caps"], extra=True)
    results = {
        "hello": _obj({"protocol": _STR, "engine": _STR, "capabilities": {"type": "array", "items": _STR},
                       "methods": {"type": "array", "items": {"enum": METHODS}},
                       "events": {"type": "array", "items": {"enum": EVENTS}}, "pid": _INT},
                      ["protocol", "engine", "capabilities", "methods", "events", "pid"]),
        "plugins.list": _obj({"plugins": {"type": "array", "items": _obj(
            {"id": _STR, "version": _STR, "description": _STR,
             "templates": {"type": "array", "items": _STR}, "generators": {"type": "array", "items": _STR},
             "validators": _INT}, ["id", "version", "description", "templates", "generators", "validators"])}},
            ["plugins"]),
        "brief.validate": _obj({"valid": _BOOL, "production_id": _NSTR, "issues": {"type": "array", "items": issue}},
                               ["valid", "production_id", "issues"]),
        "estimate": estimate,
        "run.start": _obj({"run_id": _STR, "workdir": _STR, "run_dir": _STR, "state": {"const": "running"},
                           "paid": _BOOL, "estimate": {"anyOf": [estimate, {"type": "null"}]}, "pid": _INT,
                           "log": {**_STR, "description": "1.2.0: text file with the output of the run process"}},
                          ["run_id", "workdir", "run_dir", "state", "paid", "estimate", "pid", "log"]),
        "run.status": _obj({"run_id": _STR, "state": {"enum": RUN_STATES}, "active": _BOOL,
                            "store_status": _NSTR, "stages": {"type": "array", "items": stage},
                            "jobs": {"type": "array", "items": job},
                            "result": {"anyOf": [run_payload, {"type": "null"}]},
                            "log": {**_NSTR, "description": "1.2.0: log file of the run (null if none)"}},
                           ["run_id", "state", "active", "store_status", "stages", "jobs", "result", "log"]),
        "run.cancel": _obj({"run_id": _STR, "cancelled": _BOOL, "state": {"enum": RUN_STATES}},
                           ["run_id", "cancelled", "state"]),
        "run.outputs": _obj({"run_id": _STR, "run_dir": _STR, "exists": _BOOL,
                             "exports": {"type": "object", "additionalProperties": _STR},
                             "report": _NSTR, "report_json": _NSTR, "manifest": _NSTR, "credits": _NSTR},
                            ["run_id", "run_dir", "exists", "exports", "report", "report_json", "manifest",
                             "credits"]),
        "spend.month": _obj({"month": _STR, "ledger_eur": _NUM, "runpod_usd": {"type": ["number", "null"]},
                             "runpod_status": {"enum": ["ok", "no_key", "error"]}, "runpod_error": _NSTR,
                             "total_eur": _NUM, "monthly_cap_eur": _NUM, "remaining_eur": _NUM},
                            ["month", "ledger_eur", "runpod_usd", "runpod_status", "runpod_error", "total_eur",
                             "monthly_cap_eur", "remaining_eur"]),
        "shutdown": _obj({"ok": {"const": True}}, ["ok"]),
        "runs.list": _obj({"runs": {"type": "array", "items": run_summary}}, ["runs"]),
        "run.archive": _obj({"run_id": _STR, "path": {**_STR, "description": "new version folder"}},
                            ["run_id", "path"]),
        "runpod.status": _obj({"key": {**_BOOL, "description": "RUNPOD_API_KEY is set (its value is never sent)"},
                               "render": endpoint_status, "audio": endpoint_status}, ["key", "render", "audio"]),
    }
    events = {
        "server.ready": _obj({"protocol": _STR, "engine": _STR, "pid": _INT}, ["protocol", "engine", "pid"]),
        "run.stage": _obj({"run_id": _STR, **stage["properties"], "status": {"enum": STAGE_EVENTS}},
                          ["run_id", *stage["required"]]),
        "run.job": _obj({"run_id": _STR, **job["properties"]}, ["run_id", *job["required"]]),
        "run.finished": _obj({"run_id": _STR, "outcome": {"enum": RUN_OUTCOMES},
                              "result": {"anyOf": [run_payload, {"type": "null"}]}, "message": _NSTR,
                              "issues": {"type": "array", "items": quality_issue},
                              "exit_code": {"type": ["integer", "null"]},
                              "remote": {"anyOf": [remote, {"type": "null"}]}},
                             ["run_id", "outcome", "result", "message", "issues", "exit_code", "remote"]),
    }
    request = {
        **_obj({"id": _ID, "method": {"enum": METHODS}, "params": {"type": "object"}}, ["id", "method"]),
        "allOf": [{"if": {"properties": {"method": {"const": m}}, "required": ["method"]},
                   "then": {"properties": {"params": _ref("params", m)}}} for m in METHODS],
    }
    response = _obj({"id": _ID, "result": {"type": "object"}}, ["id", "result"])
    error = _obj({"id": {"type": ["string", "integer", "null"]},
                  "error": _obj({"code": {"enum": ERROR_CODES}, "message": _STR, "data": {}}, ["code", "message"])},
                 ["id", "error"])
    event = {
        **_obj({"event": {"enum": EVENTS}, "data": {"type": "object"}}, ["event", "data"]),
        "allOf": [{"if": {"properties": {"event": {"const": e}}, "required": ["event"]},
                   "then": {"properties": {"data": _ref("events", e)}}} for e in EVENTS],
    }
    return {"request": request, "message": {"oneOf": [_ref("response"), _ref("error_response"), _ref("event")]},
            "response": response, "error_response": error, "event": event,
            "params": params, "results": results, "events": events,
            "brief_issue": issue, "quality_issue": quality_issue, "run_payload": run_payload}


def build_schema() -> dict[str, Any]:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"https://immersive-ai-studio/schemas/serve-{PROTOCOL_VERSION}.schema.json",
        "title": "ias serve JSON-lines protocol",
        "description": "One JSON object per line. Client lines match $defs/request; server lines match "
                       "$defs/message. Results: $defs/results/<method>; event data: $defs/events/<event>.",
        "version": PROTOCOL_VERSION,
        "oneOf": [_ref("request"), _ref("message")],
        "$defs": _defs(),
    }


def schema_filename() -> str:
    return f"serve-{PROTOCOL_VERSION}.schema.json"


def write_schema(path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(build_schema(), indent=2) + "\n")
    return path
