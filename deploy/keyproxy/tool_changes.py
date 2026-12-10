"""A tool list that grows in the middle of a conversation, sent without moving the head of the prompt.

Anthropic renders a request as tools, then system, then messages, so a tool list that differs from the
previous request's invalidates the whole prompt cache: the core loads a held-back tool group by appending
its tools to ``tools``, and the request after the load wrote a 729k-token conversation again from scratch.
On the models that bind thinking to the prefix it is worse than a cost: an edited ``tools`` invalidates the
replayed thinking, and Fable 5.2 refuses it with a 400.

The ``inline-tools`` beta adds and removes tools with ``role: system`` messages inside ``messages``
instead. So the proxy remembers, per conversation, the tool list it first sent and every change since,
each at the message position where it first appeared. Every later request carries that first list
unchanged and the same change messages at the same positions, so its bytes up to the newest turn are the
bytes the previous request wrote. A tool that appears (or whose definition changes) goes out as a
``tool_addition`` carrying the definition; a tool that disappears as a ``tool_removal`` by name.

Anything this cannot vouch for goes out as before: a conversation it has not seen, one whose history no
longer holds a change where it was put, a model that refused the blocks once. Never a failed request.
"""

from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

BETA = "inline-tools-2026-09-15"
"""Tools added by value as well as by reference. ``mid-conversation-tool-changes`` takes references only,
which must be declared in ``tools`` up front: the proxy learns of a tool only when it appears, too late."""

CONVERSATION_LIMIT = 256
"""Conversations remembered, least recently used first out. Each holds its first tool list verbatim
(Daedalus sends about 55 KB of definitions) and the definitions added since, so the bound is in the low
tens of megabytes. A conversation that falls out starts again from its current list: one cache miss."""

_CHANGE_TYPES = frozenset({"tool_addition", "tool_removal"})

# Lines of models the beta does not cover. A model missing from here and refusing the blocks is learned
# from its 400 (:func:`learn_refused`); listing the known ones saves that round trip.
_UNSUPPORTED_PREFIXES = (
    "claude-3-",
    "claude-opus-4-0",
    "claude-opus-4-1",
    "claude-opus-4-5",
    "claude-opus-4-6",
    "claude-opus-4-7",
    "claude-sonnet-4-",
    "claude-haiku-4-",
)
_UNSUPPORTED_MODELS = frozenset({"claude-sonnet-5"})


@dataclass
class _Change:
    position: int
    """The index in the translated messages the change sits before; it went out last in its first request."""
    anchor: str
    """The shape of the message just before it (:func:`_shape`), so a different history is noticed."""
    removes: bool
    message: dict[str, Any]


@dataclass
class _Conversation:
    tools: list[dict[str, Any]]
    """The ``tools`` the conversation's first request carried, byte for byte, cache marker included."""
    effective: dict[str, str]
    """Each tool the model has now, by name, to the digest of its definition."""
    changes: list[_Change] = field(default_factory=list)


_conversations: OrderedDict[str, _Conversation] = OrderedDict()
_refused: set[tuple[str, str]] = set()


