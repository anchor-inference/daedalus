"""The rule that decides whether a nudge deserves the operator's attention, as one table, and what it learns."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from daedalus.atlas import nudges
from daedalus.atlas.model import Nudge
from daedalus.atlas.nudges import Candidate, NudgeBook, NudgeState, Policy, learn, snooze, worth
from daedalus.config import Settings
from daedalus.stores.atlas import AtlasStore
from daedalus.stores.database import Database

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
DATE = Candidate("date", "date:flat-viewing:2026-12-01:7", "h1", pages=("flat-viewing",))
THREAD = Candidate("thread", "thread:visa", "h2", pages=("visa",), touched_at=NOW - timedelta(days=15))
OLD_THREAD = Candidate("thread", "thread:old", "h3", pages=("old",), touched_at=NOW - timedelta(days=110))
PERSON = Candidate("person", "person:mum", "h4", pages=("mum",), weighty=True)
UNKNOWN = Candidate("remind", "remind:x", "h5")

CASES = [
    # (name, candidate, state, policy, now, outcome, reason starts with, outside)
    ("a fresh date is shown", DATE, NudgeState(), Policy(), NOW, "show", "shown", True),
    ("a reminder is never scored here", UNKNOWN, NudgeState(), Policy(), NOW, "drop", "not a scored kind", False),
    ("a muted subject", DATE, NudgeState(mutes=frozenset({DATE.subject_key})), Policy(), NOW, "drop", "muted: date:", False),
    ("a muted page", DATE, NudgeState(mutes=frozenset({"flat-viewing"})), Policy(), NOW, "drop", "muted: flat-viewing", False),
    ("a muted kind", THREAD, NudgeState(mutes=frozenset({"kind:thread"})), Policy(), NOW, "drop", "muted: kind:thread", False),
    ("shown ten days ago, unchanged", DATE, NudgeState(shown={DATE.subject_key: (NOW - timedelta(days=10), "h1")}), Policy(), NOW, "drop", "repeat", False),
    ("shown ten days ago, since changed", DATE, NudgeState(shown={DATE.subject_key: (NOW - timedelta(days=10), "old")}), Policy(), NOW, "show", "shown", True),
    ("shown past the repeat window", DATE, NudgeState(shown={DATE.subject_key: (NOW - timedelta(days=31), "h1")}), Policy(), NOW, "show", "shown", True),
    ("a shorter repeat window", DATE, NudgeState(shown={DATE.subject_key: (NOW - timedelta(days=8), "h1")}), Policy(repeat_days=7), NOW, "show", "shown", True),
    ("the day's budget spent", DATE, NudgeState(shown_today=3), Policy(), NOW, "queue", "today's 3", False),
    ("a larger budget", DATE, NudgeState(shown_today=3), Policy(per_day=4), NOW, "show", "shown", True),
    ("a thread two weeks old", THREAD, NudgeState(), Policy(), NOW, "show", "shown", True),
    ("a thread long forgotten scores too low", OLD_THREAD, NudgeState(), Policy(), NOW, "drop", "score", False),
    ("a kind dismissed too often", THREAD, NudgeState(weights={"thread": 0.25}), Policy(), NOW, "review", "kept for the weekly review", False),
    ("a lowered weight under the bar", THREAD, NudgeState(weights={"thread": 0.4}), Policy(), NOW, "drop", "score", False),
    ("inside quiet hours: in the app only", DATE, NudgeState(quiet_hours="11:00-13:00", timezone="UTC"), Policy(), NOW, "show", "quiet hours", False),
    ("quiet hours read in his zone", DATE, NudgeState(quiet_hours="11:00-13:00", timezone="Asia/Yekaterinburg"), Policy(), NOW, "show", "shown", True),
    ("quiet hours wrapping midnight", PERSON, NudgeState(quiet_hours="23:00-07:00", timezone="UTC"), Policy(), NOW.replace(hour=2), "show", "quiet hours", False),
    ("the mute wins over the budget", DATE, NudgeState(mutes=frozenset({"flat-viewing"}), shown_today=9), Policy(), NOW, "drop", "muted", False),
]


@pytest.mark.parametrize(("name", "candidate", "state", "policy", "now", "outcome", "reason", "outside"), CASES, ids=[c[0] for c in CASES])
def test_worth(name: str, candidate: Candidate, state: NudgeState, policy: Policy, now: datetime, outcome: str, reason: str, outside: bool) -> None:
    verdict = worth(candidate, state, policy, now)
    assert (verdict.outcome, verdict.outside) == (outcome, outside), verdict
    assert verdict.reason.startswith(reason), verdict.reason


def test_a_person_or_decision_page_weighs_more_and_links_count() -> None:
    plain = Candidate("thread", "thread:a", touched_at=NOW - timedelta(days=40))
    linked = Candidate("thread", "thread:b", degree=6, touched_at=NOW - timedelta(days=40))
    weighty = Candidate("thread", "thread:c", weighty=True, touched_at=NOW - timedelta(days=40))
    assert worth(plain, NudgeState(), Policy(), NOW).outcome == "drop"
    assert worth(linked, NudgeState(), Policy(), NOW).outcome == "show"
    assert worth(weighty, NudgeState(), Policy(), NOW).outcome == "show"


def test_what_the_answers_teach() -> None:
    weights = learn({}, "thread", "do")
    assert weights["thread"] == pytest.approx(1.1)
    for _ in range(10):
        weights = learn(weights, "thread", "do")
    assert weights["thread"] == 1.5, "Do it raises the weight up to 1.5 and no further"
    assert learn({}, "date", "never")["date"] == pytest.approx(0.6)
    assert learn({}, "date", "later")["date"] == 1.0, "putting a thing off is not saying it was unwelcome"
    assert learn({}, "date", "later", expired=True)["date"] == pytest.approx(0.8)
    weights = {}
    for _ in range(10):
        weights = learn(weights, "synthesis", "never")
    assert weights["synthesis"] == 0.2, "the weight never falls under 0.2"
    assert worth(Candidate("synthesis", "s", touched_at=NOW), NudgeState(weights=weights), Policy(), NOW).outcome == "review"


def test_later_puts_off_one_day_then_three_then_lets_go() -> None:
    assert snooze(1, NOW) == NOW + timedelta(days=1)
    assert snooze(2, NOW) == NOW + timedelta(days=3)
    assert snooze(3, NOW) is None


def test_every_scored_kind_has_a_base_and_a_reason_in_the_module_text() -> None:
    assert set(nudges.BASE) == set(nudges.KINDS)
    for kind in nudges.KINDS:
        assert f"``{kind}``" in (nudges.__doc__ or ""), f"{kind} has no stated reason to exist"


# -- the rows: a scan over a real database --------------------------------------------------------


class Shown:
    """What ``deliver`` was asked to show, standing in for the host's notifications."""

    def __init__(self) -> None:
        self.calls: list[tuple[Nudge, bool]] = []

    async def __call__(self, nudge: Nudge, outside: bool) -> dict[str, Any]:
        self.calls.append((nudge, outside))
        return {"notification": len(self.calls)}


