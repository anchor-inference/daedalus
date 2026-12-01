"""The assistant's background life: what wakes it between requests, and what it does then.

There is one clock, the host scheduler's tick, which already calls :meth:`AtlasService.tick`; a second
scheduler would be a second source of truth about when things ran. Each tick reads a small
:class:`LifeState` from the database and asks the pure :func:`due` which wakes have come, so the rule is a
table a test can read rather than timers scattered over the service.

The rules the table holds:

- **The interval rule.** No wake comes more often than its own minimum, and an event never brings one
  forward past it: forty drops in a minute make one ``material`` wake two hours after the last, not forty.
- **Quiet first.** ``material`` waits until the drops have stopped for ``material_quiet_minutes``, so a
  burst is taken in together, and never while an import is compiling (the import has its own wake).
- **A failed job backs off**, doubling from 30 minutes to a day, and its wake comes without it meanwhile.
- **One run at a time**, under one lock; a tick that finds a run going starts nothing.

Each job is a narrow structured call where the model proposes and code applies; a job answers a
:class:`JobResult`, and every one leaves a row in ``atlas_runs``: ``idle`` when nothing had changed since
its watermark (no call made), ``capped`` when the life's budget said no before a call, ``failed`` with its
error, else ``done``. The jobs here write only inside the wiki; there is no job type that could book an
event or send a message, so "never outside the wiki without the operator" holds by construction.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta, tzinfo
from typing import TYPE_CHECKING, Any

from daedalus.atlas import spend
from daedalus.atlas.budget import Budget
from daedalus.atlas.model import JobResult, RunContext, Wake
from daedalus.atlas.words import say

if TYPE_CHECKING:
    from daedalus.config import AtlasConfig

logger = logging.getLogger(__name__)

CLOCK_KEY = "atlas.life.clock"
"""When each wake last started (``last``) and on which local day (``day``), so a restart neither repeats
the night's run nor forgets that the morning's is still to come."""
BACKOFF_KEY = "atlas.life.backoff"
DROPS_KEY = "atlas.life.drops_seq"
"""The ``updated_at`` of the last hand drop a ``material`` wake took in."""
IMPORTS_KEY = "atlas.life.imports"
"""Import jobs whose end was taken in: ``{job: "done" | "tried"}``."""

BACKOFF_FIRST = timedelta(minutes=30)
BACKOFF_MOST = timedelta(hours=24)
DATES_EVERY = timedelta(minutes=15)
"""How often the code-only scan for dates comes. A date nudge is decided by the day, so a quarter of an
hour costs nothing in timeliness, and a run row every scheduler tick (30 s) would bury the journal."""
IMPORT_RETRY = timedelta(hours=1)
NIGHT_WINDOW_HOURS = 4
"""A host started after the night's hour still runs it within this many hours; later, the next night."""
ARRIVAL_AWAY = timedelta(hours=4)
ARRIVAL_FROM = time(5, 0)

WAKES: dict[str, list[str]] = {
    "material": ["episodes_day", "settle", "synthesis_scan"],
    "import_done": ["consolidate", "rollup", "digest"],
    "night": ["hygiene", "episodes_day", "settle", "rollup", "vocabulary_review", "map_refresh", "profile_refresh", "brief_prepare"],
    "morning": ["brief_publish"],
    "dates": ["nudge_scan"],
    "weekly": ["weekly_review"],
}
"""Each wake's jobs, in the order they run. A job nobody registered (another part of the assistant not
installed) is passed over without a row."""
MANUAL_WAKES = ("night", "material", "weekly")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


@dataclass(slots=True)
class LifeState:
    """Everything :func:`due` decides from, read from the database once per tick."""

    last: dict[str, str] = field(default_factory=dict)
    """Wake name to the ISO time it last started."""
    day: dict[str, str] = field(default_factory=dict)
    """Wake name to the local day (``YYYY-MM-DD``) it last ran on, for the once-a-day wakes."""
    hand_drops: int = 0
    """Hand drops finished since the ``material`` watermark."""
    last_drop_at: str | None = None
    imports_done: list[str] = field(default_factory=list)
    """Import jobs that ended and were not yet taken in."""
    imports_new: bool = False
    """Whether one of them was never tried (a retry of a capped one waits :data:`IMPORT_RETRY`)."""
    import_compiling: bool = False
    backoff: dict[str, str] = field(default_factory=dict)
    """Job name to the ISO time it may run again."""
    present: bool = False
    away_since: str | None = None
    tz: tzinfo | None = None
    """The operator's zone; None is the machine's."""


def _at(value: str | None) -> datetime | None:
    if not value:
        return None
    found = datetime.fromisoformat(value)
    return found if found.tzinfo is not None else found.replace(tzinfo=UTC)


