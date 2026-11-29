"""The assistant's reads beyond its wiki: the chats' memory read and never written, the profile page, the chats.

The memory is a real manager's, filled the way ordinary chats fill it; the assertion that matters most is the
one after each read: memory is exactly as it was, down to the records' use counts.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from protocore.contracts.memory import MemoryScope
from protocore.contracts.tools import ToolContext

from daedalus.atlas import memory_read
from daedalus.config import Settings
from daedalus.host.session_runner import TENANT
from daedalus.stores.database import Database
from tests.unit.test_atlas_archivist import _service
from tests.unit.test_tool_surface import _manager


def _context(monkeypatch: pytest.MonkeyPatch, manager: Any) -> ToolContext:
    fake = SimpleNamespace(max_tool_output_chars=60_000, extra={"manager": manager})
    monkeypatch.setattr(memory_read, "services_for", lambda _: fake)
    return ToolContext(tenant_id="operator", run_id="run", session_id="atlas", metadata={"tool_call_id": "call-1"})


async def _call(tool: Any, context: ToolContext, **args: Any) -> Any:
    return await tool().invoke(context, args)


def _snapshot(manager: Any) -> list[tuple[str, int, str, str]]:
    return sorted((r.id, r.version, r.text, repr(sorted((r.metadata or {}).items()))) for r in manager.memory.records(TENANT))


async def test_a_lookup_finds_global_and_project_notes_marked_with_their_origin_and_writes_nothing(
        settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = await _manager(settings, db)
    try:
        project = await manager.projects.create("Ремонт кухни")
        await manager.memory_entries.remember(MemoryScope.global_, "", "Оператор пьёт чай без сахара, кофе не любит", kind="preference",
                                              metadata={"topics": []}, origin="operator")
        await manager.memory_entries.remember(MemoryScope.project, project.id, "Плитку для кухни берём в Леруа, серая 30×60", kind="fact",
                                              metadata={"topics": []}, origin="remember", session_id="chat-1")
        for index in range(40):
            await manager.memory_entries.remember(MemoryScope.global_, "", f"Заметка номер {index} о разном и ни о чём", kind="fact",
                                                  metadata={"topics": []}, origin="remember", session_id="chat-1")
        before = _snapshot(manager)
        context = _context(monkeypatch, manager)
        tea = await _call(memory_read.memory_lookup, context, query="чай сахар")
        assert not tea.is_error, tea.content
        assert "<memory-data>" in tea.content and "чай без сахара" in tea.content
        line = next(line for line in tea.content.splitlines() if "чай без сахара" in line)
        assert line.startswith("[memory:") and " · global · " in line, line
        tiles = await _call(memory_read.memory_lookup, context, query="Леруа плитку", scope="project", project="Ремонт кухни")
        assert not tiles.is_error and "Леруа" in tiles.content and f"project {project.id}" in tiles.content
        everywhere = await _call(memory_read.memory_lookup, context, query="Леруа")
        assert "Леруа" in everywhere.content
        assert _snapshot(manager) == before, "a lookup must leave memory exactly as ordinary chats had it"
        manager.config = manager.config.model_copy(update={"memory": manager.config.memory.model_copy(update={"paused": True})})
        paused = await _call(memory_read.memory_lookup, context, query="чай")
        assert paused.is_error and "paused" in paused.content
    finally:
        await manager.close()


async def test_reading_chats_is_refused_while_the_setting_is_off(settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = await _manager(settings, db)
    try:
        refused = await _call(memory_read.chat_lookup, _context(monkeypatch, manager), query="отпуск")
        assert refused.is_error and "off" in refused.content
    finally:
        await manager.close()


async def test_a_profile_note_starts_the_page_inside_atlas_and_later_notes_only_add(db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from daedalus.tools import atlas as tools

    service, _ = await _service(db, settings, pages=5)
    manager = SimpleNamespace(service_hooks={tools.HOOK: (lambda: service)}, db=db)
    context = _context(monkeypatch, manager)
    empty = await _call(memory_read.profile, context, action="read")
    assert not empty.is_error and "no profile page yet" in empty.content
    first = await _call(memory_read.profile, context, action="note", section="wishes", text="Хочет выучить японский к весне")
    assert not first.is_error, first.content
    page = await memory_read.profile_page(service)
    assert page is not None and page["role"] == "profile" and page["sensitivity"] != "normal"
    second = await _call(memory_read.profile, context, action="note", section="wishes", text="Мечтает о собаке", raw_ref="memory:abc")
    assert not second.is_error, second.content
    page = await memory_read.profile_page(service)
    assert page is not None
    assert "японский" in page["body_md"] and "собаке" in page["body_md"] and "(source: memory:abc)" in page["body_md"]
    read = await _call(memory_read.profile, context, action="read", section="wishes")
    assert "японский" in read.content


def test_a_note_lands_at_the_end_of_its_section_and_makes_one_when_missing() -> None:
    body = "# About you\n\n## Wishes\n\n- one\n\n## Routine\n\n- up at seven\n"
    added = memory_read.noted(body, "wishes", "- two")
    assert added.index("- two") < added.index("## Routine") and added.index("- one") < added.index("- two")
    made = memory_read.noted(body, "preferences", "- tea")
    assert made.rstrip().endswith("## Preferences\n\n- tea")
