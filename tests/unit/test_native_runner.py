"""A chat on a native provider runs through the vendor's client and still looks like any other chat.

The client here is the seam's own scripted adapter: what these tests prove is the host's half — the
events the app is sent, what the transcript keeps, how a stop, a steer, a held approval, a restart and
a change of vendor are carried through.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from protocore.contracts.types import MessageRole, TextBlock, ToolUseBlock
from protocore.runtime.events.types import EventType

from daedalus.config import ModelPresetConfig, PolicyRuleConfig, ProviderConfig, Settings
from daedalus.host.session_runner import SessionManager
from daedalus.native.contract import (
    Failed,
    FakeAdapter,
    NativeApproval,
    NativeToolCall,
    ProviderSession,
    RateLimits,
    TextDelta,
    ThinkingDelta,
    ToolFinished,
    ToolStarted,
    TurnEnded,
    Usage,
)
from daedalus.native.events import TOOL_ORIGINS_METADATA_KEY, EventMapper
from daedalus.native.runner import CONTEXT_OPEN, HISTORY_OPEN, context_digest, rate_limit_windows
from daedalus.stores.database import Database
from tests.support.models import model_config
from tests.unit.test_session_runner import ScriptedProvider

CLAUDE = "native-claude.model-a"
CODEX = "native-codex.model-c"


async def native_manager(settings: Settings, db: Database, scripts: list[list[list[Any]]]) -> tuple[SessionManager, list[FakeAdapter]]:
    """A manager whose default model is a native one, with one scripted adapter per client it opens."""
    config = model_config()
    config.providers["native-claude"] = ProviderConfig(kind="native", billing="subscription")
    config.providers["native-codex"] = ProviderConfig(kind="native", billing="subscription")
    config.presets[CLAUDE] = ModelPresetConfig(provider="native-claude", model="model-a", reasoning_effort="high")
    config.presets["native-claude.model-b"] = ModelPresetConfig(provider="native-claude", model="model-b")
    config.presets[CODEX] = ModelPresetConfig(provider="native-codex", model="model-c")
    config.model.preset = CLAUDE
    config.model.auto_fallback = False
    manager = SessionManager(settings, config, db=db)
    await manager.start()
    opened: list[FakeAdapter] = []
    waiting = list(scripts)

    def factory(vendor: Any) -> FakeAdapter:
        adapter = FakeAdapter(waiting.pop(0) if waiting else [], vendor)
        opened.append(adapter)
        return adapter

    manager.native.adapter_factory = factory
    return manager, opened


class Recorder:
    """Every session event a run sent, in order."""

    def __init__(self, manager: SessionManager) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []
        manager.add_sink(self)

    async def __call__(self, session_id: str, event: Any) -> None:
        kind = event.type.value if hasattr(event.type, "value") else str(event.type)
        self.events.append((kind, dict(event.payload)))

    def kinds(self) -> list[str]:
        return [kind for kind, _ in self.events]

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [payload for name, payload in self.events if name == kind]


async def settled(manager: SessionManager, session_id: str) -> None:
    state = await manager.get_state(session_id)
    assert state is not None
    for _ in range(3000):
        if not state.running and (state.housekeeping is None or state.housekeeping.done()):
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the run did not settle")


async def until(condition: Any, what: str) -> None:
    for _ in range(3000):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"never happened: {what}")


def prompt_text(adapter: FakeAdapter, index: int = 0) -> str:
    prompts = [blocks for name, blocks in adapter.calls if name == "prompt"]
    return str(prompts[index][0].text)


# -- the mapping, on its own ----------------------------------------------------------------------


def test_deltas_become_the_events_the_app_draws_and_the_messages_the_transcript_keeps() -> None:
    mapper = EventMapper("run1", "model-a", stamp={"provider": "native-claude", "model": "model-a"})
    events = []
    for delta in (
        ThinkingDelta("t1", "let me look"),
        TextDelta("b1", "Reading "), TextDelta("b1", "the file."),
        ToolStarted("c1", "Read", {"path": "a.txt"}, "cli"),
        ToolFinished("c1", "hello"),
        Usage(input_tokens=10, output_tokens=4, cache_read_tokens=90),
        TextDelta("b2", "It says hello."),
        Usage(input_tokens=5, output_tokens=6),
        TurnEnded(),
    ):
        events.extend(mapper.feed(delta))
    kinds = [event.type for event in events]
    assert kinds == [
        EventType.MESSAGE_START, EventType.CONTENT_BLOCK_START, EventType.CONTENT_BLOCK_DELTA,
        EventType.CONTENT_BLOCK_START, EventType.CONTENT_BLOCK_DELTA, EventType.CONTENT_BLOCK_DELTA,
        EventType.CONTENT_BLOCK_STOP, EventType.CONTENT_BLOCK_STOP, EventType.TOOL_USE_START, EventType.TOOL_USE_STOP,
        EventType.TOOL_RESULT,
        EventType.MESSAGE_STOP, EventType.MESSAGE_START, EventType.CONTENT_BLOCK_START, EventType.CONTENT_BLOCK_DELTA,
        EventType.CONTENT_BLOCK_STOP, EventType.MESSAGE_STOP,
    ]
    start = next(event.payload for event in events if event.type is EventType.TOOL_USE_START)
    assert start == {"turn_id": "turn-run1-1-1", "block_idx": 2, "tool_call_id": "c1", "tool_name": "Read", "origin": "cli"}
    thinking = next(event.payload for event in events if event.type is EventType.CONTENT_BLOCK_START)
    assert thinking["kind"] == "thinking" and thinking["visibility"] == "collapsed"
    stops = [event.payload for event in events if event.type is EventType.MESSAGE_STOP]
    assert stops[0]["stop_reason"] == "tool_use" and stops[0]["tokens_used"] == {"input": 10, "output": 4, "cache_read": 90, "cache_creation": 0, "total": 14}
    assert stops[0]["cache_hit_rate"] == 0.9
    assert stops[1]["stop_reason"] == "end_turn" and stops[1]["outcome"] == "completed" and stops[1]["has_final_answer"] is True
    assert mapper.status == "completed"
    messages = mapper.take_messages()
    assert [message.role for message in messages] == [MessageRole.assistant, MessageRole.tool, MessageRole.assistant]
    assert messages[0].metadata[TOOL_ORIGINS_METADATA_KEY] == {"c1": "cli"}
    assert messages[0].metadata["daedalus.model"] == {"provider": "native-claude", "model": "model-a"}
    assert isinstance(messages[0].content_blocks[2], ToolUseBlock) and json.loads(messages[0].content_blocks[2].arguments_json) == {"path": "a.txt"}
    assert mapper.take_messages() == []


def test_a_failed_turn_and_a_cancelled_one_both_end_on_a_message_stop() -> None:
    failed = EventMapper("r", "m")
    events = failed.feed(Failed("not signed in", login_hint="claude auth login"))
    assert [event.type for event in events] == [EventType.ERROR, EventType.MESSAGE_START, EventType.MESSAGE_STOP]
    assert events[0].payload == {"kind": "native_client", "message": "not signed in", "login_hint": "claude auth login"}
    assert events[-1].payload["outcome"] == "failed" and failed.status == "failed"
    cancelled = EventMapper("r", "m")
    cancelled.feed(TextDelta("b", "half an ans"))
    stop = cancelled.feed(TurnEnded("cancelled"))[-1].payload
    assert stop["stop_reason"] == "cancelled" and stop["outcome"] == "stopped" and stop["cause"]["kind"] == "cancelled"
    assert cancelled.status == "cancelled"
    assert "".join(block.text for block in cancelled.take_messages()[0].content_blocks) == "half an ans"


def test_a_turn_context_counts_as_changed_only_when_something_but_the_clock_did() -> None:
    first = "- Date/time: 2026-01-01 10:00 UTC\n- Board: one task"
    assert context_digest(first) == context_digest("- Date/time: 2026-01-02 11:30 UTC\n- Board: one task")
    assert context_digest(first) != context_digest("- Date/time: 2026-01-01 10:00 UTC\n- Board: two tasks")


def test_codex_rate_limits_become_quota_windows() -> None:
    windows = rate_limit_windows({"primary": {"usedPercent": 12.5, "windowDurationMins": 300, "resetsAt": 1_800_000_000}, "secondary": {"usedPercent": 40, "windowDurationMins": 10080}})
    assert windows == [
        {"name": "5h", "used_percent": 12.5, "window_seconds": 18000, "resets_at": 1_800_000_000},
        {"name": "weekly", "used_percent": 40.0, "window_seconds": 604800},
    ]


# -- a run ----------------------------------------------------------------------------------------


async def test_a_native_chat_runs_through_its_client_and_is_stored_like_any_other(settings: Settings, db: Database) -> None:
    manager, opened = await native_manager(settings, db, [[[
        TextDelta("b1", "Looking."), ToolStarted("c1", "Bash", {"command": "ls"}, "cli"), ToolFinished("c1", "a.txt"),
        TextDelta("b2", "One file."), Usage(input_tokens=12, output_tokens=7, cache_read_tokens=100, raw={"x": 1}),
        RateLimits({"primary": {"usedPercent": 3, "windowDurationMins": 300}}), TurnEnded(),
    ]]])
    try:
        seen = Recorder(manager)
        state = await manager.create_session("native")
        session_id = state.session.id
        run_id = await manager.submit(session_id, "what is here?")
        await settled(manager, session_id)

        adapter = opened[0]
        assert adapter.started is not None and adapter.started.model == "model-a" and adapter.started.effort == "high"
        assert adapter.started.resume_id is None and adapter.started.cwd == manager.work_dir(state)
        assert "You are Daedalus" in adapter.started.system_append and "AskUser" in adapter.started.system_append
        assert set(adapter.started.env) == {"DAEDALUS_NATIVE_URL", "DAEDALUS_NATIVE_TOKEN", "DAEDALUS_NATIVE_SESSION"}
        assert adapter.started.env["DAEDALUS_NATIVE_TOKEN"] == manager.native.tokens[session_id]
        names = {spec.name for spec in adapter.started.tools}
        assert {"BoardAdd", "AskUser", "Notify", "Skill"} <= names and not names & {"Read", "Exec", "Write", "WebFetch"}
        text = prompt_text(adapter)
        assert text.endswith("what is here?") and CONTEXT_OPEN in text and "<turn-context>" not in text

        kinds = seen.kinds()
        assert kinds.index("message_start") < kinds.index("tool_use_start") < kinds.index("tool_result") < kinds.index("run_settled")
        assert seen.of("tool_use_start")[0]["origin"] == "cli"
        assert [stop["stop_reason"] for stop in seen.of("message_stop")] == ["tool_use", "end_turn"]
        assert seen.of("run_settled")[0]["status"] == "completed"

        transcript = await manager.transcript(session_id)
        roles = [message.role for message in transcript]
        assert roles == [MessageRole.user, MessageRole.assistant, MessageRole.tool, MessageRole.assistant]
        assert transcript[-1].metadata["daedalus.model"]["provider"] == "native-claude"
        assert all(message.metadata.get("daedalus.run_id") == run_id for message in transcript)
        stored = await manager.sessions.list_messages(session_id, "daedalus", limit=100)
        assert [message.role for message in stored] == roles

        usage = await db.fetchone("SELECT * FROM usage_events WHERE run_id = ?", (run_id,))
        assert usage is not None and usage["provider_id"] == "native-claude" and usage["cost_usd"] == 0.0
        assert (usage["input_tokens"], usage["output_tokens"], usage["cache_read_tokens"]) == (112, 7, 100)
        sample = await db.fetchone("SELECT * FROM quota_samples WHERE account = 'claude'")
        assert sample is not None and sample["window_name"] == "5h" and sample["source"] == "cli"
        row = await db.fetchone("SELECT * FROM native_sessions WHERE session_id = ?", (session_id,))
        assert row is not None and row["provider_session_id"] == f"fake-{session_id}" and row["last_run_id"] == run_id and row["open_run_id"] == ""
        run = await db.fetchone("SELECT status FROM runs WHERE id = ?", (run_id,))
        assert run is not None and run["status"] == "completed"
        assert state.engine is None
    finally:
        await manager.close()


async def test_the_next_turn_goes_to_the_same_client_and_says_the_context_only_when_it_changed(settings: Settings, db: Database) -> None:
    manager, opened = await native_manager(settings, db, [[[TextDelta("b", "one"), TurnEnded()], [TextDelta("b", "two"), TurnEnded()]]])
    try:
        state = await manager.create_session("native")
        await manager.submit(state.session.id, "first")
        await settled(manager, state.session.id)
        await manager.submit(state.session.id, "second")
        await settled(manager, state.session.id)
        assert len(opened) == 1 and [name for name, _ in opened[0].calls] == ["start", "prompt", "prompt"]
        assert CONTEXT_OPEN in prompt_text(opened[0], 0)
        assert prompt_text(opened[0], 1) == "second"
    finally:
        await manager.close()


async def test_a_client_that_cannot_start_fails_the_run_with_its_login_hint(settings: Settings, db: Database) -> None:
    manager, opened = await native_manager(settings, db, [[[Failed("Claude Code is not signed in", login_hint="claude auth login")]]])
    try:
        seen = Recorder(manager)
        state = await manager.create_session("native")
        run_id = await manager.submit(state.session.id, "hello")
        await settled(manager, state.session.id)
        assert seen.of("error")[0]["login_hint"] == "claude auth login"
        assert seen.of("run_settled")[0]["status"] == "failed"
        run = await db.fetchone("SELECT status FROM runs WHERE id = ?", (run_id,))
        assert run is not None and run["status"] == "error"
        # A client that said it cannot go on is closed: the next message opens a new one.
        assert ("close", None) in opened[0].calls and state.session.id not in manager.native.clients
    finally:
        await manager.close()


async def test_a_session_id_the_client_reports_again_is_kept(settings: Settings, db: Database) -> None:
    manager, _opened = await native_manager(settings, db, [[[ProviderSession("thread-2"), TextDelta("b", "ok"), TurnEnded()]]])
    try:
        state = await manager.create_session("native")
        await manager.submit(state.session.id, "hello")
        await settled(manager, state.session.id)
        row = await db.fetchone("SELECT provider_session_id FROM native_sessions WHERE session_id = ?", (state.session.id,))
        assert row is not None and row["provider_session_id"] == "thread-2"
    finally:
        await manager.close()


# -- stop and steer -------------------------------------------------------------------------------


async def test_stop_cancels_the_clients_turn_and_keeps_what_it_said(settings: Settings, db: Database) -> None:
    hold = NativeApproval("q1", "question", "AskUser", "Which one?", options=("a", "b"))
    manager, opened = await native_manager(settings, db, [[[TextDelta("b", "Thinking about it"), hold, TurnEnded()]]])
    try:
        seen = Recorder(manager)
        state = await manager.create_session("native")
        session_id = state.session.id
        run_id = await manager.submit(session_id, "choose")
        await until(lambda: state.pending is not None, "the question card")
        assert await manager.stop(session_id) is True
        await settled(manager, session_id)
        assert ("cancel", None) in opened[0].calls
        assert seen.of("message_stop")[-1]["stop_reason"] == "cancelled"
        assert seen.of("run_settled")[0]["status"] == "cancelled"
        run = await db.fetchone("SELECT status FROM runs WHERE id = ?", (run_id,))
        assert run is not None and run["status"] == "cancelled"
        assert state.pending is None and await db.fetchone("SELECT 1 FROM pending_questions WHERE session_id = ?", (session_id,)) is None
        transcript = await manager.transcript(session_id)
        assert any(isinstance(block, TextBlock) and block.text == "Thinking about it" for message in transcript for block in message.content_blocks)
    finally:
        await manager.close()


HELD = NativeApproval("p-hold", "exec", "Bash", "wait here", detail={"command": "echo hold-the-turn"})
"""A client's own request the test's policy asks about: the turn stays open on it until it is answered."""


async def held_turn(manager: SessionManager, state: Any) -> str:
    """Start a turn and wait until it is held on its approval card; the card's key."""
    manager.config.policy.rules = [PolicyRuleConfig(id="ask.hold", tool="Exec", pattern="hold-the-turn", action="ask")]
    await manager.submit(state.session.id, "start")
    await until(lambda: bool(state.metadata.get("policy_pending")), "the approval card")
    return str(next(iter(state.metadata["policy_pending"])))


