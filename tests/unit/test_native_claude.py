"""The Claude adapter through the real Agent SDK against a real child process:
`tests/fixtures/native/fake_claude.py` stands where the `claude` binary would, speaks the SDK's
stream-json and control protocol, plays a scenario from `claude-2.1.345.json`, and logs its command
line and everything the SDK wrote to it.
"""

from __future__ import annotations

import asyncio
import base64
import json
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from daedalus.native.claude import ClaudeAdapter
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
SCENARIOS = json.loads((FIXTURES / "claude-2.1.345.json").read_text())
TOOLS = (NativeToolSpec("Notify", "Tell the operator something.", {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}),)
SESSION = "5b0e6a2c-0000-4000-8000-000000000001"


class Host:
    def __init__(self, answer: Callable[[NativeApproval], ApprovalAnswer] | None = None) -> None:
        self.calls: list[NativeToolCall] = []
        self.approvals: list[NativeApproval] = []
        self._answer = answer or (lambda _: ApprovalAnswer("allow_once"))

    async def call(self, call: NativeToolCall) -> NativeToolResult:
        self.calls.append(call)
        return NativeToolResult(({"type": "text", "text": "sent"},))

    async def approve(self, approval: NativeApproval) -> ApprovalAnswer:
        self.approvals.append(approval)
        return self._answer(approval)


class Run:
    def __init__(self, adapter: ClaudeAdapter, log: Path) -> None:
        self.adapter = adapter
        self.log = log
        self.stream: AsyncIterator[NativeDelta] = adapter.events().__aiter__()

    async def until(self, wanted: Callable[[NativeDelta], bool], timeout: float = 20.0) -> list[NativeDelta]:
        got: list[NativeDelta] = []

        async def read() -> None:
            while True:
                delta = await self.stream.__anext__()
                got.append(delta)
                if wanted(delta):
                    return

        await asyncio.wait_for(read(), timeout)
        return got

    def entries(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.log.read_text().splitlines() if line.strip()]

    def argvs(self) -> list[list[str]]:
        return [entry["argv"] for entry in self.entries() if "argv" in entry]

    def users(self) -> list[dict[str, Any]]:
        return [entry["in"] for entry in self.entries() if "in" in entry and entry["in"].get("type") == "user"]

    def controls(self, subtype: str) -> list[dict[str, Any]]:
        return [entry["in"]["request"] for entry in self.entries() if "in" in entry and (entry["in"].get("request") or {}).get("subtype") == subtype]

    def answers(self, name: str) -> list[dict[str, Any]]:
        return [entry["response"]["response"] for entry in self.entries() if entry.get("answer") == name]


@pytest.fixture
async def claude(tmp_path: Path) -> AsyncIterator[Callable[..., Any]]:
    binary = tmp_path / "claude"
    binary.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FIXTURES / "fake_claude.py"}" "$@"\n')
    binary.chmod(0o755)
    runs: list[Run] = []

    async def open_run(scenario: str, host: Host | None = None, *, resume: str | None = None, version: str = "",
                       model: str = "claude-opus-5", effort: str | None = "high") -> Run:
        scenario_file = tmp_path / f"{scenario}.json"
        scenario_file.write_text(json.dumps(SCENARIOS[scenario]))
        log = tmp_path / f"{scenario}.log"
        log.touch()
        env = {"FAKE_CLAUDE_SCENARIO": str(scenario_file), "FAKE_CLAUDE_LOG": str(log), "CLAUDE_CONFIG_DIR": str(tmp_path / "claude-home")}
        if version:
            env["FAKE_CLAUDE_VERSION"] = version
        adapter = ClaudeAdapter(cli_path=str(binary))
        start = NativeStart(
            session_id="chat-1", vendor="claude", model=model, effort=effort, cwd=tmp_path,
            system_append="You are Daedalus's agent.", tools=TOOLS, resume_id=resume, env=env,
        )
        await adapter.start(start, host or Host())
        run = Run(adapter, log)
        runs.append(run)
        return run

    yield open_run
    for run in runs:
        await run.adapter.close()