def conversation_key(route: str, account: str, body: dict[str, Any]) -> str:
    """One conversation as the proxy can tell it: route, account, model, system prompt and first user text.

    The bot names no conversation on this route. The first user text is what the session id already keys
    on; the system prompt and the model keep a helper call that opens with the same words (a title, a
    summary) apart, and a change to either already moves the head of the prompt, so starting afresh there
    costs nothing the request was not going to pay.
    """
    system: list[str] = []
    first_user: Any = None
    for message in body.get("messages") or []:
        if not isinstance(message, dict):
            continue
        if message.get("role") == "system":
            system.append(json.dumps(message.get("content"), sort_keys=True, ensure_ascii=False))
        elif message.get("role") == "user" and first_user is None:
            first_user = message.get("content")
    seed = json.dumps([route, account, str(body.get("model") or ""), system, first_user], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(seed.encode()).hexdigest()


def supported(route: str, model: str) -> bool:
    """Whether a request on ``route`` for ``model`` may carry tool changes."""
    if (route, model) in _refused or model in _UNSUPPORTED_MODELS:
        return False
    return model.startswith("claude-") and not model.startswith(_UNSUPPORTED_PREFIXES)


def learn_refused(route: str, model: str) -> bool:
    """Stop sending changes for ``model`` on ``route``; whether this is news, so the caller logs it once."""
    news = (route, model) not in _refused
    _refused.add((route, model))
    return news


def forget(key: str) -> None:
    _conversations.pop(key, None)


def carries_changes(payload: dict[str, Any]) -> bool:
    """Whether a ``/v1/messages`` body has a tool change in it, which is what the beta header follows."""
    for message in payload.get("messages") or []:
        if isinstance(message, dict) and message.get("role") == "system" and isinstance(message.get("content"), list):
            if any(isinstance(block, dict) and block.get("type") in _CHANGE_TYPES for block in message["content"]):
                return True
    return False


def only_changes(message: dict[str, Any]) -> bool:
    """Whether a system message holds tool changes and nothing else."""
    content = message.get("content")
    return isinstance(content, list) and bool(content) and all(isinstance(block, dict) and block.get("type") in _CHANGE_TYPES for block in content)


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _unmarked(value: Any) -> Any:
    """``value`` without its cache markers, which move from request to request and are not content."""
    if isinstance(value, dict):
        return {key: _unmarked(item) for key, item in value.items() if key != "cache_control"}
    if isinstance(value, list):
        return [_unmarked(item) for item in value]
    return value


def _shape(message: dict[str, Any]) -> str:
    """What identifies a message when its bulk may be rewritten: role, block types, call ids and text.

    The host trims the results of old tool calls to save context, so a result's content is left out: a
    change anchored after a trimmed result still belongs there, and dropping it would send today's whole
    tool list and miss the cache from the head of the prompt instead of from the trimmed result.
    """
    content = message.get("content")
    blocks = content if isinstance(content, list) else [{"type": "text", "text": str(content or "")}]
    shape: list[Any] = [message.get("role")]
    for block in blocks:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "tool_result":
            shape.append([kind, block.get("tool_use_id")])
        elif kind == "tool_use":
            shape.append([kind, block.get("id"), block.get("name")])
        elif kind == "text":
            shape.append([kind, block.get("text")])
        else:
            shape.append([kind])
    return _digest(shape)


def _still_holds(conversation: _Conversation, messages: list[dict[str, Any]]) -> bool:
    """Whether every remembered change can go back where it was put in this history."""
    for change in conversation.changes:
        if change.position < 1 or change.position > len(messages):
            return False
        if _shape(messages[change.position - 1]) != change.anchor:
            return False
        # A removal must sit right before an assistant turn or last; a history that put a user turn
        # there instead would be refused, so it is not offered.
        if change.removes and change.position < len(messages) and messages[change.position].get("role") != "assistant":
            return False
    return True


def place(key: str, payload: dict[str, Any]) -> dict[str, Any]:
    """``payload`` with the conversation's first tool list and its changes in place of today's list.

    Returns the payload unchanged for a conversation seen for the first time (it is remembered) and for a
    history the remembered changes no longer fit (it is remembered afresh from this request).
    """
    tools = payload.get("tools") or []
    messages = payload.get("messages") or []
    if not tools or not messages:
        # A request without tools (a closing answer) leaves the remembered list alone: the next one with
        # tools still continues the prefix the earlier requests wrote.
        return payload
    current = {str(tool.get("name") or ""): _digest(_unmarked(tool)) for tool in tools}
    conversation = _conversations.get(key)
    if conversation is None or not _still_holds(conversation, messages):
        _remember(key, _Conversation(tools=tools, effective=current))
        return payload
    _conversations.move_to_end(key)
    removed = [name for name in conversation.effective if name not in current]
    added = [tool for tool in tools if conversation.effective.get(str(tool.get("name") or "")) != current[str(tool.get("name") or "")]]
    if removed or added:
        blocks: list[dict[str, Any]] = [{"type": "tool_removal", "tool": {"type": "tool_reference", "name": name}} for name in removed]
        blocks.extend({"type": "tool_addition", "tool": {"type": "tool_definition", "definition": _unmarked(tool)}} for tool in added)
        conversation.changes.append(
            _Change(
                position=len(messages),
                anchor=_shape(messages[-1]),
                removes=bool(removed),
                message={"role": "system", "content": blocks},
            )
        )
        conversation.effective = current
    if not conversation.changes:
        return payload
    out = list(messages)
    # From the back, so an insertion does not move the positions still to come; changes made at the same
    # position (a retried request that changed the list again) keep the order they were made in.
    ordered = sorted(enumerate(conversation.changes), key=lambda pair: (pair[1].position, pair[0]), reverse=True)
    for _, change in ordered:
        out.insert(change.position, change.message)
    return {**payload, "tools": conversation.tools, "messages": out}


def _remember(key: str, conversation: _Conversation) -> None:
    _conversations[key] = conversation
    _conversations.move_to_end(key)
    while len(_conversations) > CONVERSATION_LIMIT:
        _conversations.popitem(last=False)


__all__ = [
    "BETA",
    "CONVERSATION_LIMIT",
    "carries_changes",
    "conversation_key",
    "forget",
    "learn_refused",
    "only_changes",
    "place",
    "supported",
]
