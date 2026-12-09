"""Cost control.

Every provider call and every compute job goes through ``CostGuard.authorize``
*before* it runs (reserve), then ``commit`` with the actual amount (or
``release``). Hard rules, enforced in code rather than by convention:

1. Paid providers are denied unless ``allow_paid`` is explicitly enabled.
2. A reservation that would exceed the monthly cap (default 100 EUR) is denied.
3. A reservation that would exceed the production budget is denied.
4. With an approved run total (``approved_run_eur``), a reservation that would bring the run's
   cumulative spend (committed + reserved, across every attempt of the same run id) above it is
   denied.
5. Every decision (including denials) is persisted as a CostRecord.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from .store import Store


class BudgetExceeded(RuntimeError):
    pass


class PaidProviderNotAuthorized(RuntimeError):
    pass


@dataclass
class CostPolicy:
    monthly_cap_eur: float = 100.0
    allow_paid: bool = False
    warn_ratio: float = 0.8
    # spend already incurred this month outside this ledger (e.g. RunPod billing API,
    # runs from other machines/CI); counted against the monthly cap
    external_spent_month_eur: float = 0.0
    # cumulative paid spend approved for one run id (None: no per-run cap beyond budget and month)
    approved_run_eur: float | None = None


def _month(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or time.time(), tz=timezone.utc).strftime("%Y-%m")


class CostGuard:
    def __init__(self, store: Store, policy: CostPolicy | None = None):
        self.store = store
        self.policy = policy or CostPolicy()

    # aggregates ---------------------------------------------------------------
    def spent_month(self, month: str | None = None) -> float:
        return self._ledger_month(month) + self.policy.external_spent_month_eur

    def _ledger_month(self, month: str | None = None) -> float:
        rows = self.store.q(
            "SELECT COALESCE(SUM(CASE status WHEN 'committed' THEN actual WHEN 'reserved' THEN estimated ELSE 0 END),0) "
            "FROM costs WHERE month=?",
            (month or _month(),),
        )
        return float(rows[0][0])

    def spent_production(self, production_id: str) -> float:
        rows = self.store.q(
            "SELECT COALESCE(SUM(CASE status WHEN 'committed' THEN actual WHEN 'reserved' THEN estimated ELSE 0 END),0) "
            "FROM costs WHERE production_id=?",
            (production_id,),
        )
        return float(rows[0][0])

    def spent_run(self, run_id: str, committed_only: bool = False) -> float:
        """Spend of a run id over all its attempts: committed (+ still reserved unless ``committed_only``)."""
        reserved = "0" if committed_only else "estimated"
        rows = self.store.q(
            f"SELECT COALESCE(SUM(CASE status WHEN 'committed' THEN actual WHEN 'reserved' THEN {reserved} "
            "ELSE 0 END),0) FROM costs WHERE run_id=?",
            (run_id,),
        )
        return float(rows[0][0])

    def release_stale(self, run_id: str, provider: str | None = None) -> int:
        """Release reservations of ``run_id`` (optionally of one provider) left open by a dead process.

        Only safe where no call of the current process can still be in flight (calls are
        sequential); the real spend of the dead process is recovered from remote job ids.
        """
        sql, args = "UPDATE costs SET status='released' WHERE run_id=? AND status='reserved'", [run_id]
        if provider is not None:
            sql += " AND provider=?"
            args.append(provider)
        with self.store.tx() as db:
            return db.execute(sql, tuple(args)).rowcount

    def records(self, run_id: str) -> list[dict]:
        rows = self.store.q(
            "SELECT id, provider, capability, estimated, actual, status FROM costs WHERE run_id=? ORDER BY created",
            (run_id,),
        )
        return [dict(id=r[0], provider=r[1], capability=r[2], estimated=r[3], actual=r[4], status=r[5]) for r in rows]

    # lifecycle ----------------------------------------------------------------
    def _insert(self, rid, run_id, production_id, provider, capability, est, status):
        with self.store.tx() as db:
            db.execute(
                "INSERT INTO costs VALUES (?,?,?,?,?,?,?,?,?,?)",
                (rid, run_id, production_id, provider, capability, est, 0.0, status, _month(), time.time()),
            )

    def authorize(self, *, run_id: str, production_id: str, production_budget: float,
                  provider: str, capability: str, estimate_eur: float, paid: bool) -> str:
        rid = f"cost-{uuid.uuid4().hex[:12]}"
        if paid and not self.policy.allow_paid:
            self._insert(rid, run_id, production_id, provider, capability, estimate_eur, "denied")
            raise PaidProviderNotAuthorized(
                f"provider {provider!r} is paid; enable allow_paid explicitly to authorize spending"
            )
        if self.spent_month() + estimate_eur > self.policy.monthly_cap_eur + 1e-9:
            self._insert(rid, run_id, production_id, provider, capability, estimate_eur, "denied")
            raise BudgetExceeded(
                f"monthly cap {self.policy.monthly_cap_eur:.2f} EUR would be exceeded "
                f"(spent {self.spent_month():.2f}, requested {estimate_eur:.2f})"
            )
        if self.spent_production(production_id) + estimate_eur > production_budget + 1e-9:
            self._insert(rid, run_id, production_id, provider, capability, estimate_eur, "denied")
            raise BudgetExceeded(
                f"production budget {production_budget:.2f} EUR would be exceeded for {production_id}"
            )
        cap = self.policy.approved_run_eur
        if cap is not None and estimate_eur > 0 and self.spent_run(run_id) + estimate_eur > cap + 1e-9:
            self._insert(rid, run_id, production_id, provider, capability, estimate_eur, "denied")
            raise BudgetExceeded(
                f"approved total {cap:.4f} EUR for run {run_id} would be exceeded "
                f"(run spend {self.spent_run(run_id):.4f}, requested {estimate_eur:.4f})"
            )
        self._insert(rid, run_id, production_id, provider, capability, estimate_eur, "reserved")
        return rid

    def commit(self, record_id: str, actual_eur: float) -> None:
        with self.store.tx() as db:
            db.execute("UPDATE costs SET status='committed', actual=? WHERE id=?", (actual_eur, record_id))

    def release(self, record_id: str) -> None:
        with self.store.tx() as db:
            db.execute("UPDATE costs SET status='released' WHERE id=?", (record_id,))

    def summary(self, run_id: str, production_id: str) -> dict:
        recs = self.records(run_id)
        return {
            "run_total_eur": round(sum(r["actual"] for r in recs if r["status"] == "committed"), 4),
            "production_total_eur": round(self.spent_production(production_id), 4),
            "month_total_eur": round(self.spent_month(), 4),
            "monthly_cap_eur": self.policy.monthly_cap_eur,
            "allow_paid": self.policy.allow_paid,
            "approved_run_eur": self.policy.approved_run_eur,
            "calls": len(recs),
            "denied": sum(1 for r in recs if r["status"] == "denied"),
        }
