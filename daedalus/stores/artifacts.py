"""Artifacts: typed, versioned sets of files that belong to a chat or a project.

Every write is a whole new version, made atomically under the database lock, and every version is
kept: a version is a small JSON map of paths to hashes, and the bytes behind it are stored once in
``artifact_blobs`` however many versions and artifacts share them.

Two writers, the agent through its tools and the operator through the app, write the same artifact
without seeing each other. The conflict rule is per file. A write names the version it was based on;
for every path it touches, the file's hash in the live version is compared with its hash in that base
(absent counts as a value). If any differ, somebody changed that very file meanwhile and the whole
write is refused, naming those files. Otherwise the write goes on top of the **live** version, not the
base, so an agent rewriting ``Main.html`` and the operator nudging ``canvas.json`` both land. A write
that changes nothing makes no version.

An artifact is put in the trash by a delete and dropped for good a day later, when the bytes no
version or asset names any more are collected as well.
"""

from __future__ import annotations

import hashlib
import json
import logging
import mimetypes
import re
import secrets
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import aiosqlite

from daedalus.artifacts import types as artifact_types
from daedalus.artifacts.types import TypeRuleError
from daedalus.stores.database import Database
from daedalus.stores.notes import NotFound as NoSuchChat
from daedalus.stores.notes import Scope, scopes_for_session

logger = logging.getLogger(__name__)

ID_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"
ID_LENGTH = 12
TITLE_MAX = 160
PATH_MAX = 200
FILES_MAX = 512
FILE_MAX_BYTES = 16 * 1024 * 1024
ARTIFACT_MAX_BYTES = 256 * 1024 * 1024
ASSET_NAME_MAX = 200
LIST_LIMIT = 500
TRASH_HOURS = 24
EVENT_PATHS_MAX = 64
"""The paths an ``artifact.changed`` event names; a write of hundreds of files names the first ones
and the view reads the version anyway."""
AUTHORS = ("agent", "operator")
RUNTIME_NAMES = ("support.js",)
"""Names the door answers with the runtime shipped with Daedalus, in every folder. A file of the
artifact under such a name would hide the runtime the editor depends on, so none may be written."""
BLOB_PREFIX = "_blob"

_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")
CONTENT_TYPES = {
    ".html": "text/html", ".htm": "text/html", ".css": "text/css", ".js": "text/javascript", ".mjs": "text/javascript",
    ".json": "application/json", ".svg": "image/svg+xml", ".md": "text/markdown", ".txt": "text/plain", ".csv": "text/csv",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp", ".avif": "image/avif",
    ".ico": "image/x-icon", ".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf", ".otf": "font/otf",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mp3": "audio/mpeg", ".wav": "audio/wav", ".pdf": "application/pdf",
}
"""The types the door and the API answer with, fixed here rather than read from the system's MIME
table, which differs between a container and a laptop (``.js`` is ``application/javascript`` on one)."""

Publish = Callable[..., Awaitable[Any]]


class ArtifactError(ValueError):
    """A request the artifact cannot take, in words the agent and the operator can act on."""


class TooLarge(ArtifactError):
    pass


class NotFound(KeyError):
    pass


class Conflict(Exception):
    """Files the write touches were changed by someone else after its base version."""

    def __init__(self, live_version: int, files: list[str]) -> None:
        super().__init__(f"changed since your version: {', '.join(files)}")
        self.live_version = live_version
        self.files = files


class EditFailed(Exception):
    """An edit's ``old`` text was not found once in the file at the moment it was applied."""

    def __init__(self, index: int, reason: str) -> None:
        super().__init__(f"edit {index}: {reason}")
        self.index = index
        self.reason = reason


@dataclass
class Written:
    """What a write left: the live version afterwards, whether it is new, the paths it changed and
    what the type's rules had to say about the result."""

    version: dict[str, Any]
    changed: bool
    paths: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def new_id() -> str:
    return "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LENGTH))


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def content_type(path: str) -> str:
    suffix = "." + path.rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else ""
    return CONTENT_TYPES.get(suffix) or mimetypes.guess_type(path)[0] or "application/octet-stream"


