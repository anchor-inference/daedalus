"""The `agy` ACP adapter against a fake `agy acp` running as a real child process.

The fake (`tests/fixtures/native_agy/fake_agy.py`) answers `initialize` with the reply recorded from the
real agy, and starts the MCP shim the way agy does, so the Daedalus tool test runs adapter, fake agy,
shim and a loopback stand-in for the host's route end to end. Nothing here leaves the machine.
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from collections.abc import AsyncIterator, Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from daedalus.native.acp import (
    LOGIN_HINT,
    AcpAdapter,
    AcpError,
    choose_option,
    describe_tool,
    nearest_effort,
    offered_models,
    own_tool,
)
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
    PromptBlock,
    ProviderSession,
    TextDelta,
    ThinkingDelta,
    ToolFinished,
    ToolStarted,
    TurnEnded,
    TurnStarted,
    Usage,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "native_agy"
FAKE = FIXTURES / "fake_agy.py"
WAIT_S = 20


class Host:
    """The run's side: records every question and answers with `decision`, or holds when `hold`."""

    def __init__(self, decision: str = "allow_once", hold: bool = False) -> None:
        self.decision = decision
        self.hold = hold
        self.approvals: list[NativeApproval] = []
        self.asked = asyncio.Event()

    async def call(self, call: NativeToolCall) -> NativeToolResult:
        raise AssertionError("the agy adapter never runs a Daedalus tool itself; the shim's route does")

    async def approve(self, approval: NativeApproval) -> ApprovalAnswer:
        self.approvals.append(approval)
        self.asked.set()
        if self.hold:
            await asyncio.Event().wait()
        return ApprovalAnswer(self.decision)  # type: ignore[arg-type]


class Stream:
    """The adapter's deltas, read one at a time with a deadline so a broken adapter fails, not hangs."""

    def __init__(self, adapter: AcpAdapter) -> None:
        self.iterator: AsyncIterator[NativeDelta] = adapter.events()
        self.seen: list[NativeDelta] = []

    async def until(self, done: Callable[[NativeDelta], bool]) -> list[NativeDelta]:
        got: list[NativeDelta] = []
        while True:
            delta = await asyncio.wait_for(anext(self.iterator), WAIT_S)
            got.append(delta)
            self.seen.append(delta)
            if done(delta):
                return got
            if isinstance(delta, Failed):
                raise AssertionError(f"the adapter failed: {delta}")


def ended(delta: NativeDelta) -> bool:
    return isinstance(delta, TurnEnded | Failed)


