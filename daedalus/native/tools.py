"""Daedalus's own tools for a native client: which ones it is given, and how one of its calls is run.

A native client brings its own files, shell and web tools. What it lacks is everything that makes a
chat a Daedalus chat: the board, notes, artifacts, pages, the calendar, the browser, memory, helpers,
skills, schedules, questions to the operator. :func:`catalogue` names those for a client, and
:class:`NativeToolHost` runs a call to one of them the way the core would: the same registry, the
session's own policy and action rules, the operator's hooks, secret redaction and a bound on the
result. The one difference is what "ask" means. The core refuses and lets the turn end; here the call
waits for the card to be answered (:mod:`daedalus.native.approvals`).

The tools were written against the core's ``ToolContext``. They read two things from it: the session
id, through which every tool finds its session's services, and the call id in its metadata. Both are
the host's to give, so a context built here, with no core loop running, is a context they work in.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from collections.abc import Iterable, Sequence
from typing import Any

from protocore.contracts.hooks import HookActionKind, HookEvent
from protocore.contracts.run_state import RunScopedState
from protocore.contracts.tool_registry import policy_admits
from protocore.contracts.tools import ToolContext
from protocore.contracts.types import OPERATOR_WORDS_METADATA_KEY, ToolResult
from protocore.runtime.events.envelope import TurnEvent
from protocore.runtime.events.types import EventType
from protocore.tools.ask_user import AskUserPauseRequested

from daedalus.host.engine_factory import TENANT, refusal_text
from daedalus.host.policy import approval_key
from daedalus.memory import scope as memory_scope
from daedalus.native.approvals import HeldCalls, answer_text, policy_call, question_payload
from daedalus.native.contract import (
    ApprovalAnswer,
    NativeApproval,
    NativeToolCall,
    NativeToolResult,
    NativeToolSpec,
    Vendor,
)

logger = logging.getLogger(__name__)

CLIENT_OWN_TOOLS = frozenset({
    "Read", "Write", "Edit", "AppendFile", "FinalizeFile", "Find", "Search", "Explore", "Exec", "Verify",
    "WebFetch", "WebSearch", "ImageView", "ToolSearch",
})
"""Daedalus tools every native client has its own of: files, search, the shell, the web, looking at a
picture. Offering both would give the model two ways to edit a file, one of which the client cannot
show in its own diff or undo. ``ToolSearch`` is the core's, which ranks what the core holds back; a
client that needs one gets :data:`SEARCH_TOOL` here instead."""

SEARCH_TOOL = "ToolSearch"
CALL_TOOL = "ToolCall"

DEFER_ABOVE: dict[str, int] = {"claude": 0, "codex": 0, "agy": 48}
"""How many tools a vendor's client is given outright before the rest go behind :data:`SEARCH_TOOL`
and :data:`CALL_TOOL`; 0 never holds any back. Claude Code and Codex defer large tool lists
themselves. Antigravity's models refuse a request above a number of tools, and its client sends them all."""

PINNED_WHEN_DEFERRED = (
    "AskUser", "Notify", "Skill", "Recall", "Remember", "BoardAdd", "BoardList", "BoardUpdate", "NotesList", "NoteRead",
    "NoteWrite", "SendFile", "Tasks",
)
"""What stays on the surface when the rest is held back: what a turn reaches for without being asked to."""

RESULT_MAX_CHARS = 100_000
"""The most one result hands a client. The core cuts a result to a share of the model's window where it
enters the history; here the window is the client's and unknown, and a client that is handed a result
larger than it will take answers with an error in place of the result."""

READ_ONLY_ENDINGS = ("List", "Get", "Read", "Search", "Status", "Logs", "Events", "History", "Look", "Text", "Snapshot", "Output", "Comments")
"""Tool names that only read, as far as a name can say. A hint for the client and nothing the policy
reads, so the list is short: a tool wrongly called read-only may be run without the client's own care."""

MAX_ROUNDS = 4
"""How many times one call may go round "asked, allowed, judged again" before it is refused. A grant is
for one call and the next judgement spends it; a rule that asks again each time would otherwise hold
the call for ever."""


