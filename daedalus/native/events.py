"""A native client's deltas as the session's ordinary events, and as the transcript's messages.

The app draws a chat from one vocabulary: ``message_start``, content blocks, tool calls and results,
``message_stop``. The core speaks it. A native client speaks its vendor's, which an adapter has already
flattened into :data:`~daedalus.native.contract.NativeDelta`. :class:`EventMapper` is the last step:
it turns the deltas of one run into those events, and into the assistant and tool messages the
transcript keeps, so a native chat is drawn, stored, searched and reverted like any other.

A client reports a whole turn as one stream. The app and the transcript think in steps, an assistant
message and the results of the calls it made. A step ends here when every call it made has its result
and the model starts on something new, which is where the core would have made its next request.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from protocore.contracts.types import (
    Message,
    MessageRole,
    TextBlock,
    ThinkingBlock,
    ToolResult,
    ToolResultBlock,
    ToolUseBlock,
)
from protocore.runtime.events.envelope import TurnEvent
from protocore.runtime.events.types import EventType

from daedalus.native.contract import (
    BlockStop,
    CompactionCompleted,
    CompactionStarted,
    Failed,
    NativeDelta,
    TextDelta,
    ThinkingDelta,
    ToolFinished,
    ToolStarted,
    TurnEnded,
    Usage,
)

TOOL_ORIGINS_METADATA_KEY = "daedalus.tool_origins"
"""On an assistant message: ``{tool call id: "cli"}`` for each call the client ran with a tool of its
own. The live event says so in ``tool_use_start``; this is the same fact for a transcript read later."""

NATIVE_ERROR_KIND = "native_client"
"""The ``kind`` of the error a client that cannot go on ends its run with."""

OUTCOMES: dict[str, tuple[str, str, dict[str, Any] | None]] = {
    "end_turn": ("end_turn", "completed", None),
    "max_tokens": ("max_tokens", "completed", None),
    "refusal": ("refusal", "completed", None),
    "cancelled": ("cancelled", "stopped", {"kind": "cancelled", "detail": "", "failure": None}),
}
"""A client's stop reason as the terminal ``message_stop`` says it: ``(stop_reason, outcome, cause)``."""


@dataclass
class _Block:
    index: int
    kind: str
    parts: list[str] = field(default_factory=list)
    open: bool = True


@dataclass
class _Call:
    index: int
    name: str
    arguments: dict[str, Any]
    origin: str
    done: bool = False


@dataclass
class _Step:
    turn_id: str
    order: list[tuple[str, str]] = field(default_factory=list)
    """What the step's assistant message holds, in the order it arrived: ``("block", id)`` or ``("call", id)``."""
    blocks: dict[str, _Block] = field(default_factory=dict)
    calls: dict[str, _Call] = field(default_factory=dict)
    results: list[Message] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=lambda: {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0})

    def next_index(self) -> int:
        return len(self.order)

    def settled(self) -> bool:
        """Every call the step made has its result: what comes next is a new step."""
        return bool(self.calls) and all(call.done for call in self.calls.values())


