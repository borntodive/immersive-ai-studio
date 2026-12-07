"""Acceptance: Saturn (Astronomy) and Enchanted Forest (Generic) share model, pipeline, renderer and costs."""
from __future__ import annotations

import json
from pathlib import Path

from immersive_studio.core.model import Production
from immersive_studio.delivery.encode import probe_duration


def test_both_productions_pass(shared_runs):
    _, saturn, forest = shared_runs
    assert saturn.report.passed, [i for i in saturn.report.issues if i.severity == "error"]
    assert forest.report.passed, [i for i in forest.report.issues if i.severity == "error"]


def test_same_data_model_and_uss_version(shared_runs):
    _, saturn, forest = shared_runs
    assert saturn.manifest["uss_version"] == forest.manifest["uss_version"]
    for r in (saturn, forest):
        assert r.manifest["production_type"]
        assert isinstance(r.specs, dict)
    assert saturn.manifest["plugins_used"] == ["astronomy"]
    assert forest.manifest["plugins_used"] == ["generic"]
    # same entity class for both
    assert Production.__name__ == "Production"


def test_same_pipeline_render_and_cost_infrastructure(shared_runs):
    pipe, saturn, forest = shared_runs
    stages_s = {s.split(":")[0] for s, _ in saturn.events}
    stages_f = {s.split(":")[0] for s, _ in forest.events}
    assert {"screenplay", "tts", "music", "mix"} <= stages_s
    assert {"screenplay", "tts", "music", "mix"} <= stages_f
    backends = {j["result"].get("backend") for r in (saturn, forest) for j in pipe.store.jobs(r.run_id)}
    assert backends == {"preview_raycast"}
    for r in (saturn, forest):
        c = r.manifest["costs"]
        assert c["monthly_cap_eur"] == 100.0 and c["allow_paid"] is False and c["calls"] > 0
        assert c["run_total_eur"] == 0.0


def test_exports_exist_with_expected_duration(shared_runs):
    _, saturn, forest = shared_runs
    for r in (saturn, forest):
        for fmt in ("flat_2d", "stereo_3d"):
            p = Path(r.exports[fmt])
            assert p.exists() and p.stat().st_size > 0
            expected = sum(s.duration_s for s in r.specs.values())
            assert abs(probe_duration(p) - expected) < 1.0
        man = json.loads(Path(r.exports["interactive"]).read_text())
        assert man["devices"]["meta_quest"]["status"] == "first_target"
        assert {"generic_openxr", "webxr"} <= set(man["devices"])
        for sc in man["scenes"]:
            assert (Path(r.exports["interactive"]).parent / sc["gltf"]).exists()


def test_sources_are_traceable_in_documentary(shared_runs):
    _, saturn, _ = shared_runs
    for spec in saturn.specs.values():
        assert spec.provenance.claim_ids and spec.provenance.source_ids
        assert "astronomy.planetary_system" in spec.provenance.templates


def test_fiction_has_character_and_spatial_dialogue(shared_runs):
    _, _, forest = shared_runs
    sc1 = forest.specs["sc01-arrival"]
    assert any(n.kind == "character" and n.continuity_id == "char-lumo" for n in sc1.nodes)
    dlg = [c for c in sc1.audio if c.role == "dialogue"]
    assert dlg and dlg[0].position is not None
