"""Delivery of what Atlas says first: reminders fire once across a restart, nothing leaves the app by default,
the brief reaches Telegram only when chosen and only in its outside form, and a sensitive page is never named."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from daedalus.atlas.brief import KV_KEY, brief_dict, build
from daedalus.atlas.nudges import NudgeBook, Policy
from daedalus.config import NotificationsConfig, NotifyCells, RuntimeConfig, Settings
from daedalus.extensions.atlas_assistant import REF, Assistant
from daedalus.extensions.notifications import NotificationService
from daedalus.host.notify_text import render
from daedalus.stores.atlas import AtlasStore
from daedalus.stores.database import Database


class FakeFront:
    """The Telegram bot: everything it was asked to send, with the buttons it carried."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, list[list[tuple[str, str]]]]] = []
        self.callback_hooks: dict[str, Any] = {}

    async def notify(self, text: str, *, markdown: bool = True) -> None:
        self.sent.append((text, []))

    def _general_outbox(self) -> object:
        return object()

    async def post(self, outbox: object, text: str, rows: list[list[tuple[str, str]]] | None = None) -> int:
        self.sent.append((text, rows or []))
        return len(self.sent)

    async def outbox_for_session(self, session_id: str) -> None:
        return None


class FakePush:
    name = "push"

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def available(self) -> bool:
        return True

    async def deliver(self, view: Any, *, more: int) -> Any:
        self.sent.append(dict(view))
        return {"queued": 1}


class Host:
    def __init__(self, db: Database, config: RuntimeConfig | None = None) -> None:
        self.config = config or RuntimeConfig()
        # The words these tests assert are the English ones; the installation's default language is Russian.
        self.config.translation.operator_language = "en"
        self.front = FakeFront()
        self.push = FakePush()
        self.notifications = NotificationService(db, None, front=lambda: self.front, preferences=lambda: self.config.notifications)
        self.notifications.register_channel(self.push)
        self.app = SimpleNamespace(db=db, config=self.config, notifications=self.notifications, manager=None, extensions={}, front=self.front)
        self.assistant = Assistant(self.app)  # type: ignore[arg-type]
        self.notifications.register_resolver(REF, self.assistant.resolve_action)

    def outside(self) -> list[Any]:
        return [*self.front.sent, *self.push.sent]


@pytest.fixture
async def store(db: Database, settings: Settings) -> AtlasStore:
    return AtlasStore(db, settings.atlas_dir)


async def entries(db: Database, category: str) -> list[Any]:
    return await db.fetchall("SELECT * FROM notifications WHERE category = ? ORDER BY id", (category,))


async def test_a_reminder_fires_once_at_its_minute_and_a_restart_does_not_repeat_it(db: Database, store: AtlasStore) -> None:
    now = datetime.now(UTC)
    page = await store.create_node(title="Паспорт", kind="thought")
    book = NudgeBook(db)
    await book.create_reminder("забрать паспорт", now + timedelta(minutes=1), page={"slug": page["slug"], "title": page["title"]}, reminder_id=None, now=now)
    host = Host(db)
    assert await host.assistant.fire_reminders(now) == 0, "not before its minute"
    assert await host.assistant.fire_reminders(now + timedelta(minutes=1, seconds=5)) == 1
    restarted = Host(db)
    assert await restarted.assistant.fire_reminders(now + timedelta(minutes=2)) == 0
    rows = await entries(db, "reminder")
    assert len(rows) == 1 and rows[0]["title"] == "забрать паспорт" and rows[0]["kind"] == "atlas_reminder"
    assert host.front.sent and "забрать паспорт" in host.front.sent[0][0], "a reminder he asked for reaches his phone, as reminders do"


async def test_a_reminder_on_a_sensitive_page_says_only_that_it_is_one(db: Database, store: AtlasStore) -> None:
    now = datetime.now(UTC)
    page = await store.create_node(title="Анализы у врача", kind="thought", sensitivity="sensitive")
    await NudgeBook(db).create_reminder("сдать анализы натощак", now - timedelta(seconds=1), page={"slug": page["slug"], "title": page["title"]},
                                        reminder_id=None, now=now)
    host = Host(db)
    host.config.notifications.quiet_hours = ""
    assert await host.assistant.fire_reminders(now) == 1
    (row,) = await entries(db, "reminder")
    assert (row["title"], row["body"]) == ("Atlas reminder", "")
    assert all("анализ" not in text.lower() for text, _ in host.front.sent)


async def test_a_reminder_missed_by_hours_is_not_posted_late(db: Database) -> None:
    now = datetime.now(UTC)
    await NudgeBook(db).create_reminder("в 10:00", now - timedelta(hours=3), page=None, reminder_id=None, now=now - timedelta(hours=4))
    assert await Host(db).assistant.fire_reminders(now) == 0
    assert await entries(db, "reminder") == []