async def test_a_message_sent_during_a_turn_is_steered_into_the_client(settings: Settings, db: Database) -> None:
    manager, opened = await native_manager(settings, db, [[[TextDelta("b", "Working"), HELD, TextDelta("b2", "Done."), TurnEnded()]]])
    try:
        seen = Recorder(manager)
        state = await manager.create_session("native")
        session_id = state.session.id
        key = await held_turn(manager, state)
        await manager.submit(session_id, "also check the tests", client_message_id="m-steer")
        steers = [payload for name, payload in opened[0].calls if name == "steer"]
        assert len(steers) == 1 and steers[0][0][0].text == "also check the tests" and steers[0][1] is False
        placed = seen.of("queue_update")[0]
        assert placed["placed"] == ["m-steer"] and placed["kind"] == "steer"
        assert (await manager.live.load_waiting(session_id))["steer"] == []
        receipt = await manager.live.receipt(session_id, "m-steer")
        assert receipt is not None and receipt["status"] == "consumed"
        await manager.grant(session_id, key, via="app")
        await settled(manager, session_id)
        shown = [m for m in await manager.transcript(session_id) if m.metadata.get("daedalus.delivery") == "steer" and not m.metadata.get("daedalus.queued")]
        assert len(shown) == 1 and shown[0].metadata["daedalus.client_message_ids"] == ["m-steer"]
    finally:
        await manager.close()


