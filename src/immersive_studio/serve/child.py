"""Run child: executes one ``Pipeline.run`` in its own process (and process group).

``python -m immersive_studio.serve.child SPEC.json``. The server starts it with
stdin from /dev/null and stdout/stderr on the server's stderr, so nothing here can
reach the protocol channel. The outcome is written atomically to ``spec["result"]``
as ``{"outcome", "result", "message", "issues"}`` (the server turns it into the
``run.finished`` event). Running in a separate process makes cancellation real:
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
