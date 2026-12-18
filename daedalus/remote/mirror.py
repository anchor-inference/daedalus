"""Mirrored sessions: a conversation that runs in a terminal, shown and answerable in the app.

A standalone ``dae`` runs the loop, the tools and the model keys on the person's machine. Remote control
(`docs/contract.md` of the client) puts that live session into the app: the terminal sends what happened
as numbered records, a preview of the words still being written, and its state; the app's messages,
answers and approvals go back as requests on the same connection.

The server keeps a copy and acts on nothing. A mirrored session has no engine, so nothing here calls a
model or a tool: :class:`MirrorDesk` turns records into the session's ordinary run events and transcript
rows (through the same :class:`~daedalus.native.events.EventMapper` a native client's turns go through),
which is why the app draws it, searches it and notifies about it like any other conversation.

What is surprising: the terminal decides what the transcript is. When it opens a mirror the server does
not recognise the stream of, the two compare the keys of the conversation's segments, and everything
after the last equal one is cut here and sent again.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import mimetypes
import re
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Any

from protocore.contracts.types import (
    COMPACTION_SUMMARY_METADATA_KEY,
    Message,
    MessageRole,
    Run,
    RunStatus,
    TextBlock,
    ToolResult,
)

from daedalus.host.attached_files import METADATA_KEY as ATTACHMENTS_KEY
from daedalus.host.attached_files import inbox_entry
from daedalus.host.engine_factory import TENANT
from daedalus.host.session_runner import HostEvent, HostEventType, PendingQuestion
from daedalus.native.contract import (
    CompactionCompleted,
    CompactionStarted,
    Failed,
    NativeDelta,
    TextDelta,
    ThinkingDelta,
    ToolFinished,
    ToolStarted,
    TurnEnded,
)
from daedalus.native.events import EventMapper
from daedalus.remote.link import (
    CLOSE_PROTOCOL,
    LIMIT,
    METHOD_NOT_FOUND,
    NOT_FOUND,
    UNSUPPORTED,
    DeviceLink,
    LinkLost,
    RemoteError,
)

if TYPE_CHECKING:
    from daedalus.host.session_runner import SessionManager, SessionState
    from daedalus.remote.relay import DeviceHub

logger = logging.getLogger(__name__)

METADATA_KEY = "mirror"
"""On a mirrored session's metadata: what the passes that read every conversation by SQL leave it out by."""
VIA_KEY = "daedalus.via"
"""On a message of a mirrored session: ``terminal`` for words typed there, absent for the app's."""
NOTICE_KEY = "daedalus.mirror_notice"
"""On a system row: a line the terminal showed in the conversation, ``{level, text}``."""

REQUEST_SECONDS = 20.0
"""How long the terminal has to answer one of the app's requests."""
GRACE_SECONDS = 45.0
"""How long a turn stays open after its link dropped, before it is closed as interrupted. The app reads a
drop of the same length as reconnecting (``RECONNECT_GRACE_MS``)."""
IMAGE_MAX_BYTES = 10 << 20
IMAGES_MAX = 8
TEXT_MAX = 256 << 10
OUTPUT_MAX = 64 << 10
"""Characters kept of a tool's output. The terminal sends at most half of it; a longer one is a newer or a
broken client, and what it sends is cut rather than refused."""
DIFF_MAX = 64 << 10
SEGMENTS_MAX = 20_000

FILE_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")


class MirrorRefused(RuntimeError):
    """An app request the terminal did not carry out: ``code`` is what the app acts on."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


OFFLINE = "this conversation runs in a terminal that is not connected; open it there and turn remote control on"
ELSEWHERE = "this conversation runs in a terminal; that action is not available for it here"


class _Feed:
    """The content records of one turn, mapped. ``results`` hands the mapper each result whole, with the
    diff that came beside its text."""

    def __init__(self, run_id: str, model: str) -> None:
        self.calls: set[str] = set()
        self.results: dict[str, ToolResult] = {}
        self.mapper = EventMapper(run_id, model, stamp={"model": model} if model else None, rich=lambda call_id, _name, _arguments: self.results.pop(call_id, None))


@dataclass(slots=True)
class _Live:
    """The turn going on in the terminal, as a run here."""

    run_id: str
    feed: _Feed
    done: asyncio.Future[None]
    words: str = ""
    """The last whole text block: what the "finished" notification quotes."""


@dataclass(slots=True)
class Mirror:
    session_id: str
    device_id: str
    client_session: str
    cwd: str
    segments: list[list[Any]] = field(default_factory=list)
    """``[key, last transcript seq]`` of every whole segment the transcript holds, in order."""
    state: dict[str, Any] = field(default_factory=dict)
    link: DeviceLink | None = None
    stream: str = ""
    taken: int = 0
    """The number of the last record of ``stream`` that is in the transcript or the open run."""
    fresh: bool = True
    """Whether what follows begins a segment; false while the last one's mark may still be replaced."""
    run: _Live | None = None
    past: _Feed | None = None
    clock: datetime = datetime.min.replace(tzinfo=UTC)
    grace: asyncio.Task[None] | None = None
    requests: dict[str, tuple[str, str]] = field(default_factory=dict)
    """The app's key of each open request → what it is (``approval``, ``question``) and the terminal's own id."""
    queued: dict[str, str] = field(default_factory=dict)
    left_queue: set[str] = field(default_factory=set)
    """Messages that left the terminal's queue and have not come back as a message yet."""
    sent: set[str] = field(default_factory=set)
    """The app's messages the terminal has placed in the conversation, by their client message ids."""
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def online(self) -> bool:
        return self.link is not None and self.link.connected

    @property
    def presence(self) -> str:
        """``reconnecting`` is a link that dropped a moment ago: its turn is still kept open."""
        return "online" if self.online else "reconnecting" if self.grace is not None else "offline"


