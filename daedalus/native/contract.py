"""The seam between a chat run and a subscription model's own command-line client.

A native run hands the agent loop to the vendor's official client (the Claude Agent SDK driving the
operator's `claude`, `codex app-server`, `agy acp`) instead of the core. The client keeps its own
login and its own loop; Daedalus never reads its tokens. The vendors allow exactly that, and the
direct route through the key proxy, which reused those tokens, is what got an account suspended.

Three parties meet here. An adapter speaks one vendor's protocol and turns it into `NativeDelta`
values. The run (the host side) turns those into the session's ordinary events, so the app shows a
native chat the way it shows any other. The `ToolHost` gives the adapter Daedalus's own tools and the
operator's answers to approval requests: the adapter exposes the tools in its vendor's way (an
in-process MCP server, dynamic tools, a stdio MCP shim) and asks the host to run each call.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

Vendor = Literal["claude", "codex", "agy"]
VENDORS: tuple[Vendor, ...] = ("claude", "codex", "agy")


@dataclass(frozen=True)
class NativeToolSpec:
    """One Daedalus tool as a native client sees it. `input_schema` is JSON Schema."""

    name: str
    description: str
    input_schema: dict[str, Any]
    read_only: bool = False


@dataclass(frozen=True)
class NativeStart:
    """Everything an adapter needs to open (or reopen) its client's session.

    `system_append` is added to the client's own system prompt and never replaces it: replacing
    Claude Code's prompt is what the vendor's billing treats as a third-party product.
    `resume_id` is the client's own session or thread id from an earlier start, when there is one.
    `env` carries what the client needs to find the operator's login (its config directory), never a
    token.
    """

    session_id: str
    vendor: Vendor
    model: str
    effort: str | None
    cwd: Path
    system_append: str
    tools: tuple[NativeToolSpec, ...] = ()
    resume_id: str | None = None
    env: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class PromptBlock:
    """A piece of what the operator sent: words, a picture or a file, by path on this machine."""

    kind: Literal["text", "image", "file"]
    text: str = ""
    path: Path | None = None
    mime: str = ""
    name: str = ""


@dataclass(frozen=True)
class NativeToolCall:
    call_id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class NativeToolResult:
    """MCP-shaped content: `{"type": "text", "text"}` and `{"type": "image", "data", "mimeType"}`."""

    content: tuple[dict[str, Any], ...]
    is_error: bool = False


@dataclass(frozen=True)
class NativeApproval:
    """A question the client asks before it acts, or a question it asks the operator outright.

    `kind` says which card the app shows: `exec` a command, `edit` a file change, `permission` any
    other tool of the client's own, `question` a free question with `options` to pick from.
    """

    request_id: str
    kind: Literal["exec", "edit", "permission", "question"]
    tool_name: str
    title: str
    detail: dict[str, Any] = field(default_factory=dict)
    options: tuple[str, ...] = ()


@dataclass(frozen=True)
class ApprovalAnswer:
    """The operator's answer. `text` is the chosen option or the typed answer to a question."""

    decision: Literal["allow_once", "allow_always", "deny", "cancel"]
    text: str | None = None


# What an adapter reports. Each is small and flat so the run can map it onto session events
# one to one, and a recorded stream of them is the test fixture for both sides.


@dataclass(frozen=True)
class ProviderSession:
    """The client's own id for this conversation, stored so the next start can resume it."""

    resume_id: str


@dataclass(frozen=True)
class TurnStarted:
    turn_id: str


@dataclass(frozen=True)
class TextDelta:
    block_id: str
    text: str


@dataclass(frozen=True)
class ThinkingDelta:
    block_id: str
    text: str


@dataclass(frozen=True)
class BlockStop:
    block_id: str


@dataclass(frozen=True)
class ToolStarted:
    """A tool call began. `origin` says who runs it: the client itself, or Daedalus through the host."""

    call_id: str
    name: str
    arguments: dict[str, Any]
    origin: Literal["cli", "daedalus"]


@dataclass(frozen=True)
class ToolFinished:
    call_id: str
    output: str
    is_error: bool = False


