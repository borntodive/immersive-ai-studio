from __future__ import annotations

from dataclasses import dataclass

from ..core.costs import CostGuard, PaidProviderNotAuthorized
from .base import Capability, Provider, ProviderError, ProviderRequest, ProviderResult


@dataclass
class CallContext:
    run_id: str
    production_id: str
    production_budget: float


class ProviderHub:
    """Registry + policy gate for all generation providers.

    Spending rules: a paid provider runs only with ``allow_paid``; the preferred available provider
    is never silently swapped for a cheaper one (:meth:`select` raises instead). Remote paid
    providers report what they were billed per remote job id (``ProviderResult.billed`` or, on
    failure, ``exc.partial_result["billed"]``) and the reservation is settled with exactly that,
    idempotently (``Store.commit_billed``): a failed but billed remote job is still recorded.
    Local providers keep the simple reserve / commit / release cycle.
    """

    def __init__(self, costs: CostGuard, preferences: dict[str, list[str]] | None = None):
        self.costs = costs
        self._providers: dict[str, Provider] = {}
        self.preferences = preferences or {}  # capability -> ordered provider ids
        self.log: list[dict] = []

    def register(self, p: Provider) -> None:
        if not isinstance(p, Provider):
            raise ProviderError(f"{p!r} does not implement Provider")
        self._providers[p.id] = p

    def unregister(self, provider_id: str) -> None:
        """Remove a provider (no-op if absent): it can no longer be preferred, selected or called."""
        self._providers.pop(provider_id, None)

    def all(self) -> list[Provider]:
        return list(self._providers.values())

    def providers(self, cap: Capability) -> list[Provider]:
        cands = [p for p in self._providers.values() if p.capability == cap]
        order = self.preferences.get(cap.value, [])
        cands.sort(key=lambda p: (order.index(p.id) if p.id in order else len(order), p.paid, p.id))
        return cands

    def preferred(self, cap: Capability) -> Provider:
        """The provider the configuration chooses (first available), whether or not spending is approved."""
        for p in self.providers(cap):
            if p.available():
                return p
        raise ProviderError(f"no available provider for capability {cap.value}")

    def select(self, cap: Capability) -> Provider:
        """The preferred provider; a paid one without approved spending is an error, never a silent fallback."""
        p = self.preferred(cap)
        if p.paid and not self.costs.policy.allow_paid:
            raise PaidProviderNotAuthorized(
                f"the configured {cap.value} provider {p.id!r} is paid: approve the spend (allow_paid) or "
                f"remove its configuration to use a free local provider")
        return p

    # ------------------------------------------------------------------ spending
    def _authorize(self, ctx: CallContext, p: Provider, cap: Capability, est: float) -> str:
        if p.paid and not getattr(p, "local", True):
            # a reservation still open for this run/provider belongs to a process that died mid-call
            # (calls are sequential): its real spend is recovered from the remote job ids
            self.costs.release_stale(ctx.run_id, provider=p.id)
        return self.costs.authorize(
            run_id=ctx.run_id, production_id=ctx.production_id, production_budget=ctx.production_budget,
            provider=p.id, capability=cap.value, estimate_eur=est, paid=p.paid,
        )

    def _settle_failure(self, ctx: CallContext, p: Provider, rid: str, exc: BaseException) -> None:
        partial = getattr(exc, "partial_result", None)
        if p.paid and isinstance(partial, dict) and partial.get("billed") is not None:
            self.costs.store.commit_billed(rid, ctx.run_id, partial["billed"], release_if_zero=True)
        else:
            self.costs.release(rid)

    def call(self, ctx: CallContext, req: ProviderRequest, provider_id: str | None = None) -> ProviderResult:
        p = self._providers[provider_id] if provider_id else self.select(req.capability)
        rid = self._authorize(ctx, p, req.capability, p.estimate_eur(req))
        try:
            res = p.run(req)
        except Exception as exc:
            self._settle_failure(ctx, p, rid, exc)
            raise
        if res.billed is not None:  # remote work: settled by remote job id, never counted twice
            self.costs.store.commit_billed(rid, ctx.run_id, res.billed, release_if_zero=True)
        else:
            self.costs.commit(rid, res.actual_cost_eur)
        self.log.append({"provider": p.id, "capability": req.capability.value, "seed": req.seed,
                         "identity": req.identity, "placeholder": res.placeholder,
                         "outputs": [str(o) for o in res.outputs]})
        return res

    def prefetch(self, ctx: CallContext, cap: Capability, reqs: list[ProviderRequest]) -> None:
        """Let the selected provider produce many requests in one paid batch before the per-item calls.

        Only providers with ``prefetch``/``estimate_batch``/``has_work`` take part (batching remote
        engines); the per-item :meth:`call` afterwards is served from their cache at no cost.
        """
        if not reqs:
            return
        p = self.select(cap)
        if not hasattr(p, "prefetch") or not p.has_work(reqs):
            return
        rid = self._authorize(ctx, p, cap, p.estimate_batch(reqs)["eur"])
        try:
            billed = p.prefetch(reqs)
        except Exception as exc:
            self._settle_failure(ctx, p, rid, exc)
            raise
        self.costs.store.commit_billed(rid, ctx.run_id, billed, release_if_zero=True)
