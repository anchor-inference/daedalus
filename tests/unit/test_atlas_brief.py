"""The morning brief, and the form of it that may leave the machine: nothing private, sensitive, of the profile,
of a page's body or of someone else's words may reach it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from daedalus.atlas.brief import build, gather, outside_brief
from daedalus.atlas.model import Brief
from daedalus.atlas.nudges import NudgeBook
from daedalus.config import Settings
from daedalus.stores.atlas import AtlasStore
from daedalus.stores.database import Database

NOW = datetime(2026, 11, 29, 6, 0, tzinfo=UTC)

SECRET = {
    "sensitive title": "Диагноз-ВРАЧ-ЛИЧНОЕ",
    "sensitive body": "анализы-ЦИФРЫ-777",
    "private title": "Письмо-БЫВШЕЙ-приватно",
    "profile title": "О-ВАС-ПРОФИЛЬ",
    "profile body": "живу-на-УЛИЦЕ-Садовой",
    "ordinary body": "текст-обычной-СТРАНИЦЫ-внутри",
    "someone's words": "Макс-СКАЗАЛ-встретимся-у-фонтана",
    "thread words": "узнать-ПРО-визу-до-пятницы",
    "sensitive reminder": "напомни-ПРО-таблетки",
    "pageless reminder": "позвонить-НОТАРИУСУ",
    "calendar title": "Встреча-с-АДВОКАТОМ",
    "memory line": "memory:rec-42",
}


@pytest.fixture
async def store(db: Database, settings: Settings) -> AtlasStore:
    return AtlasStore(db, settings.atlas_dir)


async def _date(db: Database, slug: str, on: str, what: str) -> None:
    await db.execute("INSERT INTO atlas_dates(id, node_slug, on_date, what, yearly, created_at) VALUES (?, ?, ?, ?, 0, ?)",
                     (f"d-{slug}-{on}", slug, on, what, NOW.isoformat()))


async def planted(store: AtlasStore) -> dict[str, str]:
    db = store.db
    tomorrow = (NOW + timedelta(days=1)).date().isoformat()
    later = (NOW + timedelta(days=3)).date().isoformat()
    ordinary = (await store.create_node(title="Просмотр квартиры на Ленина", kind="event", body_md=SECRET["ordinary body"]))["slug"]
    sensitive = (await store.create_node(title=SECRET["sensitive title"], kind="thought", body_md=SECRET["sensitive body"], sensitivity="sensitive"))["slug"]
    private = (await store.create_node(title=SECRET["private title"], kind="thought", sensitivity="private"))["slug"]
    profile = (await store.create_node(title=SECRET["profile title"], kind="thought", body_md=SECRET["profile body"]))["slug"]
    await db.execute("UPDATE atlas_nodes SET role = 'profile' WHERE slug = ?", (profile,))
    threaded = (await store.create_node(title="Виза в Грузию", kind="thought", body_md=SECRET["ordinary body"],
                                        frontmatter={"thread": {"open": True, "what": SECRET["thread words"], "since": "2026-10-01"}}))["slug"]
    for slug in (ordinary, sensitive, private, profile):
        await _date(db, slug, tomorrow if slug != private else later, SECRET["someone's words"] if slug == ordinary else f"дата {slug}")
    book = NudgeBook(db)
    await book.create_reminder(SECRET["sensitive reminder"], NOW + timedelta(hours=5), page={"slug": sensitive, "title": SECRET["sensitive title"]},
                               reminder_id=None, now=NOW)
    await book.create_reminder(SECRET["pageless reminder"], NOW + timedelta(hours=6), page=None, reminder_id=None, now=NOW)
    await book.create_reminder("купить цветы", NOW + timedelta(hours=7), page={"slug": ordinary, "title": "Просмотр квартиры на Ленина"},
                               reminder_id=None, now=NOW)
    return {"ordinary": ordinary, "sensitive": sensitive, "private": private, "profile": profile, "thread": threaded}


async def test_the_brief_inside_holds_everything_and_the_outside_form_none_of_the_secrets(store: AtlasStore) -> None:
    slugs = await planted(store)
    items = await gather(SimpleNamespace(store=store), now=NOW, zone="UTC")
    sections = sorted(i["section"] for i in items)
    assert sections.count("date") == 4 and sections.count("reminder") == 3 and sections.count("thread") == 1
    made = build(items, now=NOW, zone="UTC", lang="ru")
    assert SECRET["sensitive title"] in made.text_md or slugs["sensitive"] in made.text_md, "inside the mode the brief names everything"
    text = outside_brief(made, "ru")
    for name, secret in SECRET.items():
        assert secret not in text, f"the outside brief leaked the {name}: {text}"
    assert "Просмотр квартиры на Ленина" in text, "an ordinary page's title is what the outside brief says"
    assert "Виза в Грузию" in text
    assert "личные даты: 3" in text and "личные напоминания: 2" in text
    assert "29 ноя" in text


def test_the_outside_form_reads_items_not_the_inside_text() -> None:
    page = {"slug": "flat", "title": "Flat viewing", "sensitivity": "normal", "role": "", "archived": False}
    archived = {**page, "slug": "old", "title": "ARCHIVED-title", "archived": True}
    brief = Brief(date="2026-11-29", text_md=" ".join(SECRET.values()), prepared_at="", model="", cost_usd=0.0, items=[
        {"section": "date", "on": "2026-11-30", "what": SECRET["someone's words"], "yearly": False, "page": page},
        {"section": "date", "on": "2026-12-01", "what": "", "yearly": False, "page": archived},
        {"section": "event", "on": "2026-11-30", "title": SECRET["calendar title"], "source": "calendar"},
        {"section": "reminder", "at": "2026-11-29T15:00:00+00:00", "text": SECRET["pageless reminder"], "page": None},
        {"section": "thread", "what": SECRET["thread words"], "since": "2026-10-01", "page": {**page, "title": SECRET["sensitive title"], "sensitivity": "sensitive"}},
        {"section": "overnight", "counts": {"merged": 2, "filed": 5}},
    ])
    text = outside_brief(brief, "en")
    for name, secret in SECRET.items():
        assert secret not in text, f"the outside brief leaked the {name}: {text}"
    assert "ARCHIVED-title" not in text
    assert "Flat viewing" in text and "in the calendar and the planner: 1" in text and "private reminders: 1" in text
    assert "Overnight: changes in the wiki: 7" in text


def test_a_day_with_nothing_says_so() -> None:
    made = build([], now=NOW, zone="UTC", lang="en")
    assert "Nothing needs you today" in made.text_md and outside_brief(made, "en").endswith("Nothing needs you today")
