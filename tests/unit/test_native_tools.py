"""Daedalus's tools for a native client: which ones it is given, and how one of its calls is run.

A call from a client goes through the session's own policy, hooks and redaction, with no core loop
running, and where the policy asks it waits on the card instead of ending the turn.
"""

from __future__ import annotations

import asyncio
import base64
from typing import Any

import pytest
from protocore.contracts.tools import ToolContext
from protocore.contracts.types import ToolResult, ToolResultImage
from protocore.tools.decorator import tool

from daedalus.config import PolicyRuleConfig, Settings
from daedalus.host.session_runner import SessionManager
from daedalus.native.approvals import HeldCalls, policy_call, question_payload
from daedalus.native.contract import NativeApproval, NativeToolCall
from daedalus.native.tools import (
    CALL_TOOL,
    CLIENT_OWN_TOOLS,
    SEARCH_TOOL,
    NativeToolHost,
    catalogue,
    search,
    trimmed,
)
from daedalus.stores.database import Database
from daedalus.tools import discover_tools
from tests.support.models import model_config

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")


async def host_for(settings: Settings, db: Database, vendor: str = "claude") -> tuple[SessionManager, Any, NativeToolHost]:
    manager = SessionManager(settings, model_config(), db=db)
    await manager.start()
    state = await manager.create_session("native tools")
    state.run_id = "run-native"
    host = NativeToolHost(manager, state, vendor, manager.native.held)  # type: ignore[arg-type]
    host.begin_run()
    return manager, state, host


def text_of(result: Any) -> str:
    return "".join(str(part.get("text", "")) for part in result.content if part["type"] == "text")


async def until(condition: Any, what: str) -> None:
    for _ in range(3000):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"never happened: {what}")


# -- the catalogue --------------------------------------------------------------------------------


def test_the_catalogue_is_every_daedalus_tool_a_client_has_none_of_its_own_for() -> None:
    tools = discover_tools()
    names = {spec.name for spec in catalogue(tools, "claude")}
    # What only Daedalus has, family by family.
    for expected in (
        "BoardAdd", "BoardList", "ScheduleCreate", "Notify", "NoteWrite", "NotesList", "ArtifactCreate", "PageCreate",
        "CalendarEvents", "BrowserOpen", "SubAgent", "Delegate", "Skill", "JobList", "ServiceStart", "GoalCreate",
        "SendToAgent", "AgentTalk", "AskUser", "SettingsGet", "SelfPropose", "DocView", "SendFile",
    ):
        assert expected in names, expected
    # What every client brings: offering both would give the model two ways to edit one file.
    assert not names & CLIENT_OWN_TOOLS
    assert {"Read", "Write", "Edit", "Exec", "WebFetch", "WebSearch", "Find", "Search"} <= CLIENT_OWN_TOOLS
    assert names == {t.name for t in tools} - CLIENT_OWN_TOOLS


def test_a_catalogue_entry_carries_the_tools_own_schema() -> None:
    spec = next(spec for spec in catalogue(discover_tools(), "codex") if spec.name == "BoardAdd")
    assert spec.input_schema["type"] == "object" and "title" in spec.input_schema["properties"]
    assert "title" in spec.input_schema["required"] and spec.description.startswith("Add a task to your board")
    listing = next(spec for spec in catalogue(discover_tools(), "codex") if spec.name == "BoardList")
    assert listing.read_only is True and spec.read_only is False


def test_antigravity_is_given_a_few_tools_and_a_search_over_the_rest() -> None:
    tools = discover_tools()
    specs = catalogue(tools, "agy")
    names = [spec.name for spec in specs]
    assert names[-2:] == [SEARCH_TOOL, CALL_TOOL] and "AskUser" in names and "BoardAdd" in names
    assert len(names) < 20 and "CalendarEvents" not in names
    # The same list with no limit is whole, and a list under the limit is never cut.
    assert len(catalogue(tools, "agy", defer_above=0)) == len(catalogue(tools, "claude"))
    few = [t for t in tools if t.name in ("AskUser", "Notify", "BoardAdd")]
    assert [spec.name for spec in catalogue(few, "agy")] == [t.name for t in few]


def test_the_search_finds_a_held_back_tool_by_what_it_does() -> None:
    found = [spec.name for spec in search(discover_tools(), "calendar events this week")]
    assert found and found[0].startswith("Calendar")
    assert [spec.name for spec in search(discover_tools(), "NotesList")][0] == "NotesList"
    assert search(discover_tools(), "read a file") == [] or "Read" not in {spec.name for spec in search(discover_tools(), "read a file")}


