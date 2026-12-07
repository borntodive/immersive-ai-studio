from __future__ import annotations

import pytest

from immersive_studio.core.brief import load_brief
from immersive_studio.core.pipeline import Pipeline, PipelineBlocked
from immersive_studio.workers.worker import Worker

from conftest import FOREST, make_config


def test_rerun_resumes_from_checkpoints_and_is_reproducible(tmp_path):
    cfg = make_config(tmp_path, deliveries=["flat_2d"])
    first = Pipeline(cfg).run(load_brief(FOREST))
    second = Pipeline(make_config(tmp_path, deliveries=["flat_2d"])).run(load_brief(FOREST))
    assert first.run_id == second.run_id
    assert all(state == "cached" for _, state in second.events), second.events
    assert first.manifest["frame_digests"] == second.manifest["frame_digests"]
    assert first.manifest["uss"] == second.manifest["uss"]


def test_external_workers_consume_queue(tmp_path):
    cfg = make_config(tmp_path, deliveries=["flat_2d"], worker_mode="external")
    pipe = Pipeline(cfg)
    with pytest.raises(PipelineBlocked, match="render job"):
        pipe.run(load_brief(FOREST))  # nothing consumed the queue yet
    assert Worker(pipe.store, name="w1").drain() == 2  # one job per scene
    res = Pipeline(make_config(tmp_path, deliveries=["flat_2d"], worker_mode="external")).run(load_brief(FOREST))
    assert res.report.passed
