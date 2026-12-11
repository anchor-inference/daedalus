"""Codex in native mode: `codex app-server` as a child process, over stdio JSON-RPC.

Written against codex-cli 0.167.0, whose own `codex app-server generate-ts --experimental` gave the
method and field names used here; the handling of tools, approvals, steering and compaction follows
bb's Codex bridge (github.com/get-bb/bb, `plugins/provider-codex`, MIT, Copyright (c) 2026 Michael
Yong). What matters:

- **Login.** Codex keeps its own: `account/read` is asked whether it has one, and the answer names
  an account or none. The adapter never opens `auth.json`, and never asks Codex to refresh.
- **Daedalus's tools** are Codex's `dynamicTools`, given at `thread/start`, which is experimental API
  (`initialize` with `experimentalApi`). Codex then asks the host `item/tool/call` on this same
  connection. The schema has no `dynamicTools` on `thread/resume`; Codex keeps what the thread was
  started with, and the list is sent on resume all the same, as bb does, for a server that reads it.
  A server that refuses them is started again with the tools as a stdio MCP server instead, the shim
  `python -m daedalus.native.mcp_stdio`, whose variables are passed through by name so the token is
  never on a command line.
- **The system prompt** is added as `developerInstructions` on the thread, never `baseInstructions`,
  which would replace Codex's own. `turn/start` has no such field.
- **Approvals.** The thread runs with `approvalPolicy: untrusted` in a `workspace-write` sandbox, so
  every command that is not known to be harmless and every patch is a request to the host, and the
  chat's own policy decides. Each request is served in a task of its own and holds until the
  operator answers.
- **Steering** is `turn/steer` naming the running turn; a turn that ended a moment earlier refuses it,
  and the words start a turn of their own instead.
- **Model and effort** go on every `turn/start`; Codex keeps them for the turns that follow, so a
  change takes effect in place with the next turn.
- **A thread nobody wrote to has no rollout** and cannot be resumed ("no rollout found"). Resuming
  one starts a new thread: nothing was in it to lose.
- **A failed turn** ends with `Failed` instead of `TurnEnded`; the client is still there for the next
  prompt unless the process itself has gone.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import sys
import time
import uuid
from collections.abc import AsyncIterator, Mapping
from typing import Any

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
from daedalus.native.jsonrpc import JsonRpcClosed, JsonRpcError, StdioJsonRpc

logger = logging.getLogger(__name__)

TARGET_VERSION = "0.167.0"
MINIMUM_VERSION = (0, 136, 0)
"""bb's floor for the same protocol surface (dynamic tools, `turn/steer` with `expectedTurnId`,
`thread/resume` with `excludeTurns`). This adapter was written against 0.167.0; nothing between was
tried."""
LOGIN_HINT = "codex login"
CALL_TIMEOUT_S = 60.0
INTERRUPT_SETTLE_S = 10.0
SANDBOX = "workspace-write"
APPROVAL_POLICY = "untrusted"
NO_REMOTE_CONTROL = {"CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED": "1"}
"""A server started without a choice takes the one stored for the Codex home, and an operator who
paired the phone app would have every native session enrol with OpenAI's relay."""
SHIM_ENV = ("DAEDALUS_NATIVE_URL", "DAEDALUS_NATIVE_TOKEN", "DAEDALUS_NATIVE_SESSION")
SHIM_ENTRY = {
    # The host's own interpreter: it is the one that has Daedalus installed. `-P` because Codex starts
    # the server in the chat's folder, and a folder holding its own `daedalus/` (this repository, when
    # the agent works on itself) would otherwise be imported in place of the host's copy.
    "command": sys.executable,
    "args": ["-P", "-m", "daedalus.native.mcp_stdio"],
    # Codex gives the MCP servers it starts a filtered environment; these are let through by name.
    "env_vars": list(SHIM_ENV),
    # A Daedalus tool call holds while the operator decides; Codex's default of a minute would fail it.
    "tool_timeout_sec": 3600,
}