def _clock(value: str, fallback: time) -> time:
    try:
        hours, minutes = value.split(":", 1)
        return time(int(hours), int(minutes))
    except (ValueError, AttributeError):
        return fallback


def due(now: datetime, state: LifeState, config: AtlasConfig) -> list[Wake]:
    """The wakes that have come at ``now``, each with the jobs not in backoff. Pure: the same state and
    time give the same answer, which is what the table test reads."""
    if not config.life:
        return []
    local = now.astimezone(state.tz) if state.tz is not None else now.astimezone()
    today = local.date().isoformat()
    out: list[Wake] = []

    def since(wake: str) -> timedelta | None:
        last = _at(state.last.get(wake))
        return None if last is None else now - last

    def add(name: str, reason: str) -> None:
        jobs = [j for j in WAKES[name] if (_at(state.backoff.get(j)) or now) <= now]
        if jobs:
            out.append(Wake(name=name, jobs=jobs, reason=reason))

    if state.hand_drops and not state.import_compiling:
        last_drop = _at(state.last_drop_at)
        quiet = last_drop is not None and now - last_drop >= timedelta(minutes=config.material_quiet_minutes)
        gap = since("material")
        if quiet and (gap is None or gap >= timedelta(hours=config.material_min_hours)):
            add("material", f"{state.hand_drops} drops since the last look")
    # An import's job is done when its messages are read and dropped, not when they are filed: woken then, the
    # roll-up ran over days not yet sealed and the import was marked seen, so its chronicle never got its weeks
    # (a real-host check caught it one run in two). The wake waits until nothing of an import is compiling.
    if state.imports_done and not state.import_compiling:
        gap = since("import_done")
        if state.imports_new or gap is None or gap >= IMPORT_RETRY:
            add("import_done", "an import ended: " + ", ".join(state.imports_done[:3]))
    if config.nightly and state.day.get("night") != today and config.nightly_hour <= local.hour < config.nightly_hour + NIGHT_WINDOW_HOURS:
        add("night", f"the night's hour {config.nightly_hour:02d}:00")
    if config.brief and state.day.get("morning") != today:
        brief_at = _clock(config.brief_time, time(8, 30))
        arrived = False
        away = _at(state.away_since)
        if state.present and away is not None and now - away >= ARRIVAL_AWAY:
            arrived = ARRIVAL_FROM <= local.time() < brief_at
        if local.time() >= brief_at or arrived:
            add("morning", "the operator arrived" if arrived and local.time() < brief_at else f"the brief's time {config.brief_time}")
    gap = since("dates")
    if gap is None or gap >= DATES_EVERY:
        add("dates", "the dates' scan")
    review_day = DAYS.index(config.review_day) if config.review_day in DAYS else 6
    if local.weekday() == review_day and local.time() >= _clock(config.review_time, time(18, 0)) and state.day.get("weekly") != today:
        add("weekly", f"the weekly review, {config.review_day} {config.review_time}")
    return out


@dataclass(slots=True)
class Job:
    name: str
    needs_model: bool
    run: Callable[[RunContext], Awaitable[JobResult]]


def usage_of(calls: list[dict[str, Any]]) -> dict[str, Any]:
    """A run's model calls summed for its row; ``cost_usd`` None when a call had no price."""
    costs = [c.get("cost_usd") for c in calls]
    return {"calls": len(calls), "input_tokens": sum(int(c.get("input_tokens") or 0) for c in calls),
            "output_tokens": sum(int(c.get("output_tokens") or 0) for c in calls),
            "cost_usd": None if any(c is None for c in costs) else round(sum(float(c or 0.0) for c in costs), 6)}


