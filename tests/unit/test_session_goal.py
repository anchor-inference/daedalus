"""A chat's goal: set with /goal, worked toward across turns, judged after each one, and stopped where it
must stop — reached, out of reach, at a cap, by the operator, by a question or an approval it may not
answer for them, or by a risky turn. Each end-to-end case runs real turns on a scripted provider and a
scripted judge."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from protocore.contracts.types import Message, MessageRole, TextBlock, ToolResultBlock, ToolUseBlock

from daedalus.config import PolicyRuleConfig, Settings, _autopilot_to_goal
from daedalus.extensions import commands as slash
from daedalus.extensions import questions, session_goal, side_questions
from daedalus.extensions.notifications import ActionConflict
from daedalus.host import goal_judge as judge
from daedalus.host.session_runner import SessionManager
from daedalus.providers.wire import messages_to_wire
from daedalus.stores.database import Database, _goals_replace_autopilot
from tests.support.waiting import until_await
from tests.unit.test_session_runner import ScriptedProvider, _manager

GO = '{"verdict": "continue", "next_step": "now run the tests", "progress": "parser written, tests not run"}'
DONE = '{"verdict": "done", "summary": "the parser is in and its tests pass"}'


def tool_then(text: str) -> list[dict[str, Any]]:
    """One turn of work: a harmless command, then the answer."""
    return [{"tool": "Exec", "args": {"command": f"echo {text.split()[0]}"}}, {"text": text}]


# -- the judge's answer ----------------------------------------------------------------------------


def test_each_verdict_is_read_and_anything_else_is_none() -> None:
    assert judge.parse(GO) == judge.Verdict("continue", next_step="now run the tests", progress="parser written, tests not run")
    assert judge.parse(f"```json\n{DONE}\n```") == judge.Verdict("done", summary="the parser is in and its tests pass")
    assert judge.parse('{"verdict": "impossible", "reason": "no  access"}') == judge.Verdict("impossible", reason="no access")
    assert judge.parse('Sure: {"verdict": "ask", "question": "Which branch?"} ok').question == "Which branch?"  # type: ignore[union-attr]
    # The judge is never asked for a choice: a goal already says which way the work goes.
    for bad in ("", "no json", '{"verdict": "continue"}', '{"verdict": "ask", "question": ""}', '{"verdict": "impossible"}', '{"verdict": "explode"}',
                "[1, 2]", json.dumps({"verdict": "choice", "options": [{"label": "a", "next_step": "x"}, {"label": "b", "next_step": "y"}]})):
        assert judge.parse(bad) is None, bad


def test_the_request_puts_the_goal_before_the_conversation() -> None:
    text = judge.request("all tests pass", ["Operator: go", "Agent: done step one"], style="STYLE BLOCK", turns=1, allowed=20)
    assert text.startswith("STYLE BLOCK") and text.index("all tests pass") < text.index("Operator: go") and "1 of at most 20" in text
    assert "STYLE" not in judge.INSTRUCTIONS and "is not evidence" in judge.INSTRUCTIONS


# -- a session with a goal ---------------------------------------------------------------------------


class Notes:
    """The notifications service as the goal uses it: what was posted and what was resolved."""

    def __init__(self) -> None:
        self.posted: list[Any] = []
        self.resolved: list[str] = []
        self.resolvers: dict[str, Any] = {}

    def language(self) -> str:
        return "en"

    async def post(self, draft: Any, *, force: bool = False) -> None:
        self.posted.append(draft)

    async def resolve(self, ref: str, resolution: str, *, via: str) -> int:
        self.resolved.append(ref)
        return 1

    def register_resolver(self, prefix: str, resolver: Any) -> None:
        self.resolvers[prefix] = resolver


@pytest.fixture
async def rig(settings: Settings, db: Database) -> Any:
    provider = ScriptedProvider([])
    manager = await _manager(settings, db, provider)
    # The stall rule has a test of its own; the others answer without a tool now and then.
    manager.config.goal.stall_turns = 20
    verdicts: list[str] = []
    asked: list[dict[str, Any]] = []

    async def small_model(prompt: str, preset: str, *, purpose: str, session_id: str | None = None, max_tokens: int = 200,
                          temperature: float = 0.0, instructions: str = "", effort: str = "") -> str:
        asked.append({"prompt": prompt, "purpose": purpose, "instructions": instructions, "effort": effort})
        return verdicts.pop(0) if verdicts else DONE

    manager.small_model = small_model  # type: ignore[method-assign]
    app = SimpleNamespace(settings=settings, config=manager.config, db=db, manager=manager, front=None, extensions={}, guard=None, notifications=Notes())
    await side_questions.install(app)  # type: ignore[arg-type]
    await session_goal.install(app)  # type: ignore[arg-type]
    service: session_goal.SessionGoals = app.extensions[session_goal.SERVICE]
    yield SimpleNamespace(app=app, manager=manager, provider=provider, service=service, verdicts=verdicts, asked=asked)
    await service.close()
    await manager.close()


async def quiet(r: Any) -> None:
    """No run is going and no judge is thinking: what the goal does after this is done."""
    async def idle() -> bool:
        return not r.service._tasks and not any(s.running or (s.housekeeping is not None and not s.housekeeping.done()) for s in r.manager._states.values())

    await until_await(idle, "the session and its goal settled")


async def user_rows(manager: SessionManager, sid: str) -> list[Message]:
    return [m for m in await manager.sessions.list_transcript(sid, limit=1000) if m.role is MessageRole.user]


async def events(manager: SessionManager, sid: str) -> list[str]:
    rows = await manager.sessions.list_transcript(sid, limit=1000)
    return [m.metadata[session_goal.EVENT_KEY]["event"] for m in rows if session_goal.EVENT_KEY in m.metadata]


def marked(rows: list[Message], kind: str) -> list[Message]:
    return [m for m in rows if (m.metadata.get(session_goal.MARK_KEY) or {}).get("kind") == kind]


def text_of(message: Message) -> str:
    return "".join(b.text for b in message.content_blocks if isinstance(b, TextBlock))


async def chat(r: Any) -> str:
    return (await r.manager.create_session("chat")).session.id


async def test_a_goal_goes_on_for_several_turns_until_the_judge_finds_it_reached(rig: Any) -> None:
    rig.provider.script += tool_then("wrote the parser") + tool_then("tests run: 3 failed") + tool_then("all 40 tests pass")
    rig.verdicts += [GO, '{"verdict": "continue", "next_step": "fix the three failures", "progress": "3 tests fail"}', DONE]
    sid = await chat(rig)
    answer = await slash.run_command(rig.app, sid, "/goal the parser handles every example and its tests pass")  # type: ignore[arg-type]
    assert answer.startswith("🎯 Goal set") and "20 turns" in answer
    await quiet(rig)
    rows = await user_rows(rig.manager, sid)
    # The objective went in as the operator's own message, marked; the judge's two steps as the goal's turns.
    [opening] = marked(rows, "set")
    assert opening.metadata["daedalus.origin"] == "operator" and "every example" in text_of(opening)
    steps = marked(rows, "continue")
    assert [m.metadata["daedalus.origin"] for m in steps] == ["goal", "goal"]
    assert [m.metadata[session_goal.MARK_KEY]["turn"] for m in steps] == [1, 2]
    assert "now run the tests" in text_of(steps[0]) and "fix the three failures" in text_of(steps[1])
    # Every turn the agent read carried the goal in its turn context.
    wire = [await messages_to_wire(request.messages) for request in rig.provider.requests]
    assert all("set a goal for this chat with /goal" in json.dumps(w[-1]) or w[-1].get("role") == "tool" for w in wire)
    # Three judge calls, each reading the goal, all booked under the goal's label.
    assert len(rig.asked) == 3 and all(a["purpose"] == judge.PURPOSE and "every example" in a["prompt"] for a in rig.asked)
    assert "Goal step: now run the tests" in rig.asked[-1]["prompt"]
    goal = await rig.service.view(sid)
    assert goal is not None and goal["status"] == "done" and goal["turns"] == 2 and goal["note"] == "the parser is in and its tests pass"
    assert await events(rig.manager, sid) == ["done"]
    [note] = [d for d in rig.app.notifications.posted if d.kind == "goal"]
    assert note.title == "Goal reached: chat" and note.dedupe_key == f"run:{sid}" and note.tone == "ok"
    # Done is done: a later turn of the operator's is not judged.
    rig.provider.script.append({"text": "hello"})
    await rig.manager.submit(sid, "thanks")
    await quiet(rig)
    assert len(rig.asked) == 3


async def test_the_continuation_keeps_the_sessions_prefix(rig: Any) -> None:
    rig.provider.script += tool_then("first") + tool_then("second")
    rig.verdicts += [GO, DONE]
    sid = await chat(rig)
    await rig.service.set(sid, "a goal", via="app")
    await quiet(rig)
    requests = rig.provider.requests
    first, second = await messages_to_wire(requests[1].messages), await messages_to_wire(requests[2].messages)
    # What goes over the wire for the goal's turn begins with every message the first turn sent, byte for
    # byte: the judge touched nothing, and the continuation only added at the end.
    assert json.dumps(second[: len(first)], sort_keys=True) == json.dumps(first, sort_keys=True)
    assert "now run the tests" in json.dumps(second[len(first):])


async def test_a_cap_stops_it_with_the_next_step_named_and_resume_starts_afresh(rig: Any) -> None:
    rig.manager.config.goal.max_turns = 2
    rig.provider.script += tool_then("one") + tool_then("two") + tool_then("three") + tool_then("four")
    rig.verdicts += [GO, GO, '{"verdict": "continue", "next_step": "and lint", "progress": "close"}']
    sid = await chat(rig)
    await rig.service.set(sid, "ship it", via="app")
    await quiet(rig)
    goal = await rig.service.view(sid)
    assert goal is not None and goal["status"] == "capped" and goal["turns"] == 2
    assert "2 turns by itself" in goal["note"] and "and lint" in goal["note"]
    assert len(marked(await user_rows(rig.manager, sid), "continue")) == 2
    assert await events(rig.manager, sid) == ["capped"]
    assert rig.app.notifications.posted[-1].title == "Goal stopped at its limit: chat"
    # Resumed, it has its turns again and goes on at once with a turn of its own.
    rig.verdicts.append(DONE)
    assert await slash.run_command(rig.app, sid, "/goal resume") == "Goal resumed."  # type: ignore[arg-type]
    await quiet(rig)
    goal = await rig.service.view(sid)
    assert goal is not None and goal["status"] == "done" and goal["turns"] == 0
    [resumed] = marked(await user_rows(rig.manager, sid), "resume")
    assert resumed.metadata["daedalus.origin"] == "goal" and text_of(resumed).startswith("Go on toward the goal.")
    assert await events(rig.manager, sid) == ["capped", "resumed", "done"]


async def test_turns_that_call_no_tool_stop_it_as_stalled(rig: Any) -> None:
    rig.manager.config.goal.stall_turns = 2
    rig.provider.script += [{"text": "I will look into it"}, {"text": "still thinking"}, {"text": "thinking more"}]
    rig.verdicts += [GO, GO, GO]
    sid = await chat(rig)
    await rig.service.set(sid, "fix it", via="app")
    await quiet(rig)
    goal = await rig.service.view(sid)
    # The operator's own turn does not count; the goal's own two quiet turns do, and the judge's third step is not sent.
    assert goal is not None and goal["status"] == "capped" and "called no tool" in goal["note"] and goal["turns"] == 2


async def test_an_approval_holds_it_and_the_allowed_run_is_judged(rig: Any) -> None:
    rig.manager.config.policy.rules = [PolicyRuleConfig(id="ask.echo", tool="Exec", pattern="approved-once", action="ask")]
    rig.provider.script += [
        {"tool": "Exec", "args": {"command": "echo approved-once"}}, {"text": "That command needs your approval."},
        {"tool": "Exec", "args": {"command": "echo approved-once"}}, {"text": "done, it ran"},
        {"tool": "Exec", "args": {"command": "echo check"}}, {"text": "checked"},
    ]
    rig.verdicts += [GO, DONE]
    sid = await chat(rig)
    await rig.service.set(sid, "run the approved command", via="app")
    await quiet(rig)
    state = await rig.manager.get_state(sid)
    assert state is not None and state.metadata.get("policy_pending")
    # The turn ended with the request open: no judge was asked, and the goal shows it waits for the operator.
    assert rig.asked == []
    goal = await rig.service.view(sid)
    assert goal is not None and goal["status"] == "active" and goal["waiting"] is True
    key = next(iter(state.metadata["policy_pending"]))
    await rig.manager.grant(sid, key, via="app")
    await quiet(rig)
    # The Allow resumed the run; its end was judged and the goal went on, then was reached.
    assert len(rig.asked) == 2
    assert len(marked(await user_rows(rig.manager, sid), "continue")) == 1
    goal = await rig.service.view(sid)
    assert goal is not None and goal["status"] == "done"


async def test_a_question_of_the_agents_parks_it_until_answered(rig: Any) -> None:
    rig.provider.script += [
        {"tool": "AskUser", "args": {"questions": [{"question": "Which database?", "options": [{"label": "SQLite"}, {"label": "Postgres"}]}]}},
        {"text": "using SQLite"},
    ]
    sid = await chat(rig)
    await rig.service.set(sid, "set up storage", via="app")
    await quiet(rig)
    assert rig.asked == [] and (await rig.service.view(sid))["waiting"] is True  # type: ignore[index]
    await rig.manager.answer(sid, [{"selected": ["SQLite"]}], via="app")
    await quiet(rig)
    assert len(rig.asked) == 1 and (await rig.service.view(sid))["status"] == "done"  # type: ignore[index]


async def test_clear_ends_it_and_nothing_more_is_judged(rig: Any) -> None:
    rig.provider.script += tool_then("partly done") + [{"text": "ok"}]
    rig.verdicts.append('{"verdict": "ask", "question": "Keep the old API?"}')
    sid = await chat(rig)
    await rig.service.set(sid, "migrate the API", via="app")
    await quiet(rig)
    [ask] = await questions.waiting(rig.app, session_id=sid)
    assert ask["asker"] == "goal" and not ask["files"]
    assert await slash.run_command(rig.app, sid, "/goal clear") == "Goal cleared."  # type: ignore[arg-type]
    assert await rig.service.view(sid) is None
    # Its question is taken back, and a later turn is not judged.
    assert await questions.waiting(rig.app, session_id=sid) == []
    await rig.manager.submit(sid, "something else")
    await quiet(rig)
    assert len(rig.asked) == 1 and await events(rig.manager, sid) == ["cleared"]
    assert "No goal" in await slash.run_command(rig.app, sid, "/goal")  # type: ignore[arg-type]


async def test_stop_pauses_it_and_pause_and_resume_are_the_operators(rig: Any) -> None:
    sid = await chat(rig)
    await rig.service.set(sid, "long work", via="app")
    await quiet(rig)
    await rig.service.resume(sid, via="app")  # done by the default verdict: resumed, it goes on
    await quiet(rig)
    await rig.manager.db.execute("UPDATE session_goals SET status = 'active' WHERE session_id = ?", (sid,))
    await rig.service.on_run_finished(sid, "r-stopped", "cancelled")
    goal = await rig.service.view(sid)
    assert goal is not None and goal["status"] == "paused" and goal["note"] == "the run was stopped"
    assert await slash.run_command(rig.app, sid, "/goal pause") == "No active goal to pause."  # type: ignore[arg-type]
    shown = await slash.run_command(rig.app, sid, "/goal")  # type: ignore[arg-type]
    assert "Goal (paused): long work" in shown and "/goal resume" in shown
    # While paused, a finished turn is not judged.
    asked = len(rig.asked)
    rig.provider.script.append({"text": "hi"})
    await rig.manager.submit(sid, "unrelated")
    await quiet(rig)
    assert len(rig.asked) == asked


async def test_an_answer_to_its_question_goes_in_as_the_operators_words(rig: Any) -> None:
    rig.provider.script += tool_then("looked") + tool_then("used SQLite")
    rig.verdicts.append('{"verdict": "ask", "question": "Which database?"}')
    sid = await chat(rig)
    await rig.service.set(sid, "set up storage", via="app")
    await quiet(rig)
    [ask] = await questions.waiting(rig.app, session_id=sid)
    done = await questions.answer(rig.app, [{"ask_id": ask["id"], "text": "SQLite"}], project_id=None, via="app", session_id=sid)
    assert done["results"][0]["delivered"] is True
    await quiet(rig)
    [answer] = marked(await user_rows(rig.manager, sid), "answer")
    assert answer.metadata["daedalus.origin"] == "operator" and answer.metadata[session_goal.MARK_KEY]["question"] == "Which database?"
    assert (await rig.service.view(sid))["status"] == "done"  # type: ignore[index]


async def test_it_is_for_ordinary_chats_and_refuses_what_it_cannot_take(rig: Any) -> None:
    plain = await chat(rig)
    sub = await rig.manager.create_session("sub", metadata={"subagent_of": plain})
    with pytest.raises(session_goal.Refused):
        await rig.service.set(sub.session.id, "anything", via="app")
    with pytest.raises(ValueError, match="role of its own"):
        await slash.run_command(rig.app, sub.session.id, "/goal anything")  # type: ignore[arg-type]
    with pytest.raises(session_goal.Refused):
        await rig.service.set(plain, "x" * (judge.OBJECTIVE_MAX + 1), via="app")
    # A chat without a goal is never judged.
    rig.provider.script.append({"text": "hi"})
    await rig.manager.submit(plain, "hi")
    await quiet(rig)
    assert rig.asked == []


async def test_a_message_written_while_it_judged_wins(rig: Any) -> None:
    sid = await chat(rig)
    rig.verdicts.append(GO)
    rig.provider.script += tool_then("first")
    await rig.service.set(sid, "a goal", via="app")
    await quiet(rig)

    async def small_model(prompt: str, preset: str, **_: Any) -> str:
        await rig.manager.sessions.append_transcript(sid, [Message(role=MessageRole.user, content_blocks=[TextBlock(text="wait")], metadata={"daedalus.origin": "operator"})])
        return GO

    await rig.manager.db.execute("UPDATE session_goals SET status = 'active' WHERE session_id = ?", (sid,))
    rig.manager.small_model = small_model
    assert await rig.service.judge(sid, "r-late") == "skipped:newer"
    assert await rig.service.judge(sid, "r-late") == "skipped:judged"


async def test_a_restart_closes_what_it_caught_pauses_its_goal_and_replays_nothing(rig: Any) -> None:
    manager, service = rig.manager, rig.service
    sid = await chat(rig)
    await service.set(sid, "a goal", via="app")
    await quiet(rig)
    await manager.db.execute("UPDATE session_goals SET status = 'active' WHERE session_id = ?", (sid,))
    goal_id = (await service.get(sid))["id"]  # type: ignore[index]
    now = "2026-01-01T00:00:00+00:00"
    for decision, state, key in (("d-judging", "judging", None), ("d-unknown", "admitting", "goal:d-unknown"), ("d-placed", "admitting", "goal:d-placed")):
        await manager.db.execute(
            "INSERT INTO goal_decisions(id, session_id, goal_id, run_id, state, admission_key, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (decision, sid, goal_id, f"run-{decision}", state, key, now, now),
        )
    await manager.live.accept(sid, "goal:d-placed", "input", {"text": "x"})
    await manager.live.consume(sid, "goal:d-placed", run_id="r", step_id="start", message_seq=None)
    before = len(await user_rows(manager, sid))
    await service.recover()
    rows = {r["id"]: r["state"] for r in await manager.db.fetchall("SELECT id, state FROM goal_decisions WHERE id LIKE 'd-%'")}
    assert rows == {"d-judging": "abandoned", "d-unknown": "abandoned", "d-placed": "admitted"}
    assert len(await user_rows(manager, sid)) == before
    goal = await service.view(sid)
    assert goal is not None and goal["status"] == "paused" and "restarted" in goal["note"]


async def test_telegram_runs_the_same_command_and_the_palette_offers_it(rig: Any) -> None:
    sid = await chat(rig)
    state = await rig.manager.get_state(sid)
    said: list[str] = []

    class Typed:
        async def answer(self, text: str) -> None:
            said.append(text)

    async def session_for(_: Any) -> Any:
        return state

    rig.app.front = SimpleNamespace(_session_for_message=session_for)
    await rig.service.on_telegram_command(Typed(), SimpleNamespace(args="clear"))
    rig.provider.script += tool_then("tidied")
    await rig.service.on_telegram_command(Typed(), SimpleNamespace(args="tidy the README"))
    await quiet(rig)
    assert said[0] == "This chat has no goal." and said[1].startswith("🎯 Goal set")
    [opening] = marked(await user_rows(rig.manager, sid), "set")
    assert text_of(opening).startswith("tidy the README") and (await rig.service.view(sid))["status"] == "done"  # type: ignore[index]
    # The palette lists /goal where the extension runs, and not where it does not.
    assert "goal" in {c.name for c in slash.available(rig.app)}  # type: ignore[arg-type]
    assert "goal" not in {c.name for c in slash.available(SimpleNamespace(extensions={}))}  # type: ignore[arg-type]


# -- the fixed risk check ----------------------------------------------------------------------------


async def risky_run(manager: SessionManager, sid: str, run_id: str, *calls: tuple[str, dict[str, Any]]) -> None:
    """A finished run's rows as the session writes them: each call and its result, under the run's id."""
    rows: list[Message] = []
    for index, (name, arguments) in enumerate(calls):
        call_id = f"{run_id}-{index}"
        rows.append(Message(role=MessageRole.assistant, content_blocks=[ToolUseBlock(tool_call_id=call_id, name=name, arguments_json=json.dumps(arguments))],
                            metadata={"daedalus.run_id": run_id}))
        rows.append(Message(role=MessageRole.tool, content_blocks=[ToolResultBlock(tool_call_id=call_id, content="ok")], metadata={"daedalus.run_id": run_id}))
    rows.append(Message(role=MessageRole.assistant, content_blocks=[TextBlock(text="done")], metadata={"daedalus.run_id": run_id}))
    await manager.sessions.append_transcript(sid, rows)


RESTART = ("Exec", {"command": "docker compose -f deploy/compose.yaml up -d"})
OUTSIDE = ("Write", {"path": "/var/tmp/elsewhere.txt", "content": "x"})


async def active_goal(r: Any, objective: str = "deploy the fix") -> str:
    """A chat whose goal is active and whose turns have settled, for the checks below to judge runs in."""
    sid = await chat(r)
    r.provider.script.append({"text": "on it"})
    await r.service.set(sid, objective, via="app")
    await quiet(r)
    await r.manager.db.execute("UPDATE session_goals SET status = 'active', note = '' WHERE session_id = ?", (sid,))
    return sid


async def test_a_risky_turn_stops_without_asking_the_judge_and_continue_sends_one_turn(rig: Any) -> None:
    sid = await active_goal(rig)
    judged = len(rig.asked)
    await risky_run(rig.manager, sid, "r-risk", ("Write", {"path": "notes.md", "content": "x"}), RESTART)
    assert await rig.service.judge(sid, "r-risk") == "risk"
    assert len(rig.asked) == judged  # no model was asked whether the turn was fine
    [waiting] = await questions.waiting(rig.app, session_id=sid)
    assert waiting["options"] == ["Continue", "Continue, allow this for the goal"] and waiting["asker"] == "goal"
    assert "docker compose -f deploy/compose.yaml up -d" in waiting["text"] and "Files changed: 1 — notes.md" in waiting["text"]
    note = rig.app.notifications.posted[-1]
    assert note.title.startswith("The goal of chat stopped") and [a.id for a in note.actions] == ["opt:0", "opt:1", "open"]
    row = await rig.manager.db.fetchone("SELECT id FROM goal_decisions WHERE run_id = 'r-risk'")
    decision = await rig.service.decision(str(row["id"]))
    assert decision is not None and [f["kind"] for f in decision["detail"]["risk"]["findings"]] == ["containers"]
    # While the stop waits, nothing goes on by itself.
    await risky_run(rig.manager, sid, "r-while", ("Exec", {"command": "ls"}))
    assert await rig.service.judge(sid, "r-while") == "skipped:question"
    # Continue: one turn, marked as the operator's choice, allowing nothing — however often the tap arrives.
    rig.provider.script.append({"text": "went on"})
    results = await asyncio.gather(rig.service.choose(str(row["id"]), 0, via="telegram"), rig.service.choose(str(row["id"]), 0, via="notification"),
                                   return_exceptions=True)
    assert sorted(type(r).__name__ for r in results) == ["ActionConflict", "str"]
    with pytest.raises(ActionConflict):
        await rig.service.choose(str(row["id"]), 1, via="telegram")
    await quiet(rig)
    [sent] = marked(await user_rows(rig.manager, sid), "choice")
    assert "Go on with the task" in text_of(sent) and "allow" not in sent.metadata[session_goal.MARK_KEY]
    # So the same kind of action stops the goal again.
    await rig.manager.db.execute("UPDATE session_goals SET status = 'active' WHERE session_id = ?", (sid,))
    await risky_run(rig.manager, sid, "r-again", RESTART)
    assert await rig.service.judge(sid, "r-again") == "risk"


async def test_allowing_a_kind_lasts_for_the_rest_of_the_goal(rig: Any) -> None:
    sid = await active_goal(rig)
    await risky_run(rig.manager, sid, "r-1", RESTART)
    assert await rig.service.judge(sid, "r-1") == "risk"
    row = await rig.manager.db.fetchone("SELECT id FROM goal_decisions WHERE run_id = 'r-1'")
    [ask] = await questions.waiting(rig.app, session_id=sid)
    rig.provider.script.append({"text": "went on"})
    done = await questions.answer(rig.app, [{"ask_id": ask["id"], "selected": ["Continue, allow this for the goal"]}], project_id=None, via="app", session_id=sid)
    assert done["results"][0]["delivered"] is True
    await quiet(rig)
    [sent] = [m for m in await user_rows(rig.manager, sid) if (m.metadata.get(session_goal.MARK_KEY) or {}).get("decision") == row["id"]]
    assert sent.metadata[session_goal.MARK_KEY]["allow"] == ["containers"]
    # Containers are allowed for the rest of this goal; another kind still stops it.
    await rig.manager.db.execute("UPDATE session_goals SET status = 'active' WHERE session_id = ?", (sid,))
    await risky_run(rig.manager, sid, "r-2", RESTART)
    assert await rig.service.judge(sid, "r-2") == "done"
    await rig.manager.db.execute("UPDATE session_goals SET status = 'active' WHERE session_id = ?", (sid,))
    await risky_run(rig.manager, sid, "r-3", RESTART, OUTSIDE)
    assert await rig.service.judge(sid, "r-3") == "risk"
    # A new goal starts with nothing allowed.
    await rig.service.clear(sid, via="app")
    rig.provider.script.append({"text": "ok"})
    await rig.service.set(sid, "another goal", via="app")
    await quiet(rig)
    await rig.manager.db.execute("UPDATE session_goals SET status = 'active' WHERE session_id = ?", (sid,))
    await risky_run(rig.manager, sid, "r-4", RESTART)
    assert await rig.service.judge(sid, "r-4") == "risk"


async def test_the_check_can_be_switched_off_and_the_judge_thinks_as_settings_say(rig: Any) -> None:
    rig.manager.config.goal_risk.enabled = False
    rig.manager.config.goal.effort = "medium"
    sid = await active_goal(rig)
    await risky_run(rig.manager, sid, "r-off", RESTART)
    assert await rig.service.judge(sid, "r-off") == "done"
    assert rig.asked and all(call["effort"] == "medium" for call in rig.asked)


# -- what autopilot left behind ------------------------------------------------------------------------


async def test_autopilot_state_carries_over_to_nothing(rig: Any) -> None:
    db = rig.manager.db
    sid = await chat(rig)
    now = "2026-01-01T00:00:00+00:00"
    await db.execute("UPDATE sessions SET metadata = ? WHERE id = ?", (json.dumps({"autopilot": True, "yagni": True}), sid))
    await db.execute(
        "INSERT INTO asks(id, short_id, origin, kind, text, detail_json, routed_to, created_at, routed_at, session_id) "
        "VALUES ('a1', 'q1', 'session', 'question', 'go on?', ?, 'operator', ?, ?, ?)", (json.dumps({"autopilot": "d1"}), now, now, sid),
    )
    await _goals_replace_autopilot(db.conn)
    await _goals_replace_autopilot(db.conn)  # a second run changes nothing
    row = await db.fetchone("SELECT metadata FROM sessions WHERE id = ?", (sid,))
    assert json.loads(row["metadata"]) == {"yagni": True}
    ask = await db.fetchone("SELECT resolved_by, resolution_json FROM asks WHERE id = 'a1'")
    assert ask["resolved_by"] == "system" and "replaced by goals" in ask["resolution_json"]
    assert await db.fetchone("SELECT name FROM sqlite_master WHERE name = 'autopilot_decisions'") is None


def test_the_autopilot_settings_keep_what_means_the_same() -> None:
    raw: dict[str, Any] = {"autopilot": {"enabled": True, "preset": "flash", "effort": "low", "max_continuations": 5, "usd_per_day": 0.5}}
    assert _autopilot_to_goal(raw) is True
    assert raw == {"goal": {"preset": "flash", "effort": "low", "usd_per_day": 0.5}}
    bare: dict[str, Any] = {"autopilot": {"enabled": True}}
    assert _autopilot_to_goal(bare) is True and bare == {}
    assert _autopilot_to_goal(bare) is False