CLI_TOOL_ITEMS = ("commandExecution", "fileChange", "mcpToolCall", "webSearch", "imageView", "collabAgentToolCall", "imageGeneration")
APPROVAL_DECISIONS = {"allow_once": "accept", "allow_always": "acceptForSession", "deny": "decline", "cancel": "cancel"}


class CodexAdapter:
    """One chat's Codex: one `codex app-server` process and one thread in it."""

    vendor: Vendor = "codex"

    def __init__(self, *, binary: str = "codex", extra_args: tuple[str, ...] = ()) -> None:
        self.binary = binary
        self.extra_args = extra_args
        self._queue: asyncio.Queue[NativeDelta | None] = asyncio.Queue()
        self._rpc: StdioJsonRpc | None = None
        self._host: ToolHost | None = None
        self._start: NativeStart | None = None
        self._thread_id = ""
        self._turn_id = ""
        self._idle = asyncio.Event()
        self._idle.set()
        self._model = ""
        self._effort: str | None = None
        self._failure: Failed | None = None
        self._turn_error = ""
        self._closing = False
        self._streamed: set[str] = set()
        self._summary_part: dict[str, int] = {}
        self._items: dict[str, dict[str, Any]] = {}
        self._compacting = False
        self._tasks: set[asyncio.Task[Any]] = set()
        self.version = ""
        self.mcp_fallback = False

    # The seam.

    async def start(self, start: NativeStart, host: ToolHost) -> None:
        self._start = start
        self._host = host
        self._model = start.model
        self._effort = start.effort
        try:
            try:
                await self._open(start, fallback=False)
            except _NeedsShim as refusal:
                missing = [name for name in SHIM_ENV if not start.env.get(name)]
                if missing:
                    raise _Unavailable(f"Codex refused Daedalus's tools ({refusal}), and the MCP fallback needs {', '.join(missing)}") from refusal
                logger.info("codex refused dynamic tools (%s); serving them through the MCP shim", refusal)
                self.mcp_fallback = True
                await self._open(start, fallback=True)
        except _Unavailable as exc:
            await self._fail(Failed(str(exc), login_hint=exc.login_hint))

    async def prompt(self, blocks: list[PromptBlock]) -> None:
        if not self._ready():
            return
        await self._turn_start(blocks)

    async def steer(self, blocks: list[PromptBlock], *, interrupt: bool) -> None:
        if not self._ready():
            return
        if interrupt and self._turn_id:
            await self._interrupt()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._idle.wait(), INTERRUPT_SETTLE_S)
        if not self._turn_id:
            await self._turn_start(blocks)
            return
        assert self._rpc is not None
        try:
            await self._rpc.request("turn/steer", {"threadId": self._thread_id, "input": self._input(blocks), "expectedTurnId": self._turn_id}, timeout=CALL_TIMEOUT_S)
        except JsonRpcError as exc:
            # The turn ended between the host's look and Codex's: the words start a turn of their own.
            logger.info("codex refused a steer (%s); starting a turn with it instead", exc.message)
            await self._turn_start(blocks)

    async def cancel(self) -> None:
        if self._ready() and self._turn_id:
            await self._interrupt()

    async def compact(self) -> None:
        if not self._ready():
            return
        assert self._rpc is not None
        try:
            await self._rpc.request("thread/compact/start", {"threadId": self._thread_id}, timeout=CALL_TIMEOUT_S)
        except JsonRpcError as exc:
            await self._queue.put(Failed(f"Codex could not compact the conversation: {exc.message}"))

    async def set_model(self, model: str, effort: str | None) -> None:
        # Both ride on the next `turn/start`, which Codex keeps for the turns after it.
        self._model = model
        self._effort = effort

    async def close(self) -> None:
        self._closing = True
        if self._rpc is not None:
            await self._rpc.close()
        await self._queue.put(None)

    async def events(self) -> AsyncIterator[NativeDelta]:
        while True:
            item = await self._queue.get()
            if item is None:
                return
            yield item

    # Opening the thread.

    async def _open(self, start: NativeStart, *, fallback: bool) -> None:
        argv = [self.binary, "app-server", "-c", "check_for_update_on_startup=false", *self.extra_args]
        if fallback:
            argv += ["-c", f"mcp_servers.daedalus={_toml(SHIM_ENTRY)}"]
        try:
            self._rpc = await StdioJsonRpc.spawn(
                argv,
                name="codex app-server",
                on_request=self._serve,
                on_notification=self._notified,
                env={**start.env, **NO_REMOTE_CONTROL},
                cwd=start.cwd,
            )
        except FileNotFoundError as exc:
            raise _Unavailable(f"Codex is not installed here ({self.binary} was not found)") from exc
        rpc = self._rpc
        watcher = asyncio.create_task(self._watch(rpc), name="codex-watch")
        self._tasks.add(watcher)
        watcher.add_done_callback(self._tasks.discard)
        try:
            hello = await rpc.request("initialize", {"clientInfo": {"name": "daedalus", "title": "Daedalus", "version": "1"}, "capabilities": {"experimentalApi": True}}, timeout=CALL_TIMEOUT_S)
            self.version = _version(str((hello or {}).get("userAgent") or ""))
            if self.version and _parse(self.version) < MINIMUM_VERSION:
                raise _Unavailable(f"Codex {self.version} is too old for native mode; {'.'.join(map(str, MINIMUM_VERSION))} or later is needed (written against {TARGET_VERSION})")
            await rpc.notify("initialized")
            account = await rpc.request("account/read", {}, timeout=CALL_TIMEOUT_S) or {}
            if account.get("account") is None and account.get("requiresOpenaiAuth"):
                raise _Unavailable("Codex is not signed in", LOGIN_HINT)
            result = await self._thread(start, fallback=fallback)
            thread = (result or {}).get("thread") or {}
            thread_id = thread.get("id") if isinstance(thread, dict) else None
            if not isinstance(thread_id, str) or not thread_id:
                raise _Unavailable("Codex's app server started no thread")
        except BaseException as exc:
            # Unhooked first, so the watcher does not report the exit this close causes.
            self._rpc = None
            await rpc.close()
            if isinstance(exc, JsonRpcClosed | TimeoutError):
                raise _Unavailable(f"Codex's app server did not answer: {exc}") from exc
            if isinstance(exc, JsonRpcError):
                raise _Unavailable(f"Codex's app server refused to start: {exc.message}") from exc
            raise
        self._thread_id = thread_id
        await self._queue.put(ProviderSession(thread_id))

    async def _thread(self, start: NativeStart, *, fallback: bool) -> Any:
        assert self._rpc is not None
        settings: dict[str, Any] = {"cwd": str(start.cwd), "approvalPolicy": APPROVAL_POLICY, "sandbox": SANDBOX}
        if start.model:
            settings["model"] = start.model
        if start.effort:
            settings["config"] = {"model_reasoning_effort": start.effort}
        if start.system_append:
            settings["developerInstructions"] = start.system_append
        if start.tools and not fallback:
            settings["dynamicTools"] = [
                {"type": "function", "name": spec.name, "description": spec.description, "inputSchema": spec.input_schema}
                for spec in start.tools
            ]
        try:
            if start.resume_id:
                try:
                    return await self._rpc.request("thread/resume", {"threadId": start.resume_id, "excludeTurns": True, **settings}, timeout=CALL_TIMEOUT_S)
                except JsonRpcError as exc:
                    if "no rollout" not in exc.message.lower():
                        raise _Unavailable(f"Codex could not resume thread {start.resume_id}: {exc.message}") from exc
                    logger.info("codex thread %s was never written to; starting a new one", start.resume_id)
            return await self._rpc.request("thread/start", {**settings, "serviceName": "daedalus"}, timeout=CALL_TIMEOUT_S)
        except JsonRpcError as exc:
            if not fallback and start.tools and "dynamictools" in exc.message.lower().replace("_", ""):
                raise _NeedsShim(exc.message) from exc
            raise _Unavailable(f"Codex refused the thread: {exc.message}") from exc

    async def _watch(self, rpc: StdioJsonRpc) -> None:
        await rpc.closed.wait()
        if rpc is self._rpc and not self._closing:
            await self._fail(Failed(f"Codex's app server stopped: {rpc.close_reason}"))

    # Turns.

    def _ready(self) -> bool:
        if self._failure is not None or self._rpc is None or not self._thread_id:
            self._queue.put_nowait(self._failure or Failed("Codex is not running"))
            return False
        return True

    async def _turn_start(self, blocks: list[PromptBlock]) -> None:
        assert self._rpc is not None
        params: dict[str, Any] = {"threadId": self._thread_id, "input": self._input(blocks), "clientUserMessageId": str(uuid.uuid4())}
        if self._model:
            params["model"] = self._model
        if self._effort:
            params["effort"] = self._effort
        self._idle.clear()
        try:
            result = await self._rpc.request("turn/start", params, timeout=CALL_TIMEOUT_S)
        except JsonRpcError as exc:
            self._idle.set()
            await self._queue.put(Failed(f"Codex refused the turn: {exc.message}"))
            return
        except JsonRpcClosed:
            self._idle.set()
            return  # the watcher reports the exit
        turn = (result or {}).get("turn") or {}
        if not self._turn_id and isinstance(turn, dict) and turn.get("status") == "inProgress":
            # `turn/started` may come after the answer; the turn is running either way.
            self._turn_id = str(turn.get("id") or "")

    async def _interrupt(self) -> None:
        assert self._rpc is not None
        with contextlib.suppress(JsonRpcError, JsonRpcClosed, TimeoutError):
            await self._rpc.request("turn/interrupt", {"threadId": self._thread_id, "turnId": self._turn_id}, timeout=CALL_TIMEOUT_S)

    @staticmethod
    def _input(blocks: list[PromptBlock]) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for block in blocks:
            if block.kind == "image" and block.path is not None:
                # Codex reads the picture itself; the host never inlines it.
                items.append({"type": "localImage", "path": str(block.path)})
            elif block.kind == "file" and block.path is not None:
                items.append({"type": "text", "text": f"[Attached file {block.name or block.path.name}: {block.path}. Read it if you need it.]", "text_elements": []})
            elif block.text:
                items.append({"type": "text", "text": block.text, "text_elements": []})
        return items

    async def _fail(self, failure: Failed) -> None:
        if self._failure is None:
            self._failure = failure
            self._turn_id = ""
            self._idle.set()
            await self._queue.put(failure)

    # What Codex asks of the host.

    async def _serve(self, method: str, params: dict[str, Any]) -> Any:
        if params.get("threadId") not in (None, self._thread_id):
            raise JsonRpcError(-32602, "not this client's thread")
        host = self._host
        assert host is not None
        if method == "item/tool/call":
            return await self._tool_call(host, params)
        if method == "item/commandExecution/requestApproval":
            command = str(params.get("command") or "")
            answer = await host.approve(NativeApproval(
                request_id=str(params.get("approvalId") or params.get("itemId") or uuid.uuid4()),
                kind="exec",
                tool_name="command",
                title=command or str(params.get("reason") or "Run a command"),
                detail={key: params[key] for key in ("command", "cwd", "reason", "commandActions", "additionalPermissions") if params.get(key) is not None},
                options=("allow_once", "allow_always", "deny"),
            ))
            return {"decision": _decision(answer, params.get("availableDecisions"))}
        if method == "item/fileChange/requestApproval":
            item = self._items.get(str(params.get("itemId") or ""), {})
            changes = [{"path": c.get("path"), "kind": _change_kind(c), "diff": c.get("diff")} for c in item.get("changes") or [] if isinstance(c, dict)]
            paths = ", ".join(str(c["path"]) for c in changes if c.get("path"))
            answer = await host.approve(NativeApproval(
                request_id=str(params.get("itemId") or uuid.uuid4()),
                kind="edit",
                tool_name="apply_patch",
                title=paths or str(params.get("reason") or "Change files"),
                detail={"reason": params.get("reason"), "grantRoot": params.get("grantRoot"), "changes": changes},
                options=("allow_once", "allow_always", "deny"),
            ))
            return {"decision": _decision(answer, None)}
        if method == "item/permissions/requestApproval":
            requested = params.get("permissions") if isinstance(params.get("permissions"), dict) else {}
            answer = await host.approve(NativeApproval(
                request_id=str(params.get("itemId") or uuid.uuid4()),
                kind="permission",
                tool_name="permissions",
                title=str(params.get("reason") or "Grant Codex more permissions"),
                detail={"permissions": requested, "cwd": params.get("cwd")},
                options=("allow_once", "allow_always", "deny"),
            ))
            if answer.decision in ("deny", "cancel"):
                return {"permissions": {}, "scope": "turn"}
            granted = {key: value for key, value in requested.items() if value is not None}
            return {"permissions": granted, "scope": "session" if answer.decision == "allow_always" else "turn"}
        if method == "item/tool/requestUserInput":
            return await self._questions(host, params)
        if method == "mcpServer/elicitation/request":
            # Only the operator's own MCP servers configured for Codex ask these; Daedalus's tools
            # never do. A form the app cannot show is declined rather than left to hang the turn.
            return {"action": "decline", "content": None, "_meta": None}
        if method == "currentTime/read":
            return {"currentTimeAt": int(time.time())}
        raise JsonRpcError(-32601, f"{method} is not handled by Daedalus")

    async def _tool_call(self, host: ToolHost, params: dict[str, Any]) -> dict[str, Any]:
        arguments = params.get("arguments")
        call = NativeToolCall(str(params.get("callId") or uuid.uuid4()), str(params.get("tool") or ""), arguments if isinstance(arguments, dict) else {})
        result = await host.call(call)
        items: list[dict[str, Any]] = []
        for part in result.content:
            if part.get("type") == "image" and part.get("data"):
                items.append({"type": "inputImage", "imageUrl": f"data:{part.get('mimeType') or 'image/png'};base64,{part['data']}"})
            elif part.get("type") == "text":
                items.append({"type": "inputText", "text": str(part.get("text") or "")})
        return {"contentItems": items, "success": not result.is_error}

    async def _questions(self, host: ToolHost, params: dict[str, Any]) -> dict[str, Any]:
        """Codex can ask several questions at once; each becomes one card, asked in turn. A question
        the operator dismisses ends the round: the rest would be asked of nobody."""
        answers: dict[str, Any] = {}
        for index, question in enumerate(q for q in params.get("questions") or [] if isinstance(q, dict)):
            options = tuple(str(o.get("label") or "") for o in question.get("options") or [] if isinstance(o, dict))
            answer = await host.approve(NativeApproval(
                request_id=f"{params.get('itemId') or 'question'}:{question.get('id') or index}",
                kind="question",
                tool_name="request_user_input",
                title=str(question.get("question") or question.get("header") or "Codex asks"),
                detail={"header": question.get("header"), "secret": bool(question.get("isSecret")), "other": bool(question.get("isOther")),
                        "descriptions": [str(o.get("description") or "") for o in question.get("options") or [] if isinstance(o, dict)]},
                options=options,
            ))
            if answer.decision in ("deny", "cancel"):
                break
            answers[str(question.get("id") or index)] = {"answers": [answer.text or ""]}
        return {"answers": answers}

    # What Codex reports.

    def _notified(self, method: str, params: dict[str, Any]) -> None:
        thread = params.get("threadId")
        if thread is None and isinstance(params.get("thread"), dict):
            thread = params["thread"].get("id")
        if thread is not None and self._thread_id and thread != self._thread_id:
            return  # Codex's helper threads (titles, memories), and subagents'
        put = self._queue.put_nowait
        if method == "turn/started":
            turn = params.get("turn") or {}
            self._turn_id = str(turn.get("id") or self._turn_id)
            self._turn_error = ""
            self._idle.clear()
            put(TurnStarted(self._turn_id))
        elif method == "item/agentMessage/delta":
            item = str(params.get("itemId") or "")
            self._streamed.add(item)
            put(TextDelta(item, str(params.get("delta") or "")))
        elif method in ("item/reasoning/summaryTextDelta", "item/reasoning/textDelta"):
            item = str(params.get("itemId") or "")
            text = str(params.get("delta") or "")
            part = params.get("summaryIndex")
            if isinstance(part, int):
                # Each summary part is a paragraph of its own; Codex sends them back to back.
                if item in self._summary_part and self._summary_part[item] != part:
                    text = "\n\n" + text
                self._summary_part[item] = part
            self._streamed.add(item)
            put(ThinkingDelta(item, text))
        elif method == "item/started":
            self._item(params.get("item"), started=True)
        elif method == "item/completed":
            self._item(params.get("item"), started=False)
        elif method == "thread/tokenUsage/updated":
            usage = params.get("tokenUsage")
            last = usage.get("last") if isinstance(usage, dict) else None
            if isinstance(last, dict):
                cached = int(last.get("cachedInputTokens") or 0)
                put(Usage(
                    # Codex counts the cached part inside the input; the contract keeps them apart.
                    input_tokens=max(int(last.get("inputTokens") or 0) - cached, 0),
                    output_tokens=int(last.get("outputTokens") or 0),
                    cache_read_tokens=cached,
                    cache_write_tokens=int(last.get("cacheWriteInputTokens") or 0),
                    raw=dict(usage) if isinstance(usage, dict) else {},
                ))
        elif method == "account/rateLimits/updated":
            limits = params.get("rateLimits")
            if isinstance(limits, dict):
                put(RateLimits(limits))
        elif method == "error":
            if not params.get("willRetry"):
                error = params.get("error")
                self._turn_error = str(error.get("message") or "") if isinstance(error, dict) else str(error or "")
        elif method == "thread/compacted":
            # The older notice, sent beside the item on some servers; one completion is enough.
            if self._compacting:
                self._compacting = False
                put(CompactionCompleted())
        elif method == "turn/completed":
            self._turn_completed(params.get("turn") or {})

    def _item(self, item: Any, *, started: bool) -> None:
        if not isinstance(item, dict):
            return
        kind = str(item.get("type") or "")
        ident = str(item.get("id") or "")
        put = self._queue.put_nowait
        if kind == "agentMessage" and not started:
            if ident not in self._streamed and item.get("text"):
                put(TextDelta(ident, str(item["text"])))
                self._streamed.add(ident)
            if ident in self._streamed:
                put(BlockStop(ident))
        elif kind == "reasoning" and not started:
            if ident not in self._streamed:
                text = "\n\n".join(str(part) for part in item.get("summary") or item.get("content") or [] if part)
                if text:
                    put(ThinkingDelta(ident, text))
                    self._streamed.add(ident)
            if ident in self._streamed:
                put(BlockStop(ident))
            self._summary_part.pop(ident, None)
        elif kind == "contextCompaction":
            if started:
                self._compacting = True
                put(CompactionStarted())
            elif self._compacting:
                self._compacting = False
                put(CompactionCompleted())
        elif kind == "dynamicToolCall":
            if started:
                arguments = item.get("arguments")
                put(ToolStarted(ident, str(item.get("tool") or ""), arguments if isinstance(arguments, dict) else {}, "daedalus"))
            else:
                text = "".join(str(part.get("text") or "") for part in item.get("contentItems") or [] if isinstance(part, dict))
                put(ToolFinished(ident, text, item.get("success") is False))
        elif kind in CLI_TOOL_ITEMS:
            if started:
                self._items[ident] = item
                put(ToolStarted(ident, _tool_name(item), _tool_arguments(item), "cli"))
            else:
                self._items.pop(ident, None)
                output, failed = _tool_output(item)
                put(ToolFinished(ident, output, failed))

    def _turn_completed(self, turn: Mapping[str, Any]) -> None:
        status = str(turn.get("status") or "completed")
        self._turn_id = ""
        self._streamed.clear()
        self._idle.set()
        put = self._queue.put_nowait
        if status == "interrupted":
            put(TurnEnded("cancelled"))
        elif status == "failed":
            error = turn.get("error") if isinstance(turn.get("error"), dict) else {}
            assert isinstance(error, dict)
            message = str(error.get("message") or self._turn_error or "the turn failed")
            put(Failed(message, login_hint=LOGIN_HINT if _error_tag(error.get("codexErrorInfo")) == "unauthorized" else None))
        else:
            put(TurnEnded("end_turn"))


