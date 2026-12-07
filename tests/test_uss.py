from __future__ import annotations

import json

import jsonschema
import pytest
from pydantic import ValidationError

from immersive_studio.core.uss import (USS_VERSION, AnimationChannel, Annulus, AssetRef, CameraSpec, Keyframe, Node,
                                       SceneSpec, Sphere, evaluate, json_schema, sample_channel)
from immersive_studio.delivery.interop import to_gltf, to_usda

from conftest import ROOT


def _scene(**kw):
    base = dict(id="s", duration_s=2, cameras=[CameraSpec(id="c", position=(0, 0, 5), target=(0, 0, 0))],
                nodes=[Node(id="ball", geometry=Sphere(radius=1))])
    base.update(kw)
    return SceneSpec(**base)


def test_published_schema_is_current():
    published = json.loads((ROOT / "schemas" / f"uss-{USS_VERSION}.schema.json").read_text())
    assert published == json.loads(json.dumps(json_schema()))


def test_roundtrip_and_schema_validation():
    s = _scene()
    s2 = SceneSpec.from_json(s.to_json())
    assert s2 == s
    jsonschema.validate(json.loads(s.to_json()), json_schema())


@pytest.mark.parametrize("bad", [
    lambda: Annulus(inner_radius=5, outer_radius=4),
    lambda: AssetRef(uri="../../etc/passwd", format="gltf"),
    lambda: AssetRef(uri="/abs/path.glb", format="glb"),
    lambda: _scene(nodes=[Node(id="a", parent="ghost", geometry=Sphere(radius=1))]),
    lambda: _scene(uss_version="9.0.0"),
    lambda: _scene(animations=[AnimationChannel(target="nobody", path="translation",
                                                keyframes=[Keyframe(t=0, value=[0, 0, 0])])]),
])
def test_invalid_documents_rejected(bad):
    with pytest.raises(ValidationError):
        bad()


def test_animation_evaluation():
    ch = AnimationChannel(target="ball", path="translation",
                          keyframes=[Keyframe(t=0, value=[0, 0, 0]), Keyframe(t=2, value=[2, 0, 0])])
    assert sample_channel(ch, 1.0) == [1.0, 0.0, 0.0]
    s = _scene(animations=[ch])
    assert evaluate(s, 1.0).node("ball").transform.translation == (1.0, 0.0, 0.0)
    assert s.node("ball").transform.translation == (0.0, 0.0, 0.0)  # evaluation is non-destructive


def test_interop_exports(tmp_path, shared_runs):
    _, saturn, forest = shared_runs
    for r in (saturn, forest):
        for spec in r.specs.values():
            g = json.loads(to_gltf(spec, tmp_path / f"{spec.id}.gltf").read_text())
            assert g["asset"]["version"] == "2.0" and g["meshes"]
            for acc in g["accessors"]:
                assert acc["bufferView"] < len(g["bufferViews"])
            usda = to_usda(spec, tmp_path / f"{spec.id}.usda").read_text()
            assert usda.startswith("#usda 1.0") and 'upAxis = "Y"' in usda
            assert usda.count("{") == usda.count("}")
