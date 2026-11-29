"""What the background life may spend, on a rolling day of its own.

Compiling drops has its caps (``[atlas] usd_per_day`` per UTC day, ``usd_per_import`` per import); the
work the assistant does by itself between requests (episodes, roll-ups, the settle pass, the map, the
profile) has a third, separate one: ``[atlas] life_usd_per_day`` over the last 24 hours, summed from Usage
rows whose purpose starts with ``atlas.life``. Rolling rather than per calendar day because a night run at
03:00 and a material run at 23:00 would otherwise each get a fresh day's worth within four hours.

A plan or a local model has no price, so the money cap cannot hold it; ``life_tokens_per_day`` does
instead. The check is made before every call, never after: a job asks :meth:`Budget.allow` and stops with
``capped`` when the answer is no, so the call that would pass the cap is the one not made.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from daedalus.atlas import spend

if TYPE_CHECKING:
    from daedalus.config import AtlasConfig

LIFE_PREFIX = "atlas.life"
PURPOSE_EPISODE = "atlas.life.episode"
PURPOSE_ROLLUP = "atlas.life.rollup"
PURPOSE_SETTLE = "atlas.life.settle"
PURPOSE_MAP = "atlas.life.map"
PURPOSE_PROFILE = "atlas.life.profile"
PURPOSE_VOCABULARY = "atlas.life.vocab"
PURPOSE_SYNTHESIS = "atlas.life.synthesis"
PURPOSE_BRIEF = "atlas.life.brief"
PURPOSES = (PURPOSE_EPISODE, PURPOSE_ROLLUP, PURPOSE_SETTLE, PURPOSE_MAP, PURPOSE_PROFILE, PURPOSE_VOCABULARY, PURPOSE_SYNTHESIS, PURPOSE_BRIEF)

WINDOW = timedelta(hours=24)


async def life_spend(db: Any, *, now: datetime | None = None) -> dict[str, Any]:
    """What the background life booked in the last 24 hours: money (unpriced rows counted apart, never as
    free), tokens and calls, and the same per purpose so the page can say what each kind of work cost."""
    since = ((now or datetime.now(UTC)) - WINDOW).isoformat()
    rows = await db.fetchall(
        "SELECT purpose, coalesce(sum(cost_usd), 0) usd, coalesce(sum(input_tokens + output_tokens), 0) tokens, count(*) calls,"
        " coalesce(sum(cost_usd IS NULL), 0) unpriced FROM usage_events WHERE purpose LIKE ? AND at >= ? GROUP BY purpose",
        (f"{LIFE_PREFIX}%", since))
    by_purpose = {str(r["purpose"]): {"usd": round(float(r["usd"]), 6), "tokens": int(r["tokens"]), "calls": int(r["calls"])} for r in rows}
    return {"usd": round(sum(float(r["usd"]) for r in rows), 6), "tokens": sum(int(r["tokens"]) for r in rows),
            "calls": sum(int(r["calls"]) for r in rows), "unpriced": sum(int(r["unpriced"]) for r in rows), "by_purpose": by_purpose}


async def compile_spend_since(db: Any, since: str) -> dict[str, Any]:
    """What compiling booked since ``since``: every Atlas purpose except the background life's.

    The compile cap used to sum ``atlas.%``, which once the life existed would have let a night of
    roll-ups pause the operator's drops the next morning; the two budgets are separate on purpose."""
    row = await db.fetchone(
        "SELECT coalesce(sum(cost_usd), 0) usd, coalesce(sum(input_tokens + output_tokens), 0) tokens, count(*) calls,"
        " coalesce(sum(cost_usd IS NULL), 0) unpriced FROM usage_events WHERE purpose LIKE 'atlas.%' AND purpose NOT LIKE ? AND at >= ?",
        (f"{LIFE_PREFIX}%", since))
    if row is None:
        return {"usd": 0.0, "tokens": 0, "calls": 0, "unpriced": 0}
    return {"usd": round(float(row["usd"]), 6), "tokens": int(row["tokens"]), "calls": int(row["calls"]), "unpriced": int(row["unpriced"])}


class Budget:
    """The background life's spend gate. ``refused`` says why the last :meth:`allow` answered no, for the
    run's summary (``no model``, ``off``, ``host cap``, ``life cap``)."""

    def __init__(self, db: Any, config: Callable[[], AtlasConfig], choice: Callable[[], spend.Choice | None], *,
                 host_blocked: Callable[[], bool] = lambda: False, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.db = db
        self._config = config
        self._choice = choice
        self._host_blocked = host_blocked
        self._now = now
        self.refused = ""

    @classmethod
    def for_service(cls, service: Any) -> Budget:
        """The gate of a running Atlas service: its database, its live settings, its compiling model, and the
        host's own daily cap above everything (a host past ``BUDGET_EXCEEDED`` makes no background call)."""
        def blocked() -> bool:
            check = getattr(service, "host_budget_exceeded", None)
            return bool(check()) if callable(check) else False

        return cls(service.store.db, lambda: service.config, service.compiler, host_blocked=blocked)

    def model(self) -> spend.Choice | None:
        """The model every background call goes to: the compiling model's cheap-by-price rule, never the chat's.
        None with no safe model, and with only the rule compiler (it writes no episodes)."""
        choice = self._choice()
        return choice if choice is not None and choice.preset else None

    async def spent(self) -> dict[str, Any]:
        return await life_spend(self.db, now=self._now())

    async def allow(self, purpose: str, estimate_usd: float) -> bool:
        """Whether one more call of ``purpose``, guessed at ``estimate_usd``, may be made now."""
        if not purpose.startswith(LIFE_PREFIX):
            raise ValueError(f"{purpose!r} is not a background purpose; it would escape the life's cap")
        config = self._config()
        if not config.life:
            self.refused = "off"
            return False
        choice = self.model()
        if choice is None:
            self.refused = "no model"
            return False
        if self._host_blocked():
            self.refused = "host cap"
            return False
        spent = await self.spent()
        if choice.billing == "metered":
            # A cap of 0 means no background calls at all, not "no cap": the operator who writes 0 for the
            # life wants it silent, and the compile caps' "0 = unlimited" would be the opposite surprise.
            cap = config.life_usd_per_day
            if cap <= 0 or spent["usd"] + max(0.0, estimate_usd) > cap or spent["unpriced"]:
                self.refused = "life cap"
                return False
        elif config.life_tokens_per_day <= 0 or spent["tokens"] >= config.life_tokens_per_day:
            self.refused = "life cap"
            return False
        self.refused = ""
        return True

    @contextmanager
    def booked(self, purpose: str) -> Iterator[None]:
        """Book the calls made inside the block under ``purpose`` in Usage."""
        with spend.booked_as(purpose):
            yield


__all__ = ["LIFE_PREFIX", "PURPOSES", "PURPOSE_BRIEF", "PURPOSE_EPISODE", "PURPOSE_MAP", "PURPOSE_PROFILE", "PURPOSE_ROLLUP",
           "PURPOSE_SETTLE", "PURPOSE_SYNTHESIS", "PURPOSE_VOCABULARY", "Budget", "compile_spend_since", "life_spend"]
