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
PROTOCOL_VERSION = "1.1.0"

METHODS = ["hello", "plugins.list", "brief.validate", "estimate", "run.start", "run.status", "run.cancel",
           "run.outputs", "spend.month", "shutdown"]
EVENTS = ["server.ready", "run.stage", "run.job", "run.finished"]
ERROR_CODES = ["parse_error", "invalid_request", "method_not_found", "invalid_params", "internal_error",
               "brief_invalid", "plugin_error", "approval_required", "approval_exceeded", "over_budget",
               "billing_unavailable", "run_active", "run_not_found"]
RUN_OUTCOMES = ["passed", "failed", "blocked", "cancelled", "error"]
RUN_STATES = ["running", "cancelling", *RUN_OUTCOMES, "unknown"]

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
                        "costs": {"type": "object"}, "report": _STR},
                       ["run_id", "passed", "exports", "costs", "report"], extra=True)
    stage = _obj({"stage": _STR, "status": _STR, "started": {"type": ["number", "null"]},
                  "finished": {"type": ["number", "null"]}, "error": _NSTR},
                 ["stage", "status", "started", "finished", "error"])
    job = _obj({"job_id": _STR, "kind": _STR, "backend": _STR, "status": _STR, "attempts": _INT,
                "frames_done": _INT, "frames_total": _INT, "error": _NSTR},
               ["job_id", "kind", "backend", "status", "attempts", "frames_done", "frames_total", "error"])
    run_ref = {"run_id": _STR, "workdir": _STR}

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
            ["approved_total_eur"])}), **_ONE_BRIEF},
        "run.status": _obj(run_ref, ["run_id"]),
        "run.cancel": _obj(run_ref, ["run_id"]),
        "run.outputs": _obj(run_ref, ["run_id"]),
        "spend.month": _obj({"workdir": _STR, "monthly_cap": {**_NUM, "minimum": 0}}),
        "shutdown": _obj({}),
    }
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
                           "paid": _BOOL, "estimate": {"anyOf": [estimate, {"type": "null"}]}, "pid": _INT},
                          ["run_id", "workdir", "run_dir", "state", "paid", "estimate", "pid"]),
        "run.status": _obj({"run_id": _STR, "state": {"enum": RUN_STATES}, "active": _BOOL,
                            "store_status": _NSTR, "stages": {"type": "array", "items": stage},
                            "jobs": {"type": "array", "items": job},
                            "result": {"anyOf": [run_payload, {"type": "null"}]}},
                           ["run_id", "state", "active", "store_status", "stages", "jobs", "result"]),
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
    }
    events = {
        "server.ready": _obj({"protocol": _STR, "engine": _STR, "pid": _INT}, ["protocol", "engine", "pid"]),
        "run.stage": _obj({"run_id": _STR, **stage["properties"], "status": {"enum": ["computed", "cached", "failed"]}},
                          ["run_id", *stage["required"]]),
        "run.job": _obj({"run_id": _STR, **job["properties"]}, ["run_id", *job["required"]]),
        "run.finished": _obj({"run_id": _STR, "outcome": {"enum": RUN_OUTCOMES},
                              "result": {"anyOf": [run_payload, {"type": "null"}]}, "message": _NSTR,
                              "issues": {"type": "array", "items": quality_issue},
                              "exit_code": {"type": ["integer", "null"]}},
                             ["run_id", "outcome", "result", "message", "issues", "exit_code"]),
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