class _NeedsShim(Exception):
    """The server refused `dynamicTools`; the tools go to it as an MCP server instead."""


class _Unavailable(Exception):
    def __init__(self, message: str, login_hint: str | None = None) -> None:
        super().__init__(message)
        self.login_hint = login_hint


def _decision(answer: ApprovalAnswer, available: Any) -> str:
    decision = APPROVAL_DECISIONS[answer.decision]
    if decision == "acceptForSession" and isinstance(available, list) and "acceptForSession" not in available:
        # A command Codex will not remember for the session can only be allowed once.
        return "accept"
    return decision


def _tool_name(item: Mapping[str, Any]) -> str:
    kind = str(item.get("type") or "")
    if kind == "commandExecution":
        return "command"
    if kind == "fileChange":
        return "apply_patch"
    if kind == "mcpToolCall":
        return f"{item.get('server') or 'mcp'}.{item.get('tool') or ''}"
    return kind


def _tool_arguments(item: Mapping[str, Any]) -> dict[str, Any]:
    kind = str(item.get("type") or "")
    if kind == "commandExecution":
        return {"command": item.get("command"), "cwd": item.get("cwd")}
    if kind == "fileChange":
        return {"changes": [{"path": c.get("path"), "kind": _change_kind(c)} for c in item.get("changes") or [] if isinstance(c, dict)]}
    if kind == "mcpToolCall":
        arguments = item.get("arguments")
        return arguments if isinstance(arguments, dict) else {}
    if kind == "webSearch":
        return {"query": item.get("query")}
    if kind == "imageView":
        return {"path": item.get("path")}
    return {}


