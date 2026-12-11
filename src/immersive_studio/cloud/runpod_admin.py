"""RunPod account automation via the REST API v2 (https://api.runpod.io/v2).

Idempotent helpers to deploy the GPU render worker (registry credential ->
serverless template -> queue endpoint), read GPU prices from the catalog and
read the month's real serverless spend from the billing API. Creating these
resources is free; spending only happens when jobs run on the endpoint.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable

API = "https://api.runpod.io/v2"
Http = Callable[[str, str, dict, bytes | None], Any]


class RunPodAdminError(RuntimeError):
    pass


def _urllib(method: str, url: str, headers: dict, body: bytes | None) -> Any:
    from ..render.runpod import UA
    req = urllib.request.Request(url, data=body, method=method, headers={"user-agent": UA, **headers})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raise RunPodAdminError(f"{method} {url} -> {exc.code}: {exc.read()[:500]!r}") from None


def _items(resp: Any, key: str) -> list[dict]:
    """List payload of a REST v2 list call (e.g. {"endpoints": [...], "pagination": {...}})."""
    if isinstance(resp, list):
        return resp
    if not isinstance(resp, dict):
        return []
    for k in (key, "items", "data"):
        if isinstance(resp.get(k), list):
            return resp[k]
    lists = [v for v in resp.values() if isinstance(v, list) and all(isinstance(x, dict) for x in v)]
    return lists[0] if len(lists) == 1 else []


class RunPodAdmin:
    def __init__(self, api_key: str | None = None, http: Http | None = None):
        self.key = api_key or os.environ.get("RUNPOD_API_KEY", "")
        if not self.key:
            raise RunPodAdminError("RUNPOD_API_KEY is not set")
        self.http = http or _urllib

    def _call(self, method: str, path: str, body: dict | None = None, query: dict | None = None) -> Any:
        url = API + path + ("?" + urllib.parse.urlencode(query) if query else "")
        headers = {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"}
        return self.http(method, url, headers, json.dumps(body).encode() if body is not None else None)

    # catalog / prices ------------------------------------------------------------
    def gpus(self) -> list[dict]:
        return _items(self._call("GET", "/catalog/gpus"), "gpus")

    def pool_price_usd_per_s(self, pool: str) -> float:
        prices = [g["price"]["serverless"] for g in self.gpus()
                  if g.get("pool") == pool and g.get("price", {}).get("serverless")]
        if not prices:
            raise RunPodAdminError(f"no serverless price for pool {pool}")
        return max(prices) / 3600.0  # pessimistic: most expensive GPU in the pool

    # billing -------------------------------------------------------------------------
    def month_spend_usd(self, now: datetime | None = None) -> float:
        now = now or datetime.now(timezone.utc)
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        r = self._call("GET", "/billing/serverless",
                       query={"startTime": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                              "endTime": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "bucketSize": "month"})
        totals = (r.get("metadata") or {}).get("totals") or {}
        if "totalAmount" in totals:
            return float(totals["totalAmount"])
        return float(sum(rec.get("totalAmount", 0.0) for rec in r.get("records", [])))

    # idempotent deploy ---------------------------------------------------------------------
    def _find(self, path: str, key: str, name: str) -> dict | None:
        return next((x for x in _items(self._call("GET", path), key) if x.get("name") == name), None)

    def _find_endpoint(self, name: str, template_id: str | None = None) -> dict | None:
        # RunPod decorates endpoint names (e.g. "ias-gpu-worker -fb" with FlashBoot), so match
        # the first token, or the template the endpoint was created from
        for x in _items(self._call("GET", "/serverless"), "endpoints"):
            if (x.get("name") or "").split(" ")[0] == name or (template_id and x.get("templateId") == template_id):
                return x
        return None

    def endpoint_id(self, name: str = "ias-gpu-worker") -> str:
        found = self._find_endpoint(name)
        if not found:
            raise RunPodAdminError(f"no serverless endpoint named {name!r}; run `ias runpod deploy` first")
        return found["id"]

    def template_image(self, name: str = "ias-gpu-worker") -> str:
        """Image reference the endpoint's template currently runs (e.g. ghcr.io/o/ias-gpu-worker:<sha>)."""
        found = self._find("/templates", "templates", name)
        if not found:
            raise RunPodAdminError(f"no template named {name!r}; run `ias runpod deploy` first")
        return found.get("imageName") or found.get("image") or ""

    def endpoint_image(self, endpoint_id: str) -> str:
        """Image reference run by the template of the endpoint with id ``endpoint_id`` (read-only, free)."""
        ep = next((x for x in _items(self._call("GET", "/serverless"), "endpoints") if x.get("id") == endpoint_id),
                  None)
        if ep is None:
            raise RunPodAdminError(f"no serverless endpoint with id {endpoint_id!r} in this account")
        tid = ep.get("templateId") or (ep.get("template") or {}).get("id")
        tpl = next((x for x in _items(self._call("GET", "/templates"), "templates") if x.get("id") == tid), None)
        if tpl is None:
            raise RunPodAdminError(f"template {tid!r} of endpoint {endpoint_id!r} not found")
        return tpl.get("imageName") or tpl.get("image") or ""

    def inventory(self) -> dict:
        """Names and ids of the account's endpoints and templates (no secrets)."""
        return {"endpoints": [{"id": x.get("id"), "name": x.get("name")}
                              for x in _items(self._call("GET", "/serverless"), "endpoints")],
                "templates": [{"id": x.get("id"), "name": x.get("name")}
                              for x in _items(self._call("GET", "/templates"), "templates")]}

    def ensure_registry(self, name: str, username: str, password: str) -> str:
        found = self._find("/registries", "registries", name)
        if found:
            return found["id"]
        return self._call("POST", "/registries", {"name": name, "username": username, "password": password})["id"]

    def ensure_template(self, name: str, image: str, registry_id: str | None, disk_gb: int = 20,
                        env: dict | None = None) -> str:
        body = {"name": name, "image": image, "serverless": True, "disk": disk_gb, "env": env or {},
                "registry": registry_id, "startSsh": False, "startJupyter": False, "category": "NVIDIA"}
        found = self._find("/templates", "templates", name)
        if found:
            self._call("PATCH", f"/templates/{found['id']}", {k: v for k, v in body.items() if k != "name"})
            return found["id"]
        return self._call("POST", "/templates", body)["id"]

    def ensure_endpoint(self, name: str, template_id: str, pools: list[str], max_workers: int = 1,
                        idle_timeout_s: int = 5, timeout_ms: int = 3_600_000,
                        min_cuda: str | None = None) -> dict:
        if max_workers > 2:
            raise RunPodAdminError("max_workers capped at 2 by policy (budget)")
        gpu = {"pools": pools, "count": 1}
        if min_cuda:  # place workers only on hosts whose driver runs the image's CUDA wheels
            gpu["minCudaVersion"] = min_cuda
        body = {"name": name, "type": "QUEUE", "templateId": template_id,
                "gpu": gpu,
                "workers": {"min": 0, "max": max_workers, "idleTimeout": idle_timeout_s},
                "scaling": {"type": "QUEUE_DELAY", "queueDelay": 4},
                "flashboot": "FLASHBOOT", "timeout": timeout_ms}
        found = self._find_endpoint(name, template_id)
        if found:
            self._call("PATCH", f"/serverless/{found['id']}", {k: v for k, v in body.items() if k not in ("name", "type")})
            return {**found, "id": found["id"]}
        return self._call("POST", "/serverless", body)

    def deploy(self, *, image: str, registry_user: str | None, registry_password: str | None,
               pool: str = "ADA_24", name: str = "ias-gpu-worker", max_workers: int = 1,
               disk_gb: int = 20, idle_timeout_s: int = 5, timeout_ms: int = 3_600_000,
               min_cuda: str | None = None) -> dict:
        """Defaults are the render worker's; the audio worker (``ias-audio-worker``) passes its own
        disk, timeouts and minimum host CUDA version (see .github/workflows/audio-worker.yml)."""
        if max_workers > 2:
            raise RunPodAdminError("max_workers capped at 2 by policy (budget)")
        if min_cuda is not None and not re.fullmatch(r"\d+\.\d+", min_cuda):
            raise RunPodAdminError(f"min_cuda must look like 12.8, got {min_cuda!r}")
        if disk_gb < 5 or idle_timeout_s < 1 or not 5_000 <= timeout_ms <= 7 * 86_400_000:
            raise RunPodAdminError("need disk_gb >= 5, idle_timeout_s >= 1 and a timeout between 5 s and 7 days")
        reg = self.ensure_registry(f"{name}-ghcr", registry_user, registry_password) if registry_password else None
        tpl = self.ensure_template(name, image, reg, disk_gb=disk_gb)
        ep = self.ensure_endpoint(name, tpl, [pool], max_workers=max_workers, idle_timeout_s=idle_timeout_s,
                                  timeout_ms=timeout_ms, min_cuda=min_cuda)
        usd_s = self.pool_price_usd_per_s(pool)
        return {"endpoint_id": ep["id"], "template_id": tpl, "registry_id": reg, "pool": pool,
                "price_usd_per_s": round(usd_s, 8)}
