from __future__ import annotations

import pytest

from immersive_studio.core.brief import load_brief, production_from_dict
from immersive_studio.core.pipeline import Pipeline, PipelineBlocked
from immersive_studio.core.plugins import PluginRegistry, TemplateContext

from conftest import SATURN, make_config
import yaml


def _saturn_dict():
    return yaml.safe_load(SATURN.read_text())


def test_astronomy_reference_fidelity_detects_wrong_radius(shared_runs):
    _, saturn, _ = shared_runs
    from ias_plugins.astronomy import reference_fidelity
    spec = saturn.specs["sc01-approach"].model_copy(deep=True)
    prod = load_brief(SATURN)
    assert reference_fidelity(spec, prod) == []
    globe = next(n for n in spec.nodes if n.id.endswith("/globe"))
    globe.geometry.radius *= 1.2
    codes = {i.code for i in reference_fidelity(spec, prod)}
    assert "astronomy.radius" in codes


def test_undisclosed_scale_blocks_pipeline(tmp_path):
    d = _saturn_dict()
    d["environments"][0]["params"]["scale"] = 3.0
    with pytest.raises(PipelineBlocked) as exc:
        Pipeline(make_config(tmp_path, deliveries=["flat_2d"])).run(production_from_dict(d))
    assert any(i.code == "astronomy.undisclosed_scale" for i in exc.value.report.issues)


def test_unsourced_figure_blocks_documentary(tmp_path):
    d = _saturn_dict()
    d["scenes"][0]["narration"].append({"text": "Saturno ha 274 lune."})  # figure without a claim
    with pytest.raises(PipelineBlocked) as exc:
        Pipeline(make_config(tmp_path, deliveries=["flat_2d"])).run(production_from_dict(d))
    assert any(i.code == "sources.unsourced_figure" for i in exc.value.report.issues)


def test_unknown_claim_is_rejected(tmp_path):
    d = _saturn_dict()
    d["scenes"][0]["narration"][0]["claims"] = ["saturn.made_up"]
    with pytest.raises(PipelineBlocked):
        Pipeline(make_config(tmp_path, deliveries=["flat_2d"])).run(production_from_dict(d))


def test_camera_inside_planet_is_an_error(tmp_path):
    d = _saturn_dict()
    d["scenes"][0]["shots"][0]["camera"]["distance_factor"] = 0.2  # inside the globe
    with pytest.raises(PipelineBlocked) as exc:
        Pipeline(make_config(tmp_path, deliveries=["flat_2d"])).run(production_from_dict(d))
    assert any(i.code == "scene.camera_inside_geometry" for i in exc.value.report.issues)


def test_plugin_contributions_are_discoverable():
    reg = PluginRegistry().discover()
    assert {"generic", "astronomy"} <= set(reg.ids)
    assert reg.get("astronomy").sources() and reg.get("astronomy").claims()
    assert all(c.source_ids for c in reg.get("astronomy").claims())
    assert "forest_clearing" in reg.get("generic").templates()


def test_generic_templates_are_deterministic():
    reg = PluginRegistry(["generic"]).discover()
    prod = load_brief(SATURN.parent / "enchanted_forest.yaml")
    ctx = TemplateContext(prod, "s", "env", "env-cont", seed=7, duration_s=5)
    a = reg.template("generic.forest_clearing")({}, ctx)
    b = reg.template("generic.forest_clearing")({}, ctx)
    assert [n.model_dump() for n in a.nodes] == [n.model_dump() for n in b.nodes]
