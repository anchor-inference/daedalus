"""The background life: which wakes come when (a table), the rolling budget of its own, and the runner.

``due`` is pure, so its rules are read as rows: the interval rule (events never bring a wake forward past
its minimum), quiet before ``material``, the import's own wake, the night's window, the morning by the
clock or by the operator arriving, the dates' scan, the weekly review, and a job in backoff left out.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from daedalus.atlas import spend
from daedalus.atlas.budget import Budget, life_spend
from daedalus.atlas.life import CLOCK_KEY, WAKES, Life, LifeState, due
from daedalus.atlas.model import JobResult, RunContext
from daedalus.config import AtlasConfig
from daedalus.stores.atlas import AtlasStore
from daedalus.stores.database import Database

TZ = timezone(timedelta(hours=5))
NOW = datetime(2026, 11, 25, 12, 0, tzinfo=TZ)  # a Wednesday, noon local


def at(hours: float = 0.0, minutes: float = 0.0) -> str:
    return (NOW - timedelta(hours=hours, minutes=minutes)).isoformat()


def names(wakes: list[Any]) -> list[str]:
    return [w.name for w in wakes]


def state(**fields: Any) -> LifeState:
    # The morning has run and the dates were just scanned, unless a row is about them.
    base: dict[str, Any] = {"tz": TZ, "last": {"dates": at(minutes=1)}, "day": {"morning": "2026-11-25"}}
    base.update(fields)
    return LifeState(**base)


CASES: list[tuple[str, LifeState, datetime, list[str]]] = [
    ("nothing new, nothing wakes", state(), NOW, []),
    ("drops, quiet for long enough, no material run yet", state(hand_drops=4, last_drop_at=at(minutes=25)), NOW, ["material"]),
    ("drops still arriving: wait for the quiet", state(hand_drops=4, last_drop_at=at(minutes=5)), NOW, []),
    ("forty drops do not bring the material wake forward past its two hours",
     state(hand_drops=40, last_drop_at=at(minutes=30), last={"material": at(hours=1), "dates": at(minutes=1)}), NOW, []),
    ("two hours on, the material wake comes", state(hand_drops=40, last_drop_at=at(minutes=30), last={"material": at(hours=2.1), "dates": at(minutes=1)}),
     NOW, ["material"]),
    ("an import compiling holds the material wake", state(hand_drops=4, last_drop_at=at(minutes=25), import_compiling=True), NOW, []),
    ("an import ended", state(imports_done=["job1"], imports_new=True), NOW, ["import_done"]),
    ("an import read to its end but still being filed waits for its days", state(imports_done=["job1"], imports_new=True, import_compiling=True), NOW, []),
    ("a capped consolidation is retried after an hour, not every tick",
     state(imports_done=["job1"], imports_new=False, last={"import_done": at(minutes=20), "dates": at(minutes=1)}), NOW, []),
    ("the night's hour", state(), NOW.replace(hour=3, minute=5), ["night"]),
    ("the night already ran today", state(day={"night": "2026-11-25"}), NOW.replace(hour=3, minute=5), []),
    ("a host started at noon does not run last night's pass", state(), NOW, []),
    ("the brief's time", state(day={}), NOW.replace(hour=8, minute=31), ["morning"]),
    ("before the brief's time nothing", state(day={}), NOW.replace(hour=7, minute=0), []),
    ("the operator arrives at seven after a night away", state(day={}, present=True, away_since=at(hours=10)), NOW.replace(hour=7, minute=0),
     ["morning"]),
    ("back after an hour away is no arrival", state(day={}, present=True, away_since=(NOW.replace(hour=6) - timedelta(hours=1)).isoformat()),
     NOW.replace(hour=7, minute=0), []),
    ("the dates' scan every quarter of an hour", state(last={"dates": at(minutes=16)}), NOW, ["dates"]),
    ("the weekly review on its day and time", state(day={"morning": "2026-11-29"}, last={"dates": "2026-11-29T18:00:00+05:00"}),
     datetime(2026, 11, 29, 18, 1, tzinfo=TZ), ["weekly"]),
]


@pytest.mark.parametrize(("why", "life_state", "now", "wakes"), CASES, ids=[c[0] for c in CASES])
def test_due_table(why: str, life_state: LifeState, now: datetime, wakes: list[str]) -> None:
    assert names(due(now, life_state, AtlasConfig())) == wakes, why


def test_a_job_in_backoff_is_left_out_of_its_wake() -> None:
    config = AtlasConfig()
    life_state = state(backoff={"settle": (NOW.replace(hour=3) + timedelta(minutes=10)).isoformat()})
    night = due(NOW.replace(hour=3), life_state, config)
    assert [w.name for w in night] == ["night"]
    assert "settle" not in night[0].jobs and night[0].jobs[0] == "hygiene"
    later = due(NOW.replace(hour=3) + timedelta(minutes=20), state(backoff=life_state.backoff), config)
    assert "settle" in later[0].jobs


def test_the_life_switched_off_wakes_nothing() -> None:
    assert due(NOW.replace(hour=3), state(hand_drops=9, last_drop_at=at(hours=5)), AtlasConfig(life=False)) == []


async def book(db: Database, purpose: str, cost: float | None, *, hours_ago: float = 0.0, tokens: int = 1000) -> None:
    moment = (datetime.now(UTC) - timedelta(hours=hours_ago)).isoformat()
    await db.execute("INSERT INTO usage_events(at, provider_id, model, purpose, input_tokens, output_tokens, cost_usd, raw)"
                     " VALUES (?, 'p', 'm', ?, ?, 0, ?, '{}')", (moment, purpose, tokens, cost))


CHEAP = spend.Choice("flash", "Flash", "flash", "p", "metered", 1.2, "translation")
PLAN = spend.Choice("plan", "Plan", "plan", "p", "subscription", 0.0, "cheapest")


async def test_the_budget_is_a_rolling_day_of_the_life_alone(db: Database) -> None:
    config = AtlasConfig(life_usd_per_day=0.25)
    budget = Budget(db, lambda: config, lambda: CHEAP)
    await book(db, "atlas.compile", 5.0)
    await book(db, "atlas.life.rollup", 0.10, hours_ago=30)
    assert await budget.allow("atlas.life.episode", 0.01), "compiling and a call of yesterday-but-one do not count"
    await book(db, "atlas.life.rollup", 0.20, hours_ago=20)
    assert await budget.allow("atlas.life.episode", 0.04)
    assert not await budget.allow("atlas.life.episode", 0.06), "the call that would pass the cap is the one not made"
    assert budget.refused == "life cap"
    spent = await life_spend(db)
    assert spent["usd"] == pytest.approx(0.2) and spent["by_purpose"]["atlas.life.rollup"]["calls"] == 1
    store = AtlasStore(db, db.path.parent / "atlas")
    assert (await store.atlas_spend_since((datetime.now(UTC) - timedelta(hours=1)).isoformat()))["usd"] == pytest.approx(5.0), \
        "the compile cap no longer sums the life's spend"
    with pytest.raises(ValueError, match="not a background purpose"):
        await budget.allow("atlas.compile", 0.0)


async def test_zero_means_no_background_call_and_a_plan_is_held_by_tokens(db: Database) -> None:
    assert not await Budget(db, lambda: AtlasConfig(life_usd_per_day=0.0), lambda: CHEAP).allow("atlas.life.map", 0.0)
    config = AtlasConfig(life_tokens_per_day=5000)
    budget = Budget(db, lambda: config, lambda: PLAN)
    await book(db, "atlas.life.settle", None, tokens=4000)
    assert await budget.allow("atlas.life.settle", 0.0)
    await book(db, "atlas.life.settle", None, tokens=2000)
    assert not await budget.allow("atlas.life.settle", 0.0)
    assert not await Budget(db, lambda: config, lambda: None).allow("atlas.life.settle", 0.0)
    assert not await Budget(db, lambda: config, lambda: PLAN, host_blocked=lambda: True).allow("atlas.life.settle", 0.0)


class FakeStore:
    """Only what the runner itself writes: the clock, the run rows and the journal."""

    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}
        self.runs: dict[str, dict[str, Any]] = {}
        self.journal: list[dict[str, Any]] = []

    async def kv_get(self, key: str) -> Any:
        return self.kv.get(key)

    async def kv_set(self, key: str, value: Any) -> None:
        self.kv[key] = value

    async def run_start(self, wake: str, job: str) -> str:
        run_id = f"run{len(self.runs) + 1}"
        self.runs[run_id] = {"wake": wake, "job": job, "status": "running"}
        return run_id

    async def run_finish(self, run_id: str, result: JobResult, usage: Mapping[str, Any]) -> None:
        self.runs[run_id] |= {"status": result.status, "summary": result.summary, **usage}

    async def journal_add(self, entry: Mapping[str, Any]) -> str:
        self.journal.append(dict(entry))
        return str(len(self.journal))


class FakeService:
    def __init__(self, config: AtlasConfig) -> None:
        self.store = FakeStore()
        self.config = config
        self.timezone = TZ
        self.tasks: list[asyncio.Task[Any]] = []

    def in_background(self, work: Any, name: str) -> None:
        self.tasks.append(asyncio.ensure_future(work))

    async def settle_all(self) -> None:
        while self.tasks:
            await self.tasks.pop(0)


async def test_the_runner_writes_a_row_per_job_backs_a_failure_off_and_never_runs_twice_at_once(db: Database) -> None:
    config = AtlasConfig()
    service = FakeService(config)
    calls: list[str] = []
    life_state = state(day={"morning": "2026-11-25"})

    async def read(now: datetime) -> LifeState:
        clock = service.store.kv.get(CLOCK_KEY) or {}
        return LifeState(last={"dates": at(minutes=1), **dict(clock.get("last") or {})}, day={**life_state.day, **dict(clock.get("day") or {})}, tz=TZ,
                         backoff={k: v["until"] for k, v in (service.store.kv.get("atlas.life.backoff") or {}).items()})

    life = Life(service, Budget(db, lambda: config, lambda: CHEAP), state=read)

    async def hygiene(ctx: RunContext) -> JobResult:
        calls.append("hygiene")
        return JobResult(status="done", summary="checked")

    async def broken(ctx: RunContext) -> JobResult:
        calls.append("settle")
        raise RuntimeError("the judge said nonsense")

    async def capped(ctx: RunContext) -> JobResult:
        calls.append("rollup")
        assert not await ctx.budget.allow("atlas.life.rollup", 1.0)
        return JobResult(status="capped", summary="the rest waits", journal=[{"action": "episode", "summary": "one week"}])

    life.register("hygiene", needs_model=False, run=hygiene)
    life.register("settle", needs_model=True, run=broken)
    life.register("rollup", needs_model=True, run=capped)
    night = NOW.replace(hour=3, minute=10)
    started = await life.tick(night)
    assert [w.name for w in started] == ["night"]
    assert await life.tick(night) == [], "a tick while a run goes starts nothing"
    await service.settle_all()
    assert calls == ["hygiene", "settle", "rollup"], "one job failing does not stop the wake's others"
    statuses = {r["job"]: r["status"] for r in service.store.runs.values()}
    assert statuses == {"hygiene": "done", "settle": "failed", "rollup": "capped"}
    assert service.store.journal[0]["run_id"] in service.store.runs, "a journal entry carries its run"
    backoff = service.store.kv["atlas.life.backoff"]["settle"]
    assert backoff["minutes"] == 30
    assert await life.tick(night + timedelta(minutes=5)) == [], "the night ran today: it does not come again"
    first = await life.run_now("night")
    await service.settle_all()
    assert service.store.runs[first]["job"] == "hygiene"
    assert service.store.kv["atlas.life.backoff"]["settle"]["minutes"] == 60, "a second failure doubles the wait"
    assert set(WAKES["night"]) >= {"hygiene", "settle", "rollup"}


async def test_with_no_model_the_life_does_only_its_code_jobs(db: Database) -> None:
    config = AtlasConfig()
    service = FakeService(config)
    ran: list[str] = []

    async def job(ctx: RunContext) -> JobResult:
        ran.append(ctx.wake)
        return JobResult(status="done")

    life = Life(service, Budget(db, lambda: config, lambda: None))
    life.register("hygiene", needs_model=False, run=job)
    life.register("settle", needs_model=True, run=job)
    await life.run_now("night")
    await service.settle_all()
    assert ran == ["night"]
    assert sorted(r["status"] for r in service.store.runs.values()) == ["done", "idle"]
