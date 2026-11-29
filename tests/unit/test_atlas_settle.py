"""The settle pass: pages filed in doubt or brought by an import, grouped, judged and applied by itself.

The planted groups are the ones a real import brings: one person under three names, notes on one topic in
two languages, two near-identical screenshots, and look-alikes that must not be merged (two people who
share a first name)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest

from daedalus.atlas import settle as atlas_settle
from daedalus.atlas.settle import SAME, Decision, UndoRefused, group_pages, settle, undo_entry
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


async def journal_rows(store: AtlasStore) -> list[dict[str, Any]]:
    rows = await store.db.fetchall("SELECT id, action, undo_json FROM atlas_journal ORDER BY at, id")
    return [dict(r) for r in rows]


async def test_settle_merges_only_when_sure_links_the_rest_and_journals_it(store: AtlasStore) -> None:
    plan = await planted(store)
    scope = [*plan["person"], *plan["shots"], *plan["look_alike"]]
    before = {s: (await store.get_node(s, include_sensitive=True))["version"] for s in plan["shots"]}  # type: ignore[index]
    await group_pages(store, scope)
    assert {s: (await store.get_node(s, include_sensitive=True))["version"] for s in plan["shots"]} == before, "grouping changes nothing"  # type: ignore[index]
    judge = Judge(plan["person"], plan["shots"])
    entries = await settle(store, judge, scope)
    survivor = sorted(plan["person"])[0]
    assert sorted(e["action"] for e in entries) == ["marked_same", "merged"]
    assert await store.get_node(survivor, include_sensitive=True) is not None
    assert [await store.get_node(s, include_sensitive=True) for s in plan["person"] if s != survivor] == [None, None]
    low, high = sorted(plan["shots"])
    assert await store.edge_exists(low, high, SAME), "in doubt they are linked as probably the same, not merged"
    assert None not in [await store.get_node(s, include_sensitive=True) for s in plan["look_alike"]]
    assert [r["id"] for r in await journal_rows(store)] == sorted(e["id"] for e in entries) or len(await journal_rows(store)) == 2
    second = Judge(plan["person"], plan["shots"])
    assert await settle(store, second, scope) == [], "a second pass changes nothing more"
    assert second.seen == [], "with nothing new since the last pass, no call is made at all"
    node = await store.get_node(plan["shots"][0], include_sensitive=True)
    await store.patch_node(plan["shots"][0], body_md="Тот же роутер, новый пароль", reason="the operator's edit", actor="operator",
                           expected_version=node["version"])  # type: ignore[index]
    third = Judge(plan["person"], plan["shots"])
    await settle(store, third, scope)
    assert len(third.seen) == 1 and {p["slug"] for g in third.seen[0] for p in g["pages"]} >= {plan["shots"][0]}, "a changed page is taken in again"


async def test_undo_of_a_merge_brings_both_pages_back_and_refuses_when_changed_since(store: AtlasStore) -> None:
    plan = await planted(store)
    entries = await settle(store, Judge(plan["person"], plan["shots"]), plan["person"])
    merge = next(e for e in entries if e["action"] == "merged")
    survivor = merge["undo"]["into"]
    node = await store.get_node(survivor, include_sensitive=True)
    await store.patch_node(survivor, body_md=node["body_md"] + "\nМоя правка", reason="the operator's edit", actor="operator",  # type: ignore[index]
                           expected_version=node["version"])  # type: ignore[index]
    with pytest.raises(UndoRefused) as refused:
        await undo_entry(store, merge)
    assert refused.value.later and refused.value.later[0]["slug"] == survivor, "the operator's later edit is named, not thrown away"
    await store.undo_node(survivor)
    reverted = await undo_entry(store, merge)
    assert set(reverted) == set(plan["person"])
    for slug in plan["person"]:
        assert await store.get_node(slug, include_sensitive=True) is not None, "every merged page is back"


async def test_undo_of_a_probably_same_link_removes_it(store: AtlasStore) -> None:
    plan = await planted(store)
    entries = await settle(store, Judge(plan["person"], plan["shots"]), plan["shots"])
    mark = next(e for e in entries if e["action"] == "marked_same")
    await undo_entry(store, mark)
    low, high = sorted(plan["shots"])
    assert not await store.edge_exists(low, high, SAME)


async def test_opposite_claims_are_never_merged_however_sure(store: AtlasStore) -> None:
    a = (await store.create_node(title="Правило про прод", kind="decision", summary="Always deploy on Friday"))["slug"]
    b = (await store.create_node(title="Правило про прод", kind="decision", summary="Never deploy on Friday"))["slug"]

    class Sure:
        async def judge(self, groups: Sequence[dict[str, Any]]) -> list[Decision]:
            return [Decision(g["id"], "merge", a, "", 0.99, "the same rule") for g in groups]

    entries = await settle(store, Sure(), [a, b])
    assert [e["action"] for e in entries] == ["marked_same"]
    assert await store.get_node(b, include_sensitive=True) is not None


async def test_a_pass_cut_off_after_its_first_batch_resumes_after_it(store: AtlasStore) -> None:
    pairs = []
    for n in range(4):
        pairs.append([(await store.create_node(title=f"Иван Сидоров {n}", kind="person", aliases=[f"Ваня Сидоров {n}"]))["slug"],
                      (await store.create_node(title=f"Ваня Сидоров {n}", kind="person"))["slug"]])
    scope = [s for pair in pairs for s in pair]
    seen: list[list[str]] = []

    class Cut:
        async def judge(self, groups: Sequence[dict[str, Any]]) -> list[Decision]:
            seen.append([g["id"] for g in groups])
            if len(seen) == 2:
                raise RuntimeError("the host stopped")
            return [Decision(g["id"], "leave", "", "", 0.9, "two") for g in groups]

    with pytest.raises(RuntimeError):
        await settle(store, Cut(), scope, batch=2)
    assert len(seen) == 2
    again: list[list[str]] = []

    class Rest:
        async def judge(self, groups: Sequence[dict[str, Any]]) -> list[Decision]:
            again.append([g["id"] for g in groups])
            return [Decision(g["id"], "leave", "", "", 0.9, "two") for g in groups]

    await settle(store, Rest(), scope, batch=2)
    assert [g for batch in again for g in batch] == seen[1], "the batch judged before the cut is not judged again"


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


async def test_a_merge_keeps_the_operators_own_page_and_its_title(store: AtlasStore) -> None:
    wiki = (await store.create_node(title="Иван Сидоров", kind="person", body_md="Из заметок."))["slug"]
    mine = (await store.create_node(title="Иван Сидоров", kind="person", body_md="Мой друг."))["slug"]
    node = await store.get_node(mine, include_sensitive=True)
    await store.patch_node(mine, title="Ваня Сидоров", aliases=["Иван Сидоров"], body_md="Мой друг, я сам написал.", reason="mine", actor="operator",
                           expected_version=node["version"])  # type: ignore[index]

    class Sure:
        async def judge(self, groups: Sequence[dict[str, Any]]) -> list[Decision]:
            return [Decision(g["id"], "merge", wiki, "Иван Сидоров (друг)", 0.97, "one person") for g in groups]

    entries = await settle(store, Sure(), [wiki, mine])
    assert entries and entries[0]["action"] == "merged" and entries[0]["undo"]["into"] == mine
    kept = await store.get_node(mine, include_sensitive=True)
    assert kept is not None and kept["title"] == "Ваня Сидоров" and kept["body_md"].startswith("Мой друг, я сам написал.")
    assert await store.get_node(wiki, include_sensitive=True) is None


def overgrown() -> str:
    sections = {"Ремонт кухни": "Плитка серая, Петрович, бюджет сорок тысяч. ", "Поездка в Казань": "Кремль, Кул-Шариф, поезд в пятницу. ",
                "Зал": "Присед 80×5, жим 60×5, тяга 100×5. "}
    return "Заметки, которые копились месяцами.\n\n" + "\n\n".join(f"## {h}\n\n{text * 120}" for h, text in sections.items())


class Splitter:
    def __init__(self, confidence: float = 0.95) -> None:
        self.confidence = confidence
        self.calls = 0

    async def __call__(self, messages: list[dict[str, str]]) -> str:
        assert messages[0]["content"] == atlas_settle.SPLIT_PROMPT
        self.calls += 1
        return json.dumps({"split": True, "confidence": self.confidence, "why": "три разные темы",
                           "parts": [{"title": "Ремонт кухни", "kind": "project", "summary": "Ремонт", "sections": ["Ремонт кухни"]},
                                     {"title": "Поездка в Казань", "kind": "event", "summary": "Казань", "sections": ["Поездка в Казань"]},
                                     {"title": "Тренировки", "kind": "thought", "summary": "Зал", "sections": ["Зал", "Нет такого раздела"]}]},
                          ensure_ascii=False)


async def test_a_page_that_grew_into_several_things_is_split_journalled_and_undone_as_one(store: AtlasStore) -> None:
    hub = await store.create_node(title="Всё подряд", kind="thought", body_md=overgrown(), actor="agent")
    ask = Splitter()
    entries = await atlas_settle.split_oversized(store, ask, run_id=None)
    assert ask.calls == 1 and len(entries) == 1 and entries[0]["action"] == "split"
    parts = entries[0]["undo"]["parts"]
    assert len(parts) == 3
    for slug in parts:
        node = await store.get_node(slug, include_sensitive=True)
        assert node is not None and node["parent_slug"] == hub["slug"] and len(node["body_md"]) > 1000
    cut = await store.get_node(hub["slug"], include_sensitive=True)
    assert "## Parts" in cut["body_md"] and len(cut["body_md"]) < 1000
    assert await atlas_settle.split_oversized(store, ask) == [] and ask.calls == 1, "nothing new: the hub is not asked about again"
    reverted = await undo_entry(store, entries[0])
    assert reverted[0] == hub["slug"]
    back = await store.get_node(hub["slug"], include_sensitive=True)
    assert back["body_md"] == overgrown(), "the hub reads as it did before the split"
    for slug in parts:
        assert (await store.get_node(slug, include_sensitive=True))["archived_at"], "every part is archived by the same undo"


async def test_a_split_is_made_only_when_sure_and_never_of_the_operators_own_page(store: AtlasStore) -> None:
    unsure = await store.create_node(title="Разное", kind="thought", body_md=overgrown(), actor="agent")
    ask = Splitter(confidence=0.6)
    assert await atlas_settle.split_oversized(store, ask) == [] and ask.calls == 1
    assert (await store.get_node(unsure["slug"], include_sensitive=True))["body_md"] == overgrown()
    mine = await store.create_node(title="Мой дневник", kind="thought", body_md=overgrown(), actor="operator")
    sure = Splitter()
    assert await atlas_settle.split_oversized(store, sure) == [] and sure.calls == 0, "what he wrote is never reshaped by the wiki"
    assert (await store.get_node(mine["slug"], include_sensitive=True))["body_md"] == overgrown()


async def test_undoing_a_split_refuses_when_a_part_changed_since(store: AtlasStore) -> None:
    await store.create_node(title="Всё подряд", kind="thought", body_md=overgrown(), actor="agent")
    entry = (await atlas_settle.split_oversized(store, Splitter()))[0]
    part = entry["undo"]["parts"][0]
    await store.patch_node(part, body_md="Переписано вручную", reason="edit", actor="operator")
    with pytest.raises(UndoRefused):
        await undo_entry(store, entry)