def spec_of(tool: Any) -> NativeToolSpec:
    """One registered tool as a native client is told of it."""
    definition = tool.definition() if callable(tool.definition) else tool.definition
    parameters = definition.parameters
    schema: dict[str, Any] = {"type": "object", "properties": dict(parameters.properties or {}), "required": list(parameters.required or [])}
    return NativeToolSpec(name=definition.name, description=definition.description, input_schema=schema, read_only=definition.name.endswith(READ_ONLY_ENDINGS))


def offered(tools: Iterable[Any]) -> list[Any]:
    """The registered tools a native client is given at all: everything it has none of its own for."""
    return [tool for tool in tools if tool.name not in CLIENT_OWN_TOOLS]


def catalogue(tools: Sequence[Any], vendor: Vendor, *, defer_above: int | None = None) -> tuple[NativeToolSpec, ...]:
    """What ``vendor``'s client is told it can call, out of the session's admitted ``tools``.

    Every tool the client lacks, whole; or, past the vendor's limit, the pinned few with a search over
    the rest and a tool that calls what the search found.
    """
    specs = [spec_of(tool) for tool in offered(tools)]
    limit = DEFER_ABOVE.get(vendor, 0) if defer_above is None else defer_above
    if not limit or len(specs) <= limit:
        return tuple(specs)
    pinned = [spec for spec in specs if spec.name in PINNED_WHEN_DEFERRED]
    held_back = len(specs) - len(pinned)
    return (*pinned, _search_spec(held_back), _call_spec())


