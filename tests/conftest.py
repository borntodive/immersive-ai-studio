from __future__ import annotations

import os
from pathlib import Path

import pytest

from immersive_studio.core.brief import load_brief
from immersive_studio.core.pipeline import Pipeline, StudioConfig

# No test may read real RunPod credentials or reach a real endpoint: paid providers stay unconfigured
# unless a test injects a fake transport explicitly (done at import, before any session fixture runs).
for _var in ("RUNPOD_API_KEY", "IAS_RUNPOD_ENDPOINT", "IAS_RUNPOD_AUDIO_ENDPOINT"):
    os.environ.pop(_var, None)

ROOT = Path(__file__).resolve().parents[1]
SATURN = ROOT / "productions" / "saturn.yaml"
FOREST = ROOT / "productions" / "enchanted_forest.yaml"

# tiny previews keep the suite fast; the code path is identical to full previews
FAST = dict(preview_scale=0.1, render_fps=2, supersample=1, fetch_external_assets=False)


def make_config(workdir: Path, **kw) -> StudioConfig:
    return StudioConfig(workdir=workdir, **{**FAST, **kw})


@pytest.fixture(scope="session")
def shared_runs(tmp_path_factory):
    """Both proofs of concept through ONE pipeline instance (same store, costs, renderer)."""
    wd = tmp_path_factory.mktemp("studio")
    pipe = Pipeline(make_config(wd, deliveries=["flat_2d", "stereo_3d", "vr180", "vr360", "interactive"]))
    saturn = pipe.run(load_brief(SATURN))
    forest = pipe.run(load_brief(FOREST))
    return pipe, saturn, forest
