"""A tool group loaded mid-conversation keeps the prompt prefix: the first tool list stays, changes ride in messages.

Anthropic renders tools before everything else, so the request after a load used to carry a longer
``tools`` and wrote the whole conversation into the cache again (729k tokens in the case that found it).
The proxy now sends the first list unchanged and each change as a ``role: system`` message at the
position it first appeared. The fake upstream here records every body; nothing leaves the process.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from aiohttp.test_utils import TestClient, TestServer

KEYPROXY_DIR = Path(__file__).resolve().parents[2] / "deploy" / "keyproxy"
if str(KEYPROXY_DIR) not in sys.path:
    sys.path.insert(0, str(KEYPROXY_DIR))


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, KEYPROXY_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


_load("subscriptions")
changes = _load("tool_changes")
claude_mod = _load("claude")
proxy = _load("proxy")

MODEL = "claude-opus-5-5"


def _tool(name: str, description: str = "") -> dict[str, Any]:
    return {"type": "function", "function": {"name": name, "description": description or f"{name} does its job.", "parameters": {"type": "object", "properties": {"x": {"type": "string"}}}}}


def _sse(events: list[dict[str, Any]]) -> bytes:
    return "\n".join(line for event in events for line in (f"event: {event['type']}", "data: " + json.dumps(event), "")).encode()


REPLY = [
    {"type": "message_start", "message": {"usage": {"input_tokens": 5, "cache_read_input_tokens": 4000}}},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "ok"}},
    {"type": "content_block_stop", "index": 0},
    {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 1}},
    {"type": "message_stop"},
]


class Upstream:
    """Records each body and beta header; refuses a body with tool changes when told to, as a model without the beta does."""

    def __init__(self, refuse_changes: bool = False) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.betas: list[str] = []
        self.refuse_changes = refuse_changes

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        self.betas.append(request.headers.get("anthropic-beta", ""))
        if self.refuse_changes and changes.carries_changes(body):
            refusal = {"type": "error", "error": {"type": "invalid_request_error", "message": "messages.3: system messages may not carry tool_addition"}}
            return httpx.Response(400, content=json.dumps(refusal).encode(), headers={"content-type": "application/json"})
        return httpx.Response(200, content=_sse(REPLY), headers={"content-type": "text/event-stream"})


class Conversation:
    """One conversation as the bot sends it: OpenAI messages that only grow, and the tool list of the moment."""

    def __init__(self, first: str = "build me a board", model: str = MODEL) -> None:
        self.model = model
        self.messages: list[dict[str, Any]] = [{"role": "system", "content": "Be terse."}, {"role": "user", "content": first}]
        self.calls = 0

    def step(self, tool: str = "Read") -> None:
        """The model called ``tool`` and its result came back."""
        self.calls += 1
        call_id = f"c{self.calls}"
        self.messages.append({"role": "assistant", "content": "", "tool_calls": [{"id": call_id, "type": "function", "function": {"name": tool, "arguments": "{}"}}]})
        self.messages.append({"role": "tool", "tool_call_id": call_id, "content": f"result {self.calls}"})

    def body(self, tools: list[str]) -> dict[str, Any]:
        return {"model": self.model, "stream": True, "messages": [dict(m) for m in self.messages], "tools": [_tool(name) for name in tools]}


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(changes, "_conversations", changes.OrderedDict())
    monkeypatch.setattr(changes, "_refused", set())


async def _post_all(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, upstream: Any, bodies: list[tuple[str, dict[str, Any]]]) -> list[int]:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.delenv("KEYPROXY_AUTH_ANTHROPIC", raising=False)
    monkeypatch.setattr(proxy, "AGENT_API", "")
    monkeypatch.setattr(proxy, "CLAUDE_AUTH", claude_mod.ClaudeAuth(tmp_path / "no-claude.json"))
    app = proxy.make_app()
    await app["client"].aclose()
    app["client"] = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    statuses = []
    async with TestClient(TestServer(app)) as client:
        for path, body in bodies:
            answer = await client.post(path, json=body, headers={"authorization": "Bearer caller-token"})
            await answer.read()
            statuses.append(answer.status)
    return statuses


def _unmarked(value: Any) -> Any:
    return changes._unmarked(value)


def _bytes(value: Any) -> str:
    return json.dumps(_unmarked(value), sort_keys=True)


def _system_changes(body: dict[str, Any]) -> list[tuple[int, list[dict[str, Any]]]]:
    return [(index, message["content"]) for index, message in enumerate(body["messages"]) if message.get("role") == "system"]


async def test_two_loads_keep_tools_and_every_earlier_message_byte_for_byte(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    conversation = Conversation()
    surfaces = [["Read", "Skill"], ["Read", "Skill", "CanvasCreate"], ["Read", "Skill", "CanvasCreate"], ["Read", "Skill", "CanvasCreate", "NoteWrite"], ["Read", "Skill", "CanvasCreate", "NoteWrite"]]
    bodies = []
    for turn, tools in enumerate(surfaces):
        if turn:
            conversation.step("Skill" if turn in (1, 3) else "Read")
        bodies.append(("/anthropic/chat/completions", conversation.body(tools)))
    upstream = Upstream()
    assert await _post_all(monkeypatch, tmp_path, upstream, bodies) == [200] * len(surfaces)

    sent = upstream.bodies
    # The tool list is the first request's in every request, cache marker included.
    assert all(json.dumps(body["tools"], sort_keys=True) == json.dumps(sent[0]["tools"], sort_keys=True) for body in sent)
    assert [tool["name"] for tool in sent[0]["tools"]] == ["Read", "Skill"]
    # Each request's messages start with every message the request before it sent.
    for before, after in zip(sent, sent[1:], strict=False):
        assert _bytes(after["messages"][: len(before["messages"])]) == _bytes(before["messages"])
    # Each load is one system message, put last in the request that first carried the new tool.
    assert _system_changes(sent[0]) == []
    first_load = _system_changes(sent[1])
    assert first_load == [(len(sent[1]["messages"]) - 1, [{"type": "tool_addition", "tool": {"type": "tool_definition", "definition": _unmarked(claude_mod.chat_to_messages(conversation.body(["CanvasCreate"]), login=False)[0]["tools"][0])}}])]
    second_load = _system_changes(sent[3])
    assert second_load[0] == first_load[0]
    assert second_load[1][0] == len(sent[3]["messages"]) - 1
    assert [block["tool"]["definition"]["name"] for block in second_load[1][1]] == ["NoteWrite"]
    assert _system_changes(sent[4])[:2] == second_load
    # The beta goes with the blocks and not before them.
    assert changes.BETA not in upstream.betas[0]
    assert all(changes.BETA in beta for beta in upstream.betas[1:])


async def test_a_refused_change_is_sent_again_whole_and_the_model_is_not_asked_again(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    conversation = Conversation()
    bodies = [("/anthropic/chat/completions", conversation.body(["Read", "Skill"]))]
    conversation.step("Skill")
    bodies.append(("/anthropic/chat/completions", conversation.body(["Read", "Skill", "CanvasCreate"])))
    conversation.step("CanvasCreate")
    bodies.append(("/anthropic/chat/completions", conversation.body(["Read", "Skill", "CanvasCreate", "NoteWrite"])))
    upstream = Upstream(refuse_changes=True)
    with caplog.at_level("WARNING", logger="keyproxy"):
        assert await _post_all(monkeypatch, tmp_path, upstream, bodies) == [200, 200, 200]

    # Second request: refused with the change, served with the whole list; the third goes whole at once.
    assert len(upstream.bodies) == 4
    assert changes.carries_changes(upstream.bodies[1])
    assert [tool["name"] for tool in upstream.bodies[2]["tools"]] == ["Read", "Skill", "CanvasCreate"]
    assert not changes.carries_changes(upstream.bodies[2]) and changes.BETA not in upstream.betas[2]
    assert [tool["name"] for tool in upstream.bodies[3]["tools"]] == ["Read", "Skill", "CanvasCreate", "NoteWrite"]
    assert not changes.carries_changes(upstream.bodies[3])
    assert sum("refused tool changes" in record.getMessage() for record in caplog.records) == 1


async def test_a_400_that_the_whole_list_does_not_cure_is_returned_and_teaches_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def upstream(request: httpx.Request) -> httpx.Response:
        refusal = {"type": "error", "error": {"type": "invalid_request_error", "message": "max_tokens: too large"}}
        return httpx.Response(400, content=json.dumps(refusal).encode(), headers={"content-type": "application/json"})

    conversation = Conversation()
    bodies = [("/anthropic/chat/completions", conversation.body(["Read"]))]
    conversation.step()
    bodies.append(("/anthropic/chat/completions", conversation.body(["Read", "CanvasCreate"])))
    assert await _post_all(monkeypatch, tmp_path, upstream, bodies) == [400, 400]
    assert changes.supported("anthropic", MODEL)


async def test_a_removed_tool_goes_by_name_and_stays_before_the_next_assistant_turn(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    conversation = Conversation()
    bodies = [("/anthropic/chat/completions", conversation.body(["Read", "ToolSearch", "CanvasCreate"]))]
    conversation.step("ToolSearch")
    bodies.append(("/anthropic/chat/completions", conversation.body(["Read", "CanvasCreate"])))
    conversation.step("CanvasCreate")
    bodies.append(("/anthropic/chat/completions", conversation.body(["Read", "CanvasCreate"])))
    upstream = Upstream()
    assert await _post_all(monkeypatch, tmp_path, upstream, bodies) == [200, 200, 200]

    second, third = upstream.bodies[1], upstream.bodies[2]
    assert [tool["name"] for tool in third["tools"]] == ["Read", "ToolSearch", "CanvasCreate"]
    removal = _system_changes(second)
    assert removal == [(len(second["messages"]) - 1, [{"type": "tool_removal", "tool": {"type": "tool_reference", "name": "ToolSearch"}}])]
    at = removal[0][0]
    assert _system_changes(third)[0][0] == at
    assert third["messages"][at + 1]["role"] == "assistant"


def test_a_removal_a_user_turn_would_follow_is_not_offered() -> None:
    key = "k"
    tools = [{"name": name, "input_schema": {}} for name in ("Read", "ToolSearch")]
    history = [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]
    changes.place(key, {"tools": tools, "messages": history})
    shrunk = changes.place(key, {"tools": tools[:1], "messages": history})
    assert changes.carries_changes(shrunk)
    # The bot answered the removal with a user turn rather than an assistant one: the change cannot stay
    # there, so the request goes out whole and the conversation is remembered from it.
    later = history + [{"role": "user", "content": [{"type": "text", "text": "again"}]}]
    sent = changes.place(key, {"tools": tools[:1], "messages": later})
    assert not changes.carries_changes(sent) and sent["tools"] == tools[:1]


async def test_other_providers_and_older_models_get_the_tool_list_as_it_is(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    routed = Conversation(model="anthropic/claude-opus-5-5")
    older = Conversation(first="an older model", model="claude-sonnet-4-5")
    bodies = [("/openrouter/chat/completions", routed.body(["Read"])), ("/anthropic/chat/completions", older.body(["Read"]))]
    routed.step()
    older.step()
    grown_routed = routed.body(["Read", "CanvasCreate"])
    bodies += [("/openrouter/chat/completions", grown_routed), ("/anthropic/chat/completions", older.body(["Read", "CanvasCreate"]))]
    upstream = Upstream()
    assert await _post_all(monkeypatch, tmp_path, upstream, bodies) == [200] * 4

    # OpenRouter's body is forwarded as the bot wrote it.
    assert upstream.bodies[2] == grown_routed
    assert [tool["name"] for tool in upstream.bodies[3]["tools"]] == ["Read", "CanvasCreate"]
    assert not changes.carries_changes(upstream.bodies[3])
    assert len(changes._conversations) == 0


async def test_each_conversation_keeps_its_own_list(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    one, two = Conversation(first="first chat"), Conversation(first="second chat")
    bodies = [("/anthropic/chat/completions", one.body(["Read"])), ("/anthropic/chat/completions", two.body(["Read", "Exec"]))]
    one.step()
    two.step()
    bodies += [("/anthropic/chat/completions", one.body(["Read", "CanvasCreate"])), ("/anthropic/chat/completions", two.body(["Read", "Exec"]))]
    upstream = Upstream()
    assert await _post_all(monkeypatch, tmp_path, upstream, bodies) == [200] * 4
    assert [tool["name"] for tool in upstream.bodies[2]["tools"]] == ["Read"]
    assert changes.carries_changes(upstream.bodies[2])
    assert [tool["name"] for tool in upstream.bodies[3]["tools"]] == ["Read", "Exec"]
    assert not changes.carries_changes(upstream.bodies[3])


def test_a_helper_call_opening_with_the_same_words_is_another_conversation() -> None:
    chat = {"model": MODEL, "messages": [{"role": "system", "content": "You are Daedalus."}, {"role": "user", "content": "hello"}]}
    title = {"model": MODEL, "messages": [{"role": "system", "content": "Name this chat."}, {"role": "user", "content": "hello"}]}
    assert changes.conversation_key("claude", "", chat) != changes.conversation_key("claude", "", title)
    assert changes.conversation_key("claude", "", chat) != changes.conversation_key("claude", "work", chat)
    later = {**chat, "messages": chat["messages"] + [{"role": "assistant", "content": "hi"}, {"role": "user", "content": "more"}]}
    assert changes.conversation_key("claude", "", chat) == changes.conversation_key("claude", "", later)


def test_a_rewritten_history_starts_the_conversation_again() -> None:
    tools = [{"name": "Read", "input_schema": {}}]
    history = [{"role": "user", "content": [{"type": "text", "text": "hi"}]}, {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}]
    changes.place("k", {"tools": tools, "messages": history})
    grown = tools + [{"name": "CanvasCreate", "input_schema": {}}]
    with_tool_result = history + [{"role": "user", "content": [{"type": "text", "text": "load canvas"}]}]
    assert changes.carries_changes(changes.place("k", {"tools": grown, "messages": with_tool_result}))
    # A compaction replaced the message the change was put after.
    compacted = [{"role": "user", "content": [{"type": "text", "text": "summary"}]}, {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}, {"role": "user", "content": [{"type": "text", "text": "go on"}]}]
    sent = changes.place("k", {"tools": grown, "messages": compacted})
    assert not changes.carries_changes(sent) and sent["tools"] == grown


def test_a_cache_marker_moving_is_not_a_change() -> None:
    first = [{"name": "Read", "input_schema": {}, "cache_control": {"type": "ephemeral"}}, {"name": "Exec", "input_schema": {}}]
    moved = [{"name": "Read", "input_schema": {}}, {"name": "Exec", "input_schema": {}, "cache_control": {"type": "ephemeral"}}]
    history = [{"role": "user", "content": [{"type": "text", "text": "hi", "cache_control": {"type": "ephemeral"}}]}]
    changes.place("k", {"tools": first, "messages": history})
    sent = changes.place("k", {"tools": moved, "messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]})
    assert not changes.carries_changes(sent)


def test_a_changed_definition_is_added_again_under_its_name() -> None:
    history = [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]
    changes.place("k", {"tools": [{"name": "Read", "description": "old", "input_schema": {}}], "messages": history})
    sent = changes.place("k", {"tools": [{"name": "Read", "description": "new", "input_schema": {}}], "messages": history})
    assert sent["tools"][0]["description"] == "old"
    assert sent["messages"][-1]["content"] == [{"type": "tool_addition", "tool": {"type": "tool_definition", "definition": {"name": "Read", "description": "new", "input_schema": {}}}}]


def test_memory_holds_a_bounded_number_of_conversations(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(changes, "CONVERSATION_LIMIT", 3)
    history = [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]
    for index in range(5):
        changes.place(f"k{index}", {"tools": [{"name": "Read", "input_schema": {}}], "messages": history})
    changes.place("k2", {"tools": [{"name": "Read", "input_schema": {}}], "messages": history})
    changes.place("k5", {"tools": [{"name": "Read", "input_schema": {}}], "messages": history})
    assert list(changes._conversations) == ["k4", "k2", "k5"]


def test_the_login_route_names_the_beta_only_with_the_blocks() -> None:
    plain = {"model": MODEL, "messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}]}], "tools": [{"name": "Read"}]}
    changed = {**plain, "messages": plain["messages"] + [{"role": "system", "content": [{"type": "tool_addition", "tool": {"type": "tool_definition", "definition": {"name": "X"}}}]}]}
    assert changes.BETA not in claude_mod.request_betas(plain)
    assert changes.BETA in claude_mod.request_betas(changed).split(",")
    # A message that only changes tools is not the clear-at feature's body.
    assert "mid-conversation-system-clear-at-2026-08-21" not in claude_mod.request_betas(changed)
    assert changes.BETA in claude_mod.key_betas(changed).split(",")


def test_a_trimmed_result_keeps_the_change_after_it() -> None:
    tools = [{"name": "Skill", "input_schema": {}}]
    history = [
        {"role": "user", "content": [{"type": "text", "text": "draw a board"}]},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_1", "name": "Skill", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "the whole skill text " * 50}]},
    ]
    changes.place("k", {"tools": tools, "messages": history[:2]})
    grown = tools + [{"name": "CanvasCreate", "input_schema": {}}]
    changes.place("k", {"tools": grown, "messages": history})
    # The host later cuts the stale result down; the change stays where it was put.
    trimmed = [*history[:2], {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "[trimmed]"}]}, {"role": "assistant", "content": [{"type": "text", "text": "done"}]}]
    sent = changes.place("k", {"tools": grown, "messages": trimmed})
    assert sent["tools"] == tools
    assert [message["role"] for message in sent["messages"]] == ["user", "assistant", "user", "system", "assistant"]
