"""Command line: ias run | worker | schema | plugins."""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .core.brief import load_brief
from .core.pipeline import Pipeline, PipelineBlocked, StudioConfig
from .core.plugins import PluginRegistry
from .core.store import Store
from .core.uss import write_json_schema


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ias", description="Immersive AI Studio")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run the production pipeline on a brief")
    r.add_argument("brief")
    r.add_argument("--workdir", default="studio-data")
    r.add_argument("--plugins", help="comma-separated enabled plugins (default: all installed)")
    r.add_argument("--deliveries", help="comma-separated delivery formats override")
    r.add_argument("--scale", type=float, default=1.0, help="preview resolution scale")
    r.add_argument("--fps", type=int, help="preview frame-rate override")
    r.add_argument("--aa", type=int, default=2, help="anti-aliasing: k*k samples per pixel (1 = off)")
    r.add_argument("--quality", default="preview", choices=["preview", "draft", "cinematic"])
    r.add_argument("--gpu", default="local", choices=["local", "runpod"],
                   help="where Blender renders run (runpod = on-demand GPU, paid, needs --allow-paid)")
    r.add_argument("--monthly-cap", type=float, default=100.0)
    r.add_argument("--allow-paid", action="store_true", help="authorise paid providers (still capped)")
    r.add_argument("--external-workers", action="store_true", help="enqueue renders for `ias worker`")
    w = sub.add_parser("worker", help="run a render worker")
    w.add_argument("--workdir", default="studio-data")
    w.add_argument("--idle-exit", type=float, default=None)
    s = sub.add_parser("schema", help="write the USS JSON Schema")
    s.add_argument("out", nargs="?", default="schemas/uss.schema.json")
    sub.add_parser("plugins", help="list installed plugins")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    if a.cmd == "schema":
        write_json_schema(Path(a.out))
        print(a.out)
        return 0
    if a.cmd == "plugins":
        reg = PluginRegistry().discover()
        for pid in reg.ids:
            p = reg.get(pid)
            print(f"{pid} {p.version}: {p.description}")
            print(f"  templates={sorted(p.templates())} generators={sorted(p.generators())} "
                  f"validators={len(p.validators())}")
        return 0
    if a.cmd == "worker":
        from .workers.worker import Worker
        Worker(Store(Path(a.workdir) / "studio.db")).serve(stop_after_idle_s=a.idle_exit)
        return 0

    cfg = StudioConfig(workdir=Path(a.workdir), monthly_cap_eur=a.monthly_cap, allow_paid=a.allow_paid,
                       preview_scale=a.scale, render_fps=a.fps, supersample=a.aa,
                       enabled_plugins=a.plugins.split(",") if a.plugins else None,
                       deliveries=a.deliveries.split(",") if a.deliveries else None,
                       worker_mode="external" if a.external_workers else "inline",
                       quality=a.quality, gpu=a.gpu)
    prod = load_brief(a.brief)
    try:
        res = Pipeline(cfg).run(prod)
    except PipelineBlocked as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"run_id": res.run_id, "passed": res.report.passed, "exports": res.exports,
                      "costs": res.manifest["costs"], "report": str(res.run_dir / "quality_report.md")}, indent=2))
    return 0 if res.report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
