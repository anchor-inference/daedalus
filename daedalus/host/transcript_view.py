"""What the Mini App shows for one transcript row.

A transcript row never changes after it is written, so neither does the shape the app
draws from it — but the shape costs about a millisecond a message to derive, nearly all of
it secret redaction, and the app asks for six hundred of them every time a run emits an
event. So the view is computed once, when the row is appended, and stored beside it.

:class:`TranscriptViewBuilder` is what does the computing, and :meth:`~TranscriptViewBuilder.key`
says which code and which redactor produced a stored view. A view whose key no longer
matches is recomputed from the message and rewritten, which is what makes a newly
configured secret reach rows written before it was known.
"""

from __future__ import annotations

import json
import re
from typing import Any

from protocore.contracts.blob import IBlobStore
from protocore.contracts.types import (
    COMPACTION_SUMMARY_METADATA_KEY,
    OPERATOR_WORDS_METADATA_KEY,
    Message,
    MessageRole,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
)
from protocore.runtime.wire_format import is_compacted_placeholder, parse_compacted_placeholder

from daedalus.host import attached_files, prompts, translation
from daedalus.host.prompts import split_headline
from daedalus.host.run_outcome import OUTCOME_METADATA_KEY
from daedalus.security import operator_secrets, redact
from daedalus.tools.websearch import sources_of

VIEW_VERSION = 20
"""Bumped whenever the shape below changes; stored views from an older version are recomputed. It
covers this file only — what the redactor masks is covered by the key, by value and by shape, so a
new secret format does not depend on anyone remembering this number."""

TOOL_RESULT_PREVIEW_CHARS = 400
"""Characters of a tool result a listed turn carries. The whole text is one request away
(``/api/sessions/{id}/tool-results/{call_id}``), and previews were the larger half of a
session payload while they were ten times this long."""

_SPLIT_POINTER_RE = re.compile(r"\n\[truncated \d+ chars(?:; full result at [^\]]*)?\]\Z")
"""The line the core ends a result with when it cut the text for the model and kept the whole value
beside it (``canonical_content``)."""

ANSWER_MAX_CHARS = 20_000
"""Ceiling on an answered question the listing carries whole: a hundred questions of two hundred
characters each. Past it the answer is clipped like any other result rather than bloat the listing."""

VISITOR_KEY = "daedalus.visitor"
"""A message a live link's visitor wrote: ``{"share", "name"}``, for the chat's label."""

_SUMMARY_WRAP_RE = re.compile(r"</?compacted-turn[^>]*>")
_NUDGE_MARKERS = ("[internal control", "tool repeatedly failed with the same error", "has been disabled for the rest of this run", "The run has reached its budget")


def _goal_mark(metadata: Any) -> dict[str, Any] | None:
    mark = metadata.get("daedalus.goal") if isinstance(metadata, dict) else None
    if not isinstance(mark, dict) or not mark.get("kind"):
        return None
    found: dict[str, Any] = {key: str(mark[key]) for key in ("kind", "label", "question") if mark.get(key)}
    if isinstance(mark.get("turn"), int):
        found["turn"] = mark["turn"]
    return found


def _goal_event(metadata: Any) -> dict[str, Any] | None:
    event = metadata.get("daedalus.goal_event") if isinstance(metadata, dict) else None
    if not isinstance(event, dict) or not event.get("event"):
        return None
    return {"event": str(event["event"]), "objective": str(event.get("objective") or "")[:400], "note": str(event.get("note") or "")[:600],
            "turns": int(event.get("turns") or 0)}


def _visitor_mark(metadata: Any) -> dict[str, str] | None:
    mark = metadata.get(VISITOR_KEY) if isinstance(metadata, dict) else None
    if not isinstance(mark, dict):
        return None
    return {"name": str(mark.get("name") or "")[:60]}


def _looks_like_core_nudge(text: str) -> bool:
    head = text.lstrip()[:400]
    return any(marker in head for marker in _NUDGE_MARKERS)


