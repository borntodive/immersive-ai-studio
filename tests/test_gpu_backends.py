"""Cinematic path: Blender backend, RunPod GPU backend (fake transport), quality gates, spend control."""
from __future__ import annotations

import base64
import importlib.util
import io
import json
import os
import shutil
from pathlib import Path

import numpy as np
import pytest
import yaml
from PIL import Image

from immersive_studio.core.brief import load_brief, production_from_dict
from immersive_studio.core.costs import PaidProviderNotAuthorized
from immersive_studio.core.pipeline import Pipeline, PipelineBlocked
from immersive_studio.render.base import RUNTIME, BlenderBackend, PreviewBackend
from immersive_studio.render.quality import PROFILES
from immersive_studio.render.runpod import RunPodBackend, RunPodError
from immersive_studio.workers import runpod_handler

from conftest import FOREST, make_config


def _png(w, h, value=90) -> str:
    buf = io.BytesIO()
    img = np.full((h, w, 3), value, np.uint8)
    img[: h // 2, : w // 2] = 200  # some structure
    Image.fromarray(img).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


class FakeRunPod:
    """Simulates the RunPod serverless HTTP API."""

    def __init__(self, fail=False, never_finish=False, exec_ms=4000):
        self.calls, self.jobs = [], {}
        self.fail, self.never_finish, self.exec_ms = fail, never_finish, exec_ms

    def __call__(self, method, url, headers, body):
        assert headers["authorization"] == "Bearer test-key"
        self.calls.append((method, url))
        if url.endswith("/health"):
            return {"workers": {"idle": 0, "running": 0}, "jobs": {"inQueue": 0}}
        if url.endswith("/run"):
            jid = f"job{len(self.jobs)}"
            self.jobs[jid] = {"inp": json.loads(body)["input"], "polls": 0}
            return {"id": jid, "status": "IN_QUEUE"}
        if "/cancel/" in url:
            return {"status": "CANCELLED"}
        jid = url.rsplit("/", 1)[-1]
        job = self.jobs[jid]
        job["polls"] += 1
        if self.never_finish or job["polls"] < 2:
            return {"id": jid, "status": "IN_PROGRESS"}
        if self.fail:
            return {"id": jid, "status": "FAILED", "error": "cuda oom"}
        inp = job["inp"]
        tags = {0: "mono", -1: "left", 1: "right"}
        frames = {tags[e]: {f"{f:05d}.png": _png(inp["width"], inp["height"], 90 + 10 * (e == 1))
                            for f in inp["frames"]} for e in inp["eyes"]}
        return {"id": jid, "status": "COMPLETED", "executionTime": self.exec_ms, "delayTime": 1000,
                "output": {"frames": frames, "info": {"device": "GPU"}}}


def _runpod(http, **kw):
    return RunPodBackend(endpoint_id="ep", api_key="test-key", price_eur_per_s=0.001, http=http,
                         poll_s=0, sleep=lambda s: None, **kw)


@pytest.fixture
def scene(shared_runs):
    return shared_runs[2].specs["sc02-glade"]


def test_runpod_chunks_frames_and_reports_cost(tmp_path, scene):
    http = FakeRunPod()
    be = _runpod(http, chunk_frames=4)
    res = be.render_frames(scene, projection="perspective", eyes=(-1, 1), width=32, height=18,
                           frames=list(range(10)), out_dir=tmp_path, quality=PROFILES["draft"].blender_settings())
    assert sum(1 for m, u in http.calls if u.endswith("/run")) == 3
    assert len(list((tmp_path / "left").glob("*.png"))) == 10 and len(res["digests"]["right"]) == 10
    assert res["cost_eur"] == pytest.approx(3 * 5.0 * 0.001)  # (exec 4 s + delay 1 s) x 3 chunks


def test_runpod_failure_and_timeout(tmp_path, scene):
    with pytest.raises(RunPodError, match="cuda oom"):
        _runpod(FakeRunPod(fail=True)).render_frames(scene, projection="perspective", eyes=(0,), width=8,
                                                       height=8, frames=[0], out_dir=tmp_path, quality={})
    http = FakeRunPod(never_finish=True)
    with pytest.raises(RunPodError, match="timed out"):
        _runpod(http, timeout_s=-1).render_frames(scene, projection="perspective", eyes=(0,), width=8,
                                                   height=8, frames=[0], out_dir=tmp_path, quality={})
    assert any("/cancel/" in u for _, u in http.calls)


def test_runpod_estimate_scales_and_unconfigured_is_unavailable(monkeypatch):
    monkeypatch.delenv("RUNPOD_API_KEY", raising=False)
    monkeypatch.delenv("IAS_RUNPOD_ENDPOINT", raising=False)
    assert not RunPodBackend().available()
    be = _runpod(FakeRunPod())
    d = PROFILES["draft"].blender_settings()
    c = PROFILES["cinematic"].blender_settings()
    small = be.estimate_eur(width=960, height=540, frames=100, eyes=1, quality=d)
    big = be.estimate_eur(width=1920, height=1080, frames=100, eyes=2, quality=c)
    assert 0 < small < big


def _gpu_pipeline(tmp_path, http, **cfg):
    backends = {"preview_raycast": PreviewBackend(), "runpod": _runpod(http, chunk_frames=50),
                "blender": BlenderBackend()}
    return Pipeline(make_config(tmp_path, deliveries=["flat_2d", "vr180"], quality="draft", gpu="runpod", **cfg),
                    render_backends=backends)


def test_paid_gpu_denied_without_authorisation_and_nothing_is_called(tmp_path):
    http = FakeRunPod()
    with pytest.raises(PaidProviderNotAuthorized):
        _gpu_pipeline(tmp_path, http).run(load_brief(FOREST))
    assert http.calls == []


def test_gpu_pipeline_end_to_end_with_budget(tmp_path):
    http = FakeRunPod()
    pipe = _gpu_pipeline(tmp_path, http, allow_paid=True, monthly_cap_eur=100.0)
    res = pipe.run(load_brief(FOREST))
    assert res.report.passed, [i for i in res.report.issues if i.severity == "error"]
    renders = [r for r in pipe.costs.records(res.run_id) if r["capability"] == "render"]
    assert all(r["provider"] == "render.runpod" and r["status"] == "committed" for r in renders)
    assert res.manifest["costs"]["run_total_eur"] == pytest.approx(4 * 5.0 * 0.001)  # 2 scenes x 2 formats
    # second identical run resumes: no new GPU calls, no new spend
    n, spent = len(http.calls), res.manifest["costs"]["production_total_eur"]
    again = _gpu_pipeline(tmp_path, http, allow_paid=True).run(load_brief(FOREST))
    assert len(http.calls) == n
    assert again.manifest["costs"]["production_total_eur"] == pytest.approx(spent)


def test_gpu_spend_respects_production_budget(tmp_path):
    d = yaml.safe_load(FOREST.read_text())
    d["budget_eur"] = 0.0001
    with pytest.raises(Exception, match="production budget"):
        _gpu_pipeline(tmp_path, FakeRunPod(), allow_paid=True).run(production_from_dict(d))


def test_cinematic_requires_approval(tmp_path):
    with pytest.raises(PipelineBlocked, match="approved"):
        Pipeline(make_config(tmp_path, quality="cinematic")).run(load_brief(FOREST))


def test_blender_job_and_runtime_are_well_formed(tmp_path, scene):
    compile(RUNTIME.read_text(), str(RUNTIME), "exec")
    job = BlenderBackend.job(scene, projection="equirect360", eyes=(-1, 1), width=64, height=32, frames=[0, 1],
                             out_dir=tmp_path, quality=PROFILES["cinematic"].blender_settings())
    json.dumps(job)
    assert job["uss"]["id"] == scene.id and job["quality"]["samples"] == 512
    cmd = BlenderBackend(blender="/opt/blender/blender").command(tmp_path / "job.json")
    assert cmd[:4] == ["/opt/blender/blender", "-b", "--factory-startup", "--python"]


def test_handler_packages_frames(monkeypatch, scene):
    seen = {}

    def fake_render(self, spec, *, projection, eyes, width, height, frames, out_dir, supersample=1, quality=None,
                    textures=None):
        seen.update({k: Path(v).read_bytes() for k, v in (textures or {}).items()})
        for e in eyes:
            d = Path(out_dir) / {0: "mono", -1: "left", 1: "right"}[e]
            d.mkdir(parents=True, exist_ok=True)
            for f in frames:
                (d / f"{f:05d}.png").write_bytes(base64.b64decode(_png(width, height)))
        return {"render_seconds": 1.0}
    monkeypatch.setattr(BlenderBackend, "render_frames", fake_render)
    job = BlenderBackend.job(scene, projection="perspective", eyes=(0,), width=8, height=8, frames=[3, 4],
                             out_dir="/tmp/x", quality={})
    job["textures_b64"] = {"tex-a": {"name": "a.png", "b64": _png(4, 2)}}
    out = runpod_handler.handler({"input": job})
    assert sorted(out["frames"]["mono"]) == ["00003.png", "00004.png"]
    assert seen["tex-a"] == base64.b64decode(_png(4, 2))  # images arrive on the worker as files


HAS_BLENDER = bool(shutil.which("blender")) or importlib.util.find_spec("bpy") is not None


@pytest.mark.skipif(not HAS_BLENDER, reason="Blender/bpy not installed (runs in the CI blender job)")
@pytest.mark.parametrize("projection,eyes", [("perspective", (0,)), ("equirect360", (-1, 1)),
                                             ("fisheye180", (0,))])
def test_real_blender_render(tmp_path, shared_runs, projection, eyes):
    _, saturn, forest = shared_runs
    q = {**PROFILES["draft"].blender_settings(), "samples": 16}
    root = Path(os.environ.get("IAS_ARTIFACTS") or tmp_path)  # CI uploads these frames for review
    w, h = (256, 256) if projection == "fisheye180" else (320, 160 if projection.startswith("equirect") else 180)
    for spec in (saturn.specs["sc01-approach"], forest.specs["sc01-arrival"]):
        out = root / spec.id / projection
        res = BlenderBackend().render_frames(spec, projection=projection, eyes=eyes, width=w, height=h,
                                             frames=[0, 24], out_dir=out, quality=q)
        for tag, digs in res["digests"].items():
            assert len(digs) == 2
            img = np.asarray(Image.open(sorted((out / tag).glob("*.png"))[0]))
            assert img.shape[:2] == (h, w)
            # space shots are mostly black by design: require a clearly lit subject somewhere
            assert np.percentile(img, 99.5) > 40, f"{spec.id} {tag} looks empty"


def test_runpod_health_uses_bearer_auth():
    http = FakeRunPod()
    assert _runpod(http).health()["jobs"]["inQueue"] == 0
    assert http.calls[-1][1].endswith("/health")