async def test_an_interrupting_message_is_steered_with_interrupt(settings: Settings, db: Database) -> None:
    manager, opened = await native_manager(settings, db, [[[HELD, TurnEnded()]]])
    try:
        state = await manager.create_session("native")
        await held_turn(manager, state)
        await manager.submit(state.session.id, "stop that, do this", interrupt=True)
        assert [payload[1] for name, payload in opened[0].calls if name == "steer"] == [True]
        await manager.stop(state.session.id)
        await settled(manager, state.session.id)
    finally:
        await manager.close()


# -- questions and approvals of the client's own ------------------------------------------------------


async def test_a_clients_question_is_the_ordinary_card_and_the_answer_goes_back_to_it(settings: Settings, db: Database) -> None:
    ask = NativeApproval("q1", "question", "AskUser", "Which database?", options=("sqlite", "postgres"))
    manager, opened = await native_manager(settings, db, [[[ask, TextDelta("b", "sqlite it is"), TurnEnded()]]])
    try:
        state = await manager.create_session("native")
        session_id = state.session.id
        run_id = await manager.submit(session_id, "set it up")
        await until(lambda: state.pending is not None, "the question card")
        assert state.pending.kind == "ask_user" and state.pending.payload["questions"][0]["question"] == "Which database?"
        assert [option["label"] for option in state.pending.payload["questions"][0]["options"]] == ["sqlite", "postgres"]
        asked = await db.fetchone("SELECT type FROM app_events WHERE type = 'ask.pending' AND session_id = ?", (session_id,))
        assert asked is not None
        assert await manager.answer(session_id, [{"selected": ["sqlite"]}], via="app") == run_id
        await settled(manager, session_id)
        assert opened[0].answers[0].decision == "allow_once" and opened[0].answers[0].text == "sqlite"
        assert state.pending is None
    finally:
        await manager.close()