async def close(run: Run) -> None:
    await run.adapter.close()
    rest = [delta async for delta in run.stream]
    assert not [delta for delta in rest if isinstance(delta, Failed)], rest


def text(deltas: list[NativeDelta], kind: type = TextDelta) -> str:
    return "".join(d.text for d in deltas if isinstance(d, kind))  # type: ignore[attr-defined]


def flag(argv: list[str], name: str) -> str | None:
    for index, arg in enumerate(argv):
        if arg == name:
            return argv[index + 1] if index + 1 < len(argv) and not argv[index + 1].startswith("--") else ""
        if arg.startswith(name + "="):
            return arg.split("=", 1)[1]
    return None


async def test_a_turn_streams_thinking_text_usage_and_limits(claude: Any) -> None:
    run = await claude("turn")
    [session] = await run.until(lambda d: isinstance(d, ProviderSession))
    await run.adapter.prompt([PromptBlock("text", "Say hello.")])
    deltas = await run.until(lambda d: isinstance(d, TurnEnded))

    assert isinstance(deltas[0], TurnStarted)
    assert text(deltas, ThinkingDelta) == "The operator wants a greeting."
    assert text(deltas) == "Hello, world."  # streamed once; the whole message that follows is not repeated
    assert BlockStop("msg_1:0") in deltas and BlockStop("msg_1:1") in deltas
    [limits] = [d for d in deltas if isinstance(d, RateLimits)]
    assert limits.raw["rateLimitType"] == "five_hour"
    [usage] = [d for d in deltas if isinstance(d, Usage)]
    assert (usage.input_tokens, usage.output_tokens, usage.cache_read_tokens, usage.cache_write_tokens) == (12, 30, 2000, 100)
    assert usage.raw["total_cost_usd"] == 0.0123
    assert deltas[-1] == TurnEnded("end_turn")

    [argv] = run.argvs()
    assert flag(argv, "--session-id") == session.resume_id and flag(argv, "--resume") is None
    assert flag(argv, "--append-system-prompt") == "You are Daedalus's agent."
    assert flag(argv, "--system-prompt") is None  # Claude Code's own prompt stays
    assert (flag(argv, "--model"), flag(argv, "--effort"), flag(argv, "--permission-mode")) == ("claude-opus-5", "high", "default")
    assert flag(argv, "--allowedTools") == "mcp__daedalus__Notify"
    assert flag(argv, "--strict-mcp-config") == "" and flag(argv, "--include-partial-messages") == ""
    assert flag(argv, "--setting-sources") == "user,project,local"
    assert json.loads(flag(argv, "--mcp-config") or "{}")["mcpServers"]["daedalus"]["type"] == "sdk"
    assert run.entries()[0]["env"]["CLAUDE_CONFIG_DIR"].endswith("claude-home")
    [message] = run.users()
    assert message["message"]["content"] == [{"type": "text", "text": "Say hello."}]
    assert message["uuid"] == deltas[0].turn_id  # type: ignore[union-attr]
    assert run.adapter.version == "2.1.345"
    await close(run)