def check_path(path: Any) -> str:
    """A file path inside an artifact, or :class:`ArtifactError`: segments of letters, digits, ``.``,
    ``_`` and ``-`` that do not start with a dot, joined by ``/``. So no ``..``, no hidden file, no
    leading slash, nothing the door or a zip would read as anything but a name."""
    if not isinstance(path, str) or not path:
        raise ArtifactError("a file path is a non-empty string")
    if len(path) > PATH_MAX:
        raise ArtifactError(f"{path[:60]!r}…: a path is at most {PATH_MAX} characters")
    parts = path.split("/")
    if not all(_SEGMENT.fullmatch(part) for part in parts):
        raise ArtifactError(f"{path!r}: a path is names of letters, digits, . _ - joined by /, none starting with a dot")
    if parts[0] == BLOB_PREFIX:
        raise ArtifactError(f"{path!r}: _blob/ is where uploaded assets are served; pick another folder")
    if parts[-1] in RUNTIME_NAMES:
        raise ArtifactError(f"{path!r}: support.js is the runtime Daedalus serves in every folder; name your own script differently")
    return path


def _title(title: Any) -> str:
    cleaned = " ".join(str(title or "").split())
    if not 1 <= len(cleaned) <= TITLE_MAX:
        raise ArtifactError(f"a title needs 1 to {TITLE_MAX} characters")
    return cleaned


def _author(author: str) -> str:
    if author not in AUTHORS:
        raise ArtifactError("an artifact is written by the agent or the operator")
    return author


def link_of(artifact_id: str) -> str:
    return f"/app/artifacts/{artifact_id}"


SHARE_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,64}")


def share_path(token: str) -> str:
    """The public address of a shared artifact, on the app's own host."""
    return f"/share/{token}/"


ARTIFACT_COLUMNS = "id,type,title,session_id,project_id,version,created_at,updated_at,deleted_at"
READ_COLUMNS = ARTIFACT_COLUMNS + ",EXISTS(SELECT 1 FROM artifact_shares s WHERE s.artifact_id=artifacts.id AND s.revoked_at IS NULL) AS shared"
"""What a read of an artifact selects: its columns, and whether a public link to it is in force."""
SHARE_TOKEN_BYTES = 32
"""A share token's randomness: 43 url-safe characters, the whole credential of a public link."""