async def test_a_clients_command_the_policy_asks_about_waits_for_allow(settings: Settings, db: Database) -> None:
    command = NativeApproval("p1", "exec", "Bash", "run the deploy", detail={"command": "echo deploy-now", "cwd": "/srv"})
    manager, opened = await native_manager(settings, db, [[[command, TextDelta("b", "deployed"), TurnEnded()]]])
    try:
        manager.config.policy.rules = [PolicyRuleConfig(id="ask.deploy", tool="Exec", pattern="deploy-now", action="ask")]
        state = await manager.create_session("native")
        session_id = state.session.id
        await manager.submit(session_id, "deploy")
        await until(lambda: bool(state.metadata.get("policy_pending")), "the approval card")
        (key, pending), = state.metadata["policy_pending"].items()
        assert pending["tool"] == "Exec" and "deploy-now" in pending["text"]
        assert state.running and not opened[0].answers
        await manager.grant(session_id, key, via="app")
        await settled(manager, session_id)
        assert opened[0].answers[0].decision == "allow_once"
        # The held request was the call: nothing tells the client to repeat it.
        assert [name for name, _ in opened[0].calls] == ["start", "prompt"]
        assert not state.metadata.get("policy_pending")
    finally:
        await manager.close()


async def test_a_clients_command_the_operator_refuses_is_denied(settings: Settings, db: Database) -> None:
    command = NativeApproval("p1", "exec", "Bash", "run the deploy", detail={"command": "echo deploy-now"})
    manager, opened = await native_manager(settings, db, [[[command, TurnEnded()]]])
    try:
        manager.config.policy.rules = [PolicyRuleConfig(id="ask.deploy", tool="Exec", pattern="deploy-now", action="ask")]
        state = await manager.create_session("native")
        await manager.submit(state.session.id, "deploy")
        await until(lambda: bool(state.metadata.get("policy_pending")), "the approval card")
        key = next(iter(state.metadata["policy_pending"]))
        await manager.refuse(state.session.id, key, via="app")
        await settled(manager, state.session.id)
        assert opened[0].answers[0].decision == "deny" and "refused by the operator" in str(opened[0].answers[0].text)
    finally:
        await manager.close()