def message_view(message: Message) -> dict[str, Any]:
    text: list[str] = []
    thinking: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    tool_results: list[dict[str, Any]] = []
    for block in message.content_blocks:
        if isinstance(block, TextBlock):
            text.append(block.text)
        elif isinstance(block, ThinkingBlock):
            thinking.append(block.text)
        elif isinstance(block, ToolUseBlock):
            try:
                args = json.loads(block.arguments_json or "{}")
            except json.JSONDecodeError:
                args = {"raw": block.arguments_json}
            tool_calls.append({"id": block.tool_call_id, "name": block.name, "arguments": redact.shared().redact_tool_data(args)})
        elif isinstance(block, ToolResultBlock):
            tool_results.append(_result_preview(block))
    compaction = message.metadata.get("daedalus.compaction") if isinstance(message.metadata, dict) else None
    is_summary = bool(message.metadata.get(COMPACTION_SUMMARY_METADATA_KEY)) if isinstance(message.metadata, dict) else False
    body = prompts.without_host_notes("".join(text))
    if is_summary:
        body = _SUMMARY_WRAP_RE.sub("", body).strip()
        # A summary without the host's record came from the core mid-run; the host's own (auto/manual) sit between runs.
        compaction = compaction or {"reason": "core"}
    origin = message.metadata.get("daedalus.origin") if isinstance(message.metadata, dict) else None
    delivery = message.metadata.get("daedalus.delivery") if isinstance(message.metadata, dict) else None
    internal = message.role is MessageRole.user and not is_summary and (
        # The copy that opens a turn with a message queued while the turn before ran is where the model
        # read it, so it is the one shown. It used to be hidden as a repeat of the queued row — which is
        # hidden too — and an operator's message sent in the last seconds of a turn vanished from the chat.
        origin == "core" or message.metadata.get("daedalus.queued", False) or (origin != "operator" and _looks_like_core_nudge(body))
        # A research leader's turn driven again after an outage or overflow keeps the research's origin
        # so its answer counts; the host's note carries no operator words and must not show as an empty bubble.
        or (isinstance(origin, str) and origin.startswith("research:") and not message.metadata.get(OPERATOR_WORDS_METADATA_KEY))
    )
    reply = message.metadata.get("daedalus.reply_to") if isinstance(message.metadata, dict) else None
    if reply and body.startswith("[In reply to: «"):
        body = body.split("\n", 1)[1] if "\n" in body else ""  # the chat draws what it answers from ``reply_to``
    handed = message.metadata.get("daedalus.secrets") if isinstance(message.metadata, dict) else None
    if handed:
        body = operator_secrets.without_attachment_lines(body)  # the chat draws a chip per name instead
    guest = message.metadata.get("daedalus.guest") if isinstance(message.metadata, dict) else None
    if isinstance(guest, dict) and message.role is MessageRole.user:
        # The model reads these words in a fence with the host's note after them; the chat shows what was said.
        body = str(guest.get("said") or body)
    else:
        guest = None
    if message.role is MessageRole.user and isinstance(origin, str) and origin.startswith("research:"):
        # Evidence is model context. Only the original question belongs in the chat bubble.
        body = "\n\n".join(message.metadata.get(OPERATOR_WORDS_METADATA_KEY) or [])
    headline = ""
    if message.role is MessageRole.assistant:
        body, headline = split_headline(body)
        body = redact.redact(body)
    # A message that went through the translator is shown in the operator's language, with the other side
    # as the alternate the app offers: what the agent got for the operator's words, the original for an answer.
    read = body
    body, translated = translation.view_of(message.metadata, message.role, body) if isinstance(message.metadata, dict) else (body, None)
    if translated is not None and message.role is MessageRole.assistant:
        body = redact.redact(body)
        if translated.get("alternate"):
            translated["alternate"] = redact.redact(translated["alternate"])
    archived = message.metadata.get("daedalus.archived") if isinstance(message.metadata, dict) else None
    # Who really answered. Absent on every turn written before the host started recording it, and on
    # every turn that is not the model's — so the app shows the note where there is one and nothing
    # where there is not, rather than claiming the configured model for an answer it cannot vouch for.
    produced = message.metadata.get("daedalus.model") if isinstance(message.metadata, dict) else None
    produced = produced if isinstance(produced, dict) else {}
    return {
        "role": message.role.value,
        "run_id": message.metadata.get("daedalus.run_id"),
        "summary": is_summary,
        "internal": internal,
        "origin": origin or ("operator" if message.role is MessageRole.user and not internal else ""),
        "client_message_id": message.metadata.get("daedalus.client_message_id") if message.role is MessageRole.user else None,
        "client_message_ids": message.metadata.get("daedalus.client_message_ids") if message.role is MessageRole.user else None,
        "seq": message.metadata.get("daedalus.seq") if isinstance(message.metadata, dict) else None,
        "compaction": compaction,
        "archived": archived,
        "headline": headline,
        "text": body,
        "thinking": "".join(thinking) or (message.reasoning_content or ""),
        "tool_calls": tool_calls,
        "tool_results": tool_results,
        "created_at": message.created_at.isoformat(),
        "model": str(produced.get("model") or ""),
        "provider": str(produced.get("provider") or ""),
        "fallback": produced.get("fallback") if isinstance(produced.get("fallback"), dict) else None,
        # The subscription account that answered, when the endpoint has several (see ``_model_record``).
        "account": str(produced.get("account") or "") or None,
        "account_label": str(produced.get("account_label") or "") or None,
        "media": message.metadata.get("daedalus.media", []) if isinstance(message.metadata, dict) else [],
        # The YAGNI switch this turn told the model about (``on``/``off``): the note itself is
        # in the turn context, which no reader is shown, so the app marks the message instead.
        "yagni": message.metadata.get("daedalus.yagni") if isinstance(message.metadata, dict) else None,
        # The closing line of a run that produced no answer (``run_outcome``): why it stopped and where.
        "outcome": message.metadata.get(OUTCOME_METADATA_KEY) if isinstance(message.metadata, dict) else None,
        # The line in a leader's chat that says a helper is parked by the daily cap or its report waits.
        "subagent_notice": message.metadata.get("daedalus.subagent_notice") if isinstance(message.metadata, dict) else None,
        # Typed at the keyboard of the terminal the conversation runs in, rather than here; a line that
        # terminal showed in the conversation; and images it had before this copy of it was made.
        "via": message.metadata.get("daedalus.via") if isinstance(message.metadata, dict) else None,
        "notice": message.metadata.get("daedalus.mirror_notice") if isinstance(message.metadata, dict) else None,
        "images_elsewhere": message.metadata.get("daedalus.mirror_images") if isinstance(message.metadata, dict) else None,
        # How an operator's message reached the model: ``steer`` placed into a turn under way,
        # ``drained`` opening the turn after the one it was written during, ``follow_up`` after it.
        "delivery": delivery if isinstance(delivery, str) else None,
        # What the message answers (a report, an event line), as the operator chose it in the chat.
        "reply_to": message.metadata.get("daedalus.reply_to") if isinstance(message.metadata, dict) else None,
        # A message of the chat's goal (``kind``: set, continue, resume, choice, answer), for the label.
        "goal": _goal_mark(message.metadata) if message.role is MessageRole.user else None,
        # The host's line that the goal changed state (reached, out of reach, stopped, paused, resumed, cleared).
        "goal_event": _goal_event(message.metadata) if message.role is MessageRole.system else None,
        # The files the message carried, for the app's thumbnails and cards. A message written before
        # the host recorded them has them read back from the list the model was given, which is why a
        # stored view from before this field is recomputed.
        "attachments": attached_files.of(message.metadata, read) if message.role is MessageRole.user else [],
        # Set on a message the translator stood in front of (``translation.view_of``): the direction, how far
        # it got, the two languages and the other text. The model never reads this field or its source.
        "translation": translated,
        # A guest's message: who holds the link and what the turn could do, for the chat's mark.
        "guest": {
            "label": str(guest.get("label") or ""), "tools": str(guest.get("tools") or ""), **({"kind": "reply"} if guest.get("kind") == "reply" else {}),
            **({"by": "owner"} if guest.get("by") == "owner" else {}),
        } if guest else None,
        # A live link's visitor wrote this, not the operator: the name they gave, empty when none.
        "visitor": _visitor_mark(message.metadata) if message.role is MessageRole.user else None,
        # The operator's secrets attached to the message, by name and scope; never a value.
        "secrets": handed if isinstance(handed, list) else None,
        # A member's steps for the operator the host put in the chat, drawn as a card of their own.
        "operator_steps": message.metadata.get("daedalus.operator_steps") if isinstance(message.metadata, dict) else None,
        # A custom page's message that is the page's own report rather than the operator's request: the
        # chat folds it into a note, where the page's other messages are the operator's bubbles.
        "silent": bool(isinstance(origin, str) and origin.startswith("page:") and not message.metadata.get(OPERATOR_WORDS_METADATA_KEY)),
        # A message brought in from another agent program: which one, and for a renamed tool call the
        # name the operator knew it by there (``tools``: call id to name), so the step is labelled with it.
        "imported": message.metadata.get("daedalus.imported") if isinstance(message.metadata, dict) else None,
    }