class EventMapper:
    """One run's deltas in, its session events and transcript messages out.

    ``stamp`` is what each assistant message says of the model that wrote it. ``rich`` hands over the
    tool host's own record of a result it produced, given the call's id, name and arguments: a Daedalus
    tool's result carries more than the text the client was handed (its pictures, what its panel
    draws), and the app is shown that.
    """

    def __init__(self, run_id: str, model: str, *, stamp: dict[str, Any] | None = None, stamp_key: str = "daedalus.model",
                 rich: Callable[[str, str, dict[str, Any] | None], ToolResult | None] | None = None) -> None:
        self.run_id = run_id
        self.model = model
        self.stamp = dict(stamp or {})
        self.stamp_key = stamp_key
        self.rich = rich
        self.totals = {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0}
        self.status = ""
        """How the run ended, once it has: ``completed``, ``cancelled`` or ``failed``."""
        self.answered = False
        self.spoke = False
        """Whether the client produced anything at all in this run: a word, a thought or a tool call."""
        self.error = ""
        self.login_hint = ""
        self._steps = 0
        self._step: _Step | None = None
        self._early_usage = {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0}
        self._messages: list[Message] = []

    # -- what the run reads back ----------------------------------------------------------------

    def take_messages(self) -> list[Message]:
        """The messages finished since the last call, for the transcript; each is handed over once."""
        finished, self._messages = self._messages, []
        return finished

    # -- deltas -------------------------------------------------------------------------------------

    def feed(self, delta: NativeDelta) -> list[TurnEvent]:
        if isinstance(delta, TextDelta | ThinkingDelta | ToolStarted):
            self.spoke = True
        if isinstance(delta, TextDelta):
            return self._content(delta.block_id, "text", delta.text)
        if isinstance(delta, ThinkingDelta):
            return self._content(delta.block_id, "thinking", delta.text)
        if isinstance(delta, BlockStop):
            return self._stop_block(delta.block_id)
        if isinstance(delta, ToolStarted):
            return self._tool_started(delta)
        if isinstance(delta, ToolFinished):
            return self._tool_finished(delta)
        if isinstance(delta, Usage):
            self._count(delta)
            return []
        if isinstance(delta, CompactionStarted):
            return [self._event(EventType.COMPACTION_STARTED, {"reason": "client"})]
        if isinstance(delta, CompactionCompleted):
            return [self._event(EventType.COMPACTION_COMPLETED, {"reason": "client", "outcome": "completed", **({"summary": delta.summary} if delta.summary else {})})]
        if isinstance(delta, TurnEnded):
            return self._ended(delta.stop_reason)
        if isinstance(delta, Failed):
            return self._failed(delta)
        return []  # the client's session id, its turn id, its rate limits: the run's to keep, nothing to draw

    def interrupted(self) -> list[TurnEvent]:
        """Close what is open because the run is being torn down under it (a stop that the client did
        not confirm, a restart): the words so far are kept and the turn reads as stopped."""
        return self._ended("cancelled") if not self.status else []

    # -- a source that says what it wrote whole, as well as piece by piece ----------------------------

    def written(self, block_id: str) -> int:
        """How many characters of a block this run already has; 0 for a block it has not begun."""
        block = self._step.blocks.get(block_id) if self._step is not None else None
        return sum(len(part) for part in block.parts) if block is not None and block.open else 0

    def settle(self, block_id: str, kind: str, text: str) -> list[TurnEvent]:
        """The whole of a block, after any of its pieces: what they left out is added, and it is closed.
        Pieces that say something else are replaced, so the transcript has the words as they ended up."""
        block = self._step.blocks.get(block_id) if self._step is not None else None
        have = "".join(block.parts) if block is not None and block.open else ""
        events: list[TurnEvent] = []
        if text.startswith(have):
            events = self._content(block_id, kind, text[len(have):])
        elif block is not None:
            block.parts = [text]
        self.spoke = True
        return [*events, *self._stop_block(block_id)]

    def split(self) -> list[TurnEvent]:
        """End the open step here, because something that is not the model's comes next: a message of the
        operator's, read in the middle of the turn, stands between the steps it was read between."""
        return self._close("tool_use")

    def reply(self, block_id: str) -> list[TurnEvent]:
        """Begin the next reply, when this block is none of those being written and the open step has finished
        its words: two answers in a row are two messages, where one step would run them together."""
        step = self._step
        if step is None or (block_id in step.blocks and step.blocks[block_id].open):
            return []
        finished = any(block.kind == "text" and not block.open and any(block.parts) for block in step.blocks.values())
        return self.split() if finished else []

    # -- steps ------------------------------------------------------------------------------------

    def _event(self, kind: EventType, payload: dict[str, Any]) -> TurnEvent:
        return TurnEvent(type=kind, run_id=self.run_id, payload=payload)

    def _begin(self, events: list[TurnEvent]) -> _Step:
        """The step new content belongs to: the open one, or a new one once the open one's calls are answered."""
        if self._step is not None and self._step.settled():
            events.extend(self._close("tool_use"))
        if self._step is None:
            self._steps += 1
            self._step = _Step(turn_id=f"turn-{self.run_id}-1-{self._steps}")
            for name, count in self._early_usage.items():
                self._step.usage[name] += count
                self._early_usage[name] = 0
            events.append(self._event(EventType.MESSAGE_START, {"turn_id": self._step.turn_id, "model": self.model, "role": "assistant"}))
        return self._step

    def _content(self, block_id: str, kind: str, text: str) -> list[TurnEvent]:
        events: list[TurnEvent] = []
        step = self._begin(events)
        block = step.blocks.get(block_id)
        if block is None or not block.open:
            # A block the client reopened under the same id is a new block here: its first part was
            # already closed on the wire, and an index cannot be opened twice.
            key = block_id if block is None else f"{block_id}#{step.next_index()}"
            block = step.blocks[key] = _Block(index=step.next_index(), kind=kind)
            if key != block_id:
                step.blocks[block_id] = block
            step.order.append(("block", key))
            events.append(self._event(EventType.CONTENT_BLOCK_START, {"turn_id": step.turn_id, "block_idx": block.index, "kind": kind, "visibility": _visibility(kind)}))
        if text:
            block.parts.append(text)
            events.append(self._event(
                EventType.CONTENT_BLOCK_DELTA,
                {"turn_id": step.turn_id, "block_idx": block.index, "delta": {"type": "thinking_delta" if kind == "thinking" else "text_delta", "text": text}},
            ))
        return events

    def _stop_block(self, block_id: str) -> list[TurnEvent]:
        step = self._step
        block = step.blocks.get(block_id) if step is not None else None
        if step is None or block is None or not block.open:
            return []
        block.open = False
        return [self._event(EventType.CONTENT_BLOCK_STOP, {"turn_id": step.turn_id, "block_idx": block.index, "visibility": _visibility(block.kind)})]

    def _close_blocks(self, step: _Step) -> list[TurnEvent]:
        events: list[TurnEvent] = []
        for kind, key in step.order:
            if kind == "block" and step.blocks[key].open:
                block = step.blocks[key]
                block.open = False
                events.append(self._event(EventType.CONTENT_BLOCK_STOP, {"turn_id": step.turn_id, "block_idx": block.index, "visibility": _visibility(block.kind)}))
        return events

    def _tool_started(self, delta: ToolStarted) -> list[TurnEvent]:
        events: list[TurnEvent] = []
        if self._step is not None and delta.call_id in self._step.calls:
            # Said twice (a client that announces a call and then its full arguments): the later
            # arguments are the ones it ran with.
            self._step.calls[delta.call_id].arguments = dict(delta.arguments or {})
            return events
        step = self._begin(events)
        events.extend(self._close_blocks(step))
        call = step.calls[delta.call_id] = _Call(index=step.next_index(), name=delta.name, arguments=dict(delta.arguments or {}), origin=delta.origin)
        step.order.append(("call", delta.call_id))
        started: dict[str, Any] = {"turn_id": step.turn_id, "block_idx": call.index, "tool_call_id": delta.call_id, "tool_name": delta.name}
        if delta.origin == "cli":
            started["origin"] = "cli"
        events.append(self._event(EventType.TOOL_USE_START, started))
        events.append(self._event(EventType.TOOL_USE_STOP, {"turn_id": step.turn_id, "block_idx": call.index, "tool_call_id": delta.call_id, "final_input": call.arguments}))
        return events

    def _tool_finished(self, delta: ToolFinished) -> list[TurnEvent]:
        events: list[TurnEvent] = []
        step = self._step
        if step is None or delta.call_id not in step.calls:
            # A result with no call before it: drawn under a call of its own rather than dropped.
            events.extend(self._tool_started(ToolStarted(delta.call_id, "tool", {}, "cli")))
            step = self._step
        assert step is not None
        call = step.calls[delta.call_id]
        if call.done:
            return events
        call.done = True
        rich = self.rich(delta.call_id, call.name, call.arguments) if self.rich is not None and call.origin == "daedalus" else None
        text = rich.content if rich is not None and isinstance(rich.content, str) else delta.output
        is_error = bool(rich.is_error) if rich is not None else delta.is_error
        payload: dict[str, Any] = {
            "tool_call_id": delta.call_id, "success": not is_error, "is_error": is_error,
            "content_blocks": [{"type": "text", "text": text}],
        }
        block = ToolResultBlock(tool_call_id=delta.call_id, content=text, is_error=is_error)
        if rich is not None:
            if rich.metadata:
                payload["metadata"] = dict(rich.metadata)
            if rich.ui_payload:
                payload["ui_payload"] = rich.ui_payload
            if rich.images:
                payload["images"] = [image.model_dump(mode="json") if hasattr(image, "model_dump") else dict(image) for image in rich.images]
            block = ToolResultBlock(
                tool_call_id=delta.call_id, content=text, is_error=is_error, metadata=dict(rich.metadata or {}),
                images=tuple(rich.images or ()), path=rich.path,
            )
        events.append(self._event(EventType.TOOL_RESULT, payload))
        step.results.append(Message(role=MessageRole.tool, content_blocks=[block], metadata={"daedalus.run_id": self.run_id}))
        return events

    def _count(self, usage: Usage) -> None:
        counted = {"input": usage.input_tokens, "output": usage.output_tokens, "cache_read": usage.cache_read_tokens, "cache_creation": usage.cache_write_tokens}
        target = self._step.usage if self._step is not None else self._early_usage
        for name, count in counted.items():
            target[name] += int(count or 0)
            self.totals[name] += int(count or 0)

    def _close(self, stop_reason: str, terminal: dict[str, Any] | None = None) -> list[TurnEvent]:
        """End the open step: its blocks, its ``message_stop``, and its messages for the transcript."""
        step = self._step
        if step is None:
            return []
        self._step = None
        events = self._close_blocks(step)
        blocks: list[Any] = []
        origins: dict[str, str] = {}
        for kind, key in step.order:
            if kind == "block":
                text = "".join(step.blocks[key].parts)
                if not text.strip():
                    continue
                blocks.append(ThinkingBlock(text=text) if step.blocks[key].kind == "thinking" else TextBlock(text=text))
            else:
                call = step.calls[key]
                blocks.append(ToolUseBlock(tool_call_id=key, name=call.name, arguments_json=json.dumps(call.arguments, ensure_ascii=False, default=str)))
                if call.origin == "cli":
                    origins[key] = "cli"
        said = any(isinstance(block, TextBlock) for block in blocks)
        if terminal is not None:
            self.answered = said
        if blocks:
            metadata: dict[str, Any] = {"daedalus.run_id": self.run_id}
            if self.stamp:
                metadata[self.stamp_key] = dict(self.stamp)
            if origins:
                metadata[TOOL_ORIGINS_METADATA_KEY] = origins
            self._messages.append(Message(role=MessageRole.assistant, content_blocks=blocks, metadata=metadata))
        self._messages.extend(step.results)
        usage = step.usage
        read = usage["input"] + usage["cache_read"] + usage["cache_creation"]
        payload: dict[str, Any] = {
            "turn_id": step.turn_id, "stop_reason": stop_reason,
            "tokens_used": {**usage, "total": usage["input"] + usage["output"]},
            "cache_hit_rate": round(usage["cache_read"] / read, 4) if read else 0.0,
        }
        if terminal is not None:
            payload.update({"has_final_answer": said, **terminal, "leftover_queued": [], "recoverable_after": None})
        events.append(self._event(EventType.MESSAGE_STOP, payload))
        return events

    def _ended(self, reason: str) -> list[TurnEvent]:
        stop_reason, outcome, cause = OUTCOMES.get(reason, OUTCOMES["end_turn"])
        events: list[TurnEvent] = []
        if self._step is None:
            # A turn that ended with nothing said still ends on a ``message_stop``: it is the one event
            # the app closes its streaming turn on.
            self._begin(events)
        events.extend(self._close(stop_reason, {"outcome": outcome, "cause": cause}))
        self.status = "cancelled" if outcome == "stopped" else "completed"
        return events

    def _failed(self, delta: Failed) -> list[TurnEvent]:
        self.error = delta.message
        self.login_hint = delta.login_hint or ""
        error: dict[str, Any] = {"kind": NATIVE_ERROR_KIND, "message": delta.message}
        if delta.login_hint:
            error["login_hint"] = delta.login_hint
        events = [self._event(EventType.ERROR, error)]
        if self._step is None:
            self._begin(events)
        cause = {"kind": NATIVE_ERROR_KIND, "detail": delta.message, "failure": None}
        events.extend(self._close("error", {"outcome": "failed", "cause": cause}))
        self.status = "failed"
        return events


def _visibility(kind: str) -> str:
    return "collapsed" if kind == "thinking" else "public"


__all__ = ["NATIVE_ERROR_KIND", "OUTCOMES", "TOOL_ORIGINS_METADATA_KEY", "EventMapper"]