def _artifact(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "type": row["type"],
        "title": row["title"],
        "session_id": row["session_id"],
        "project_id": row["project_id"],
        "version": int(row["version"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "link": link_of(row["id"]),
        "shared": bool(row["shared"]) if "shared" in row.keys() else False,
    }


def _scope_of(row: Any) -> Scope:
    return Scope("chat", str(row["session_id"])) if row["session_id"] else Scope("project", str(row["project_id"]))


def _files(files_json: str) -> dict[str, dict[str, Any]]:
    return dict(json.loads(files_json or "{}"))


def _version(row: Any, *, with_files: bool = True) -> dict[str, Any]:
    found: dict[str, Any] = {
        "n": int(row["n"]),
        "author": row["author"],
        "label": row["label"],
        "session_id": row["session_id"],
        "created_at": row["created_at"],
    }
    if with_files:
        files = _files(row["files_json"])
        found["files"] = [{"path": path, **files[path]} for path in sorted(files)]
    return found


def _empty_version(artifact: Mapping[str, Any]) -> dict[str, Any]:
    """Version 0: what an artifact is before its first write. It has no row; it is the same for all."""
    return {"n": 0, "author": None, "label": None, "session_id": None, "created_at": artifact["created_at"], "files": []}


class ArtifactStore:
    """Artifacts over the shared database. The API and the agent's tools share one (``store_for``),
    and both announce through the same bus, so an open view sees either writer's change at once."""

    def __init__(self, db: Database, *, publish: Publish | None = None) -> None:
        self.db = db
        self.publish = publish

    async def _announce(self, row: Any, change: str, *, author: str, version: int, paths: list[str] | None = None) -> None:
        if self.publish is None:
            return
        scope = _scope_of(row)
        payload: dict[str, Any] = {
            "id": row["id"], "version": version, "author": author, "paths": (paths or [])[:EVENT_PATHS_MAX],
            "change": change, "scope": scope.kind, "scope_id": scope.id,
            "shared": bool(row["shared"]) if "shared" in row.keys() else False,
        }
        try:
            await self.publish("artifact.changed", payload, **scope.ids())
        except Exception:  # noqa: BLE001 — the write is saved; an open view that missed it reads again on focus
            logger.warning("could not announce an artifact change", exc_info=True)

    # -- scopes ----------------------------------------------------------------------------------------

    async def scopes_of_chat(self, session_id: str) -> tuple[Scope, Scope | None]:
        try:
            chat, project, _ = await scopes_for_session(self.db, session_id)
        except NoSuchChat as exc:
            raise NotFound(session_id) from exc
        return chat, project

    async def _check_scope(self, scope: Scope) -> None:
        if scope.kind not in ("chat", "project"):
            raise ArtifactError("an artifact belongs to a chat or a project")
        table = "sessions" if scope.kind == "chat" else "projects"
        if await self.db.fetchone(f"SELECT 1 FROM {table} WHERE id=?", (scope.id,)) is None:
            raise NotFound(scope.id)

    # -- reading ---------------------------------------------------------------------------------------

    async def list(self, *, session_id: str | None = None, project_id: str | None = None) -> list[dict[str, Any]]:
        """Newest first: a chat's artifacts with its project's, one project's, or everything."""
        if session_id:
            chat, project = await self.scopes_of_chat(session_id)
            scopes = [chat, *([project] if project else [])]
            clauses = " OR ".join(f"{scope.column}=?" for scope in scopes)
            params: tuple[Any, ...] = tuple(scope.id for scope in scopes)
            where = f"({clauses}) AND deleted_at IS NULL"
        elif project_id:
            if await self.db.fetchone("SELECT 1 FROM projects WHERE id=?", (project_id,)) is None:
                raise NotFound(project_id)
            where, params = "project_id=? AND deleted_at IS NULL", (project_id,)
        else:
            where, params = "deleted_at IS NULL", ()
        rows = await self.db.fetchall(f"SELECT {READ_COLUMNS} FROM artifacts WHERE {where} ORDER BY updated_at DESC, created_at DESC LIMIT ?", (*params, LIST_LIMIT))
        return [_artifact(row) for row in rows]

    async def get(self, artifact_id: str) -> dict[str, Any] | None:
        row = await self.db.fetchone(f"SELECT {READ_COLUMNS} FROM artifacts WHERE id=? AND deleted_at IS NULL", (artifact_id,))
        return _artifact(row) if row else None

    async def require(self, artifact_id: str) -> dict[str, Any]:
        found = await self.get(artifact_id)
        if found is None:
            raise NotFound(artifact_id)
        return found

    async def version(self, artifact_id: str, n: int | None = None) -> dict[str, Any]:
        """Version ``n`` with its files, the live one when ``n`` is None. :class:`NotFound` when the
        artifact or that version does not exist."""
        artifact = await self.require(artifact_id)
        n = artifact["version"] if n is None else n
        if n == 0:
            return _empty_version(artifact)
        row = await self.db.fetchone("SELECT n,files_json,author,session_id,label,created_at FROM artifact_versions WHERE artifact_id=? AND n=?", (artifact_id, n))
        if row is None:
            raise NotFound(f"{artifact_id} version {n}")
        return _version(row)

    async def versions(self, artifact_id: str) -> list[dict[str, Any]]:
        await self.require(artifact_id)
        rows = await self.db.fetchall("SELECT n,author,session_id,label,created_at FROM artifact_versions WHERE artifact_id=? ORDER BY n DESC", (artifact_id,))
        return [_version(row, with_files=False) for row in rows]

    async def read(self, artifact_id: str, path: str, n: int | None = None) -> tuple[bytes, str] | None:
        """The bytes and content type of one file of version ``n`` (live when None), or None."""
        found = await self.version(artifact_id, n)
        entry = next((file for file in found["files"] if file["path"] == path), None)
        if entry is None:
            return None
        blob = await self.db.fetchone("SELECT data FROM artifact_blobs WHERE sha256=?", (entry["sha256"],))
        if blob is None:
            logger.error("artifact %s names a blob that is gone: %s", artifact_id, entry["sha256"])
            return None
        return bytes(blob["data"]), str(entry["content_type"])

    # -- the artifact itself ---------------------------------------------------------------------------

    async def create(self, kind: str, title: str, scope: Scope, *, author: str = "operator") -> dict[str, Any]:
        if kind not in artifact_types.TYPES:
            raise ArtifactError(f"type is one of {', '.join(artifact_types.TYPES)}")
        title, author = _title(title), _author(author)
        await self._check_scope(scope)
        await self.purge()
        at = now()
        async with self.db.transaction() as conn:
            for _ in range(5):
                artifact_id = new_id()
                if await (await conn.execute("SELECT 1 FROM artifacts WHERE id=?", (artifact_id,))).fetchone() is None:
                    break
            ids = scope.ids()
            await conn.execute(
                f"INSERT INTO artifacts({ARTIFACT_COLUMNS}) VALUES(?,?,?,?,?,0,?,?,NULL)",
                (artifact_id, kind, title, ids["session_id"], ids["project_id"], at, at),
            )
            row = await (await conn.execute(f"SELECT {READ_COLUMNS} FROM artifacts WHERE id=?", (artifact_id,))).fetchone()
        await self._announce(row, "created", author=author, version=0)
        return _artifact(row)

    async def rename(self, artifact_id: str, title: str, *, author: str = "operator") -> dict[str, Any]:
        title, author = _title(title), _author(author)
        async with self.db.transaction() as conn:
            row = await (await conn.execute(f"SELECT {READ_COLUMNS} FROM artifacts WHERE id=? AND deleted_at IS NULL", (artifact_id,))).fetchone()
            if row is None:
                raise NotFound(artifact_id)
            if row["title"] != title:
                await conn.execute("UPDATE artifacts SET title=?,updated_at=? WHERE id=?", (title, now(), artifact_id))
            row = await (await conn.execute(f"SELECT {READ_COLUMNS} FROM artifacts WHERE id=?", (artifact_id,))).fetchone()
        await self._announce(row, "renamed", author=author, version=int(row["version"]))
        return _artifact(row)

    async def delete(self, artifact_id: str, *, author: str = "operator") -> None:
        """Into the trash; :meth:`purge` drops it for good a day later."""
        async with self.db.transaction() as conn:
            row = await (await conn.execute(f"SELECT {READ_COLUMNS} FROM artifacts WHERE id=? AND deleted_at IS NULL", (artifact_id,))).fetchone()
            if row is None:
                raise NotFound(artifact_id)
            await conn.execute("UPDATE artifacts SET deleted_at=? WHERE id=?", (now(), artifact_id))
        await self._announce(row, "deleted", author=_author(author), version=int(row["version"]))
        await self.purge()

    async def purge(self, *, before: str | None = None) -> None:
        """Drop the artifacts in the trash for longer than a day, then every blob nothing names: no
        version of any artifact and no asset. A chat or project deleted with its artifacts (the
        cascade) leaves its blobs to this too."""
        cutoff = before or (datetime.now(UTC) - timedelta(hours=TRASH_HOURS)).isoformat(timespec="milliseconds")
        async with self.db.transaction() as conn:
            await conn.execute("DELETE FROM artifacts WHERE deleted_at IS NOT NULL AND deleted_at < ?", (cutoff,))
            await collect(conn)

    # -- writing ---------------------------------------------------------------------------------------

    async def publish_files(
        self, artifact_id: str, base_version: int, files: Mapping[str, bytes | None], *, author: str,
        session_id: str | None = None, label: str | None = None,
    ) -> Written:
        """Apply ``files`` (a path to its new bytes, or None to remove it) on top of the live version,
        refused with :class:`Conflict` when a file it touches changed since ``base_version``."""
        author = _author(author)
        if len(files) > FILES_MAX:
            raise ArtifactError(f"a write puts at most {FILES_MAX} files")
        patch = {check_path(path): data for path, data in files.items()}
        for path, data in patch.items():
            if data is not None and len(data) > FILE_MAX_BYTES:
                raise TooLarge(f"{path} is {len(data)} bytes; a file is at most {FILE_MAX_BYTES // (1024 * 1024)} MiB")
        label = _label(label)
        async with self.db.transaction() as conn:
            row, live, base = await self._base(conn, artifact_id, base_version)
            touched = sorted(path for path in patch if _hash(live, path) != _hash(base, path))
            if touched:
                raise Conflict(int(row["version"]), touched)
            result = dict(live)
            blobs: dict[str, bytes] = {}
            for path, data in patch.items():
                if data is None:
                    result.pop(path, None)
                    continue
                sha = digest(data)
                blobs[sha] = data
                result[path] = {"sha256": sha, "size": len(data), "content_type": content_type(path)}
            put = {path: data for path, data in patch.items() if data is not None and _hash(result, path) != _hash(live, path)}
            written = await self._commit(conn, row, live, result, blobs, put, author=author, session_id=session_id, label=label)
        await self._announced(row, written)
        return written

    async def edit(
        self, artifact_id: str, base_version: int, path: str, edits: list[Mapping[str, Any]], *, author: str,
        session_id: str | None = None, label: str | None = None,
    ) -> Written:
        """Replace text in one file: each ``old`` must occur exactly once in the text as the edits
        before it left it, or the whole edit is refused with :class:`EditFailed`."""
        author = _author(author)
        path = check_path(path)
        if not edits:
            raise ArtifactError("give at least one edit: {old, new}")
        label = _label(label)
        async with self.db.transaction() as conn:
            row, live, base = await self._base(conn, artifact_id, base_version)
            if _hash(live, path) != _hash(base, path):
                raise Conflict(int(row["version"]), [path])
            if path not in live:
                raise NotFound(f"{artifact_id}/{path}")
            blob = await (await conn.execute("SELECT data FROM artifact_blobs WHERE sha256=?", (live[path]["sha256"],))).fetchone()
            try:
                text = bytes(blob["data"]).decode("utf-8")
            except UnicodeDecodeError:
                raise ArtifactError(f"{path} is not UTF-8 text; write it whole instead") from None
            for index, edit in enumerate(edits):
                old, new = edit.get("old"), edit.get("new")
                if not isinstance(old, str) or not isinstance(new, str):
                    raise ArtifactError(f"edit {index}: old and new are both text")
                # Found from one character past the first match, not by count(): "aa" in "aaa" is two
                # places an edit could mean, and count() sees one. An empty old matches everywhere.
                at = text.find(old) if old else 0
                if at < 0:
                    raise EditFailed(index, "not_found")
                if not old or text.find(old, at + 1) >= 0:
                    raise EditFailed(index, "ambiguous")
                text = text[:at] + new + text[at + len(old):]
            data = text.encode("utf-8")
            if len(data) > FILE_MAX_BYTES:
                raise TooLarge(f"{path} would be {len(data)} bytes; a file is at most {FILE_MAX_BYTES // (1024 * 1024)} MiB")
            sha = digest(data)
            result = {**live, path: {"sha256": sha, "size": len(data), "content_type": content_type(path)}}
            written = await self._commit(conn, row, live, result, {sha: data}, {path: data}, author=author, session_id=session_id, label=label)
        await self._announced(row, written)
        return written

    async def restore(self, artifact_id: str, n: int, *, author: str = "operator", session_id: str | None = None) -> Written:
        """A new version whose files are those of version ``n``. Nothing is rewound: the restore is
        itself a version, so restoring the wrong one is undone by restoring the one before."""
        author = _author(author)
        async with self.db.transaction() as conn:
            row = await (await conn.execute(f"SELECT {READ_COLUMNS} FROM artifacts WHERE id=? AND deleted_at IS NULL", (artifact_id,))).fetchone()
            if row is None:
                raise NotFound(artifact_id)
            live = await _files_of(conn, artifact_id, int(row["version"]))
            if n == 0:
                target: dict[str, dict[str, Any]] = {}
            else:
                found = await (await conn.execute("SELECT files_json FROM artifact_versions WHERE artifact_id=? AND n=?", (artifact_id, n))).fetchone()
                if found is None:
                    raise NotFound(f"{artifact_id} version {n}")
                target = _files(found["files_json"])
            # The type's rules are not asked: the files were a version once, and a restore that a newer
            # rule refused would leave the operator no way back to their own work.
            written = await self._commit(conn, row, live, target, {}, None, author=author, session_id=session_id, label=f"restored version {n}")
        await self._announced(row, written)
        return written

    async def _base(self, conn: aiosqlite.Connection, artifact_id: str, base_version: int) -> tuple[Any, dict[str, Any], dict[str, Any]]:
        row = await (await conn.execute(f"SELECT {READ_COLUMNS} FROM artifacts WHERE id=? AND deleted_at IS NULL", (artifact_id,))).fetchone()
        if row is None:
            raise NotFound(artifact_id)
        live_version = int(row["version"])
        if not isinstance(base_version, int) or isinstance(base_version, bool) or not 0 <= base_version <= live_version:
            raise ArtifactError(f"base_version {base_version} is not a version of this artifact (the live one is {live_version})")
        live = await _files_of(conn, artifact_id, live_version)
        base = live if base_version == live_version else await _files_of(conn, artifact_id, base_version)
        return row, live, base

    async def _commit(
        self, conn: aiosqlite.Connection, row: Any, live: dict[str, Any], result: dict[str, Any], blobs: dict[str, bytes],
        put: dict[str, bytes] | None, *, author: str, session_id: str | None, label: str | None,
    ) -> Written:
        """Write ``result`` as the next version inside the caller's transaction, or nothing when it is
        the live file set already. ``put`` is the bytes of the files the write put, for the type's
        rules; None skips the rules."""
        artifact_id, live_version = str(row["id"]), int(row["version"])
        paths = sorted(path for path in {*live, *result} if _hash(live, path) != _hash(result, path))
        if not paths:
            return Written(await _version_in(conn, row), False)
        if len(result) > FILES_MAX:
            raise ArtifactError(f"a version holds at most {FILES_MAX} files")
        total = sum(int(entry["size"]) for entry in result.values()) + await _asset_bytes(conn, artifact_id)
        if total > ARTIFACT_MAX_BYTES:
            raise TooLarge(f"the artifact would hold {total} bytes; an artifact is at most {ARTIFACT_MAX_BYTES // (1024 * 1024)} MiB with its assets")
        try:
            warnings = artifact_types.check(str(row["type"]), set(result), {path: data for path, data in put.items() if path in paths}) if put is not None else []
        except TypeRuleError as exc:
            raise ArtifactError(str(exc)) from None
        named = {entry["sha256"] for entry in result.values()}
        for sha, data in blobs.items():
            if sha in named:
                await conn.execute("INSERT OR IGNORE INTO artifact_blobs(sha256,data,size) VALUES(?,?,?)", (sha, data, len(data)))
        at, n = now(), live_version + 1
        await conn.execute(
            "INSERT INTO artifact_versions(artifact_id,n,files_json,author,session_id,label,created_at) VALUES(?,?,?,?,?,?,?)",
            (artifact_id, n, json.dumps(result, sort_keys=True, separators=(",", ":")), author, session_id, label, at),
        )
        await conn.execute("UPDATE artifacts SET version=?,updated_at=? WHERE id=?", (n, at, artifact_id))
        version = {"n": n, "author": author, "label": label, "session_id": session_id, "created_at": at, "files": [{"path": path, **result[path]} for path in sorted(result)]}
        return Written(version, True, paths, warnings)

    async def _announced(self, row: Any, written: Written) -> None:
        """Tell open views, once the write is committed: an announcement from inside the transaction
        would send them to read a version that a failed commit never made."""
        if written.changed:
            await self._announce(row, "updated", author=str(written.version["author"]), version=int(written.version["n"]), paths=written.paths)

    # -- public links ----------------------------------------------------------------------------------

    async def share(self, artifact_id: str, version: int | None = None) -> dict[str, Any]:
        """The artifact's public link, made when it has none; ``version`` pins it to that version, None
        lets it follow the live one. Changing what an existing link shows keeps its token: the operator
        may already have sent the address."""
        if version is not None and (isinstance(version, bool) or not isinstance(version, int) or version < 1):
            raise ArtifactError("a shared version is a version number from 1, or null to follow the live version")
        async with self.db.transaction() as conn:
            row = await (await conn.execute(f"SELECT {READ_COLUMNS} FROM artifacts WHERE id=? AND deleted_at IS NULL", (artifact_id,))).fetchone()
            if row is None:
                raise NotFound(artifact_id)
            if version is not None and version > int(row["version"]):
                raise ArtifactError(f"version {version} is not a version of this artifact (the live one is {row['version']})")
            found = await (await conn.execute("SELECT token FROM artifact_shares WHERE artifact_id=? AND revoked_at IS NULL", (artifact_id,))).fetchone()
            if found is None:
                token = secrets.token_urlsafe(SHARE_TOKEN_BYTES)
                await conn.execute("INSERT INTO artifact_shares(token,artifact_id,version,created_at) VALUES(?,?,?,?)", (token, artifact_id, version, now()))
            else:
                token = str(found["token"])
                await conn.execute("UPDATE artifact_shares SET version=? WHERE token=?", (version, token))
            row = await (await conn.execute(f"SELECT {READ_COLUMNS} FROM artifacts WHERE id=?", (artifact_id,))).fetchone()
        await self._announce(row, "shared", author="operator", version=int(row["version"]))
        return await self.shared_link(artifact_id) or {}

    async def shared_link(self, artifact_id: str) -> dict[str, Any] | None:
        """The link in force, ``{token, url_path, version, created_at}``, or None."""
        await self.require(artifact_id)
        row = await self.db.fetchone("SELECT token,version,created_at FROM artifact_shares WHERE artifact_id=? AND revoked_at IS NULL", (artifact_id,))
        if row is None:
            return None
        return {"token": row["token"], "url_path": share_path(str(row["token"])), "version": row["version"], "created_at": row["created_at"]}

    async def revoke_share(self, artifact_id: str) -> bool:
        """End the link in force; True when there was one. Its address answers nothing from now on."""
        async with self.db.transaction() as conn:
            row = await (await conn.execute(f"SELECT {READ_COLUMNS} FROM artifacts WHERE id=? AND deleted_at IS NULL", (artifact_id,))).fetchone()
            if row is None:
                raise NotFound(artifact_id)
            cursor = await conn.execute("UPDATE artifact_shares SET revoked_at=? WHERE artifact_id=? AND revoked_at IS NULL", (now(), artifact_id))
            revoked = cursor.rowcount > 0
            row = await (await conn.execute(f"SELECT {READ_COLUMNS} FROM artifacts WHERE id=?", (artifact_id,))).fetchone()
        if revoked:
            await self._announce(row, "unshared", author="operator", version=int(row["version"]))
        return revoked

    async def by_share(self, token: str) -> tuple[dict[str, Any], int, bool] | None:
        """The artifact a public link shows, the version it shows now and whether that version is pinned
        (rather than the live one), or None for a token that is
        unknown, revoked, or names an artifact in the trash. A link that follows the live version of an
        artifact with no version yet shows nothing."""
        if not isinstance(token, str) or not SHARE_TOKEN.fullmatch(token):
            return None
        row = await self.db.fetchone(
            f"SELECT {', '.join('a.' + column for column in ARTIFACT_COLUMNS.split(','))}, 1 AS shared, s.version AS shared_version"
            " FROM artifact_shares s JOIN artifacts a ON a.id=s.artifact_id WHERE s.token=? AND s.revoked_at IS NULL AND a.deleted_at IS NULL",
            (token,),
        )
        if row is None:
            return None
        pinned = row["shared_version"] is not None
        version = int(row["shared_version"]) if pinned else int(row["version"])
        if version < 1:
            return None
        return _artifact(row), version, pinned

    # -- assets ----------------------------------------------------------------------------------------

    async def add_asset(self, artifact_id: str, data: bytes, name: str, mime: str | None = None) -> dict[str, Any]:
        """Keep an uploaded picture or font beside the artifact, outside every version: it is served
        at ``_blob/<id>`` for as long as the artifact lives, whatever version is shown."""
        if not data:
            raise ArtifactError("the file is empty")
        if len(data) > FILE_MAX_BYTES:
            raise TooLarge(f"an asset is at most {FILE_MAX_BYTES // (1024 * 1024)} MiB")
        name = (name or "asset").replace("\\", "/").rsplit("/", 1)[-1][:ASSET_NAME_MAX] or "asset"
        mime = (mime or "").split(";")[0].strip().lower()
        if not mime or mime == "application/octet-stream":
            mime = content_type(name)
        sha, asset_id, at = digest(data), new_id(), now()
        async with self.db.transaction() as conn:
            row = await (await conn.execute(f"SELECT {READ_COLUMNS} FROM artifacts WHERE id=? AND deleted_at IS NULL", (artifact_id,))).fetchone()
            if row is None:
                raise NotFound(artifact_id)
            live = await _files_of(conn, artifact_id, int(row["version"]))
            if sum(int(entry["size"]) for entry in live.values()) + await _asset_bytes(conn, artifact_id) + len(data) > ARTIFACT_MAX_BYTES:
                raise TooLarge(f"an artifact is at most {ARTIFACT_MAX_BYTES // (1024 * 1024)} MiB with its assets")
            await conn.execute("INSERT OR IGNORE INTO artifact_blobs(sha256,data,size) VALUES(?,?,?)", (sha, data, len(data)))
            await conn.execute(
                "INSERT INTO artifact_assets(id,artifact_id,sha256,content_type,name,created_at) VALUES(?,?,?,?,?,?)",
                (asset_id, artifact_id, sha, mime, name, at),
            )
        return {"id": asset_id, "url": f"{BLOB_PREFIX}/{asset_id}", "content_type": mime, "name": name, "size": len(data)}

    async def asset(self, artifact_id: str, asset_id: str) -> tuple[bytes, str] | None:
        row = await self.db.fetchone(
            "SELECT b.data,a.content_type FROM artifact_assets a JOIN artifact_blobs b ON b.sha256=a.sha256 WHERE a.artifact_id=? AND a.id=?",
            (artifact_id, asset_id),
        )
        return (bytes(row["data"]), str(row["content_type"])) if row else None

    async def assets(self, artifact_id: str) -> list[dict[str, Any]]:
        rows = await self.db.fetchall(
            "SELECT a.id,a.name,a.content_type,a.created_at,b.size FROM artifact_assets a JOIN artifact_blobs b ON b.sha256=a.sha256 WHERE a.artifact_id=? ORDER BY a.created_at",
            (artifact_id,),
        )
        return [{**dict(row), "url": f"{BLOB_PREFIX}/{row['id']}"} for row in rows]


def _label(label: str | None) -> str | None:
    if label is None:
        return None
    cleaned = " ".join(str(label).split())[:TITLE_MAX]
    return cleaned or None


def _hash(files: Mapping[str, Any], path: str) -> str | None:
    entry = files.get(path)
    return str(entry["sha256"]) if entry else None


async def _files_of(conn: aiosqlite.Connection, artifact_id: str, n: int) -> dict[str, Any]:
    if n == 0:
        return {}
    row = await (await conn.execute("SELECT files_json FROM artifact_versions WHERE artifact_id=? AND n=?", (artifact_id, n))).fetchone()
    if row is None:
        raise NotFound(f"{artifact_id} version {n}")
    return _files(row["files_json"])


async def _version_in(conn: aiosqlite.Connection, row: Any) -> dict[str, Any]:
    n = int(row["version"])
    if n == 0:
        return _empty_version(row)
    found = await (await conn.execute("SELECT n,files_json,author,session_id,label,created_at FROM artifact_versions WHERE artifact_id=? AND n=?", (row["id"], n))).fetchone()
    return _version(found)


async def _asset_bytes(conn: aiosqlite.Connection, artifact_id: str) -> int:
    row = await (await conn.execute(
        "SELECT COALESCE(SUM(b.size),0) AS n FROM artifact_assets a JOIN artifact_blobs b ON b.sha256=a.sha256 WHERE a.artifact_id=?", (artifact_id,),
    )).fetchone()
    return int(row["n"])


async def collect(conn: aiosqlite.Connection) -> None:
    """Drop every blob no version and no asset names, inside the caller's transaction."""
    await conn.execute(
        "DELETE FROM artifact_blobs WHERE sha256 NOT IN ("
        " SELECT json_extract(f.value,'$.sha256') FROM artifact_versions v, json_each(v.files_json) f"
        " UNION SELECT sha256 FROM artifact_assets)"
    )


HOOK = "artifacts"


def store_for(manager: Any) -> ArtifactStore:
    """The one store over the manager's database and bus, made on first use."""
    found = manager.service_hooks.get(HOOK)
    if isinstance(found, ArtifactStore):
        return found
    bus = getattr(manager, "bus", None)
    store = ArtifactStore(manager.db, publish=bus.publish if bus is not None else None)
    manager.service_hooks[HOOK] = store
    return store


__all__ = [
    "ArtifactError",
    "ArtifactStore",
    "Conflict",
    "EditFailed",
    "NotFound",
    "TooLarge",
    "Written",
    "check_path",
    "content_type",
    "link_of",
    "store_for",
]