def _search_spec(count: int) -> NativeToolSpec:
    return NativeToolSpec(
        name=SEARCH_TOOL,
        description=(
            f"Find Daedalus tools that are not listed here ({count} more: board, notes, artifacts, pages, calendar, browser, "
            "helpers, schedules, services, settings). Describe what you need; the answer names matching tools with their "
            f"arguments. Call one with {CALL_TOOL}."
        ),
        input_schema={"type": "object", "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["query"]},
        read_only=True,
    )


def _call_spec() -> NativeToolSpec:
    return NativeToolSpec(
        name=CALL_TOOL,
        description=f"Call a Daedalus tool found with {SEARCH_TOOL}, by its exact name, with the arguments its schema asks for.",
        input_schema={"type": "object", "properties": {"name": {"type": "string"}, "arguments": {"type": "object"}}, "required": ["name"]},
    )


def _words(text: str) -> set[str]:
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
    return {word for word in re.findall(r"[^\W_]+", spaced.lower()) if len(word) > 1}


def search(tools: Sequence[Any], query: str, *, limit: int = 8) -> list[NativeToolSpec]:
    """The offered tools that best match ``query``: by name first, then description and search hint."""
    wanted = _words(query)
    ranked: list[tuple[int, int, NativeToolSpec]] = []
    for index, tool in enumerate(offered(tools)):
        spec = spec_of(tool)
        score = 4 * len(wanted & _words(spec.name)) + len(wanted & _words(spec.description)) + len(wanted & _words(str(getattr(tool, "search_hint", "") or "")))
        if query.strip().lower() == spec.name.lower():
            score += 100
        if score:
            ranked.append((-score, index, spec))
    return [spec for _, _, spec in sorted(ranked)[: max(1, limit)]]


def trimmed(text: str, limit: int = RESULT_MAX_CHARS) -> str:
    """``text`` within ``limit``: its head and its end, with a line that says how much the middle held."""
    if len(text) <= limit:
        return text
    head, tail = limit * 3 // 4, limit // 4
    # The end is kept because that is where a build or a test run says why it failed.
    return f"{text[:head]}\n\n[… {len(text) - head - tail:,} characters left out of this result …]\n\n{text[-tail:]}"


def _arguments_key(arguments: dict[str, Any] | None) -> str:
    return json.dumps(arguments or {}, sort_keys=True, ensure_ascii=False, default=str)


def _text_result(text: str, *, is_error: bool = False) -> NativeToolResult:
    return NativeToolResult(content=({"type": "text", "text": text},), is_error=is_error)


class NativeToolHost:
    """The host's side of one chat's native client: its tools, run under the chat's rules, and its cards."""

    def __init__(self, manager: Any, state: Any, vendor: Vendor, held: HeldCalls) -> None:
        self.manager = manager
        self.state = state
        self.vendor = vendor
        self.held = held
        self.run_state = RunScopedState()
        self.results: list[tuple[str, str, str, ToolResult]] = []
        """Each finished call's own result, for the run to draw, with the id, the name and the arguments
        the client called it by: the client is handed text and pictures, and the app is shown what the
        tool said of itself as well (its panel, its picture references). See :meth:`claim`."""

    # -- what the client is offered -------------------------------------------------------------

    def begin_run(self) -> None:
        """A new run of the session: a fresh run state, placed where this run's memory lives."""
        self.run_state = RunScopedState()
        memory_scope.stamp(self.run_state.run_metadata, self.manager.memory_placement(self.state))
        self.results.clear()

    def admitted(self) -> list[Any]:
        """The session's tools as its own policy admits them now: its registry, less what is switched off."""
        registry = self.manager.registry_for(self.state)
        policy = self.manager.tool_policy_for(self.state)
        return [tool for tool in registry.list_all() if policy_admits(policy, tool.name)]

    def specs(self) -> tuple[NativeToolSpec, ...]:
        return catalogue(self.admitted(), self.vendor)

    def _deferred(self) -> bool:
        return any(spec.name == CALL_TOOL for spec in self.specs())

    # -- ToolHost: a call to a Daedalus tool ---------------------------------------------------------

    async def call(self, call: NativeToolCall) -> NativeToolResult:
        name, arguments = call.name, dict(call.arguments or {})
        if name in (SEARCH_TOOL, CALL_TOOL) and self._deferred():
            if name == SEARCH_TOOL:
                return self._searched(arguments)
            name, arguments = str(arguments.get("name") or ""), dict(arguments.get("arguments") or {})
        tool = next((candidate for candidate in offered(self.admitted()) if candidate.name == name), None)
        if tool is None:
            return _text_result(f"{name or 'that'} is not a tool of this chat", is_error=True)
        result = await self._run(tool, call.call_id, arguments)
        self.results.append((call.call_id, call.name, _arguments_key(call.arguments), result))
        return await self._handed_over(result)

    def claim(self, call_id: str, name: str, arguments: dict[str, Any] | None) -> ToolResult | None:
        """The result this host produced for the call a client reports finished, taken once.

        By id when the client called with the id it reports. A client that takes the tools through its
        relay calls with an id of the relay's own, which the id in its report has nothing to do with;
        that call is found by its tool and its arguments, oldest first, and one that matches neither
        is drawn from the client's own report alone."""
        wanted = _arguments_key(arguments)
        by_id = next((index for index, kept in enumerate(self.results) if kept[0] == call_id), None)
        by_call = next((index for index, kept in enumerate(self.results) if kept[1] == name and kept[2] == wanted), None)
        index = by_id if by_id is not None else by_call
        return self.results.pop(index)[3] if index is not None else None

    def _searched(self, arguments: dict[str, Any]) -> NativeToolResult:
        found = search(self.admitted(), str(arguments.get("query") or ""), limit=int(arguments.get("limit") or 8))
        if not found:
            return _text_result("no Daedalus tool matches that; describe the task in other words")
        lines = [f"{spec.name}: {spec.description}\narguments: {json.dumps(spec.input_schema, ensure_ascii=False)}" for spec in found]
        return _text_result(f"Call one of these with {CALL_TOOL}:\n\n" + "\n\n".join(lines))

    async def _run(self, tool: Any, call_id: str, arguments: dict[str, Any]) -> ToolResult:
        state = self.state
        run_id = str(state.run_id or "")
        cleared = await self._cleared(tool.name, arguments, run_id, call_id)
        if isinstance(cleared, str):
            return ToolResult(tool_call_id=call_id, content=cleared, is_error=True)
        arguments = cleared
        context = ToolContext(
            tenant_id=TENANT, run_id=run_id, session_id=state.session.id, run_state=self.run_state,
            metadata={**self.run_state.run_metadata, "tool_call_id": call_id},
        )
        timeout = float(self.manager.config.limits.tool_timeout_seconds or 0) or None
        try:
            result = await asyncio.wait_for(tool.invoke(context, arguments), timeout)
        except AskUserPauseRequested as pause:
            return await self._asked(call_id, tool.name, arguments, pause.payload.model_dump())
        except TimeoutError:
            return ToolResult(tool_call_id=call_id, content=f"{tool.name} did not finish within {int(timeout or 0)} s (limits.tool_timeout_seconds) and was stopped", is_error=True)
        except Exception as exc:  # noqa: BLE001 — a tool's failure is a result the model reads, as it is under the core
            logger.warning("native call %s of %s failed in session %s", call_id, tool.name, state.session.id, exc_info=True)
            return ToolResult(tool_call_id=call_id, content=f"{tool.name} failed: {type(exc).__name__}: {exc}", is_error=True)
        return await self._finished(tool.name, arguments, call_id, run_id, result)

    async def _cleared(self, name: str, arguments: dict[str, Any], run_id: str, call_id: str) -> dict[str, Any] | str:
        """The arguments the call may run with, or the words of its refusal.

        The policy first, then the operator's rules and pre-tool hook, in the core's order. A question
        from either holds the call until its card is answered; an Allow sends it round again, where the
        grant it left is found and spent.
        """
        manager, state = self.manager, self.state
        session_id = state.session.id
        refusal = "refused: the call was allowed and asked about again too many times"
        for _ in range(MAX_ROUNDS):
            gate = manager.policy_gate(session_id, run_id)
            decision = gate.decide(name, dict(arguments))
            if decision.action == "deny":
                return refusal_text(decision)
            if decision.action == "ask":
                verdict = await self._held(decision.key)
                refusal = self._refusal(verdict, refusal_text(decision, gate.ask_hint() if gate.ask_hint is not None else None))
                if verdict == "allow":
                    continue
                return refusal
            if decision.review is not None and gate.review_due is not None:
                gate.review_due(run_id, name, dict(arguments), decision.review)
            answer = await manager.hooks.invoke(
                HookEvent.pre_tool_use,
                {"tool_name": name, "tool_input": dict(arguments), "run_id": run_id, "session_id": session_id, "tool_call_id": call_id},
                TENANT,
            )
            if answer.action is HookActionKind.DENY:
                key = approval_key(name, arguments)
                said = str(answer.reason or "refused by the operator's rules")
                if key not in (state.metadata.get("policy_pending") or {}):
                    return said  # a plain refusal: no card was raised for it
                verdict = await self._held(key)
                refusal = self._refusal(verdict, said)
                if verdict == "allow":
                    continue
                return refusal
            rewritten = (answer.modifications or {}).get("tool_input") if answer.action is HookActionKind.MODIFY else None
            return dict(rewritten) if isinstance(rewritten, dict) else arguments
        return refusal

    async def _held(self, key: str) -> str | None:
        """Wait on the card with ``key``; ``None`` when the hold ran out with the card still open."""
        hold = int(self.manager.config.harness.permission_hold_s)
        if hold <= 0:
            return None
        session_id = self.state.session.id
        future = self.held.permission(session_id, key)
        try:
            return await asyncio.wait_for(asyncio.shield(future), hold)
        except TimeoutError:
            self.held.forget(session_id, key, future)
            return None

    @staticmethod
    def _refusal(verdict: str | None, asked: str) -> str:
        if verdict == "deny":
            return "refused by the operator. Do not repeat this call; do the task another way, or ask what they want instead."
        if verdict == "expired":
            return "the request for approval was closed without an answer; do not repeat the call unless the operator asks for it again"
        if verdict == "stopped":
            return "the run was stopped while this call waited for approval"
        # Nobody answered within the hold: the card stays open, and these are the words the app finds its key in.
        return asked

    async def _finished(self, name: str, arguments: dict[str, Any], call_id: str, run_id: str, result: ToolResult) -> ToolResult:
        """The result as the model may read it: secrets masked, the operator's post-tool hook applied, bounded."""
        content = result.content if isinstance(result.content, str) else str(result.content)
        try:
            answer = await self.manager.hooks.invoke(
                HookEvent.post_tool_use,
                {"tool_name": name, "tool_input": arguments, "tool_output": content, "run_id": run_id, "session_id": self.state.session.id, "tool_call_id": call_id},
                TENANT,
            )
            rewritten = (answer.modifications or {}).get("tool_output") if answer.action is HookActionKind.MODIFY else None
            if isinstance(rewritten, str):
                content = rewritten
        except Exception:  # noqa: BLE001 — never the raw text instead: a result nothing masked is not handed on
            logger.exception("the post-tool hook failed for %s in session %s", name, self.state.session.id)
            content = self.manager.redactor.redact(content)
        return result.model_copy(update={"tool_call_id": call_id, "content": trimmed(content)})

    async def _handed_over(self, result: ToolResult) -> NativeToolResult:
        """A result in the shape a client takes: its text, then each picture as MCP image content."""
        content: list[dict[str, Any]] = [{"type": "text", "text": result.content}]
        for image in result.images or ():
            held = image if isinstance(image, dict) else image.model_dump()
            mime = str(held.get("mime_type") or "image/png")
            inline, ref = held.get("data"), held.get("blob_ref")
            try:
                if isinstance(inline, bytes):
                    encoded = base64.b64encode(inline).decode("ascii")
                elif isinstance(inline, str) and inline:
                    encoded = inline
                elif ref:
                    encoded = base64.b64encode(await self.manager.blobs.get(TENANT, str(ref))).decode("ascii")
                else:
                    continue
            except Exception:  # noqa: BLE001 — the text still says what the picture was of
                logger.warning("a picture of a native tool result could not be read (%s)", ref, exc_info=True)
                continue
            content.append({"type": "image", "data": encoded, "mimeType": mime})
        return NativeToolResult(content=tuple(content), is_error=bool(result.is_error))

    # -- questions --------------------------------------------------------------------------------

    async def _asked(self, call_id: str, name: str, arguments: dict[str, Any], payload: dict[str, Any]) -> ToolResult:
        """Raise the question card the core's pause would have, and wait for the operator's answer."""
        answer = await self._question(call_id, name, arguments, payload)
        if answer is None:
            return ToolResult(tool_call_id=call_id, content="the run was stopped before the operator answered", is_error=True)
        return ToolResult(tool_call_id=call_id, content=answer, metadata={OPERATOR_WORDS_METADATA_KEY: True})

    async def _question(self, call_id: str, name: str, arguments: dict[str, Any], payload: dict[str, Any]) -> str | None:
        manager, state = self.manager, self.state
        future = self.held.question(state.session.id, call_id)
        await manager._dispatch_event(  # noqa: SLF001 — the run's own events go out the way the core's do
            state,
            TurnEvent(
                type=EventType.TOOL_CALL_PENDING, run_id=str(state.run_id or ""),
                payload={"tool_call_id": call_id, "tool_name": name, "tool_input": arguments, "kind": "ask_user", "ask_user_payload": payload},
            ),
        )
        answer = await future
        if answer is None:
            # Stopped with the card still up: nothing will read an answer now, so the card goes.
            await manager.retire_native_question(state, call_id)
        return answer

    # -- ToolHost: the client's own actions ---------------------------------------------------------

    async def approve(self, approval: NativeApproval) -> ApprovalAnswer:
        if approval.kind == "question":
            answer = await self._question(approval.request_id, approval.tool_name or "AskUser", dict(approval.detail), question_payload(approval))
            return ApprovalAnswer("cancel") if answer is None else ApprovalAnswer("allow_once", text=answer_text(answer))
        manager, state = self.manager, self.state
        tool, arguments = policy_call(approval)
        refusal = "asked about too many times"
        for _ in range(MAX_ROUNDS):
            gate = manager.policy_gate(state.session.id, str(state.run_id or ""))
            decision = gate.decide(tool, dict(arguments))
            if decision.action == "allow":
                return ApprovalAnswer("allow_once")
            if decision.action == "deny":
                return ApprovalAnswer("deny", text=refusal_text(decision))
            verdict = await self._held(decision.key)
            if verdict == "allow":
                continue
            refusal = self._refusal(verdict, refusal_text(decision))
            return ApprovalAnswer("cancel" if verdict == "stopped" else "deny", text=refusal)
        return ApprovalAnswer("deny", text=refusal)


__all__ = [
    "CALL_TOOL",
    "CLIENT_OWN_TOOLS",
    "DEFER_ABOVE",
    "PINNED_WHEN_DEFERRED",
    "RESULT_MAX_CHARS",
    "SEARCH_TOOL",
    "NativeToolHost",
    "catalogue",
    "offered",
    "search",
    "spec_of",
    "trimmed",
]