def request_key(session_id: str, request_id: str) -> str:
    """An approval's key in the app, which is twelve hex characters, for the terminal's own id."""
    return hashlib.sha256(f"{session_id}:{request_id}".encode()).hexdigest()[:12]


def _text(value: Any, limit: int) -> str:
    return value[:limit] if isinstance(value, str) else ""


class MirrorDesk:
    """Every mirrored session of this server, and the links that carry them."""

    def __init__(self, manager: SessionManager, hub: DeviceHub) -> None:
        self.manager = manager
        self.hub = hub
        self.db = manager.db
        self._by_session: dict[str, Mirror] = {}
        self._opening = asyncio.Lock()
        """Two windows of one terminal opening the same new session would otherwise both create it."""
        self.grace_seconds = GRACE_SECONDS

    async def load(self) -> None:
        for row in await self.db.fetchall("SELECT * FROM mirrored_sessions"):
            self._by_session[str(row["session_id"])] = Mirror(
                session_id=str(row["session_id"]), device_id=str(row["device_id"]), client_session=str(row["client_session"]), cwd=str(row["cwd"]),
                segments=[[str(key), int(seq)] for key, seq in json.loads(row["segments"] or "[]")], state=json.loads(row["state"] or "{}"),
            )

    # -- what the rest of the host asks ----------------------------------------------------------

    def holds(self, session_id: str) -> bool:
        return session_id in self._by_session

    def any(self) -> bool:
        return bool(self._by_session)

    def of(self, session_id: str) -> Mirror:
        found = self._by_session.get(session_id)
        if found is None:
            raise KeyError(session_id)
        return found

    def owned_by(self, device_id: str, session_id: str) -> bool:
        found = self._by_session.get(session_id)
        return found is not None and found.device_id == device_id

    def homes(self, session_ids: Sequence[str]) -> dict[str, Mirror]:
        return {sid: self._by_session[sid] for sid in session_ids if sid in self._by_session}

    def count_of(self, device_id: str) -> int:
        return sum(1 for mirror in self._by_session.values() if mirror.device_id == device_id)

    def overlay(self, session_id: str) -> dict[str, Any]:
        """The session view's fields that describe the terminal rather than this server: the model that
        answers there, how full its context is, what it spent. Empty for every other session."""
        mirror = self._by_session.get(session_id)
        if mirror is None:
            return {}
        state = mirror.state
        usage = state.get("usage") if isinstance(state.get("usage"), dict) else {}
        label = str(state.get("model_label") or state.get("model") or "")
        return {
            "model": label,
            "effective_model": label,
            "fallback": None,
            "workspace": mirror.cwd,
            "workspace_name": PureWindowsPath(mirror.cwd).name,
            "env": "remote",
            "branch": None,
            "repository": None,
            "mirror": {
                "state": mirror.presence,
                "resume": mirror.client_session,
                "model": str(state.get("model") or ""),
                "model_label": label,
                "effort": str(state.get("effort") or ""),
                "todos": state.get("todos") or [],
                "usage": usage,
            },
        }

    def row(self, session_id: str) -> dict[str, Any]:
        """The same for a row of the chats' list, which would otherwise name this server's own default
        model and a folder of this server's for a session that has neither."""
        view = self.overlay(session_id)
        return {
            "model": view["model"], "workspace": view["workspace_name"], "workspace_path": view["workspace"], "workspace_own": False, "env": view["env"],
        } if view else {}

    def context(self, session_id: str, context: dict[str, Any]) -> dict[str, Any]:
        mirror = self._by_session.get(session_id)
        if mirror is None:
            return context
        usage = mirror.state.get("usage") if isinstance(mirror.state.get("usage"), dict) else {}
        return {**context, "tokens": int(usage.get("context") or 0), "window": int(usage.get("window") or 0), "estimated": False, "output_cap": 0}

    def usage(self, session_id: str, usage: dict[str, Any]) -> dict[str, Any]:
        """What the terminal says its session spent. The host made none of the calls, so its own table has no row."""
        mirror = self._by_session.get(session_id)
        if mirror is None:
            return usage
        told = mirror.state.get("usage") if isinstance(mirror.state.get("usage"), dict) else {}
        return {**usage, "i": int(told.get("input") or 0), "o": int(told.get("output") or 0), "ch": int(told.get("cached") or 0), "usd": float(told.get("cost_usd") or 0)}

    # -- the connection: what the terminal asks and says -----------------------------------------

    async def asked(self, link: DeviceLink, method: str, params: dict[str, Any]) -> Any:
        if method == "mirror.open":
            return await self._open(link, params)
        if method == "mirror.close":
            mirror = self._carried(link, params)
            if mirror is not None:
                async with mirror.lock:
                    await self._offline(mirror)
            return {}
        raise RemoteError(METHOD_NOT_FOUND, "the server takes no such request from a terminal")

    async def told(self, link: DeviceLink, method: str, params: dict[str, Any]) -> None:
        mirror = self._carried(link, params)
        if mirror is None:
            return  # another connection took it over, or it was deleted: this one has been told
        async with mirror.lock:
            if mirror.link is not link:
                return
            if method == "mirror.records":
                await self._records(mirror, params)
            elif method == "mirror.live":
                await self._preview(mirror, params)
            elif method == "mirror.state":
                await self._state(mirror, params)

    def _carried(self, link: DeviceLink, params: dict[str, Any]) -> Mirror | None:
        mirror = self._by_session.get(str(params.get("session_id") or ""))
        return mirror if mirror is not None and mirror.link is link else None

    async def ended(self, link: DeviceLink) -> None:
        """A connection went without saying goodbye: its turn is kept open for a while, since the client
        comes back by itself and the stream then goes on where it stopped."""
        for mirror in list(self._by_session.values()):
            if mirror.link is not link:
                continue
            async with mirror.lock:
                if mirror.link is not link:
                    continue
                mirror.link = None
                if self.manager.shutting_down:
                    continue
                await self._save(mirror)
                self._stop_grace(mirror)
                mirror.grace = asyncio.create_task(self._let_go(mirror), name=f"mirror-grace:{mirror.session_id}")
                await self._changed(mirror)

    async def _let_go(self, mirror: Mirror) -> None:
        await asyncio.sleep(self.grace_seconds)
        async with mirror.lock:
            mirror.grace = None
            if mirror.link is None:
                await self._offline(mirror)

    @staticmethod
    def _stop_grace(mirror: Mirror) -> None:
        if mirror.grace is not None and mirror.grace is not asyncio.current_task():
            mirror.grace.cancel()
        mirror.grace = None

    async def _offline(self, mirror: Mirror) -> None:
        """The terminal is gone, or said goodbye. What it left open is closed, and the stream forgotten."""
        self._stop_grace(mirror)
        link, mirror.link = mirror.link, None
        mirror.stream, mirror.taken, mirror.past = "", 0, None
        await self._close_run(mirror, "interrupted")
        await self._requests(mirror, [], {})
        await self._queue(mirror, [])
        await self._save(mirror)
        if link is not None:
            await self.hub.carry(link, [])
        await self._changed(mirror)

    async def _open(self, link: DeviceLink, params: dict[str, Any]) -> dict[str, Any]:
        client_session = _text(params.get("client_session"), 128)
        stream = _text(params.get("stream"), 64)
        keys = [str(key)[:80] for key in (params.get("segments") or [])[:SEGMENTS_MAX]]
        if not client_session or not stream:
            raise RemoteError(UNSUPPORTED, "mirror.open names the session and a stream")
        if link.hello.capabilities.get("mirror") is not True:
            raise RemoteError(UNSUPPORTED, "this connection did not say it carries a mirror")
        title = " ".join(_text(params.get("title"), 400).split())[:128] or "Terminal"
        cwd = _text(params.get("cwd"), 4096)
        async with self._opening:
            if any(other.link is link and other.client_session != client_session for other in self._by_session.values()):
                raise RemoteError(LIMIT, "a connection carries one mirrored session; close the other first")
            mirror = next((m for m in self._by_session.values() if (m.device_id, m.client_session) == (link.device_id, client_session)), None)
            expected = _text(params.get("session_id"), 64)
            if expected and (mirror is None or mirror.session_id != expected):
                # A reconnect names the conversation it was in. Making a new one here would bring back,
                # by itself, what the operator has just deleted.
                raise RemoteError(NOT_FOUND, "this conversation was deleted in the app")
            if mirror is None:
                mirror = await self._create(link, client_session, title, cwd)
        async with mirror.lock:
            before, mirror.link = mirror.link, link
            if before is not None and before is not link:
                await before.notify("mirror.closed", {"session_id": mirror.session_id, "reason": "replaced"})
                await self.hub.carry(before, [])
            self._stop_grace(mirror)
            mirror.cwd = cwd or mirror.cwd
            answer: dict[str, Any] = {"session_id": mirror.session_id, "path": f"/app/agents/{mirror.session_id}"}
            if mirror.stream == stream:
                answer["after"] = mirror.taken
            else:
                answer["keep"] = await self._restart(mirror, stream, keys)
            await self._save(mirror)
            await self.hub.carry(link, [mirror.session_id])
            await self._changed(mirror)
            return answer

    async def _create(self, link: DeviceLink, client_session: str, title: str, cwd: str) -> Mirror:
        # Telegram never speaks for it: an approval of a mirrored session is as strong as one at the
        # keyboard, and is taken only from the signed-in app.
        state = await self.manager.create_session(title, kind="remote", metadata={METADATA_KEY: True, "telegram_detached": True})
        mirror = Mirror(session_id=state.session.id, device_id=link.device_id, client_session=client_session, cwd=cwd)
        await self.db.execute(
            "INSERT INTO mirrored_sessions(session_id, device_id, client_session, cwd, created_at) VALUES (?, ?, ?, ?, ?)",
            (mirror.session_id, mirror.device_id, client_session, cwd, datetime.now(UTC).isoformat()),
        )
        self._by_session[mirror.session_id] = mirror
        return mirror

    async def _restart(self, mirror: Mirror, stream: str, keys: list[str]) -> int:
        """Begin a new stream: keep the segments both sides have, cut what follows, and say how many stay."""
        await self._close_run(mirror, "interrupted", quiet=True)
        keep = 0
        while keep < min(len(keys), len(mirror.segments)) and keys[keep] == mirror.segments[keep][0]:
            keep += 1
        mirror.segments = mirror.segments[:keep]
        last = int(mirror.segments[-1][1]) if mirror.segments else 0
        await self._cut_after(mirror, last)
        mirror.stream, mirror.taken, mirror.fresh = stream, 0, True
        mirror.past = None
        mirror.sent.clear()
        mirror.left_queue.clear()
        return keep

    async def _cut_after(self, mirror: Mirror, seq: int) -> None:
        row = await self.db.fetchone("SELECT min(seq) first FROM transcript WHERE session_id = ? AND seq > ?", (mirror.session_id, seq))
        first = int(row["first"] or 0) if row else 0
        if not first:
            return
        dropped, through = await self.manager.sessions.truncate_history(mirror.session_id, TENANT, first, [])
        await self._say(mirror, HostEventType.HISTORY_CUT, {"seq": first, "through": through, "dropped": dropped})

    # -- records ----------------------------------------------------------------------------------

    async def _session(self, mirror: Mirror) -> SessionState:
        state = await self.manager.get_state(mirror.session_id)
        if state is None:
            raise RemoteError(NOT_FOUND, "this conversation was deleted in the app")
        return state

    async def _records(self, mirror: Mirror, params: dict[str, Any]) -> None:
        if params.get("stream") != mirror.stream:
            return  # left over from before a rewind opened the next stream
        records = [record for record in params.get("records") or [] if isinstance(record, dict)]
        first = int(params.get("first") or 0)
        if first > mirror.taken + 1:
            # A hole would stay in the transcript for good. Closed instead: the client opens again and is
            # told where this side really is.
            logger.warning("mirror %s: records from %d after %d; the terminal is asked to connect again", mirror.session_id, first, mirror.taken)
            if mirror.link is not None:
                await mirror.link.close(CLOSE_PROTOCOL, "records are missing")
            return
        fresh = records[max(0, mirror.taken + 1 - first):]
        if fresh:
            state = await self._session(mirror)
            if params.get("past"):
                await self._write_past(mirror, state, fresh)
            else:
                for record in fresh:
                    await self._record(mirror, state, record)
            mirror.taken = first + len(records) - 1
        if mirror.link is not None:
            await mirror.link.notify("mirror.ack", {"session_id": mirror.session_id, "stream": mirror.stream, "seq": mirror.taken})

    def _at(self, mirror: Mirror, value: Any) -> datetime:
        """When a record happened, never the same moment twice: a transcript row is known by its role and
        time, and a history read back from disk is often stamped to the second."""
        at = None
        if isinstance(value, str) and value:
            with contextlib.suppress(ValueError):
                at = datetime.fromisoformat(value.replace("Z", "+00:00"))
        at = at.replace(tzinfo=at.tzinfo or UTC).astimezone(UTC) if at is not None else datetime.now(UTC)
        mirror.clock = at if at > mirror.clock else mirror.clock + timedelta(microseconds=1)
        return mirror.clock

    def _stamped(self, mirror: Mirror, messages: list[Message], at: Any) -> list[Message]:
        return [message.model_copy(update={"created_at": self._at(mirror, at)}) for message in messages]

    @staticmethod
    def _feed(run_id: str, mirror: Mirror) -> _Feed:
        return _Feed(run_id, str(mirror.state.get("model_label") or mirror.state.get("model") or ""))

    @staticmethod
    def _deltas(feed: _Feed, record: dict[str, Any]) -> list[NativeDelta]:
        """One content record in the vocabulary a native client's turn is mapped from."""
        kind = record.get("kind")
        if kind == "tool":
            if record.get("parent"):
                return []  # a subagent's own step: the conversation shows the call that started it
            call_id = _text(record.get("id"), 200)
            if not call_id:
                return []
            feed.calls.add(call_id)
            arguments = record.get("input") if isinstance(record.get("input"), dict) else {}
            return [ToolStarted(call_id, _text(record.get("name"), 200) or "tool", arguments, "daedalus")]
        if kind == "result":
            call_id = _text(record.get("id"), 200)
            if call_id not in feed.calls:
                return []
            output, failed = _text(record.get("output"), OUTPUT_MAX), bool(record.get("is_error"))
            metadata: dict[str, Any] = {}
            if diff := _text(record.get("diff"), DIFF_MAX):
                metadata["diff"] = diff
            length = record.get("length")
            if isinstance(length, int) and length > len(output):
                metadata["length"] = length
            feed.results[call_id] = ToolResult(tool_call_id=call_id, content=output, is_error=failed, metadata=metadata)
            return [ToolFinished(call_id, output, failed)]
        return []

    async def _write_past(self, mirror: Mirror, state: SessionState, records: list[dict[str, Any]]) -> None:
        """Turns that ended before the mirror was opened: transcript rows, with no run, event or notice."""
        rows: list[Message] = []

        def flush(at: Any) -> None:
            if mirror.past is not None:
                rows.extend(self._stamped(mirror, mirror.past.mapper.take_messages(), at))

        async def settle(at: Any) -> None:
            if mirror.past is not None:
                mirror.past.mapper.split()
                flush(at)

        async def store() -> None:
            if rows:
                await self.manager.sessions.append_transcript(mirror.session_id, rows)
                rows.clear()

        for record in records:
            kind, at = record.get("kind"), record.get("at")
            if kind in ("text", "tool", "result"):
                if mirror.past is None:
                    mirror.past = self._feed(uuid.uuid4().hex[:12], mirror)
                if kind == "text":
                    block = _text(record.get("id"), 200) or uuid.uuid4().hex
                    mirror.past.mapper.reply(block)
                    mirror.past.mapper.settle(block, "thinking" if record.get("thinking") else "text", _text(record.get("text"), TEXT_MAX))
                else:
                    for delta in self._deltas(mirror.past, record):
                        mirror.past.mapper.feed(delta)
                flush(at)
            elif kind == "user":
                await settle(at)
                mirror.past = None
                rows.append(self._user(mirror, state, record, mirror_run=""))
                mirror.fresh = True
            elif kind == "turn":
                await settle(at)
                if record.get("state") == "ended":
                    mirror.past = None
            elif kind in ("compaction", "notice"):
                row = self._summary(mirror, record) if kind == "compaction" else self._notice(mirror, record)
                if row is not None:
                    await settle(at)
                    rows.append(row)
            elif kind == "mark":
                await settle(at)
                await store()
                await self._mark(mirror, str(record.get("key") or ""))
        await store()
        await self.manager.announce_transcript(mirror.session_id)

    async def _record(self, mirror: Mirror, state: SessionState, record: dict[str, Any]) -> None:
        kind = record.get("kind")
        if kind == "turn":
            if record.get("state") == "started":
                await self._run(mirror, state)
            elif record.get("state") == "ended":
                await self._close_run(mirror, str(record.get("outcome") or "completed"), error=_text(record.get("error"), 2000))
            return
        if kind == "mark":
            if mirror.run is not None:
                await self._emit(mirror, state, mirror.run.feed.mapper.split())
            await self._mark(mirror, str(record.get("key") or ""))
            return
        if kind == "notice":
            if (row := self._notice(mirror, record)) is not None:
                await self.manager.note_in_chat(mirror.session_id, row)
            return
        if kind == "compaction":
            await self._compaction(mirror, state, record)
            return
        run = await self._run(mirror, state)
        if kind == "user":
            # What the turn said before these words is a step of its own, written above them.
            await self._emit(mirror, state, run.feed.mapper.split())
            message = self._user(mirror, state, record, mirror_run=run.run_id)
            mirror.fresh = True
            await self.manager.sessions.append_transcript(mirror.session_id, [message])
            for done in message.metadata.get("daedalus.client_message_ids") or []:
                mirror.sent.add(done)
                mirror.left_queue.discard(done)
            await self.manager.announce_transcript(mirror.session_id)
        elif kind == "text":
            words = _text(record.get("text"), TEXT_MAX)
            if not record.get("thinking") and words.strip():
                run.words = words
            block = _text(record.get("id"), 200) or uuid.uuid4().hex
            await self._emit(mirror, state, [*run.feed.mapper.reply(block), *run.feed.mapper.settle(block, "thinking" if record.get("thinking") else "text", words)])
        else:
            for delta in self._deltas(run.feed, record):
                await self._emit(mirror, state, run.feed.mapper.feed(delta))

    def _user(self, mirror: Mirror, state: SessionState, record: dict[str, Any], *, mirror_run: str) -> Message:
        metadata: dict[str, Any] = {"daedalus.origin": "operator"}
        if mirror_run:
            metadata["daedalus.run_id"] = mirror_run
        ident = _text(record.get("id"), 128)
        if record.get("origin") == "app":
            if ident:
                metadata["daedalus.client_message_ids"] = [ident]
        else:
            metadata[VIA_KEY] = "terminal"
        shown = [entry for file_id in (record.get("files") or [])[:IMAGES_MAX] if (entry := self.entry(state, str(file_id))) is not None]
        if shown:
            metadata[ATTACHMENTS_KEY] = shown
        elif isinstance(record.get("images"), int) and record["images"] > 0:
            metadata["daedalus.mirror_images"] = record["images"]
        return Message(role=MessageRole.user, content_blocks=[TextBlock(text=_text(record.get("text"), TEXT_MAX))], metadata=metadata, created_at=self._at(mirror, record.get("at")))

    def _notice(self, mirror: Mirror, record: dict[str, Any]) -> Message | None:
        text = _text(record.get("text"), 4000).strip()
        if not text:
            return None
        level = record.get("level") if record.get("level") in ("info", "warning", "error") else "info"
        return Message(role=MessageRole.system, content_blocks=[TextBlock(text=text)], metadata={NOTICE_KEY: {"level": level, "text": text}}, created_at=self._at(mirror, record.get("at")))

    def _summary(self, mirror: Mirror, record: dict[str, Any]) -> Message | None:
        text = _text(record.get("summary"), TEXT_MAX).strip()
        if record.get("running") or not text:
            return None
        return Message(
            role=MessageRole.user, content_blocks=[TextBlock(text=text)], created_at=self._at(mirror, record.get("at")),
            metadata={COMPACTION_SUMMARY_METADATA_KEY: True, "daedalus.compaction": {"reason": "manual", "at": datetime.now(UTC).isoformat()}},
        )

    async def _compaction(self, mirror: Mirror, state: SessionState, record: dict[str, Any]) -> None:
        state.compacting = {"reason": "client", "phase": "summary"} if record.get("running") else None
        mapper = mirror.run.feed.mapper if mirror.run is not None else self._feed(state.run_id or "", mirror).mapper
        delta: NativeDelta = CompactionStarted() if record.get("running") else CompactionCompleted()
        if mirror.run is not None:
            await self._emit(mirror, state, mapper.split())
        for event in mapper.feed(delta):
            await self.manager._dispatch_event(state, event)  # noqa: SLF001 — its own events, the way the core's go out
        if (row := self._summary(mirror, record)) is not None:
            await self.manager.note_in_chat(mirror.session_id, row)
        await self.manager._publish_status(state)  # noqa: SLF001

    async def _mark(self, mirror: Mirror, key: str) -> None:
        if not key:
            return
        _lowest, newest = await self.manager.sessions.transcript_bounds(mirror.session_id)
        if mirror.fresh or not mirror.segments:
            mirror.segments.append([key[:80], newest])
            mirror.fresh = False
        else:
            # The same segment, grown: a turn ended, and then a command ran without a message before it.
            mirror.segments[-1] = [key[:80], newest]
        await self._save(mirror)

    async def _preview(self, mirror: Mirror, params: dict[str, Any]) -> None:
        run = mirror.run
        text, offset = params.get("text"), params.get("offset")
        block = _text(params.get("id"), 200)
        if run is None or not block or not isinstance(text, str) or not isinstance(offset, int) or offset < 0:
            return
        have = run.feed.mapper.written(block)
        if offset > have or offset + len(text) <= have or have + len(text) > TEXT_MAX:
            return  # a piece went missing, or it is an old one: the whole block follows as a record
        delta = ThinkingDelta(block, text[have - offset:]) if params.get("thinking") else TextDelta(block, text[have - offset:])
        await self._emit(mirror, await self._session(mirror), [*run.feed.mapper.reply(block), *run.feed.mapper.feed(delta)])

    async def _emit(self, mirror: Mirror, state: SessionState, events: list[Any]) -> None:
        run = mirror.run
        for event in events:
            await self.manager._dispatch_event(state, event)  # noqa: SLF001 — the run's events go out the way the core's do
        if run is not None and (fresh := run.feed.mapper.take_messages()):
            # The transcript alone: the working history is what a model here would read, and none will.
            await self.manager.sessions.append_transcript(mirror.session_id, self._stamped(mirror, fresh, None))

    # -- the terminal's turn as a run --------------------------------------------------------------

    async def _run(self, mirror: Mirror, state: SessionState) -> _Live:
        if mirror.run is not None:
            return mirror.run
        manager = self.manager
        run_id = uuid.uuid4().hex[:12]
        run = mirror.run = _Live(run_id, self._feed(run_id, mirror), asyncio.get_running_loop().create_future())
        await manager.runs.create(Run(id=run_id, tenant_id=TENANT, session_id=mirror.session_id, status=RunStatus.running))
        state.run_id = run_id
        state.run_origin = "operator"
        state.run_active_since = time.monotonic()
        state.last_error_kind = state.last_error_message = state.last_error_reason = ""
        state.last_error_permanent = False
        state.run_outcome = state.run_cause = state.last_compaction = None
        await manager._publish(state, "run.started", {"run_id": run_id, "origin": "operator", "title": state.session.title})  # noqa: SLF001
        # A task that only waits: it is what the rest of the host knows a running session by.
        state.task = asyncio.create_task(self._hold(run), name=f"run:{run_id}")
        await manager._publish_status(state, "running")  # noqa: SLF001
        return run

    @staticmethod
    async def _hold(run: _Live) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await run.done

    async def _close_run(self, mirror: Mirror, outcome: str, *, error: str = "", quiet: bool = False) -> None:
        """The turn ended there, so the run ends here. ``quiet`` for one that is about to be sent again."""
        run = mirror.run
        if run is None:
            return
        manager = self.manager
        state = await self._session(mirror)
        status = {"completed": "completed", "interrupted": "cancelled", "failed": "failed"}.get(outcome, "completed")
        ending: NativeDelta = Failed(error or "the turn failed in the terminal") if status == "failed" else TurnEnded("cancelled" if status == "cancelled" else "end_turn")
        await self._emit(mirror, state, run.feed.mapper.feed(ending))
        mirror.run = None
        state.compacting = None
        if status == "failed":
            state.last_error_kind, state.last_error_message = "terminal", error
        run.done.set_result(None)
        if state.task is not None:
            await asyncio.gather(state.task, return_exceptions=True)
        await manager.runs.update_status(run.run_id, TENANT, {"completed": RunStatus.completed, "failed": RunStatus.error}.get(status, RunStatus.cancelled))
        await manager._announce_settled(state, run.run_id, status, housekeeping=False)  # noqa: SLF001
        for key in [key for key, (kind, _ident) in mirror.requests.items() if kind == "question"]:
            await manager.retire_native_question(state, key)
            mirror.requests.pop(key, None)
        if not quiet:
            await manager._close_without_answer(state, run.run_id, status)  # noqa: SLF001
            payload = manager._finished_payload(state, run.run_id, status, time.monotonic() - state.run_active_since)  # noqa: SLF001
            if run.words:
                payload["summary"] = " ".join(run.words.split())[:200]
            await manager._publish(state, "run.finished", payload)  # noqa: SLF001
            if status != "cancelled" and not payload["watched"]:
                await manager._mark_unread(state, run.run_id)  # noqa: SLF001
        await manager._publish_status(state, "failed" if status == "failed" else "idle")  # noqa: SLF001
        if mirror.left_queue:
            # They left the queue and no message came of them: taken back at the keyboard.
            gone, mirror.left_queue = mirror.left_queue, set()
            await self._tell_queue(mirror, "withdrawn", sorted(gone))
        with contextlib.suppress(Exception):
            manager.events.close_run(run.run_id)
            await manager.events.trim(run.run_id, TENANT, max_len=manager.config.ops.events_keep_per_run)
        await self._save(mirror)

    # -- the terminal's state ----------------------------------------------------------------------

    async def _state(self, mirror: Mirror, params: dict[str, Any]) -> None:
        state = await self._session(mirror)
        was = mirror.state
        usage = params.get("usage") if isinstance(params.get("usage"), dict) else {}
        todos = [
            {"text": _text(item.get("text"), 500), "status": item.get("status") if item.get("status") in ("active", "done") else "pending"}
            for item in (params.get("todos") or [])[:100] if isinstance(item, dict) and item.get("text")
        ]
        mirror.state = {
            "model": _text(params.get("model"), 200), "model_label": _text(params.get("model_label"), 200), "effort": _text(params.get("effort"), 40),
            "usage": {key: value for key in ("input", "output", "cached", "context", "window", "cost_usd") if isinstance(value := usage.get(key), int | float)},
            "todos": todos,
        }
        title = " ".join(_text(params.get("title"), 400).split())[:128]
        renamed = bool(title) and title != state.session.title
        if renamed:
            await self.manager.rename_session(mirror.session_id, title)
        closed = {str(item.get("id")): item for item in params.get("answered") or [] if isinstance(item, dict)}
        await self._requests(mirror, [item for item in params.get("pending") or [] if isinstance(item, dict)], closed)
        await self._queue(mirror, [item for item in params.get("queue") or [] if isinstance(item, dict)])
        if renamed or any(was.get(key) != mirror.state.get(key) for key in ("model", "model_label", "effort", "todos")):
            await self._save(mirror)
            await self._changed(mirror)

    async def _requests(self, mirror: Mirror, pending: list[dict[str, Any]], closed: dict[str, dict[str, Any]]) -> None:
        """Open the cards of what the terminal waits for, and close those of what it no longer does."""
        manager = self.manager
        state = await self._session(mirror)
        open_now = {request_key(mirror.session_id, str(item["id"])): item for item in pending if item.get("id")}
        held = dict(state.metadata.get("policy_pending") or {})
        changed = False
        for key, (kind, ident) in list(mirror.requests.items()):
            if key in open_now:
                continue
            del mirror.requests[key]
            how = closed.get(ident) or {}
            via = "app" if how.get("via") == "app" else "terminal"
            if kind == "question":
                if state.pending is not None and state.pending.tool_call_id == key:
                    state.pending = None
                    await manager._publish(state, "ask.answered", {"request_id": key, "request_ref": f"ask:{mirror.session_id}:{key}", "via": via if how else "stopped"})  # noqa: SLF001
                continue
            held.pop(key, None)
            changed = True
            decision = {"allow": "allow", "similar": "allow", "deny": "deny"}.get(str(how.get("decision") or ""), "expired")
            self._keep_pending(state, held)
            await manager._publish(state, "permission.resolved", {"request_id": key, "request_ref": f"policy:{mirror.session_id}:{key}", "decision": decision, "via": via})  # noqa: SLF001
        for key, item in open_now.items():
            if key in mirror.requests:
                continue
            if item.get("kind") == "question":
                if state.pending is None:
                    mirror.requests[key] = ("question", str(item["id"]))
                    await self._ask(mirror, state, key, item)
                continue  # a second question waits here for the first; the next state opens it
            mirror.requests[key] = ("approval", str(item["id"]))
            entry: dict[str, Any] = {"tool": _text(item.get("tool"), 200), "text": manager.redactor.redact(_text(item.get("text"), 4000)), "at": _text(item.get("at"), 40) or datetime.now(UTC).isoformat()}
            if similar := _text(item.get("similar"), 300):
                entry["similar"] = {"label": similar}
            if diff := _text(item.get("diff"), DIFF_MAX):
                entry["diff"] = diff
            held[key] = entry
            changed = True
            self._keep_pending(state, held)
            await manager._publish(state, "permission.pending", {  # noqa: SLF001
                "request_id": key, "request_ref": f"policy:{mirror.session_id}:{key}", "kind": "policy", "title": state.session.title,
                "tool": entry["tool"], "text": entry["text"],
                # Answered in the app and never from a lock screen: the Allow runs on the person's own machine.
                "risk": "elevated", "quick": False, "telegram": False, "routed_to": "operator",
            })
        if changed:
            await manager.sessions.update_metadata(mirror.session_id, state.session.metadata)

    @staticmethod
    def _keep_pending(state: SessionState, held: dict[str, Any]) -> None:
        for meta in (state.metadata, state.session.metadata):
            meta["policy_pending"] = dict(held)

    async def _ask(self, mirror: Mirror, state: SessionState, key: str, item: dict[str, Any]) -> None:
        questions = [
            {
                "question": _text(one.get("text"), 4000), "header": _text(one.get("header"), 80), "multiSelect": bool(one.get("multi")),
                "allow_custom": one.get("custom") is not False,
                "options": [{"label": _text(option.get("label"), 400), "description": _text(option.get("description"), 2000)} for option in one.get("options") or [] if isinstance(option, dict)],
            }
            for one in item.get("items") or [] if isinstance(one, dict)
        ]
        # No row in ``pending_questions``: that table is what a restarted process takes a run up again
        # from, and this one is the terminal's. It says so again when it connects.
        state.pending = PendingQuestion(session_id=mirror.session_id, run_id=state.run_id or "", tool_call_id=key, kind="question", payload={"questions": questions})
        await self.manager._publish(state, "ask.pending", self.manager._ask_payload(state, state.pending))  # noqa: SLF001

    async def _queue(self, mirror: Mirror, items: list[dict[str, Any]]) -> None:
        now = {_text(item.get("id"), 128): _text(item.get("text"), TEXT_MAX) for item in items if item.get("id")}
        if now == mirror.queued:
            return
        gone = set(mirror.queued) - set(now)
        mirror.queued = now
        mirror.left_queue |= gone - mirror.sent
        await self._tell_queue(mirror, "consumed" if gone else "queued")

    async def _tell_queue(self, mirror: Mirror, reason: str, withdrawn: Sequence[str] = ()) -> None:
        payload: dict[str, Any] = {"session_id": mirror.session_id, "reason": reason, "count": len(mirror.queued), "queued": self.cards(mirror.session_id)}
        if withdrawn:
            payload["withdrawn"] = list(withdrawn)
        await self._say(mirror, HostEventType.STEER_CHANGED, payload)

    async def _say(self, mirror: Mirror, kind: HostEventType, payload: dict[str, Any]) -> None:
        """A host event on the session's own stream, for the windows that have it open."""
        run_id = mirror.run.run_id if mirror.run is not None else ""
        await self.manager._notify_sinks(mirror.session_id, HostEvent(type=kind, run_id=run_id, payload=payload))  # noqa: SLF001

    async def _changed(self, mirror: Mirror) -> None:
        """Every window reads the session's link, model and plan again."""
        await self.manager._publish(await self._session(mirror), "session.mirror", {"online": mirror.online})  # noqa: SLF001

    def cards(self, session_id: str) -> list[dict[str, Any]]:
        return [{"id": ident, "kind": "follow_up", "text": text[:400], "queued_at": None, **({"truncated": True} if len(text) > 400 else {})} for ident, text in self.of(session_id).queued.items()]

    async def _save(self, mirror: Mirror) -> None:
        await self.db.execute(
            "UPDATE mirrored_sessions SET cwd = ?, segments = ?, state = ? WHERE session_id = ?",
            (mirror.cwd, json.dumps(mirror.segments, separators=(",", ":")), json.dumps(mirror.state, ensure_ascii=False, separators=(",", ":")), mirror.session_id),
        )

    # -- from the app to the terminal ---------------------------------------------------------------

    async def ask(self, session_id: str, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """One request of the app's to the terminal. :class:`MirrorRefused` when it is away or says no."""
        mirror = self.of(session_id)
        link = mirror.link
        if link is None or not link.connected:
            raise MirrorRefused("mirror_offline", OFFLINE)
        try:
            answer = await link.request(f"mirror:{uuid.uuid4().hex[:12]}", method, {"session_id": session_id, **(params or {})}, timeout=REQUEST_SECONDS)
        except LinkLost:
            raise MirrorRefused("mirror_offline", OFFLINE) from None
        except TimeoutError:
            raise MirrorRefused("mirror_offline", "the terminal did not answer in time; try again") from None
        except RemoteError as exc:
            raise MirrorRefused("mirror_gone" if exc.code == NOT_FOUND else "mirror_refused", exc.message) from None
        return answer if isinstance(answer, dict) else {}

    async def interrupt(self, session_id: str) -> bool:
        """Stop the terminal's turn. Open to whatever may stop a run here: ending one is never the risk."""
        with contextlib.suppress(MirrorRefused):
            await self.ask(session_id, "mirror.interrupt")
            return True
        return False

    def request_of(self, session_id: str, key: str) -> str:
        """The terminal's id of an open approval or question."""
        found = self.of(session_id).requests.get(key.strip().lower())
        if found is None:
            raise MirrorRefused("mirror_gone", "this was already answered in the terminal")
        return found[1]

    # -- images -------------------------------------------------------------------------------------

    def _inbox(self, state: SessionState) -> Path:
        return self.manager.inbox_of(state)

    def file(self, state: SessionState, file_id: str) -> Path | None:
        if not FILE_ID.fullmatch(file_id):
            return None
        return next(iter(sorted(self._inbox(state).glob(f"{file_id}__*"))), None)

    def entry(self, state: SessionState, file_id: str) -> dict[str, Any] | None:
        path = self.file(state, file_id)
        if path is None:
            return None
        name = path.name.split("__", 1)[1]
        return inbox_entry(name, path.name, mimetypes.guess_type(name)[0] or "application/octet-stream", path.stat().st_size)

    def keep_file(self, state: SessionState, file_id: str, name: str, data: bytes) -> dict[str, Any]:
        """Store an image of the conversation; the same id again replaces nothing."""
        if not FILE_ID.fullmatch(file_id):
            raise ValueError("a file id is 8 to 64 letters, digits, dashes or underscores")
        safe = re.sub(r"[^\w.()\- ]", "_", PureWindowsPath(name or "").name).strip(" .")[-80:] or "image.png"
        if not (mimetypes.guess_type(safe)[0] or "").startswith("image/"):
            raise ValueError("only an image can be attached to a conversation that runs in a terminal")
        if len(data) > IMAGE_MAX_BYTES:
            raise ValueError(f"an image is at most {IMAGE_MAX_BYTES >> 20} MB")
        if self.file(state, file_id) is None:
            inbox = self._inbox(state)
            inbox.mkdir(parents=True, exist_ok=True)
            (inbox / f"{file_id}__{safe}").write_bytes(data)
        found = self.entry(state, file_id)
        assert found is not None
        return found

    # -- the end ------------------------------------------------------------------------------------

    async def deleted(self, session_id: str) -> None:
        """The operator deleted the conversation: the mirror ends, and the terminal keeps its session."""
        mirror = self._by_session.pop(session_id, None)
        if mirror is None:
            return
        self._stop_grace(mirror)
        if mirror.run is not None and not mirror.run.done.done():
            mirror.run.done.set_result(None)
        link, mirror.link = mirror.link, None
        if link is not None:
            await link.notify("mirror.closed", {"session_id": session_id, "reason": "deleted"})
            await self.hub.carry(link, [])

    async def close(self) -> None:
        for mirror in self._by_session.values():
            self._stop_grace(mirror)


__all__ = ["ELSEWHERE", "IMAGES_MAX", "IMAGE_MAX_BYTES", "METADATA_KEY", "NOTICE_KEY", "OFFLINE", "VIA_KEY", "Mirror", "MirrorDesk", "MirrorRefused", "request_key"]