async def planted(store: AtlasStore) -> dict[str, str]:
    now = datetime.now(UTC)
    for c in range(2):
        await store.db.execute("INSERT INTO atlas_clusters(id, name, updated_at) VALUES (?, ?, ?)", (f"c{c}", f"Ремонт {c}", now.isoformat()))
        for n in range(3):
            await store.create_node(title=f"Кухня {c}.{n}", kind="thought", cluster_id=f"c{c}", sensitivity="sensitive" if c == 1 else "normal")
    ordinary = (await store.create_node(title="Просмотр квартиры", kind="event", body_md="тело страницы"))["slug"]
    secret = (await store.create_node(title="Встреча с адвокатом", kind="event", sensitivity="sensitive", body_md="подробности дела"))["slug"]
    for slug in (ordinary, secret):
        await store.db.execute("INSERT INTO atlas_dates(id, node_slug, on_date, what, yearly, created_at) VALUES (?, ?, ?, ?, 0, ?)",
                               (f"d-{slug}", slug, (now + timedelta(days=1)).date().isoformat(), "дата", now.isoformat()))
    return {"ordinary": ordinary, "secret": secret}


async def scan(host: Host) -> dict[str, int]:
    return await host.assistant.book.scan(datetime.now(UTC), zone="UTC", quiet_hours=host.config.notifications.quiet_hours,
                                          policy=Policy(per_day=5), lang="en", deliver=host.assistant.deliver)


async def brief_stored(host: Host, store: AtlasStore) -> None:
    from daedalus.atlas.brief import gather

    items = await gather(SimpleNamespace(store=store), now=datetime.now(UTC), zone="")
    await host.app.db.kv_set(KV_KEY, brief_dict(build(items, now=datetime.now(UTC), zone="", lang="en")))


def ctx() -> Any:
    return SimpleNamespace(run_id="r1", wake="morning", now=datetime.now(UTC), budget=None, service=None)


async def test_a_default_installation_sends_nothing_outside_the_app(db: Database, store: AtlasStore) -> None:
    await planted(store)
    host = Host(db)
    assert (await scan(host))["shown"] == 4
    await brief_stored(host, store)
    assert (await host.assistant.publish_brief(ctx())).status == "done"
    assert host.outside() == [], "neither the bot nor a device heard of the suggestions or the brief"
    rows = await entries(db, "assistant")
    assert len(rows) == 5 and all(r["seen_at"] is None for r in rows), "all five are in the Inbox"


async def test_the_brief_reaches_telegram_only_when_chosen_and_never_names_a_sensitive_page(db: Database, store: AtlasStore) -> None:
    await planted(store)
    host = Host(db)
    host.config.atlas.brief_telegram = True
    await brief_stored(host, store)
    await host.assistant.publish_brief(ctx())
    ((text, buttons),) = host.front.sent
    assert "Просмотр квартиры" in text and "адвокат" not in text and "подробности" not in text and "тело страницы" not in text
    assert buttons == [] and host.push.sent == [], "Telegram carried it, so the phone buzzes once"
    assert (await host.assistant.publish_brief(ctx())).status == "idle", "once a day"


async def test_inside_quiet_hours_nothing_reaches_the_bot_while_today_shows_the_nudge(db: Database, store: AtlasStore) -> None:
    await planted(store)
    host = Host(db)
    now = datetime.now(UTC)
    host.config.notifications.quiet_hours = f"{(now - timedelta(hours=1)).hour:02d}:00-{(now + timedelta(hours=2)).hour:02d}:00"
    host.config.atlas.brief_telegram = True
    host.config.notifications.matrix["assistant"] = NotifyCells(push="on", desktop="off", telegram="on")
    assert (await scan(host))["shown"] == 4
    await brief_stored(host, store)
    await host.assistant.publish_brief(ctx())
    assert host.outside() == []
    assert len(await host.assistant.book.listing()) == 4, "Today lists them"


async def test_turned_on_a_suggestion_carries_three_buttons_and_a_sensitive_one_names_nothing(db: Database, store: AtlasStore) -> None:
    slugs = await planted(store)
    host = Host(db)
    host.config.notifications = NotificationsConfig(matrix={"assistant": NotifyCells(push="off", desktop="off", telegram="on")})
    await scan(host)
    texts = [text for text, _ in host.front.sent]
    assert len(texts) == 4
    assert all("адвокат" not in t.lower() and "дата" not in t for t in texts)
    assert sum("Atlas has a suggestion" in t for t in texts) == 2, "the sensitive date and the sensitive cluster"
    assert any("Просмотр квартиры" in t for t in texts)
    buttons = host.front.sent[0][1]
    assert [data.split(":")[2] for data, in [(b[1],) for b in buttons[0]]] == ["do", "later", "never"]
    entry_id = int(buttons[0][2][1].split(":")[1])
    resolution, view = await host.notifications.act(entry_id, "never", via="telegram")
    assert resolution == "Not about this again" and view["resolved"] == resolution
    assert len(await host.assistant.book.mutes()) == 1
    assert slugs["ordinary"]