def test_a_long_result_keeps_its_head_and_its_end() -> None:
    text = "A" * 500 + "B" * 500 + "C" * 500
    cut = trimmed(text, limit=400)
    assert cut.startswith("A" * 300) and cut.endswith("C" * 100) and "1,100 characters left out" in cut
    assert trimmed("short", limit=400) == "short"


def test_a_clients_own_request_is_judged_as_the_matching_daedalus_call() -> None:
    assert policy_call(NativeApproval("1", "exec", "Bash", "run", detail={"command": "rm -rf build", "cwd": "/work"})) == ("Exec", {"command": "rm -rf build", "cwd": "/work"})
    assert policy_call(NativeApproval("2", "edit", "Edit", "change", detail={"path": "/work/a.py"})) == ("Edit", {"path": "/work/a.py"})
    assert policy_call(NativeApproval("3", "edit", "MultiEdit", "change", detail={"paths": ["/a", "/b"]})) == ("Edit", {"paths": ["/a", "/b"]})
    assert policy_call(NativeApproval("4", "permission", "WebFetch", "fetch", detail={"url": "https://example.com/x"})) == ("WebFetch", {"url": "https://example.com/x"})
    assert policy_call(NativeApproval("5", "permission", "mcp__x__y", "call", detail={"n": 1})) == ("mcp__x__y", {"n": 1})
    asked = question_payload(NativeApproval("6", "question", "AskUser", "Which?", detail={"descriptions": ["the first", ""], "multi_select": True}, options=("a", "b")))
    assert asked["questions"][0]["question"] == "Which?" and [o["label"] for o in asked["questions"][0]["options"]] == ["a", "b"]
    assert [o["description"] for o in asked["questions"][0]["options"]] == ["the first", None] and asked["questions"][0]["multiSelect"] is True


def test_each_clients_own_words_for_a_request_are_read() -> None:
    # Codex names the command as the words it will run, and a patch by the files it changes.
    assert policy_call(NativeApproval("1", "exec", "command", "rm", detail={"command": ["rm", "-rf", "my build"], "cwd": "/work"})) == ("Exec", {"command": "rm -rf 'my build'", "cwd": "/work"})
    patch = {"reason": None, "changes": [{"path": "/work/a.py", "kind": "update", "diff": "..."}, {"path": "/work/b.py", "kind": "add", "diff": "..."}]}
    assert policy_call(NativeApproval("2", "edit", "apply_patch", "/work/a.py, /work/b.py", detail=patch)) == ("Edit", {"paths": ["/work/a.py", "/work/b.py"]})
    # Claude Code hands over the tool's own input.
    assert policy_call(NativeApproval("3", "exec", "Bash", "ls", detail={"input": {"command": "ls -la", "description": "list"}})) == ("Exec", {"command": "ls -la"})
    assert policy_call(NativeApproval("4", "edit", "Write", "/work/n.md", detail={"input": {"file_path": "/work/n.md", "content": "x"}})) == ("Edit", {"path": "/work/n.md"})
    assert policy_call(NativeApproval("5", "permission", "WebFetch", "", detail={"input": {"url": "https://example.com/x", "prompt": "read"}})) == ("WebFetch", {"url": "https://example.com/x"})
    assert policy_call(NativeApproval("6", "permission", "Read", "", detail={"input": {"file_path": "/etc/hosts"}})) == ("Read", {"file_path": "/etc/hosts", "path": "/etc/hosts"})
    # Antigravity gives the call's raw input and the files it touches.
    assert policy_call(NativeApproval("7", "exec", "run_command", "Run", detail={"kind": "execute", "input": {"CommandLine": "make test", "Cwd": "/work"}})) == ("Exec", {"command": "make test", "cwd": "/work"})
    assert policy_call(NativeApproval("8", "edit", "write_file", "Write", detail={"kind": "edit", "locations": [{"path": "/work/c.py", "line": 3}]})) == ("Edit", {"path": "/work/c.py"})
    # A command nobody spelled out is judged by its title rather than waved through as nothing.
    assert policy_call(NativeApproval("9", "exec", "tool", "git push --force", detail={"kind": "execute"})) == ("Exec", {"command": "git push --force"})


