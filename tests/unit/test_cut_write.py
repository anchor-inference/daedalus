"""A Write the reply cap cuts: what arrived is saved, the model is told what landed, and appending finishes it.

The provider here stops the way a real one does at ``max_tokens`` in the middle of a tool call: the
arguments are a prefix of JSON, repaired by the host's own parser, and the finish is ``length``. The cut
lands at several places — inside the body, inside an escape, inside a ``\\u`` escape, and before the body
began — because each used to lose something different (the body, or the path along with it).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from protocore.contracts.llm import LLMRequest, ProviderDelta, ProviderDeltaKind

from daedalus.config import Settings
from daedalus.providers.wire import arguments_cut, parse_json_arguments
from daedalus.stores.database import Database
from tests.unit.test_session_runner import ScriptedProvider, _manager, _wait_finished


class CuttingProvider(ScriptedProvider):
    """A script whose ``cut`` steps end at the reply cap part-way through a tool call's arguments."""

    async def stream_with_tools(self, request: LLMRequest) -> AsyncIterator[ProviderDelta]:  # type: ignore[override]
        if not self.script or "cut" not in self.script[0]:
            async for delta in super().stream_with_tools(request):
                yield delta
            return
        self.requests.append(request)
        step = self.script.pop(0)
        raw = step["cut"]
        call_id = f"call_{len(self.requests)}"
        yield ProviderDelta(kind=ProviderDeltaKind.tool_use_start, tool_call_id=call_id, tool_name=step["tool"])
        yield ProviderDelta(kind=ProviderDeltaKind.tool_use_input, tool_call_id=call_id, tool_input_delta=raw)
        # What the OpenAI-compatible adapter sends for a call the cap cut (see its tool_use_stop).
        yield ProviderDelta(
            kind=ProviderDeltaKind.tool_use_stop, tool_call_id=call_id, tool_name=step["tool"],
            tool_input_final=parse_json_arguments(raw), is_block_end=True,
            truncated_by_output_cap=True, args_partial_truncated=True,
        )
        yield ProviderDelta(kind=ProviderDeltaKind.usage, usage={"input_tokens": 10, "output_tokens": 32_000, "cache_read_tokens": 0})
        yield ProviderDelta(kind=ProviderDeltaKind.finish, finish_reason="length")


def _seen(request: LLMRequest) -> str:
    """Everything the model was shown in ``request``'s messages, as one string."""
    return json.dumps([message.model_dump(mode="json") for message in request.messages], ensure_ascii=False)


@pytest.mark.parametrize(
    ("raw", "saved"),
    [
        ('{"path": "build.py", "content": "a = 1\\nb = 2\\nprint(', "a = 1\nb = 2\nprint("),
        ('{"path": "build.py", "content": "a = 1\\nb = 2\\nprint(\\', "a = 1\nb = 2\nprint("),
        ('{"path": "build.py", "content": "a = 1\\nb = 2\\nprint(\\u00', "a = 1\nb = 2\nprint("),
    ],
    ids=["inside-the-body", "inside-an-escape", "inside-a-unicode-escape"],
)
async def test_a_cut_write_is_saved_and_finished_by_appending(settings: Settings, db: Database, raw: str, saved: str) -> None:
    provider = CuttingProvider([
        {"tool": "Write", "cut": raw},
        {"tool": "AppendFile", "args": {"path": "build.py", "content": '"rest")\n'}},
        {"tool": "FinalizeFile", "args": {"path": "build.py"}},
        {"text": "done"},
    ])
    manager = await _manager(settings, db, provider)
    state = await manager.create_session("cut")
    waiter = asyncio.create_task(_wait_finished(manager))
    await manager.submit(state.session.id, "write the build script")
    assert (await waiter)[0][2] == "completed"
    target = manager.work_dir(state) / "build.py"

    after_cut = _seen(provider.requests[1])
    assert "CUT OFF" in after_cut and "32000 tokens" in after_cut
    assert f"{len(saved.encode())} bytes, 3 lines" in after_cut
    assert "AppendFile" in after_cut and "Do not Write this file again" in after_cut
    assert '\\"bytes_total\\": ' in _seen(provider.requests[2])
    assert "finalized" in _seen(provider.requests[3])
    assert target.read_text() == saved + '"rest")\n'
    await manager.close()


async def test_a_write_cut_before_its_body_names_the_cap_and_the_parts_protocol(settings: Settings, db: Database) -> None:
    provider = CuttingProvider([
        {"tool": "Write", "cut": '{"path": "build.py", "cont'},
        {"tool": "Write", "args": {"path": "build.py", "content": "a = 1\n"}},
        {"tool": "AppendFile", "args": {"path": "build.py", "content": "b = 2\n"}},
        {"tool": "FinalizeFile", "args": {"path": "build.py"}},
        {"text": "done"},
    ])
    manager = await _manager(settings, db, provider)
    state = await manager.create_session("cut")
    waiter = asyncio.create_task(_wait_finished(manager))
    await manager.submit(state.session.id, "write the build script")
    assert (await waiter)[0][2] == "completed"
    target = manager.work_dir(state) / "build.py"

    after_cut = _seen(provider.requests[1])
    assert "capped at 32000 output tokens" in after_cut
    assert "build.py" in after_cut and "AppendFile" in after_cut and "FinalizeFile" in after_cut
    assert target.read_text() == "a = 1\nb = 2\n"
    await manager.close()


async def test_a_cut_append_is_appended_not_written_over_the_file(settings: Settings, db: Database) -> None:
    """The core lands a cut call under its own name: a cut AppendFile must add its part, not replace the file."""
    provider = CuttingProvider([
        {"tool": "Write", "args": {"path": "build.py", "content": "a = 1\n"}},
        {"tool": "AppendFile", "cut": '{"path": "build.py", "content": "b = 2\\nc = '},
        {"tool": "AppendFile", "args": {"path": "build.py", "content": "3\n"}},
        {"text": "done"},
    ])
    manager = await _manager(settings, db, provider)
    state = await manager.create_session("cut")
    waiter = asyncio.create_task(_wait_finished(manager))
    await manager.submit(state.session.id, "write the build script")
    assert (await waiter)[0][2] == "completed"
    assert (manager.work_dir(state) / "build.py").read_text() == "a = 1\nb = 2\nc = 3\n"
    assert "CUT OFF: this AppendFile" in _seen(provider.requests[2])
    await manager.close()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('{"path": "a.py", "content": "x\\', {"path": "a.py", "content": "x"}),
        ('{"path": "a.py", "content": "caf\\u00e', {"path": "a.py", "content": "caf"}),
        ('{"path": "a.py", "content":', {"path": "a.py"}),
        ('{"path": "a.py", "content": ', {"path": "a.py"}),
        ('{"path": "a.py", "cont', {"path": "a.py"}),
        ('{"path": "a.py", ', {"path": "a.py"}),
    ],
)
def test_a_cut_argument_keeps_everything_before_the_broken_character(raw: str, expected: dict[str, Any]) -> None:
    """A cut inside an escape or after a key used to parse as ``{}``, losing the path and the body with it."""
    assert parse_json_arguments(raw) == expected
    assert arguments_cut(raw)
