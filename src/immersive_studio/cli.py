"""Command line: ias run | estimate | worker | schema | plugins | runpod | serve."""
from __future__ import annotations

import argparse
import json
import logging
import os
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
    r.add_argument("--external-spent", type=float, default=None,
                   help="EUR already spent this month elsewhere (default: RunPod billing API when --gpu runpod)")
    r.add_argument("--estimate", action="store_true", help="dry run: print the render cost estimate and exit")
    r.add_argument("--archive", nargs="?", const="", default=None, metavar="DIR",
                   help="after a run that passed, copy its exports to a new version folder under DIR "
                        "(default <workdir>/exports); never overwrites, not part of the run id")
    w = sub.add_parser("worker", help="run a render worker")
    w.add_argument("--workdir", default="studio-data")
    w.add_argument("--idle-exit", type=float, default=None)
    s = sub.add_parser("schema", help="write the USS JSON Schema")
    s.add_argument("out", nargs="?", default="schemas/uss.schema.json")
    sub.add_parser("plugins", help="list installed plugins")
    asp = sub.add_parser("assets", help="licensed reference assets declared by plugins")
    asp.add_argument("action", choices=["list", "mirror"])
    asp.add_argument("--missing-only", action="store_true", help="mirror: skip assets already mirrored")
    rp = sub.add_parser("runpod", help="RunPod account automation (needs RUNPOD_API_KEY)")
    rps = rp.add_subparsers(dest="rcmd", required=True)
    d = rps.add_parser("deploy", help="create/update registry auth, template and serverless endpoint (free)")
    d.add_argument("--image", required=True)
    d.add_argument("--pool", default="ADA_24")
    d.add_argument("--name", default="ias-gpu-worker")
    d.add_argument("--max-workers", type=int, default=1)
    # defaults = render worker; the audio worker (--name ias-audio-worker) passes its own
    d.add_argument("--disk-gb", type=int, default=20, help="container disk of the template (GB)")
    d.add_argument("--idle-timeout", type=int, default=5, help="seconds a worker stays warm after a job (billed)")
    d.add_argument("--timeout-s", type=int, default=3600, help="execution timeout of one job (s)")
    d.add_argument("--min-cuda", default=None, help="lowest host CUDA version for workers, e.g. 12.8")
    d.add_argument("--registry-user", default=None)
    d.add_argument("--registry-password-env", default="IAS_REGISTRY_PASSWORD",
                   help="env var holding the registry password (never pass secrets as arguments)")
    rps.add_parser("spend", help="this month's serverless spend (USD) from the billing API")
    e = rps.add_parser("endpoint", help="print the endpoint id for a name")
    e.add_argument("--name", default="ias-gpu-worker")
    im = rps.add_parser("image", help="print the worker image the endpoint's template runs")
    im.add_argument("--name", default="ias-gpu-worker")
    h = rps.add_parser("health", help="endpoint worker/queue status (free, runs no job)")
    h.add_argument("--name", default="ias-gpu-worker")
    rps.add_parser("list", help="endpoints and templates on the account (ids and names)")
    pr = rps.add_parser("price", help="serverless price for a GPU pool")
    pr.add_argument("--pool", default="ADA_24")
    sv = sub.add_parser("serve", help="JSON-lines bridge on stdin/stdout for the macOS app (see docs/SERVE.md)")
    sv.add_argument("--workdir", default="studio-data", help="default studio data directory for requests")
    sv.add_argument("--write-schema", metavar="PATH", help="write the protocol JSON Schema to PATH and exit")
    a = ap.parse_args(argv)
    if a.cmd == "serve":
        from .serve import serve_main, write_schema  # lazy: the GPU worker never imports the bridge
        if a.write_schema:
            print(write_schema(a.write_schema))
            return 0
        return serve_main(a.workdir)  # protects stdout before anything else runs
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

    if a.cmd == "runpod":
        return _runpod(a)
    if a.cmd == "assets":
        from .core.external_assets import mirror
        reg = PluginRegistry().discover()
        for pid in reg.ids:
            for asset in reg.get(pid).reference_assets():
                row = {"plugin": pid, **asset.model_dump(include={"id", "url", "license", "sha256", "mirror_path"})}
                if a.action == "mirror" and asset.mirror_path:
                    if a.missing_only and Path(asset.mirror_path).exists():
                        continue
                    try:
                        path, digest = mirror(asset)
                        row.update(mirrored=str(path), mirrored_sha256=digest)
                    except Exception as exc:  # keep going: one missing upstream file must not block the rest
                        row.update(error=str(exc))
                print(json.dumps(row))
        return 0

    external = a.external_spent
    if external is None and a.gpu == "runpod" and os.environ.get("RUNPOD_API_KEY"):
        from .cloud.runpod_admin import RunPodAdmin
        external = RunPodAdmin().month_spend_usd()  # USD counted 1:1 as EUR (conservative)
    cfg = StudioConfig(workdir=Path(a.workdir), monthly_cap_eur=a.monthly_cap, allow_paid=a.allow_paid,
                       external_spent_month_eur=external or 0.0,
                       preview_scale=a.scale, render_fps=a.fps, supersample=a.aa,
                       enabled_plugins=a.plugins.split(",") if a.plugins else None,
                       deliveries=a.deliveries.split(",") if a.deliveries else None,
                       worker_mode="external" if a.external_workers else "inline",
                       quality=a.quality, gpu=a.gpu)
    prod = load_brief(a.brief)
    if a.estimate:
        print(json.dumps(Pipeline(cfg).estimate(prod), indent=2))
        return 0
    try:
        res = Pipeline(cfg).run(prod)
    except PipelineBlocked as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    out = {"run_id": res.run_id, "passed": res.report.passed, "exports": res.exports,
           "costs": res.manifest["costs"], "report": str(res.run_dir / "quality_report.md")}
    if a.archive is not None:  # outside StudioConfig: the run id never depends on it
        from .serve.child import archive_after_run
        out.update(archive_after_run(res.report.passed, res.run_dir, a.archive or Path(a.workdir) / "exports"))
        if out["archive_error"]:  # the run itself succeeded: keep its exit code
            print(f"WARNING: archive failed: {out['archive_error']}", file=sys.stderr)
    print(json.dumps(out, indent=2))
    return 0 if res.report.passed else 1


def _runpod(a) -> int:
    from .cloud.runpod_admin import RunPodAdmin
    admin = RunPodAdmin()
    if a.rcmd == "spend":
        print(json.dumps({"month_spend_usd": round(admin.month_spend_usd(), 4)}))
    elif a.rcmd == "endpoint":
        print(admin.endpoint_id(a.name))
    elif a.rcmd == "image":
        print(admin.template_image(a.name))
    elif a.rcmd == "health":
        from .render.runpod import RunPodBackend
        print(json.dumps(RunPodBackend(endpoint_id=admin.endpoint_id(a.name)).health()))
    elif a.rcmd == "list":
        print(json.dumps(admin.inventory(), indent=2))
    elif a.rcmd == "price":
        print(json.dumps({"pool": a.pool, "usd_per_s": round(admin.pool_price_usd_per_s(a.pool), 8)}))
    else:
        pw = os.environ.get(a.registry_password_env) or None
        print(json.dumps(admin.deploy(image=a.image, registry_user=a.registry_user, registry_password=pw,
                                      pool=a.pool, name=a.name, max_workers=a.max_workers,
                                      disk_gb=a.disk_gb, idle_timeout_s=a.idle_timeout,
                                      timeout_ms=a.timeout_s * 1000, min_cuda=a.min_cuda), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
