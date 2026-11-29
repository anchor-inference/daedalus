"""The profile job: the chats' memory about the operator and people read only when it changed, never written
back, turned into dated and sourced lines appended to the profile; the operator's own lines left as he wrote them."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from daedalus.atlas import profile, spend
from daedalus.atlas.budget import Budget
from daedalus.atlas.model import RunContext
from daedalus.config import AtlasConfig, Settings
from daedalus.stores.atlas import AtlasStore
from daedalus.stores.database import Database
from tests.support.atlas_life_fake import ScriptedAsk

CHEAP = spend.Choice("fake", "Fake", "fake-model", "fake", "metered", 0.5, "setting")


@dataclass
class Record:
    id: str
    text: str
    kind: str = "fact"
    version: int = 1
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class Entry:
    id: str


class Memory:
    """The memory entries as the profile job reads them; any write would be a test failure."""

    def __init__(self) -> None:
        self.records: dict[str, list[Record]] = {
            "you/profile": [Record("r1", "Живёт в Екатеринбурге, работает из дома")],
            "you/preferences": [Record("r2", "любит короткие ответы без вступлений")],
            "topic/people": [Record("r3", "Друг: Макс Петров, коллега по прошлой работе")],
            "topic/recent-work": [Record("r9", "Чинил сборку проекта")],
        }

    async def by_slug(self, section: str, slug: str) -> Entry | None:
        return Entry(f"{section}/{slug}") if f"{section}/{slug}" in self.records else None

    def records_of(self, entry_id: str) -> list[Record]:
        return list(self.records.get(entry_id, []))

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"the profile job reached for memory.{name}; it only reads")


@pytest.fixture
async def store(db: Database, settings: Settings) -> AtlasStore:
    async def publish(_event: str, _payload: dict[str, Any]) -> None:
        return None

    return AtlasStore(db, settings.atlas_dir, publish=publish, index_interval=0.0)


def context(store: AtlasStore, ask: ScriptedAsk, memory: Memory, *, paused: bool = False) -> RunContext:
    atlas = AtlasConfig()
    service = SimpleNamespace(store=store, timezone=UTC, background_ask=lambda: ask, config=atlas, memory=lambda: memory,
                              memory_paused=lambda: paused)
    return RunContext(run_id=None, wake="night", now=datetime.now(UTC), budget=Budget(store.db, lambda: atlas, lambda: CHEAP), service=service)  # type: ignore[arg-type]


async def test_memory_about_the_operator_and_people_becomes_sourced_profile_lines_once(store: AtlasStore, db: Database) -> None:
    memory, ask = Memory(), ScriptedAsk(db)
    result = await profile.refresh(context(store, ask, memory))
    assert result.status == "done" and ask.calls["atlas.life.profile"] == 1
    sent = ask.prompts[-1][1]
    assert "Чинил сборку" not in sent, "only the records about him and about people are read"
    pages = {r["kind"]: dict(r) for r in await store.db.fetchall("SELECT slug, kind, body_md, parent_slug, role FROM atlas_nodes WHERE role = 'profile'")}
    root = next(p for p in pages.values() if p["parent_slug"] is None)
    assert "Екатеринбурге" in root["body_md"] and "(memory:r1)" in root["body_md"]
    assert "короткие ответы" in pages["preferences"]["body_md"] and pages["preferences"]["parent_slug"] == root["slug"]
    person = await store.db.fetchone("SELECT body_md FROM atlas_nodes WHERE title = 'Макс Петров' AND kind = 'person'")
    assert person is not None and "(memory:r3)" in person["body_md"]
    again = await profile.refresh(context(store, ask, memory))
    assert again.status == "idle" and ask.calls["atlas.life.profile"] == 1, "a quiet memory costs nothing"
    assert (await profile.refresh(context(store, ask, memory, paused=True))).status == "idle"


async def test_the_operators_own_lines_are_kept_as_he_wrote_them(store: AtlasStore, db: Database) -> None:
    memory, ask = Memory(), ScriptedAsk(db)
    await profile.refresh(context(store, ask, memory))
    root = await store.db.fetchone("SELECT slug FROM atlas_nodes WHERE role = 'profile' AND parent_slug IS NULL")
    node = await store.get_node(root["slug"], include_sensitive=True)  # type: ignore[index]
    mine = "Я сам: не звонить до десяти утра.\n"
    edited = await store.patch_node(node["slug"], body_md=mine + node["body_md"], reason="my edit", actor="operator",  # type: ignore[index]
                                    expected_version=node["version"])  # type: ignore[index]
    memory.records["you/profile"].append(Record("r4", "Бегает по утрам в парке"))
    await profile.refresh(context(store, ask, memory))
    after = await store.get_node(edited["slug"], include_sensitive=True)
    assert after is not None and after["body_md"].startswith(mine), "his words stay first and untouched"
    assert "Бегает по утрам" in after["body_md"] and after["body_md"].count("Екатеринбурге") == 1


async def test_the_maps_are_written_by_code_keep_the_operators_words_and_wait_for_ten_changes(store: AtlasStore, db: Database) -> None:
    from daedalus.atlas import mapwriter

    for n in range(12):
        await store.create_node(title=f"Заметка про ремонт {n}", kind="thought", body_md="Плитка.")
    ask = ScriptedAsk(db)
    first = await mapwriter.refresh(context(store, ask, Memory()))
    assert first.status == "done" and sum(ask.calls.values()) == 0, "the maps cost no call"
    overview = await store.db.fetchone("SELECT slug FROM atlas_nodes WHERE role = 'overview'")
    filing = await store.db.fetchone("SELECT slug, body_md FROM atlas_nodes WHERE role = 'filing'")
    assert overview is not None and filing is not None and "schema.md is his and wins" in filing["body_md"]
    node = await store.get_node(overview["slug"], include_sensitive=True)
    mine = "Мои заметки о том, где что лежит.\n\n"
    await store.patch_node(node["slug"], body_md=mine + node["body_md"], reason="my words", actor="operator", expected_version=node["version"])  # type: ignore[index]
    assert (await mapwriter.refresh(context(store, ask, Memory()))).status == "idle", "fewer than ten pages changed"
    for n in range(10):
        await store.create_node(title=f"Ещё заметка {n}", kind="thought")
    assert (await mapwriter.refresh(context(store, ask, Memory()))).status == "done"
    after = await store.get_node(overview["slug"], include_sensitive=True)
    assert after is not None and after["body_md"].startswith(mine) and after["body_md"].count(mapwriter.START) == 1
    assert "22 thought pages" in after["body_md"]


async def test_new_words_are_reviewed_once_and_nothing_new_costs_nothing(store: AtlasStore, db: Database) -> None:
    from daedalus.atlas import background

    await store.create_node(title="Борщ бабушки", kind="recipe", body_md="Свёкла.")
    ask = ScriptedAsk(db)
    ctx = context(store, ask, Memory())
    first = await background.vocabulary_review(ctx)
    assert first.status == "done" and ask.calls["atlas.life.vocab"] == 1
    assert [w["status"] for w in await store.vocabulary("kind") if w["word"] == "recipe"] != ["new"]
    again = await background.vocabulary_review(ctx)
    assert again.status == "idle" and ask.calls["atlas.life.vocab"] == 1
