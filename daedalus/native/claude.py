"""Claude in native mode: Anthropic's Python Agent SDK driving the operator's own `claude`.

Written against claude-agent-sdk 0.2.192 and Claude Code 2.1.345. The session follows bb's Claude
Code bridge (github.com/get-bb/bb, `plugins/provider-claude-code`, MIT, Copyright (c) 2026 Michael
Yong). What matters:

- **The binary is the operator's**, found on the PATH the client is started with; the copy bundled in
  the SDK's wheel is never what runs. The client keeps its own login and Daedalus never reads it.
- **The system prompt is Claude Code's own** (`preset: claude_code`) with Daedalus's words appended.
  Replacing it is what the vendor's billing treats as a third-party product.
- **Daedalus's tools** are an in-process MCP server the SDK serves over its control channel, named
  `daedalus`; each tool is in `allowed_tools`, so the client never asks about them (the host's policy
  does, inside `ToolHost.call`), and `strict_mcp_config` keeps every other MCP server out. The SDK
  hands a tool handler only its arguments, so the call is matched to the `tool_use` block the stream
  reported, by name and arguments, to give the host the id the transcript shows.
- **The client's own tools** ask through `can_use_tool`, which becomes a `ToolHost.approve`; the
  permission mode is `default`, so Claude Code asks before every command and edit it has no rule
  for. `AskUserQuestion` is a question card, and the answers go back in the tool's input, which is
  how Claude Code returns them to the model.
- **Turns** are user messages written into one live stream. One written while a turn runs is taken
  into it (that is steering); each carries a uuid, and the result names the ones its turn took in, so
  a message that arrived just after a turn ended is known to have started the next.
- **Effort** has no live control in the Python SDK (only the model has), so changing it reopens the
  client on the same session with `resume`, between turns.
- **Pictures** go as image blocks in the user message; one over the API's size limit goes as its
  path, for the model to open with Read, as bb sends all of them.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import mimetypes
import os
import re
import shutil
import uuid
import warnings
from collections import deque
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    CLINotFoundError,
    PermissionResultAllow,
    PermissionResultDeny,
    RateLimitEvent,
    ResultMessage,
    SdkMcpTool,
    StreamEvent,
    SystemMessage,
    TextBlock,
    ThinkingBlock,
    ToolAnnotations,
    ToolPermissionContext,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
    create_sdk_mcp_server,
)
from claude_agent_sdk.types import CanUseToolShadowedWarning, ServerToolResultBlock, ServerToolUseBlock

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
    NativeToolSpec,
    PromptBlock,
    ProviderSession,
    RateLimits,
    TextDelta,
    ThinkingDelta,
    ToolFinished,
    ToolHost,
    ToolStarted,
    TurnEnded,
    TurnStarted,
    Usage,
    Vendor,
)

logger = logging.getLogger(__name__)

SERVER = "daedalus"
PREFIX = f"mcp__{SERVER}__"
LOGIN_HINT = "claude /login"
TARGET_VERSION = "2.1.345"
MINIMUM_VERSION = (2, 1, 248)
"""The newest client the pinned SDK names a requirement for (prompts delivered as written); the
adapter was written against 2.1.345 and nothing older was tried."""
EFFORTS = ("low", "medium", "high", "xhigh", "max")
SETTING_SOURCES: list[Any] = ["user", "project", "local"]
"""The operator's own Claude Code settings and the project's, as the client loads them when run by
hand: its CLAUDE.md files, its memory, its rules. The permission mode is set on the command line,
which outranks a default mode in a settings file; an allow rule the operator wrote still lets the
client act without asking, which is the operator's own choice."""
IMAGE_LIMIT = 5 * 1024 * 1024
"""The Messages API's limit for one image; a larger one goes as a path instead."""
BUFFER_LIMIT = 32 * 1024 * 1024
"""The SDK reads at most 1 MiB per message by default, and one screenshot in a tool result is more."""
CALL_ID_WAIT_S = 5.0
VERSION_TIMEOUT_S = 30.0
NOT_SIGNED_IN = re.compile(r"not logged in|/login|invalid api key|oauth token|authenticat", re.IGNORECASE)
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
QUESTION_TOOL = "AskUserQuestion"

ClientFactory = Callable[[ClaudeAgentOptions], ClaudeSDKClient]


