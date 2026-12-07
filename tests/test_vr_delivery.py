"""P1: VR files carry Spherical Video V2 metadata; preview renders are anti-aliased."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np
import pytest

from immersive_studio.delivery.spatial_meta import inject
from immersive_studio.render.base import PreviewBackend


def _side_data(path: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_streams", "-of", "json",
                          str(path)], capture_output=True, text=True, check=True)
    return {d["side_data_type"]: d for d in json.loads(out.stdout)["streams"][0].get("side_data_list", [])}


def _decodes(path: Path) -> bool:
    return subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "null", "-"],
                          capture_output=True).returncode == 0


@pytest.fixture(params=["faststart", "moov_at_end"])
def tiny_mp4(request, tmp_path):
    out = tmp_path / "t.mp4"
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x32:rate=4:duration=1",
           "-f", "lavfi", "-i", "sine=duration=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
           "-shortest"]
    if request.param == "faststart":
        cmd += ["-movflags", "+faststart"]
    subprocess.run(cmd + [str(out)], check=True)
    return out


def test_inject_vr360_top_bottom(tiny_mp4):
    inject(tiny_mp4, "top_bottom", 360)
    sd = _side_data(tiny_mp4)
    assert sd["Spherical Mapping"]["projection"] == "equirectangular"
    assert sd["Stereo 3D"]["type"] == "top and bottom"
    assert _decodes(tiny_mp4)


def test_inject_vr180_side_by_side_is_idempotent(tiny_mp4):
    inject(tiny_mp4, "left_right", 180)
    size = tiny_mp4.stat().st_size
    inject(tiny_mp4, "left_right", 180)
    assert tiny_mp4.stat().st_size == size
    sd = _side_data(tiny_mp4)
    assert sd["Spherical Mapping"]["projection"] == "tiled equirectangular"
    assert sd["Spherical Mapping"]["bound_left"] > 0 and sd["Spherical Mapping"]["bound_right"] > 0
    assert sd["Stereo 3D"]["type"] == "side by side"
    assert _decodes(tiny_mp4)


def test_pipeline_vr_exports_are_tagged(shared_runs):
    _, saturn, forest = shared_runs
    for r in (saturn, forest):
        v360 = _side_data(Path(r.exports["vr360"]))
        assert v360["Stereo 3D"]["type"] == "top and bottom"
        v180 = _side_data(Path(r.exports["vr180"]))
        assert v180["Spherical Mapping"]["projection"] == "tiled equirectangular"
        flat = _side_data(Path(r.exports["flat_2d"]))
        assert "Spherical Mapping" not in flat
        side = json.loads(Path(r.exports["vr360"]).with_suffix(".delivery.json").read_text())
        assert side["spherical_v2_injected"] is True


def test_supersampling_antialiases_edges(shared_runs):
    _, saturn, _ = shared_runs
    spec = saturn.specs["sc01-approach"]
    be = PreviewBackend()
    a1 = be.render_frame(spec, 5, "perspective", 0, 96, 54, supersample=1)
    a3 = be.render_frame(spec, 5, "perspective", 0, 96, 54, supersample=3)
    assert a1.shape == a3.shape
    # anti-aliased edges produce intermediate tones: more distinct grey levels
    assert len(np.unique(a3.mean(axis=2).round())) > len(np.unique(a1.mean(axis=2).round()))
    assert np.array_equal(a3, be.render_frame(spec, 5, "perspective", 0, 96, 54, supersample=3))
