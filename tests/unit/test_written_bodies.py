"""Old file bodies leave the request in rare batches; the stored history keeps them.

A coursework session wrote five scripts and a document, about 141,000 characters of file bodies in its
``Write`` arguments, and every one of its seventy later requests carried all of them again. These tests
replay a writing session of that shape through the real provider's request builder and pin what the
copy sent does: the old bodies become one line naming bytes and hash, the newest rounds stay whole, a
failed write stays (the file does not hold it), a cut is never taken back by a later request, and on a
route whose later turns carry signed thinking nothing is touched."""

from __future__ import annotations

import json
from typing import Any

import httpx
from protocore.contracts.llm import LLMRequest
from protocore.contracts.types import Message, MessageRole, TextBlock, ToolResultBlock, ToolUseBlock

from daedalus.providers import written_bodies
from daedalus.providers.openai_compat import OpenAICompatibleProvider, ProviderEndpoint


def body(n: int, size: int) -> str:
    line = f"# part {n}: строка курсовой работы, расчёт и таблица {n}\n"
    return (line * (size // len(line) + 1))[:size]


def writing_session(*, failed_write: int = -1) -> list[Message]:
    """A long writing run: reads and commands between twelve writes of 6–30 KB and a few small edits."""
    messages = [Message(role=MessageRole.user, content_blocks=[TextBlock(text="Напиши курсовую по методичке, с расчётами и графиками.")])]
    sizes = [8_000, 30_000, 12_000, 6_000, 18_000, 9_000, 14_000, 22_000, 7_000, 11_000, 16_000, 10_000]
    writes = iter(enumerate(sizes))
    for round_no in range(60):
        call_id = f"call-{round_no}"
        if round_no % 5 == 2 and (found := next(writes, None)) is not None:
            n, size = found
            call = ToolUseBlock(tool_call_id=call_id, name="Write", arguments_json=json.dumps({"path": f"kursovaya/part{n}.py", "content": body(n, size)}, ensure_ascii=False))
            failed = n == failed_write
            result = ToolResultBlock(tool_call_id=call_id, content="error: disk full" if failed else f"Wrote kursovaya/part{n}.py ({size} bytes)", is_error=failed)
        elif round_no % 7 == 3:
            call = ToolUseBlock(tool_call_id=call_id, name="Edit", arguments_json=json.dumps({"path": "kursovaya/part1.py", "old_string": "расчёт", "new_string": "вычисление"}, ensure_ascii=False))
            result = ToolResultBlock(tool_call_id=call_id, content="Edited kursovaya/part1.py")
        else:
            call = ToolUseBlock(tool_call_id=call_id, name="Exec", arguments_json=json.dumps({"command": f"python kursovaya/build.py --step {round_no}"}))
            result = ToolResultBlock(tool_call_id=call_id, content=f"step {round_no} ok\n" + "лог сборки\n" * 120)
        messages.append(Message(role=MessageRole.assistant, content_blocks=[TextBlock(text=f"Шаг {round_no}."), call]))
        messages.append(Message(role=MessageRole.tool, content_blocks=[result]))
    return messages


def provider() -> OpenAICompatibleProvider:
    endpoint = ProviderEndpoint(id="deepseek", kind="deepseek", base_url="http://127.0.0.1:9/v1")
    return OpenAICompatibleProvider(endpoint, client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500))))


async def wire_of(messages: list[Message]) -> list[dict[str, Any]]:
    built = await provider()._build_body(LLMRequest(model="deepseek-flash", messages=messages), stream=True)
    return json.loads(json.dumps(built["messages"]))


def cut_ids(wire: list[dict[str, Any]]) -> set[str]:
    return {call["id"] for entry in wire for call in entry.get("tool_calls") or [] if "bytes written earlier" in call["function"]["arguments"]}


async def test_old_bodies_become_one_line_and_the_newest_rounds_stay_whole() -> None:
    messages = writing_session()
    wire = await wire_of(messages)
    cut = cut_ids(wire)
    assert cut, "a session of 163,000 characters of writes cuts some"
    calls = {call["id"]: call["function"] for entry in wire for call in entry.get("tool_calls") or []}
    stored = {block.tool_call_id: block for message in messages for block in message.content_blocks if isinstance(block, ToolUseBlock)}
    for call_id in cut:
        arguments = json.loads(calls[call_id]["arguments"])
        original = json.loads(stored[call_id].arguments_json)
        assert calls[call_id]["name"] == "Write" and arguments["path"] == original["path"]
        assert arguments["content"].startswith(f"[{len(original['content'].encode())} bytes written earlier") and "read it with Read" in arguments["content"]
    newest = [call["id"] for entry in wire if entry.get("tool_calls") for call in entry["tool_calls"]][-written_bodies.FRESH_ROUNDS:]
    assert not cut & set(newest)
    # The stored history is untouched: the copy sent is the only thing cut.
    assert all("bytes written earlier" not in block.arguments_json for block in stored.values())
    # Every result still answers its call.
    tool_ids = [entry["tool_call_id"] for entry in wire if entry["role"] == "tool"]
    assert tool_ids == [call["id"] for entry in wire for call in entry.get("tool_calls") or []]


async def test_a_failed_write_and_a_small_edit_are_not_cut() -> None:
    wire = await wire_of(writing_session(failed_write=1))
    cut = cut_ids(wire)
    assert "call-7" not in cut, "the 30 KB write that failed: the file does not hold it"
    assert not any(call_id for call_id in cut if json.loads(next(c["function"]["arguments"] for e in wire for c in e.get("tool_calls") or [] if c["id"] == call_id)).get("old_string"))


async def test_a_cut_is_never_taken_back_and_comes_in_few_batches() -> None:
    messages = writing_session()
    previous: set[str] = set()
    batches = 0
    for end in range(3, len(messages) + 1, 2):
        cut = cut_ids(await wire_of(messages[:end]))
        assert previous <= cut, f"a later request put a body back at message {end}"
        batches += cut != previous
        previous = cut
    assert 1 <= batches <= 3, batches


def test_nothing_is_cut_ahead_of_signed_thinking() -> None:
    def wire() -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = [{"role": "user", "content": "go"}]
        for n in range(12):
            entries.append({"role": "assistant", "content": None, "tool_calls": [{"id": f"w{n}", "type": "function",
                            "function": {"name": "Write", "arguments": json.dumps({"path": f"f{n}", "content": body(n, 20_000)})}}]})
            entries.append({"role": "tool", "tool_call_id": f"w{n}", "content": "ok"})
        return entries

    results = [Message(role=MessageRole.tool, content_blocks=[ToolResultBlock(tool_call_id=f"w{n}", content="ok")]) for n in range(12)]
    plain = wire()
    assert written_bodies.cut_written_bodies(plain, results) > 0
    signed = wire()
    signed[-2]["reasoning_details"] = [{"type": "reasoning.text", "text": "", "signature": "sig"}]
    assert written_bodies.cut_written_bodies(signed, results) == 0, "a change ahead of a signed block is refused upstream"
    # Signed thinking early on (before a switch to a model that replays none): only what follows it is cut.
    early = wire()
    early[3]["reasoning_details"] = [{"type": "reasoning.text", "text": "", "signature": "sig"}]
    assert written_bodies.cut_written_bodies(early, results) > 0
    assert "bytes written earlier" not in early[1]["tool_calls"][0]["function"]["arguments"]
    assert "bytes written earlier" not in early[3]["tool_calls"][0]["function"]["arguments"]