async def test_a_clients_command_the_policy_allows_raises_no_card(settings: Settings, db: Database) -> None:
    command = NativeApproval("p1", "exec", "Bash", "list", detail={"command": "ls"})
    manager, opened = await native_manager(settings, db, [[[command, TurnEnded()]]])
    try:
        state = await manager.create_session("native")
        await manager.submit(state.session.id, "list")
        await settled(manager, state.session.id)
        assert opened[0].answers[0].decision == "allow_once" and not state.metadata.get("policy_pending")
    finally:
        await manager.close()


# -- a Daedalus tool called by the client -----------------------------------------------------------


async def test_a_daedalus_tool_the_client_calls_runs_and_is_drawn_with_its_result(settings: Settings, db: Database) -> None:
    manager, _opened = await native_manager(settings, db, [[[NativeToolCall("d1", "NotesList", {}), TextDelta("b", "No notes."), TurnEnded()]]])
    try:
        seen = Recorder(manager)
        state = await manager.create_session("native")
        await manager.submit(state.session.id, "any notes?")
        await settled(manager, state.session.id)
        assert "origin" not in seen.of("tool_use_start")[0] and seen.of("tool_use_start")[0]["tool_name"] == "NotesList"
        result = seen.of("tool_result")[0]
        assert result["is_error"] is False and "0 note(s)" in result["content_blocks"][0]["text"]
        timed = await db.fetchone("SELECT name FROM tool_calls WHERE session_id = ? AND tool_call_id = 'd1'", (state.session.id,))
        assert timed is not None and timed["name"] == "NotesList"
    finally:
        await manager.close()


