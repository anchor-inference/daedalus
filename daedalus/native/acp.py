"""Antigravity's `agy acp`, driven over the Agent Client Protocol from inside the host process.

Antigravity's terms allow exactly this shape: the unmodified client, wrapped through its supported
interface (ACP), with our tools added through a supported extension mechanism (an MCP server). They
forbid reusing its OAuth tokens anywhere else and using it as a raw model proxy, which is why there is
no key proxy route for it and why nothing here reads its login: `agy` keeps and refreshes its own.

Daedalus's tools reach `agy` through a stdio MCP server, :mod:`daedalus.native.mcp_stdio`, because
`agy` advertises no `mcpCapabilities` and so takes stdio servers only. The shim relays each call to
the host's `/api/native/sessions/{id}/tools/call` route, which runs it under the chat's policy. This
adapter never calls `ToolHost.call` itself; it reports those calls (`origin="daedalus"`) from the
`tool_call` updates `agy` sends about them, so the transcript shows them once, here, and the route
only has to run them.

This is a separate client from :mod:`daedalus.harness.cursor_bridge`, not a shared one: that bridge is
copied byte for byte into a launch folder and run by a bare `python3` beside a terminal, so it cannot
import anything from this package, and what it emits is a terminal staff event, not a `NativeDelta`.
"""

from __future__ import annotations