def _readable_part(placeholder: str) -> str:
    """What a compaction placeholder says for a reader: the lines under its machine frame, or, in the
    older placeholders that have none, the head and tail of the output the frame carries."""
    frame, _, readable = placeholder.strip().partition("\n")
    if readable:
        return readable
    parsed = parse_compacted_placeholder(frame)
    return parsed[0].preview if parsed else ""


def _answer_of(content: str) -> dict[str, Any] | None:
    """The host's reply to an AskUser call (``{"answers": [...], "source": ...}``), or None for any other result.

    The block names no tool, so the reply is told by its shape, which only the host writes."""
    if not content.startswith('{"answers"') or len(content) > ANSWER_MAX_CHARS:
        return None
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) and isinstance(parsed.get("answers"), list) and "source" in parsed else None


def _result_preview(block: ToolResultBlock) -> dict[str, Any]:
    """The listing's preview of one tool result; the full text (a skill body, a long command output) is one request away.

    Whether there is more to fetch is decided here, on the text itself: the length the app is told
    is the text's, while what it holds is a redacted preview, and a secret that redacts to something
    shorter would otherwise read as a result cut short.

    A result compaction masked holds a placeholder whose first line is a machine frame of hashes and
    base64. That frame used to be the preview, and its few hundred characters were all the expand
    button ever fetched: the original sits in the blob store, which only the endpoint reads. So the
    preview is the part written for a reader, and the length is left unknown rather than given as
    the placeholder's, which would claim the result was that short.

    An answered question is carried whole. Cut at the preview's length, its JSON no longer parsed,
    and the app drew the operator's own decision as a raw, half-finished ``{"answers": [...`` string.
    """
    content = block.content
    if is_compacted_placeholder(content):
        return {"id": block.tool_call_id, "content": redact.shared().redact_tool_data(_readable_part(content)[:TOOL_RESULT_PREVIEW_CHARS]), "is_error": block.is_error, "length": None, "clipped": True}
    if block.canonical_content and _SPLIT_POINTER_RE.search(content):
        # The model was shown a first page; the listing measures what the tool returned.
        content = block.canonical_content
    view: dict[str, Any] = {
        "id": block.tool_call_id,
        "content": redact.shared().redact_tool_data(content[:TOOL_RESULT_PREVIEW_CHARS]),
        "is_error": block.is_error,
        "length": len(content),
        "clipped": len(content) > TOOL_RESULT_PREVIEW_CHARS,
    }
    if not block.is_error and (answered := _answer_of(content)) is not None:
        view["content"], view["clipped"] = redact.shared().redact_tool_data(content), False
        # The files a reply carried, drawn with it as a message's are; the reply's words still hold
        # the list the model read, which the app leaves out of the answer it shows.
        if attached := attached_files.of_answer(block.metadata, answered["answers"]):
            view["attachments"] = attached
    if isinstance(block.metadata, dict) and isinstance(told := block.metadata.get("length"), int) and told > len(content):
        # A terminal sends the ends of a long output: what is here is cut, whatever its own length says.
        view["length"], view["clipped"] = told, True
    if isinstance(block.metadata, dict) and (diff := block.metadata.get("diff")):
        view["diff"] = redact.redact(str(diff))
    if block.images:
        view["images"] = tool_image_entries(block.images)
    # A search's hits are mostly past the preview; the answer's list of sources needs all of them,
    # in the compact form rather than the whole text.
    if not block.is_error and (sources := sources_of(content)):
        view["sources"] = [{key: redact.shared().redact_tool_data(value) for key, value in hit.items()} for hit in sources]
    return view


