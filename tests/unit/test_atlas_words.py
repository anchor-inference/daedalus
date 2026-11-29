"""What the wiki says about itself is said in the operator's language: run summaries and journal entries as
sentences (never a statistics line), Russian plurals, readable dates as fallback titles, cluster names as short
topics, ``index.md`` with the vocabulary's labels, route refusals as stable codes, nudge counts as a field."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from daedalus.atlas import background, episodes, graph
from daedalus.atlas.markdown import render_index_md
from daedalus.atlas.model import RunContext
from daedalus.atlas.nudges import nudge_dict
from daedalus.atlas.words import day_title, period_title, plural, say
from daedalus.config import Settings
from daedalus.host.notify_text import render
from daedalus.stores.atlas import AtlasStore
from daedalus.stores.database import Database


@pytest.fixture
async def store(db: Database, settings: Settings) -> AtlasStore:
    return AtlasStore(db, settings.atlas_dir, index_interval=0.0)


def test_russian_plurals_and_counted_templates() -> None:
    forms = ["часть", "части", "частей"]
    assert [plural("ru", n, forms) for n in (1, 2, 5, 11, 21, 22, 112)] == ["часть", "части", "частей", "частей", "часть", "части", "частей"]
    assert say("ru", "journal.split", title="Всё", n=1) == "Разделил «Всё» на 1 часть", "never «1 частей»"
    assert say("en", "journal.split", title="All", n=1) == "Split «All» into 1 part"


def test_a_fallback_title_is_a_readable_date_never_an_iso_string() -> None:
    assert day_title(date(2024, 1, 1), "ru") == "1 января 2024"
    assert period_title("day", date(2024, 1, 1), "en") == "1 January 2024"
    assert period_title("month", date(2024, 3, 1), "ru") == "Март 2024"
    assert "2024-01-01" not in period_title("week", date(2024, 1, 1), "ru")


async def test_hygiene_says_a_sentence_in_his_language_not_its_statistics(store: AtlasStore) -> None:
    async def hygiene(_now: datetime) -> dict[str, Any]:
        return {"vectors": 7, "created": 5, "resolved": 0, "clusters": 4, "bridges": 2, "open_count": 464, "errors": []}

    service = SimpleNamespace(hygiene=hygiene, store=store)
    ctx = RunContext(run_id="r", wake="night", now=datetime.now(UTC), budget=None, service=service, lang="ru")  # type: ignore[arg-type]
    result = await background.hygiene(ctx)
    assert result.summary == "Проверил вики: 5 новых хвостов, 4 темы"
    assert "open_count" not in result.summary and "vectors" not in result.summary


async def test_an_episode_with_no_written_title_is_named_by_its_day_in_words(store: AtlasStore, db: Database) -> None:
    raw = await store.register_raw(b"x", "tg", "tg:1:1", "text/plain", "m.txt", ocr_json={"form": "text"}, extracted_text="Заметка дня")
    node = await episodes.seal(store, level="day", start=date(2024, 1, 1), end=date(2024, 1, 1), raws=[raw], written=None, run_id="", lang="ru")
    assert node["title"] == "1 января 2024"


async def test_a_settle_merge_is_journalled_as_a_sentence_with_titles(store: AtlasStore, db: Database) -> None:
    from daedalus.atlas.settle import Decision, _merge

    a = await store.create_node(title="Саша Тихонов", kind="person", actor="agent")
    b = await store.create_node(title="Александр Тихонов", kind="person", actor="agent")
    entry = await _merge(store, a["slug"], [a["slug"], b["slug"]], Decision("g", "merge", a["slug"], "", 0.95, "one person"), None, "ru")
    assert entry is not None and entry["summary"] == "Свёл «Александр Тихонов» в «Саша Тихонов»"
    assert b["slug"] not in entry["summary"]


def test_a_cluster_is_named_by_a_short_topic_never_a_url_or_a_whole_title() -> None:
    titles = [f"Ремонт ванной: заметка {n} о плитке и сантехнике" for n in range(1, 6)]
    assert graph.topic_name(titles, titles[0], "ru") == "Ремонт ванной"
    linked = ["Source: <https://wiki.example.org/wiki/Sourdough>", "Закваска на ржаной муке", "Закваска: кормление"]
    name = graph.topic_name(linked, linked[0], "ru")
    assert name == "Закваска" and "http" not in name and "Source" not in name
    assert graph.topic_name(["Source: <https://a.example/x>"], "Source: <https://a.example/x>", "ru") == "Разное"
    long = "Очень длинное название заметки про всё на свете сразу"
    assert len(graph.topic_name([long, "Другое"], long, "ru").split()) <= graph.TOPIC_WORDS


def test_the_index_is_written_in_his_language_with_the_vocabularys_labels() -> None:
    nodes = [{"slug": "a", "title": "Закваска", "kind": "concept", "sensitivity": "normal", "aliases": [], "cluster_id": ""},
             {"slug": "b", "title": "Паспорт", "kind": "document", "sensitivity": "sensitive", "aliases": ["документ"], "cluster_id": ""}]
    text = render_index_md(nodes, [], lang="ru", labels={"concept": {"label_ru": "понятие", "label_en": "concept"}})
    assert text.startswith("# Оглавление Атласа") and "2 страницы, 0 тем" in text
    assert "(понятие)" in text and "`concept`" not in text and "чувствительное" in text and "Atlas Index" not in text


def test_a_refusal_answers_a_code_the_app_words_not_an_internal_sentence() -> None:
    from daedalus.extensions.api_atlas import refused
    from daedalus.stores.atlas import AtlasConflict, AtlasNotFound

    missing = refused(AtlasNotFound("Atlas node not found: no-such-page"))
    assert missing.status_code == 404 and missing.detail["code"] == "atlas.not_found"
    assert refused(AtlasConflict("stale")).detail["code"] == "atlas.conflict"


def test_a_nudge_carries_its_count_as_a_field_not_in_its_title() -> None:
    from daedalus.atlas.model import Nudge

    pages = [{"slug": f"p{n}", "title": f"P{n}", "sensitivity": "normal"} for n in range(3)]
    title = render("atlas.nudge.synthesis", "ru", title="Ремонт", n=3)
    assert "(3)" not in title
    nudge = Nudge(id="n1", kind="synthesis", subject_key="s", title=title, body="", pages=pages, action={}, score=0.9, status="shown",
                  due_at="", created_at="")
    assert nudge_dict(nudge)["count"] == 3


def test_two_topics_of_one_name_are_told_apart() -> None:
    nodes = {}
    groups = []
    for c, word in enumerate(("плитка", "сантехника")):
        members = [f"c{c}p{n}" for n in range(3)]
        groups.append(members)
        for n, slug in enumerate(members):
            nodes[slug] = {"slug": slug, "title": f"Ремонт ванной: {word} {n}", "summary": "", "sensitivity": "normal"}
    named = graph.name_clusters(groups, graph.Graph(nodes=nodes, edges=[]), {}, lang="ru")
    assert {c["name"] for c in named} == {"Ремонт ванной", "Ремонт ванной сантехника"}


async def test_the_index_every_reader_gets_is_the_operators(store: AtlasStore) -> None:
    store.language = lambda: "ru"
    await store.create_node(title="Закваска", kind="concept")
    text = await store.read_index_md(include_sensitive=False)
    assert text.startswith("# Оглавление Атласа") and "`concept`" not in text


def test_topics_with_nothing_else_to_tell_them_apart_are_counted_from_two() -> None:
    nodes, groups = {}, []
    for c in range(3):
        members = [f"c{c}p{n}" for n in range(3)]
        groups.append(members)
        for n, slug in enumerate(members):
            nodes[slug] = {"slug": slug, "title": f"Ремонт ванной: заметка {n}", "summary": "", "sensitivity": "normal"}
    named = [c["name"] for c in graph.name_clusters(groups, graph.Graph(nodes=nodes, edges=[]), {}, lang="ru")]
    assert named == ["Ремонт ванной", "Ремонт ванной · 2", "Ремонт ванной · 3"]