import asyncio
import base64
import collections
import contextlib
import json
import logging
import mimetypes
import re
import sys
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import daedalus
from daedalus.host.gitrun import child_environment
from daedalus.native.contract import (
    ApprovalAnswer,
    BlockStop,
    CompactionCompleted,
    CompactionStarted,
    Failed,
    NativeApproval,
    NativeDelta,
    NativeStart,
    PromptBlock,
    ProviderSession,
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

PROTOCOL_VERSION = 1
LOGIN_HINT = "agy acp --login"
SERVER_NAME = "daedalus"
"""The MCP server's name as `agy` sees it. `agy` names that server's tools `mcp_daedalus_<tool>`,
which is how a `tool_call` update is told apart from one of its own tools."""
SHIM_ENV_PREFIX = "DAEDALUS_NATIVE_"
SETUP_TIMEOUT_S = 90.0
CLOSE_GRACE_S = 3.0
LINE_LIMIT = 64 * 1024 * 1024
"""One ACP frame is one line, and a frame can carry a base64 picture or a whole file's diff: the
asyncio default of 64 KiB per line would end the session on the first large tool result."""
AUTH_REQUIRED_CODE = -32000
SIGNED_OUT_PHRASES = (
    "authentication required", "auth_required", "not signed in", "please sign in", "not logged in",
    "login required", "sign in to", "unauthenticated",
)
STOP_REASONS = {
    "end_turn": "end_turn",
    "cancelled": "cancelled",
    "refusal": "refusal",
    "max_tokens": "max_tokens",
    # The contract has no word for "the agent hit its own request cap"; like max_tokens it means
    # the turn stopped on a limit, not because the agent was done.
    "max_turn_requests": "max_tokens",
}
EFFORT_ALIASES = {"low": ("minimal",), "max": ("xhigh",), "xhigh": ("max",)}
OWN_TOOL_PATTERNS = (
    re.compile(rf"^mcp_{SERVER_NAME}_(.+)$"),
    re.compile(rf"^mcp__{SERVER_NAME}__(.+)$"),
    re.compile(rf"^Run mcp_{SERVER_NAME}_(.+)$"),
    re.compile(rf"^(.+) \({SERVER_NAME} MCP Server\)$"),
    re.compile(rf"^{SERVER_NAME}/(.+)$"),
)


class AcpError(RuntimeError):
    """An error the agent answered a request with."""

    def __init__(self, code: int | None, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.data = data


def signed_out(text: str, code: int | None = None) -> bool:
    """Whether an error means `agy` has no usable login.

    ACP reserves -32000 for "authentication required"; `agy` also says so in words on stderr when it
    dies before it can answer at all, so the words are checked as well as the code."""
    lowered = text.lower()
    if code == AUTH_REQUIRED_CODE and "auth" in lowered:
        return True
    return any(phrase in lowered for phrase in SIGNED_OUT_PHRASES)


def default_shim_argv() -> list[str]:
    """How `agy` starts the MCP shim: this interpreter, with `-P` so that a project folder holding its
    own `daedalus/` (this repository, when the agent works on itself) cannot shadow the host's copy."""
    return [sys.executable, "-P", "-m", "daedalus.native.mcp_stdio"]


def own_tool(update: dict[str, Any]) -> str | None:
    """The Daedalus tool a `tool_call` names, or None when it is one of `agy`'s own.

    Only a call of kind `other` (or none) counts: a shell command whose text merely mentions
    `mcp_daedalus_x` is still a shell command, and treating it as ours would let it skip the question."""
    kind = update.get("kind")
    if kind not in (None, "other"):
        return None
    for field in (update.get("name"), update.get("title")):
        if not isinstance(field, str):
            continue
        for pattern in OWN_TOOL_PATTERNS:
            match = pattern.match(field.strip())
            if match:
                return match.group(1)
    return None


def _text_of(content: Any) -> str:
    if isinstance(content, dict) and content.get("type") == "text":
        return str(content.get("text") or "")
    return ""


def tool_output(update: dict[str, Any]) -> str:
    """What a finished tool showed, as text: its content blocks, else its raw output."""
    parts: list[str] = []
    for item in update.get("content") or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "content":
            text = _text_of(item.get("content"))
            if text:
                parts.append(text)
        elif item.get("type") == "diff":
            parts.append(f"Changed {item.get('path') or 'a file'}")
    if parts:
        return "\n".join(parts)
    raw = update.get("rawOutput")
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw
    return json.dumps(raw, ensure_ascii=False)


def _options(option: dict[str, Any]) -> list[dict[str, Any]]:
    """The values of a select config option, its groups flattened."""
    values: list[dict[str, Any]] = []
    for item in option.get("options") or []:
        if not isinstance(item, dict):
            continue
        if isinstance(item.get("options"), list):
            values.extend(entry for entry in item["options"] if isinstance(entry, dict))
        elif "value" in item:
            values.append(item)
    return values


def choose_option(options: Sequence[dict[str, Any]], decision: str) -> str | None:
    """The `optionId` that carries the operator's decision, or None to answer `cancelled`.

    The ids are the agent's own; the kinds are ACP's (`allow_once`, `allow_always`, `reject_once`,
    `reject_always`). "Always" falls back to "once" rather than to nothing: the operator said yes."""
    wanted = {
        "allow_once": ("allow_once",),
        "allow_always": ("allow_always", "allow_once"),
        "deny": ("reject_once", "reject_always"),
    }.get(decision, ())
    for kind in wanted:
        for option in options:
            if option.get("kind") == kind and option.get("optionId"):
                return str(option["optionId"])
    return None


@dataclass
class _Work:
    kind: str  # "prompt" or "compact"
    blocks: list[PromptBlock]


class _Connection:
    """Newline-delimited JSON-RPC 2.0 over a child's stdin and stdout."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self.process = process
        self.next_id = 0
        self.pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self.lock = asyncio.Lock()

    async def send(self, message: dict[str, Any]) -> None:
        stdin = self.process.stdin
        if stdin is None or stdin.is_closing():
            raise ConnectionError("agy is no longer reading")
        async with self.lock:
            stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode())
            await stdin.drain()

    async def request(self, method: str, params: dict[str, Any], timeout: float | None = SETUP_TIMEOUT_S) -> dict[str, Any]:
        self.next_id += 1
        ident = self.next_id
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self.pending[ident] = future
        try:
            await self.send({"jsonrpc": "2.0", "id": ident, "method": method, "params": params})
            reply = await asyncio.wait_for(future, timeout)
        finally:
            self.pending.pop(ident, None)
        error = reply.get("error")
        if error is not None:
            if isinstance(error, dict):
                raise AcpError(error.get("code"), str(error.get("message") or error), error.get("data"))
            raise AcpError(None, str(error))
        result = reply.get("result")
        return result if isinstance(result, dict) else {}

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        await self.send({"jsonrpc": "2.0", "method": method, "params": params})

    async def respond(self, ident: Any, result: dict[str, Any] | None = None, error: dict[str, Any] | None = None) -> None:
        message: dict[str, Any] = {"jsonrpc": "2.0", "id": ident}
        if error is not None:
            message["error"] = error
        else:
            message["result"] = result or {}
        with contextlib.suppress(ConnectionError, OSError):
            await self.send(message)

    def resolve(self, message: dict[str, Any]) -> None:
        future = self.pending.get(message.get("id"))  # type: ignore[arg-type]
        if future is not None and not future.done():
            future.set_result(message)

    def abandon(self, reason: str) -> None:
        for future in self.pending.values():
            if not future.done():
                future.set_exception(ConnectionError(reason))


class AcpAdapter:
    """One chat's `agy acp` process, speaking ACP version 1 as the client.

    Steering has no injection in ACP: a steer without interrupt waits for the running prompt to end
    and goes as the next prompt (queued steers merge into one); a steer with interrupt cancels the
    running prompt first. The interrupted turn still ends with `TurnEnded("cancelled")`, then the
    steer starts a turn of its own, which is what really happened in `agy`.
    """

    vendor: Vendor = "agy"

    def __init__(self, argv: Sequence[str] = ("agy", "acp"), *, shim_argv: Sequence[str] | None = None,
                 setup_timeout: float = SETUP_TIMEOUT_S) -> None:
        self.argv = list(argv)
        self.shim_argv = list(shim_argv) if shim_argv is not None else default_shim_argv()
        self.setup_timeout = setup_timeout
        self.session_id = ""
        self.capabilities: dict[str, Any] = {}
        self.models: dict[str, Any] = {}
        self.config_options: list[dict[str, Any]] = []
        self._start: NativeStart | None = None
        self._host: ToolHost | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._connection: _Connection | None = None
        self._tasks: list[asyncio.Task[Any]] = []
        self._stderr_task: asyncio.Task[None] | None = None
        self._failure: Failed | None = None
        self._stderr: collections.deque[str] = collections.deque(maxlen=40)
        self._events: asyncio.Queue[NativeDelta | None] = asyncio.Queue()
        self._queue: collections.deque[_Work] = collections.deque()
        self._turn: asyncio.Task[None] | None = None
        self._turn_id = ""
        self._turn_count = 0
        self._block: tuple[str, str] | None = None
        self._block_count = 0
        self._plan_count = 0
        self._tools: dict[str, dict[str, Any]] = {}
        self._tools_started: set[str] = set()
        self._tools_finished: set[str] = set()
        self._permissions: dict[Any, asyncio.Task[None]] = {}
        self._pending_instructions = ""
        self._images = False
        self._replaying = False
        self._compacting = False
        self._compaction_text: list[str] = []
        self._ready = False
        self._closing = False
        self._dead = False

    # The adapter's side of the contract.

    async def start(self, start: NativeStart, host: ToolHost) -> None:
        self._start = start
        self._host = host
        try:
            self._process = await asyncio.create_subprocess_exec(
                *self.argv, cwd=str(start.cwd), env=self._client_env(start), limit=LINE_LIMIT,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            self._fail(f"Antigravity could not be started ({self.argv[0]}): {exc}")
            return
        self._connection = _Connection(self._process)
        self._stderr_task = asyncio.create_task(self._read_stderr())
        self._tasks = [asyncio.create_task(self._read()), self._stderr_task]
        try:
            await self._open_session(start)
        except AcpError as exc:
            self._fail_from(exc, "Antigravity refused to open a session")
            return
        except (ConnectionError, TimeoutError) as exc:
            if not self._dead:
                self._fail(f"Antigravity did not open a session: {exc or type(exc).__name__}")
            return
        self._ready = True
        self._pump()

    async def prompt(self, blocks: list[PromptBlock]) -> None:
        if self._refuse_when_dead():
            return
        self._queue.append(_Work("prompt", list(blocks)))
        self._pump()

    async def steer(self, blocks: list[PromptBlock], *, interrupt: bool) -> None:
        if self._refuse_when_dead():
            return
        self._queue.append(_Work("prompt", list(blocks)))
        if interrupt and self._busy():
            await self._interrupt()
        self._pump()

    async def cancel(self) -> None:
        self._queue.clear()
        await self._interrupt()

    async def compact(self) -> None:
        if self._refuse_when_dead():
            return
        self._queue.append(_Work("compact", []))
        self._pump()

    async def set_model(self, model: str, effort: str | None) -> None:
        """Switch in place. Raises `AcpError` when `agy` does not offer the model or refuses it: the
        operator asked for something that did not happen, and saying nothing would hide it."""
        if self._start is not None:
            self._start = replace(self._start, model=model, effort=effort)
        if self.session_id:
            await self._apply_model(model, effort)

    async def close(self) -> None:
        self._closing = True
        self._queue.clear()
        for task in list(self._permissions.values()):
            task.cancel()
        if self._turn is not None and not self._turn.done():
            self._turn.cancel()
        process = self._process
        if process is not None and process.returncode is None:
            if process.stdin is not None and not process.stdin.is_closing():
                process.stdin.close()
            try:
                await asyncio.wait_for(process.wait(), CLOSE_GRACE_S)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), CLOSE_GRACE_S)
                except TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        process.kill()
                    await process.wait()
        for task in self._tasks:
            task.cancel()
        self._events.put_nowait(None)

    async def events(self) -> AsyncIterator[NativeDelta]:
        while True:
            item = await self._events.get()
            if item is None:
                return
            yield item

    # Opening the session.

    def _client_env(self, start: NativeStart) -> dict[str, str]:
        """`agy`'s environment: the allowlist every child of the host gets, plus what the run gave for
        finding the login. The shim's token stays out of it: `agy` runs shell commands for the model,
        and a token in their environment would be a token the model can read."""
        extra = {key: value for key, value in start.env.items() if not key.startswith(SHIM_ENV_PREFIX)}
        return child_environment(extra)

    def _shim_server(self, start: NativeStart) -> dict[str, Any]:
        env = {key: value for key, value in start.env.items() if key.startswith(SHIM_ENV_PREFIX)}
        env.setdefault("DAEDALUS_NATIVE_SESSION", start.session_id)
        # In the container the host runs from its checkout without installing itself, and `-P` drops
        # the working folder from the path: the package's own root has to be named.
        env["PYTHONPATH"] = str(Path(daedalus.__file__).resolve().parents[1])
        return {
            "name": SERVER_NAME,
            "command": self.shim_argv[0],
            "args": self.shim_argv[1:],
            "env": [{"name": key, "value": value} for key, value in env.items()],
        }

    async def _open_session(self, start: NativeStart) -> None:
        connection = self._require_connection()
        hello = await connection.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
            "clientInfo": {"name": "daedalus", "version": daedalus.__version__},
        }, self.setup_timeout)
        version = hello.get("protocolVersion")
        if version != PROTOCOL_VERSION:
            raise AcpError(None, f"agy speaks ACP version {version}; Daedalus speaks {PROTOCOL_VERSION}. Update agy.")
        self.capabilities = hello.get("agentCapabilities") or {}
        self._images = bool((self.capabilities.get("promptCapabilities") or {}).get("image"))
        sessions = self.capabilities.get("sessionCapabilities") or {}
        servers = [self._shim_server(start)]
        cwd = str(start.cwd)
        if start.resume_id:
            restore = [method for method, offered in (
                ("session/resume", "resume" in sessions),
                ("session/load", bool(self.capabilities.get("loadSession"))),
            ) if offered]
            for method in restore:
                # `session/load` replays the whole conversation as updates before it answers; the
                # transcript already holds it, so the replay is swallowed rather than shown twice.
                self._replaying = method == "session/load"
                try:
                    result = await connection.request(method, {"sessionId": start.resume_id, "cwd": cwd, "mcpServers": servers},
                                                      self.setup_timeout)
                except AcpError as exc:
                    if signed_out(str(exc), exc.code):
                        raise
                    logger.info("agy could not %s %s: %s", method, start.resume_id, exc)
                    continue
                finally:
                    self._replaying = False
                self.session_id = start.resume_id
                self._note_session(result)
                break
        if not self.session_id:
            params: dict[str, Any] = {"cwd": cwd, "mcpServers": servers}
            if start.system_append:
                if self._system_append_offered():
                    params["_meta"] = {"antigravity": {"systemPrompt": {"append": start.system_append}}}
                else:
                    self._pending_instructions = start.system_append
            result = await connection.request("session/new", params, self.setup_timeout)
            self.session_id = str(result.get("sessionId") or "")
            if not self.session_id:
                raise AcpError(None, "agy opened a session without an id")
            self._note_session(result)
        self._emit(ProviderSession(self.session_id))
        if start.model or start.effort:
            try:
                await self._apply_model(start.model, start.effort)
            except AcpError as exc:
                if signed_out(str(exc), exc.code):
                    raise
                # A start must not fail on a model the catalogue named differently: the chat still
                # runs, on agy's own choice, and the log says which.
                logger.warning("agy kept its own model instead of %s/%s: %s", start.model, start.effort, exc)

    def _system_append_offered(self) -> bool:
        meta = self.capabilities.get("_meta") or {}
        return (((meta.get("antigravity") or {}).get("systemPrompt") or {}).get("append")) is True

    def _note_session(self, result: dict[str, Any]) -> None:
        if isinstance(result.get("models"), dict):
            self.models = result["models"]
        if isinstance(result.get("configOptions"), list):
            self.config_options = [option for option in result["configOptions"] if isinstance(option, dict)]

    def _option(self, category: str) -> dict[str, Any] | None:
        matches = [option for option in self.config_options if option.get("category") == category]
        if category == "model" and not matches:
            matches = [option for option in self.config_options if option.get("id") == "model"]
        return matches[0] if matches else None

    async def _apply_model(self, model: str, effort: str | None) -> None:
        connection = self._require_connection()
        if model:
            option = self._option("model")
            if option is not None:
                values = [str(item.get("value")) for item in _options(option)]
                if model not in values:
                    raise AcpError(None, f"agy does not offer the model {model}; it offers {', '.join(values) or 'none'}")
                if option.get("currentValue") != model:
                    result = await connection.request("session/set_config_option", {
                        "sessionId": self.session_id, "configId": option.get("id"), "value": model})
                    self._after_config(result, option, model)
            elif self.models.get("availableModels"):
                ids = [str(item.get("modelId")) for item in self.models["availableModels"] if isinstance(item, dict)]
                if model not in ids:
                    raise AcpError(None, f"agy does not offer the model {model}; it offers {', '.join(ids) or 'none'}")
                if self.models.get("currentModelId") != model:
                    await connection.request("session/set_model", {"sessionId": self.session_id, "modelId": model})
                    self.models["currentModelId"] = model
            else:
                raise AcpError(None, "agy does not let a client choose its model")
        if effort:
            option = self._option("thought_level")
            if option is None:
                return  # agy offers no effort for this model; there is nothing to set
            values = [str(item.get("value")) for item in _options(option)]
            value = effort if effort in values else next((alias for alias in EFFORT_ALIASES.get(effort, ()) if alias in values), None)
            if value is None:
                raise AcpError(None, f"agy does not offer the effort {effort}; it offers {', '.join(values) or 'none'}")
            if option.get("currentValue") != value:
                result = await connection.request("session/set_config_option", {
                    "sessionId": self.session_id, "configId": option.get("id"), "value": value})
                self._after_config(result, option, value)

    def _after_config(self, result: dict[str, Any], option: dict[str, Any], value: str) -> None:
        if isinstance(result.get("configOptions"), list):
            self._note_session(result)
        else:
            option["currentValue"] = value

    # Turns.

    def _busy(self) -> bool:
        return self._turn is not None and not self._turn.done()

    def _pump(self) -> None:
        if not self._ready or self._busy() or not self._queue or self._closing or self._dead:
            return
        work = self._queue.popleft()
        if work.kind == "prompt":
            # Steers that waited behind one prompt go together as the next one, in the order sent.
            while self._queue and self._queue[0].kind == "prompt":
                work.blocks.extend(self._queue.popleft().blocks)
        self._turn = asyncio.create_task(self._run(work))

    async def _run(self, work: _Work) -> None:
        try:
            if work.kind == "compact":
                await self._compact()
            else:
                await self._prompt(work.blocks)
        finally:
            self._turn = None
            self._pump()

    async def _prompt(self, blocks: list[PromptBlock]) -> None:
        connection = self._require_connection()
        self._turn_count += 1
        self._turn_id = f"{self.session_id}:{self._turn_count}"
        self._block = None
        self._tools.clear()
        self._tools_started.clear()
        self._tools_finished.clear()
        self._emit(TurnStarted(self._turn_id))
        try:
            result = await connection.request("session/prompt", {"sessionId": self.session_id, "prompt": self._content(blocks)}, None)
        except AcpError as exc:
            self._end_open(cancelled=True)
            self._fail_from(exc, "Antigravity could not answer")
            return
        except ConnectionError:
            self._end_open(cancelled=True)
            return  # the reader has already said that agy is gone
        reason = STOP_REASONS.get(str(result.get("stopReason") or "end_turn"), "end_turn")
        self._end_open(cancelled=reason == "cancelled")
        usage = result.get("usage")
        if isinstance(usage, dict):
            self._emit(Usage(
                input_tokens=int(usage.get("inputTokens") or 0),
                output_tokens=int(usage.get("outputTokens") or 0),
                cache_read_tokens=int(usage.get("cachedReadTokens") or 0),
                cache_write_tokens=int(usage.get("cachedWriteTokens") or 0),
                raw=usage,
            ))
        self._emit(TurnEnded(reason))

    async def _compact(self) -> None:
        """`agy` compacts on the `/compact` command, sent as a prompt. Its reply is the summary, not a
        turn of the conversation, so nothing from it reaches the transcript as text."""
        connection = self._require_connection()
        self._compacting = True
        self._compaction_text = []
        self._emit(CompactionStarted())
        try:
            await connection.request("session/prompt", {"sessionId": self.session_id, "prompt": [{"type": "text", "text": "/compact"}]}, None)
        except AcpError as exc:
            if signed_out(str(exc), exc.code):
                self._fail_from(exc, "Antigravity could not compact")
                return
            logger.warning("agy could not compact: %s", exc)
        except ConnectionError:
            return
        finally:
            self._compacting = False
        self._emit(CompactionCompleted("".join(self._compaction_text).strip()))

    async def _interrupt(self) -> None:
        """Ask `agy` to stop the running prompt. ACP says the client answers every permission request
        still open as `cancelled` once it has cancelled; the prompt then ends with `cancelled`."""
        for ident, task in list(self._permissions.items()):
            task.cancel()
            await self._require_connection().respond(ident, {"outcome": {"outcome": "cancelled"}})
        self._permissions.clear()
        if self._busy() and self._connection is not None:
            with contextlib.suppress(ConnectionError, OSError):
                await self._connection.notify("session/cancel", {"sessionId": self.session_id})

    def _content(self, blocks: list[PromptBlock]) -> list[dict[str, Any]]:
        content: list[dict[str, Any]] = []
        if self._pending_instructions:
            # An agy without the system prompt extension still gets the instructions, as the first
            # words of the first prompt, which is the next best place.
            content.append({"type": "text", "text": f"<system_instructions>\n{self._pending_instructions}\n</system_instructions>"})
            self._pending_instructions = ""
        for block in blocks:
            path = self._absolute(block.path)
            if block.kind == "text":
                content.append({"type": "text", "text": block.text})
            elif block.kind == "image" and path is not None:
                if not self._images:
                    content.append({"type": "text", "text": f"[image attachment on disk: {path}]"})
                    continue
                try:
                    data = base64.b64encode(path.read_bytes()).decode("ascii")
                except OSError:
                    content.append({"type": "text", "text": f"[unreadable image attachment: {path}]"})
                    continue
                mime = block.mime or mimetypes.guess_type(path.name)[0] or "image/png"
                content.append({"type": "image", "data": data, "mimeType": mime})
            elif path is not None:
                link: dict[str, Any] = {"type": "resource_link", "uri": path.as_uri(), "name": block.name or path.name}
                if block.mime:
                    link["mimeType"] = block.mime
                content.append(link)
            elif block.text:
                content.append({"type": "text", "text": block.text})
        return content

    def _absolute(self, path: Path | None) -> Path | None:
        if path is None:
            return None
        if not path.is_absolute() and self._start is not None:
            path = self._start.cwd / path
        return path.resolve()

    # What agy sends.

    async def _read(self) -> None:
        process = self._process
        connection = self._connection
        assert process is not None and process.stdout is not None and connection is not None
        try:
            while line := await process.stdout.readline():
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                if "method" in message and "id" in message:
                    self._on_request(message)
                elif "method" in message:
                    if message["method"] == "session/update":
                        self._on_update(message.get("params") or {})
                elif "id" in message:
                    connection.resolve(message)
        except (ConnectionError, ValueError) as exc:
            logger.warning("agy's output could not be read: %s", exc)
        await process.wait()
        if self._stderr_task is not None:
            # The last words on stderr are usually the reason; let them arrive before quoting them.
            with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(asyncio.shield(self._stderr_task), 1.0)
        connection.abandon("agy exited")
        if self._closing:
            return
        tail = "\n".join(self._stderr).strip()
        message = f"Antigravity stopped (exit {process.returncode})" + (f": {tail[-600:]}" if tail else "")
        self._end_open(cancelled=True)
        self._fail(message, LOGIN_HINT if signed_out(tail) else None)

    async def _read_stderr(self) -> None:
        process = self._process
        assert process is not None and process.stderr is not None
        while line := await process.stderr.readline():
            self._stderr.append(line.decode("utf-8", "replace").rstrip())

    def _on_request(self, message: dict[str, Any]) -> None:
        method = message.get("method")
        ident = message.get("id")
        params = message.get("params") or {}
        if method == "session/request_permission":
            task = asyncio.create_task(self._permission(ident, params))
            self._permissions[ident] = task
            task.add_done_callback(lambda _: self._permissions.pop(ident, None))
            return
        # The client advertised neither file system nor terminal access, so agy has no business
        # asking for them; anything else is a request this client does not know.
        asyncio.create_task(self._require_connection().respond(ident, error={"code": -32601, "message": f"{method} is not offered by this client"}))

    async def _permission(self, ident: Any, params: dict[str, Any]) -> None:
        connection = self._require_connection()
        tool = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
        options = [option for option in params.get("options") or [] if isinstance(option, dict)]
        call_id = str(tool.get("toolCallId") or "")
        merged = self._merge_tool(call_id, tool) if call_id else dict(tool)
        if own_tool(merged) is not None:
            # agy asks before it calls any MCP tool. Daedalus's tools ask the operator themselves,
            # under the chat's policy, in the route the shim calls: asking here too would ask twice.
            await connection.respond(ident, {"outcome": self._outcome(options, "allow_once")})
            return
        if self._compacting or self._closing or self._host is None:
            await connection.respond(ident, {"outcome": {"outcome": "cancelled"}})
            return
        if call_id:
            self._start_tool(call_id, force=True)
        kind = tool.get("kind")
        title = str(tool.get("title") or tool.get("name") or kind or "Antigravity asks to act")
        approval = NativeApproval(
            request_id=f"acp-{ident}",
            kind="exec" if kind == "execute" else "edit" if kind in ("edit", "delete", "move") else "permission",
            tool_name=str(tool.get("name") or kind or "tool"),
            title=title[:300],
            detail={key: value for key, value in (
                ("call_id", call_id or None), ("kind", kind), ("input", tool.get("rawInput")),
                ("locations", tool.get("locations")), ("content", tool.get("content")),
            ) if value is not None},
        )
        try:
            answer = await self._host.approve(approval)
        except asyncio.CancelledError:
            return  # cancel() or close() answered for us
        except Exception:
            logger.exception("the approval for agy's %s failed; refusing it", title)
            answer = ApprovalAnswer("deny")
        await connection.respond(ident, {"outcome": self._outcome(options, answer.decision)})

    @staticmethod
    def _outcome(options: list[dict[str, Any]], decision: str) -> dict[str, Any]:
        chosen = choose_option(options, decision)
        return {"outcome": "selected", "optionId": chosen} if chosen else {"outcome": "cancelled"}

    def _on_update(self, params: dict[str, Any]) -> None:
        if self._replaying or params.get("sessionId") != self.session_id:
            return
        update = params.get("update")
        if not isinstance(update, dict):
            return
        kind = update.get("sessionUpdate")
        if kind == "config_option_update" and isinstance(update.get("configOptions"), list):
            self._note_session(update)
            return
        if kind == "current_model_update" and update.get("modelId") and self.models:
            self.models["currentModelId"] = update["modelId"]
            return
        if self._compacting:
            if kind == "agent_message_chunk":
                self._compaction_text.append(_text_of(update.get("content")))
            return
        if not self._busy():
            return  # nothing outside a prompt belongs to a turn
        if kind == "agent_message_chunk":
            text = _text_of(update.get("content"))
            if text:
                self._emit(TextDelta(self._block_for("text"), text))
        elif kind == "agent_thought_chunk":
            text = _text_of(update.get("content"))
            if text:
                self._emit(ThinkingDelta(self._block_for("thinking"), text))
        elif kind in ("tool_call", "tool_call_update"):
            self._on_tool(update)
        elif kind == "plan":
            self._on_plan(update)
        elif kind == "usage_update":
            # The context window's fill, not a bill: the token counts of a turn come with its end.
            self._emit(Usage(raw={key: value for key, value in update.items() if key != "sessionUpdate"}))

    def _block_for(self, kind: str) -> str:
        if self._block is not None and self._block[0] == kind:
            return self._block[1]
        self._close_block()
        self._block_count += 1
        block_id = f"{self._turn_id}:{self._block_count}"
        self._block = (kind, block_id)
        return block_id

    def _close_block(self) -> None:
        if self._block is not None:
            self._emit(BlockStop(self._block[1]))
            self._block = None

    def _merge_tool(self, call_id: str, update: dict[str, Any]) -> dict[str, Any]:
        merged = self._tools.setdefault(call_id, {})
        merged.update({key: value for key, value in update.items() if value is not None and key != "sessionUpdate"})
        return merged

    def _on_tool(self, update: dict[str, Any]) -> None:
        call_id = str(update.get("toolCallId") or "")
        if not call_id:
            return
        self._close_block()
        merged = self._merge_tool(call_id, update)
        self._start_tool(call_id)
        status = merged.get("status")
        if status in ("completed", "failed", "cancelled") and call_id in self._tools_started and call_id not in self._tools_finished:
            self._tools_finished.add(call_id)
            self._emit(ToolFinished(call_id, tool_output(merged), is_error=status != "completed"))

    def _start_tool(self, call_id: str, *, force: bool = False) -> None:
        """Report a tool call once its arguments are known. agy often announces a call before it has
        its input and sends the input in the next update; reporting the bare announcement would show
        a call with no arguments, so it waits for the input, a status past pending, or a question."""
        if call_id in self._tools_started:
            return
        merged = self._tools.get(call_id) or {}
        if not force and merged.get("rawInput") is None and merged.get("status") in (None, "pending"):
            return
        self._tools_started.add(call_id)
        name, arguments, origin = describe_tool(merged)
        self._emit(ToolStarted(call_id, name, arguments, origin))

    def _on_plan(self, update: dict[str, Any]) -> None:
        entries = [entry for entry in update.get("entries") or [] if isinstance(entry, dict)]
        self._close_block()
        self._plan_count += 1
        call_id = f"{self._turn_id}:plan:{self._plan_count}"
        marks = {"completed": "[x]", "in_progress": "[~]"}
        text = "\n".join(f"{marks.get(str(entry.get('status')), '[ ]')} {entry.get('content') or ''}" for entry in entries)
        self._emit(ToolStarted(call_id, "Plan", {"entries": entries}, "cli"))
        self._emit(ToolFinished(call_id, text))

    def _end_open(self, *, cancelled: bool) -> None:
        """Close what the turn left open, so the transcript has no block or tool still running."""
        self._close_block()
        for call_id in list(self._tools):
            if call_id not in self._tools_started:
                self._start_tool(call_id, force=True)
            if call_id not in self._tools_finished:
                self._tools_finished.add(call_id)
                self._emit(ToolFinished(call_id, tool_output(self._tools[call_id]), is_error=cancelled))

    # Plumbing.

    def _emit(self, delta: NativeDelta) -> None:
        self._events.put_nowait(delta)

    def _fail(self, message: str, login_hint: str | None = None) -> None:
        if self._dead:
            return
        self._dead = True
        self._failure = Failed(message, login_hint)
        self._emit(self._failure)

    def _refuse_when_dead(self) -> bool:
        """A prompt to an adapter whose `agy` is gone gets the reason again rather than a silence."""
        if self._dead and self._failure is not None:
            self._emit(self._failure)
            return True
        return False

    def _fail_from(self, exc: AcpError, context: str) -> None:
        text = str(exc)
        if signed_out(text, exc.code):
            self._fail(f"Antigravity is not signed in: {text}", LOGIN_HINT)
            return
        if self._busy() or self._compacting:
            # One refused prompt does not end the session; the next prompt may well work.
            self._emit(Failed(f"{context}: {text}"))
            return
        self._fail(f"{context}: {text}")

    def _require_connection(self) -> _Connection:
        if self._connection is None:
            raise ConnectionError("agy is not running")
        return self._connection


def describe_tool(update: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    """A tool call's name, arguments and origin as the transcript shows them.

    Daedalus's own tools show under their own names; `ToolCall`, the deferred way in, shows as the
    tool it runs, since that is the call the operator cares about."""
    raw = update.get("rawInput")
    arguments: dict[str, Any] = raw if isinstance(raw, dict) else ({"input": raw} if raw is not None else {})
    own = own_tool(update)
    if own is not None:
        inner_name, inner_arguments = arguments.get("name"), arguments.get("arguments")
        if own == "ToolCall" and isinstance(inner_name, str) and isinstance(inner_arguments, dict):
            return inner_name, inner_arguments, "daedalus"
        return own, arguments, "daedalus"
    label = str(update.get("title") or update.get("name") or update.get("kind") or "tool")
    return label[:200], arguments, "cli"