@pytest.fixture
async def store(db: Database, settings: Settings) -> AtlasStore:
    return AtlasStore(db, settings.atlas_dir)


async def scan(book: NudgeBook, now: datetime, shown: Shown, **kw: Any) -> dict[str, int]:
    return await book.scan(now, zone="UTC", quiet_hours=kw.pop("quiet_hours", ""), policy=kw.pop("policy", Policy()), lang="en", deliver=shown, **kw)


async def clusters(store: AtlasStore, count: int, now: datetime) -> None:
    for c in range(count):
        await store.db.execute("INSERT INTO atlas_clusters(id, name, updated_at) VALUES (?, ?, ?)", (f"c{c}", f"Тема номер {c}", now.isoformat()))
        for n in range(3):
            await store.create_node(title=f"Заметка {n} про тему {c}", kind="thought", cluster_id=f"c{c}")


async def test_five_syntheses_show_three_and_queue_the_rest_best_first(store: AtlasStore) -> None:
    now = datetime.now(UTC)
    await clusters(store, 5, now)
    book, shown = NudgeBook(store.db), Shown()
    tally = await scan(book, now, shown)
    assert (tally["shown"], tally["queued"]) == (3, 2), tally
    assert len(shown.calls) == 3 and all(outside for _n, outside in shown.calls)
    assert {n.kind for n, _ in shown.calls} == {"synthesis"}
    again = await scan(book, now, shown)
    assert again["shown"] == 0 and len(shown.calls) == 3, "the day's budget is spent and nothing is made twice"
    tomorrow = await scan(book, now + timedelta(days=1), shown)
    assert tomorrow["shown"] == 2, "the next day the queued ones are shown"
    later = await scan(book, now + timedelta(days=5), shown)
    assert later["shown"] == 0


async def test_a_queued_one_expires_after_three_days(store: AtlasStore) -> None:
    now = datetime.now(UTC)
    await clusters(store, 4, now)
    book, shown = NudgeBook(store.db), Shown()
    await scan(book, now, shown, policy=Policy(per_day=1))
    tally = await scan(book, now + timedelta(days=4), shown, policy=Policy(per_day=0))
    assert tally["expired"] == 3


async def dated(store: AtlasStore, title: str, on: str, **kw: Any) -> str:
    slug = (await store.create_node(title=title, kind="event", **kw))["slug"]
    await store.db.execute("INSERT INTO atlas_dates(id, node_slug, on_date, what, yearly, created_at) VALUES (?, ?, ?, ?, 0, ?)",
                           (f"d-{slug}", slug, on, f"{title}: встреча", datetime.now(UTC).isoformat()))
    return slug