@dataclass(frozen=True)
class Usage:
    """Token counts for a model call or a turn, as the client reported them; `raw` keeps its own shape."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RateLimits:
    raw: dict[str, Any]


@dataclass(frozen=True)
class CompactionStarted:
    pass


@dataclass(frozen=True)
class CompactionCompleted:
    summary: str = ""


@dataclass(frozen=True)
class TurnEnded:
    """`stop_reason` is `end_turn`, `cancelled`, `max_tokens` or `refusal`."""

    stop_reason: str = "end_turn"


@dataclass(frozen=True)
class Failed:
    """The client cannot go on. `login_hint` is the command that signs it in, when that is the cause."""

    message: str
    login_hint: str | None = None


NativeDelta = (
    ProviderSession
    | TurnStarted
    | TextDelta
    | ThinkingDelta
    | BlockStop
    | ToolStarted
    | ToolFinished
    | Usage
    | RateLimits
    | CompactionStarted
    | CompactionCompleted
    | TurnEnded
    | Failed
)


class ToolHost(Protocol):
    """Daedalus's side, handed to an adapter at start.

    `call` runs one of the tools listed in `NativeStart.tools` under the session's policy; it holds
    until the operator answers when the policy asks. `approve` asks the operator about one of the
    client's own actions and holds until the answer. Neither raises for a refusal: a refused call is
    a result with `is_error`, a refused approval is `deny`.
    """

    async def call(self, call: NativeToolCall) -> NativeToolResult: ...

    async def approve(self, approval: NativeApproval) -> ApprovalAnswer: ...


class NativeAdapter(Protocol):
    """One vendor's client, for one chat. Methods return once the client has the request; what it
    does with it arrives through `events()`, which yields until `close()`."""

    vendor: Vendor

    async def start(self, start: NativeStart, host: ToolHost) -> None: ...

    async def prompt(self, blocks: list[PromptBlock]) -> None: ...

    async def steer(self, blocks: list[PromptBlock], *, interrupt: bool) -> None: ...

    async def cancel(self) -> None: ...

    async def compact(self) -> None: ...

    async def set_model(self, model: str, effort: str | None) -> None: ...

    async def close(self) -> None: ...

    def events(self) -> AsyncIterator[NativeDelta]: ...


class FakeAdapter:
    """A scripted adapter for tests on either side of the seam.

    Each `prompt` plays the next script: a list whose items are deltas to yield, or a `NativeToolCall`
    to run through the host (the result comes back as `ToolFinished`), or a `NativeApproval` to ask
    (the answer is recorded in `answers`). It records what it was asked to do in `calls`.
    """

    vendor: Vendor

    def __init__(self, scripts: list[list[Any]], vendor: Vendor = "claude") -> None:
        self.vendor = vendor
        self.scripts = list(scripts)
        self.calls: list[tuple[str, Any]] = []
        self.answers: list[ApprovalAnswer] = []
        self.started: NativeStart | None = None
        self._host: ToolHost | None = None
        self._queue: asyncio.Queue[NativeDelta | None] = asyncio.Queue()
        self._turn: asyncio.Task[None] | None = None

    async def start(self, start: NativeStart, host: ToolHost) -> None:
        self.started = start
        self._host = host
        self.calls.append(("start", start.resume_id))
        await self._queue.put(ProviderSession(start.resume_id or f"fake-{start.session_id}"))

    async def prompt(self, blocks: list[PromptBlock]) -> None:
        self.calls.append(("prompt", blocks))
        script = self.scripts.pop(0) if self.scripts else [TurnEnded()]
        self._turn = asyncio.create_task(self._play(script))

    async def _play(self, script: list[Any]) -> None:
        assert self._host is not None, "prompt before start"
        for item in script:
            if isinstance(item, NativeToolCall):
                await self._queue.put(ToolStarted(item.call_id, item.name, item.arguments, "daedalus"))
                result = await self._host.call(item)
                text = "".join(str(part.get("text", "")) for part in result.content)
                await self._queue.put(ToolFinished(item.call_id, text, result.is_error))
            elif isinstance(item, NativeApproval):
                self.answers.append(await self._host.approve(item))
            else:
                await self._queue.put(item)

    async def steer(self, blocks: list[PromptBlock], *, interrupt: bool) -> None:
        self.calls.append(("steer", (blocks, interrupt)))

    async def cancel(self) -> None:
        self.calls.append(("cancel", None))
        if self._turn is not None and not self._turn.done():
            self._turn.cancel()
        await self._queue.put(TurnEnded("cancelled"))

    async def compact(self) -> None:
        self.calls.append(("compact", None))
        await self._queue.put(CompactionStarted())
        await self._queue.put(CompactionCompleted())

    async def set_model(self, model: str, effort: str | None) -> None:
        self.calls.append(("set_model", (model, effort)))

    async def close(self) -> None:
        self.calls.append(("close", None))
        await self._queue.put(None)

    async def events(self) -> AsyncIterator[NativeDelta]:
        while True:
            item = await self._queue.get()
            if item is None:
                return
            yield item
