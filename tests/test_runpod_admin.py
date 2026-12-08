"""RunPod account automation (fake REST API), external monthly spend and dry-run estimates."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from immersive_studio.cloud.runpod_admin import RunPodAdmin, RunPodAdminError
from immersive_studio.core.brief import load_brief
from immersive_studio.core.costs import BudgetExceeded, CostGuard, CostPolicy
from immersive_studio.core.store import Store

from conftest import FOREST
from test_gpu_backends import FakeRunPod, _gpu_pipeline


class FakeAdmin:
    def __init__(self):
        self.calls, self.db = [], {"registries": [], "templates": [], "serverless": []}

    def __call__(self, method, url, headers, body):
        assert headers["Authorization"] == "Bearer k"
        path = url.split("/v2", 1)[1].split("?")[0]
        data = json.loads(body) if body else None
        self.calls.append((method, path, data, url))
        if path == "/catalog/gpus":
            return [{"id": "NVIDIA GeForce RTX 4090", "pool": "ADA_24", "price": {"serverless": 1.10}},
                    {"id": "NVIDIA L4", "pool": "ADA_24", "price": {"serverless": 0.72}},
                    {"id": "NVIDIA A100", "pool": "AMPERE_80", "price": {"serverless": 2.7}}]
        if path == "/billing/serverless":
            return {"metadata": {"totals": {"totalAmount": 3.25}}, "records": []}
        kind = path.strip("/").split("/")[0]
        if method == "GET":  # real API shape: {"endpoints": [...], "pagination": {...}} for /serverless
            return {("endpoints" if kind == "serverless" else kind): self.db[kind],
                    "pagination": {"nextCursor": None, "hasNextPage": False}}
        if method == "POST":
            obj = {"id": f"{kind[:3]}{len(self.db[kind])}", **data}
            if kind == "serverless":  # RunPod appends a suffix to FlashBoot endpoint names
                obj["name"] = data["name"] + " -fb"
            self.db[kind].append(obj)
            return obj
        if method == "PATCH":
            return {"id": path.rsplit("/", 1)[-1]}
        raise AssertionError(url)


def test_deploy_is_idempotent_and_capped():
    http = FakeAdmin()
    admin = RunPodAdmin("k", http=http)
    first = admin.deploy(image="ghcr.io/o/ias-gpu-worker:abc", registry_user="o", registry_password="tok")
    assert first["endpoint_id"] == "ser0" and first["pool"] == "ADA_24"
    assert first["price_usd_per_s"] == pytest.approx(1.10 / 3600, rel=1e-3)  # pessimistic: max in pool
    ep = http.db["serverless"][0]
    assert ep["workers"] == {"min": 0, "max": 1, "idleTimeout": 5} and ep["gpu"]["pools"] == ["ADA_24"]
    assert http.db["templates"][0]["registry"] == "reg0" and http.db["templates"][0]["serverless"] is True
    again = admin.deploy(image="ghcr.io/o/ias-gpu-worker:def", registry_user="o", registry_password="tok")
    assert again["endpoint_id"] == "ser0"
    assert len(http.db["serverless"]) == len(http.db["templates"]) == len(http.db["registries"]) == 1
    assert any(m == "PATCH" and p.startswith("/templates/") and d["image"].endswith(":def")
               for m, p, d, _ in http.calls)
    assert admin.endpoint_id() == "ser0"
    n = len(http.calls)
    with pytest.raises(RunPodAdminError, match="capped"):
        admin.deploy(image="x", registry_user=None, registry_password=None, max_workers=5)
    assert all(m == "GET" for m, *_ in http.calls[n:])  # nothing created or patched


def test_public_image_needs_no_registry_and_missing_key_fails(monkeypatch):
    http = FakeAdmin()
    RunPodAdmin("k", http=http).deploy(image="ghcr.io/o/x:1", registry_user=None, registry_password=None)
    assert http.db["registries"] == [] and http.db["templates"][0]["registry"] is None
    monkeypatch.delenv("RUNPOD_API_KEY", raising=False)
    with pytest.raises(RunPodAdminError):
        RunPodAdmin()


def test_month_spend_from_billing_api():
    http = FakeAdmin()
    now = datetime(2026, 12, 7, 15, tzinfo=timezone.utc)
    assert RunPodAdmin("k", http=http).month_spend_usd(now) == pytest.approx(3.25)
    url = http.calls[-1][3]
    assert "startTime=2026-12-01T00%3A00%3A00Z" in url and "bucketSize=month" in url
    assert "endTime=2026-12-07T15%3A00%3A00Z" in url  # API requires startTime and endTime together


def test_external_spend_counts_against_monthly_cap(tmp_path):
    guard = CostGuard(Store(tmp_path / "s.db"), CostPolicy(10.0, True, external_spent_month_eur=9.5))
    assert guard.spent_month() == pytest.approx(9.5)
    with pytest.raises(BudgetExceeded, match="monthly cap"):
        guard.authorize(run_id="r", production_id="p", production_budget=5, provider="x",
                        capability="render", estimate_eur=1.0, paid=True)


def test_external_spend_blocks_gpu_run_before_any_http_call(tmp_path):
    http = FakeRunPod()
    pipe = _gpu_pipeline(tmp_path, http, allow_paid=True, monthly_cap_eur=10.0, external_spent_month_eur=9.999)
    with pytest.raises(BudgetExceeded):
        pipe.run(load_brief(FOREST))
    assert http.calls == []


def test_estimate_is_a_free_dry_run(tmp_path):
    http = FakeRunPod()
    pipe = _gpu_pipeline(tmp_path, http)  # allow_paid off: estimating must still work
    est = pipe.estimate(load_brief(FOREST))
    assert http.calls == []
    assert est["backend"] == "runpod" and est["paid"] is True
    assert set(est["deliveries"]) == {"flat_2d", "vr180"}
    assert est["deliveries"]["vr180"]["eyes"] == 2
    assert est["total_eur"] == pytest.approx(sum(d["eur"] for d in est["deliveries"].values()))
    assert est["within_caps"] is True
    # estimating does not change the fingerprint of the real run (resume still works)
    assert pipe._fingerprint(load_brief(FOREST))[1] == _gpu_pipeline(
        tmp_path, http, external_spent_month_eur=4.0)._fingerprint(load_brief(FOREST))[1]


def test_inventory_lists_names_and_ids_only():
    http = FakeAdmin()
    admin = RunPodAdmin("k", http=http)
    admin.deploy(image="i:1", registry_user="o", registry_password="secret")
    inv = admin.inventory()
    assert inv["endpoints"] == [{"id": "ser0", "name": "ias-gpu-worker -fb"}]
    assert "secret" not in json.dumps(inv)


def test_template_image_reports_the_deployed_worker():
    http = FakeAdmin()
    admin = RunPodAdmin("k", http=http)
    with pytest.raises(RunPodAdminError):
        admin.template_image()
    admin.deploy(image="ghcr.io/o/ias-gpu-worker:abc123", registry_user="o", registry_password=None)
    assert admin.template_image() == "ghcr.io/o/ias-gpu-worker:abc123"