async def test_the_jobs_run_on_the_background_lifes_wakes(db: Database, store: AtlasStore) -> None:
    import asyncio

    from daedalus.atlas.life import Life
    from daedalus.config import AtlasConfig

    await planted(store)
    host = Host(db)
    tasks: list[asyncio.Task[Any]] = []
    service = SimpleNamespace(store=store, config=AtlasConfig(), compiler=lambda: None,
                              in_background=lambda work, name: tasks.append(asyncio.create_task(work)))
    service.life = Life(service)
    host.assistant.register_jobs(service)
    assert {"nudge_scan", "brief_prepare", "brief_publish"} <= set(service.life.jobs)
    host.app.extensions["atlas"] = service
    for wake in ("dates", "night", "morning"):
        await service.life.run_now(wake)
        await asyncio.gather(*tasks)
    runs = {r["job"]: r["status"] for r in await db.fetchall("SELECT job, status FROM atlas_runs")}
    assert runs["nudge_scan"] == "done" and runs["brief_prepare"] == "done" and runs["brief_publish"] == "done", runs
    assert len(await host.assistant.book.listing()) == 3, "the day's budget of three"
    assert host.outside() == []


async def test_quiet_hours_hold_the_briefs_telegram_and_push_until_they_end_and_a_push_carries_no_text(db: Database, store: AtlasStore) -> None:
    """Quiet hours used to drop the brief's outside delivery for the day, and its push carried the brief's text
    past the lock screen. Now Today has it at once, its notification comes at the end of the quiet hours, and the
    push says only that the brief is ready while Telegram carries the outside text."""
    await planted(store)
    host = Host(db)
    # An hour of today whose quiet hours end the same day, and far from the hour the suite runs at: the
    # brief's delivery is asked with this "now", but the router that sends the push reads the real clock,
    # so with the quiet hours fixed around noon the push was held whenever the suite itself ran inside them.
    hour = 18 if 9 <= datetime.now(UTC).hour <= 14 else 12
    now = datetime.now(UTC).replace(hour=hour, minute=0)
    host.config.notifications.quiet_hours = f"{hour - 1}:00-{hour + 2}:00"
    host.config.atlas.brief_telegram = True
    host.config.atlas.brief_push = True
    await brief_stored(host, store)
    assert (await host.assistant.publish_brief(SimpleNamespace(**{**vars(ctx()), "now": now}))).status == "done"
    assert host.outside() == [], "nothing leaves inside quiet hours"
    assert not await host.assistant.deliver_owed_brief(now + timedelta(minutes=30)), "still quiet"
    assert await host.assistant.deliver_owed_brief(now + timedelta(hours=3)), "owed once the quiet hours end"
    ((text, _),) = host.front.sent
    assert "Просмотр квартиры" in text and "адвокат" not in text
    (pushed,) = host.push.sent
    assert pushed["body"] == "" and pushed["title"], "a push says the brief is ready; the text is in the app"
    assert not await host.assistant.deliver_owed_brief(now + timedelta(hours=4)), "owed once, delivered once"
    assert len(await entries(db, "assistant")) == 1, "one Inbox row for the brief"


async def test_titles_follow_the_operators_language_not_the_last_window(db: Database, store: AtlasStore) -> None:
    """A nudge scanned before any window reported came out in English on a Russian installation and stayed so."""
    host = Host(db)
    host.config.translation.operator_language = "ru"
    host.notifications.language = lambda: "en"  # type: ignore[method-assign]
    assert host.assistant.language() == "ru" and host.assistant.settings()["lang"] == "ru"
    await planted(store)
    await brief_stored(host, store)
    await host.assistant.publish_brief(ctx())
    (row,) = [r for r in await entries(db, "assistant") if r["kind"] == "atlas_brief"]
    assert row["title"] == render("atlas.brief.ready", "ru") != render("atlas.brief.ready", "en")


async def test_the_weekly_review_counts_the_week_by_code_and_stays_in_the_app(db: Database, store: AtlasStore) -> None:
    """The review kind and its job were named in the wakes and never built: the week passed unremarked."""
    from daedalus.atlas import review

    host = Host(db)
    assert (await host.assistant.weekly_review(ctx())).status == "idle", "an empty week posts nothing"
    assert await entries(db, "assistant") == []
    person = await store.create_node(title="Маша Иванова", kind="person")
    trip = await store.create_node(title="Поездка в Казань", kind="event", frontmatter={"thread": {"open": True, "what": "купить билеты", "since": "2026-11-01"}})
    await store.link_nodes(trip["slug"], person["slug"], "mentions", "едет с ней")
    await store.create_node(title="Анализы", kind="thought", sensitivity="sensitive")
    await store.journal_add({"action": "merged", "summary": "merged two pages"})
    result = await host.assistant.weekly_review(ctx())
    assert result.status == "done"
    made = await db.kv_get(review.KV_KEY)
    assert made["added"]["pages"] == 3 and made["settled"] == {"merged": 1}
    assert [t["what"] for t in made["threads"]] == ["купить билеты"] and made["people"][0]["title"] == "Маша Иванова"
    (row,) = await entries(db, "assistant")
    assert (row["kind"], row["body"]) == ("atlas_review", ""), "the words are on Today, not in the notification"
    assert host.outside() == [], "a default installation keeps the review in the app"
    assert review.current(made, now=datetime.now(UTC)) is not None
    assert review.current(made, now=datetime.now(UTC) + timedelta(days=8)) is None, "last week's review leaves Today"