def test_held_calls_wake_on_the_cards_answer_and_on_a_stop() -> None:
    async def scenario() -> None:
        held = HeldCalls()
        first, second = held.permission("s", "k1"), held.permission("s", "k1")
        other = held.permission("s", "k2")
        asked = held.question("s", "q1")
        assert held.waiting("s") == 4 and held.asked("s", "q1")
        assert held.resolve("s", "k1", "allow") == 2 and (first.result(), second.result()) == ("allow", "allow")
        assert held.took("s") is True and held.took("s") is False
        assert held.resolve("s", "k1", "allow") == 0
        assert held.release("s") == 2 and other.result() == "stopped" and asked.result() is None
        expired = held.permission("s", "k3")
        held.resolve("s", "k3", "expired")
        assert expired.result() == "expired" and held.took("s") is False

    asyncio.run(scenario())


# -- a call ---------------------------------------------------------------------------------------


async def test_a_tool_runs_from_a_context_the_host_builds_with_no_core_loop(settings: Settings, db: Database) -> None:
    manager, state, host = await host_for(settings, db)
    try:
        assert state.engine is None
        written = await host.call(NativeToolCall("c1", "NoteWrite", {"title": "plan", "body": "ship it"}))
        assert written.is_error is False, text_of(written)
        listed = await host.call(NativeToolCall("c2", "NotesList", {}))
        assert "plan" in text_of(listed) and listed.is_error is False
        # The run draws the tool's own result: found by the id the client reports, or, for a client whose
        # relay calls under an id of its own, by the tool and its arguments; and handed over once.
        assert host.claim("another-id", "NoteWrite", {"title": "plan", "body": "ship it"}).tool_call_id == "c1"
        assert host.claim("c2", "anything", None).tool_call_id == "c2"
        assert host.claim("c2", "NotesList", {}) is None and host.results == []
        missing = await host.call(NativeToolCall("c3", "Exec", {"command": "echo no"}))
        assert missing.is_error is True and "not a tool of this chat" in text_of(missing)
        bad = await host.call(NativeToolCall("c4", "NoteWrite", {"nonsense": 1}))
        assert bad.is_error is True
    finally:
        await manager.close()


async def test_a_call_the_policy_asks_about_is_held_until_allow_and_then_runs(settings: Settings, db: Database) -> None:
    manager, state, host = await host_for(settings, db)
    try:
        manager.config.policy.rules = [PolicyRuleConfig(id="ask.notes", tool="NoteWrite", pattern="held-note", action="ask")]
        call = asyncio.create_task(host.call(NativeToolCall("c1", "NoteWrite", {"title": "held-note", "body": "x"})))
        await until(lambda: bool(state.metadata.get("policy_pending")), "the approval card")
        key = next(iter(state.metadata["policy_pending"]))
        pending = await db.fetchall("SELECT payload_json FROM app_events WHERE type = 'permission.pending' AND session_id = ?", (state.session.id,))
        await until(lambda: True, "")
        assert not call.done()
        await manager.grant(state.session.id, key, via="app")
        result = await asyncio.wait_for(call, 10)
        assert result.is_error is False, text_of(result)
        assert "held-note" in text_of(await host.call(NativeToolCall("c2", "NotesList", {})))
        # The grant was for that one call: it is spent, and nothing was steered into the session to repeat it.
        assert not state.metadata.get("policy_pending") and key not in (state.metadata.get("policy_grants") or {})
        assert (await manager.live.load_waiting(state.session.id))["steer"] == []
        assert pending is not None
    finally:
        await manager.close()


async def test_a_held_call_the_operator_refuses_comes_back_as_an_error(settings: Settings, db: Database) -> None:
    manager, state, host = await host_for(settings, db)
    try:
        manager.config.policy.rules = [PolicyRuleConfig(id="ask.notes", tool="NoteWrite", pattern="held-note", action="ask")]
        call = asyncio.create_task(host.call(NativeToolCall("c1", "NoteWrite", {"title": "held-note", "body": "x"})))
        await until(lambda: bool(state.metadata.get("policy_pending")), "the approval card")
        await manager.refuse(state.session.id, next(iter(state.metadata["policy_pending"])), via="app")
        result = await asyncio.wait_for(call, 10)
        assert result.is_error is True and "refused by the operator" in text_of(result)
        assert "held-note" not in text_of(await host.call(NativeToolCall("c2", "NotesList", {})))
    finally:
        await manager.close()