class ClaudeAdapter:
    """One chat's Claude Code: one `claude` process behind one `ClaudeSDKClient`."""

    vendor: Vendor = "claude"

    def __init__(self, *, cli_path: str | None = None, client_factory: ClientFactory = ClaudeSDKClient) -> None:
        self.cli_path = cli_path
        self._client_factory = client_factory
        self._queue: asyncio.Queue[NativeDelta | None] = asyncio.Queue()
        self._client: ClaudeSDKClient | None = None
        self._reader: asyncio.Task[None] | None = None
        self._host: ToolHost | None = None
        self._start: NativeStart | None = None
        self._binary = ""
        self._session_id = ""
        self._model = ""
        self._effort: str | None = None
        self._reopen = False
        self._failure: Failed | None = None
        self._closing = False
        self._turn_id = ""
        self._outstanding: list[str] = []
        """Uuids of the user messages written and not yet named by a result, oldest first."""
        self._interrupted: set[str] = set()
        self._auth_failed = False
        self._compacting = False
        self._blocks: dict[tuple[str, int], str] = {}
        self._message_id = ""
        self._streamed: set[str] = set()
        self._tools_started: set[str] = set()
        self._call_ids: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        self._call_ids_changed = asyncio.Condition()
        self._stderr: deque[str] = deque(maxlen=40)
        self.version = ""

    # The seam.

    async def start(self, start: NativeStart, host: ToolHost) -> None:
        self._start = start
        self._host = host
        self._model = start.model
        self._effort = start.effort
        try:
            self._binary = self._find_binary(start)
            self.version = await self._installed_version(start)
            if self.version and _parse(self.version) < MINIMUM_VERSION:
                raise _Unavailable(f"Claude Code {self.version} is too old for native mode; {'.'.join(map(str, MINIMUM_VERSION))} or later is needed (written against {TARGET_VERSION})")
            # A new session's id is chosen here and handed to the client, so the host can store it
            # before the first turn; a resumed one keeps the id it had.
            self._session_id = start.resume_id or str(uuid.uuid4())
            await self._connect(resume=start.resume_id)
        except _Unavailable as exc:
            await self._fail(Failed(str(exc), login_hint=exc.login_hint))
            return
        await self._queue.put(ProviderSession(self._session_id))

    async def prompt(self, blocks: list[PromptBlock]) -> None:
        if await self._idle_reopen():
            await self._write(blocks)

    async def steer(self, blocks: list[PromptBlock], *, interrupt: bool) -> None:
        if not await self._idle_reopen():
            return
        if interrupt and self._turn_id:
            await self._interrupt()
        # Written into the live stream, a message is taken into the running turn at Claude Code's
        # next step; with no turn running it starts one.
        await self._write(blocks)

    async def cancel(self) -> None:
        if self._ready() and self._turn_id:
            await self._interrupt()

    async def compact(self) -> None:
        if not self._ready():
            return
        self._compacting = True
        await self._queue.put(CompactionStarted())
        await self._write([PromptBlock("text", "/compact")])

    async def set_model(self, model: str, effort: str | None) -> None:
        if not self._ready():
            return
        effort_changed = effort != self._effort
        self._model, self._effort = model, effort
        if effort_changed:
            self._reopen = True
            if not self._turn_id:
                await self._reconnect()
            return
        assert self._client is not None
        await self._client.set_model(model or None)

    async def close(self) -> None:
        self._closing = True
        await self._disconnect()
        await self._queue.put(None)

    async def events(self) -> AsyncIterator[NativeDelta]:
        while True:
            item = await self._queue.get()
            if item is None:
                return
            yield item

    # The client's process.

    def _find_binary(self, start: NativeStart) -> str:
        if self.cli_path:
            return self.cli_path
        path = start.env.get("PATH") or os.environ.get("PATH", "")
        found = shutil.which("claude", path=path)
        if not found:
            raise _Unavailable("Claude Code is not installed here (no claude on the PATH)")
        return found

    async def _installed_version(self, start: NativeStart) -> str:
        try:
            process = await asyncio.create_subprocess_exec(
                self._binary, "--version",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                env={**os.environ, **start.env}, cwd=str(start.cwd),
            )
            out, _ = await asyncio.wait_for(process.communicate(), VERSION_TIMEOUT_S)
        except FileNotFoundError as exc:
            raise _Unavailable(f"Claude Code is not installed here ({self._binary} was not found)") from exc
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
            logger.warning("claude --version did not answer within %g s; going on without the check", VERSION_TIMEOUT_S)
            return ""
        found = re.search(r"(\d+\.\d+\.\d+)", out.decode("utf-8", "replace"))
        return found.group(1) if found else ""

    def options(self, *, resume: str | None) -> ClaudeAgentOptions:
        """The client's options for this chat; `resume` names the session to take up."""
        start = self._start
        assert start is not None
        effort = self._effort if self._effort in EFFORTS else None
        if self._effort and effort is None:
            logger.warning("claude has no effort %r; its default applies", self._effort)
        servers: dict[str, Any] = {}
        if start.tools:
            servers[SERVER] = create_sdk_mcp_server(SERVER, tools=[self._tool(spec) for spec in start.tools])
        return ClaudeAgentOptions(
            system_prompt={"type": "preset", "preset": "claude_code", "append": start.system_append},
            mcp_servers=servers,
            allowed_tools=[PREFIX + spec.name for spec in start.tools],
            strict_mcp_config=True,
            permission_mode="default",
            can_use_tool=self._can_use_tool,
            resume=resume,
            session_id=None if resume else self._session_id,
            model=self._model or None,
            effort=effort,  # type: ignore[arg-type]
            # Summarised thinking, as bb asks for it: the newest models omit the text by default and
            # the transcript would show an empty thinking block.
            thinking={"type": "adaptive", "display": "summarized"},
            cwd=start.cwd,
            cli_path=self._binary,
            env=dict(start.env),
            include_partial_messages=True,
            setting_sources=SETTING_SOURCES,
            max_buffer_size=BUFFER_LIMIT,
            stderr=self._stderr.append,
        )

    async def _connect(self, *, resume: str | None) -> None:
        client = self._client_factory(self.options(resume=resume))
        try:
            with warnings.catch_warnings():
                # The SDK warns that Daedalus's own tools, allowed outright, never reach
                # `can_use_tool`. That is the intent: the host's policy asks about them in `call`.
                warnings.simplefilter("ignore", CanUseToolShadowedWarning)
                await client.connect()
        except CLINotFoundError as exc:
            raise _Unavailable(f"Claude Code is not installed here: {exc}") from exc
        except Exception as exc:  # noqa: BLE001 — every failure to start is reported, with the client's own words
            told = "\n".join(self._stderr)
            hint = LOGIN_HINT if NOT_SIGNED_IN.search(f"{exc}\n{told}") else None
            raise _Unavailable(f"Claude Code did not start: {exc}" + (f"\n{told}" if told else ""), hint) from exc
        self._client = client
        self._reader = asyncio.create_task(self._read(client), name="claude-read")

    async def _disconnect(self) -> None:
        client, self._client = self._client, None
        reader, self._reader = self._reader, None
        if client is not None:
            with contextlib.suppress(Exception):
                await client.disconnect()
        if reader is not None and not reader.done():
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await reader

    async def _reconnect(self) -> None:
        """Reopen the client on the same session, for what only a new process can change."""
        self._reopen = False
        await self._disconnect()
        try:
            await self._connect(resume=self._session_id)
        except _Unavailable as exc:
            await self._fail(Failed(str(exc), login_hint=exc.login_hint))

    async def _idle_reopen(self) -> bool:
        """Apply a reopen that waited for the turn to end, if none runs now; False when the client
        cannot take the message."""
        if not self._ready():
            return False
        if self._reopen and not self._turn_id:
            await self._reconnect()
            return self._ready()
        return True

    def _ready(self) -> bool:
        if self._failure is not None or self._client is None:
            self._queue.put_nowait(self._failure or Failed("Claude Code is not running"))
            return False
        return True

    async def _fail(self, failure: Failed) -> None:
        if self._failure is None:
            self._failure = failure
            self._turn_id = ""
            await self._queue.put(failure)

    # Writing.

    async def _write(self, blocks: list[PromptBlock]) -> None:
        assert self._client is not None
        ident = str(uuid.uuid4())
        message = {
            "type": "user",
            "message": {"role": "user", "content": _content(blocks)},
            "parent_tool_use_id": None,
            "session_id": self._session_id,
            "uuid": ident,
        }
        self._outstanding.append(ident)
        if not self._turn_id:
            self._turn_id = ident
            await self._queue.put(TurnStarted(ident))

        async def one() -> AsyncIterator[dict[str, Any]]:
            yield message

        await self._client.query(one(), session_id=self._session_id)

    async def _interrupt(self) -> None:
        assert self._client is not None
        # What was written so far belongs to the turn being stopped, whether or not its result
        # names it: an interrupted turn's result may name none.
        self._interrupted.update(self._outstanding)
        with contextlib.suppress(Exception):
            await self._client.interrupt()

    # Daedalus's tools.

    def _tool(self, spec: NativeToolSpec) -> SdkMcpTool[Any]:
        schema = dict(spec.input_schema) if spec.input_schema else {}
        schema.setdefault("type", "object")
        # The SDK takes a schema as given only when it has `properties`; without, it reads the dict
        # as a map of Python types and builds nonsense.
        schema.setdefault("properties", {})

        async def handler(arguments: dict[str, Any]) -> dict[str, Any]:
            return await self._run_tool(spec.name, arguments)

        return SdkMcpTool(spec.name, spec.description, schema, handler, ToolAnnotations(readOnlyHint=spec.read_only))

    async def _run_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        assert self._host is not None
        call_id = await self._claim_call_id(name, arguments)
        result = await self._host.call(NativeToolCall(call_id, name, arguments))
        return {"content": list(result.content), "is_error": result.is_error}

    async def _claim_call_id(self, name: str, arguments: dict[str, Any]) -> str:
        """The id of the `tool_use` block this call runs. The SDK serves the call from its own
        reader, which can be ahead of the stream this adapter reads, so it waits a moment for the
        block; a call that never shows one gets an id of its own."""
        async with self._call_ids_changed:
            try:
                await asyncio.wait_for(self._call_ids_changed.wait_for(lambda: bool(self._call_ids.get(name))), CALL_ID_WAIT_S)
            except TimeoutError:
                logger.info("claude ran %s with no tool_use block seen; it gets an id of its own", name)
                return f"daedalus-{uuid.uuid4()}"
            waiting = self._call_ids[name]
            index = next((i for i, (_, args) in enumerate(waiting) if args == arguments), 0)
            return waiting.pop(index)[0]

    async def _announce_call(self, call_id: str, name: str, arguments: dict[str, Any]) -> None:
        async with self._call_ids_changed:
            self._call_ids.setdefault(name, []).append((call_id, arguments))
            self._call_ids_changed.notify_all()

    # The client's own tools.

    async def _can_use_tool(self, tool_name: str, tool_input: dict[str, Any], context: ToolPermissionContext) -> PermissionResultAllow | PermissionResultDeny:
        host = self._host
        assert host is not None
        request_id = context.tool_use_id or str(uuid.uuid4())
        if tool_name == QUESTION_TOOL:
            return await self._ask(host, request_id, tool_input)
        if tool_name == "Bash":
            kind, title = "exec", str(tool_input.get("command") or "")
        elif tool_name in EDIT_TOOLS:
            kind, title = "edit", str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
        else:
            kind, title = "permission", ""
        detail = {"input": tool_input}
        for key in ("title", "description", "decision_reason", "blocked_path"):
            value = getattr(context, key, None)
            if value:
                detail[key] = value
        answer = await host.approve(NativeApproval(
            request_id=request_id,
            kind=kind,  # type: ignore[arg-type]
            tool_name=tool_name,
            title=title or context.title or tool_name,
            detail=detail,
            options=("allow_once", "allow_always", "deny"),
        ))
        return _permission(answer, context)

    async def _ask(self, host: ToolHost, request_id: str, tool_input: dict[str, Any]) -> PermissionResultAllow | PermissionResultDeny:
        """Each of the questions is one card, asked in turn. The answers go back in the tool's input,
        keyed by the question's words, which is where Claude Code reads them from."""
        questions = [q for q in tool_input.get("questions") or [] if isinstance(q, dict)]
        answers: dict[str, str] = {}
        for index, question in enumerate(questions):
            options = [o for o in question.get("options") or [] if isinstance(o, dict)]
            answer = await host.approve(NativeApproval(
                request_id=f"{request_id}:{index}",
                kind="question",
                tool_name=QUESTION_TOOL,
                title=str(question.get("question") or ""),
                detail={"header": question.get("header"), "multi_select": bool(question.get("multiSelect")),
                        "descriptions": [str(o.get("description") or "") for o in options]},
                options=tuple(str(o.get("label") or "") for o in options),
            ))
            if answer.decision in ("deny", "cancel"):
                return PermissionResultDeny(message="The operator did not answer.", interrupt=answer.decision == "cancel")
            answers[str(question.get("question") or "")] = answer.text or ""
        return PermissionResultAllow(updated_input={**tool_input, "answers": answers})

    # Reading.

    async def _read(self, client: ClaudeSDKClient) -> None:
        try:
            async for message in client.receive_messages():
                await self._translate(message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — the process is gone; the reason is the chat's error
            if client is self._client and not self._closing:
                told = "\n".join(self._stderr)
                hint = LOGIN_HINT if self._auth_failed or NOT_SIGNED_IN.search(f"{exc}\n{told}") else None
                await self._fail(Failed(f"Claude Code stopped: {exc}", login_hint=hint))
            return
        if client is self._client and not self._closing:
            await self._fail(Failed("Claude Code exited"))

    async def _translate(self, message: Any) -> None:
        put = self._queue.put
        if isinstance(message, StreamEvent):
            if message.parent_tool_use_id is None:
                await self._stream_event(message.event)
        elif isinstance(message, AssistantMessage):
            if message.parent_tool_use_id is not None:
                return  # a subagent's inner steps; its own tool call is what the transcript shows
            if message.error == "authentication_failed":
                self._auth_failed = True
            streamed = (message.message_id or "") in self._streamed
            for block in message.content:
                # Claude Code sends a message's blocks one message apiece, so the position is no id.
                block_id = f"{message.message_id or 'message'}:{uuid.uuid4().hex[:12]}"
                if isinstance(block, TextBlock) and not streamed and block.text:
                    await put(TextDelta(block_id, block.text))
                    await put(BlockStop(block_id))
                elif isinstance(block, ThinkingBlock) and not streamed and block.thinking:
                    await put(ThinkingDelta(block_id, block.thinking))
                    await put(BlockStop(block_id))
                elif isinstance(block, ToolUseBlock | ServerToolUseBlock) and block.id not in self._tools_started:
                    self._tools_started.add(block.id)
                    ours = isinstance(block, ToolUseBlock) and block.name.startswith(PREFIX)
                    name = block.name[len(PREFIX):] if ours else block.name
                    if ours:
                        await self._announce_call(block.id, name, dict(block.input))
                    await put(ToolStarted(block.id, name, dict(block.input), "daedalus" if ours else "cli"))
                elif isinstance(block, ServerToolResultBlock) and block.tool_use_id in self._tools_started:
                    self._tools_started.discard(block.tool_use_id)
                    await put(ToolFinished(block.tool_use_id, str(block.content)))
        elif isinstance(message, UserMessage):
            if message.parent_tool_use_id is not None or isinstance(message.content, str):
                return
            for block in message.content:
                if isinstance(block, ToolResultBlock) and block.tool_use_id in self._tools_started:
                    self._tools_started.discard(block.tool_use_id)
                    await put(ToolFinished(block.tool_use_id, _text(block.content), bool(block.is_error)))
        elif isinstance(message, SystemMessage):
            await self._system(message)
        elif isinstance(message, RateLimitEvent):
            info = message.rate_limit_info
            await put(RateLimits(dict(info.raw) or {"status": info.status, "resets_at": info.resets_at, "rate_limit_type": info.rate_limit_type, "utilization": info.utilization}))
        elif isinstance(message, ResultMessage):
            await self._result(message)

    async def _stream_event(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "message_start":
            self._message_id = str((event.get("message") or {}).get("id") or uuid.uuid4())
        elif kind == "content_block_start":
            block = event.get("content_block") or {}
            if block.get("type") in ("text", "thinking"):
                self._blocks[(self._message_id, int(event.get("index") or 0))] = str(block["type"])
                self._streamed.add(self._message_id)
        elif kind == "content_block_delta":
            index = int(event.get("index") or 0)
            delta = event.get("delta") or {}
            block_id = f"{self._message_id}:{index}"
            if delta.get("type") == "text_delta":
                await self._queue.put(TextDelta(block_id, str(delta.get("text") or "")))
            elif delta.get("type") == "thinking_delta":
                await self._queue.put(ThinkingDelta(block_id, str(delta.get("thinking") or "")))
        elif kind == "content_block_stop":
            index = int(event.get("index") or 0)
            if self._blocks.pop((self._message_id, index), None) is not None:
                await self._queue.put(BlockStop(f"{self._message_id}:{index}"))

    async def _system(self, message: SystemMessage) -> None:
        data = message.data or {}
        session = data.get("session_id")
        if isinstance(session, str) and session and session != self._session_id:
            # A resume can land in a session of a new id; the next start must name this one.
            self._session_id = session
            await self._queue.put(ProviderSession(session))
        if message.subtype == "status" and data.get("status") == "compacting" and not self._compacting:
            self._compacting = True
            await self._queue.put(CompactionStarted())
        elif message.subtype == "compact_boundary":
            if not self._compacting:
                await self._queue.put(CompactionStarted())
            self._compacting = False
            await self._queue.put(CompactionCompleted())

    async def _result(self, message: ResultMessage) -> None:
        if message.session_id and message.session_id != self._session_id:
            self._session_id = message.session_id
            await self._queue.put(ProviderSession(message.session_id))
        usage = message.usage or {}
        if usage or message.total_cost_usd is not None:
            await self._queue.put(Usage(
                input_tokens=int(usage.get("input_tokens") or 0),
                output_tokens=int(usage.get("output_tokens") or 0),
                cache_read_tokens=int(usage.get("cache_read_input_tokens") or 0),
                cache_write_tokens=int(usage.get("cache_creation_input_tokens") or 0),
                raw={"usage": usage, "total_cost_usd": message.total_cost_usd, "model_usage": message.model_usage, "num_turns": message.num_turns},
            ))
        taken = set(message.user_message_uuids or ([message.user_message_uuid] if message.user_message_uuid else []))
        cancelled = (message.terminal_reason or "").startswith("aborted")
        if cancelled:
            taken |= self._interrupted
            self._interrupted.clear()
        elif not taken:
            # A client that names nothing took in everything written so far.
            taken = set(self._outstanding)
        self._outstanding = [ident for ident in self._outstanding if ident not in taken]
        self._turn_id = ""
        self._blocks.clear()
        self._streamed.clear()
        if cancelled:
            await self._queue.put(TurnEnded("cancelled"))
        elif message.is_error:
            text = message.result or "; ".join(message.errors or []) or message.subtype
            login = self._auth_failed or message.api_error_status == 401 or bool(NOT_SIGNED_IN.search(text))
            self._auth_failed = False
            await self._queue.put(Failed(f"Claude Code: {text}", login_hint=LOGIN_HINT if login else None))
        else:
            reason = message.stop_reason if message.stop_reason in ("max_tokens", "refusal") else "end_turn"
            await self._queue.put(TurnEnded(reason))
        if self._outstanding:
            # Written after this turn closed its intake: it starts the next one.
            self._turn_id = self._outstanding[0]
            await self._queue.put(TurnStarted(self._turn_id))
        # A reopen waiting for the turn to end happens with the next prompt, not here: this runs in
        # the reader, which a reopen cancels.


class _Unavailable(Exception):
    def __init__(self, message: str, login_hint: str | None = None) -> None:
        super().__init__(message)
        self.login_hint = login_hint


def _permission(answer: ApprovalAnswer, context: ToolPermissionContext) -> PermissionResultAllow | PermissionResultDeny:
    if answer.decision == "allow_once":
        return PermissionResultAllow()
    if answer.decision == "allow_always":
        # Only the client's suggestions that last for this session: one that writes a rule into the
        # project's settings file would outlive the chat, and the chat's policy already remembers.
        kept = [s for s in context.suggestions if getattr(s, "destination", None) == "session"]
        return PermissionResultAllow(updated_permissions=kept or None)
    return PermissionResultDeny(message="The operator denied this.", interrupt=answer.decision == "cancel")


def _content(blocks: list[PromptBlock]) -> list[dict[str, Any]]:
    content: list[dict[str, Any]] = []
    for block in blocks:
        if block.kind == "image" and block.path is not None:
            image = _image(block.path, block.mime)
            content.append(image or {"type": "text", "text": f"[Attached image {block.name or block.path.name}. It is on disk at {block.path}; use the Read tool to view it.]"})
        elif block.kind == "file" and block.path is not None:
            content.append({"type": "text", "text": f"[Attached file {block.name or block.path.name}: {block.path}. Read it if you need it.]"})
        elif block.text:
            content.append({"type": "text", "text": block.text})
    return content


def _image(path: Path, mime: str) -> dict[str, Any] | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if len(data) > IMAGE_LIMIT:
        return None
    media = mime or mimetypes.guess_type(path.name)[0] or "image/png"
    return {"type": "image", "source": {"type": "base64", "media_type": media, "data": base64.b64encode(data).decode()}}


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(part.get("text") or "") for part in content if isinstance(part, dict) and part.get("type") == "text")
    return ""


def _parse(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))