# -- resume, restart, switching ---------------------------------------------------------------------


async def test_a_reopened_client_resumes_its_own_session_with_no_summary(settings: Settings, db: Database) -> None:
    manager, opened = await native_manager(settings, db, [[[TextDelta("b", "one"), TurnEnded()]], [[TextDelta("b", "two"), TurnEnded()]]])
    try:
        state = await manager.create_session("native")
        session_id = state.session.id
        await manager.submit(session_id, "first")
        await settled(manager, session_id)
        await manager.native.close(session_id)
        assert session_id not in manager.native.clients and session_id not in manager.native.tokens
        await manager.submit(session_id, "second")
        await settled(manager, session_id)
        assert len(opened) == 2 and opened[1].started is not None and opened[1].started.resume_id == f"fake-{session_id}"
        assert HISTORY_OPEN not in prompt_text(opened[1])
    finally:
        await manager.close()


async def test_a_turn_the_last_process_died_in_is_closed_with_a_note_and_not_resumed(settings: Settings, db: Database) -> None:
    hold = NativeApproval("q1", "question", "AskUser", "Which one?", options=("a",))
    manager, _opened = await native_manager(settings, db, [[[TextDelta("b", "Half an answer"), hold, TurnEnded()]]])
    state = await manager.create_session("native")
    session_id = state.session.id
    run_id = await manager.submit(session_id, "go")
    await until(lambda: state.pending is not None, "the question card")
    await manager.close()  # the process goes down with the turn open
    row = await db.fetchone("SELECT open_run_id FROM native_sessions WHERE session_id = ?", (session_id,))
    assert row is not None and row["open_run_id"] == run_id

    again, reopened = await native_manager(settings, db, [[[TextDelta("b", "back"), TurnEnded()]]])
    try:
        resumed = await again.resume_unfinished()
        assert run_id not in resumed and not reopened  # nothing was driven
        run = await db.fetchone("SELECT status FROM runs WHERE id = ?", (run_id,))
        assert run is not None and run["status"] == "cancelled"
        row = await db.fetchone("SELECT open_run_id, provider_session_id FROM native_sessions WHERE session_id = ?", (session_id,))
        assert row is not None and row["open_run_id"] == "" and row["provider_session_id"] == f"fake-{session_id}"
        assert await db.fetchone("SELECT 1 FROM pending_questions WHERE session_id = ?", (session_id,)) is None
        transcript = await again.transcript(session_id)
        assert "restarted while Claude Code was answering" in "".join(block.text for block in transcript[-1].content_blocks if isinstance(block, TextBlock))
        assert any(isinstance(block, TextBlock) and block.text == "Half an answer" for message in transcript for block in message.content_blocks)
        # The next message goes on in the client's own session.
        await again.submit(session_id, "go on")
        await settled(again, session_id)
        assert reopened[0].started is not None and reopened[0].started.resume_id == f"fake-{session_id}"
    finally:
        await again.close()