async def test_a_hold_that_runs_out_leaves_the_card_open_and_names_its_key(settings: Settings, db: Database) -> None:
    manager, state, host = await host_for(settings, db)
    try:
        manager.config.policy.rules = [PolicyRuleConfig(id="ask.notes", tool="NoteWrite", pattern="held-note", action="ask")]
        manager.config.harness.permission_hold_s = 0
        result = await host.call(NativeToolCall("c1", "NoteWrite", {"title": "held-note", "body": "x"}))
        key = next(iter(state.metadata["policy_pending"]))
        assert result.is_error is True and f"Approval key: {key}" in text_of(result)
        assert manager.native.held.waiting(state.session.id) == 0
    finally:
        await manager.close()


async def test_a_call_the_policy_refuses_never_runs(settings: Settings, db: Database) -> None:
    manager, state, host = await host_for(settings, db)
    try:
        manager.config.policy.rules = [PolicyRuleConfig(id="deny.notes", tool="NoteWrite", pattern="forbidden", action="deny")]
        result = await host.call(NativeToolCall("c1", "NoteWrite", {"title": "forbidden", "body": "x"}))
        assert result.is_error is True and "refused by policy" in text_of(result)
        assert not state.metadata.get("policy_pending")
    finally:
        await manager.close()


async def test_ask_user_holds_the_call_on_the_question_card(settings: Settings, db: Database) -> None:
    manager, state, host = await host_for(settings, db)
    try:
        question = {"questions": [{"question": "Ship today?", "options": [{"label": "yes"}, {"label": "no"}]}]}
        call = asyncio.create_task(host.call(NativeToolCall("ask-1", "AskUser", question)))
        await until(lambda: state.pending is not None, "the question card")
        assert state.pending.tool_call_id == "ask-1" and state.pending.payload["questions"][0]["question"] == "Ship today?"
        assert await db.fetchone("SELECT 1 FROM pending_questions WHERE session_id = ?", (state.session.id,)) is not None
        await manager.answer(state.session.id, [{"selected": ["yes"]}], via="app")
        result = await asyncio.wait_for(call, 10)
        assert result.is_error is False and '"selected": ["yes"]' in text_of(result)
        assert state.pending is None
        with pytest.raises(RuntimeError):
            await manager.answer(state.session.id, [{"selected": ["no"]}], via="app")
    finally:
        await manager.close()


async def test_a_result_has_secrets_masked_and_its_pictures_as_image_content(settings: Settings, db: Database) -> None:
    manager, state, host = await host_for(settings, db)
    try:
        stored = await manager.blobs.put("daedalus", PNG, content_type="image/png")
        manager.redactor.add_values(["hunter2-very-secret"])

        @tool(name="Snapshot", description="Take a picture of the thing.")
        async def snapshot(context: ToolContext, subject: str) -> ToolResult:
            assert context.session_id == state.session.id and context.metadata["tool_call_id"] == "pic-1"
            return ToolResult(
                tool_call_id="pic-1", content=f"a picture of {subject}; the password is hunter2-very-secret",
                images=(ToolResultImage(blob_ref=stored.ref, mime_type="image/png"),),
            )

        manager.tools.register(snapshot())
        result = await host.call(NativeToolCall("pic-1", "Snapshot", {"subject": "the board"}))
        assert result.is_error is False
        assert "a picture of the board" in text_of(result) and "hunter2-very-secret" not in text_of(result)
        image = next(part for part in result.content if part["type"] == "image")
        assert image["mimeType"] == "image/png" and base64.b64decode(image["data"]) == PNG
    finally:
        await manager.close()


async def test_antigravity_reaches_a_held_back_tool_through_search_and_call(settings: Settings, db: Database) -> None:
    manager, _state, host = await host_for(settings, db, vendor="agy")
    try:
        assert [spec.name for spec in host.specs()][-2:] == [SEARCH_TOOL, CALL_TOOL]
        found = await host.call(NativeToolCall("s1", SEARCH_TOOL, {"query": "list my notes"}))
        assert "NotesList" in text_of(found) and CALL_TOOL in text_of(found)
        called = await host.call(NativeToolCall("s2", CALL_TOOL, {"name": "NotesList", "arguments": {}}))
        assert called.is_error is False and "note(s)" in text_of(called)
    finally:
        await manager.close()
