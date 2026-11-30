"""Leave out of the request the bodies of files the agent wrote long ago; the files are on disk.

A ``Write`` carries the whole file in its arguments, and the request carries those arguments again on every
later call of the run. A long writing session (a coursework of five scripts and a document) kept some 50,000
tokens of file bodies in every one of its last seventy requests, read from the cache each time and counted
against the window. The core already cuts old tool *results* this way (``stale_result_trim``) and old tool
pictures (``tool_image_retention``); a call's *input* is the assistant's own message, which the core leaves
to the adapter, so this is done here, on the copy sent, and the stored history keeps every byte.

What is replaced: the long string arguments (``content``, ``old_string``, ``new_string``, those inside
``edits``) of ``Write``, ``AppendFile`` and ``Edit`` calls whose result came back without an error, so the
file holds what they said. Each becomes one line with the bytes, a hash and "read it with Read". The call's
id, name and path stay, so every result still answers its call.

When, so the prompt cache is rewritten rarely: the decision is made from the history alone, round by round
in order, and a round's decision depends only on what came up to it, so the same history always gives the
same cut and a later request never takes one back. At each round the calls older than the newest
:data:`FRESH_ROUNDS` rounds that are not yet cut are counted; once their bodies reach :data:`BATCH_CHARS`
and :data:`MIN_SHARE` of what the agent and the operator wrote up to that round, all of them are cut at once. One cut moves the
cached prefix from the first call it touches, so a cut of a small share of a long view is not worth the
cache it costs (the same reasoning, and the same numbers, as ``[tools.results]``). The newest rounds are
never touched: the run in flight is still working from what it just wrote, and an ``Edit``'s
``old_string`` is written from it.

Where: only where nothing after the cut carries signed reasoning. Claude (login and key), Codex and
Antigravity replay the model's thinking as ``reasoning_details`` signed over the conversation before it;
a change ahead of such a block is refused as "bound to a different conversation", and the key proxy then
drops that thinking and every later block and asks again. So on those routes, with thinking replayed,
nothing is cut; on every other route (DeepSeek, OpenRouter, OpenCode, local servers) and on those routes
past the last signed turn (thinking off, or a model switched to one that replays none), it is.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from typing import Any

from protocore.contracts.types import Message, MessageRole, ToolResultBlock

WRITERS = frozenset({"Write", "AppendFile", "Edit"})
"""The tools whose arguments carry a file's text that is on disk once the call succeeded."""

BODY_FIELDS = ("content", "old_string", "new_string")

FRESH_ROUNDS = 6
"""The newest rounds of tool calls never cut, as ``[tools.results] fresh_count`` keeps the newest results whole."""

MIN_BODY_CHARS = 2_000
"""A body shorter than this stays: the line replacing it would save little and cost a cache move."""

BATCH_CHARS = 40_000
"""How much cuttable body must pile up before a cut is made (``[tools.results] trim_batch_chars``)."""

MIN_SHARE = 0.25
"""The smallest share a cut must save of what the agent and the operator wrote up to that round
(``[tools.results] trim_min_share`` is the same number for results)."""

PLACEHOLDER = "[{bytes} bytes written earlier in this conversation, sha256 {digest}; the file is on disk: read it with Read if you need it]"


def _placeholder(text: str) -> str:
    data = text.encode("utf-8")
    return PLACEHOLDER.format(bytes=len(data), digest=hashlib.sha256(data).hexdigest()[:16])


def _collapsed(arguments: str) -> tuple[str, int] | None:
    """The arguments with their long bodies replaced, and the characters saved; None when nothing is long."""
    try:
        parsed = json.loads(arguments)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    changed = False

    def cut(holder: dict[str, Any]) -> None:
        nonlocal changed
        for field in BODY_FIELDS:
            value = holder.get(field)
            if isinstance(value, str) and len(value) >= MIN_BODY_CHARS:
                holder[field] = _placeholder(value)
                changed = True

    cut(parsed)
    if isinstance(parsed.get("edits"), list):
        for edit in parsed["edits"]:
            if isinstance(edit, dict):
                cut(edit)
    if not changed:
        return None
    shorter = json.dumps(parsed, ensure_ascii=False)
    saved = len(arguments) - len(shorter)
    return (shorter, saved) if saved > 0 else None


def _succeeded(messages: Sequence[Message]) -> set[str]:
    done: set[str] = set()
    for message in messages:
        if message.role is MessageRole.tool:
            for block in message.content_blocks:
                if isinstance(block, ToolResultBlock) and not block.is_error:
                    done.add(block.tool_call_id)
    return done


def _size(entry: dict[str, Any]) -> int:
    content = entry.get("content")
    size = len(content) if isinstance(content, str) else sum(len(str(part.get("text") or "")) for part in content or [] if isinstance(part, dict))
    return size + sum(len(call.get("function", {}).get("arguments") or "") for call in entry.get("tool_calls") or [])


def cut_written_bodies(wire: list[dict[str, Any]], messages: Sequence[Message]) -> int:
    """Replace, in place, the bodies of old successful file writes in ``wire`` (Chat Completions entries
    built from ``messages``); the characters saved. See the module's note for when and where."""
    rounds = [at for at, entry in enumerate(wire) if entry.get("role") == "assistant" and entry.get("tool_calls")]
    if len(rounds) <= FRESH_ROUNDS:
        return 0
    signed = max((at for at, entry in enumerate(wire) if entry.get("reasoning_details")), default=-1)
    succeeded = _succeeded(messages)
    candidates: dict[int, list[tuple[dict[str, Any], str, int]]] = {}
    for at in rounds:
        for call in wire[at]["tool_calls"]:
            function = call.get("function") or {}
            if function.get("name") in WRITERS and call.get("id") in succeeded:
                found = _collapsed(function.get("arguments") or "")
                if found is not None:
                    candidates.setdefault(at, []).append((function, found[0], found[1]))
    if not candidates:
        return 0
    # The share is of what the agent and the operator wrote up to that round, not of everything sent: the
    # core cuts old tool results in the copy it hands over, and a measure that shrank with them could move a
    # cut already made and put a body back, which is the cache flap this module exists to avoid.
    sent_before = [0] * (len(wire) + 1)
    for at, entry in enumerate(wire):
        sent_before[at + 1] = sent_before[at] + (_size(entry) if entry.get("role") in ("assistant", "user") else 0)
    cut_through = -1  # the last round whose bodies are cut
    for position in range(FRESH_ROUNDS, len(rounds)):
        # The view as it stood when round ``position`` was the newest: rounds older than the fresh window are eligible.
        newest = rounds[position]
        stale = [at for at in rounds[: position - FRESH_ROUNDS + 1] if at > cut_through and at in candidates]
        pending = sum(saved for at in stale for _, _, saved in candidates[at])
        if stale and pending >= BATCH_CHARS and pending >= MIN_SHARE * sent_before[newest + 1]:
            cut_through = stale[-1]
    saved_total = 0
    for at, calls in candidates.items():
        if at > cut_through or at <= signed:
            continue
        for function, shorter, saved in calls:
            function["arguments"] = shorter
            saved_total += saved
    return saved_total


__all__ = ["BATCH_CHARS", "FRESH_ROUNDS", "MIN_BODY_CHARS", "MIN_SHARE", "WRITERS", "cut_written_bodies"]