async def test_a_change_of_model_within_a_vendor_is_made_in_place(settings: Settings, db: Database) -> None:
    manager, opened = await native_manager(settings, db, [[[TextDelta("b", "one"), TurnEnded()], [TextDelta("b", "two"), TurnEnded()]]])
    try:
        state = await manager.create_session("native")
        await manager.submit(state.session.id, "first")
        await settled(manager, state.session.id)
        await manager.set_model(state.session.id, preset="native-claude.model-b")
        await manager.submit(state.session.id, "second")
        await settled(manager, state.session.id)
        assert len(opened) == 1 and ("set_model", ("model-b", "medium")) in opened[0].calls
    finally:
        await manager.close()


async def test_a_change_of_vendor_opens_a_new_client_with_a_summary_of_the_chat(settings: Settings, db: Database) -> None:
    manager, opened = await native_manager(settings, db, [[[TextDelta("b", "The port is 8080."), TurnEnded()]], [[TextDelta("b", "Noted."), TurnEnded()]]])
    try:
        async def summary(state: Any, history: Any, instructions: str = "", **_: Any) -> str:
            return "The operator asked for the port; it is 8080."

        manager.summarise_with_fallback = summary  # type: ignore[method-assign]
        state = await manager.create_session("native")
        session_id = state.session.id
        await manager.submit(session_id, "which port?")
        await settled(manager, session_id)
        await manager.set_model(session_id, preset=CODEX)
        await manager.submit(session_id, "use it")
        await settled(manager, session_id)
        assert [adapter.vendor for adapter in opened] == ["claude", "codex"]
        assert ("close", None) in opened[0].calls
        assert opened[1].started is not None and opened[1].started.resume_id is None
        text = prompt_text(opened[1])
        assert HISTORY_OPEN in text and "it is 8080" in text and text.endswith("use it")
        row = await db.fetchone("SELECT vendor FROM native_sessions WHERE session_id = ?", (session_id,))
        assert row is not None and row["vendor"] == "codex"
    finally:
        await manager.close()


async def test_a_summary_nobody_could_write_falls_back_to_the_end_of_the_chat(settings: Settings, db: Database) -> None:
    manager, opened = await native_manager(settings, db, [[[TextDelta("b", "The port is 8080."), TurnEnded()]], [[TurnEnded()]]])
    try:
        async def nobody(*_: Any, **__: Any) -> str:
            raise RuntimeError("no model could summarise")

        manager.summarise_with_fallback = nobody  # type: ignore[method-assign]
        state = await manager.create_session("native")
        await manager.submit(state.session.id, "which port?")
        await settled(manager, state.session.id)
        await manager.set_model(state.session.id, preset=CODEX)
        await manager.submit(state.session.id, "use it")
        await settled(manager, state.session.id)
        text = prompt_text(opened[1])
        assert "Operator: which port?" in text and "Assistant: The port is 8080." in text
    finally:
        await manager.close()


async def test_a_turn_the_core_ran_in_between_ends_the_clients_own_memory_of_the_chat(settings: Settings, db: Database) -> None:
    manager, opened = await native_manager(settings, db, [[[TextDelta("b", "native one"), TurnEnded()]], [[TextDelta("b", "native two"), TurnEnded()]]])
    try:
        async def summary(*_: Any, **__: Any) -> str:
            return "A native turn, then a turn the core ran."

        manager.summarise_with_fallback = summary  # type: ignore[method-assign]
        provider = ScriptedProvider([{"text": "core answer"}])
        core_rungs = manager.providers.rungs_for
        manager.providers.rungs_for = lambda config, preset_id=None: [(provider, "scripted-model")] if preset_id == "deepseek.deepseek-v4-flash" else core_rungs(config, preset_id)  # type: ignore[method-assign]
        state = await manager.create_session("native")
        session_id = state.session.id
        await manager.submit(session_id, "first")
        await settled(manager, session_id)
        await manager.set_model(session_id, preset="deepseek.deepseek-v4-flash")
        await manager.submit(session_id, "second, on the core")
        await settled(manager, session_id)
        assert ("close", None) in opened[0].calls
        # The core read the native turn from the stored history.
        said = [message.text for message in provider.requests[0].messages]
        assert any("native one" in text for text in said)
        await manager.set_model(session_id, preset=CLAUDE)
        await manager.submit(session_id, "third")
        await settled(manager, session_id)
        assert len(opened) == 2 and opened[1].started is not None and opened[1].started.resume_id is None
        assert HISTORY_OPEN in prompt_text(opened[1])
    finally:
        await manager.close()