class Life:
    """The wakes and their jobs, owned by the Atlas service and driven by its tick."""

    def __init__(self, service: Any, budget: Budget | None = None, *, state: Callable[[datetime], Awaitable[LifeState]] | None = None,
                 publish: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None) -> None:
        self.service = service
        self.budget = budget if budget is not None else Budget.for_service(service)
        self.jobs: dict[str, Job] = {}
        self._lock = asyncio.Lock()
        self._started = 0
        """Runs handed to the background and not yet finished: a tick between the hand-over and the lock
        being taken must see the run as going too."""
        self._state = state
        self._publish = publish
        self.current: dict[str, Any] | None = None
        """The run going now, ``{wake, job, run_id}``, for the page's state block."""

    @property
    def store(self) -> Any:
        return self.service.store

    @property
    def config(self) -> AtlasConfig:
        return self.service.config

    def register(self, name: str, *, needs_model: bool, run: Callable[[RunContext], Awaitable[JobResult]]) -> None:
        """Add a job; a wake runs it where :data:`WAKES` names it. A second registration replaces the first."""
        self.jobs[name] = Job(name, needs_model, run)

    @property
    def running(self) -> bool:
        return self._started > 0 or self._lock.locked()

    async def state(self, now: datetime) -> LifeState:
        if self._state is not None:
            return await self._state(now)
        return await read_state(self.service, now)

    async def tick(self, now: datetime) -> list[Wake]:
        """Start the wakes that have come, one after another in one background task; returns them."""
        if self.running:
            return []
        current = await self.state(now)
        wakes = due(now, current, self.config)
        if not wakes:
            return []
        if any(w.name == "material" for w in wakes) and current.last_drop_at:
            # The drops this wake takes in are behind it now; the next one waits for newer ones.
            await self.store.kv_set(DROPS_KEY, current.last_drop_at)
        # The clock is written before the run, not after: a run cut off by a restart must not start again
        # at once (that is how a failing night would loop), and its jobs' own watermarks resume the work.
        await self._mark(wakes, now)
        self._started += 1
        self.service.in_background(self._run_all(wakes, now), "life")
        return wakes

    async def run_now(self, wake: str) -> str:
        """Run one wake's jobs now, whatever the clock says (the operator's "think now"); returns the id of
        the first run row, written before the call returns so the page can follow it."""
        if wake not in WAKES:
            raise ValueError(f"unknown wake {wake!r}; one of {', '.join(WAKES)}")
        now = datetime.now(UTC)
        jobs = [j for j in WAKES[wake] if j in self.jobs]
        if not jobs:
            raise ValueError(f"nothing is registered for the {wake} wake")
        first = await self.store.run_start(wake, jobs[0])
        await self._mark([Wake(name=wake, jobs=jobs, reason="asked")], now)
        self._started += 1
        self.service.in_background(self._run_all([Wake(name=wake, jobs=jobs, reason="asked")], now, first=first), f"life-{wake}")
        return first

    async def run_job(self, name: str, *, wait: float) -> tuple[str, JobResult | None]:
        """Run one job now, on the assistant's word ("go over everything and merge"): the same run row, budget and
        lock as a wake's, so it spends from the caps and never runs beside the night's pass. Waits up to ``wait``
        seconds for its result; a longer job goes on in the background and its journal tells the rest."""
        job = self.jobs.get(name)
        if job is None:
            raise ValueError(f"no job {name!r} on this installation")
        now = datetime.now(UTC)
        run_id = await self.store.run_start("asked", name)
        wake = Wake(name="asked", jobs=[name], reason="asked")

        async def run() -> JobResult:
            self._started += 1
            try:
                async with self._lock:
                    return await self._run_one(job, wake, run_id, now)
            finally:
                self._started -= 1

        task = asyncio.ensure_future(run())
        # Held by the service, so a stop cancels it like any background work; the wait below is shielded, so a
        # tool call that gives up waiting leaves the job running.
        self.service.in_background(task, f"life-{name}")
        try:
            return run_id, await asyncio.wait_for(asyncio.shield(task), wait)
        except TimeoutError:
            return run_id, None

    async def _mark(self, wakes: list[Wake], now: datetime) -> None:
        clock = dict(await self.store.kv_get(CLOCK_KEY) or {})
        last, day = dict(clock.get("last") or {}), dict(clock.get("day") or {})
        tz = getattr(self.service, "timezone", None)
        local_day = (now.astimezone(tz) if tz is not None else now.astimezone()).date().isoformat()
        for wake in wakes:
            last[wake.name] = now.isoformat()
            day[wake.name] = local_day
        await self.store.kv_set(CLOCK_KEY, {"last": last, "day": day})

    async def _run_all(self, wakes: list[Wake], now: datetime, *, first: str | None = None) -> None:
        try:
            async with self._lock:
                for wake in wakes:
                    for name in wake.jobs:
                        job = self.jobs.get(name)
                        if job is None:
                            continue
                        run_id, first = (first, None) if first is not None else (await self.store.run_start(wake.name, name), None)
                        await self._run_one(job, wake, run_id, now)
        finally:
            self._started -= 1

    async def _run_one(self, job: Job, wake: Wake, run_id: str, now: datetime) -> JobResult:
        self.current = {"wake": wake.name, "job": job.name, "run_id": run_id}
        speaks = getattr(self.service, "language", None)
        ctx = RunContext(run_id=run_id, wake=wake.name, now=now, budget=self.budget, service=self.service,
                         lang=str(speaks() if callable(speaks) else "") or "")
        calls: list[dict[str, Any]] = []
        try:
            if job.needs_model and self.budget.model() is None:
                # With no model that may be used without the operator, the life does only its code work.
                result = JobResult(status="idle", summary=say(ctx.lang, "run.no_model"), journal=[])
            else:
                with spend.metered() as calls:
                    result = await job.run(ctx)
            await self._clear_backoff(job.name)
        except asyncio.CancelledError:
            await asyncio.shield(self.store.run_finish(run_id, JobResult(status="failed", summary=say(ctx.lang, "run.stopped"), journal=[]), usage_of(calls)))
            raise
        except Exception:  # noqa: BLE001 — one job failing backs off alone; the wake's other jobs still run
            logger.warning("atlas life job %s failed", job.name, exc_info=True)
            await self._back_off(job.name)
            # What went wrong is in the log; the journal tells the operator only that it did not finish.
            result = JobResult(status="failed", summary=say(ctx.lang, "run.failed"), journal=[])
        finally:
            self.current = None
        for entry in result.journal or []:
            await self.store.journal_add({**entry, "run_id": run_id})
        await self.store.run_finish(run_id, result, usage_of(calls))
        if self._publish is not None:
            await self._publish("atlas.run", {"id": run_id, "status": result.status})
        return result

    async def _back_off(self, job: str) -> None:
        backoff = dict(await self.store.kv_get(BACKOFF_KEY) or {})
        previous = backoff.get(job) or {}
        delay = min(BACKOFF_MOST, timedelta(minutes=float(previous.get("minutes") or 0) * 2) or BACKOFF_FIRST)
        delay = max(delay, BACKOFF_FIRST)
        backoff[job] = {"minutes": delay.total_seconds() / 60, "until": (datetime.now(UTC) + delay).isoformat()}
        await self.store.kv_set(BACKOFF_KEY, backoff)

    async def _clear_backoff(self, job: str) -> None:
        backoff = dict(await self.store.kv_get(BACKOFF_KEY) or {})
        if job in backoff:
            del backoff[job]
            await self.store.kv_set(BACKOFF_KEY, backoff)

    async def next_run_at(self, now: datetime | None = None) -> str | None:
        """When the next model-bearing wake comes by the clock alone (the night's, the morning's), for the page."""
        moment = now or datetime.now(UTC)
        config = self.config
        if not config.life:
            return None
        tz = getattr(self.service, "timezone", None)
        local = moment.astimezone(tz) if tz is not None else moment.astimezone()
        night = local.replace(hour=config.nightly_hour, minute=0, second=0, microsecond=0)
        clock = dict(await self.store.kv_get(CLOCK_KEY) or {})
        if night <= local or (clock.get("day") or {}).get("night") == local.date().isoformat():
            night += timedelta(days=1)
        return night.astimezone(UTC).isoformat(timespec="seconds")