def frames(log: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def sent(log: Path, method: str) -> list[dict[str, Any]]:
    return [frame for frame in frames(log) if frame.get("method") == method]


def start_for(tmp_path: Path, **overrides: Any) -> NativeStart:
    values: dict[str, Any] = {
        "session_id": "chat-1", "vendor": "agy", "model": "gemini-3-flash", "effort": "low", "cwd": tmp_path,
        "system_append": "You are Daedalus's agent.",
        "env": {"DAEDALUS_NATIVE_URL": "http://127.0.0.1:9", "DAEDALUS_NATIVE_TOKEN": "run-token",
                "DAEDALUS_NATIVE_SESSION": "chat-1", "GEMINI_LOGIN_HOME": str(tmp_path)},
    }
    values.update(overrides)
    return NativeStart(**values)


async def opened(tmp_path: Path, *flags: str, host: Host | None = None, **overrides: Any) -> tuple[AcpAdapter, Stream, Path, Host]:
    log = tmp_path / "agy-frames.jsonl"
    adapter = AcpAdapter([sys.executable, str(FAKE), "--log", str(log), *flags])
    stream = Stream(adapter)
    host = host or Host()
    await adapter.start(start_for(tmp_path, **overrides), host)
    return adapter, stream, log, host


@pytest.fixture
async def closing() -> AsyncIterator[list[AcpAdapter]]:
    adapters: list[AcpAdapter] = []
    yield adapters
    for adapter in adapters:
        await adapter.close()


def test_the_recorded_initialize_reply_is_what_the_adapter_relies_on() -> None:
    reply = json.loads((FIXTURES / "initialize.json").read_text(encoding="utf-8"))["result"]
    capabilities = reply["agentCapabilities"]
    assert reply["protocolVersion"] == 1
    assert capabilities["_meta"]["antigravity"]["systemPrompt"]["append"] is True
    assert "resume" in capabilities["sessionCapabilities"] and capabilities["loadSession"] is True
    assert capabilities["promptCapabilities"]["image"] is True
    # No mcpCapabilities: ACP then promises stdio MCP servers only, which is why the shim is stdio.
    assert "mcpCapabilities" not in capabilities


async def test_a_session_opens_with_the_appended_prompt_the_shim_and_the_chosen_model(tmp_path: Path, closing: list[AcpAdapter]) -> None:
    adapter, stream, log, _ = await opened(tmp_path)
    closing.append(adapter)
    assert await stream.until(lambda d: isinstance(d, ProviderSession)) == [ProviderSession("agy-new")]
    initialize = sent(log, "initialize")[0]["params"]
    assert initialize["protocolVersion"] == 1
    new = sent(log, "session/new")[0]["params"]
    assert new["cwd"] == str(tmp_path)
    assert new["_meta"] == {"antigravity": {"systemPrompt": {"append": "You are Daedalus's agent."}}}
    [server] = new["mcpServers"]
    assert server["name"] == "daedalus"
    assert server["args"][-2:] == ["-m", "daedalus.native.mcp_stdio"]
    env = {item["name"]: item["value"] for item in server["env"]}
    assert env["DAEDALUS_NATIVE_TOKEN"] == "run-token" and env["DAEDALUS_NATIVE_SESSION"] == "chat-1"
    assert "GEMINI_LOGIN_HOME" not in env
    choices = {frame["params"]["configId"]: frame["params"]["value"] for frame in sent(log, "session/set_config_option")}
    assert choices == {"model": "gemini-3-flash", "thinking": "low"}


async def test_the_run_token_stays_out_of_agys_own_environment(tmp_path: Path, closing: list[AcpAdapter]) -> None:
    adapter = AcpAdapter(["/bin/sh", "-c", f'env > "{tmp_path}/env.txt"; exec "{sys.executable}" "{FAKE}"'])
    closing.append(adapter)
    stream = Stream(adapter)
    await adapter.start(start_for(tmp_path), Host())
    await stream.until(lambda d: isinstance(d, ProviderSession))
    names = {line.split("=", 1)[0] for line in (tmp_path / "env.txt").read_text().splitlines()}
    assert "GEMINI_LOGIN_HOME" in names
    assert not {name for name in names if name.startswith("DAEDALUS_NATIVE_")}


async def test_a_turn_streams_thinking_then_text_and_ends_with_its_usage(tmp_path: Path, closing: list[AcpAdapter]) -> None:
    adapter, stream, _, _ = await opened(tmp_path)
    closing.append(adapter)
    await stream.until(lambda d: isinstance(d, ProviderSession))
    await adapter.prompt([PromptBlock("text", "hello")])
    got = await stream.until(ended)
    assert isinstance(got[0], TurnStarted)
    thinking = [d for d in got if isinstance(d, ThinkingDelta)]
    text = [d for d in got if isinstance(d, TextDelta)]
    assert "".join(d.text for d in thinking) == "Let me think. Still thinking."
    assert "".join(d.text for d in text) == "Hello there."
    assert len({d.block_id for d in thinking}) == 1 and len({d.block_id for d in text}) == 1
    assert thinking[0].block_id != text[0].block_id
    stops = [d.block_id for d in got if isinstance(d, BlockStop)]
    assert stops == [thinking[0].block_id, text[0].block_id]
    usages = [d for d in got if isinstance(d, Usage)]
    assert usages[0].raw == {"used": 1200, "size": 1000000} and usages[0].input_tokens == 0
    assert (usages[-1].input_tokens, usages[-1].output_tokens, usages[-1].cache_read_tokens) == (100, 20, 40)
    assert got[-1] == TurnEnded("end_turn")


async def test_a_client_tool_call_is_reported_once_with_its_input_and_output(tmp_path: Path, closing: list[AcpAdapter]) -> None:
    adapter, stream, _, _ = await opened(tmp_path)
    closing.append(adapter)
    await stream.until(lambda d: isinstance(d, ProviderSession))
    await adapter.prompt([PromptBlock("text", "tool")])
    got = await stream.until(ended)
    started = [d for d in got if isinstance(d, ToolStarted)]
    finished = [d for d in got if isinstance(d, ToolFinished)]
    # The bare announcement had no input; the call is reported when the input arrives.
    assert started[0] == ToolStarted("call-ls", "`ls`", {"command": "ls"}, "cli")
    assert finished[0] == ToolFinished("call-ls", "README.md", False)
    plan = started[1]
    assert (plan.name, plan.origin) == ("Plan", "cli")
    assert finished[1].output == "[x] List the files\n[ ] Report"
    assert got[-1] == TurnEnded("end_turn")


@pytest.mark.parametrize(("decision", "said"), [
    ("allow_once", "allowed:proceed_once"),
    ("allow_always", "allowed:proceed_always"),
    ("deny", "denied:cancel"),
])
async def test_a_permission_goes_to_the_operator_and_the_answer_picks_the_agents_option(
    tmp_path: Path, closing: list[AcpAdapter], decision: str, said: str,
) -> None:
    adapter, stream, _, host = await opened(tmp_path, host=Host(decision))
    closing.append(adapter)
    await stream.until(lambda d: isinstance(d, ProviderSession))
    await adapter.prompt([PromptBlock("text", "ask")])
    got = await stream.until(ended)
    [approval] = host.approvals
    assert approval.kind == "exec"
    assert approval.title == "`rm notes.txt`"
    assert approval.detail["input"] == {"command": "rm notes.txt"} and approval.detail["call_id"] == "call-rm"
    assert "".join(d.text for d in got if isinstance(d, TextDelta)) == said
    [finished] = [d for d in got if isinstance(d, ToolFinished)]
    assert finished.is_error is (decision == "deny")


class FakeRoute:
    """The host's `/api/native/sessions/{id}/tools/*` routes, on a loopback port."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict[str, Any]]] = []
        route = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - the name http.server calls
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
                route.requests.append((self.path, self.headers.get("X-Native-Token", ""), body))
                if self.path.endswith("/tools/list"):
                    answer: dict[str, Any] = {"tools": [{"name": "Notify", "description": "Tell the operator.",
                                                         "input_schema": {"type": "object", "properties": {"text": {"type": "string"}}}}]}
                else:
                    answer = {"content": [{"type": "text", "text": f"notified: {body['arguments']['text']}"}], "is_error": False}
                data = json.dumps(answer).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


async def test_a_daedalus_tool_runs_through_the_shim_and_the_hosts_route(tmp_path: Path, closing: list[AcpAdapter]) -> None:
    route = FakeRoute()
    try:
        env = {"DAEDALUS_NATIVE_URL": route.url, "DAEDALUS_NATIVE_TOKEN": "run-token", "DAEDALUS_NATIVE_SESSION": "chat 1"}
        adapter, stream, _, host = await opened(tmp_path, env=env)
        closing.append(adapter)
        await stream.until(lambda d: isinstance(d, ProviderSession))
        await adapter.prompt([PromptBlock("text", "shim")])
        got = await stream.until(ended)
    finally:
        route.close()
    # agy asked before calling an MCP tool; the adapter allowed it without asking the operator,
    # because the route asks under the chat's policy itself.
    assert host.approvals == []
    assert [d for d in got if isinstance(d, ToolStarted)] == [ToolStarted("call-notify", "Notify", {"text": "hi"}, "daedalus")]
    assert [d for d in got if isinstance(d, ToolFinished)] == [ToolFinished("call-notify", "notified: hi", False)]
    paths = [(path, token) for path, token, _ in route.requests]
    assert paths == [("/api/native/sessions/chat%201/tools/list", "run-token"), ("/api/native/sessions/chat%201/tools/call", "run-token")]
    call = route.requests[1][2]
    assert (call["name"], call["arguments"]) == ("Notify", {"text": "hi"}) and call["call_id"]
    assert got[-1] == TurnEnded("end_turn")


async def test_a_steer_without_interrupt_waits_for_the_turn_and_queued_steers_go_together(tmp_path: Path, closing: list[AcpAdapter]) -> None:
    adapter, stream, log, _ = await opened(tmp_path)
    closing.append(adapter)
    await stream.until(lambda d: isinstance(d, ProviderSession))
    await adapter.prompt([PromptBlock("text", "wait one")])
    await adapter.steer([PromptBlock("text", "wait two")], interrupt=False)
    await adapter.steer([PromptBlock("text", "three")], interrupt=False)
    first = await stream.until(ended)
    second = await stream.until(ended)
    assert first[-1] == TurnEnded("end_turn") and second[-1] == TurnEnded("end_turn")
    assert "".join(d.text for d in first if isinstance(d, TextDelta)) == "echo:wait one"
    assert "".join(d.text for d in second if isinstance(d, TextDelta)) == "echo:wait two three"
    assert len(sent(log, "session/prompt")) == 2 and not sent(log, "session/cancel")


async def test_a_steer_with_interrupt_cancels_the_running_prompt_then_sends(tmp_path: Path, closing: list[AcpAdapter]) -> None:
    adapter, stream, log, _ = await opened(tmp_path)
    closing.append(adapter)
    await stream.until(lambda d: isinstance(d, ProviderSession))
    await adapter.prompt([PromptBlock("text", "slow")])
    await stream.until(lambda d: isinstance(d, TextDelta))
    await adapter.steer([PromptBlock("text", "after all")], interrupt=True)
    assert (await stream.until(ended))[-1] == TurnEnded("cancelled")
    second = await stream.until(ended)
    assert isinstance(second[0], TurnStarted)
    assert "".join(d.text for d in second if isinstance(d, TextDelta)) == "echo:after all"
    assert len(sent(log, "session/cancel")) == 1


async def test_cancel_ends_the_turn_as_cancelled(tmp_path: Path, closing: list[AcpAdapter]) -> None:
    adapter, stream, log, _ = await opened(tmp_path)
    closing.append(adapter)
    await stream.until(lambda d: isinstance(d, ProviderSession))
    await adapter.prompt([PromptBlock("text", "slow")])
    await stream.until(lambda d: isinstance(d, TextDelta))
    await adapter.cancel()
    got = await stream.until(ended)
    assert got[-1] == TurnEnded("cancelled")
    assert sent(log, "session/cancel")[0]["params"] == {"sessionId": "agy-new"}


async def test_cancel_answers_a_pending_permission_as_cancelled(tmp_path: Path, closing: list[AcpAdapter]) -> None:
    adapter, stream, log, host = await opened(tmp_path, host=Host(hold=True))
    closing.append(adapter)
    await stream.until(lambda d: isinstance(d, ProviderSession))
    await adapter.prompt([PromptBlock("text", "ask")])
    await asyncio.wait_for(host.asked.wait(), WAIT_S)
    await adapter.cancel()
    got = await stream.until(ended)
    assert got[-1] == TurnEnded("cancelled")
    assert [d for d in got if isinstance(d, ToolFinished)] == [ToolFinished("call-rm", "", True)]
    replies = [frame for frame in frames(log) if "method" not in frame]
    assert replies[-1]["result"] == {"outcome": {"outcome": "cancelled"}}


async def test_resume_uses_session_resume_when_it_works(tmp_path: Path, closing: list[AcpAdapter]) -> None:
    adapter, stream, log, _ = await opened(tmp_path, resume_id="agy-old")
    closing.append(adapter)
    assert await stream.until(lambda d: isinstance(d, ProviderSession)) == [ProviderSession("agy-old")]
    assert sent(log, "session/resume")[0]["params"]["sessionId"] == "agy-old"
    assert sent(log, "session/resume")[0]["params"]["mcpServers"][0]["name"] == "daedalus"
    assert not sent(log, "session/load") and not sent(log, "session/new")


async def test_resume_falls_back_to_load_and_swallows_the_replay(tmp_path: Path, closing: list[AcpAdapter]) -> None:
    adapter, stream, log, _ = await opened(tmp_path, "--resume", "fail", resume_id="agy-old")
    closing.append(adapter)
    assert await stream.until(lambda d: isinstance(d, ProviderSession)) == [ProviderSession("agy-old")]
    assert sent(log, "session/load") and not sent(log, "session/new")
    await adapter.prompt([PromptBlock("text", "next")])
    got = await stream.until(ended)
    assert "".join(d.text for d in got if isinstance(d, TextDelta)) == "echo:next"


async def test_resume_falls_back_to_a_new_session_when_neither_restore_works(tmp_path: Path, closing: list[AcpAdapter]) -> None:
    adapter, stream, log, _ = await opened(tmp_path, "--resume", "fail", "--load", "fail", resume_id="agy-old")
    closing.append(adapter)
    assert await stream.until(lambda d: isinstance(d, ProviderSession)) == [ProviderSession("agy-new")]
    assert [frame["method"] for frame in frames(log) if frame.get("method", "").startswith("session/")][:3] == [
        "session/resume", "session/load", "session/new"]
    # The new session carries the appended prompt; a restored one keeps the one it was made with.
    assert sent(log, "session/new")[0]["params"]["_meta"]["antigravity"]["systemPrompt"]["append"]


async def test_not_signed_in_fails_with_the_login_command(tmp_path: Path, closing: list[AcpAdapter]) -> None:
    adapter, stream, _, _ = await opened(tmp_path, "--signed-out")
    closing.append(adapter)
    [failure] = await stream.until(lambda d: isinstance(d, Failed))
    assert isinstance(failure, Failed) and failure.login_hint == LOGIN_HINT == "agy acp --login"
    # A prompt after that gets the reason again instead of waiting forever.
    await adapter.prompt([PromptBlock("text", "hello")])
    assert await stream.until(lambda d: isinstance(d, Failed)) == [failure]


async def test_an_agy_that_dies_signed_out_fails_with_its_words_and_the_login_command(tmp_path: Path, closing: list[AcpAdapter]) -> None:
    adapter, stream, _, _ = await opened(tmp_path, "--die-signed-out")
    closing.append(adapter)
    [failure] = await stream.until(lambda d: isinstance(d, Failed))
    assert isinstance(failure, Failed)
    assert failure.login_hint == LOGIN_HINT
    assert "Authentication required" in failure.message


async def test_a_missing_agy_fails_without_a_login_hint(tmp_path: Path, closing: list[AcpAdapter]) -> None:
    adapter = AcpAdapter([str(tmp_path / "no-agy-here"), "acp"])
    closing.append(adapter)
    stream = Stream(adapter)
    await adapter.start(start_for(tmp_path), Host())
    [failure] = await stream.until(lambda d: isinstance(d, Failed))
    assert isinstance(failure, Failed) and failure.login_hint is None


async def test_a_refused_prompt_fails_that_turn_but_not_the_session(tmp_path: Path, closing: list[AcpAdapter]) -> None:
    adapter, stream, _, _ = await opened(tmp_path)
    closing.append(adapter)
    await stream.until(lambda d: isinstance(d, ProviderSession))
    await adapter.prompt([PromptBlock("text", "refuse")])
    got = await stream.until(ended)
    assert isinstance(got[-1], Failed) and "overloaded" in got[-1].message and got[-1].login_hint is None
    await adapter.prompt([PromptBlock("text", "hello")])
    assert (await stream.until(ended))[-1] == TurnEnded("end_turn")


async def test_set_model_switches_in_place_and_refuses_a_model_agy_does_not_offer(tmp_path: Path, closing: list[AcpAdapter]) -> None:
    adapter, stream, log, _ = await opened(tmp_path)
    closing.append(adapter)
    await stream.until(lambda d: isinstance(d, ProviderSession))
    await adapter.set_model("gemini-3-pro", "high")
    choices = [(frame["params"]["configId"], frame["params"]["value"]) for frame in sent(log, "session/set_config_option")]
    assert choices[-2:] == [("model", "gemini-3-pro"), ("thinking", "high")]
    with pytest.raises(AcpError, match="does not offer the model"):
        await adapter.set_model("gpt-9", None)
    with pytest.raises(AcpError, match="does not offer the effort"):
        await adapter.set_model("gemini-3-pro", "ultra")


async def test_compact_sends_the_command_and_reports_the_summary_not_a_reply(tmp_path: Path, closing: list[AcpAdapter]) -> None:
    adapter, stream, log, _ = await opened(tmp_path)
    closing.append(adapter)
    await stream.until(lambda d: isinstance(d, ProviderSession))
    await adapter.compact()
    got = await stream.until(lambda d: isinstance(d, CompactionCompleted))
    assert got == [CompactionStarted(), CompactionCompleted("The summary.")]
    assert sent(log, "session/prompt")[0]["params"]["prompt"] == [{"type": "text", "text": "/compact"}]


async def test_pictures_go_inline_and_files_as_links(tmp_path: Path, closing: list[AcpAdapter]) -> None:
    (tmp_path / "shot.png").write_bytes(b"\x89PNG fake")
    (tmp_path / "notes.md").write_text("notes")
    adapter, stream, log, _ = await opened(tmp_path)
    closing.append(adapter)
    await stream.until(lambda d: isinstance(d, ProviderSession))
    await adapter.prompt([
        PromptBlock("text", "look"),
        PromptBlock("image", path=Path("shot.png"), mime="image/png"),
        PromptBlock("file", path=tmp_path / "notes.md", name="notes.md"),
    ])
    await stream.until(ended)
    blocks = sent(log, "session/prompt")[0]["params"]["prompt"]
    assert blocks[0] == {"type": "text", "text": "look"}
    assert blocks[1] == {"type": "image", "data": "iVBORyBmYWtl", "mimeType": "image/png"}
    assert blocks[2] == {"type": "resource_link", "uri": (tmp_path / "notes.md").as_uri(), "name": "notes.md"}


async def test_close_stops_agy_and_ends_the_stream(tmp_path: Path) -> None:
    adapter, stream, _, _ = await opened(tmp_path)
    await stream.until(lambda d: isinstance(d, ProviderSession))
    process = adapter._process
    await adapter.close()
    assert process is not None and process.returncode is not None
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(anext(stream.iterator), WAIT_S)


def test_own_tools_are_known_by_name_and_never_by_a_command_that_mentions_them() -> None:
    assert own_tool({"name": "mcp_daedalus_Notify", "kind": "other"}) == "Notify"
    assert own_tool({"name": "mcp__daedalus__Notify"}) == "Notify"
    assert own_tool({"title": "Run mcp_daedalus_BoardAdd"}) == "BoardAdd"
    assert own_tool({"title": "Notify (daedalus MCP Server)"}) == "Notify"
    assert own_tool({"title": "sh mcp_daedalus_Notify", "kind": "other"}) is None
    assert own_tool({"name": "mcp_daedalus_Notify", "kind": "execute"}) is None
    assert own_tool({"name": "mcp_other_Notify"}) is None


def test_a_deferred_tool_call_shows_as_the_tool_it_runs() -> None:
    update = {"name": "mcp_daedalus_ToolCall", "kind": "other", "rawInput": {"name": "BoardAdd", "arguments": {"title": "x"}}}
    assert describe_tool(update) == ("BoardAdd", {"title": "x"}, "daedalus")
    assert describe_tool({"title": "`ls`", "kind": "execute", "rawInput": "ls"}) == ("`ls`", {"input": "ls"}, "cli")


def test_choose_option_maps_decisions_onto_the_agents_option_kinds() -> None:
    options = [{"optionId": "a", "kind": "allow_once"}, {"optionId": "r", "kind": "reject_once"}]
    assert choose_option(options, "allow_once") == "a"
    assert choose_option(options, "allow_always") == "a"
    assert choose_option(options, "deny") == "r"
    assert choose_option(options, "cancel") is None
    assert choose_option([{"optionId": "a", "kind": "allow_once"}], "deny") is None


def test_offered_models_are_the_bare_ids_with_the_levels_found_after_them() -> None:
    # The shape agy 1.5 answers `session/new` with: levels baked into the flat list, bare ids in the option.
    models = {"availableModels": [{"modelId": f"{base}-{level}"} for base, levels in (("gemini-4-neon", ("high", "xhigh", "medium", "low")), ("claude-opus-5-5", ("low", "medium", "high"))) for level in levels]
              + [{"modelId": "gemini-pro-orchestrator", "name": "Orchestrator (Carbon)"}]}
    options = [{"id": "model", "category": "model", "type": "select", "options": [
        {"value": "gemini-4-neon", "name": "Gemini 4 Neon"}, {"value": "gemini-pro-orchestrator", "name": "Orchestrator (Carbon)"},
        {"value": "claude-opus-5-5", "name": "Claude Opus 5.5"}]}]
    assert offered_models(models, options) == [
        {"id": "gemini-4-neon", "label": "Gemini 4 Neon", "efforts": ["low", "medium", "high", "xhigh"]},
        {"id": "gemini-pro-orchestrator", "label": "Orchestrator (Carbon)", "efforts": []},
        {"id": "claude-opus-5-5", "label": "Claude Opus 5.5", "efforts": ["low", "medium", "high"]},
    ]


def test_an_effort_agy_lacks_falls_to_the_closest_below() -> None:
    assert nearest_effort("max", ["low", "medium", "high"]) == "high"
    assert nearest_effort("xhigh", ["low", "medium", "high", "xhigh"]) == "xhigh"
    assert nearest_effort("none", ["low", "medium", "high"]) == "low"
    assert nearest_effort("high", []) is None