def _tool_output(item: Mapping[str, Any]) -> tuple[str, bool]:
    kind = str(item.get("type") or "")
    status = str(item.get("status") or "completed")
    failed = status not in ("completed", "inProgress")
    if kind == "commandExecution":
        code = item.get("exitCode")
        return str(item.get("aggregatedOutput") or ""), failed or (isinstance(code, int) and code != 0)
    if kind == "fileChange":
        return "\n".join(f"{_change_kind(c)}: {c.get('path')}" for c in item.get("changes") or [] if isinstance(c, dict)), failed
    if kind == "mcpToolCall":
        error = item.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"]), True
        result = item.get("result") if isinstance(item.get("result"), dict) else {}
        assert isinstance(result, dict)
        return "".join(str(part.get("text") or "") for part in result.get("content") or [] if isinstance(part, dict)), failed
    return "", failed


def _change_kind(change: Mapping[str, Any]) -> str:
    """`add`, `delete` or `update`: Codex sends the kind as an object, `{"type": "update", …}`."""
    kind = change.get("kind")
    return str(kind.get("type") or "") if isinstance(kind, dict) else str(kind or "")


def _error_tag(info: Any) -> str:
    """A `codexErrorInfo` as one name: a string as it is, an object by its one key."""
    if isinstance(info, str):
        return info
    if isinstance(info, dict) and len(info) == 1:
        return str(next(iter(info)))
    return ""


def _version(user_agent: str) -> str:
    """The server's version from its user agent, `daedalus/0.167.0 (…)`: the name is the client's
    own, the version is Codex's."""
    found = re.search(r"/(\d+\.\d+\.\d+)", user_agent)
    return found.group(1) if found else ""


def _parse(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _toml(value: Any) -> str:
    """A value as an inline TOML literal, for `-c`. JSON's string escapes are TOML's."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list | tuple):
        return "[" + ",".join(_toml(v) for v in value) + "]"
    if isinstance(value, Mapping):
        return "{" + ",".join(f"{k}={_toml(v)}" for k, v in value.items()) + "}"
    raise TypeError(f"no TOML for {type(value).__name__}")
