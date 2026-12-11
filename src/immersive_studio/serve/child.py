"""Run child: executes one ``Pipeline.run`` in its own process (and process group).

``python -m immersive_studio.serve.child SPEC.json``. The server starts it with
stdin from /dev/null and stdout/stderr on a pipe that it copies to the run's log file
and to its own stderr, so nothing here can reach the protocol channel. The outcome is
written atomically to ``spec["result"]`` as ``{"outcome", "result", "message", "issues"}``
(the server turns it into the ``run.finished`` event). With ``spec["archive"]`` a run
that passed is also archived (``result.archive``), outside the pipeline configuration. Running in a separate process makes cancellation real:
the server terminates the whole process group (ffmpeg, Blender, TTS included).
"""
from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

EXIT = {"passed": 0, "failed": 1, "blocked": 2, "error": 3}


def config_from_spec(cfg: dict[str, Any]):
    from ..core.pipeline import StudioConfig
    return StudioConfig(**{**cfg, "workdir": Path(cfg["workdir"])})


def _write(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, default=str))
    os.replace(tmp, path)


def archive_after_run(passed: bool, run_dir: Path, dest: str | Path) -> dict[str, Any]:
    """Versioned copy of a finished run's exports (``ias run --archive``, ``run.start`` ``archive``).

    Only a run that passed is archived. Never raises: an archive failure must not turn a succeeded
    (possibly paid) run into an error, so it is reported in ``archive_error`` instead.
    """
    if not passed:
        return {"archive": None, "archive_error": None}
    from ..delivery.archive import archive_exports
    try:
        return {"archive": str(archive_exports(run_dir, dest)), "archive_error": None}
    except Exception as exc:
        logging.getLogger(__name__).warning("archive of %s failed: %s", run_dir, exc)
        return {"archive": None, "archive_error": f"{type(exc).__name__}: {exc}"}


class ArchiveCancelled(BaseException):
    """SIGTERM while archiving (a ``run.cancel`` after the pipeline finished). A BaseException, so it
    passes through ``archive_after_run``'s error handling and the partial version folder is removed."""


def _archive_cancellable(passed: bool, run_dir: Path, dest: str | Path) -> dict[str, Any]:
    import signal
    import threading

    def stop(signum, frame):
        raise ArchiveCancelled()
    main = threading.current_thread() is threading.main_thread()  # signal handlers: main thread only
    prev = signal.signal(signal.SIGTERM, stop) if main else None
    try:
        return archive_after_run(passed, run_dir, dest)
    except ArchiveCancelled:
        return {"archive": None, "archive_error": "cancelled while archiving; the run keeps its outcome "
                                                  "(archive it again with run.archive)"}
    finally:
        if main:
            signal.signal(signal.SIGTERM, prev)


def execute(spec: dict[str, Any]) -> dict[str, Any]:
    from ..core.brief import load_brief
    from ..core.costs import BudgetExceeded, PaidProviderNotAuthorized
    from ..core.pipeline import Pipeline, PipelineBlocked
    from ..core.plugins import PluginError

    out: dict[str, Any] = {"outcome": "error", "result": None, "message": None, "issues": [],
                           "run_id": spec.get("run_id")}
    try:
        res = Pipeline(config_from_spec(spec["config"])).run(load_brief(spec["brief"]))
        out.update(outcome="passed" if res.report.passed else "failed", run_id=res.run_id,
                   result={"run_id": res.run_id, "passed": res.report.passed, "exports": res.exports,
                           "costs": res.manifest["costs"], "report": str(res.run_dir / "quality_report.md")},
                   issues=[i.model_dump() for i in res.report.issues if i.severity != "info"])
        if spec.get("archive"):  # outside the pipeline: never part of the config or the run id
            if spec.get("result"):  # the work is done: recorded before archiving, so a late cancel keeps it
                pending = {**out, "result": {**out["result"], "archive": None,
                                             "archive_error": "archive not completed (the run process "
                                                              "stopped while copying)"}}
                _write(Path(spec["result"]), pending)
            out["result"].update(_archive_cancellable(res.report.passed, res.run_dir, spec["archive"]["dest"]))
    except PipelineBlocked as exc:
        out.update(outcome="blocked", message=str(exc),
                   issues=[i.model_dump() for i in exc.report.issues] if exc.report else [])
    except (BudgetExceeded, PaidProviderNotAuthorized, PluginError) as exc:
        out.update(outcome="blocked", message=f"{type(exc).__name__}: {exc}")
    except Exception as exc:
        logging.getLogger(__name__).exception("run failed")
        out.update(outcome="error", message=f"{type(exc).__name__}: {exc}")
    return out


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    logging.basicConfig(level=logging.INFO, format="%(levelname)s [run] %(message)s", stream=sys.stderr)
    spec = json.loads(Path(argv[0]).read_text())
    out = execute(spec)
    _write(Path(spec["result"]), out)
    return EXIT.get(out["outcome"], 3)


if __name__ == "__main__":
    raise SystemExit(main())