async def test_never_about_this_mutes_the_page_and_a_rescan_does_not_bring_it_back(store: AtlasStore) -> None:
    # Noon, so "the day before" stays the day before: run after 23:00 UTC, now + 1 day + 1 hour was the date's own
    # day and the day-before nudge never came.
    now = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
    slug = await dated(store, "Просмотр квартиры", (now + timedelta(days=2)).date().isoformat())
    book, shown = NudgeBook(store.db), Shown()
    await scan(book, now, shown)
    (nudge, _), = shown.calls
    assert nudge.kind == "date" and nudge.pages[0]["slug"] == slug
    assert nudge.action["calendar"]["date"] == (now + timedelta(days=2)).date().isoformat(), "Add to calendar is offered with its day"
    decided, learned = await book.decide(nudge.id, "never", now)
    assert decided.status == "never" and learned == f"muted {slug}"
    with pytest.raises(ValueError):
        await book.decide(nudge.id, "do", now)
    assert [m["subject"] for m in await book.mutes()] == [slug]
    assert (await book.weights())["date"] == pytest.approx(0.6)
    for day in range(1, 3):
        assert (await scan(book, now + timedelta(days=day, hours=1), shown))["shown"] == 0
    assert len(shown.calls) == 1, "the day before, the second lead is muted as well"
    assert await book.unmute(slug)
    assert (await scan(book, now + timedelta(days=1, hours=1), shown))["shown"] == 1, "undone, the day-before nudge comes"


async def test_later_puts_it_off_a_day_then_three_then_lets_it_go(store: AtlasStore) -> None:
    now = datetime.now(UTC)
    await dated(store, "День рождения Маши", (now + timedelta(days=6)).date().isoformat())
    book, shown = NudgeBook(store.db), Shown()
    await scan(book, now, shown)
    first = shown.calls[0][0]
    assert (await book.decide(first.id, "later", now))[0].status == "later"
    assert (await scan(book, now + timedelta(hours=12), shown))["shown"] == 0
    assert (await scan(book, now + timedelta(days=1, minutes=1), shown))["shown"] == 1
    assert (await book.decide(first.id, "later", now + timedelta(days=1, minutes=1)))[0].status == "later"
    await scan(book, now + timedelta(days=4, minutes=2), shown)
    third, learned = await book.decide(first.id, "later", now + timedelta(days=4, minutes=2))
    assert third.status == "expired" and learned == "put off three times"
    assert (await book.weights())["date"] == pytest.approx(0.8)


async def test_a_person_is_nudged_only_on_a_wish_he_stated(store: AtlasStore) -> None:
    now = datetime.now(UTC)
    asked = (await store.create_node(title="Мама", kind="person", frontmatter={"wish": {"contact_every": 7, "what": "звонить маме"}}))["slug"]
    inferred = (await store.create_node(title="Коллега Петя", kind="person"))["slug"]
    old = (now - timedelta(days=20)).isoformat()
    await store.db.execute("UPDATE atlas_nodes SET updated_at = ? WHERE slug IN (?, ?)", (old, asked, inferred))
    book, shown = NudgeBook(store.db), Shown()
    await scan(book, now, shown)
    assert [(n.kind, n.pages[0]["slug"]) for n, _ in shown.calls] == [("person", asked)]


async def test_inside_quiet_hours_it_is_shown_in_the_app_only(store: AtlasStore) -> None:
    now = datetime(2026, 11, 29, 2, 0, tzinfo=UTC)
    await store.create_node(title="Старое дело", kind="thought", frontmatter={"thread": {"open": True, "what": "дописать письмо"}})
    await store.db.execute("UPDATE atlas_nodes SET updated_at = ?", ((now - timedelta(days=16)).isoformat(),))
    book, shown = NudgeBook(store.db), Shown()
    await scan(book, now, shown, quiet_hours="23:00-07:00")
    ((nudge, outside),) = shown.calls
    assert nudge.kind == "thread" and outside is False


async def test_a_hand_drops_date_reminder_is_a_date_and_a_remindme_one_is_not(store: AtlasStore) -> None:
    now = datetime.now(UTC)
    day = (now + timedelta(days=2)).date().isoformat()
    dropped = (await store.create_node(title="Визит к стоматологу", kind="event"))["slug"]
    await store.create_reminder(node_slug=dropped, trigger_kind="date", trigger_value=day)
    asked = (await store.create_node(title="Паспорт", kind="thought"))["slug"]
    row = await store.create_reminder(node_slug=asked, trigger_kind="date", trigger_value=f"{day}T10:00:00+00:00")
    book, shown = NudgeBook(store.db), Shown()
    await book.create_reminder("забрать паспорт", now + timedelta(days=2), page={"slug": asked, "title": "Паспорт"}, reminder_id=row["id"], now=now)
    await scan(book, now, shown)
    assert [n.pages[0]["slug"] for n, _ in shown.calls] == [dropped]
