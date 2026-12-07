from __future__ import annotations

import pytest

from immersive_studio.core.brief import load_brief
from immersive_studio.core.costs import BudgetExceeded, CostGuard, CostPolicy, PaidProviderNotAuthorized
from immersive_studio.core.pipeline import Pipeline
from immersive_studio.core.store import Store
from immersive_studio.providers.base import Capability, ProviderRequest
from immersive_studio.providers.hub import CallContext, ProviderHub
from immersive_studio.providers.local import CloudVideoStub

from conftest import FOREST, make_config


def _guard(tmp_path, **kw):
    return CostGuard(Store(tmp_path / "c.db"), CostPolicy(**kw))


def test_paid_provider_denied_by_default(tmp_path):
    g = _guard(tmp_path)
    hub = ProviderHub(g)
    hub.register(CloudVideoStub())
    req = ProviderRequest(Capability.TEXT_TO_VIDEO, params={"duration_s": 4})
    with pytest.raises(PaidProviderNotAuthorized):
        hub.call(CallContext("r", "p", 10.0), req, provider_id="cloud.text_to_video_stub")
    assert g.records("r")[0]["status"] == "denied"
    assert g.spent_month() == 0.0


def test_monthly_cap_enforced_even_when_paid_allowed(tmp_path):
    g = _guard(tmp_path, monthly_cap_eur=100.0, allow_paid=True)
    rid = g.authorize(run_id="r", production_id="p", production_budget=1000, provider="x", capability="llm",
                      estimate_eur=90, paid=True)
    g.commit(rid, 90)
    with pytest.raises(BudgetExceeded, match="monthly cap"):
        g.authorize(run_id="r", production_id="p", production_budget=1000, provider="x", capability="llm",
                    estimate_eur=11, paid=True)
    g.authorize(run_id="r", production_id="p", production_budget=1000, provider="x", capability="llm",
                estimate_eur=10, paid=True)


def test_production_budget_enforced(tmp_path):
    g = _guard(tmp_path, allow_paid=True)
    with pytest.raises(BudgetExceeded, match="production budget"):
        g.authorize(run_id="r", production_id="p", production_budget=2.0, provider="x", capability="tts",
                    estimate_eur=2.5, paid=True)


def test_released_reservations_do_not_count(tmp_path):
    g = _guard(tmp_path, allow_paid=True)
    rid = g.authorize(run_id="r", production_id="p", production_budget=50, provider="x", capability="tts",
                      estimate_eur=40, paid=True)
    assert g.spent_month() == 40
    g.release(rid)
    assert g.spent_month() == 0


def test_cloud_gpu_render_requires_authorisation(tmp_path):
    pipe = Pipeline(make_config(tmp_path, deliveries=["flat_2d"], compute="cloud_gpu", compute_rate_eur_h=1.2))
    with pytest.raises(PaidProviderNotAuthorized):
        pipe.run(load_brief(FOREST))