def tool_image_entries(images: Any) -> list[dict[str, Any]]:
    """The pictures of a tool result as the app is told of them: type and size, never the bytes or the
    blob reference. The app fetches each by the call and its position (``/tool-results/{id}/images``),
    which the host resolves against the session's own history, so a reference is never a handle the
    app could use to read a blob of another session."""
    entries: list[dict[str, Any]] = []
    for image in images or []:
        entry = image.event_entry() if hasattr(image, "event_entry") else dict(image) if isinstance(image, dict) else {}
        kept = {key: entry[key] for key in ("mime_type", "width", "height") if entry.get(key) is not None}
        uri = (entry.get("metadata") or {}).get("uri") if isinstance(entry.get("metadata"), dict) else None
        if isinstance(uri, str) and uri:
            kept["uri"] = redact.shared().redact(uri)
        entries.append(kept)
    return entries


async def full_tool_result(block: ToolResultBlock, blobs: IBlobStore, tenant_id: str) -> tuple[str, bool]:
    """The whole text of one tool result, and whether it really is whole.

    The transcript holds what the model was shown, which is not always what the tool returned:
    compaction replaces an old result with a placeholder and keeps the original in the blob store,
    and the core may cut a long result to a first page and keep the rest in ``canonical_content``.
    Either way the original is what the operator asked to see. Bytes that are not UTF-8 (a binary
    file read raw) are decoded with replacement characters rather than refused, so the reader sees
    what is there. When the stored original is gone, the placeholder's readable part is returned
    and the second value says the text is not the whole result.
    """
    content = block.content
    if is_compacted_placeholder(content):
        parsed = parse_compacted_placeholder(content)
        refs = [block.canonical_ref, block.metadata.get("blob_ref"), parsed[0].blob_ref if parsed else None]
        for ref in refs:
            if not isinstance(ref, str) or not ref:
                continue
            try:
                return (await blobs.get(tenant_id, ref)).decode("utf-8", errors="replace"), True
            except Exception:  # noqa: BLE001 — a pruned or unreadable blob falls through to the next name for it
                continue
        return _readable_part(content), False
    if block.canonical_content and _SPLIT_POINTER_RE.search(content):
        return block.canonical_content, True
    return content, True


class TranscriptViewBuilder:
    """Builds and keys the stored view. Held by the store, which knows nothing else about it."""

    def key(self) -> str:
        """Version of the code and of the redactor that a stored view was produced by.

        Three parts, because there are three ways a stored view can go stale: this file's shape, the
        secret values the redactor was given, and the secret shapes the build knows. The last one
        used to ride on ``VIEW_VERSION`` being bumped by hand, and a shape added without that left
        every view already stored showing the secret it was added for.
        """
        return f"{VIEW_VERSION}.{redact.shapes_digest()}.{redact.shared().fingerprint()}"

    def build(self, message: Message) -> dict[str, Any]:
        return message_view(message)


__all__ = ["TOOL_RESULT_PREVIEW_CHARS", "VIEW_VERSION", "VISITOR_KEY", "TranscriptViewBuilder", "full_tool_result", "message_view", "tool_image_entries"]
