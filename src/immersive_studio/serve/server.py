"""``ias serve``: request dispatch and method handlers.

Requests are read on the protected stdin channel, validated against the published
schema and handled on a small thread pool, so a slow ``estimate`` never blocks a
``run.cancel``. Responses carry the request ``id``; events are unsolicited.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

import jsonschema
import yaml

from .. import __version__
from .channel import Channel
from .redaction import redact
from .runs import DEFAULT_LIST_LIMIT, RunManager, describe, list_runs, log_path
from .schema import CAPABILITIES_1_2, CAPABILITIES_1_3, EVENTS, METHODS, PROTOCOL_VERSION, build_schema

log = logging.getLogger("immersive_studio.serve")

# paid estimates may move a little between the estimate the user saw and the
# server-side re-estimate (e.g. a price env var); anything above this is refused
APPROVAL_TOLERANCE_EUR = 0.01
APPROVAL_TOLERANCE_REL = 0.01


class ServeError(Exception):
    def __init__(self, code: str, message: str, data: Any = None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


class Server:
    def __init__(self, channel: Channel, workdir: Path, max_workers: int = 4, runpod_http=None):
        self.ch = channel
        self.workdir = Path(workdir).resolve()
        self.schema = build_schema()
        self.runs = RunManager(self.event)
        self.runpod_http = runpod_http  # injectable RunPod transport of runpod.status (tests)
        self.pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="serve")
        self._validators: dict[str, jsonschema.Draft202012Validator] = {}
        self._start_lock = threading.Lock()
        self._locks_guard = threading.Lock()
        self._wd_locks: dict[Path, threading.Lock] = {}
        self.handlers: dict[str, Callable[[dict], dict]] = {
            "hello": self.hello, "plugins.list": self.plugins_list, "brief.validate": self.brief_validate,
            "estimate": self.estimate, "run.start": self.run_start, "run.status": self.run_status,
            "run.cancel": self.run_cancel, "run.outputs": self.run_outputs, "spend.month": self.spend_month,
            "runs.list": self.runs_list, "run.archive": self.run_archive, "runpod.status": self.runpod_status,
            "shutdown": lambda p: {"ok": True}}
        assert sorted(self.handlers) == sorted(METHODS)

    # ------------------------------------------------------------------ transport
    def _send(self, obj: dict[str, Any]) -> None:
        if not self.ch.send(redact(obj)):
            log.warning("data channel closed; dropped %s", obj.get("event") or obj.get("id"))

    def event(self, name: str, data: dict[str, Any]) -> None:
        self._send({"event": name, "data": data})

    def reply(self, rid: Any, result: dict[str, Any]) -> None:
        self._send({"id": rid, "result": result})

    def fail(self, rid: Any, code: str, message: str, data: Any = None) -> None:
        err: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            err["data"] = data
        self._send({"id": rid, "error": err})

    def _params_errors(self, method: str, params: dict) -> list[str]:
        v = self._validators.get(method)
        if v is None:
            v = self._validators[method] = jsonschema.Draft202012Validator(
                {"$defs": self.schema["$defs"], "$ref": f"#/$defs/params/{method}"})
        return [f"{'/'.join(map(str, e.absolute_path)) or '(params)'}: {e.message}" for e in v.iter_errors(params)]

    def serve_forever(self) -> int:
        self.event("server.ready", {"protocol": PROTOCOL_VERSION, "engine": __version__, "pid": os.getpid()})
        try:
            while True:
                raw = self.ch.read_line()
                if raw is None:
                    log.info("stdin closed: shutting down")
                    break
                if not raw.strip():
                    continue
                if self.dispatch(raw) == "shutdown":
                    break
        finally:
            self.close()
        return 0

    def dispatch(self, raw: bytes) -> str | None:
        try:
            msg = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self.fail(None, "parse_error", f"invalid JSON: {exc}")
            return None
        rid = msg.get("id") if isinstance(msg, dict) else None
        if not isinstance(rid, (str, int)) or isinstance(rid, bool):
            rid = None
        if not isinstance(msg, dict) or rid is None or not isinstance(msg.get("method"), str):
            self.fail(rid, "invalid_request", "a request is an object with 'id' (string or integer) and 'method'")
            return None
        method = msg["method"]
        if method not in self.handlers:
            self.fail(rid, "method_not_found", f"unknown method {method!r}", {"methods": METHODS})
            return None
        params = msg.get("params", {})
        if not isinstance(params, dict):
            self.fail(rid, "invalid_params", "'params' must be an object")
            return None
        errors = self._params_errors(method, params)
        if errors:
            self.fail(rid, "invalid_params", "; ".join(errors), {"errors": errors})
            return None
        if method == "shutdown":
            self.reply(rid, {"ok": True})
            return "shutdown"
        self.pool.submit(self._handle, rid, method, params)
        return None

    def _handle(self, rid: Any, method: str, params: dict) -> None:
        try:
            self.reply(rid, self.handlers[method](params))
        except ServeError as exc:
            self.fail(rid, exc.code, exc.message, exc.data)
        except Exception as exc:
            log.exception("%s failed", method)
            self.fail(rid, "internal_error", f"{type(exc).__name__}: {exc}")

    def close(self) -> None:
        self.runs.shutdown()  # the app went away: never leave orphan runs behind
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.ch.close()

    # ------------------------------------------------------------------ helpers
    def _workdir(self, p: dict) -> Path:
        return Path(p["workdir"]).expanduser().resolve() if p.get("workdir") else self.workdir

    @staticmethod
    def _brief_text(p: dict) -> tuple[str, str | None]:
        if "brief_text" in p:
            return p["brief_text"], None
        path = Path(p["brief"]).expanduser().resolve()
        try:
            return path.read_text(), str(path)
        except OSError as exc:
            raise ServeError("invalid_params", f"cannot read brief {str(path)!r}: {exc.strerror}") from None

    def _production(self, p: dict, plugins: list[str] | None = None):
        from ..core.brief import production_from_dict
        from .briefcheck import validate_text
        text, path = self._brief_text(p)
        try:
            data = yaml.safe_load(text)
            return production_from_dict(data), text, path
        except Exception:
            report = validate_text(text, plugins)
            first = next((i for i in report["issues"] if i["severity"] == "error"), None)
            msg = first["message"] if first else "invalid brief"
            raise ServeError("brief_invalid", f"brief is not valid: {msg}", {"issues": report["issues"]}) from None

    @staticmethod
    def _config(p: dict, workdir: Path) -> dict[str, Any]:
        """StudioConfig kwargs (JSON-serialisable): same defaults as ``ias run``."""
        return dict(workdir=str(workdir), monthly_cap_eur=float(p.get("monthly_cap", 100.0)), allow_paid=False,
                    external_spent_month_eur=0.0, preview_scale=float(p.get("scale", 1.0)),
                    render_fps=p.get("fps"), supersample=int(p.get("aa", 2)), enabled_plugins=p.get("plugins"),
                    deliveries=p.get("deliveries"), worker_mode="inline", quality=p.get("quality", "preview"),
                    gpu=p.get("gpu", "local"), audio=p.get("audio"))  # audio: not in the run fingerprint

    @staticmethod
    def _pipeline(cfg: dict[str, Any]):
        from ..core.pipeline import Pipeline
        from .child import config_from_spec
        return Pipeline(config_from_spec(cfg))

    def _estimate(self, pipe, prod) -> dict[str, Any]:
        from ..core.plugins import PluginError
        try:
            return pipe.estimate(prod)
        except PluginError as exc:
            raise ServeError("plugin_error", str(exc)) from None

    # ------------------------------------------------------------------ methods
    def hello(self, p: dict) -> dict:
        from ..render.base import backends
        from ..providers.runpod_audio import RunPodQwen3TTS
        caps = ["brief.validate.positions", "run.progress", "run.cancel", "approval.paid", "approval.run_cap",
                "estimate.breakdown", *CAPABILITIES_1_2, *CAPABILITIES_1_3]
        bks = backends()
        if bks["blender"].available():
            caps.append("render.blender.local")
        if bks["runpod"].available():
            caps.append("render.runpod")
        if RunPodQwen3TTS().available():  # IAS_RUNPOD_AUDIO_ENDPOINT + RUNPOD_API_KEY
            caps.append("audio.runpod")
        if os.environ.get("RUNPOD_API_KEY"):
            caps.append("spend.runpod_billing")
        return {"protocol": PROTOCOL_VERSION, "engine": __version__, "capabilities": caps, "methods": METHODS,
                "events": EVENTS, "pid": os.getpid()}

    def plugins_list(self, p: dict) -> dict:
        from ..core.plugins import PluginRegistry
        reg = PluginRegistry().discover()
        out = []
        for pid in reg.ids:
            pl = reg.get(pid)
            out.append({"id": pid, "version": pl.version, "description": pl.description,
                        "templates": sorted(f"{pid}.{t}" for t in pl.templates()),
                        "generators": sorted(f"{pid}.{g}" for g in pl.generators()),
                        "validators": len(pl.validators())})
        return {"plugins": out}

    def brief_validate(self, p: dict) -> dict:
        from .briefcheck import validate_text
        text, _ = self._brief_text(p)
        return validate_text(text, p.get("plugins"))

    def _workdir_lock(self, workdir: Path) -> threading.Lock:
        with self._locks_guard:
            return self._wd_locks.setdefault(workdir, threading.Lock())

    def estimate(self, p: dict) -> dict:
        workdir = self._workdir(p)
        prod, _, _ = self._production(p, p.get("plugins"))
        # estimates of one workdir share a scratch run dir (<run_id>-estimate) and the store: one at a time,
        # never interleaved with the estimate/spawn of run.start (the running child is a separate process)
        with self._workdir_lock(workdir):
            return self._estimate(self._pipeline(self._config(p, workdir)), prod)

    def run_start(self, p: dict) -> dict:
        with self._start_lock:  # serialise the one-run-per-workdir check with the spawn
            with self._workdir_lock(self._workdir(p)):
                return self._run_start(p)

    def _run_start(self, p: dict) -> dict:
        from . import compat
        workdir = self._workdir(p)
        busy = self.runs.active_in(workdir)
        if busy is not None:  # one run per workdir: the inline worker drains the whole queue of the store
            raise ServeError("run_active", f"run {busy.run_id} is still active in this workdir",
                             {"run_id": busy.run_id})
        prod, text, path = self._production(p, p.get("plugins"))
        cfg = self._config(p, workdir)
        pipe = self._pipeline(cfg)
        components = compat.paid_components(pipe, prod)  # voice / music / render: env only, no network
        self._refuse_early(p, pipe, prod, components)  # 1.3.0: configuration and brief before approval
        paid = bool(components)
        # the run id the child will use, taken BEFORE estimating (estimate times the production in place);
        # allow_paid is part of the fingerprint
        run_id = pipe.run_id(prod, allow_paid=True) if paid else compat.run_id(pipe, prod)
        est = None
        if paid:
            est, external, limit = self._approve_paid(p, pipe, prod, cfg, components)
            pipe.cfg.allow_paid = True
            # the approval covers this attempt's new spend; the engine caps the run id cumulatively,
            # so what earlier attempts of the same run already settled is added to the cap
            prior = pipe.costs.spent_run(run_id, committed_only=True)
            cfg.update(allow_paid=True, external_spent_month_eur=external,
                       approved_total_eur=round(prior + limit, 6))
        if path is None:  # inline brief: the child needs a file
            path = str(workdir / "serve" / "briefs" / f"{hashlib.sha256(text.encode()).hexdigest()[:16]}.yaml")
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text(text)
        archive_dir = None
        if p.get("archive"):  # kept in the spec, never in StudioConfig: the run id does not change
            archive_dir = Path(p["archive_dir"]).expanduser().resolve() if p.get("archive_dir") \
                else workdir / "exports"
        h = self.runs.start(run_id=run_id, workdir=workdir, config=cfg, brief=path, paid=paid,
                            archive_dir=archive_dir)
        return {"run_id": run_id, "workdir": str(workdir), "run_dir": str(workdir / "runs" / run_id),
                "state": "running", "paid": paid, "estimate": est, "pid": h.proc.pid, "log": str(log_path(workdir, run_id))}

    @staticmethod
    def _refuse_early(p: dict, pipe, prod, components: list[str]) -> None:
        """Refuse a paid run.start before anything is estimated, reserved or started (1.3.0).

        A component is requested as paid when the configuration selects a paid engine for it
        (``components``), when ``gpu`` selects a paid render backend, or when ``audio: "runpod"`` is
        asked for and the brief has voices or music: an explicit RunPod audio request never falls
        back to a free engine silently. ``not_configured`` lists the missing environment variables
        (names only); ``brief_not_approved`` stops a quality that requires an approved brief.
        """
        from ..core.model import ApprovalState
        from . import compat
        requested = list(components)
        if compat.render_is_paid(pipe) and "render" not in requested:
            requested.append("render")
        if p.get("audio") == "runpod":
            if any(sc.narration or sc.dialogue for sc in prod.iter_scenes()) and "voice" not in requested:
                requested.append("voice")
            if prod.metadata.get("music") and "music" not in requested:
                requested.append("music")
        if not requested:
            return
        key = bool(os.environ.get("RUNPOD_API_KEY"))
        needs = {"render": "IAS_RUNPOD_ENDPOINT", "voice": "IAS_RUNPOD_AUDIO_ENDPOINT",
                 "music": "IAS_RUNPOD_AUDIO_ENDPOINT"}
        missing = {c: [v for v, ok in (("RUNPOD_API_KEY", key), (needs[c], bool(os.environ.get(needs[c])))) if not ok]
                   for c in requested}
        missing = {c: v for c, v in missing.items() if v}
        if missing:
            names = sorted({v for vs in missing.values() for v in vs})
            raise ServeError("not_configured",
                             f"RunPod is not configured for {', '.join(sorted(missing))}: set {', '.join(names)}",
                             {"components": sorted(requested), "missing": missing})
        if pipe.quality.requires_approval and prod.approval != ApprovalState.APPROVED:
            raise ServeError("brief_not_approved",
                             f"{pipe.quality.id} renders require an approved brief: set approval: approved in the "
                             "brief after review", {"quality": pipe.quality.id, "approval": str(prod.approval.value)})

    def _approve_paid(self, p: dict, pipe, prod, cfg: dict, components: list[str]) -> tuple[dict, float, float]:
        """Gate for any paid component (voice, music, render). Refusal without approval is free:
        nothing is estimated or called. Returns (fresh estimate, RunPod month spend, approved limit)."""
        from . import compat
        approval = p.get("approval")
        if not approval:
            raise ServeError("approval_required",
                             f"this run spends money ({', '.join(components)}): call estimate, show it, then resend "
                             "run.start with approval.approved_total_eur",
                             {"backend": compat.backend_id(pipe), "paid": True, "components": components})
        approved = float(approval["approved_total_eur"])
        est = self._estimate(pipe, prod)
        limit = approved * (1 + APPROVAL_TOLERANCE_REL) + APPROVAL_TOLERANCE_EUR
        if est["total_eur"] > limit:
            raise ServeError("approval_exceeded",
                             f"fresh estimate {est['total_eur']:.4f} EUR exceeds the approved "
                             f"{approved:.4f} EUR", {"approved_total_eur": approved, "estimate": est})
        if not est["within_caps"]:
            raise ServeError("over_budget", "estimate exceeds the monthly cap or the production budget",
                             {"estimate": est})
        external = 0.0
        if os.environ.get("RUNPOD_API_KEY"):
            from ..cloud.runpod_admin import RunPodAdmin
            try:
                external = float(RunPodAdmin().month_spend_usd())  # USD counted 1:1 as EUR (conservative)
            except Exception as exc:  # unknown real spend: do not spend more
                raise ServeError("billing_unavailable", f"cannot read RunPod spend: {type(exc).__name__}: {exc}")
            if est["month_spent_eur"] + external + est["total_eur"] > cfg["monthly_cap_eur"] + 1e-9:
                raise ServeError("over_budget", "monthly cap would be exceeded including RunPod billing",
                                 {"estimate": est, "runpod_month_usd": external})
        return est, external, limit

    def _known(self, run_id: str, workdir: Path) -> bool:
        if self.runs.get(run_id) is not None or (workdir / "runs" / run_id).is_dir():
            return True
        db = workdir / "studio.db"
        if not db.exists():
            return False
        from ..core.store import Store
        return bool(Store(db).q("SELECT 1 FROM runs WHERE id=?", (run_id,)))

    def run_status(self, p: dict) -> dict:
        h = self.runs.get(p["run_id"])
        workdir = h.workdir if h and not p.get("workdir") else self._workdir(p)
        if not self._known(p["run_id"], workdir):
            raise ServeError("run_not_found", f"unknown run {p['run_id']!r} in {workdir}")
        return describe(p["run_id"], workdir, h)

    def run_cancel(self, p: dict) -> dict:
        h = self.runs.get(p["run_id"])
        if h is None:
            raise ServeError("run_not_found", f"run {p['run_id']!r} was not started by this server")
        cancelled = self.runs.cancel(h)
        return {"run_id": h.run_id, "cancelled": cancelled, "state": h.state}

    def run_outputs(self, p: dict) -> dict:
        h = self.runs.get(p["run_id"])
        workdir = h.workdir if h and not p.get("workdir") else self._workdir(p)
        if not self._known(p["run_id"], workdir):
            raise ServeError("run_not_found", f"unknown run {p['run_id']!r} in {workdir}")
        run_dir = workdir / "runs" / p["run_id"]
        exports: dict[str, str] = {}
        manifest = run_dir / "manifest.json"
        try:
            exports = {k: v["path"] for k, v in json.loads(manifest.read_text()).get("exports", {}).items()}
        except (OSError, json.JSONDecodeError, KeyError, AttributeError):
            if (workdir / "studio.db").exists():
                from ..core.store import Store
                exports = {a["meta"].get("format", a["id"]): a["uri"]
                           for a in Store(workdir / "studio.db").artifacts(p["run_id"]) if a["kind"] == "export"}

        def opt(name: str) -> str | None:
            f = run_dir / name
            return str(f) if f.exists() else None
        return {"run_id": p["run_id"], "run_dir": str(run_dir), "exists": run_dir.is_dir(), "exports": exports,
                "report": opt("quality_report.md"), "report_json": opt("quality_report.json"),
                "manifest": opt("manifest.json"), "credits": opt("CREDITS.txt")}

    def runs_list(self, p: dict) -> dict:
        workdir = self._workdir(p)
        handles = {rid: h for rid, h in self.runs.handles().items() if h.workdir == workdir}
        return {"runs": list_runs(workdir, handles, p.get("production_id"), p.get("limit", DEFAULT_LIST_LIMIT))}

    def run_archive(self, p: dict) -> dict:
        from ..delivery.archive import archive_exports
        h = self.runs.get(p["run_id"])
        workdir = h.workdir if h and not p.get("workdir") else self._workdir(p)
        if not self._known(p["run_id"], workdir):
            raise ServeError("run_not_found", f"unknown run {p['run_id']!r} in {workdir}")
        if h is not None and h.active:  # its run dir is being rewritten
            raise ServeError("run_active", f"run {p['run_id']} is still active", {"run_id": p["run_id"]})
        dest = Path(p["dest"]).expanduser().resolve() if p.get("dest") else workdir / "exports"
        try:
            path = archive_exports(workdir / "runs" / p["run_id"], dest)  # new version folder, never overwrites
        except (FileNotFoundError, json.JSONDecodeError) as exc:
            raise ServeError("not_archivable", f"run {p['run_id']} has no complete outputs to archive: {exc}",
                             {"run_id": p["run_id"]}) from None
        return {"run_id": p["run_id"], "path": str(path)}

    def runpod_status(self, p: dict) -> dict:
        from .runpod_status import runpod_status
        return runpod_status(http=self.runpod_http)

    def spend_month(self, p: dict) -> dict:
        from ..core.costs import CostGuard, CostPolicy, _month
        from ..core.store import Store
        workdir = self._workdir(p)
        cap = float(p.get("monthly_cap", 100.0))
        db = workdir / "studio.db"
        ledger = CostGuard(Store(db), CostPolicy(cap)).spent_month() if db.exists() else 0.0
        usd, status, error = None, "no_key", None
        if os.environ.get("RUNPOD_API_KEY"):
            from ..cloud.runpod_admin import RunPodAdmin
            try:
                usd, status = round(float(RunPodAdmin().month_spend_usd()), 4), "ok"
            except Exception as exc:  # degrade softly: the ledger is still shown
                status, error = "error", f"{type(exc).__name__}: {exc}"
        total = round(ledger + (usd or 0.0), 4)
        return {"month": _month(), "ledger_eur": round(ledger, 4), "runpod_usd": usd, "runpod_status": status,
                "runpod_error": error, "total_eur": total, "monthly_cap_eur": cap,
                "remaining_eur": round(cap - total, 4)}


def serve_main(workdir: str | Path = "studio-data") -> int:
    channel = Channel.protect_stdio()  # first thing: from here on fd 1 is stderr for everyone else
    root = logging.getLogger()
    for hdl in list(root.handlers):
        root.removeHandler(hdl)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s [serve] %(message)s", stream=sys.stderr)
    return Server(channel, Path(workdir)).serve_forever()