async def test_a_vendor_set_to_the_direct_route_does_not_start_its_client(settings: Settings, db: Database) -> None:
    manager, opened = await native_manager(settings, db, [[[TurnEnded()]]])
    try:
        seen = Recorder(manager)
        await manager.native.set_mode("claude", "direct", acknowledged=True)
        state = await manager.create_session("native")
        await manager.submit(state.session.id, "hello")
        await settled(manager, state.session.id)
        assert not opened and "direct route" in seen.of("error")[0]["message"]
        assert seen.of("run_settled")[0]["status"] == "failed"
    finally:
        await manager.close()


async def test_idle_clients_are_closed(settings: Settings, db: Database) -> None:
    manager, opened = await native_manager(settings, db, [[[TurnEnded()]]])
    try:
        state = await manager.create_session("native")
        await manager.submit(state.session.id, "hello")
        await settled(manager, state.session.id)
        assert state.session.id in manager.native.clients
        manager.native.idle_seconds = 0.0
        await manager.native._close_idle()  # noqa: SLF001 — what the reaper runs on its timer
        assert state.session.id not in manager.native.clients and ("close", None) in opened[0].calls
    finally:
        await manager.close()


async def test_a_usage_report_with_no_counts_writes_no_row(settings: Settings, db: Database) -> None:
    script = [Usage(0, 0, raw={"used": 1200, "size": 200000}), TextDelta("b", "Hi."), Usage(40, 7, 100, 0, raw={}), TurnEnded()]
    manager, _ = await native_manager(settings, db, [[script]])
    try:
        state = await manager.create_session("native")
        await manager.submit(state.session.id, "hello")
        await settled(manager, state.session.id)
        rows = await db.fetchall("SELECT input_tokens, output_tokens, cost_usd FROM usage_events WHERE session_id = ? AND purpose = 'native'", (state.session.id,))
        assert [(row["input_tokens"], row["output_tokens"], row["cost_usd"]) for row in rows] == [(140, 7, 0.0)]
    finally:
        await manager.close()


async def test_a_turn_the_client_refused_ends_failed_and_the_conversation_goes_on(settings: Settings, db: Database) -> None:
    # A refusal is a failure with no end of turn after it; the next message takes the same conversation up.
    manager, opened = await native_manager(settings, db, [[[TextDelta("b", "One."), TurnEnded()], [Failed("the prompt was refused")]], [[TextDelta("b", "Three."), TurnEnded()]]])
    try:
        state = await manager.create_session("native")
        session_id = state.session.id
        for text in ("first", "second"):
            await manager.submit(session_id, text)
            await settled(manager, session_id)
        runs = await db.fetchall("SELECT status FROM runs WHERE session_id = ? ORDER BY created_at, rowid", (session_id,))
        assert [row["status"] for row in runs] == ["completed", "error"]
        row = await db.fetchone("SELECT provider_session_id, open_run_id FROM native_sessions WHERE session_id = ?", (session_id,))
        assert row["provider_session_id"] == f"fake-{session_id}" and row["open_run_id"] == ""
        await manager.submit(session_id, "third")
        await settled(manager, session_id)
        assert opened[1].started is not None and opened[1].started.resume_id == f"fake-{session_id}"
        assert HISTORY_OPEN not in prompt_text(opened[1], 0)
    finally:
        await manager.close()


async def test_a_conversation_that_fails_the_moment_it_is_resumed_is_started_anew(settings: Settings, db: Database) -> None:
    manager, opened = await native_manager(settings, db, [[[TextDelta("b", "One."), TurnEnded()]], [[Failed("no such conversation")]], [[TextDelta("b", "Three."), TurnEnded()]]])
    try:
        state = await manager.create_session("native")
        session_id = state.session.id
        await manager.submit(session_id, "first")
        await settled(manager, session_id)
        await manager.native.close(session_id)
        await manager.submit(session_id, "second")
        await settled(manager, session_id)
        assert opened[1].started is not None and opened[1].started.resume_id == f"fake-{session_id}"
        row = await db.fetchone("SELECT provider_session_id FROM native_sessions WHERE session_id = ?", (session_id,))
        assert row["provider_session_id"] == ""
        await manager.submit(session_id, "third")
        await settled(manager, session_id)
        # Not resumed a second time: a new conversation, told what the chat has said so far.
        assert opened[2].started is not None and opened[2].started.resume_id is None
        assert HISTORY_OPEN in prompt_text(opened[2], 0) and "third" in prompt_text(opened[2], 0)
    finally:
        await manager.close()
