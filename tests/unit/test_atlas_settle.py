"""The settle pass: pages filed in doubt or brought by an import, grouped, judged and applied by itself.

The planted groups are the ones a real import brings: one person under three names, notes on one topic in
two languages, two near-identical screenshots, and look-alikes that must not be merged (two people who
share a first name)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from daedalus.atlas import settle as atlas_settle
from daedalus.atlas.settle import Decision, group_pages, journal, settle
from daedalus.config import Settings
from daedalus.stores.atlas import AtlasStore
from daedalus.stores.database import Database


@pytest.fixture
async def store(db: Database, settings: Settings) -> AtlasStore:
    return AtlasStore(db, settings.atlas_dir)


async def planted(store: AtlasStore) -> dict[str, list[str]]:
    person = [
        (await store.create_node(title="Александр Тихонов", kind="person", aliases=["Саша Тихонов"]))["slug"],
        (await store.create_node(title="Саша Тихонов", kind="person", body_md="Друг с работы"))["slug"],
        (await store.create_node(title="Aleksandr Tikhonov", kind="person", aliases=["Александр Тихонов"]))["slug"],
    ]
    raw = await store.register_raw(b"\x89PNG screenshot", "tg", "tg:1:7", "image/png", "screen.png")
    shots = [
        (await store.create_node(title="Скриншот настроек роутера", kind="image", raw_refs=[raw.path]))["slug"],
        (await store.create_node(title="Скриншот настроек роутера (2)", kind="image", raw_refs=[raw.path]))["slug"],
    ]
    look_alike = [
        (await store.create_node(title="Макс Петров", kind="person", aliases=["Макс"]))["slug"],
        (await store.create_node(title="Макс Иванов", kind="person", aliases=["Макс"]))["slug"],
    ]
    for n in range(40):
        await store.create_node(title=f"Заметка о ремонте кухни номер {n}", kind="thought")
    return {"person": person, "shots": shots, "look_alike": look_alike}


class Judge:
    """Merges the person, marks the screenshots as probably the same, and would merge anything else it is shown."""

    def __init__(self, person: Sequence[str], shots: Sequence[str]) -> None:
        self.person = set(person)
        self.shots = set(shots)
        self.seen: list[list[dict[str, Any]]] = []

    async def judge(self, groups: Sequence[dict[str, Any]]) -> list[Decision]:
        self.seen.append(list(groups))
        out = []
        for group in groups:
            slugs = {p["slug"] for p in group["pages"]}
            if slugs & self.person:
                out.append(Decision(group["id"], "merge", sorted(self.person)[0], "Александр Тихонов", 0.95, "one person under three names"))
            elif slugs & self.shots:
                out.append(Decision(group["id"], "same", "", "", 0.7, "the same screenshot twice"))
            else:
                out.append(Decision(group["id"], "merge", "", "", 0.99, "the judge would merge this"))
        return out


async def test_groups_are_groups_stable_and_leave_look_alikes_apart(store: AtlasStore) -> None:
    plan = await planted(store)
    scope = [*plan["person"], *plan["shots"], *plan["look_alike"]]
    first = await group_pages(store, scope)
    again = await group_pages(store, scope)
    assert [(g.id, g.members) for g in first] == [(g.id, g.members) for g in again], "the plan is the same on a second run"
    members = [set(g.members) for g in first]
    assert set(plan["person"]) in members, "three names of one person are one group, not pairs"
    assert set(plan["shots"]) in members
    assert not any(set(plan["look_alike"]) <= m for m in members), "two people who share a first name are not grouped"
    assert sum(len(g.members) for g in first) == len({s for g in first for s in g.members}), "a page is in one group only"


async def test_settle_merges_only_when_sure_marks_the_rest_and_journals_it(store: AtlasStore) -> None:
    plan = await planted(store)
    before = {s: (await store.get_node(s, include_sensitive=True))["version"] for s in plan["shots"]}  # type: ignore[index]
    scope = [*plan["person"], *plan["shots"], *plan["look_alike"]]
    await group_pages(store, scope)
    assert {s: (await store.get_node(s, include_sensitive=True))["version"] for s in plan["shots"]} == before, "grouping changes nothing"  # type: ignore[index]
    judge = Judge(plan["person"], plan["shots"])
    entries = await settle(store, judge, scope)
    survivor = sorted(plan["person"])[0]
    assert [e["action"] for e in entries] == ["merged", "marked_same"] or sorted(e["action"] for e in entries) == ["marked_same", "merged"]
    assert await store.get_node(survivor, include_sensitive=True) is not None
    assert [await store.get_node(s, include_sensitive=True) for s in plan["person"] if s != survivor] == [None, None]
    for slug in plan["shots"]:
        node = await store.get_node(slug, include_sensitive=True)
        assert node is not None and node["frontmatter"]["settled"] is False
        others = {s for s in plan["shots"] if s != slug}
        linked = {e["to_slug"] if e["from_slug"] == slug else e["from_slug"] for e in [*await store.edges_touching(slug, include_sensitive=True)][0] + (await store.edges_touching(slug, include_sensitive=True))[1] if e["relation"] == "probably_same"}
        assert linked == others, "in doubt they are linked as probably the same, not merged"
    assert None not in [await store.get_node(s, include_sensitive=True) for s in plan["look_alike"]]
    assert await journal(store) == entries
    second = Judge(plan["person"], plan["shots"])
    assert await settle(store, second, scope) == [], "a second pass changes nothing more"
    assert second.seen == [], "with nothing new since the last pass, no call is made at all"
    node = await store.get_node(plan["shots"][0], include_sensitive=True)
    await store.patch_node(plan["shots"][0], body_md="Тот же роутер, новый пароль", reason="the operator's edit", actor="operator",
                           expected_version=node["version"])  # type: ignore[index]
    third = Judge(plan["person"], plan["shots"])
    await settle(store, third, scope)
    assert len(third.seen) == 1 and {p["slug"] for g in third.seen[0] for p in g["pages"]} >= {plan["shots"][0]}, "a changed page is taken in again"


async def test_a_merge_under_the_bar_is_only_a_mark(store: AtlasStore) -> None:
    plan = await planted(store)

    class Unsure:
        async def judge(self, groups: Sequence[dict[str, Any]]) -> list[Decision]:
            return [Decision(g["id"], "merge", "", "", 0.6, "maybe") for g in groups]

    await settle(store, Unsure(), plan["person"])
    assert None not in [await store.get_node(s, include_sensitive=True) for s in plan["person"]], "nothing merged below the bar"
    assert atlas_settle.MERGE_ABOVE == 0.9


async def test_a_held_spend_cap_stops_the_pass_before_its_call(store: AtlasStore) -> None:
    plan = await planted(store)
    judge = Judge(plan["person"], plan["shots"])

    async def held() -> bool:
        return False

    assert await settle(store, judge, plan["person"], before_call=held) == [] and judge.seen == []
