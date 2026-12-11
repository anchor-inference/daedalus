"""The old canvases, and then the whiteboards they first became, as design artifacts; once, by two migrations.

**Canvases to designs** (the first migration). Each canvas becomes a ``design`` artifact in the same chat
or project, with its title, its creation and last change times and its board as ``canvas.json``
(:func:`daedalus.artifacts.canvas.from_board`). Its revisions come along as versions, oldest first,
because they are small and the operator's way back through a board was its history: revision numbers are
not kept (the canvas counted every save, its history kept some), so version ``n`` is the ``n``-th
revision kept. A board whose current document differs from its last revision ends with one more version
holding it.

What the canvas had and an artifact has not:

- the owner chat (where the canvas's comment bar wrote) goes; an artifact's comments choose their chat;
- a public link (``share_token``) goes: artifacts have no public link, and the old ``/app/d/<token>``
  address answers nothing from now on;
- the server-drawn preview pictures and the per-item clocks go: the canvas is drawn by the app, and
  its edits are merged from the file itself (``daedalus.artifacts.canvas.merge``).

A canvas attachment (``files/<id>/<name>`` on a file node, the pictures and scenes the Excalidraw
conversion left) becomes an asset of the design: a picture is drawn as an image element, anything else
as a box linking to it. Attachments no node of any kept revision names are dropped.

A live frame (a file node with ``daedalus.frame``, a workspace page shown on the board) becomes a page
artifact of its own in the same scope, built from the frame's still copy when there is one, else from
the files under the frame's folder if they are still there, and the node becomes an embed of it. A frame
with neither stays a box naming the page's path. The origins the operator allowed frames to load go with
the tables: an artifact runs under its own fixed policy.

``artifact_canvas_links`` keeps which artifact each canvas became. Old chat messages carry
``/app/canvas/<id>`` links, and the app turns such a link into the artifact's by asking this table:
that one redirect is the only thing kept for the old addresses. Notes, which the operator edits, have
those links rewritten in place.

**Whiteboards to designs** (the second). That first migration once made ``whiteboard`` artifacts, one
``board.json`` each, drawn by a board viewer of their own; the design canvas now draws everything a
board held. Every version of every whiteboard has its ``board.json`` converted and written as
``canvas.json`` in its place, so the history stays whole, and the artifact becomes a design. Every
design's ``canvas.json`` of version 1, in every version, is rewritten as version 2 (its notes become
elements). The blobs nothing names any more go.
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
from pathlib import Path
from typing import Any

import aiosqlite

from daedalus.artifacts.canvas import INDEX, CanvasError, encode, from_board, upgrade
from daedalus.artifacts.canvas import check as check_canvas

logger = logging.getLogger(__name__)

LINKS_SQL = """
CREATE TABLE IF NOT EXISTS artifact_canvas_links (
    canvas_id TEXT PRIMARY KEY,
    artifact_id TEXT NOT NULL REFERENCES artifacts(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS artifact_canvas_links_by_artifact ON artifact_canvas_links(artifact_id);
"""

CANVAS_TABLES = ("canvas_origins", "canvas_snapshots", "canvas_frames", "canvas_files", "canvas_revisions", "canvases")
"""Dropped in this order, children before the table they name."""
FRAME_KEY = "canvas_frame_key"
ATTACHMENT = re.compile(r"^files/([A-Za-z0-9_-]+)/(.+)$")
PAGE_FILES_MAX = 512
PAGE_BYTES_MAX = 64 * 1024 * 1024
"""What a frame's folder may bring into its page artifact. A folder bigger than this was a workspace
the frame happened to sit in, not a page, and its frame stays a file card."""


def _rows_of(rows: list[Any]) -> list[dict[str, Any]]:
    return [dict(row) for row in rows]


async def _tables(conn: aiosqlite.Connection) -> set[str]:
    return {row[0] for row in await (await conn.execute("SELECT name FROM sqlite_master WHERE type='table'")).fetchall()}


class _Writer:
    """Rows of new artifacts inside the migration's transaction, written as ``ArtifactStore`` writes
    them: blobs by hash, each version the whole file set as sorted JSON."""

    def __init__(self, conn: aiosqlite.Connection) -> None:
        from daedalus.stores import artifacts  # Lazy: the store imports the database module.

        self.conn = conn
        self.store = artifacts
        self.counts = {"designs": 0, "versions": 0, "assets": 0, "frames": 0, "pages": 0, "links_in_notes": 0}

    async def fresh_id(self) -> str:
        while True:
            candidate = self.store.new_id()
            if await (await self.conn.execute("SELECT 1 FROM artifacts WHERE id=?", (candidate,))).fetchone() is None:
                return candidate

    async def blob(self, data: bytes) -> str:
        sha = self.store.digest(data)
        await self.conn.execute("INSERT OR IGNORE INTO artifact_blobs(sha256,data,size) VALUES(?,?,?)", (sha, data, len(data)))
        return sha

    async def artifact(self, kind: str, title: str, session_id: str | None, project_id: str | None, created_at: str, updated_at: str) -> str:
        artifact_id = await self.fresh_id()
        await self.conn.execute(
            "INSERT INTO artifacts(id,type,title,session_id,project_id,version,created_at,updated_at,deleted_at) VALUES(?,?,?,?,?,0,?,?,NULL)",
            (artifact_id, kind, title, session_id, project_id, created_at, updated_at),
        )
        return artifact_id

    async def version(self, artifact_id: str, n: int, files: dict[str, bytes], *, author: str, session_id: str | None, label: str | None, at: str) -> None:
        entries = {}
        for path, data in files.items():
            entries[path] = {"sha256": await self.blob(data), "size": len(data), "content_type": self.store.content_type(path)}
        await self.conn.execute(
            "INSERT INTO artifact_versions(artifact_id,n,files_json,author,session_id,label,created_at) VALUES(?,?,?,?,?,?,?)",
            (artifact_id, n, json.dumps(entries, sort_keys=True, separators=(",", ":")), author, session_id, label, at),
        )
        await self.conn.execute("UPDATE artifacts SET version=? WHERE id=?", (n, artifact_id))
        self.counts["versions"] += 1


def _frame_of(node: dict[str, Any]) -> dict[str, Any] | None:
    extra = node.get("daedalus")
    frame = extra.get("frame") if isinstance(extra, dict) else None
    return frame if node.get("type") == "file" and isinstance(frame, dict) else None


def _without_frame(node: dict[str, Any]) -> dict[str, Any]:
    plain = dict(node)
    extra = {key: value for key, value in (plain.get("daedalus") or {}).items() if key != "frame"}
    if extra:
        plain["daedalus"] = extra
    else:
        plain.pop("daedalus", None)
    return plain


def _folder_files(root: Path, check_path: Any) -> dict[str, bytes] | None:
    """Every file under ``root`` an artifact can hold, by its path inside it; None when the folder is
    gone, is a link, or is too big to be a page. Links and dot names are passed over, as the frame's
    own door never served them."""
    try:
        if not stat.S_ISDIR(os.lstat(root).st_mode):
            return None
    except OSError:
        return None
    found: dict[str, bytes] = {}
    total = 0
    for folder, names, files in os.walk(root, followlinks=False):
        names[:] = sorted(name for name in names if not name.startswith(".") and not os.path.islink(os.path.join(folder, name)))
        for name in sorted(files):
            full = Path(folder) / name
            relative = full.relative_to(root).as_posix()
            try:
                check_path(relative)
            except ValueError:
                continue
            try:
                if not stat.S_ISREG(os.lstat(full).st_mode):
                    continue
                data = full.read_bytes()
            except OSError:
                continue
            total += len(data)
            if len(found) >= PAGE_FILES_MAX or total > PAGE_BYTES_MAX:
                return None
            found[relative] = data
    return found


async def _frame_page(writer: _Writer, canvas: dict[str, Any], node: dict[str, Any], frame_row: dict[str, Any] | None,
                      snapshot: dict[str, Any] | None) -> str | None:
    """The page artifact a frame becomes, or None when nothing of its page is left."""
    files: dict[str, bytes] | None = None
    if snapshot and snapshot.get("html"):
        files = {"index.html": str(snapshot["html"]).encode("utf-8")}
    elif frame_row is not None:
        files = _folder_files(Path(str(frame_row["root"])), writer.store.check_path)
        entry = str(frame_row["entry"])
        if files is not None and entry not in files:
            files = None
        if files is not None and "index.html" not in files:
            # The viewer opens index.html; the page the frame showed opens there too, and keeps its own
            # name for the links between the folder's pages.
            files["index.html"] = files[entry]
    if not files:
        return None
    title = (str(node.get("file") or "").rsplit("/", 1)[-1] or "Page")[:160]
    page_id = await writer.artifact("page", title, canvas["session_id"], canvas["project_id"], canvas["created_at"], canvas["updated_at"])
    await writer.version(page_id, 1, files, author="agent", session_id=canvas["owner_session_id"], label=None, at=canvas["updated_at"])
    writer.counts["pages"] += 1
    return page_id


def _rewritten(doc: dict[str, Any], assets: dict[str, str], pages: dict[str, str]) -> dict[str, Any]:
    """The canvas document with its attachments named by their assets (``_blob/<id>``) and its frames
    by the page artifacts they became, ready for :func:`daedalus.artifacts.canvas.from_board`."""
    nodes = []
    for node in doc.get("nodes", []):
        if not isinstance(node, dict):
            continue
        attached = ATTACHMENT.match(str(node.get("file") or "")) if node.get("type") == "file" else None
        if _frame_of(node) is not None:
            page = pages.get(str(node.get("id")))
            if page is None:
                node = _without_frame(node)
            else:
                kept = {key: value for key, value in _without_frame(node).items() if key not in ("file", "subpath")}
                node = {**kept, "type": "artifact", "artifact": page}
        elif attached and attached.group(1) in assets:
            node = {**node, "file": f"_blob/{assets[attached.group(1)]}"}
        nodes.append(node)
    return {**doc, "nodes": nodes, "edges": [edge for edge in doc.get("edges", []) if isinstance(edge, dict)]}


def canvas_bytes(board: Any, title: str, assets: dict[str, tuple[str, str]]) -> bytes:
    """A JSON Canvas board as the design's ``canvas.json``. A board the old store let in whose conversion
    the canvas's checks refuse is carried as converted rather than lost: the app draws what it can, and
    the next edit says what is wrong."""
    if not isinstance(board, dict):
        board = {"nodes": [], "edges": []}
    doc = from_board(board, title=title, assets=assets)
    try:
        check_canvas(doc)
    except CanvasError as exc:
        logger.warning("a converted board does not pass the canvas's checks (%s); kept as it was", exc)
    return encode(doc)


async def _convert(writer: _Writer, canvas: dict[str, Any], tables: set[str]) -> None:
    conn = writer.conn
    canvas_id = str(canvas["id"])
    revisions = _rows_of(await (await conn.execute(
        "SELECT version,doc_json,saved_at,source,kind,restored_from FROM canvas_revisions WHERE canvas_id=? ORDER BY version", (canvas_id,),
    )).fetchall()) if "canvas_revisions" in tables else []
    docs = [json.loads(revision["doc_json"]) for revision in revisions]
    current = json.loads(canvas["doc_json"])
    artifact_id = await writer.artifact("design", str(canvas["title"]), canvas["session_id"], canvas["project_id"], canvas["created_at"], canvas["updated_at"])

    # Attachments any kept document names become assets; the rest of the canvas's files go with it.
    named: set[str] = set()
    for doc in (*docs, current):
        for node in doc.get("nodes", []):
            match = ATTACHMENT.match(str(node.get("file") or "")) if isinstance(node, dict) else None
            if match:
                named.add(match.group(1))
    assets: dict[str, str] = {}
    described: dict[str, tuple[str, str]] = {}
    if named and "canvas_files" in tables:
        rows = await (await conn.execute("SELECT id,name,mime,data,created_at FROM canvas_files WHERE canvas_id=? ORDER BY created_at", (canvas_id,))).fetchall()
        for row in rows:
            if row["id"] not in named:
                continue
            asset_id = await writer.fresh_id()
            sha = await writer.blob(bytes(row["data"]))
            await conn.execute(
                "INSERT INTO artifact_assets(id,artifact_id,sha256,content_type,name,created_at) VALUES(?,?,?,?,?,?)",
                (asset_id, artifact_id, sha, str(row["mime"]) or writer.store.content_type(str(row["name"])), str(row["name"])[:200], row["created_at"]),
            )
            assets[str(row["id"])] = asset_id
            described[asset_id] = (str(row["name"])[:200], str(row["mime"]) or writer.store.content_type(str(row["name"])))
            writer.counts["assets"] += 1

    # Frames on the board as it is now become pages; a frame only an old revision had is a file card there.
    pages: dict[str, str] = {}
    for node in current.get("nodes", []):
        if not isinstance(node, dict) or _frame_of(node) is None:
            continue
        writer.counts["frames"] += 1
        frame_row = snapshot = None
        if "canvas_frames" in tables:
            found = await (await conn.execute("SELECT root,entry FROM canvas_frames WHERE canvas_id=? AND node_id=?", (canvas_id, node["id"]))).fetchone()
            frame_row = dict(found) if found else None
        if "canvas_snapshots" in tables:
            found = await (await conn.execute("SELECT html FROM canvas_snapshots WHERE canvas_id=? AND node_id=?", (canvas_id, node["id"]))).fetchone()
            snapshot = dict(found) if found else None
        page = await _frame_page(writer, canvas, node, frame_row, snapshot)
        if page is not None:
            pages[str(node["id"])] = page

    # The history, oldest first, a version for each revision that changed the board, then the board as
    # it is now when the last revision is not it.
    numbers: dict[int, int] = {}
    n = 0
    last = b""
    for revision, doc in zip(revisions, docs, strict=True):
        data = canvas_bytes(_rewritten(doc, assets, pages), str(canvas["title"]), described)
        if data == last:
            numbers[int(revision["version"])] = n
            continue
        n += 1
        numbers[int(revision["version"])] = n
        restored = numbers.get(int(revision["restored_from"])) if revision["kind"] == "restore" and revision["restored_from"] is not None else None
        author = "agent" if revision["source"] == "agent" else "operator"
        await writer.version(artifact_id, n, {INDEX: data}, author=author, session_id=canvas["owner_session_id"] if author == "agent" else None,
                             label=f"restored version {restored}" if restored else None, at=str(revision["saved_at"]))
        last = data
    data = canvas_bytes(_rewritten(current, assets, pages), str(canvas["title"]), described)
    if data != last:
        n += 1
        author = "agent" if canvas["updated_by"] == "agent" else "operator"
        await writer.version(artifact_id, n, {INDEX: data}, author=author, session_id=canvas["owner_session_id"] if author == "agent" else None,
                             label=None, at=str(canvas["updated_at"]))
    # Writing the versions moved nothing the operator did: the board changed last when the canvas did.
    await conn.execute("UPDATE artifacts SET updated_at=? WHERE id=?", (canvas["updated_at"], artifact_id))
    await conn.execute("INSERT INTO artifact_canvas_links(canvas_id,artifact_id) VALUES(?,?)", (canvas_id, artifact_id))
    if "notes" in tables:
        cursor = await conn.execute(
            "UPDATE notes SET body=replace(body,?,?) WHERE instr(body,?) > 0",
            (f"/app/canvas/{canvas_id}", f"/app/artifacts/{artifact_id}", f"/app/canvas/{canvas_id}"),
        )
        writer.counts["links_in_notes"] += max(0, cursor.rowcount)
    writer.counts["designs"] += 1


async def canvases_to_designs(conn: aiosqlite.Connection) -> None:
    """Turn every canvas into a design and drop the canvas tables, inside the migration's
    transaction. A canvas already linked is not converted twice, so running the step again on a
    database it has seen changes nothing."""
    tables = await _tables(conn)
    writer = _Writer(conn)
    if "canvases" in tables:
        rows = _rows_of(await (await conn.execute(
            "SELECT c.id,c.title,c.session_id,c.project_id,c.owner_session_id,c.doc_json,c.created_at,c.updated_at,c.updated_by"
            " FROM canvases c LEFT JOIN artifact_canvas_links l ON l.canvas_id=c.id WHERE l.canvas_id IS NULL ORDER BY c.created_at, c.id",
        )).fetchall())
        for canvas in rows:
            await _convert(writer, canvas, tables)
    for table in CANVAS_TABLES:
        await conn.execute(f"DROP TABLE IF EXISTS {table}")
    if "kv" in tables:
        await conn.execute("DELETE FROM kv WHERE key=?", (FRAME_KEY,))
    if writer.counts["designs"]:
        logger.info("canvases became designs: %s", ", ".join(f"{value} {key.replace('_', ' ')}" for key, value in writer.counts.items()))


BOARD = "board.json"
"""The one file of a whiteboard."""


async def _blob(conn: aiosqlite.Connection, sha: str) -> bytes | None:
    row = await (await conn.execute("SELECT data FROM artifact_blobs WHERE sha256=?", (sha,))).fetchone()
    return bytes(row[0]) if row is not None else None


async def _rewrite_version(conn: aiosqlite.Connection, artifact_id: str, n: int, files: dict[str, Any], data: bytes, *, drop: str | None) -> None:
    from daedalus.stores import artifacts  # Lazy: the store imports the database module.

    sha = artifacts.digest(data)
    await conn.execute("INSERT OR IGNORE INTO artifact_blobs(sha256,data,size) VALUES(?,?,?)", (sha, data, len(data)))
    if drop is not None:
        files.pop(drop, None)
    files[INDEX] = {"sha256": sha, "size": len(data), "content_type": artifacts.content_type(INDEX)}
    await conn.execute(
        "UPDATE artifact_versions SET files_json=? WHERE artifact_id=? AND n=?",
        (json.dumps(files, sort_keys=True, separators=(",", ":")), artifact_id, n),
    )


async def boards_to_canvases(conn: aiosqlite.Connection) -> None:
    """Every whiteboard a design, every ``canvas.json`` version 2, inside the migration's transaction.
    A whiteboard is converted version by version; a design version whose canvas is already version 2,
    or is not JSON at all, is left as it is, so running the step again changes nothing."""
    from daedalus.stores import artifacts  # Lazy: the store imports the database module.

    counts = {"whiteboards": 0, "board versions": 0, "design versions": 0, "unreadable": 0}
    boards = await (await conn.execute("SELECT id,title FROM artifacts WHERE type='whiteboard' ORDER BY created_at, id")).fetchall()
    for artifact_id, title in boards:
        described = {
            str(row[0]): (str(row[1]), str(row[2]))
            for row in await (await conn.execute("SELECT id,name,content_type FROM artifact_assets WHERE artifact_id=?", (artifact_id,))).fetchall()
        }
        versions = await (await conn.execute("SELECT n,files_json FROM artifact_versions WHERE artifact_id=? ORDER BY n", (artifact_id,))).fetchall()
        for n, files_json in versions:
            files = json.loads(files_json)
            if BOARD not in files:
                continue
            raw = await _blob(conn, str(files[BOARD]["sha256"]))
            try:
                board = json.loads(raw.decode("utf-8")) if raw and raw.strip() else {}
            except (UnicodeDecodeError, ValueError):
                counts["unreadable"] += 1
                board = {}
            await _rewrite_version(conn, artifact_id, int(n), files, canvas_bytes(board, str(title), described), drop=BOARD)
            counts["board versions"] += 1
        await conn.execute("UPDATE artifacts SET type='design' WHERE id=?", (artifact_id,))
        counts["whiteboards"] += 1
    rows = await (await conn.execute(
        "SELECT v.artifact_id,v.n,v.files_json FROM artifact_versions v JOIN artifacts a ON a.id=v.artifact_id"
        " WHERE a.type='design' AND json_extract(v.files_json, '$.\"canvas.json\".sha256') IS NOT NULL ORDER BY v.artifact_id, v.n",
    )).fetchall()
    for artifact_id, n, files_json in rows:
        files = json.loads(files_json)
        raw = await _blob(conn, str(files[INDEX]["sha256"]))
        try:
            index = json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, ValueError):
            index = None
        if not isinstance(index, dict):
            counts["unreadable"] += 1
            continue
        if index.get("v", 1) != 1:
            continue
        await _rewrite_version(conn, str(artifact_id), int(n), files, encode(upgrade(index)), drop=None)
        counts["design versions"] += 1
    await artifacts.collect(conn)
    if any(counts.values()):
        logger.info("canvases rewritten as version 2: %s", ", ".join(f"{value} {key}" for key, value in counts.items()))


__all__ = ["BOARD", "CANVAS_TABLES", "LINKS_SQL", "boards_to_canvases", "canvases_to_designs", "canvas_bytes"]
