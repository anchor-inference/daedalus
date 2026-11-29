"""Episodes: days of hand drops, weeks from days, months from weeks; exact quotes; nothing new, no call; the
cap before the call; a run cut off between two weeks resumed without a second week."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from daedalus.atlas import episodes, spend
from daedalus.atlas.budget import Budget
from daedalus.atlas.model import EpisodeItem, RunContext
from daedalus.config import AtlasConfig, Settings
from daedalus.stores.atlas import AtlasStore
from daedalus.stores.database import Database
from tests.support.atlas_life_fake import ScriptedAsk

CHEAP = spend.Choice("fake", "Fake", "fake-model", "fake", "metered", 0.5, "setting")
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
DAYS = [date(2026, 10, 6), date(2026, 10, 8), date(2026, 10, 13), date(2026, 10, 15), date(2026, 10, 20), date(2026, 10, 22)]


@pytest.fixture
async def store(db: Database, settings: Settings) -> AtlasStore:
    async def publish(_event: str, _payload: dict[str, Any]) -> None:
        return None

    return AtlasStore(db, settings.atlas_dir, publish=publish, index_interval=0.0)


def context(store: AtlasStore, ask: ScriptedAsk, config: AtlasConfig | None = None, run_id: str = "") -> RunContext:
    atlas = config or AtlasConfig()
    service = SimpleNamespace(store=store, timezone=UTC, background_ask=lambda: ask, config=atlas)
    return RunContext(run_id=run_id or None, wake="night", now=NOW, budget=Budget(store.db, lambda: atlas, lambda: CHEAP), service=service)  # type: ignore[arg-type]


async def raw(store: AtlasStore, text: str, when: datetime) -> Any:
    item = await store.register_raw(text.encode(), "tg", f"tg:1:{when.timestamp()}", "text/plain", "message.txt", ocr_json={"form": "text"},
                                    extracted_text=text)
    await store.db.execute("UPDATE atlas_raw_items SET occurred_at = ? WHERE id = ?", (when.isoformat(), item.id))
    return await store.get_raw_item(item.id, include_sensitive=True)


async def days_sealed(store: AtlasStore) -> list[dict[str, Any]]:
    """Six day episodes of five notes each, as batch filing leaves them after an import of October."""
    out = []
    for day in DAYS:
        items = [await raw(store, f"Заметка {day.isoformat()} номер {n}: про ремонт и плитку", datetime(day.year, day.month, day.day, 10 + n, tzinfo=UTC))
                 for n in range(5)]
        node = await store.seal_episode(title=f"День {day}", level="day", period_from=day.isoformat(), period_to=day.isoformat(),
                                        summary_md="Ремонт.", items=[EpisodeItem(r.id, " ".join(r.extracted_text.split()[:3])) for r in items],
                                        actor="agent")
        out.append(node)
    return out


async def test_weeks_and_a_month_roll_up_with_exact_quotes_and_parents(store: AtlasStore, db: Database) -> None:
    await days_sealed(store)
    ask = ScriptedAsk(db)
    result = await episodes.rollup(context(store, ask))
    assert result.status == "done"
    assert ask.calls["atlas.life.rollup"] == 3 + 1 + 0, "three weeks and one month; the quarter is not over"
    rows = await store.db.fetchall("SELECT n.slug, n.parent_slug, i.level, count(*) items FROM atlas_nodes n JOIN atlas_episode_items i"
                                   " ON i.episode_slug = n.slug GROUP BY n.slug ORDER BY i.level")
    by_level: dict[str, list[Any]] = {}
    for row in rows:
        by_level.setdefault(str(row["level"]), []).append(row)
    assert len(by_level["week"]) == 3 and len(by_level["month"]) == 1 and len(by_level["day"]) == 6
    month = by_level["month"][0]["slug"]
    assert {r["parent_slug"] for r in by_level["week"]} == {month}, "a week's parent is its month"
    weeks = {r["slug"] for r in by_level["week"]}
    assert {r["parent_slug"] for r in by_level["day"]} <= weeks and None not in {r["parent_slug"] for r in by_level["day"]}
    assert by_level["month"][0]["items"] == 30
    quotes = await store.db.fetchall("SELECT i.quote, r.extracted_text FROM atlas_episode_items i JOIN atlas_raw_items r ON r.id = i.raw_id"
                                     " WHERE i.level IN ('week', 'month') AND i.quote != ''")
    assert quotes, "the roll-ups quote"
    assert all(" ".join(q["quote"].split()) in " ".join(q["extracted_text"].split()) for q in quotes)
    again = await episodes.rollup(context(store, ask))
    assert again.status == "idle" and ask.calls["atlas.life.rollup"] == 4, "nothing new, no call"


async def test_a_cap_below_the_spend_stops_before_the_call(store: AtlasStore, db: Database) -> None:
    await days_sealed(store)
    ask = ScriptedAsk(db)
    await db.execute("INSERT INTO usage_events(at, provider_id, model, purpose, input_tokens, output_tokens, cost_usd, raw)"
                     " VALUES (?, 'p', 'm', 'atlas.life.settle', 10, 0, 0.3, '{}')", (datetime.now(UTC).isoformat(),))
    result = await episodes.rollup(context(store, ask, AtlasConfig(life_usd_per_day=0.25)))
    assert result.status == "capped" and sum(ask.calls.values()) == 0


async def test_a_rollup_cut_off_between_two_weeks_resumes_without_a_second_week(store: AtlasStore, db: Database,
                                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    await days_sealed(store)
    ask = ScriptedAsk(db)
    original = store.seal_episode
    sealed = {"n": 0}

    async def cut(**kwargs: Any) -> Any:
        sealed["n"] += 1
        if sealed["n"] == 2:
            raise asyncio.CancelledError
        return await original(**kwargs)

    monkeypatch.setattr(store, "seal_episode", cut)
    with pytest.raises(asyncio.CancelledError):
        await episodes.rollup(context(store, ask))
    monkeypatch.setattr(store, "seal_episode", original)
    await episodes.rollup(context(store, ask))
    weeks = await store.db.fetchall("SELECT count(DISTINCT episode_slug) n FROM atlas_episode_items WHERE level = 'week'")
    assert weeks[0]["n"] == 3
    assert ask.calls["atlas.life.rollup"] == 2 + 3, "the week sealed before the cut is not written again; the cut one is"


async def test_a_day_of_hand_drops_gets_its_episode_once_it_is_over(store: AtlasStore, db: Database) -> None:
    for n in range(4):
        await raw(store, f"Купить билеты в Казань, пункт {n}", datetime(2026, 11, 27, 9 + n, tzinfo=UTC))
    await raw(store, "Одна заметка сегодня", datetime(2026, 11, 29, 9, tzinfo=UTC))
    ask = ScriptedAsk(db)
    result = await episodes.write_days(context(store, ask))
    assert result.status == "done" and ask.calls["atlas.life.episode"] == 1, "today is not over, and a day of one note gets no episode"
    items = await store.db.fetchall("SELECT quote FROM atlas_episode_items WHERE level = 'day'")
    assert len(items) == 4 and all(i["quote"] for i in items)
    assert (await episodes.write_days(context(store, ask))).status == "idle" and ask.calls["atlas.life.episode"] == 1


async def test_days_a_pass_left_are_still_placed_under_their_week(store: AtlasStore, db: Database) -> None:
    """A day episode stamped by an earlier pass was refused its first parent ("has not changed since a pass last
    left it"), and the refusal failed the whole roll-up, every later period with it. Giving a page with no parent
    its first one re-decides nothing, which is what that rule stops."""
    days = await days_sealed(store)
    await db.execute("INSERT INTO atlas_runs(id, wake, job, started_at, status) VALUES ('r0', 'night', 'episodes_day', ?, 'done')", (NOW.isoformat(),))
    await db.execute("INSERT INTO atlas_runs(id, wake, job, started_at, status) VALUES ('r1', 'night', 'rollup', ?, 'running')", (NOW.isoformat(),))
    for day in days:
        await store.stamp(day["slug"], day["version"], run_id="r0")
    result = await episodes.rollup(context(store, ScriptedAsk(db), run_id="r1"))
    assert result.status == "done"
    parents = await db.fetchall("SELECT n.parent_slug FROM atlas_nodes n JOIN atlas_episode_items i ON i.episode_slug = n.slug WHERE i.level = 'day'"
                                " GROUP BY n.slug")
    assert None not in {r["parent_slug"] for r in parents}


async def test_a_day_the_reshape_rules_hold_does_not_fail_the_roll_up(store: AtlasStore, db: Database) -> None:
    """A day already under another page and stamped since was refused its move, and the refusal failed the whole
    roll-up job: no week and no month was written. It stays where it is; the weeks are sealed."""
    days = await days_sealed(store)
    other = await store.create_node(title="Чужой раздел", kind="concept")
    await store.reshape_node(days[0]["slug"], "move", actor="operator", reason="his choice", parent=other["slug"])
    held = await store.get_node(days[0]["slug"], include_sensitive=True)
    await db.execute("INSERT INTO atlas_runs(id, wake, job, started_at, status) VALUES ('r0', 'night', 'settle', ?, 'done')", (NOW.isoformat(),))
    await db.execute("INSERT INTO atlas_runs(id, wake, job, started_at, status) VALUES ('r1', 'night', 'rollup', ?, 'running')", (NOW.isoformat(),))
    await store.stamp(held["slug"], held["version"], run_id="r0")
    result = await episodes.rollup(context(store, ScriptedAsk(db), run_id="r1"))
    assert result.status == "done"
    weeks = await db.fetchall("SELECT DISTINCT episode_slug FROM atlas_episode_items WHERE level = 'week'")
    assert len(weeks) == 3
    assert (await store.get_node(held["slug"], include_sensitive=True))["parent_slug"] == other["slug"]