async def test_daedalus_tools_and_the_clients_own_approvals_go_through_the_host(claude: Any) -> None:
    def answer(approval: NativeApproval) -> ApprovalAnswer:
        if approval.kind == "question":
            return ApprovalAnswer("allow_once", "Blue")
        return ApprovalAnswer("allow_always") if approval.kind == "exec" else ApprovalAnswer("deny")

    host = Host(answer)
    run = await claude("tools", host)
    await run.until(lambda d: isinstance(d, ProviderSession))
    await run.adapter.prompt([PromptBlock("text", "Work.")])
    deltas = await run.until(lambda d: isinstance(d, TurnEnded))

    # The handler had only the arguments; the call carries the id the stream showed.
    assert host.calls == [NativeToolCall("toolu_1", "Notify", {"text": "hi"})]
    [listed] = run.answers("mcp:tools/list")
    assert [t["name"] for t in listed["mcp_response"]["result"]["tools"]] == ["Notify"]
    [called] = run.answers("mcp:tools/call")
    assert called["mcp_response"]["result"]["content"] == [{"type": "text", "text": "sent"}]
    assert ToolStarted("toolu_1", "Notify", {"text": "hi"}, "daedalus") in deltas
    assert ToolFinished("toolu_1", "sent", False) in deltas

    assert [(a.kind, a.tool_name, a.title) for a in host.approvals] == [
        ("exec", "Bash", "rm -rf build"), ("edit", "Edit", "/work/a.py"), ("question", "AskUserQuestion", "Which colour?")]
    assert host.approvals[0].request_id == "toolu_2"
    assert host.approvals[2].options == ("Blue", "Red")
    bash, edit, ask = run.answers("can_use_tool")
    assert bash["behavior"] == "allow"
    # Only the suggestion that lasts for the session; the one writing into the project's settings is dropped.
    assert [s["destination"] for s in bash["updatedPermissions"]] == ["session"]
    assert edit == {"behavior": "deny", "message": "The operator denied this."}
    assert ask["behavior"] == "allow" and ask["updatedInput"]["answers"] == {"Which colour?": "Blue"}
    assert [d.origin for d in deltas if isinstance(d, ToolStarted)] == ["daedalus", "cli", "cli", "cli"]
    assert ToolFinished("toolu_3", "The operator denied this.", True) in deltas
    await close(run)


async def test_steer_goes_into_the_running_turn(claude: Any) -> None:
    run = await claude("steer")
    await run.until(lambda d: isinstance(d, ProviderSession))
    await run.adapter.prompt([PromptBlock("text", "Start.")])
    await run.until(lambda d: isinstance(d, TextDelta))
    await run.adapter.steer([PromptBlock("text", "Also this.")], interrupt=False)
    deltas = await run.until(lambda d: isinstance(d, TurnEnded))
    assert text(deltas) == " and steered."
    assert not [d for d in deltas if isinstance(d, TurnStarted)]  # one turn took both
    assert [u["message"]["content"][0]["text"] for u in run.users()] == ["Start.", "Also this."]
    assert run.controls("interrupt") == []
    await close(run)


async def test_cancel_interrupts_the_turn(claude: Any) -> None:
    run = await claude("cancel")
    await run.until(lambda d: isinstance(d, ProviderSession))
    await run.adapter.prompt([PromptBlock("text", "Start.")])
    await run.until(lambda d: isinstance(d, TextDelta))
    await run.adapter.cancel()
    deltas = await run.until(lambda d: isinstance(d, TurnEnded))
    assert deltas[-1] == TurnEnded("cancelled")
    assert len(run.controls("interrupt")) == 1
    await close(run)


async def test_steer_with_interrupt_stops_the_turn_then_starts_the_next(claude: Any) -> None:
    run = await claude("cancel")
    await run.until(lambda d: isinstance(d, ProviderSession))
    await run.adapter.prompt([PromptBlock("text", "Start.")])
    await run.until(lambda d: isinstance(d, TextDelta))
    await run.adapter.steer([PromptBlock("text", "Stop, do this.")], interrupt=True)
    await run.until(lambda d: d == TurnEnded("cancelled"))
    # The cancelled turn's result named none of the messages; the steer, written after the
    # interrupt, is still owed a turn of its own.
    deltas = await run.until(lambda d: isinstance(d, TurnEnded))
    assert isinstance(deltas[0], TurnStarted) and deltas[-1] == TurnEnded("end_turn")
    assert deltas[0].turn_id == run.users()[1]["uuid"]  # type: ignore[union-attr]
    await close(run)


async def test_resume_takes_up_the_session(claude: Any) -> None:
    run = await claude("plain", resume=SESSION)
    [session] = await run.until(lambda d: isinstance(d, ProviderSession))
    assert session == ProviderSession(SESSION)
    [argv] = run.argvs()
    assert flag(argv, "--resume") == SESSION and flag(argv, "--session-id") is None
    await run.adapter.prompt([PromptBlock("text", "Again.")])
    await run.until(lambda d: isinstance(d, TurnEnded))
    assert run.users()[0]["session_id"] == SESSION
    await close(run)


