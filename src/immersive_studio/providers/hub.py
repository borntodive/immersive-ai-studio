from __future__ import annotations

from dataclasses import dataclass

from ..core.costs import CostGuard
from .base import Capability, Provider, ProviderError, ProviderRequest, ProviderResult


@dataclass
class CallContext:
    run_id: str
    production_id: str
    production_budget: float


class ProviderHub:
    """Registry + policy gate for all generation providers."""

    def __init__(self, costs: CostGuard, preferences: dict[str, list[str]] | None = None):
        self.costs = costs
        self._providers: dict[str, Provider] = {}
        self.preferences = preferences or {}  # capability -> ordered provider ids
        self.log: list[dict] = []

    def register(self, p: Provider) -> None:
        if not isinstance(p, Provider):
            raise ProviderError(f"{p!r} does not implement Provider")
        self._providers[p.id] = p

    def providers(self, cap: Capability) -> list[Provider]:
        cands = [p for p in self._providers.values() if p.capability == cap]
        order = self.preferences.get(cap.value, [])
        cands.sort(key=lambda p: (order.index(p.id) if p.id in order else len(order), p.paid, p.id))
        return cands

    def select(self, cap: Capability) -> Provider:
        for p in self.providers(cap):
            if p.available() and (not p.paid or self.costs.policy.allow_paid):
                return p
        raise ProviderError(f"no available provider for capability {cap.value}")

    def call(self, ctx: CallContext, req: ProviderRequest, provider_id: str | None = None) -> ProviderResult:
        p = self._providers[provider_id] if provider_id else self.select(req.capability)
        est = p.estimate_eur(req)
        rid = self.costs.authorize(
            run_id=ctx.run_id, production_id=ctx.production_id, production_budget=ctx.production_budget,
            provider=p.id, capability=req.capability.value, estimate_eur=est, paid=p.paid,
        )
        try:
            res = p.run(req)
        except Exception:
            self.costs.release(rid)
            raise
        self.costs.commit(rid, res.actual_cost_eur)
        self.log.append({"provider": p.id, "capability": req.capability.value, "seed": req.seed,
                         "identity": req.identity, "placeholder": res.placeholder,
                         "outputs": [str(o) for o in res.outputs]})
        return res
