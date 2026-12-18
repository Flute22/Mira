"""Budget control (blueprint: estimate, reserve, execute, record, reconcile, pause at ceiling).

Mira is set to ₹0: every provider has a money ceiling of 0, so a paid call can
never be reserved. Free-tier use is limited by a daily call ceiling per
provider. Agents cannot raise their own limits; only mira.settings.json can.
"""

from __future__ import annotations

from dataclasses import dataclass

from .db import Database, audit, insert
from .retry import ClassifiedError, FailureClass
from .util import later, new_id, now, parse_time, utc_now


class BudgetExceeded(ClassifiedError):
    def __init__(self, message: str):
        super().__init__(FailureClass.POLICY, message)


class ProviderPaused(ClassifiedError):
    def __init__(self, provider: str, until: str, reason: str):
        super().__init__(FailureClass.QUOTA_EXHAUSTED, f"{provider} is paused until {until}: {reason}")
        self.provider = provider


@dataclass(frozen=True)
class Reservation:
    reservation_id: str
    provider: str


class Budget:
    def __init__(self, db: Database, daily_calls: dict[str, int], money_ceiling_minor: int = 0):
        self.db, self.daily_calls, self.money_ceiling_minor = db, dict(daily_calls), money_ceiling_minor

    # -- provider pause (quota exhausted / long Retry-After) --
    def pause_provider(self, provider: str, hours: float, reason: str) -> None:
        until = later(hours=hours)
        with self.db.tx() as con:
            con.execute("INSERT INTO orchestrator_provider_state(provider, paused_until, reason, updated_at) "
                        "VALUES (?,?,?,?) ON CONFLICT(provider) DO UPDATE SET paused_until=excluded.paused_until, "
                        "reason=excluded.reason, updated_at=excluded.updated_at", (provider, until, reason, now()))
            audit(con, actor_type="orchestrator", actor_id="budget", action="PROVIDER_PAUSED",
                  entity_type="provider", entity_id=provider, details={"until": until, "reason": reason})

    def paused(self, provider: str) -> tuple[str, str] | None:
        row = self.db.one("SELECT paused_until, reason FROM orchestrator_provider_state WHERE provider = ?",
                          (provider,))
        if row and row["paused_until"] and parse_time(row["paused_until"]) > utc_now():
            return row["paused_until"], row["reason"] or ""
        return None

    # -- reserve -> record / release -> reconcile --
    def reserve(self, provider: str, purpose: str, *, units: int = 1, cost_minor: int = 0,
                workflow_id: str | None = None) -> Reservation:
        hold = self.paused(provider)
        if hold:
            raise ProviderPaused(provider, *hold)
        if cost_minor > self.money_ceiling_minor:
            raise BudgetExceeded(f"{provider} would cost money; Mira's spend ceiling is ₹0.")
        limit = self.daily_calls.get(provider)
        day = now()[:10]
        rid = new_id()
        with self.db.tx() as con:
            if limit is not None:
                used = con.execute(
                    "SELECT COALESCE(SUM(COALESCE(actual_units, units)),0) FROM orchestrator_budget_reservations "
                    "WHERE provider = ? AND day = ? AND state != 'RELEASED'", (provider, day)).fetchone()[0]
                if used + units > limit:
                    audit(con, actor_type="orchestrator", actor_id="budget", action="BUDGET_CEILING_REACHED",
                          entity_type="provider", entity_id=provider, details={"limit": limit, "used": used})
                    raise BudgetExceeded(f"Daily limit for {provider} reached ({limit}). Mira pauses to stay free.")
            insert(con, "orchestrator_budget_reservations", {
                "reservation_id": rid, "workflow_id": workflow_id, "provider": provider, "purpose": purpose,
                "day": day, "units": units, "cost_minor": cost_minor, "state": "RESERVED", "created_at": now()})
        return Reservation(rid, provider)

    def record(self, res: Reservation, *, units: int | None = None, cost_minor: int = 0) -> None:
        with self.db.tx() as con:
            con.execute("UPDATE orchestrator_budget_reservations SET state='USED', actual_units=COALESCE(?, units), "
                        "actual_cost_minor=?, settled_at=? WHERE reservation_id=? AND state='RESERVED'",
                        (units, cost_minor, now(), res.reservation_id))

    def release(self, res: Reservation) -> None:
        with self.db.tx() as con:
            con.execute("UPDATE orchestrator_budget_reservations SET state='RELEASED', settled_at=? "
                        "WHERE reservation_id=? AND state='RESERVED'", (now(), res.reservation_id))

    def reconcile(self, older_than_minutes: int = 60) -> int:
        """Release reservations that were never settled (e.g. the process stopped mid-call)."""
        cutoff = later(minutes=-older_than_minutes)
        with self.db.tx() as con:
            cur = con.execute("UPDATE orchestrator_budget_reservations SET state='RELEASED', settled_at=? "
                              "WHERE state='RESERVED' AND created_at < ?", (now(), cutoff))
            return cur.rowcount

    def used_today(self, provider: str) -> int:
        row = self.db.one("SELECT COALESCE(SUM(COALESCE(actual_units, units)),0) AS n FROM "
                          "orchestrator_budget_reservations WHERE provider=? AND day=? AND state!='RELEASED'",
                          (provider, now()[:10]))
        return int(row["n"]) if row else 0
