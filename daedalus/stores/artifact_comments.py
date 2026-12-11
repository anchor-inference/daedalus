"""Comment threads on artifacts: the operator pins a thread to an element, a word, a point on a board or
the artifact as a whole, and the operator and the agent write in it.

A thread's anchor is kept exactly as the app gave it, with the version it was made on. An element
address names a node of that version's source (``daedalus.artifacts.addresses``); after newer versions
it may name another node or none, and the app then draws the thread as a free pin at its point. The
host never moves an anchor: it cannot tell what an edit meant to do to an element.

Status is ``open`` or ``resolved``. An operator's reply to a resolved thread opens it again, since a
reply there means it is not settled; the agent resolves only when it says so (``resolve``).

Every change is announced as ``artifact.comments`` so an open view redraws the pins at once.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from daedalus.artifacts import addresses
from daedalus.stores.artifacts import AUTHORS, ArtifactError, NotFound, check_path, new_id, now
from daedalus.stores.database import Database
from daedalus.stores.notes import Scope

logger = logging.getLogger(__name__)

TEXT_MAX = 8000
WORDS_MAX = 1000
THREADS_MAX = 500
"""Threads one artifact holds; past it the operator resolves and deletes, or the list stops being read."""
MESSAGES_MAX = 200
COORDINATE_MAX = 1_000_000.0
STATUSES = ("open", "resolved")
ANCHOR_KEYS = frozenset({"file", "address", "words", "x", "y", "version"})

Publish = Callable[..., Awaitable[Any]]


def check_anchor(anchor: Mapping[str, Any] | None, live_version: int) -> dict[str, Any]:
    """The anchor as it will be kept, or :class:`ArtifactError`. Every part is optional; an empty one
    pins the thread to the artifact as a whole. ``x`` and ``y`` come together: fractions of the element's
    box when there is an address, canvas coordinates when there is none. ``version`` defaults to the
    live one and cannot be newer than it."""
    anchor = dict(anchor or {})
    unknown = set(anchor) - ANCHOR_KEYS
    if unknown:
        raise ArtifactError(f"an anchor has file, address, words, x, y and version; not {', '.join(sorted(unknown))}")
    kept: dict[str, Any] = {}
    address = anchor.get("address")
    if address is not None:
        parsed = addresses.parse(address)
        if parsed is None:
            raise ArtifactError("the address is not of the form <file>#<tid>:<path> or canvas.json#<element id>")
        kept["address"] = address
        kept["file"] = parsed.file
    file = anchor.get("file")
    if file is not None:
        file = check_path(file)
        if "file" in kept and kept["file"] != file:
            raise ArtifactError("the anchor's file is not the file its address names")
        kept["file"] = file
    words = anchor.get("words")
    if words is not None:
        if not isinstance(words, str) or len(words) > WORDS_MAX:
            raise ArtifactError(f"the anchor's words are text of at most {WORDS_MAX} characters")
        if words.strip():
            kept["words"] = words
    x, y = anchor.get("x"), anchor.get("y")
    if (x is None) != (y is None):
        raise ArtifactError("an anchor's point has both x and y")
    if x is not None:
        for value in (x, y):
            if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or abs(value) > COORDINATE_MAX:
                raise ArtifactError("an anchor's x and y are finite numbers")
        if "address" in kept and not (0 <= x <= 1 and 0 <= y <= 1):
            raise ArtifactError("with an address, x and y are fractions of the element's box, from 0 to 1")
        kept["x"], kept["y"] = float(x), float(y)
    version = anchor.get("version", live_version)
    if isinstance(version, bool) or not isinstance(version, int) or not 0 <= version <= live_version:
        raise ArtifactError(f"the anchor's version is one the artifact has had, 0 to {live_version}")
    kept["version"] = version
    return kept


def check_text(text: Any) -> str:
    if not isinstance(text, str) or not text.strip():
        raise ArtifactError("a comment needs some text")
    if len(text) > TEXT_MAX:
        raise ArtifactError(f"a comment is at most {TEXT_MAX} characters")
    return text.strip()


def _message(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"], "author": row["author"], "text": row["text"], "created_at": row["created_at"],
        "sent_to_agent": bool(row["sent_to_agent"]), "session_id": row["session_id"],
    }


def _thread(row: Any, messages: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": row["id"], "artifact_id": row["artifact_id"], "anchor": json.loads(row["anchor_json"]), "status": row["status"],
        "created_at": row["created_at"], "updated_at": row["updated_at"], "messages": messages,
    }


class CommentStore:
    """The threads of every artifact, over the shared database. The API and the agent's tools share one
    (``comments_for``) and announce through the same bus."""

    def __init__(self, db: Database, *, publish: Publish | None = None) -> None:
        self.db = db
        self.publish = publish

    async def _artifact(self, artifact_id: str) -> Any:
        row = await self.db.fetchone("SELECT id,session_id,project_id,version FROM artifacts WHERE id=? AND deleted_at IS NULL", (artifact_id,))
        if row is None:
            raise NotFound(artifact_id)
        return row

    async def _announce(self, artifact: Any, thread_id: str, change: str, author: str) -> None:
        if self.publish is None:
            return
        scope = Scope("chat", str(artifact["session_id"])) if artifact["session_id"] else Scope("project", str(artifact["project_id"]))
        payload = {"id": artifact["id"], "thread_id": thread_id, "change": change, "author": author, "scope": scope.kind, "scope_id": scope.id}
        try:
            await self.publish("artifact.comments", payload, **scope.ids())
        except Exception:  # noqa: BLE001 — the comment is saved; an open view reads the list again on focus
            logger.warning("could not announce an artifact comment", exc_info=True)

    # -- reading ---------------------------------------------------------------------------------------

    async def threads(self, artifact_id: str, status: str | None = None) -> list[dict[str, Any]]:
        """Every thread of the artifact with its messages, oldest thread first; ``status`` keeps one kind."""
        await self._artifact(artifact_id)
        if status is not None and status not in STATUSES:
            raise ArtifactError("status is open or resolved")
        where, params = ("artifact_id=? AND status=?", (artifact_id, status)) if status else ("artifact_id=?", (artifact_id,))
        # Two threads opened within one tick of the clock share created_at; the random id put them in
        # any order, so the tie goes to the order they were written in, as the messages' does.
        rows = await self.db.fetchall(f"SELECT * FROM artifact_threads WHERE {where} ORDER BY created_at, rowid", params)
        if not rows:
            return []
        marks = ",".join("?" for _ in rows)
        found: dict[str, list[dict[str, Any]]] = {row["id"]: [] for row in rows}
        for message in await self.db.fetchall(
            f"SELECT * FROM artifact_comments WHERE thread_id IN ({marks}) ORDER BY created_at, rowid", tuple(row["id"] for row in rows),
        ):
            found[message["thread_id"]].append(_message(message))
        return [_thread(row, found[row["id"]]) for row in rows]

    async def thread(self, artifact_id: str, thread_id: str) -> dict[str, Any]:
        await self._artifact(artifact_id)
        row = await self.db.fetchone("SELECT * FROM artifact_threads WHERE id=? AND artifact_id=?", (thread_id, artifact_id))
        if row is None:
            raise NotFound(f"{artifact_id} thread {thread_id}")
        messages = await self.db.fetchall("SELECT * FROM artifact_comments WHERE thread_id=? ORDER BY created_at, rowid", (thread_id,))
        return _thread(row, [_message(message) for message in messages])

    # -- writing ---------------------------------------------------------------------------------------

    async def open_thread(
        self, artifact_id: str, anchor: Mapping[str, Any] | None, text: str, *, author: str = "operator", session_id: str | None = None,
    ) -> dict[str, Any]:
        """A new thread with its first message."""
        if author not in AUTHORS:
            raise ArtifactError("a comment is written by the agent or the operator")
        text = check_text(text)
        artifact = await self._artifact(artifact_id)
        kept = check_anchor(anchor, int(artifact["version"]))
        thread_id, at = new_id(), now()
        async with self.db.transaction() as conn:
            count = await (await conn.execute("SELECT COUNT(*) AS n FROM artifact_threads WHERE artifact_id=?", (artifact_id,))).fetchone()
            if int(count["n"]) >= THREADS_MAX:
                raise ArtifactError(f"an artifact holds at most {THREADS_MAX} threads; delete resolved ones first")
            await conn.execute(
                "INSERT INTO artifact_threads(id,artifact_id,anchor_json,status,created_at,updated_at) VALUES(?,?,?,'open',?,?)",
                (thread_id, artifact_id, json.dumps(kept, ensure_ascii=False, separators=(",", ":")), at, at),
            )
            await conn.execute(
                "INSERT INTO artifact_comments(id,thread_id,author,text,sent_to_agent,session_id,created_at) VALUES(?,?,?,?,0,?,?)",
                (new_id(), thread_id, author, text, session_id, at),
            )
        await self._announce(artifact, thread_id, "created", author)
        return await self.thread(artifact_id, thread_id)

    async def reply(
        self, artifact_id: str, thread_id: str, text: str, *, author: str, session_id: str | None = None, resolve: bool = False,
    ) -> dict[str, Any]:
        """A message at the end of the thread. The operator's opens a resolved thread again; ``resolve``
        closes it with the message (the agent's "done")."""
        if author not in AUTHORS:
            raise ArtifactError("a comment is written by the agent or the operator")
        text = check_text(text)
        artifact = await self._artifact(artifact_id)
        at = now()
        async with self.db.transaction() as conn:
            row = await (await conn.execute("SELECT status FROM artifact_threads WHERE id=? AND artifact_id=?", (thread_id, artifact_id))).fetchone()
            if row is None:
                raise NotFound(f"{artifact_id} thread {thread_id}")
            count = await (await conn.execute("SELECT COUNT(*) AS n FROM artifact_comments WHERE thread_id=?", (thread_id,))).fetchone()
            if int(count["n"]) >= MESSAGES_MAX:
                raise ArtifactError(f"a thread holds at most {MESSAGES_MAX} messages; start a new one")
            status = "resolved" if resolve else ("open" if author == "operator" else row["status"])
            await conn.execute(
                "INSERT INTO artifact_comments(id,thread_id,author,text,sent_to_agent,session_id,created_at) VALUES(?,?,?,?,0,?,?)",
                (new_id(), thread_id, author, text, session_id, at),
            )
            await conn.execute("UPDATE artifact_threads SET status=?,updated_at=? WHERE id=?", (status, at, thread_id))
        await self._announce(artifact, thread_id, "resolved" if resolve and row["status"] != "resolved" else "replied", author)
        return await self.thread(artifact_id, thread_id)

    async def set_status(self, artifact_id: str, thread_id: str, status: str, *, author: str = "operator") -> dict[str, Any]:
        if status not in STATUSES:
            raise ArtifactError("status is open or resolved")
        artifact = await self._artifact(artifact_id)
        async with self.db.transaction() as conn:
            row = await (await conn.execute("SELECT status FROM artifact_threads WHERE id=? AND artifact_id=?", (thread_id, artifact_id))).fetchone()
            if row is None:
                raise NotFound(f"{artifact_id} thread {thread_id}")
            changed = row["status"] != status
            if changed:
                await conn.execute("UPDATE artifact_threads SET status=?,updated_at=? WHERE id=?", (status, now(), thread_id))
        if changed:
            await self._announce(artifact, thread_id, "resolved" if status == "resolved" else "reopened", author)
        return await self.thread(artifact_id, thread_id)

    async def delete(self, artifact_id: str, thread_id: str, *, author: str = "operator") -> None:
        artifact = await self._artifact(artifact_id)
        async with self.db.transaction() as conn:
            cursor = await conn.execute("DELETE FROM artifact_threads WHERE id=? AND artifact_id=?", (thread_id, artifact_id))
            if not cursor.rowcount:
                raise NotFound(f"{artifact_id} thread {thread_id}")
        await self._announce(artifact, thread_id, "deleted", author)

    async def mark_sent(self, artifact_id: str, thread_id: str, message_id: str, session_id: str) -> dict[str, Any]:
        """The message went into ``session_id`` as a message to the agent."""
        artifact = await self._artifact(artifact_id)
        await self.db.execute(
            "UPDATE artifact_comments SET sent_to_agent=1,session_id=? WHERE id=? AND thread_id IN (SELECT id FROM artifact_threads WHERE artifact_id=?)",
            (session_id, message_id, artifact_id),
        )
        await self._announce(artifact, thread_id, "sent", "operator")
        return await self.thread(artifact_id, thread_id)


HOOK = "artifact_comments"


def comments_for(manager: Any) -> CommentStore:
    """The one store over the manager's database and bus, made on first use."""
    found = manager.service_hooks.get(HOOK)
    if isinstance(found, CommentStore):
        return found
    bus = getattr(manager, "bus", None)
    store = CommentStore(manager.db, publish=bus.publish if bus is not None else None)
    manager.service_hooks[HOOK] = store
    return store


__all__ = ["CommentStore", "check_anchor", "check_text", "comments_for"]
