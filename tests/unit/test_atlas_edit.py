"""The assistant strikes a mention out of pages instead of archiving them, changes a set in one call, takes its own
changes back, reads a source whole and runs a background pass when asked.

Asked to remove one mention, the assistant once archived eleven whole day and week pages, and the night's chronicle
then wrote those days again with the mention in them. These run the tools on the real service over an imported
October (``test_atlas_removal``'s world): the mention leaves the pages' words and the episodes' items, the pages
stay, every wake leaves it out, and one undo puts it all back.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
from protocore.contracts.tools import ToolContext

from daedalus.atlas import strike
from daedalus.extensions.atlas import AtlasService
from daedalus.stores.atlas import AtlasConflict, AtlasStore
from daedalus.stores.database import Database
from daedalus.tools import atlas as tools
from daedalus.tools import atlas_edit
from tests.support.atlas_life_fake import ScriptedAsk
from tests.unit.test_atlas_batch import build, imported, messages
from tests.unit.test_atlas_removal import episodes, every_wake

LINK = "example.org"


@pytest.fixture
async def store(db: Database, settings: Any) -> AtlasStore:
    async def publish(_event: str, _payload: dict[str, Any]) -> None:
        return None

    return AtlasStore(db, settings.atlas_dir, publish=publish, index_interval=0.0)


@pytest.fixture
async def lived(store: AtlasStore, db: Database) -> AsyncIterator[AtlasService]:
    ask = ScriptedAsk(db)
    service = build(store, ask)
    tasks: list[asyncio.Task[Any]] = []
    service.in_background = lambda work, name: tasks.append(asyncio.ensure_future(work))  # type: ignore[method-assign]
    service.tasks = tasks  # type: ignore[attr-defined]
    await imported(service, store, messages())
    await service.start()
    try:
        await asyncio.wait_for(service.drain(), 60)
        await every_wake(service, ("night",))
        yield service
    finally:
        await service.stop()


def _context(monkeypatch: pytest.MonkeyPatch, service: AtlasService, *, said: str = "") -> ToolContext:
    fake = SimpleNamespace(max_tool_output_chars=60_000, extra={"manager": SimpleNamespace(service_hooks={tools.HOOK: (lambda: service)})})
    monkeypatch.setattr("daedalus.tools._common.services_for", lambda _: fake)
    monkeypatch.setattr(tools, "services_for", lambda _: fake)

    async def words(_context: ToolContext) -> str:
        return said

    monkeypatch.setattr(atlas_edit, "_said", words)
    return ToolContext(tenant_id="operator", run_id="run", session_id="atlas-chat", metadata={"tool_call_id": "call-1"})


async def _call(tool: Any, context: ToolContext, **args: Any) -> Any:
    return await tool().invoke(context, args)


async def _holding(store: AtlasStore, needle: str) -> list[str]:
    """Live pages whose words or sealed quotes hold ``needle``."""
    return [p["slug"] for p in await strike.find(store, needle, limit=500)]


async def test_a_mention_across_pages_waits_on_one_card_and_leaves_the_pages_and_the_episodes_for_good(
        lived: AtlasService, store: AtlasStore, monkeypatch: pytest.MonkeyPatch) -> None:
    service = lived
    live_before = [e["slug"] for e in await episodes(store)]
    holding = await _holding(store, LINK)
    assert len(holding) >= 3, holding
    context = _context(monkeypatch, service, said="убери упоминание этой статьи")
    listed = await _call(atlas_edit.wiki_strike, context, what="ссылка на статью", match=LINK)
    assert not listed.is_error and f"{len(holding)} page(s) hold it" in listed.content
    proposed = await _call(atlas_edit.wiki_strike, context, what="ссылка на статью", match=LINK, drop_lines=True)
    assert "waiting for the operator's press" in proposed.content, proposed.content
    card = (await strike.pending(store, "atlas-chat"))[0]
    assert sorted(p["slug"] for p in card["pages"]) == sorted(holding) and card["messages"] >= 1
    assert await _holding(store, LINK) == holding, "nothing is struck before the press"

    done = await strike.answer(service, card["id"], "strike", lang="ru")
    assert done["status"] == "done" and done["result"]["pages"] == len(holding)
    with pytest.raises(AtlasConflict):
        await strike.answer(service, card["id"], "cancel")
    assert await _holding(store, LINK) == [], "no page's words and no episode's quotes hold the mention"
    assert [e["slug"] for e in await episodes(store)] == live_before, "not one page was archived to strike a line"

    await every_wake(service)
    assert await _holding(store, LINK) == [], "no wake seals the struck message again"
    assert [e["slug"] for e in await episodes(store)] == live_before

    entry = next(e for e in (await store.journal(limit=20))["entries"] if e["action"] == "struck")
    assert entry["summary"].startswith("Вычеркнул «ссылка на статью»")
    undone = await _call(atlas_edit.wiki_undo, context, entries=[entry["id"]])
    assert "undone:" in undone.content, undone.content
    assert sorted(await _holding(store, LINK)) == sorted(holding), "one undo brings the words and the episode items back"


async def test_a_strike_on_one_page_on_his_word_is_written_at_once_and_an_unasked_one_waits(
        lived: AtlasService, store: AtlasStore, monkeypatch: pytest.MonkeyPatch) -> None:
    service = lived
    page = await store.create_node(title="Кухня", kind="project", body_md="Плитку выбрали.\nМастер — Иван, телефон у Макса.\nСрок — декабрь.",
                                   actor="operator", reason="test")
    edit = {"slug": page["slug"], "old": "Мастер — Иван, телефон у Макса.", "new": "Мастер найден."}
    unasked = await _call(atlas_edit.wiki_strike, _context(monkeypatch, service, said=""), what="Иван", edits=[edit])
    assert "waiting for the operator's press" in unasked.content, "a turn the operator did not start never strikes by itself"
    written = await _call(atlas_edit.wiki_strike, _context(monkeypatch, service, said="убери Ивана из кухни"), what="Иван", edits=[edit])
    assert "struck from 1 page" in written.content, written.content
    node = await store.get_node(page["slug"], include_sensitive=True)
    assert node["body_md"] == "Плитку выбрали.\nМастер найден.\nСрок — декабрь." and node["archived_at"] is None
    wrong = await _call(atlas_edit.wiki_strike, _context(monkeypatch, service, said="x"), what="x", edits=[{"slug": page["slug"], "old": "нет такого", "new": ""}])
    assert wrong.is_error and "not on the page" in wrong.content


async def _sensitivity(store: AtlasStore, slugs: list[str]) -> set[str]:
    return {(await store.get_node(s, include_sensitive=True))["sensitivity"] for s in slugs}


async def test_a_set_changes_in_one_call_and_comes_back_in_one_undo(lived: AtlasService, store: AtlasStore, monkeypatch: pytest.MonkeyPatch) -> None:
    service = lived
    context = _context(monkeypatch, service)
    days = [e["slug"] for e in await episodes(store) if e["level"] == "day"]
    hub = await store.create_node(title="Октябрь", kind="topic", body_md="месяц", actor="operator", reason="test")
    moved = await _call(atlas_edit.wiki_bulk, context, op="link", value=hub["slug"], slugs=days, why="дни октября", reason="собрать октябрь")
    assert f"link on {len(days)} page(s)" in moved.content, moved.content
    raised = await _call(atlas_edit.wiki_bulk, context, op="sensitivity", value="private", role="episode", period_from="2026-10-01",
                         period_to="2026-10-31", reason="личное")
    assert not raised.is_error and await _sensitivity(store, days) == {"private"}
    lowered = await _call(atlas_edit.wiki_bulk, context, op="sensitivity", value="normal", slugs=days[:1], reason="обратно")
    assert "operator_confirmed" in lowered.content, "lowering a page's shield needs the operator's own word"
    listing = await _call(atlas_edit.wiki_undo, context)
    assert "changed" in listing.content
    entries = [e for e in (await store.journal(limit=10))["entries"] if e["action"] == "changed"]
    await _call(atlas_edit.wiki_undo, context, entries=[e["id"] for e in entries])
    assert await _sensitivity(store, days) == {"normal"}
    assert not await store.db.fetchall("SELECT 1 FROM atlas_edges WHERE to_slug = ?", (hub["slug"],))


async def test_a_long_source_is_read_whole_in_pages(lived: AtlasService, store: AtlasStore, monkeypatch: pytest.MonkeyPatch) -> None:
    service = lived
    long = ("Абзац про поездку. " * 1000).encode("utf-8")
    raw = await store.register_raw(long, "drop", "", "text/plain", "note.txt", extracted_text=long.decode("utf-8"))
    context = _context(monkeypatch, service)
    first = await _call(atlas_edit.raw_read, context, raw_id=raw.id)
    assert f"offset={atlas_edit.RAW_PAGE_CHARS}" in first.content and "outside text" in first.content.lower()
    last = await _call(atlas_edit.raw_read, context, raw_id=raw.id, offset=16_000)
    assert "more characters" not in last.content


async def test_a_pass_runs_on_his_word_and_says_what_it_did(lived: AtlasService, store: AtlasStore, monkeypatch: pytest.MonkeyPatch) -> None:
    service = lived
    context = _context(monkeypatch, service)
    result = await _call(atlas_edit.life_run, context, job="hygiene")
    assert not result.is_error and result.content.startswith("hygiene: "), result.content
    row = await store.db.fetchone("SELECT status FROM atlas_runs WHERE wake = 'asked' AND job = 'hygiene'")
    assert row is not None and row["status"] != "running", "its own run row, finished when the tool answered"
    wrong = await _call(atlas_edit.life_run, context, job="everything")
    assert wrong.is_error


async def test_a_long_page_is_read_in_parts_and_list_lines_stay_short(lived: AtlasService, store: AtlasStore, monkeypatch: pytest.MonkeyPatch) -> None:
    service = lived
    page = await store.create_node(title="Длинная страница", kind="topic", summary="Очень длинное описание. " * 30, body_md="Строка текста. " * 2000,
                                   actor="operator", reason="test")
    context = _context(monkeypatch, service)
    first = await _call(tools.wiki_read, context, slug=page["slug"])
    assert f"offset={tools.READ_BODY_CHARS}" in first.content and len(first.content) < tools.READ_BODY_CHARS + 3000
    found = await _call(tools.wiki_search, context, query="Длинная страница")
    line = next(line for line in found.content.splitlines() if page["slug"] in line)
    assert len(line) < tools.LINE_SUMMARY_CHARS + 120, "a list line carries the start of the summary, not all of it"


def test_the_assistants_old_results_are_cut_in_small_batches_near_the_end() -> None:
    from daedalus.config import RuntimeConfig
    from daedalus.host.engine_factory import ATLAS_RESULTS, _for_role, runtime_constants

    rc = runtime_constants(RuntimeConfig(), context_window=128_000, max_output_tokens=8_000, thinking=False)
    atlas = _for_role("atlas", rc)
    assert {key: getattr(atlas, key) for key in ATLAS_RESULTS} == ATLAS_RESULTS
    assert _for_role("agent", rc) is rc, "every other role keeps the whole-view rule"


def test_dropping_a_quoted_line_takes_its_attribution_and_shows_the_line_itself() -> None:
    body = "Вечер.\n> Смотрел стрим https://twitch.tv/x\n> — 2026-11-18\nЛампа.\n"
    drops = strike.line_drops(body, "twitch.tv/x")
    assert drops == [("> Смотрел стрим https://twitch.tv/x\n> — 2026-11-18\n", "")]
    assert body.replace(*drops[0]) == "Вечер.\nЛампа.\n"
    before, after = strike._changed_lines("а\nб twitch\nв\n", "б twitch\n", "")
    assert (before, after) == ("б twitch", ""), "the card shows the struck line, not the one under it"


async def test_a_page_moved_after_the_plan_is_still_struck_and_one_rewritten_is_left(lived: AtlasService, store: AtlasStore) -> None:
    service = lived
    moved = await store.create_node(title="Вечер", kind="topic", body_md="Ужин.\n- стрим twitch.tv/z\nПрогулка.", actor="agent", reason="test")
    edited = await store.create_node(title="Ноябрь", kind="topic", body_md="Работа.\n- стрим twitch.tv/z\n", actor="agent", reason="test")
    hub = await store.create_node(title="Неделя", kind="topic", body_md="неделя", actor="agent", reason="test")
    pages = await strike.plan(store, {moved["slug"]: strike.line_drops(moved["body_md"], "twitch.tv/z"),
                                      edited["slug"]: strike.line_drops(edited["body_md"], "twitch.tv/z")})
    made = await strike.propose(store, pages, what="стрим", session_id="s")
    # Between the card and the press: the night puts one page under its week, the operator rewrites the other's line.
    await store.reshape_node(moved["slug"], "move", actor="agent", reason="part of the week", parent=hub["slug"])
    await store.patch_node(edited["slug"], body_md="Работа.\n- стрим twitch.tv/z в субботу\n", reason="his edit", actor="operator")
    done = await strike.answer(service, made["id"], "strike", lang="ru")
    assert done["result"]["pages"] == 1 and done["result"]["skipped"] == 1
    assert (await store.get_node(moved["slug"], include_sensitive=True))["body_md"] == "Ужин.\nПрогулка."
    assert "в субботу" in (await store.get_node(edited["slug"], include_sensitive=True))["body_md"], "his newer words are not written over"
