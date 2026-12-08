"""Camera moves measured from the key light, push-ins, and the unlit-subject QA warning."""
from __future__ import annotations

import math

import numpy as np

from immersive_studio.core.brief import load_brief
from immersive_studio.core.cinematography import key_light_azimuth_deg
from immersive_studio.core.pipeline import Pipeline

from conftest import SATURN, make_config


def _phase_deg(spec, t):
    from immersive_studio.core.uss import evaluate
    s = evaluate(spec, t)
    cam = next(c for c in s.cameras if c.id == s.active_camera)
    v = np.asarray(cam.position) - np.asarray(cam.target)
    src = -np.asarray(spec.lights[0].direction, float)
    return math.degrees(math.acos(float(v @ src) / (np.linalg.norm(v) * np.linalg.norm(src))))


def test_saturn_shots_stay_on_the_sunlit_side(tmp_path):
    res = Pipeline(make_config(tmp_path, deliveries=["flat_2d"])).run(load_brief(SATURN))
    assert not [i for i in res.report.issues if i.code == "camera.subject_unlit"]
    for spec in res.specs.values():
        phases = [_phase_deg(spec, spec.duration_s * k / 10) for k in range(10)]
        assert max(phases) < 75, phases  # subject mostly lit in every frame
        # the key light azimuth is honoured: the sun is at -70 deg in the brief
        assert abs(key_light_azimuth_deg(spec) - (-70.0)) < 1e-6


def test_dark_side_framing_is_flagged(tmp_path):
    text = SATURN.read_text().replace("azimuth_ref: key_light", "azimuth_ref: key_light_off")
    text = text.replace("azimuth_deg: [-30, 0]", "azimuth_deg: [100, 130]")
    text = text.replace("azimuth_deg: [15, 35]", "azimuth_deg: [110, 140]")
    brief = tmp_path / "dark.yaml"
    brief.write_text(text)
    res = Pipeline(make_config(tmp_path / "wd", deliveries=["flat_2d"])).run(load_brief(brief))
    assert [i for i in res.report.issues if i.code == "camera.subject_unlit"]


def test_push_in_shortens_distance(tmp_path):
    res = Pipeline(make_config(tmp_path, deliveries=["flat_2d"])).run(load_brief(SATURN))
    spec = next(iter(res.specs.values()))
    pos = next(ch for ch in spec.animations if ch.path == "camera.position")
    tgt = next(ch for ch in spec.animations if ch.path == "camera.target")
    d = [float(np.linalg.norm(np.subtract(p.value, q.value))) for p, q in zip(pos.keyframes, tgt.keyframes)]
    assert d[0] > d[7]  # first shot pushes in from 3.8 to 3.2 subject radii


def test_saturn_rings_stay_in_frame(tmp_path):
    res = Pipeline(make_config(tmp_path, deliveries=["flat_2d"])).run(load_brief(SATURN))
    assert not [i for i in res.report.issues if i.code == "camera.subject_cropped"]


def test_too_close_framing_is_flagged(tmp_path):
    text = SATURN.read_text().replace("distance_factor: [2.5, 2.2]", "distance_factor: [1.6, 1.4]")
    brief = tmp_path / "close.yaml"
    brief.write_text(text)
    res = Pipeline(make_config(tmp_path / "wd", deliveries=["flat_2d"])).run(load_brief(brief))
    assert [i for i in res.report.issues if i.code == "camera.subject_cropped" and i.subject == "sc02-rings"]
