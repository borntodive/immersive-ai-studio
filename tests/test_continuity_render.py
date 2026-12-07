from __future__ import annotations

import numpy as np
import pytest
import yaml

from immersive_studio.core import continuity
from immersive_studio.core.brief import load_brief, production_from_dict
from immersive_studio.core.pipeline import Pipeline, PipelineBlocked
from immersive_studio.render.base import PreviewBackend
from immersive_studio.render.projection import generate_rays

from conftest import FOREST, make_config


def test_character_identity_violation_detected(shared_runs):
    _, _, forest = shared_runs
    specs = {k: v.model_copy(deep=True) for k, v in forest.specs.items()}
    prod = load_brief(FOREST)
    assert continuity.check_identity(prod, specs) == []
    hat = next(n for n in specs["sc02-glade"].nodes if n.id == "lumo/hat_top")
    hat.material.base_color = "#ff0000"
    issues = continuity.check_identity(prod, specs)
    assert [i.code for i in issues] == ["continuity.character_identity"]


def test_voice_consistency_check():
    log = [{"capability": "tts", "identity": "v1", "provider": "a"},
           {"capability": "tts", "identity": "v1", "provider": "b"}]
    assert continuity.check_voices(log)[0].code == "continuity.voice"


def test_stereo_eyes_coherent_and_distinct(shared_runs):
    _, _, forest = shared_runs
    spec = forest.specs["sc01-arrival"]
    be = PreviewBackend()
    L = be.render_frame(spec, 10, "perspective", -1, 96, 54)
    R = be.render_frame(spec, 10, "perspective", 1, 96, 54)
    assert continuity.check_stereo_pair(L, R, "x") == []
    flat = spec.model_copy(deep=True)
    flat.cameras[0].ipd = 0.0
    assert np.array_equal(be.render_frame(flat, 10, "perspective", -1, 96, 54),
                          be.render_frame(flat, 10, "perspective", 1, 96, 54))


def test_rendering_is_deterministic(shared_runs):
    _, saturn, _ = shared_runs
    be = PreviewBackend()
    spec = saturn.specs["sc02-rings"]
    a = be.render_frame(spec, 3, "equirect360", -1, 64, 32)
    b = be.render_frame(spec, 3, "equirect360", -1, 64, 32)
    assert np.array_equal(a, b)


def test_projections():
    from immersive_studio.core.uss import CameraSpec
    cam = CameraSpec(id="c", position=(0, 0, 0), target=(0, 0, -1))
    for proj in ("perspective", "equirect360", "equirect180", "fisheye180"):
        r = generate_rays(cam, 32, 32, proj)
        assert np.allclose(np.linalg.norm(r.dirs, axis=-1), 1)
    fe = generate_rays(cam, 32, 32, "fisheye180")
    assert not fe.valid[0, 0] and fe.valid[16, 16]
    assert np.allclose(fe.dirs[16, 16], [0, 0, -1], atol=0.1)


def test_character_below_ground_blocked(tmp_path):
    d = yaml.safe_load(FOREST.read_text())
    d["scenes"][0]["animations"][0]["params"]["bob"] = -0.5
    with pytest.raises(PipelineBlocked) as exc:
        Pipeline(make_config(tmp_path, deliveries=["flat_2d"])).run(production_from_dict(d))
    assert any(i.code == "generic.character_below_ground" for i in exc.value.report.issues)