async def test_a_model_change_is_live_and_an_effort_change_reopens_the_session(claude: Any) -> None:
    run = await claude("plain")
    [session] = await run.until(lambda d: isinstance(d, ProviderSession))
    await run.adapter.set_model("claude-sonnet-5", "high")
    assert [c["model"] for c in run.controls("set_model")] == ["claude-sonnet-5"]
    assert len(run.argvs()) == 1

    await run.adapter.set_model("claude-sonnet-5", "low")
    argvs = run.argvs()
    assert len(argvs) == 2
    assert (flag(argvs[1], "--resume"), flag(argvs[1], "--model"), flag(argvs[1], "--effort")) == (session.resume_id, "claude-sonnet-5", "low")
    await run.adapter.prompt([PromptBlock("text", "Go.")])
    await run.until(lambda d: isinstance(d, TurnEnded))
    await close(run)


async def test_an_effort_claude_does_not_know_is_left_to_its_default(claude: Any) -> None:
    run = await claude("plain", effort="ultra")
    await run.until(lambda d: isinstance(d, ProviderSession))
    assert flag(run.argvs()[0], "--effort") is None
    await close(run)


async def test_pictures_go_as_image_blocks_and_files_as_paths(claude: Any, tmp_path: Path) -> None:
    picture = tmp_path / "a.png"
    picture.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    run = await claude("plain")
    await run.until(lambda d: isinstance(d, ProviderSession))
    await run.adapter.prompt([PromptBlock("text", "Look."), PromptBlock("image", path=picture, mime="image/png"), PromptBlock("file", path=tmp_path / "b.pdf", name="b.pdf")])
    await run.until(lambda d: isinstance(d, TurnEnded))
    content = run.users()[0]["message"]["content"]
    assert content[1] == {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64.b64encode(picture.read_bytes()).decode()}}
    assert str(tmp_path / "b.pdf") in content[2]["text"]
    await close(run)


async def test_compact_is_claude_code_s_own_command(claude: Any) -> None:
    run = await claude("compact")
    await run.until(lambda d: isinstance(d, ProviderSession))
    await run.adapter.compact()
    deltas = await run.until(lambda d: isinstance(d, TurnEnded))
    assert [d for d in deltas if isinstance(d, CompactionStarted | CompactionCompleted)] == [CompactionStarted(), CompactionCompleted()]
    assert run.users()[0]["message"]["content"] == [{"type": "text", "text": "/compact"}]
    await close(run)


async def test_not_signed_in_fails_with_the_login_command(claude: Any) -> None:
    run = await claude("signed_out")
    await run.until(lambda d: isinstance(d, ProviderSession))
    await run.adapter.prompt([PromptBlock("text", "Hello?")])
    deltas = await run.until(lambda d: isinstance(d, Failed))
    assert deltas[-1].login_hint == "claude /login"  # type: ignore[union-attr]
    assert "Not logged in" in deltas[-1].message  # type: ignore[union-attr]
    await close(run)


async def test_a_claude_too_old_is_refused_with_its_version(claude: Any) -> None:
    run = await claude("plain", version="2.0.10 (Claude Code)")
    [failed] = await run.until(lambda d: isinstance(d, Failed))
    assert "2.0.10" in failed.message and "too old" in failed.message
    assert run.argvs() == []  # never started for a session
    await run.adapter.prompt([PromptBlock("text", "Hello?")])
    [again] = await run.until(lambda d: isinstance(d, Failed))
    assert again == failed
    await run.adapter.close()


async def test_claude_not_installed(tmp_path: Path) -> None:
    adapter = ClaudeAdapter()
    start = NativeStart("chat-1", "claude", "m", None, tmp_path, "", env={"PATH": str(tmp_path)})
    await adapter.start(start, Host())
    failed = await asyncio.wait_for(adapter.events().__aiter__().__anext__(), 5)
    assert isinstance(failed, Failed) and "not installed" in failed.message
    await adapter.close()