async def read_state(service: Any, now: datetime) -> LifeState:
    """The :class:`LifeState` of a running service, from its store and its queue."""
    store = service.store
    clock = dict(await store.kv_get(CLOCK_KEY) or {})
    watermark = str(await store.kv_get(DROPS_KEY) or "")
    row = await store.db.fetchone(
        "SELECT count(*) n, max(updated_at) last FROM atlas_drops WHERE status = 'done' AND updated_at > ?"
        " AND json_extract(trace_json, '$[0].import') IS NULL AND json_extract(trace_json, '$[0].untrusted') IS NULL", (watermark,))
    seen: Mapping[str, str] = dict(await store.kv_get(IMPORTS_KEY) or {})
    jobs = await store.list_import_jobs(status="done", limit=50)
    pending = [str(j["id"]) for j in jobs if seen.get(str(j["id"])) != "done"]
    busy = await store.db.fetchone(
        "SELECT 1 FROM atlas_drops WHERE status IN ('queued', 'processing') AND json_extract(trace_json, '$[0].import') IS NOT NULL LIMIT 1")
    presence = getattr(service, "presence", None)
    present, away = False, None
    if presence is not None:
        try:
            present, away = presence()
        except Exception:  # noqa: BLE001 — without presence the morning comes by the clock alone
            present, away = False, None
    return LifeState(
        last=dict(clock.get("last") or {}), day=dict(clock.get("day") or {}),
        hand_drops=int(row["n"]) if row is not None else 0, last_drop_at=str(row["last"]) if row is not None and row["last"] else None,
        imports_done=pending, imports_new=any(j not in seen for j in pending),
        import_compiling=busy is not None,
        backoff={k: str(v.get("until")) for k, v in dict(await store.kv_get(BACKOFF_KEY) or {}).items() if isinstance(v, Mapping)},
        present=present, away_since=away, tz=getattr(service, "timezone", None),
    )


__all__ = ["CLOCK_KEY", "Budget", "DROPS_KEY", "IMPORTS_KEY", "MANUAL_WAKES", "WAKES", "Job", "Life", "LifeState", "due", "read_state", "usage_of"]
