"""The Codex adapter against a real child process: `tests/fixtures/native/fake_codex.py` plays a
scenario from `codex-0.167.0.json` over stdio, and logs every message the adapter sent and every
answer it gave, so each test checks both what the adapter reported and what crossed the pipe.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from daedalus.native.codex import CodexAdapter
from daedalus.native.contract import (
    ApprovalAnswer,
    BlockStop,
    CompactionCompleted,
    CompactionStarted,
    Failed,
    NativeApproval,
    NativeDelta,
    NativeStart,
    NativeToolCall,
    NativeToolResult,
    NativeToolSpec,
    PromptBlock,
    ProviderSession,
    RateLimits,
    TextDelta,
    ThinkingDelta,
    ToolFinished,
    ToolStarted,
    TurnEnded,
    TurnStarted,
    Usage,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "native"
SCENARIOS = json.loads((FIXTURES / "codex-0.167.0.json").read_text())
TOOLS = (NativeToolSpec("Notify", "Tell the operator something.", {"type": "object", "properties": {"text": {"type": "string"}}}),)


class Host:
    """A `ToolHost` that records what it was asked and answers from a table."""

    def __init__(self, answer: Callable[[NativeApproval], ApprovalAnswer] | None = None) -> None:
        self.calls: list[NativeToolCall] = []
        self.approvals: list[NativeApproval] = []
        self._answer = answer or (lambda _: ApprovalAnswer("allow_once"))

    async def call(self, call: NativeToolCall) -> NativeToolResult:
        self.calls.append(call)
        return NativeToolResult(({"type": "text", "text": "sent"}, {"type": "image", "data": "aGk=", "mimeType": "image/png"}))

    async def approve(self, approval: NativeApproval) -> ApprovalAnswer:
        self.approvals.append(approval)
        return self._answer(approval)


class Run:
    def __init__(self, adapter: CodexAdapter, log: Path) -> None:
        self.adapter = adapter
        self.log = log
        self.stream: AsyncIterator[NativeDelta] = adapter.events().__aiter__()
        self.seen: list[NativeDelta] = []

    async def until(self, wanted: Callable[[NativeDelta], bool], timeout: float = 15.0) -> list[NativeDelta]:
        got: list[NativeDelta] = []

        async def read() -> None:
            while True:
                delta = await self.stream.__anext__()
                got.append(delta)
                self.seen.append(delta)
                if wanted(delta):
                    return

        await asyncio.wait_for(read(), timeout)
        return got

    def sent(self, method: str) -> list[dict[str, Any]]:
        return [entry["in"].get("params") or {} for entry in self.entries() if "in" in entry and entry["in"].get("method") == method]

    def answers(self, method: str) -> list[dict[str, Any]]:
        return [entry for entry in self.entries() if entry.get("answer") == method]

    def entries(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.log.read_text().splitlines() if line.strip()]


@pytest.fixture
async def codex(tmp_path: Path) -> AsyncIterator[Callable[..., Any]]:
    binary = tmp_path / "codex"
    binary.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FIXTURES / "fake_codex.py"}" "$@"\n')
    binary.chmod(0o755)
    runs: list[Run] = []

    async def open_run(scenario: str, host: Host | None = None, *, resume: str | None = None, env: dict[str, str] | None = None,
                       model: str = "gpt-5.6-luna", effort: str | None = "medium") -> Run:
        scenario_file = tmp_path / f"{scenario}.json"
        scenario_file.write_text(json.dumps(SCENARIOS[scenario]))
        log = tmp_path / f"{scenario}.log"
        log.touch()
        adapter = CodexAdapter(binary=str(binary))
        start = NativeStart(
            session_id="chat-1", vendor="codex", model=model, effort=effort, cwd=tmp_path,
            system_append="You are Daedalus's agent.", tools=TOOLS, resume_id=resume,
            env={"FAKE_CODEX_SCENARIO": str(scenario_file), "FAKE_CODEX_LOG": str(log), **(env or {})},
        )
        await adapter.start(start, host or Host())
        run = Run(adapter, log)
        runs.append(run)
        return run

    yield open_run
    # A test that failed half way left its child running; closing twice is harmless.
    for run in runs:
        await run.adapter.close()


async def close(run: Run) -> None:
    await run.adapter.close()
    rest = [delta async for delta in run.stream]
    assert not [delta for delta in rest if isinstance(delta, Failed)], rest


def text(deltas: list[NativeDelta], kind: type = TextDelta) -> str:
    return "".join(d.text for d in deltas if isinstance(d, kind))  # type: ignore[attr-defined]


async def test_a_turn_streams_thinking_text_usage_and_limits(codex: Any) -> None:
    run = await codex("turn")
    [session] = await run.until(lambda d: isinstance(d, ProviderSession))
    assert session == ProviderSession("thread-1")
    await run.adapter.prompt([PromptBlock("text", "Say hello.")])
    deltas = await run.until(lambda d: isinstance(d, TurnEnded))

    assert isinstance(deltas[0], TurnStarted) and deltas[0].turn_id == "turn-1"
    assert text(deltas, ThinkingDelta) == "Looking at the request.\n\nAnswering briefly."
    assert text(deltas) == "Hello, world."  # the helper thread's words are not this chat's
    assert BlockStop("r1") in deltas and BlockStop("m1") in deltas
    [usage] = [d for d in deltas if isinstance(d, Usage)]
    assert (usage.input_tokens, usage.cache_read_tokens, usage.output_tokens) == (200, 1000, 40)
    [limits] = [d for d in deltas if isinstance(d, RateLimits)]
    assert limits.raw["primary"]["usedPercent"] == 12
    assert deltas[-1] == TurnEnded("end_turn")

    [hello] = run.sent("initialize")
    assert hello["capabilities"] == {"experimentalApi": True}
    [thread] = run.sent("thread/start")
    assert thread["developerInstructions"] == "You are Daedalus's agent."
    assert "baseInstructions" not in thread
    assert thread["dynamicTools"] == [{"type": "function", "name": "Notify", "description": "Tell the operator something.", "inputSchema": TOOLS[0].input_schema}]
    assert (thread["approvalPolicy"], thread["sandbox"], thread["model"]) == ("untrusted", "workspace-write", "gpt-5.6-luna")
    [turn] = run.sent("turn/start")
    assert turn["input"] == [{"type": "text", "text": "Say hello.", "text_elements": []}]
    assert (turn["model"], turn["effort"]) == ("gpt-5.6-luna", "medium")
    assert run.adapter.version == "0.167.0"
    await close(run)


async def test_daedalus_tools_and_the_clients_own_approvals_go_through_the_host(codex: Any) -> None:
    def answer(approval: NativeApproval) -> ApprovalAnswer:
        if approval.kind == "question":
            return ApprovalAnswer("allow_once", "Blue")
        return {"cmd-1": ApprovalAnswer("allow_always"), "cmd-2": ApprovalAnswer("deny")}.get(approval.request_id, ApprovalAnswer("allow_once"))

    host = Host(answer)
    run = await codex("tools", host)
    await run.until(lambda d: isinstance(d, ProviderSession))
    await run.adapter.prompt([PromptBlock("text", "Work.")])
    deltas = await run.until(lambda d: isinstance(d, TurnEnded))

    assert host.calls == [NativeToolCall("call-1", "Notify", {"text": "hi"})]
    [reply] = run.answers("item/tool/call")
    assert reply["result"] == {"contentItems": [{"type": "inputText", "text": "sent"}, {"type": "inputImage", "imageUrl": "data:image/png;base64,aGk="}], "success": True}
    assert ToolStarted("call-1", "Notify", {"text": "hi"}, "daedalus") in deltas
    assert ToolFinished("call-1", "sent", False) in deltas

    kinds = [(a.kind, a.title) for a in host.approvals]
    assert kinds == [("exec", "rm -rf build"), ("exec", "curl https://example.invalid"), ("edit", "/work/a.py"), ("question", "Which colour?")]
    assert host.approvals[2].detail["changes"][0]["kind"] == "update"
    assert host.approvals[3].options == ("Blue", "Red")
    decisions = [entry["result"] for entry in run.answers("item/commandExecution/requestApproval")]
    assert decisions == [{"decision": "acceptForSession"}, {"decision": "decline"}]
    assert [entry["result"] for entry in run.answers("item/fileChange/requestApproval")] == [{"decision": "accept"}]
    assert [entry["result"] for entry in run.answers("item/tool/requestUserInput")] == [{"answers": {"colour": {"answers": ["Blue"]}}}]

    started = [d for d in deltas if isinstance(d, ToolStarted) and d.origin == "cli"]
    assert [(d.call_id, d.name) for d in started] == [("cmd-1", "command"), ("cmd-2", "command"), ("fc-1", "apply_patch")]
    assert ToolFinished("cmd-2", "", True) in deltas  # declined
    assert ToolFinished("fc-1", "update: /work/a.py", False) in deltas
    await close(run)


async def test_steer_goes_into_the_running_turn(codex: Any) -> None:
    run = await codex("steer")
    await run.until(lambda d: isinstance(d, ProviderSession))
    await run.adapter.prompt([PromptBlock("text", "Start.")])
    await run.until(lambda d: isinstance(d, TextDelta))
    await run.adapter.steer([PromptBlock("text", "Also this.")], interrupt=False)
    deltas = await run.until(lambda d: isinstance(d, TurnEnded))
    assert text(deltas) == " and steered."
    [steer] = run.sent("turn/steer")
    assert steer["expectedTurnId"] == "turn-1"
    assert steer["input"] == [{"type": "text", "text": "Also this.", "text_elements": []}]

    # With no turn running, the words start one.
    await run.adapter.steer([PromptBlock("text", "Next.")], interrupt=False)
    deltas = await run.until(lambda d: isinstance(d, TurnEnded))
    assert deltas[0] == TurnStarted("turn-2")
    assert len(run.sent("turn/steer")) == 1
    await close(run)


async def test_a_steer_the_turn_refuses_starts_a_turn_instead(codex: Any) -> None:
    run = await codex("steer_refused")
    await run.until(lambda d: isinstance(d, ProviderSession))
    await run.adapter.prompt([PromptBlock("text", "Start.")])
    await run.until(lambda d: isinstance(d, TextDelta))
    await run.adapter.steer([PromptBlock("text", "Late words.")], interrupt=False)
    await run.until(lambda d: d == TurnEnded("end_turn"))
    deltas = await run.until(lambda d: isinstance(d, TurnEnded))
    assert deltas[0] == TurnStarted("turn-2")
    assert [p["input"][0]["text"] for p in run.sent("turn/start")] == ["Start.", "Late words."]
    await close(run)


async def test_cancel_interrupts_the_turn(codex: Any) -> None:
    run = await codex("cancel")
    await run.until(lambda d: isinstance(d, ProviderSession))
    await run.adapter.prompt([PromptBlock("text", "Start.")])
    await run.until(lambda d: isinstance(d, TextDelta))
    await run.adapter.cancel()
    deltas = await run.until(lambda d: isinstance(d, TurnEnded))
    assert deltas[-1] == TurnEnded("cancelled")
    assert run.sent("turn/interrupt") == [{"threadId": "thread-1", "turnId": "turn-1"}]
    await close(run)


async def test_steer_with_interrupt_stops_the_turn_then_starts_one(codex: Any) -> None:
    run = await codex("cancel")
    await run.until(lambda d: isinstance(d, ProviderSession))
    await run.adapter.prompt([PromptBlock("text", "Start.")])
    await run.until(lambda d: isinstance(d, TextDelta))
    await run.adapter.steer([PromptBlock("text", "Stop, do this.")], interrupt=True)
    await run.until(lambda d: d == TurnEnded("cancelled"))
    deltas = await run.until(lambda d: isinstance(d, TurnEnded))
    assert deltas[0] == TurnStarted("turn-2") and deltas[-1] == TurnEnded("end_turn")
    assert run.sent("turn/start")[-1]["input"][0]["text"] == "Stop, do this."
    assert run.sent("turn/steer") == []
    await close(run)


async def test_resume_takes_up_the_thread(codex: Any) -> None:
    run = await codex("plain", resume="thread-old")
    [session] = await run.until(lambda d: isinstance(d, ProviderSession))
    assert session == ProviderSession("thread-old")
    [resume] = run.sent("thread/resume")
    assert (resume["threadId"], resume["excludeTurns"], resume["developerInstructions"]) == ("thread-old", True, "You are Daedalus's agent.")
    assert run.sent("thread/start") == []
    await close(run)


async def test_a_thread_never_written_to_is_started_afresh(codex: Any) -> None:
    run = await codex("resume_unwritten", resume="thread-old")
    [session] = await run.until(lambda d: isinstance(d, ProviderSession))
    assert session == ProviderSession("thread-1")
    assert len(run.sent("thread/start")) == 1
    await close(run)


async def test_a_model_and_effort_change_rides_on_the_next_turn(codex: Any) -> None:
    run = await codex("plain")
    await run.until(lambda d: isinstance(d, ProviderSession))
    await run.adapter.set_model("gpt-5.6-sol", "high")
    await run.adapter.prompt([PromptBlock("text", "Go.")])
    await run.until(lambda d: isinstance(d, TurnEnded))
    [turn] = run.sent("turn/start")
    assert (turn["model"], turn["effort"]) == ("gpt-5.6-sol", "high")
    await close(run)


async def test_pictures_and_files_go_as_codex_reads_them(codex: Any, tmp_path: Path) -> None:
    run = await codex("plain")
    await run.until(lambda d: isinstance(d, ProviderSession))
    await run.adapter.prompt([PromptBlock("text", "Look."), PromptBlock("image", path=tmp_path / "a.png", mime="image/png"), PromptBlock("file", path=tmp_path / "b.pdf", name="b.pdf")])
    await run.until(lambda d: isinstance(d, TurnEnded))
    [turn] = run.sent("turn/start")
    assert turn["input"][1] == {"type": "localImage", "path": str(tmp_path / "a.png")}
    assert str(tmp_path / "b.pdf") in turn["input"][2]["text"]
    await close(run)


async def test_compaction_is_codex_s_own(codex: Any) -> None:
    run = await codex("compact")
    await run.until(lambda d: isinstance(d, ProviderSession))
    await run.adapter.compact()
    deltas = await run.until(lambda d: isinstance(d, TurnEnded))
    assert [d for d in deltas if isinstance(d, CompactionStarted | CompactionCompleted)] == [CompactionStarted(), CompactionCompleted()]
    assert run.sent("thread/compact/start") == [{"threadId": "thread-1"}]
    await close(run)


async def test_not_signed_in_fails_with_the_login_command(codex: Any) -> None:
    run = await codex("signed_out")
    [failed] = await run.until(lambda d: isinstance(d, Failed))
    assert failed.login_hint == "codex login"
    assert run.sent("thread/start") == []
    await run.adapter.prompt([PromptBlock("text", "Hello?")])
    [again] = await run.until(lambda d: isinstance(d, Failed))
    assert again == failed
    await run.adapter.close()


async def test_a_failed_turn_says_why_and_the_client_goes_on(codex: Any) -> None:
    run = await codex("failed_turns")
    await run.until(lambda d: isinstance(d, ProviderSession))
    await run.adapter.prompt([PromptBlock("text", "One.")])
    [*_, limit] = await run.until(lambda d: isinstance(d, Failed))
    assert "usage limit" in limit.message and limit.login_hint is None
    await run.adapter.prompt([PromptBlock("text", "Two.")])
    [*_, signed_out] = await run.until(lambda d: isinstance(d, Failed))
    assert signed_out.login_hint == "codex login"
    await close(run)


async def test_a_codex_too_old_is_refused_with_its_version(codex: Any) -> None:
    run = await codex("too_old")
    [failed] = await run.until(lambda d: isinstance(d, Failed))
    assert "0.120.0" in failed.message and "too old" in failed.message
    await run.adapter.close()


async def test_codex_not_installed(tmp_path: Path) -> None:
    adapter = CodexAdapter(binary=str(tmp_path / "missing"))
    await adapter.start(NativeStart("chat-1", "codex", "m", None, tmp_path, ""), Host())
    stream = adapter.events().__aiter__()
    failed = await asyncio.wait_for(stream.__anext__(), 5)
    assert isinstance(failed, Failed) and "not installed" in failed.message
    await adapter.close()


async def test_without_dynamic_tools_the_tools_go_through_the_mcp_shim(codex: Any) -> None:
    shim = {"DAEDALUS_NATIVE_URL": "http://127.0.0.1:1", "DAEDALUS_NATIVE_TOKEN": "t", "DAEDALUS_NATIVE_SESSION": "chat-1"}
    run = await codex("no_dynamic_tools", env=shim)
    [session] = await run.until(lambda d: isinstance(d, ProviderSession))
    assert session == ProviderSession("thread-1")
    assert run.adapter.mcp_fallback
    argvs = [entry["argv"] for entry in run.entries() if "argv" in entry]
    assert len(argvs) == 2 and not any("mcp_servers" in a for a in argvs[0])
    [entry] = [a for a in argvs[1] if a.startswith("mcp_servers.daedalus=")]
    assert '"daedalus.native.mcp_stdio"' in entry and '"DAEDALUS_NATIVE_TOKEN"' in entry
    assert '"t"' not in entry  # the token itself is passed by name only
    second = run.sent("thread/start")[-1]
    assert "dynamicTools" not in second
    await close(run)


async def test_without_dynamic_tools_or_the_shim_s_variables_it_says_so(codex: Any) -> None:
    run = await codex("no_dynamic_tools")
    [failed] = await run.until(lambda d: isinstance(d, Failed))
    assert "DAEDALUS_NATIVE_URL" in failed.message
    await run.adapter.close()
