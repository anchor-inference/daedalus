"""The view context: what the operator had open in an artifact when they wrote a message.

While an artifact is open the app sends, with each message, an ``artifact_context`` object::

    {"artifact_id", "version", "mode": "canvas"|"focused"|"present"|"page", "page"?,
     "visible": [file ≤20], "selected": [address ≤20], "selection": [{id, kind, label} ≤5],
     "words"?, "dirty": bool, "edits": int, "errored": [file ≤10], "first_error"?}

It is what makes "make this red" mean something: "this" is the selection. The host checks it to the
letter and drops the whole object at the first thing out of shape: a message must never fail because
of it, and a half-trusted context would point the agent at the wrong element with confidence. The
artifact must be one the chat can see.

What survives is written before the operator's words as a tagged block (:func:`daedalus.host.prompts.
artifact_view_block`) the model reads as data; the transcript the app draws takes it out again.
"""

from __future__ import annotations

import json
import re
from typing import Any

from daedalus.artifacts import addresses
from daedalus.host import prompts
from daedalus.stores.artifacts import ArtifactError, check_path, store_for
from daedalus.stores.notes import NotFound as NoSuchChat
from daedalus.stores.notes import Scope, scopes_for_session

MODES = ("canvas", "focused", "present", "page")
VISIBLE_MAX = 20
SELECTED_MAX = 20
SELECTION_MAX = 5
ERRORED_MAX = 10
LABEL_MAX = 200
SELECTION_ID_MAX = 260
WORDS_MAX = 2000
ERROR_MAX = 500
PAGE_MAX = 200
COUNT_MAX = 1_000_000
RAW_MAX = 64 * 1024
"""The serialised object, a sanity bound on what the lists above already cap."""
KEYS = frozenset({"artifact_id", "version", "mode", "page", "visible", "selected", "selection", "words", "dirty", "edits", "errored", "first_error"})
ARTIFACT_ID = re.compile(r"[a-z0-9]{1,40}")
KIND = re.compile(r"[a-z][a-z_-]{0,19}")
IN_LINE = re.compile(r"[\x00-\x1f\x7f]")
"""Control characters, line breaks among them, refused in a one-line field (a label, an id, a page)."""
IN_TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
"""Control characters but tabs and line breaks, refused in text (the highlighted words, an error)."""


class Malformed(ValueError):
    pass


def _count(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= COUNT_MAX:
        raise Malformed(f"{name} is a whole number from 0")
    return value


def _text(value: Any, name: str, limit: int, *, line: bool = True) -> str:
    if not isinstance(value, str) or len(value) > limit or (IN_LINE if line else IN_TEXT).search(value):
        raise Malformed(f"{name} is text of at most {limit} characters")
    return value


def _list(value: Any, name: str, limit: int) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > limit:
        raise Malformed(f"{name} is a list of at most {limit}")
    return value


def _file(value: Any) -> str:
    try:
        return check_path(value)
    except ArtifactError as exc:
        raise Malformed(str(exc)) from None


def check(raw: Any) -> dict[str, Any]:
    """The context in its canonical shape, or :class:`Malformed` naming the first fault."""
    if not isinstance(raw, dict):
        raise Malformed("the view context is an object")
    if len(json.dumps(raw, ensure_ascii=False)) > RAW_MAX:
        raise Malformed("the view context is too large")
    unknown = set(raw) - KEYS
    if unknown:
        raise Malformed(f"unknown fields: {', '.join(sorted(unknown))}")
    artifact_id = raw.get("artifact_id")
    if not isinstance(artifact_id, str) or not ARTIFACT_ID.fullmatch(artifact_id):
        raise Malformed("artifact_id is an artifact's id")
    mode = raw.get("mode")
    if mode not in MODES:
        raise Malformed(f"mode is one of {', '.join(MODES)}")
    if not isinstance(raw.get("dirty"), bool):
        raise Malformed("dirty is true or false")
    context: dict[str, Any] = {"artifact_id": artifact_id, "version": _count(raw.get("version"), "version"), "mode": mode}
    if raw.get("page") is not None:
        context["page"] = _text(raw["page"], "page", PAGE_MAX)
    context["visible"] = [_file(item) for item in _list(raw.get("visible"), "visible", VISIBLE_MAX)]
    selected = _list(raw.get("selected"), "selected", SELECTED_MAX)
    if not all(isinstance(item, str) and addresses.ADDRESS.fullmatch(item) for item in selected):
        raise Malformed("selected holds element addresses <file>#<tid>:<path> or canvas.json#<element id>")
    context["selected"] = list(selected)
    selection = []
    for item in _list(raw.get("selection"), "selection", SELECTION_MAX):
        if not isinstance(item, dict) or set(item) != {"id", "kind", "label"}:
            raise Malformed("a selection entry is {id, kind, label}")
        if not isinstance(item["kind"], str) or not KIND.fullmatch(item["kind"]):
            raise Malformed("a selection's kind is a short lower-case word")
        selection.append({"id": _text(item["id"], "a selection's id", SELECTION_ID_MAX), "kind": item["kind"],
                          "label": _text(item["label"], "a selection's label", LABEL_MAX)})
    context["selection"] = selection
    if raw.get("words") is not None:
        context["words"] = _text(raw["words"], "words", WORDS_MAX, line=False)
    context["dirty"] = raw["dirty"]
    context["edits"] = _count(raw.get("edits"), "edits")
    context["errored"] = [_file(item) for item in _list(raw.get("errored"), "errored", ERRORED_MAX)]
    if raw.get("first_error") is not None:
        context["first_error"] = _text(raw["first_error"], "first_error", ERROR_MAX, line=False)
    return context


def loads(text: str) -> Any:
    """The context as a form field carries it, JSON text; None for nothing or for text that is not JSON."""
    if not text or len(text) > RAW_MAX:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


async def block_for(manager: Any, session_id: str, raw: Any) -> str:
    """The block to put before a message to ``session_id``, or ``""`` when there is no context or it
    does not hold: malformed, an artifact that is gone, one the chat cannot see, or a version it never had."""
    if raw is None:
        return ""
    try:
        context = check(raw)
        artifact = await store_for(manager).get(context["artifact_id"])
        if artifact is None or context["version"] > artifact["version"]:
            return ""
        chat, project = (await scopes_for_session(manager.db, session_id))[:2]
    except (Malformed, NoSuchChat):
        return ""
    scope = Scope("chat", artifact["session_id"]) if artifact["session_id"] else Scope("project", artifact["project_id"])
    if scope not in (chat, project):
        return ""
    return prompts.artifact_view_block(context["artifact_id"], context)


__all__ = ["Malformed", "block_for", "check", "loads"]
