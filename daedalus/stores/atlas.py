"""The Atlas wiki: pages, edges and raw captures in SQLite, mirrored as an Obsidian vault on disk.

The Markdown files under ``wiki/`` are what the operator reads and edits; the database is the index
the app, the agent and the search read. Every store write changes both under one lock, writing the file
before the transaction commits and putting the file back when the transaction does not (see
``_VaultJournal``). ``reconcile_vault`` and the watcher carry edits made in Obsidian the other way.

A sensitive page is filtered out by the SQL of every read that takes ``include_sensitive``, and that
argument defaults to False: a caller outside the mode gets the shielded view without having to ask.
"""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import hashlib
import io
import json
import logging
import math
import mimetypes
import re
import secrets
import struct
import time
import zipfile
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiosqlite

from daedalus.atlas.markdown import (
    CANONICAL_FRONTMATTER_ORDER,
    SENSITIVITY_RANK,
    VALID_KINDS,
    VALID_RELATIONS,
    VALID_SENSITIVITIES,
    MarkdownError,
    VaultPaths,
    append_log_entry,
    content_sha256,
    ensure_vault_layout,
    render_index_md,
    render_node_markdown,
    rewrite_wikilinks,
    slugify_node,
    validate_slug,
    wiki_path_for,
    write_node_file,
)
from daedalus.atlas.model import EpisodeItem, JobResult, Level, NodeFilter, ReshapeOp, SplitPart
from daedalus.host.filesystem import write_atomically, write_untranslated
from daedalus.slugs import is_page_slug
from daedalus.stores.database import Database
from daedalus.stores.files import safe_name
from daedalus.stores.sqlite import fts_query

logger = logging.getLogger(__name__)

VALID_ACTORS: tuple[str, ...] = ("agent", "operator", "watcher", "system")
VALID_RAW_SOURCES: tuple[str, ...] = ("drop", "tg", "web", "file", "voice")
VALID_RAW_STATUSES: tuple[str, ...] = ("pending", "processing", "done", "failed")
VALID_DROP_STATUSES: tuple[str, ...] = ("queued", "processing", "done", "needs_clarification", "failed")
VALID_LINT_KINDS: tuple[str, ...] = ("conflict", "orphan", "duplicate", "stale")
VALID_LINT_STATUSES: tuple[str, ...] = ("open", "resolved", "dismissed")
VALID_REMINDER_KINDS: tuple[str, ...] = ("date", "context")
VALID_REMINDER_STATUSES: tuple[str, ...] = ("active", "pending", "fired", "dismissed", "cancelled")
VALID_TG_STATUSES: tuple[str, ...] = ("pending", "2fa_required", "active", "logged_out", "error")
VALID_IMPORT_SOURCES: tuple[str, ...] = ("tg_saved", "tg_chat")
VALID_IMPORT_STATUSES: tuple[str, ...] = ("running", "paused", "done", "failed", "cancelled")

_UNSET: Any = object()

BODY_MAX_BYTES = 2 * 1024 * 1024
"""The largest page body the store accepts. A page is prose; a body past this is a pasted dump that
would be diffed, indexed and copied whole into every revision of the page."""

DIFF_MAX_LINES = 20_000
"""Past this many lines on either side the revision keeps no unified diff. ``difflib`` is quadratic
in the worst case, and a page this long held the write lock for minutes while it compared."""

_WORD_RE = re.compile(r"[\w][\w'.-]*", re.UNICODE)
"""A word as :func:`daedalus.stores.sqlite.fts_query` cuts one, for building the alias phrase."""

ARCHIVED_SQL = "coalesce(json_extract({t}frontmatter_json, '$.archived'), 0) NOT IN (0, '', 'false')"
"""Whether a page was archived from the hygiene screen. An archived page leaves the default listings, the
search and the graph; it stays readable by its address and in the listing's "archived" filter."""

OUTSIDE_SQL = "{t}sensitivity != 'sensitive' AND {t}role NOT IN ('profile', 'overview', 'filing') AND {t}archived_at IS NULL"
"""What a reader outside the mode may see of a page, with ``{t}`` the table's alias and its dot (or empty):
never a sensitive page, never the profile (it is about the operator) or the two maps (they summarise
everything, sensitive pages included), never an archived page. Every query of this module that runs with
``include_sensitive=False`` carries it, which a test checks by reading the source."""


def outside(alias: str = "") -> str:
    """:data:`OUTSIDE_SQL` for the table called ``alias`` in the query."""
    return OUTSIDE_SQL.format(t=f"{alias}." if alias else "")


_SENSITIVE_RAW_SQL = """
    (
        EXISTS (
            SELECT 1 FROM atlas_nodes sn, json_each(sn.raw_refs_json) ref
            WHERE sn.sensitivity = 'sensitive' AND (ref.value = r.id OR ref.value = r.path)
        )
        OR EXISTS (
            SELECT 1 FROM atlas_drops d, json_each(d.created_nodes_json) made
            JOIN atlas_nodes dn ON dn.slug = made.value
            WHERE d.raw_id = r.id AND dn.sensitivity = 'sensitive'
        )
    )
    AND NOT EXISTS (
        SELECT 1 FROM atlas_nodes pn, json_each(pn.raw_refs_json) ref
        WHERE pn.deleted_at IS NULL AND pn.sensitivity != 'sensitive' AND (ref.value = r.id OR ref.value = r.path)
    )
"""
"""True for a raw item ``r`` that only sensitive pages stand on: a sensitive page cites it (by id or by
vault path) or a drop turned it into a sensitive page, and no live page outside the shield cites it.
Deleted sensitive pages count, so deleting the page does not make the scan behind it public. An item a
normal page also cites stays visible with that page, as the export always shipped it."""
_CANONICAL_FM_KEYS: frozenset[str] = frozenset((*CANONICAL_FRONTMATTER_ORDER, "summary"))

Publish = Callable[..., Awaitable[Any]]


class AtlasError(ValueError):
    """Base validation/domain error for Atlas operations."""

    status = 400


class AtlasNotFound(AtlasError):
    status = 404


class QuoteNotFound(AtlasError):
    """An episode quoted words its raw item does not hold: a quote is the operator's exact words or nothing."""


class AlreadySealed(AtlasError):
    """A raw item is already sealed into an episode at that level; reopening one means archiving it with a reason."""


class VocabularyRefused(AtlasError):
    """A kind or relation that is not a well-formed word, or a new one past the vocabulary's caps."""


class AtlasConflict(AtlasError):
    status = 409


@dataclass(frozen=True, slots=True)
class RawItemResult:
    id: str
    sha256: str
    source_kind: str
    source_ref: str
    path: str
    mime: str
    size: int
    extracted_text: str
    ocr_json: dict[str, Any]
    status: str
    created_at: str
    deduplicated: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)


def _new_id() -> str:
    return secrets.token_hex(12)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _today_ymd() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _json_loads(raw: Any, fallback: Any) -> Any:
    if raw is None or raw == "":
        return fallback
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return fallback


def _dedupe_str_list(values: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for val in values:
        cleaned = str(val).strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _node_from_row(row: aiosqlite.Row) -> dict[str, Any]:
    aliases = _json_loads(row["aliases_json"], [])
    frontmatter = _json_loads(row["frontmatter_json"], {})
    raw_refs = _json_loads(row["raw_refs_json"], [])
    return {
        "id": str(row["id"]),
        "slug": str(row["slug"]),
        "kind": str(row["kind"]),
        "title": str(row["title"]),
        "summary": str(row["summary"]),
        "body_md": str(row["body_md"]),
        "aliases": [str(a) for a in aliases] if isinstance(aliases, list) else [],
        "frontmatter": frontmatter if isinstance(frontmatter, dict) else {},
        "raw_refs": [str(r) for r in raw_refs] if isinstance(raw_refs, list) else [],
        "cluster_id": str(row["cluster_id"]) if row["cluster_id"] is not None else None,
        "sensitivity": str(row["sensitivity"]),
        "confidence": float(row["confidence"]),
        "version": int(row["version"]),
        "file_hash": str(row["file_hash"]),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
        "deleted_at": str(row["deleted_at"]) if row["deleted_at"] is not None else None,
    }


def _edge_from_row(row: aiosqlite.Row) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "from_slug": str(row["from_slug"]),
        "to_slug": str(row["to_slug"]),
        "relation": str(row["relation"]),
        "why": str(row["why"]),
        "confidence": float(row["confidence"]),
        "raw_id": str(row["raw_id"]) if row["raw_id"] is not None else None,
        "created_at": str(row["created_at"]),
    }


def _revision_from_row(row: aiosqlite.Row) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "node_slug": str(row["node_slug"]),
        "version": int(row["version"]),
        "diff_unified": str(row["diff_unified"]),
        "prev_body_md": str(row["prev_body_md"]),
        "prev_title": str(row["prev_title"]),
        "prev_summary": str(row["prev_summary"]),
        "prev_aliases": _json_loads(row["prev_aliases_json"], []),
        "prev_frontmatter": _json_loads(row["prev_frontmatter_json"], {}),
        "prev_sensitivity": str(row["prev_sensitivity"]),
        "actor": str(row["actor"]),
        "reason": str(row["reason"]),
        "raw_id": str(row["raw_id"]) if row["raw_id"] is not None else None,
        "created_at": str(row["created_at"]),
    }


_STORED_ID = re.compile(r"^[0-9a-f]{24}-")


def raw_name(path: str) -> str:
    """A raw item's own file name: its vault path's last part without the id the store puts in front,
    which keeps two files of one name apart in ``raw/`` and means nothing to a reader."""
    return _STORED_ID.sub("", path.rsplit("/", 1)[-1])


def without_stored_id(title: str) -> str:
    """A title with a stored file's id taken off its front, as a model copying the file name wrote it."""
    return _STORED_ID.sub("", title.strip())


def _drop_from_row(row: aiosqlite.Row) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "raw_id": str(row["raw_id"]) if row["raw_id"] is not None else None,
        "author_input": str(row["author_input"]),
        "status": str(row["status"]),
        "step": str(row["step"]),
        "trace": _json_loads(row["trace_json"], []),
        "clarification": _json_loads(row["clarification_json"], None),
        "created_nodes": _json_loads(row["created_nodes_json"], []),
        "error": str(row["error"]),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


def _raw_from_row(row: aiosqlite.Row, *, deduplicated: bool = False) -> RawItemResult:
    ocr = _json_loads(row["ocr_json"], {})
    return RawItemResult(
        id=str(row["id"]),
        sha256=str(row["sha256"]),
        source_kind=str(row["source_kind"]),
        source_ref=str(row["source_ref"]),
        path=str(row["path"]),
        mime=str(row["mime"]),
        size=int(row["size"]),
        extracted_text=str(row["extracted_text"]),
        ocr_json=ocr if isinstance(ocr, dict) else {},
        status=str(row["status"]),
        created_at=str(row["created_at"]),
        deduplicated=deduplicated,
    )


def _cluster_from_row(row: aiosqlite.Row) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "name": str(row["name"]),
        "color_token": str(row["color_token"]),
        "summary": str(row["summary"]),
        "node_count": int(row["node_count"]),
        "updated_at": str(row["updated_at"]),
    }


def _lint_from_row(row: aiosqlite.Row) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "kind": str(row["kind"]),
        "primary_slug": str(row["primary_slug"]),
        "secondary_slug": str(row["secondary_slug"]) if row["secondary_slug"] is not None else None,
        "payload": _json_loads(row["payload_json"], {}),
        "status": str(row["status"]),
        "created_at": str(row["created_at"]),
        "resolved_at": str(row["resolved_at"]) if row["resolved_at"] is not None else None,
    }


def _reminder_from_row(row: aiosqlite.Row) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "node_slug": str(row["node_slug"]),
        "trigger_kind": str(row["trigger_kind"]),
        "trigger_value": str(row["trigger_value"]),
        "status": str(row["status"]),
        "calendar_event_id": str(row["calendar_event_id"]) if row["calendar_event_id"] is not None else None,
        "created_at": str(row["created_at"]),
        "fired_at": str(row["fired_at"]) if row["fired_at"] is not None else None,
    }


def _tg_session_from_row(row: aiosqlite.Row) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "account_label": str(row["account_label"]),
        "phone_masked": str(row["phone_masked"]),
        "username": str(row["username"]),
        "session_encrypted": bytes(row["session_encrypted"]),
        "api_id": int(row["api_id"]) if row["api_id"] is not None else None,
        "api_hash_encrypted": bytes(row["api_hash_encrypted"]) if row["api_hash_encrypted"] is not None else None,
        "allowlist": _json_loads(row["allowlist_json"], []),
        "denylist": _json_loads(row["denylist_json"], []),
        "status": str(row["status"]),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


def _import_job_from_row(row: aiosqlite.Row) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "session_id": str(row["session_id"]) if row["session_id"] is not None else None,
        "source_kind": str(row["source_kind"]),
        "chat_id": str(row["chat_id"]),
        "chat_title": str(row["chat_title"]),
        "status": str(row["status"]),
        "total_estimated": int(row["total_estimated"]),
        "processed_count": int(row["processed_count"]),
        "last_message_id": int(row["last_message_id"]),
        "stats": _json_loads(row["stats_json"], {}),
        "error": str(row["error"]),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


def _unified_diff(before: str, after: str, slug: str) -> str:
    old_lines = before.splitlines(keepends=True)
    new_lines = after.splitlines(keepends=True)
    if max(len(old_lines), len(new_lines)) > DIFF_MAX_LINES:
        return ""
    return "".join(difflib.unified_diff(old_lines, new_lines, fromfile=f"a/{slug}.md", tofile=f"b/{slug}.md"))


def _check_body_size(body_md: str) -> None:
    if len(body_md.encode("utf-8")) > BODY_MAX_BYTES:
        raise AtlasError(f"Page body is larger than {BODY_MAX_BYTES} bytes")


def _names_any_slug(line: str, slugs: set[str]) -> bool:
    return any(f"[[{slug}|" in line or f"[[{slug}]]" in line or f"[[{slug}#" in line for slug in slugs)


def _build_node_frontmatter(
    node: Mapping[str, Any],
    *,
    cluster_name: str | None = None,
) -> dict[str, Any]:
    extra = node.get("frontmatter") or {}
    fm: dict[str, Any] = {}
    if isinstance(extra, Mapping):
        for key, value in extra.items():
            fm[str(key)] = value
    fm["id"] = node["id"]
    fm["slug"] = node["slug"]
    fm["kind"] = node["kind"]
    fm["title"] = node["title"]
    fm["aliases"] = list(node.get("aliases") or [])
    if cluster_name:
        fm["cluster"] = cluster_name
    elif "cluster" in fm and not node.get("cluster_id"):
        fm.pop("cluster", None)
    if node.get("cluster_id"):
        fm["cluster_id"] = node["cluster_id"]
    else:
        fm.pop("cluster_id", None)
    fm["sensitivity"] = node["sensitivity"]
    fm["confidence"] = float(node.get("confidence", 1.0))
    fm["raw_refs"] = list(node.get("raw_refs") or [])
    fm["version"] = int(node["version"])
    fm["updated_at"] = node["updated_at"]
    return fm


def _extract_custom_frontmatter(frontmatter: Mapping[str, Any]) -> dict[str, Any]:
    raw_extra = {
        str(k): v
        for k, v in frontmatter.items()
        if str(k) not in _CANONICAL_FM_KEYS and v is not None
    }
    if not raw_extra:
        return {}
    # YAML reads a bare date as datetime.date, which the JSON column refuses; it is kept as its text.
    return json.loads(json.dumps(raw_extra, ensure_ascii=False, default=str))


def _build_revision_snapshot(node: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "kind": node["kind"],
        "title": node["title"],
        "summary": node["summary"],
        "aliases": list(node.get("aliases") or []),
        "frontmatter": dict(node.get("frontmatter") or {}),
        "raw_refs": list(node.get("raw_refs") or []),
        "cluster_id": node.get("cluster_id"),
        "sensitivity": node["sensitivity"],
        "confidence": float(node.get("confidence", 1.0)),
        "version": int(node["version"]),
    }


class _VaultJournal:
    """What one store write did to the vault, so a transaction that does not commit can take it back.

    Every page write puts the file in place before the transaction commits. When the insert or the
    commit then failed, the file stayed: a page that was never created sat in ``wiki/`` and the next
    reconcile ingested it, and a patch that rolled back left its new text on disk, which reconcile
    then took for an operator's edit. A restart in that window still leaves the file ahead of the
    database; reconcile repairs that case, since the file is then the newer side.
    """

    _UNREADABLE = object()

    def __init__(self) -> None:
        self._before: dict[Path, Any] = {}
        self._appended: dict[Path, int] = {}

    def remember(self, path: Path) -> None:
        if path in self._before:
            return
        try:
            self._before[path] = path.read_bytes()
        except FileNotFoundError:
            self._before[path] = None
        except OSError:
            # Unreadable now means unrestorable later; leave it as it is rather than delete it.
            self._before[path] = self._UNREADABLE

    def remember_append(self, path: Path) -> None:
        if path in self._appended:
            return
        try:
            self._appended[path] = path.stat().st_size
        except FileNotFoundError:
            self._appended[path] = 0

    def restore(self) -> None:
        for path, before in self._before.items():
            try:
                if before is None:
                    path.unlink(missing_ok=True)
                elif before is not self._UNREADABLE:
                    write_atomically(path, before)
            except OSError:
                logger.warning("Could not restore %s after a failed Atlas write", path, exc_info=True)
        for path, size in self._appended.items():
            try:
                with path.open("r+b") as handle:
                    handle.truncate(size)
            except OSError:
                logger.warning("Could not trim %s after a failed Atlas write", path, exc_info=True)


class AtlasStore:
    """Persistent Atlas knowledge graph, raw store, and Obsidian vault synchronizer."""

    def __init__(
        self, db: Database, vault_dir: Path, *, publish: Publish | None = None, index_interval: float = 2.0
    ) -> None:
        self.db = db
        self.vault_dir = Path(vault_dir)
        self.wiki_dir = self.vault_dir / "wiki"
        self.raw_dir = self.vault_dir / "raw"
        self.publish = publish
        self.index_interval = index_interval
        self._vault_lock = asyncio.Lock()
        self._index_written_at = float("-inf")
        self._index_task: asyncio.Task[None] | None = None

    def ensure_ready(self) -> VaultPaths:
        return ensure_vault_layout(self.vault_dir)

    async def _announce(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.publish is None:
            return
        try:
            await self.publish(event_type, payload)
        except Exception:
            logger.warning("Failed to publish %s event", event_type, exc_info=True)

    @contextlib.asynccontextmanager
    async def _vault_write(self) -> AsyncIterator[_VaultJournal]:
        """Serialise vault writes and undo the files of one whose transaction raised.

        The transaction is opened inside this block, so an exception from the commit itself also
        reaches the restore.
        """
        journal = _VaultJournal()
        async with self._vault_lock:
            try:
                yield journal
            except BaseException:
                journal.restore()
                raise

    def _write_node(
        self, journal: _VaultJournal, slug: str, frontmatter: Mapping[str, Any], body_md: str
    ) -> tuple[Path, str]:
        journal.remember(wiki_path_for(self.vault_dir, slug))
        return write_node_file(self.vault_dir, slug, frontmatter, body_md)

    def _unlink_node(self, journal: _VaultJournal, slug: str) -> None:
        path = wiki_path_for(self.vault_dir, slug)
        journal.remember(path)
        path.unlink(missing_ok=True)

    def _log(self, journal: _VaultJournal, action: str, summary: str) -> None:
        journal.remember_append(self.vault_dir / "log.md")
        append_log_entry(self.vault_dir, action, summary)

    async def _refresh_index_conn(self, conn: aiosqlite.Connection, journal: _VaultJournal | None = None) -> None:
        """Rewrite ``index.md`` now, or at most ``index_interval`` seconds from now.

        Rendered in full on every page write, the index made each write cost the size of the wiki: at
        four thousand pages a write spent 30 ms on it and an import grew quadratically. Within the
        interval of the last rewrite the write only asks for one, which a single trailing task makes
        once the burst is over; :meth:`refresh_index` forces it. The index is derived from the
        database, so a stale one costs nothing but a moment of a stale catalogue in Obsidian.
        """
        if time.monotonic() - self._index_written_at < self.index_interval:
            self._schedule_index()
            return
        await self._write_index_conn(conn, journal)

    def _schedule_index(self) -> None:
        if self._index_task is not None and not self._index_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._index_task = loop.create_task(self._index_later())

    async def _index_later(self) -> None:
        await asyncio.sleep(self.index_interval)
        try:
            await self.refresh_index()
        except Exception:
            # The database may be closed under a host that is stopping; the next start rewrites it.
            logger.debug("Deferred Atlas index rewrite failed", exc_info=True)

    async def refresh_index(self) -> None:
        """Rewrite ``index.md`` from the database now."""
        async with self._vault_lock:
            async with self.db.transaction() as conn:
                await self._write_index_conn(conn, None)

    async def _write_index_conn(self, conn: aiosqlite.Connection, journal: _VaultJournal | None) -> None:
        self._index_written_at = time.monotonic()
        self.ensure_ready()
        index_path = self.vault_dir / "index.md"
        rendered = render_index_md(await self._index_rows_conn(conn, include_sensitive=True), await self._clusters_conn(conn))
        try:
            if index_path.read_text(encoding="utf-8") == rendered:
                return
        except (OSError, UnicodeDecodeError):
            pass
        if journal is not None:
            journal.remember(index_path)
        write_untranslated(index_path, rendered)

    async def _index_rows_conn(self, conn: aiosqlite.Connection, *, include_sensitive: bool) -> list[dict[str, Any]]:
        # Only the columns the index shows. Reading every body to list titles made each page write
        # read the whole wiki.
        shield = "" if include_sensitive else " AND sensitivity != 'sensitive'"
        rows = await (
            await conn.execute(
                "SELECT slug, title, kind, sensitivity, aliases_json, cluster_id FROM atlas_nodes"
                f" WHERE deleted_at IS NULL{shield}"
            )
        ).fetchall()
        return [
            {
                "slug": str(r["slug"]),
                "title": str(r["title"]),
                "kind": str(r["kind"]),
                "sensitivity": str(r["sensitivity"]),
                "aliases": _json_loads(r["aliases_json"], []),
                "cluster_id": r["cluster_id"],
            }
            for r in rows
        ]

    async def _clusters_conn(self, conn: aiosqlite.Connection) -> list[dict[str, Any]]:
        rows = await (await conn.execute("SELECT * FROM atlas_clusters ORDER BY name ASC")).fetchall()
        return [_cluster_from_row(r) for r in rows]

    async def _cluster_name_conn(self, conn: aiosqlite.Connection, cluster_id: str | None) -> str | None:
        if not cluster_id:
            return None
        row = await (await conn.execute("SELECT name FROM atlas_clusters WHERE id = ?", (cluster_id,))).fetchone()
        return str(row["name"]) if row is not None else None

    async def _upsert_fts_conn(
        self,
        conn: aiosqlite.Connection,
        *,
        slug: str,
        title: str,
        aliases: Sequence[str],
        summary: str,
        body_md: str,
    ) -> None:
        await conn.execute("DELETE FROM atlas_nodes_fts WHERE slug = ?", (slug,))
        await conn.execute(
            "INSERT INTO atlas_nodes_fts(slug, title, aliases, summary, body_md) VALUES (?, ?, ?, ?, ?)",
            (slug, title, " ".join(aliases), summary, body_md),
        )

    async def _unique_slug_conn(self, conn: aiosqlite.Connection, title: str) -> str:
        base = slugify_node(title)
        candidate = base
        counter = 2
        while True:
            exists = await (await conn.execute("SELECT 1 FROM atlas_nodes WHERE slug = ?", (candidate,))).fetchone()
            if exists is None:
                return candidate
            suffix = f"-{counter}"
            trimmed = base[: 63 - len(suffix)].rstrip("-") or "node"
            candidate = f"{trimmed}{suffix}"
            counter += 1

    async def register_raw(
        self,
        payload: bytes | Path,
        source_kind: str,
        source_ref: str = "",
        mime: str = "",
        filename: str = "",
        *,
        extracted_text: str = "",
        ocr_json: dict[str, Any] | None = None,
        status: str = "pending",
    ) -> RawItemResult:
        if source_kind not in VALID_RAW_SOURCES:
            raise AtlasError(f"Unsupported raw source_kind: {source_kind!r}")
        if status not in VALID_RAW_STATUSES:
            raise AtlasError(f"Unsupported raw status: {status!r}")

        if isinstance(payload, Path):
            data = payload.read_bytes()
            if not filename:
                filename = payload.name
        else:
            data = bytes(payload)

        sha256 = hashlib.sha256(data).hexdigest()
        inferred_mime = mime or (mimetypes.guess_type(filename)[0] or "")
        safe_filename = safe_name(filename or "capture")
        stem, dot, ext = safe_filename.rpartition(".")
        if not dot:
            stem = safe_filename
            guessed = mimetypes.guess_extension(inferred_mime) if inferred_mime else None
            ext_part = guessed or ""
        else:
            ext_part = f".{ext}"

        self.ensure_ready()
        async with self._vault_write() as journal:
            async with self.db.transaction() as conn:
                existing = await (
                    await conn.execute("SELECT * FROM atlas_raw_items WHERE sha256 = ?", (sha256,))
                ).fetchone()
                if existing is not None:
                    result = _raw_from_row(existing, deduplicated=True)
                    disk_path = self.vault_dir / result.path
                    if not disk_path.exists():
                        journal.remember(disk_path)
                        write_atomically(disk_path, data)
                    return result

                raw_id = _new_id()
                created_at = _now_iso()
                rel_path = f"raw/{_today_ymd()}/{raw_id}-{stem[:64]}{ext_part}"
                journal.remember(self.vault_dir / rel_path)
                write_atomically(self.vault_dir / rel_path, data)
                ocr_str = json.dumps(ocr_json or {}, ensure_ascii=False)
                await conn.execute(
                    """
                    INSERT INTO atlas_raw_items(
                        id, sha256, source_kind, source_ref, path, mime, size,
                        extracted_text, ocr_json, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        raw_id,
                        sha256,
                        source_kind,
                        source_ref,
                        rel_path,
                        inferred_mime,
                        len(data),
                        extracted_text,
                        ocr_str,
                        status,
                        created_at,
                    ),
                )
                row = await (
                    await conn.execute("SELECT * FROM atlas_raw_items WHERE id = ?", (raw_id,))
                ).fetchone()
                assert row is not None
                return _raw_from_row(row, deduplicated=False)

    async def get_raw_item(self, raw_id: str, *, include_sensitive: bool = False) -> RawItemResult | None:
        shield = "" if include_sensitive else f" AND NOT ({_SENSITIVE_RAW_SQL})"
        row = await self.db.fetchone(f"SELECT * FROM atlas_raw_items r WHERE r.id = ?{shield}", (raw_id,))
        return _raw_from_row(row, deduplicated=False) if row is not None else None

    async def update_raw_item(
        self,
        raw_id: str,
        *,
        extracted_text: str | None = None,
        ocr_json: dict[str, Any] | None = None,
        status: str | None = None,
    ) -> RawItemResult:
        if status is not None and status not in VALID_RAW_STATUSES:
            raise AtlasError(f"Unsupported raw status: {status!r}")
        async with self.db.transaction() as conn:
            row = await (await conn.execute("SELECT * FROM atlas_raw_items WHERE id = ?", (raw_id,))).fetchone()
            if row is None:
                raise AtlasNotFound(f"Raw item not found: {raw_id}")
            new_text = row["extracted_text"] if extracted_text is None else extracted_text
            new_ocr = row["ocr_json"] if ocr_json is None else json.dumps(ocr_json, ensure_ascii=False)
            new_status = row["status"] if status is None else status
            await conn.execute(
                "UPDATE atlas_raw_items SET extracted_text = ?, ocr_json = ?, status = ? WHERE id = ?",
                (new_text, new_ocr, new_status, raw_id),
            )
            updated = await (await conn.execute("SELECT * FROM atlas_raw_items WHERE id = ?", (raw_id,))).fetchone()
            assert updated is not None
            return _raw_from_row(updated, deduplicated=False)

    async def list_raw_items(
        self, *, source_kind: str | None = None, source_ref: str | None = None, limit: int = 100,
        include_sensitive: bool = False,
    ) -> list[RawItemResult]:
        clauses: list[str] = []
        params: list[Any] = []
        if source_kind is not None:
            clauses.append("r.source_kind = ?")
            params.append(source_kind)
        if source_ref is not None:
            clauses.append("r.source_ref = ?")
            params.append(source_ref)
        if not include_sensitive:
            clauses.append(f"NOT ({_SENSITIVE_RAW_SQL})")
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        rows = await self.db.fetchall(
            f"SELECT * FROM atlas_raw_items r {where_sql} ORDER BY r.created_at DESC LIMIT ?",
            params,
        )
        return [_raw_from_row(r, deduplicated=False) for r in rows]

    async def create_node(
        self,
        *,
        title: str,
        kind: str = "thought",
        body_md: str = "",
        summary: str = "",
        slug: str | None = None,
        aliases: Sequence[str] = (),
        frontmatter: Mapping[str, Any] | None = None,
        raw_refs: Sequence[str] = (),
        cluster_id: str | None = None,
        sensitivity: str = "normal",
        confidence: float = 1.0,
        actor: str = "agent",
        reason: str = "created",
        raw_id: str | None = None,
    ) -> dict[str, Any]:
        clean_title = title.strip()
        if not clean_title:
            raise AtlasError("Node title must not be empty")
        if kind not in VALID_KINDS:
            raise AtlasError(f"Unsupported node kind: {kind!r}")
        if sensitivity not in VALID_SENSITIVITIES:
            raise AtlasError(f"Unsupported sensitivity: {sensitivity!r}")
        if actor not in VALID_ACTORS:
            raise AtlasError(f"Unsupported actor: {actor!r}")

        _check_body_size(body_md)
        clean_aliases = _dedupe_str_list(aliases)
        clean_raw_refs = _dedupe_str_list(raw_refs)
        extra_fm = dict(frontmatter) if frontmatter else {}
        now = _now_iso()
        node_id = _new_id()

        async with self._vault_write() as journal:
            async with self.db.transaction() as conn:
                if slug is not None:
                    try:
                        safe_slug = validate_slug(slug)
                    except MarkdownError as exc:
                        # A malformed slug is the caller's mistake like any other refused field, and an
                        # API maps AtlasError to 400; a bare MarkdownError surfaced as a 500.
                        raise AtlasError(str(exc)) from None
                    existing = await (
                        await conn.execute("SELECT id, deleted_at FROM atlas_nodes WHERE slug = ?", (safe_slug,))
                    ).fetchone()
                    if existing is not None and existing["deleted_at"] is None:
                        raise AtlasConflict(f"Atlas node slug already exists: {safe_slug}")
                    if existing is not None:
                        # The slug belongs to a deleted page: the dead row steps aside under a name of its
                        # own (its revisions and edges follow by ON UPDATE CASCADE), so a page can be made
                        # again under the name it once had. Refusing left the name taken for ever.
                        await conn.execute(
                            "UPDATE atlas_nodes SET slug = ? WHERE id = ?",
                            (f"{safe_slug[:48].rstrip('-')}-deleted-{str(existing['id'])[:8]}", existing["id"]),
                        )
                else:
                    safe_slug = await self._unique_slug_conn(conn, clean_title)

                cluster_name = await self._cluster_name_conn(conn, cluster_id)
                node_payload: dict[str, Any] = {
                    "id": node_id,
                    "slug": safe_slug,
                    "kind": kind,
                    "title": clean_title,
                    "summary": summary,
                    "body_md": body_md.replace("\r\n", "\n"),
                    "aliases": clean_aliases,
                    "frontmatter": extra_fm,
                    "raw_refs": clean_raw_refs,
                    "cluster_id": cluster_id,
                    "sensitivity": sensitivity,
                    "confidence": float(confidence),
                    "version": 1,
                    "created_at": now,
                    "updated_at": now,
                }
                fm_doc = _build_node_frontmatter(node_payload, cluster_name=cluster_name)
                _, file_hash = self._write_node(journal, safe_slug, fm_doc, node_payload["body_md"])

                await conn.execute(
                    """
                    INSERT INTO atlas_nodes(
                        id, slug, kind, title, summary, body_md, aliases_json, frontmatter_json,
                        raw_refs_json, cluster_id, sensitivity, confidence, version, file_hash,
                        created_at, updated_at, deleted_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, NULL)
                    """,
                    (
                        node_id,
                        safe_slug,
                        kind,
                        clean_title,
                        summary,
                        node_payload["body_md"],
                        json.dumps(clean_aliases, ensure_ascii=False),
                        json.dumps(extra_fm, ensure_ascii=False),
                        json.dumps(clean_raw_refs, ensure_ascii=False),
                        cluster_id,
                        sensitivity,
                        float(confidence),
                        file_hash,
                        now,
                        now,
                    ),
                )
                await self._upsert_fts_conn(
                    conn,
                    slug=safe_slug,
                    title=clean_title,
                    aliases=clean_aliases,
                    summary=summary,
                    body_md=node_payload["body_md"],
                )
                await conn.execute(
                    """
                    INSERT INTO atlas_revisions(
                        id, node_slug, version, diff_unified, prev_body_md, prev_title, prev_summary,
                        prev_aliases_json, prev_frontmatter_json, prev_sensitivity, actor, reason, raw_id, created_at
                    ) VALUES (?, ?, 1, '', '', '', '', '[]', '{}', ?, ?, ?, ?, ?)
                    """,
                    (_new_id(), safe_slug, sensitivity, actor, reason, raw_id, now),
                )
                await self._refresh_index_conn(conn, journal)
                self._log(journal, "node.create", f"[[{safe_slug}|{clean_title}]] ({kind})")

                row = await (await conn.execute("SELECT * FROM atlas_nodes WHERE slug = ?", (safe_slug,))).fetchone()
                assert row is not None
                created = _node_from_row(row)

        await self._announce(
            "atlas.node.changed",
            {"slug": created["slug"], "action": "created", "version": created["version"], "kind": created["kind"]},
        )
        return created

    async def patch_node(
        self,
        slug: str,
        *,
        body_md: str | None = None,
        title: str | None = None,
        summary: str | None = None,
        kind: str | None = None,
        aliases: Sequence[str] | None = None,
        frontmatter: Mapping[str, Any] | None = None,
        cluster_id: str | None = _UNSET,
        sensitivity: str | None = None,
        confidence: float | None = None,
        raw_refs: Sequence[str] | None = None,
        raw_ref: str | None = None,
        reason: str,
        raw_id: str | None = None,
        actor: str = "agent",
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        if not reason or not reason.strip():
            raise AtlasError("Patch reason must not be empty")
        if actor not in VALID_ACTORS:
            raise AtlasError(f"Unsupported actor: {actor!r}")
        if kind is not None and kind not in VALID_KINDS:
            raise AtlasError(f"Unsupported node kind: {kind!r}")
        if sensitivity is not None and sensitivity not in VALID_SENSITIVITIES:
            raise AtlasError(f"Unsupported sensitivity: {sensitivity!r}")

        validate_slug(slug)
        if body_md is not None:
            _check_body_size(body_md)
        now = _now_iso()

        async with self._vault_write() as journal:
            async with self.db.transaction() as conn:
                row = await (
                    await conn.execute("SELECT * FROM atlas_nodes WHERE slug = ? AND deleted_at IS NULL", (slug,))
                ).fetchone()
                if row is None:
                    raise AtlasNotFound(f"Atlas node not found: {slug}")

                current = _node_from_row(row)
                if expected_version is not None and current["version"] != expected_version:
                    raise AtlasConflict(
                        f"Version conflict on {slug}: expected {expected_version}, found {current['version']}"
                    )

                new_title = current["title"] if title is None else title.strip()
                if not new_title:
                    raise AtlasError("Node title must not be empty")
                new_kind = current["kind"] if kind is None else kind
                new_summary = current["summary"] if summary is None else summary
                new_body = current["body_md"] if body_md is None else body_md.replace("\r\n", "\n")
                new_aliases = current["aliases"] if aliases is None else _dedupe_str_list(aliases)
                new_extra_fm = current["frontmatter"] if frontmatter is None else dict(frontmatter)
                new_cluster_id = current["cluster_id"] if cluster_id is _UNSET else cluster_id
                new_sensitivity = current["sensitivity"] if sensitivity is None else sensitivity
                new_confidence = current["confidence"] if confidence is None else float(confidence)

                merged_refs = list(current["raw_refs"]) if raw_refs is None else list(raw_refs)
                if raw_ref:
                    merged_refs.append(raw_ref)
                new_raw_refs = _dedupe_str_list(merged_refs)
                new_version = current["version"] + 1

                diff_unified = _unified_diff(current["body_md"], new_body, slug)
                prev_snapshot = _build_revision_snapshot(current)

                cluster_name = await self._cluster_name_conn(conn, new_cluster_id)
                updated_payload: dict[str, Any] = {
                    "id": current["id"],
                    "slug": slug,
                    "kind": new_kind,
                    "title": new_title,
                    "summary": new_summary,
                    "body_md": new_body,
                    "aliases": new_aliases,
                    "frontmatter": new_extra_fm,
                    "raw_refs": new_raw_refs,
                    "cluster_id": new_cluster_id,
                    "sensitivity": new_sensitivity,
                    "confidence": new_confidence,
                    "version": new_version,
                    "updated_at": now,
                }
                fm_doc = _build_node_frontmatter(updated_payload, cluster_name=cluster_name)
                _, file_hash = self._write_node(journal, slug, fm_doc, new_body)

                await conn.execute(
                    """
                    UPDATE atlas_nodes
                    SET kind = ?, title = ?, summary = ?, body_md = ?, aliases_json = ?,
                        frontmatter_json = ?, raw_refs_json = ?, cluster_id = ?, sensitivity = ?,
                        confidence = ?, version = ?, file_hash = ?, updated_at = ?
                    WHERE slug = ?
                    """,
                    (
                        new_kind,
                        new_title,
                        new_summary,
                        new_body,
                        json.dumps(new_aliases, ensure_ascii=False),
                        json.dumps(new_extra_fm, ensure_ascii=False),
                        json.dumps(new_raw_refs, ensure_ascii=False),
                        new_cluster_id,
                        new_sensitivity,
                        new_confidence,
                        new_version,
                        file_hash,
                        now,
                        slug,
                    ),
                )
                await self._upsert_fts_conn(
                    conn,
                    slug=slug,
                    title=new_title,
                    aliases=new_aliases,
                    summary=new_summary,
                    body_md=new_body,
                )
                await conn.execute(
                    """
                    INSERT INTO atlas_revisions(
                        id, node_slug, version, diff_unified, prev_body_md, prev_title, prev_summary,
                        prev_aliases_json, prev_frontmatter_json, prev_sensitivity, actor, reason, raw_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        _new_id(),
                        slug,
                        new_version,
                        diff_unified,
                        current["body_md"],
                        current["title"],
                        current["summary"],
                        json.dumps(current["aliases"], ensure_ascii=False),
                        json.dumps(prev_snapshot, ensure_ascii=False),
                        current["sensitivity"],
                        actor,
                        reason.strip(),
                        raw_id,
                        now,
                    ),
                )
                await self._refresh_index_conn(conn, journal)
                self._log(journal, "node.patch", f"[[{slug}|{new_title}]] v{new_version}: {reason.strip()}")

                updated_row = await (await conn.execute("SELECT * FROM atlas_nodes WHERE slug = ?", (slug,))).fetchone()
                assert updated_row is not None
                updated = _node_from_row(updated_row)

        await self._announce(
            "atlas.node.changed",
            {"slug": updated["slug"], "action": "updated", "version": updated["version"], "kind": updated["kind"]},
        )
        return updated

    async def list_revisions(self, slug: str, *, limit: int = 50, include_sensitive: bool = False) -> list[dict[str, Any]]:
        """The page's history, newest first.

        A revision holds the page's earlier text whole and a diff to the text after it, so outside the
        mode nothing of a sensitive page is listed, and of a page that is normal now, no revision whose
        text before or after was sensitive.
        """
        validate_slug(slug)
        shield = (
            ""
            if include_sensitive
            else """
              AND prev_sensitivity != 'sensitive'
              AND NOT EXISTS (SELECT 1 FROM atlas_nodes n WHERE n.slug = node_slug AND n.sensitivity = 'sensitive')
              AND NOT EXISTS (
                  SELECT 1 FROM atlas_revisions later
                  WHERE later.node_slug = atlas_revisions.node_slug
                    AND later.version = atlas_revisions.version + 1
                    AND later.prev_sensitivity = 'sensitive'
              )
            """
        )
        rows = await self.db.fetchall(
            f"""
            SELECT * FROM atlas_revisions
            WHERE node_slug = ?{shield}
            ORDER BY version DESC, created_at DESC, rowid DESC
            LIMIT ?
            """,
            (slug, limit),
        )
        return [_revision_from_row(r) for r in rows]

    async def undo_node(self, slug: str, revision_id: str | None = None) -> dict[str, Any]:
        validate_slug(slug)
        now = _now_iso()

        async with self._vault_write() as journal:
            async with self.db.transaction() as conn:
                row = await (
                    await conn.execute("SELECT * FROM atlas_nodes WHERE slug = ? AND deleted_at IS NULL", (slug,))
                ).fetchone()
                if row is None:
                    raise AtlasNotFound(f"Atlas node not found: {slug}")
                current = _node_from_row(row)

                if revision_id is not None:
                    rev_row = await (
                        await conn.execute(
                            "SELECT * FROM atlas_revisions WHERE id = ? AND node_slug = ?",
                            (revision_id, slug),
                        )
                    ).fetchone()
                else:
                    rev_row = await (
                        await conn.execute(
                            """
                            SELECT * FROM atlas_revisions
                            WHERE node_slug = ?
                            ORDER BY version DESC, created_at DESC, rowid DESC
                            LIMIT 1
                            """,
                            (slug,),
                        )
                    ).fetchone()
                if rev_row is None:
                    raise AtlasNotFound(f"No revision found for node {slug}")

                rev = _revision_from_row(rev_row)
                prev_fm = rev["prev_frontmatter"] if isinstance(rev["prev_frontmatter"], dict) else {}
                if not rev["prev_title"] and not prev_fm:
                    raise AtlasError(f"Revision {rev['id']} has no prior snapshot to restore")

                restored_title = str(prev_fm.get("title") or rev["prev_title"] or current["title"])
                restored_summary = str(prev_fm.get("summary") if "summary" in prev_fm else rev["prev_summary"])
                restored_kind = str(prev_fm.get("kind") or current["kind"])
                if restored_kind not in VALID_KINDS:
                    restored_kind = current["kind"]
                restored_sensitivity = str(prev_fm.get("sensitivity") or rev["prev_sensitivity"] or current["sensitivity"])
                if restored_sensitivity not in VALID_SENSITIVITIES:
                    restored_sensitivity = current["sensitivity"]
                restored_aliases = _dedupe_str_list(
                    prev_fm.get("aliases") if isinstance(prev_fm.get("aliases"), list) else rev["prev_aliases"]
                )
                restored_raw_refs = _dedupe_str_list(
                    prev_fm.get("raw_refs") if isinstance(prev_fm.get("raw_refs"), list) else current["raw_refs"]
                )
                restored_cluster_id = prev_fm.get("cluster_id") if "cluster_id" in prev_fm else current["cluster_id"]
                if restored_cluster_id is not None:
                    cluster_row = await (
                        await conn.execute("SELECT 1 FROM atlas_clusters WHERE id = ?", (restored_cluster_id,))
                    ).fetchone()
                    if cluster_row is None:
                        restored_cluster_id = None
                restored_confidence = float(
                    prev_fm.get("confidence") if prev_fm.get("confidence") is not None else current["confidence"]
                )
                restored_extra_fm = (
                    dict(prev_fm.get("frontmatter"))
                    if isinstance(prev_fm.get("frontmatter"), dict)
                    else current["frontmatter"]
                )
                restored_body = rev["prev_body_md"]
                new_version = current["version"] + 1

                diff_unified = _unified_diff(current["body_md"], restored_body, slug)
                prev_snapshot = _build_revision_snapshot(current)
                cluster_name = await self._cluster_name_conn(conn, restored_cluster_id)
                restored_payload: dict[str, Any] = {
                    "id": current["id"],
                    "slug": slug,
                    "kind": restored_kind,
                    "title": restored_title,
                    "summary": restored_summary,
                    "body_md": restored_body,
                    "aliases": restored_aliases,
                    "frontmatter": restored_extra_fm,
                    "raw_refs": restored_raw_refs,
                    "cluster_id": restored_cluster_id,
                    "sensitivity": restored_sensitivity,
                    "confidence": restored_confidence,
                    "version": new_version,
                    "updated_at": now,
                }
                fm_doc = _build_node_frontmatter(restored_payload, cluster_name=cluster_name)
                _, file_hash = self._write_node(journal, slug, fm_doc, restored_body)

                await conn.execute(
                    """
                    UPDATE atlas_nodes
                    SET kind = ?, title = ?, summary = ?, body_md = ?, aliases_json = ?,
                        frontmatter_json = ?, raw_refs_json = ?, cluster_id = ?, sensitivity = ?,
                        confidence = ?, version = ?, file_hash = ?, updated_at = ?
                    WHERE slug = ?
                    """,
                    (
                        restored_kind,
                        restored_title,
                        restored_summary,
                        restored_body,
                        json.dumps(restored_aliases, ensure_ascii=False),
                        json.dumps(restored_extra_fm, ensure_ascii=False),
                        json.dumps(restored_raw_refs, ensure_ascii=False),
                        restored_cluster_id,
                        restored_sensitivity,
                        restored_confidence,
                        new_version,
                        file_hash,
                        now,
                        slug,
                    ),
                )
                await self._upsert_fts_conn(
                    conn,
                    slug=slug,
                    title=restored_title,
                    aliases=restored_aliases,
                    summary=restored_summary,
                    body_md=restored_body,
                )
                await conn.execute(
                    """
                    INSERT INTO atlas_revisions(
                        id, node_slug, version, diff_unified, prev_body_md, prev_title, prev_summary,
                        prev_aliases_json, prev_frontmatter_json, prev_sensitivity, actor, reason, raw_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'operator', ?, NULL, ?)
                    """,
                    (
                        _new_id(),
                        slug,
                        new_version,
                        diff_unified,
                        current["body_md"],
                        current["title"],
                        current["summary"],
                        json.dumps(current["aliases"], ensure_ascii=False),
                        json.dumps(prev_snapshot, ensure_ascii=False),
                        current["sensitivity"],
                        f"undo:{rev['id']}",
                        now,
                    ),
                )
                revived = await self._revive_merged_source_conn(conn, journal, rev, now)
                await self._refresh_index_conn(conn, journal)
                self._log(journal, "node.undo", f"[[{slug}|{restored_title}]] restored to v{new_version} (from {rev['id']})")

                updated_row = await (await conn.execute("SELECT * FROM atlas_nodes WHERE slug = ?", (slug,))).fetchone()
                assert updated_row is not None
                updated = _node_from_row(updated_row)

        await self._announce(
            "atlas.node.changed",
            {"slug": updated["slug"], "action": "updated", "version": updated["version"], "kind": updated["kind"]},
        )
        if revived is not None:
            await self._announce(
                "atlas.node.changed",
                {"slug": revived["slug"], "action": "created", "version": revived["version"], "kind": revived["kind"]},
            )
            record = prev_fm.get("merge_undo") if isinstance(prev_fm.get("merge_undo"), dict) else {}
            for item in record.get("rewritten") or []:
                await self._undo_wikilink_rewrite(str(item.get("slug") or ""), int(item.get("version") or 0), revived["slug"], slug)
        return updated

    async def _undo_wikilink_rewrite(self, slug: str, version: int, source_slug: str, target_slug: str) -> None:
        """Point a page's links at the revived page again, when the page is still as the merge left it:
        a page edited since keeps its edit, and its links to the target still reach the same text."""
        if not is_page_slug(slug):
            return
        node = await self.get_node(slug, include_sensitive=True)
        if node is None or node["version"] != version:
            return
        row = await self.db.fetchone(
            "SELECT id FROM atlas_revisions WHERE node_slug = ? AND version = ? AND reason = ?",
            (slug, version, f"wikilink_rewrite:{source_slug}->{target_slug}"),
        )
        if row is not None:
            await self.undo_node(slug, str(row["id"]))

    async def _revive_merged_source_conn(
        self, conn: aiosqlite.Connection, journal: _VaultJournal, rev: Mapping[str, Any], now: str
    ) -> dict[str, Any] | None:
        """Bring back the page a merge folded into this one, when the revision undone is that merge.

        Undoing a merge restored the target's own text, and the merged page's text had lived only in
        the target since the merge: the undo deleted it from the wiki for good. The page comes back as
        it was when merged, with the edges and reminders the merge moved or dropped (recorded on the
        merge's revision as ``merge_undo``). The wikilinks the merge rewrote in other pages are undone by
        :meth:`undo_node` after this, page by page, each only if nobody edited the page since.
        """
        reason = str(rev.get("reason") or "")
        if not reason.startswith("merge:"):
            return None
        source_slug = reason.split(":", 2)[1]
        if not is_page_slug(source_slug):
            return None
        row = await (
            await conn.execute("SELECT * FROM atlas_nodes WHERE slug = ? AND deleted_at IS NOT NULL", (source_slug,))
        ).fetchone()
        if row is None:
            return None
        source = _node_from_row(row)
        record = rev["prev_frontmatter"].get("merge_undo") if isinstance(rev.get("prev_frontmatter"), dict) else None
        version = source["version"] + 1
        revived_payload = {**source, "version": version, "updated_at": now}
        cluster_name = await self._cluster_name_conn(conn, source["cluster_id"])
        fm_doc = _build_node_frontmatter(revived_payload, cluster_name=cluster_name)
        _, file_hash = self._write_node(journal, source_slug, fm_doc, source["body_md"])
        await conn.execute(
            "UPDATE atlas_nodes SET deleted_at = NULL, version = ?, file_hash = ?, updated_at = ? WHERE slug = ?",
            (version, file_hash, now, source_slug),
        )
        await self._upsert_fts_conn(
            conn,
            slug=source_slug,
            title=source["title"],
            aliases=source["aliases"],
            summary=source["summary"],
            body_md=source["body_md"],
        )
        await conn.execute(
            """
            INSERT INTO atlas_revisions(
                id, node_slug, version, diff_unified, prev_body_md, prev_title, prev_summary,
                prev_aliases_json, prev_frontmatter_json, prev_sensitivity, actor, reason, raw_id, created_at
            ) VALUES (?, ?, ?, '', ?, ?, ?, ?, ?, ?, 'operator', ?, NULL, ?)
            """,
            (
                _new_id(),
                source_slug,
                version,
                source["body_md"],
                source["title"],
                source["summary"],
                json.dumps(source["aliases"], ensure_ascii=False),
                json.dumps(_build_revision_snapshot(source), ensure_ascii=False),
                source["sensitivity"],
                f"unmerge:{rev['id']}",
                now,
            ),
        )
        self._log(journal, "node.unmerge", f"[[{source_slug}|{source['title']}]] restored from the undone merge")
        if isinstance(record, dict):
            # The source exists again, so its edges can point at it: moved ones go back, the ones the merge
            # dropped (a loop, a twin of the target's) are written again unless the same link exists by now.
            for moved in record.get("edges_moved") or []:
                with contextlib.suppress(aiosqlite.IntegrityError):
                    await conn.execute("UPDATE atlas_edges SET from_slug = ?, to_slug = ? WHERE id = ?", (moved["from"], moved["to"], moved["id"]))
            for dropped in record.get("edges_dropped") or []:
                await conn.execute(
                    """INSERT OR IGNORE INTO atlas_edges(id, from_slug, to_slug, relation, why, confidence, raw_id, created_at)
                       SELECT ?, ?, ?, ?, ?, ?, (SELECT id FROM atlas_raw_items WHERE id = ?), ?""",
                    (dropped["id"], dropped["from_slug"], dropped["to_slug"], dropped["relation"], dropped["why"],
                     dropped["confidence"], dropped["raw_id"], dropped["created_at"]),
                )
            for reminder_id in record.get("reminders") or []:
                await conn.execute("UPDATE atlas_reminders SET node_slug = ? WHERE id = ?", (source_slug, reminder_id))
        return {**source, "version": version, "file_hash": file_hash, "deleted_at": None}

    async def soft_delete_node(
        self,
        slug: str,
        *,
        actor: str = "operator",
        reason: str = "deleted",
    ) -> dict[str, Any]:
        if actor not in VALID_ACTORS:
            raise AtlasError(f"Unsupported actor: {actor!r}")
        validate_slug(slug)
        now = _now_iso()

        async with self._vault_write() as journal:
            async with self.db.transaction() as conn:
                row = await (
                    await conn.execute("SELECT * FROM atlas_nodes WHERE slug = ? AND deleted_at IS NULL", (slug,))
                ).fetchone()
                if row is None:
                    raise AtlasNotFound(f"Atlas node not found: {slug}")
                current = _node_from_row(row)
                await conn.execute(
                    "UPDATE atlas_nodes SET deleted_at = ?, updated_at = ? WHERE slug = ?",
                    (now, now, slug),
                )
                await conn.execute("DELETE FROM atlas_nodes_fts WHERE slug = ?", (slug,))
                await conn.execute("DELETE FROM atlas_embeddings WHERE node_slug = ?", (slug,))
                self._unlink_node(journal, slug)
                await self._refresh_index_conn(conn, journal)
                self._log(journal, "node.delete", f"[[{slug}|{current['title']}]] ({reason})")

                deleted_row = await (await conn.execute("SELECT * FROM atlas_nodes WHERE slug = ?", (slug,))).fetchone()
                assert deleted_row is not None
                deleted = _node_from_row(deleted_row)

        await self._announce(
            "atlas.node.changed",
            {"slug": deleted["slug"], "action": "deleted", "version": deleted["version"], "kind": deleted["kind"]},
        )
        return deleted

    async def merge_nodes(
        self,
        source_slug: str,
        target_slug: str,
        reason: str,
        *,
        actor: str = "agent",
    ) -> dict[str, Any]:
        if source_slug == target_slug:
            raise AtlasError("Cannot merge a node into itself")
        if not reason or not reason.strip():
            raise AtlasError("Merge reason must not be empty")
        if actor not in VALID_ACTORS:
            raise AtlasError(f"Unsupported actor: {actor!r}")

        validate_slug(source_slug)
        validate_slug(target_slug)
        now = _now_iso()
        other_updated: list[dict[str, Any]] = []

        async with self._vault_write() as journal:
            async with self.db.transaction() as conn:
                src_row = await (
                    await conn.execute("SELECT * FROM atlas_nodes WHERE slug = ? AND deleted_at IS NULL", (source_slug,))
                ).fetchone()
                tgt_row = await (
                    await conn.execute("SELECT * FROM atlas_nodes WHERE slug = ? AND deleted_at IS NULL", (target_slug,))
                ).fetchone()
                if src_row is None:
                    raise AtlasNotFound(f"Source node not found: {source_slug}")
                if tgt_row is None:
                    raise AtlasNotFound(f"Target node not found: {target_slug}")

                source = _node_from_row(src_row)
                target = _node_from_row(tgt_row)

                alias_pool = list(target["aliases"]) + list(source["aliases"])
                if source["title"].casefold() != target["title"].casefold():
                    alias_pool.append(source["title"])
                merged_aliases = [
                    a for a in _dedupe_str_list(alias_pool) if a.casefold() != target["title"].casefold()
                ]
                merged_raw_refs = _dedupe_str_list(list(target["raw_refs"]) + list(source["raw_refs"]))
                merged_sensitivity = max(
                    (target["sensitivity"], source["sensitivity"]),
                    key=lambda level: SENSITIVITY_RANK[level],
                )
                merged_summary = target["summary"] or source["summary"]
                merged_cluster_id = target["cluster_id"] or source["cluster_id"]

                src_body = source["body_md"].strip()
                tgt_body = target["body_md"].strip()
                if src_body and src_body not in tgt_body:
                    combined_body = (
                        f"{tgt_body}\n\n## Merged from {source['title']}\n\n{src_body}"
                        if tgt_body
                        else src_body
                    )
                else:
                    combined_body = target["body_md"]
                combined_body = rewrite_wikilinks(combined_body, (source_slug, source["title"]), target_slug)

                # An edge between the two pages would become a loop on the target, and an edge the target
                # already has would break UNIQUE(from_slug, to_slug, relation): both are dropped, not moved.
                edge_rows = await (
                    await conn.execute(
                        "SELECT * FROM atlas_edges WHERE from_slug = ? OR to_slug = ?",
                        (source_slug, source_slug),
                    )
                ).fetchall()
                # What the merge does to edges, reminders and other pages is recorded on its revision, so an
                # undo puts each back where it was instead of leaving the revived page without its links.
                undo_record: dict[str, Any] = {"edges_moved": [], "edges_dropped": [], "reminders": [], "rewritten": []}
                for edge_row in edge_rows:
                    new_from = target_slug if edge_row["from_slug"] == source_slug else str(edge_row["from_slug"])
                    new_to = target_slug if edge_row["to_slug"] == source_slug else str(edge_row["to_slug"])
                    if new_from == new_to:
                        undo_record["edges_dropped"].append({key: edge_row[key] for key in edge_row.keys()})
                        await conn.execute("DELETE FROM atlas_edges WHERE id = ?", (edge_row["id"],))
                        continue
                    dup = await (
                        await conn.execute(
                            """
                            SELECT 1 FROM atlas_edges
                            WHERE from_slug = ? AND to_slug = ? AND relation = ? AND id != ?
                            """,
                            (new_from, new_to, edge_row["relation"], edge_row["id"]),
                        )
                    ).fetchone()
                    if dup is not None:
                        undo_record["edges_dropped"].append({key: edge_row[key] for key in edge_row.keys()})
                        await conn.execute("DELETE FROM atlas_edges WHERE id = ?", (edge_row["id"],))
                    else:
                        undo_record["edges_moved"].append({"id": edge_row["id"], "from": edge_row["from_slug"], "to": edge_row["to_slug"]})
                        await conn.execute(
                            "UPDATE atlas_edges SET from_slug = ?, to_slug = ? WHERE id = ?",
                            (new_from, new_to, edge_row["id"]),
                        )

                moved_reminders = await (
                    await conn.execute("SELECT id FROM atlas_reminders WHERE node_slug = ?", (source_slug,))
                ).fetchall()
                undo_record["reminders"] = [str(r["id"]) for r in moved_reminders]
                await conn.execute(
                    "UPDATE atlas_reminders SET node_slug = ? WHERE node_slug = ?",
                    (target_slug, source_slug),
                )
                await conn.execute(
                    """
                    DELETE FROM atlas_lint_issues
                    WHERE (primary_slug = ? AND secondary_slug = ?)
                       OR (primary_slug = ? AND secondary_slug = ?)
                    """,
                    (source_slug, target_slug, target_slug, source_slug),
                )
                await conn.execute(
                    "UPDATE atlas_lint_issues SET primary_slug = ? WHERE primary_slug = ?",
                    (target_slug, source_slug),
                )
                await conn.execute(
                    "UPDATE atlas_lint_issues SET secondary_slug = ? WHERE secondary_slug = ?",
                    (target_slug, source_slug),
                )

                # Links to the merged page would otherwise point at a page that is no longer there; each
                # page rewritten gets its own revision, so the rewrite is undoable page by page.
                live_others = await (
                    await conn.execute(
                        "SELECT * FROM atlas_nodes WHERE deleted_at IS NULL AND slug NOT IN (?, ?)",
                        (source_slug, target_slug),
                    )
                ).fetchall()
                for other_row in live_others:
                    other = _node_from_row(other_row)
                    rewritten = rewrite_wikilinks(other["body_md"], (source_slug, source["title"]), target_slug)
                    if rewritten == other["body_md"]:
                        continue
                    other_version = other["version"] + 1
                    other_cluster_name = await self._cluster_name_conn(conn, other["cluster_id"])
                    other_payload = {**other, "body_md": rewritten, "version": other_version, "updated_at": now}
                    other_fm = _build_node_frontmatter(other_payload, cluster_name=other_cluster_name)
                    _, other_hash = self._write_node(journal, other["slug"], other_fm, rewritten)
                    await conn.execute(
                        "UPDATE atlas_nodes SET body_md = ?, version = ?, file_hash = ?, updated_at = ? WHERE slug = ?",
                        (rewritten, other_version, other_hash, now, other["slug"]),
                    )
                    await self._upsert_fts_conn(
                        conn,
                        slug=other["slug"],
                        title=other["title"],
                        aliases=other["aliases"],
                        summary=other["summary"],
                        body_md=rewritten,
                    )
                    await conn.execute(
                        """
                        INSERT INTO atlas_revisions(
                            id, node_slug, version, diff_unified, prev_body_md, prev_title, prev_summary,
                            prev_aliases_json, prev_frontmatter_json, prev_sensitivity, actor, reason, raw_id, created_at
                        ) VALUES (?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                        """,
                        (
                            _new_id(),
                            other["slug"],
                            other_version,
                            other["body_md"],
                            other["title"],
                            other["summary"],
                            json.dumps(other["aliases"], ensure_ascii=False),
                            json.dumps(_build_revision_snapshot(other), ensure_ascii=False),
                            other["sensitivity"],
                            actor,
                            f"wikilink_rewrite:{source_slug}->{target_slug}",
                            now,
                        ),
                    )
                    other_updated.append(
                        {"slug": other["slug"], "version": other_version, "kind": other["kind"]}
                    )
                    undo_record["rewritten"].append({"slug": other["slug"], "version": other_version})

                new_version = target["version"] + 1
                diff_unified = _unified_diff(target["body_md"], combined_body, target_slug)
                prev_snapshot = {**_build_revision_snapshot(target), "merge_undo": undo_record}
                cluster_name = await self._cluster_name_conn(conn, merged_cluster_id)
                merged_payload: dict[str, Any] = {
                    "id": target["id"],
                    "slug": target_slug,
                    "kind": target["kind"],
                    "title": target["title"],
                    "summary": merged_summary,
                    "body_md": combined_body,
                    "aliases": merged_aliases,
                    "frontmatter": target["frontmatter"],
                    "raw_refs": merged_raw_refs,
                    "cluster_id": merged_cluster_id,
                    "sensitivity": merged_sensitivity,
                    "confidence": target["confidence"],
                    "version": new_version,
                    "updated_at": now,
                }
                fm_doc = _build_node_frontmatter(merged_payload, cluster_name=cluster_name)
                _, file_hash = self._write_node(journal, target_slug, fm_doc, combined_body)

                await conn.execute(
                    """
                    UPDATE atlas_nodes
                    SET summary = ?, body_md = ?, aliases_json = ?, raw_refs_json = ?,
                        cluster_id = ?, sensitivity = ?, version = ?, file_hash = ?, updated_at = ?
                    WHERE slug = ?
                    """,
                    (
                        merged_summary,
                        combined_body,
                        json.dumps(merged_aliases, ensure_ascii=False),
                        json.dumps(merged_raw_refs, ensure_ascii=False),
                        merged_cluster_id,
                        merged_sensitivity,
                        new_version,
                        file_hash,
                        now,
                        target_slug,
                    ),
                )
                await self._upsert_fts_conn(
                    conn,
                    slug=target_slug,
                    title=target["title"],
                    aliases=merged_aliases,
                    summary=merged_summary,
                    body_md=combined_body,
                )
                await conn.execute(
                    """
                    INSERT INTO atlas_revisions(
                        id, node_slug, version, diff_unified, prev_body_md, prev_title, prev_summary,
                        prev_aliases_json, prev_frontmatter_json, prev_sensitivity, actor, reason, raw_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                    """,
                    (
                        _new_id(),
                        target_slug,
                        new_version,
                        diff_unified,
                        target["body_md"],
                        target["title"],
                        target["summary"],
                        json.dumps(target["aliases"], ensure_ascii=False),
                        json.dumps(prev_snapshot, ensure_ascii=False),
                        target["sensitivity"],
                        actor,
                        f"merge:{source_slug}:{reason.strip()}",
                        now,
                    ),
                )

                await conn.execute(
                    "UPDATE atlas_nodes SET deleted_at = ?, updated_at = ? WHERE slug = ?",
                    (now, now, source_slug),
                )
                await conn.execute("DELETE FROM atlas_nodes_fts WHERE slug = ?", (source_slug,))
                await conn.execute("DELETE FROM atlas_embeddings WHERE node_slug = ?", (source_slug,))
                self._unlink_node(journal, source_slug)
                await self._refresh_index_conn(conn, journal)
                self._log(
                    journal,
                    "node.merge",
                    f"[[{source_slug}]] -> [[{target_slug}|{target['title']}]]: {reason.strip()}",
                )

                merged_row = await (await conn.execute("SELECT * FROM atlas_nodes WHERE slug = ?", (target_slug,))).fetchone()
                assert merged_row is not None
                merged_node = _node_from_row(merged_row)

        await self._announce(
            "atlas.node.changed",
            {"slug": merged_node["slug"], "action": "updated", "version": merged_node["version"], "kind": merged_node["kind"]},
        )
        await self._announce(
            "atlas.node.changed",
            {"slug": source_slug, "action": "deleted", "version": source["version"], "kind": source["kind"]},
        )
        for item in other_updated:
            await self._announce(
                "atlas.node.changed",
                {"slug": item["slug"], "action": "updated", "version": item["version"], "kind": item["kind"]},
            )
        return merged_node

    async def get_node(self, slug: str, *, include_sensitive: bool = False) -> dict[str, Any] | None:
        validate_slug(slug)
        shield = "" if include_sensitive else " AND sensitivity != 'sensitive'"
        row = await self.db.fetchone(
            f"SELECT * FROM atlas_nodes WHERE slug = ? AND deleted_at IS NULL{shield}",
            (slug,),
        )
        return _node_from_row(row) if row is not None else None

    async def list_nodes(
        self,
        *,
        kinds: Sequence[str] | None = None,
        cluster_id: str | None = None,
        sensitivity: str | None = None,
        include_sensitive: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses = ["deleted_at IS NULL"]
        params: list[Any] = []
        if not include_sensitive:
            clauses.append("sensitivity != 'sensitive'")
        if sensitivity is not None:
            if sensitivity not in VALID_SENSITIVITIES:
                raise AtlasError(f"Unsupported sensitivity: {sensitivity!r}")
            clauses.append("sensitivity = ?")
            params.append(sensitivity)
        if kinds:
            clean_kinds = [k for k in kinds if k in VALID_KINDS]
            if not clean_kinds:
                return []
            placeholders = ", ".join("?" for _ in clean_kinds)
            clauses.append(f"kind IN ({placeholders})")
            params.extend(clean_kinds)
        if cluster_id is not None:
            clauses.append("cluster_id = ?")
            params.append(cluster_id)

        where_sql = " AND ".join(clauses)
        params.extend([limit, offset])
        rows = await self.db.fetchall(
            f"SELECT * FROM atlas_nodes WHERE {where_sql} ORDER BY updated_at DESC, slug ASC LIMIT ? OFFSET ?",
            params,
        )
        return [_node_from_row(r) for r in rows]

    async def search_nodes(
        self,
        query: str,
        *,
        kinds: Sequence[str] | None = None,
        cluster_id: str | None = None,
        include_sensitive: bool = False,
        limit: int = 12,
    ) -> list[dict[str, Any]]:
        escaped = fts_query(query)
        if not escaped:
            return []

        clauses = ["atlas_nodes_fts MATCH ?", "n.deleted_at IS NULL"]
        params: list[Any] = [escaped]
        if not include_sensitive:
            clauses.append("n.sensitivity != 'sensitive'")
        if kinds:
            clean_kinds = [k for k in kinds if k in VALID_KINDS]
            if not clean_kinds:
                return []
            placeholders = ", ".join("?" for _ in clean_kinds)
            clauses.append(f"n.kind IN ({placeholders})")
            params.extend(clean_kinds)
        if cluster_id is not None:
            clauses.append("n.cluster_id = ?")
            params.append(cluster_id)

        where_sql = " AND ".join(clauses)
        params.append(limit)
        rows = await self.db.fetchall(
            f"""
            SELECT n.*, bm25(atlas_nodes_fts, 0.0, 4.0, 3.0, 2.0, 1.0) AS rank
            FROM atlas_nodes_fts f
            JOIN atlas_nodes n ON n.slug = f.slug
            WHERE {where_sql}
            ORDER BY rank ASC, n.updated_at DESC
            LIMIT ?
            """,
            params,
        )
        results: list[dict[str, Any]] = []
        for row in rows:
            node = _node_from_row(row)
            node["score"] = float(row["rank"])
            results.append(node)
        return results

    # -- listings the mode's pages read ------------------------------------------------------------

    async def list_node_page(
        self,
        *,
        kinds: Sequence[str] | None = None,
        cluster_id: str | None = None,
        sensitivity: str | None = None,
        title_filter: str = "",
        since: str | None = None,
        sort: str = "updated",
        include_sensitive: bool = False,
        archived: bool = False,
        limit: int = 200,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """One page of live nodes and the count of all that match. ``cluster_id="none"`` is the nodes
        without a cluster; ``title_filter`` is a case-insensitive substring of the title or an alias;
        ``archived`` lists the archived pages instead of the others."""
        clauses = ["n.deleted_at IS NULL", ARCHIVED_SQL.format(t="n.") if archived else f"NOT {ARCHIVED_SQL.format(t='n.')}"]
        params: list[Any] = []
        if not include_sensitive:
            clauses.append("n.sensitivity != 'sensitive'")
        if kinds:
            clauses.append(f"n.kind IN ({', '.join('?' for _ in kinds)})")
            params.extend(kinds)
        if cluster_id == "none":
            clauses.append("n.cluster_id IS NULL")
        elif cluster_id:
            clauses.append("n.cluster_id = ?")
            params.append(cluster_id)
        if sensitivity:
            clauses.append("n.sensitivity = ?")
            params.append(sensitivity)
        if since:
            clauses.append("n.updated_at >= ?")
            params.append(since)
        # The title filter is matched in Python: SQLite's lower() folds ASCII only, so a Cyrillic title
        # typed in another case, or with ё for е, would not be found by LIKE.
        needle = title_filter.strip().lower().replace("ё", "е")
        where_sql = " AND ".join(clauses)
        order = "n.title COLLATE NOCASE ASC, n.slug ASC" if sort == "title" else "n.updated_at DESC, n.slug ASC"
        rows = await self.db.fetchall(f"SELECT n.* FROM atlas_nodes n WHERE {where_sql} ORDER BY {order}", params)
        nodes = [_node_from_row(r) for r in rows]
        if needle:
            def folded(text: str) -> str:
                return text.lower().replace("ё", "е")

            nodes = [n for n in nodes if needle in folded(n["title"]) or any(needle in folded(a) for a in n["aliases"])]
        return nodes[offset: offset + limit], len(nodes)

    async def edges_touching(self, slug: str, *, include_sensitive: bool = False) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """``(backlinks, outgoing)`` of a page: edges whose other end is a live page the caller may see."""
        shield = "" if include_sensitive else "AND o.sensitivity != 'sensitive'"
        back = await self.db.fetchall(
            f"""SELECT e.* FROM atlas_edges e JOIN atlas_nodes o ON o.slug = e.from_slug
                WHERE e.to_slug = ? AND o.deleted_at IS NULL {shield} ORDER BY e.created_at DESC""",
            (slug,),
        )
        out = await self.db.fetchall(
            f"""SELECT e.* FROM atlas_edges e JOIN atlas_nodes o ON o.slug = e.to_slug
                WHERE e.from_slug = ? AND o.deleted_at IS NULL {shield} ORDER BY e.created_at DESC""",
            (slug,),
        )
        return [_edge_from_row(r) for r in back], [_edge_from_row(r) for r in out]

    async def get_edge(self, edge_id: str) -> dict[str, Any] | None:
        row = await self.db.fetchone("SELECT * FROM atlas_edges WHERE id = ?", (edge_id,))
        return _edge_from_row(row) if row is not None else None

    async def node_lites(self, slugs: Sequence[str], *, include_sensitive: bool = False) -> dict[str, dict[str, Any]]:
        """``{slug: {slug, title, kind, sensitivity, updated_at}}`` for the live pages among ``slugs``."""
        if not slugs:
            return {}
        shield = "" if include_sensitive else "AND sensitivity != 'sensitive'"
        found: dict[str, dict[str, Any]] = {}
        unique = list(dict.fromkeys(slugs))
        for start in range(0, len(unique), 500):
            chunk = unique[start: start + 500]
            rows = await self.db.fetchall(
                f"""SELECT slug, title, kind, sensitivity, updated_at FROM atlas_nodes
                    WHERE slug IN ({', '.join('?' for _ in chunk)}) AND deleted_at IS NULL {shield}""",
                tuple(chunk),
            )
            found.update({str(r["slug"]): {k: r[k] for k in ("slug", "title", "kind", "sensitivity", "updated_at")} for r in rows})
        return found

    async def link_targets(self, *, include_sensitive: bool = False) -> list[dict[str, Any]]:
        """Every live page, small: ``{slug, title, aliases, kind, sensitivity, updated_at}``, for resolving
        wikilinks and for the candidate search's alias hits."""
        shield = "" if include_sensitive else "AND sensitivity != 'sensitive'"
        rows = await self.db.fetchall(
            f"SELECT slug, title, aliases_json, kind, sensitivity, updated_at FROM atlas_nodes WHERE deleted_at IS NULL {shield} ORDER BY slug"
        )
        return [
            {"slug": str(r["slug"]), "title": str(r["title"]), "aliases": [str(a) for a in _json_loads(r["aliases_json"], [])],
             "kind": str(r["kind"]), "sensitivity": str(r["sensitivity"]), "updated_at": str(r["updated_at"])}
            for r in rows
        ]

    async def graph_view(
        self,
        *,
        kinds: Sequence[str] | None = None,
        cluster_id: str | None = None,
        relations: Sequence[str] | None = None,
        only: Sequence[str] | None = None,
        include_sensitive: bool = False,
        limit: int = 1500,
    ) -> dict[str, Any]:
        """The graph as the map draws it: the ``limit`` live pages of highest degree (or the pages in
        ``only``), each with its degree, and the edges whose both ends are in the answer."""
        shield = "" if include_sensitive else "AND n.sensitivity != 'sensitive'"
        relation_sql = ""
        relation_params: list[Any] = []
        if relations:
            relation_sql = f"AND e.relation IN ({', '.join('?' for _ in relations)})"
            relation_params = list(relations)
        live_edges_sql = f"""
            SELECT e.* FROM atlas_edges e
            JOIN atlas_nodes a ON a.slug = e.from_slug AND a.deleted_at IS NULL {shield.replace('n.', 'a.')}
            JOIN atlas_nodes b ON b.slug = e.to_slug AND b.deleted_at IS NULL {shield.replace('n.', 'b.')}
            WHERE 1 {relation_sql}
        """
        edges = [_edge_from_row(r) for r in await self.db.fetchall(live_edges_sql, relation_params)]
        degree: dict[str, int] = {}
        for edge in edges:
            degree[edge["from_slug"]] = degree.get(edge["from_slug"], 0) + 1
            degree[edge["to_slug"]] = degree.get(edge["to_slug"], 0) + 1
        clauses = ["n.deleted_at IS NULL", f"NOT {ARCHIVED_SQL.format(t='n.')}"]
        params: list[Any] = []
        if not include_sensitive:
            clauses.append("n.sensitivity != 'sensitive'")
        if kinds:
            clauses.append(f"n.kind IN ({', '.join('?' for _ in kinds)})")
            params.extend(kinds)
        if cluster_id:
            clauses.append("n.cluster_id = ?")
            params.append(cluster_id)
        rows = await self.db.fetchall(
            f"SELECT n.slug, n.title, n.kind, n.cluster_id, n.sensitivity, n.updated_at FROM atlas_nodes n WHERE {' AND '.join(clauses)}",
            params,
        )
        total_nodes = len(rows)
        pool = [dict(r) | {"degree": degree.get(str(r["slug"]), 0)} for r in rows]
        if only is not None:
            order = {slug: i for i, slug in enumerate(only)}
            pool = sorted((n for n in pool if n["slug"] in order), key=lambda n: order[n["slug"]])
        else:
            pool.sort(key=lambda n: (-n["degree"], n["slug"]))
        chosen = pool[:limit]
        names = {n["slug"] for n in chosen}
        kept = [e for e in edges if e["from_slug"] in names and e["to_slug"] in names]
        return {"nodes": chosen, "edges": kept, "total_nodes": total_nodes, "total_edges": len(edges), "truncated": len(chosen) < len(pool)}

    async def counts(self, *, include_sensitive: bool = False) -> dict[str, Any]:
        """``{nodes, edges, raws, clusters, kinds: {kind: n}}`` over what the caller may see."""
        shield = "" if include_sensitive else "AND sensitivity != 'sensitive'"
        kinds = {str(r["kind"]): int(r["n"]) for r in await self.db.fetchall(
            f"SELECT kind, COUNT(*) AS n FROM atlas_nodes WHERE deleted_at IS NULL {shield} GROUP BY kind")}
        edge_shield = "" if include_sensitive else "AND a.sensitivity != 'sensitive' AND b.sensitivity != 'sensitive'"
        edges = await self.db.fetchone(
            f"""SELECT COUNT(*) AS n FROM atlas_edges e JOIN atlas_nodes a ON a.slug = e.from_slug JOIN atlas_nodes b ON b.slug = e.to_slug
                WHERE a.deleted_at IS NULL AND b.deleted_at IS NULL {edge_shield}"""
        )
        raw_where = "" if include_sensitive else f"WHERE NOT ({_SENSITIVE_RAW_SQL})"
        raws = await self.db.fetchone(f"SELECT COUNT(*) AS n, COALESCE(SUM(size), 0) AS bytes FROM atlas_raw_items r {raw_where}")
        clusters = await self.db.fetchone("SELECT COUNT(*) AS n FROM atlas_clusters")
        return {
            "nodes": sum(kinds.values()), "edges": int(edges["n"]) if edges else 0, "raws": int(raws["n"]) if raws else 0,
            "raw_bytes": int(raws["bytes"]) if raws else 0, "clusters": int(clusters["n"]) if clusters else 0,
            "kinds": {kind: kinds.get(kind, 0) for kind in VALID_KINDS},
        }

    async def list_raw_page(
        self, *, source_kind: str | None = None, mime_group: str | None = None, include_sensitive: bool = False,
        limit: int = 60, offset: int = 0,
    ) -> tuple[list[RawItemResult], int]:
        """Raw items newest first, one page and the count. ``mime_group`` is image, audio, pdf or other."""
        clauses: list[str] = []
        params: list[Any] = []
        if source_kind:
            clauses.append("r.source_kind = ?")
            params.append(source_kind)
        if mime_group in ("image", "audio"):
            clauses.append("r.mime LIKE ?")
            params.append(f"{mime_group}/%")
        elif mime_group == "pdf":
            clauses.append("r.mime = 'application/pdf'")
        elif mime_group == "other":
            clauses.append("r.mime NOT LIKE 'image/%' AND r.mime NOT LIKE 'audio/%' AND r.mime != 'application/pdf'")
        if not include_sensitive:
            clauses.append(f"NOT ({_SENSITIVE_RAW_SQL})")
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        total = await self.db.fetchone(f"SELECT COUNT(*) AS n FROM atlas_raw_items r {where_sql}", params)
        rows = await self.db.fetchall(
            f"SELECT * FROM atlas_raw_items r {where_sql} ORDER BY r.created_at DESC, r.id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        )
        return [_raw_from_row(r) for r in rows], int(total["n"]) if total else 0

    async def raw_by_ref(self, ref: str, *, include_sensitive: bool = False) -> RawItemResult | None:
        """A raw item named the way a page's ``raw_refs`` names it: by id or by vault path."""
        found = await self.get_raw_item(ref, include_sensitive=include_sensitive)
        if found is not None:
            return found
        row = await self.db.fetchone("SELECT id FROM atlas_raw_items WHERE path = ?", (ref,))
        return await self.get_raw_item(str(row["id"]), include_sensitive=include_sensitive) if row is not None else None

    async def nodes_citing_raw(self, raw: RawItemResult, *, include_sensitive: bool = False) -> list[dict[str, Any]]:
        """``{slug, title, kind, sensitivity}`` of the live pages that cite a raw item by id or path."""
        shield = "" if include_sensitive else "AND n.sensitivity != 'sensitive'"
        rows = await self.db.fetchall(
            f"""SELECT DISTINCT n.slug, n.title, n.kind, n.sensitivity FROM atlas_nodes n, json_each(n.raw_refs_json) ref
                WHERE n.deleted_at IS NULL {shield} AND (ref.value = ? OR ref.value = ?) ORDER BY n.title""",
            (raw.id, raw.path),
        )
        return [dict(r) for r in rows]

    async def raw_is_sensitive_only(self, raw_id: str) -> bool:
        """True when every page standing on the raw item is sensitive (the bytes are then never cached)."""
        row = await self.db.fetchone(f"SELECT 1 FROM atlas_raw_items r WHERE r.id = ? AND {_SENSITIVE_RAW_SQL}", (raw_id,))
        return row is not None

    async def list_lint_page(self, *, status: str | None = "open", kind: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        """Lint issues with the titles of the pages they name (``primary_title``, ``secondary_title``)."""
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("i.status = ?")
            params.append(status)
        if kind:
            clauses.append("i.kind = ?")
            params.append(kind)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = await self.db.fetchall(
            f"""SELECT i.*, a.title AS primary_title, b.title AS secondary_title FROM atlas_lint_issues i
                LEFT JOIN atlas_nodes a ON a.slug = i.primary_slug LEFT JOIN atlas_nodes b ON b.slug = i.secondary_slug
                {where_sql} ORDER BY i.created_at DESC LIMIT ?""",
            (*params, limit),
        )
        out = []
        for row in rows:
            issue = _lint_from_row(row)
            issue["primary_title"] = row["primary_title"] or issue["primary_slug"]
            issue["secondary_title"] = row["secondary_title"] if issue["secondary_slug"] else None
            out.append(issue)
        return out

    async def get_lint_issue(self, issue_id: str) -> dict[str, Any] | None:
        row = await self.db.fetchone("SELECT * FROM atlas_lint_issues WHERE id = ?", (issue_id,))
        return _lint_from_row(row) if row is not None else None

    async def embedding_vectors(self, model: str, *, include_sensitive: bool = False) -> dict[str, list[float]]:
        """Every live page's vector of ``model``, the sensitive ones only when asked for, in SQL."""
        shield = "" if include_sensitive else " AND n.sensitivity != 'sensitive'"
        rows = await self.db.fetchall(
            f"""SELECT e.node_slug, e.dimension, e.vector FROM atlas_embeddings e
                JOIN atlas_nodes n ON n.slug = e.node_slug WHERE n.deleted_at IS NULL AND e.model = ?{shield}""",
            (model,),
        )
        out: dict[str, list[float]] = {}
        for row in rows:
            blob, dimension = bytes(row["vector"]), int(row["dimension"])
            if dimension and len(blob) == dimension * 4:
                out[str(row["node_slug"])] = list(struct.unpack(f"<{dimension}f", blob))
        return out

    async def search_any(self, terms: Sequence[str], *, include_sensitive: bool = False, limit: int = 24) -> list[str]:
        """Pages matching any of ``terms`` (each a prefix), best first. :meth:`search_nodes` requires every
        word, which is right for a search box and finds nothing for a paragraph."""
        clean = [t.replace('"', "") for t in terms if t.replace('"', "").strip()]
        if not clean:
            return []
        match = " OR ".join(f'"{t}"*' for t in clean)
        shield = "" if include_sensitive else " AND n.sensitivity != 'sensitive'"
        rows = await self.db.fetchall(
            f"""SELECT n.slug, bm25(atlas_nodes_fts, 0.0, 4.0, 3.0, 2.0, 1.0) AS rank
                FROM atlas_nodes_fts f JOIN atlas_nodes n ON n.slug = f.slug
                WHERE atlas_nodes_fts MATCH ? AND n.deleted_at IS NULL{shield}
                ORDER BY rank ASC, n.slug ASC LIMIT ?""",
            (match, limit),
        )
        return [str(r["slug"]) for r in rows]

    async def earlier_drop_of_raw(self, raw_id: str, drop_id: str) -> str | None:
        """The earliest other finished drop of the same raw item that made pages."""
        row = await self.db.fetchone(
            """SELECT id FROM atlas_drops WHERE raw_id = ? AND id != ? AND status = 'done' AND created_nodes_json != '[]'
               ORDER BY created_at ASC LIMIT 1""",
            (raw_id, drop_id),
        )
        return str(row["id"]) if row is not None else None

    async def edge_exists(self, from_slug: str, to_slug: str, relation: str) -> bool:
        row = await self.db.fetchone(
            "SELECT 1 FROM atlas_edges WHERE from_slug = ? AND to_slug = ? AND relation = ?", (from_slug, to_slug, relation)
        )
        return row is not None

    async def graph_rows(self, *, include_sensitive: bool = False) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Every live page (slug, kind, title, summary, sensitivity, cluster_id, updated_at) and every edge
        between two live pages, the sensitive ones only when asked for, in SQL."""
        shield = "" if include_sensitive else " AND sensitivity != 'sensitive'"
        nodes = await self.db.fetchall(
            f"SELECT slug, kind, title, summary, sensitivity, cluster_id, updated_at FROM atlas_nodes WHERE deleted_at IS NULL{shield}"
        )
        edge_shield = "" if include_sensitive else " AND nf.sensitivity != 'sensitive' AND nt.sensitivity != 'sensitive'"
        edges = await self.db.fetchall(
            f"""SELECT e.id, e.from_slug, e.to_slug, e.relation, e.why, e.confidence FROM atlas_edges e
                JOIN atlas_nodes nf ON nf.slug = e.from_slug JOIN atlas_nodes nt ON nt.slug = e.to_slug
                WHERE nf.deleted_at IS NULL AND nt.deleted_at IS NULL{edge_shield} ORDER BY e.id"""
        )
        return [dict(r) for r in nodes], [dict(r) for r in edges]

    async def graph_totals(self) -> tuple[int, int]:
        """``(edges, clusters)`` in all, for an ``atlas.graph.changed`` announcement."""
        edges = await self.db.fetchone("SELECT COUNT(*) AS c FROM atlas_edges")
        clusters = await self.db.fetchone("SELECT COUNT(*) AS c FROM atlas_clusters")
        return (int(edges["c"]) if edges else 0, int(clusters["c"]) if clusters else 0)

    async def lint_pages(self) -> dict[str, dict[str, Any]]:
        """Every live page with its body and aliases, for the hygiene checks."""
        rows = await self.db.fetchall(
            "SELECT slug, kind, title, summary, body_md, aliases_json, sensitivity, updated_at FROM atlas_nodes WHERE deleted_at IS NULL"
        )
        pages: dict[str, dict[str, Any]] = {}
        for row in rows:
            page = dict(row)
            aliases = _json_loads(page.pop("aliases_json"), [])
            page["aliases"] = [str(a) for a in aliases if isinstance(a, str)] if isinstance(aliases, list) else []
            pages[str(row["slug"])] = page
        return pages

    async def date_reminders(self) -> list[tuple[str, str]]:
        """``(page, date)`` of every date reminder still standing (active, pending or fired)."""
        rows = await self.db.fetchall(
            "SELECT node_slug, trigger_value FROM atlas_reminders WHERE trigger_kind = 'date' AND status IN ('active', 'pending', 'fired')"
        )
        return [(str(r["node_slug"]), str(r["trigger_value"])) for r in rows]

    async def known_lint_issues(self) -> list[dict[str, Any]]:
        """Open and dismissed issues as raw rows (``payload_json`` undecoded), for deduplicating a lint pass."""
        rows = await self.db.fetchall(
            "SELECT id, kind, primary_slug, secondary_slug, status, payload_json FROM atlas_lint_issues WHERE status IN ('open', 'dismissed')"
        )
        return [dict(r) for r in rows]

    async def drop_counts(self) -> dict[str, int]:
        """Drops per status, for the Archivist's turn context."""
        rows = await self.db.fetchall("SELECT status, COUNT(*) AS c FROM atlas_drops GROUP BY status")
        return {str(r["status"]): int(r["c"]) for r in rows}

    async def open_lint_counts(self) -> dict[str, int]:
        """Open issues per kind."""
        rows = await self.db.fetchall("SELECT kind, COUNT(*) AS c FROM atlas_lint_issues WHERE status = 'open' GROUP BY kind")
        return {str(r["kind"]): int(r["c"]) for r in rows}

    async def put_embedding(
        self, slug: str, vector: Sequence[float], *, model: str, content_hash: str = ""
    ) -> None:
        """Store the page's vector for ``model``, replacing the one it had.

        ``content_hash`` is what the vector was computed from; passing the page's ``file_hash`` lets
        :meth:`list_stale_embeddings` find the pages edited since. Vectors are kept as little-endian
        float32 and normalised here, so the search is a plain dot product.
        """
        import numpy as np  # Lazy: the tensor runtime is an optional extra; the rest of the store works without it.

        validate_slug(slug)
        if not model.strip():
            raise AtlasError("Embedding model must be named")
        values = np.asarray(list(vector), dtype=np.float32)
        if values.ndim != 1 or values.size == 0:
            raise AtlasError("Embedding vector must be a non-empty list of numbers")
        norm = float(np.linalg.norm(values))
        if not math.isfinite(norm) or norm == 0.0:
            raise AtlasError("Embedding vector must be finite and not all zeros")
        blob = (values / norm).astype("<f4").tobytes()
        async with self.db.transaction() as conn:
            live = await (
                await conn.execute("SELECT 1 FROM atlas_nodes WHERE slug = ? AND deleted_at IS NULL", (slug,))
            ).fetchone()
            if live is None:
                raise AtlasNotFound(f"Atlas node not found: {slug}")
            await conn.execute(
                """
                INSERT INTO atlas_embeddings(node_slug, model, dimension, content_hash, vector, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(node_slug) DO UPDATE SET
                    model = excluded.model,
                    dimension = excluded.dimension,
                    content_hash = excluded.content_hash,
                    vector = excluded.vector,
                    updated_at = excluded.updated_at
                """,
                (slug, model, int(values.size), content_hash, blob, _now_iso()),
            )

    async def get_embedding(self, slug: str, *, include_sensitive: bool = False) -> dict[str, Any] | None:
        import numpy as np  # Lazy: the tensor runtime is an optional extra; the rest of the store works without it.

        validate_slug(slug)
        shield = "" if include_sensitive else " AND n.sensitivity != 'sensitive'"
        row = await self.db.fetchone(
            "SELECT e.* FROM atlas_embeddings e JOIN atlas_nodes n ON n.slug = e.node_slug"
            f" WHERE e.node_slug = ? AND n.deleted_at IS NULL{shield}",
            (slug,),
        )
        if row is None:
            return None
        return {
            "slug": str(row["node_slug"]),
            "model": str(row["model"]),
            "dimension": int(row["dimension"]),
            "content_hash": str(row["content_hash"]),
            "vector": np.frombuffer(bytes(row["vector"]), dtype="<f4").tolist(),
            "updated_at": str(row["updated_at"]),
        }

    async def list_stale_embeddings(self, model: str, *, limit: int = 100) -> list[dict[str, Any]]:
        """Live pages with no vector for ``model``, or one computed from other content than the page's
        ``file_hash``: the work list for whatever computes the vectors. Sensitive pages are listed too,
        since the vectors never leave the host and the search filters them per caller."""
        rows = await self.db.fetchall(
            """
            SELECT n.slug, n.file_hash FROM atlas_nodes n
            LEFT JOIN atlas_embeddings e ON e.node_slug = n.slug
            WHERE n.deleted_at IS NULL
              AND (e.node_slug IS NULL OR e.model != ? OR e.content_hash != n.file_hash)
            ORDER BY n.updated_at DESC
            LIMIT ?
            """,
            (model, limit),
        )
        return [{"slug": str(r["slug"]), "file_hash": str(r["file_hash"])} for r in rows]

    async def search_hybrid(
        self,
        query: str,
        *,
        query_vector: Sequence[float] | None = None,
        model: str | None = None,
        kinds: Sequence[str] | None = None,
        cluster_id: str | None = None,
        include_sensitive: bool = False,
        limit: int = 12,
        candidates: int = 50,
        rrf_k: int = 60,
        f: NodeFilter | None = None,
    ) -> list[dict[str, Any]]:
        """Full-text, alias and vector rankings merged by reciprocal rank fusion.

        Each ranking takes its ``candidates`` best pages, with the shield, the kinds and the cluster in
        its own SQL; a page's score is the sum of ``1 / (rrf_k + rank)`` over the rankings it is in, so
        higher is better (unlike :meth:`search_nodes`, whose ``score`` is a BM25 rank where lower is
        better). Without ``query_vector`` the vector ranking is left out. The vector ranking reads only
        vectors of ``model`` with the query's dimension: a vector from another model is not comparable.
        Every result carries ``fts_rank``, ``alias_rank`` and ``vector_score`` (None where absent).
        """
        import numpy as np  # Lazy: the tensor runtime is an optional extra; the rest of the store works without it.

        if limit < 1:
            return []
        clean_kinds: list[str] | None = None
        if kinds:
            clean_kinds = [k for k in kinds if k in VALID_KINDS]
            if not clean_kinds:
                return []
        filters: list[str] = ["n.deleted_at IS NULL", f"NOT {ARCHIVED_SQL.format(t='n.')}"]
        filter_params: list[Any] = []
        if not include_sensitive:
            filters.append("n.sensitivity != 'sensitive'")
        if clean_kinds:
            filters.append(f"n.kind IN ({', '.join('?' for _ in clean_kinds)})")
            filter_params.extend(clean_kinds)
        if cluster_id is not None:
            filters.append("n.cluster_id = ?")
            filter_params.append(cluster_id)
        where_sql = " AND ".join(filters)

        rankings: dict[str, list[str]] = {}
        fts_expression = fts_query(query)
        if fts_expression:
            rows = await self.db.fetchall(
                f"""
                SELECT n.slug FROM atlas_nodes_fts f JOIN atlas_nodes n ON n.slug = f.slug
                WHERE atlas_nodes_fts MATCH ? AND {where_sql}
                ORDER BY bm25(atlas_nodes_fts, 0.0, 4.0, 3.0, 2.0, 1.0) ASC LIMIT ?
                """,
                [fts_expression, *filter_params, candidates],
            )
            rankings["fts"] = [str(r["slug"]) for r in rows]
            words = [w.replace('"', "") for w in _WORD_RE.findall(query)]
            if words:
                # The whole query as one phrase in the alias column: "Токио" finds the page whose
                # alias it is even when the body never says the word.
                rows = await self.db.fetchall(
                    f"""
                    SELECT n.slug FROM atlas_nodes_fts f JOIN atlas_nodes n ON n.slug = f.slug
                    WHERE atlas_nodes_fts MATCH ? AND {where_sql}
                    ORDER BY bm25(atlas_nodes_fts, 0.0, 0.0, 1.0, 0.0, 0.0) ASC LIMIT ?
                    """,
                    [f'aliases : "{" ".join(words)}"', *filter_params, candidates],
                )
                rankings["alias"] = [str(r["slug"]) for r in rows]

        vector_scores: dict[str, float] = {}
        if query_vector is not None:
            probe = np.asarray(list(query_vector), dtype=np.float32)
            norm = float(np.linalg.norm(probe)) if probe.ndim == 1 and probe.size else 0.0
            if math.isfinite(norm) and norm > 0.0:
                probe = probe / norm
                model_sql = " AND e.model = ?" if model else ""
                rows = await self.db.fetchall(
                    f"""
                    SELECT e.node_slug, e.vector FROM atlas_embeddings e JOIN atlas_nodes n ON n.slug = e.node_slug
                    WHERE e.dimension = ?{model_sql} AND {where_sql}
                    """,
                    [int(probe.size), *([model] if model else []), *filter_params],
                )
                if rows:
                    matrix = np.frombuffer(b"".join(bytes(r["vector"]) for r in rows), dtype="<f4").reshape(len(rows), -1)
                    scores = matrix @ probe
                    take = min(candidates, len(rows))
                    best = np.argpartition(-scores, take - 1)[:take]
                    best = best[np.argsort(-scores[best])]
                    rankings["vector"] = [str(rows[i]["node_slug"]) for i in best]
                    vector_scores = {str(rows[i]["node_slug"]): float(scores[i]) for i in best}

        fused: dict[str, float] = {}
        positions: dict[str, dict[str, int]] = {}
        for name, slugs in rankings.items():
            for rank, slug in enumerate(slugs, start=1):
                fused[slug] = fused.get(slug, 0.0) + 1.0 / (rrf_k + rank)
                positions.setdefault(slug, {})[name] = rank
        ordered = sorted(fused, key=lambda slug: (-fused[slug], slug))[:limit]
        if not ordered:
            return []
        rows = await self.db.fetchall(
            f"SELECT n.* FROM atlas_nodes n WHERE n.slug IN ({', '.join('?' for _ in ordered)}) AND {where_sql}",
            [*ordered, *filter_params],
        )
        by_slug = {str(r["slug"]): _node_from_row(r) for r in rows}
        results: list[dict[str, Any]] = []
        for slug in ordered:
            node = by_slug.get(slug)
            if node is None:
                continue
            node["score"] = fused[slug]
            node["fts_rank"] = positions[slug].get("fts")
            node["alias_rank"] = positions[slug].get("alias")
            node["vector_score"] = vector_scores.get(slug)
            results.append(node)
        return results

    async def link_nodes(
        self,
        from_slug: str,
        to_slug: str,
        relation: str,
        why: str,
        confidence: float = 0.9,
        raw_id: str | None = None,
    ) -> dict[str, Any]:
        if relation not in VALID_RELATIONS:
            raise AtlasError(f"Unsupported edge relation: {relation!r}")
        if not why or not why.strip():
            raise AtlasError("Edge 'why' explanation must not be empty")
        validate_slug(from_slug)
        validate_slug(to_slug)
        if from_slug == to_slug:
            raise AtlasError("Self-loop edges are not allowed")

        clean_why = why.strip()
        now = _now_iso()
        edge_id = _new_id()

        async with self.db.transaction() as conn:
            src = await (
                await conn.execute("SELECT 1 FROM atlas_nodes WHERE slug = ? AND deleted_at IS NULL", (from_slug,))
            ).fetchone()
            tgt = await (
                await conn.execute("SELECT 1 FROM atlas_nodes WHERE slug = ? AND deleted_at IS NULL", (to_slug,))
            ).fetchone()
            if src is None:
                raise AtlasNotFound(f"Source node not found: {from_slug}")
            if tgt is None:
                raise AtlasNotFound(f"Target node not found: {to_slug}")

            await conn.execute(
                """
                INSERT INTO atlas_edges(id, from_slug, to_slug, relation, why, confidence, raw_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(from_slug, to_slug, relation) DO UPDATE SET
                    why = excluded.why,
                    confidence = excluded.confidence,
                    raw_id = COALESCE(excluded.raw_id, atlas_edges.raw_id)
                """,
                (edge_id, from_slug, to_slug, relation, clean_why, float(confidence), raw_id, now),
            )
            row = await (
                await conn.execute(
                    "SELECT * FROM atlas_edges WHERE from_slug = ? AND to_slug = ? AND relation = ?",
                    (from_slug, to_slug, relation),
                )
            ).fetchone()
            assert row is not None
            edge = _edge_from_row(row)
            edge_count_row = await (await conn.execute("SELECT COUNT(*) AS c FROM atlas_edges")).fetchone()
            cluster_count_row = await (await conn.execute("SELECT COUNT(*) AS c FROM atlas_clusters")).fetchone()
            edge_count = int(edge_count_row["c"]) if edge_count_row else 0
            cluster_count = int(cluster_count_row["c"]) if cluster_count_row else 0

        await self._announce(
            "atlas.graph.changed",
            {"edge_count": edge_count, "cluster_count": cluster_count, "reason": f"link:{relation}"},
        )
        return edge

    async def unlink_nodes(self, from_slug: str, to_slug: str, relation: str) -> bool:
        validate_slug(from_slug)
        validate_slug(to_slug)
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "DELETE FROM atlas_edges WHERE from_slug = ? AND to_slug = ? AND relation = ?",
                (from_slug, to_slug, relation),
            )
            deleted = cur.rowcount > 0
        return deleted

    async def neighbors(
        self,
        slug: str,
        depth: int = 2,
        relations: Sequence[str] | None = None,
        *,
        include_sensitive: bool = False,
    ) -> dict[str, Any]:
        if depth < 1:
            raise AtlasError("Neighbor traversal depth must be >= 1")
        bounded_depth = min(depth, 4)

        root = await self.get_node(slug, include_sensitive=include_sensitive)
        if root is None:
            return {"nodes": [], "edges": []}

        clean_relations: list[str] | None = None
        if relations is not None:
            clean_relations = [r for r in relations if r in VALID_RELATIONS]
            if not clean_relations:
                return {"nodes": [root], "edges": []}

        visited_nodes: dict[str, dict[str, Any]] = {slug: root}
        seen_edges: dict[str, dict[str, Any]] = {}
        frontier: list[str] = [slug]

        shield_sql = "" if include_sensitive else " AND nf.sensitivity != 'sensitive' AND nt.sensitivity != 'sensitive'"
        rel_sql = ""
        if clean_relations is not None:
            rel_placeholders = ", ".join("?" for _ in clean_relations)
            rel_sql = f" AND e.relation IN ({rel_placeholders})"

        for _ in range(bounded_depth):
            if not frontier:
                break
            placeholders = ", ".join("?" for _ in frontier)
            params: list[Any] = [*frontier, *frontier]
            if clean_relations is not None:
                params.extend(clean_relations)

            edge_rows = await self.db.fetchall(
                f"""
                SELECT e.*
                FROM atlas_edges e
                JOIN atlas_nodes nf ON nf.slug = e.from_slug
                JOIN atlas_nodes nt ON nt.slug = e.to_slug
                WHERE (e.from_slug IN ({placeholders}) OR e.to_slug IN ({placeholders}))
                  AND nf.deleted_at IS NULL
                  AND nt.deleted_at IS NULL
                  {shield_sql}
                  {rel_sql}
                ORDER BY e.created_at ASC, e.id ASC
                """,
                params,
            )
            next_slugs: list[str] = []
            for edge_row in edge_rows:
                edge = _edge_from_row(edge_row)
                seen_edges[edge["id"]] = edge
                for endpoint in (edge["from_slug"], edge["to_slug"]):
                    if endpoint not in visited_nodes and endpoint not in next_slugs:
                        next_slugs.append(endpoint)
            if not next_slugs:
                frontier = []
                break
            node_placeholders = ", ".join("?" for _ in next_slugs)
            node_shield = "" if include_sensitive else " AND sensitivity != 'sensitive'"
            node_rows = await self.db.fetchall(
                f"SELECT * FROM atlas_nodes WHERE slug IN ({node_placeholders}) AND deleted_at IS NULL{node_shield}",
                next_slugs,
            )
            added: list[str] = []
            for node_row in node_rows:
                node = _node_from_row(node_row)
                visited_nodes[node["slug"]] = node
                added.append(node["slug"])
            frontier = added

        return {
            "nodes": list(visited_nodes.values()),
            "edges": list(seen_edges.values()),
        }

    def _file_still_has(self, slug: str, disk_hash: str) -> bool:
        try:
            return content_sha256(wiki_path_for(self.vault_dir, slug).read_bytes()) == disk_hash
        except OSError:
            return False

    async def apply_external_edit(
        self,
        slug: str,
        frontmatter: Mapping[str, Any],
        body_md: str,
        disk_hash: str,
    ) -> bool:
        validate_slug(slug)
        now = _now_iso()

        async with self._vault_write() as journal:
            async with self.db.transaction() as conn:
                row = await (
                    await conn.execute("SELECT * FROM atlas_nodes WHERE slug = ? AND deleted_at IS NULL", (slug,))
                ).fetchone()
                if row is None:
                    return False
                current = _node_from_row(row)
                if current["file_hash"] == disk_hash:
                    return False
                if not self._file_still_has(slug, disk_hash):
                    # The watcher read the file before a store write replaced it and asked only after
                    # that write committed: applying what it read put the older text back over the
                    # newer one as if the operator had typed it, and left the database behind the
                    # file. The file has moved on; the event for its current bytes will follow.
                    return False

                new_title = str(frontmatter.get("title") or current["title"]).strip() or current["title"]
                new_summary = str(frontmatter["summary"]) if "summary" in frontmatter else current["summary"]
                cand_kind = str(frontmatter.get("kind") or current["kind"])
                new_kind = cand_kind if cand_kind in VALID_KINDS else current["kind"]
                cand_sens = str(frontmatter.get("sensitivity") or current["sensitivity"])
                new_sensitivity = cand_sens if cand_sens in VALID_SENSITIVITIES else current["sensitivity"]
                new_aliases = (
                    _dedupe_str_list(frontmatter["aliases"])
                    if isinstance(frontmatter.get("aliases"), list)
                    else current["aliases"]
                )
                new_raw_refs = (
                    _dedupe_str_list(frontmatter["raw_refs"])
                    if isinstance(frontmatter.get("raw_refs"), list)
                    else current["raw_refs"]
                )
                new_cluster_id = (
                    str(frontmatter["cluster_id"])
                    if frontmatter.get("cluster_id")
                    else (None if "cluster_id" in frontmatter and frontmatter["cluster_id"] is None else current["cluster_id"])
                )
                if new_cluster_id is not None:
                    c_exists = await (
                        await conn.execute("SELECT 1 FROM atlas_clusters WHERE id = ?", (new_cluster_id,))
                    ).fetchone()
                    if c_exists is None:
                        new_cluster_id = current["cluster_id"]

                new_confidence = (
                    float(frontmatter["confidence"])
                    if frontmatter.get("confidence") is not None
                    else current["confidence"]
                )
                new_extra_fm = _extract_custom_frontmatter(frontmatter)
                clean_body = body_md.replace("\r\n", "\n").strip("\n")
                new_version = current["version"] + 1
                diff_unified = _unified_diff(current["body_md"], clean_body, slug)
                prev_snapshot = _build_revision_snapshot(current)

                await conn.execute(
                    """
                    UPDATE atlas_nodes
                    SET kind = ?, title = ?, summary = ?, body_md = ?, aliases_json = ?,
                        frontmatter_json = ?, raw_refs_json = ?, cluster_id = ?, sensitivity = ?, confidence = ?,
                        version = ?, file_hash = ?, updated_at = ?
                    WHERE slug = ?
                    """,
                    (
                        new_kind,
                        new_title,
                        new_summary,
                        clean_body,
                        json.dumps(new_aliases, ensure_ascii=False),
                        json.dumps(new_extra_fm, ensure_ascii=False),
                        json.dumps(new_raw_refs, ensure_ascii=False),
                        new_cluster_id,
                        new_sensitivity,
                        new_confidence,
                        new_version,
                        disk_hash,
                        now,
                        slug,
                    ),
                )
                await self._upsert_fts_conn(
                    conn,
                    slug=slug,
                    title=new_title,
                    aliases=new_aliases,
                    summary=new_summary,
                    body_md=clean_body,
                )
                await conn.execute(
                    """
                    INSERT INTO atlas_revisions(
                        id, node_slug, version, diff_unified, prev_body_md, prev_title, prev_summary,
                        prev_aliases_json, prev_frontmatter_json, prev_sensitivity, actor, reason, raw_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'operator', 'obsidian_sync', NULL, ?)
                    """,
                    (
                        _new_id(),
                        slug,
                        new_version,
                        diff_unified,
                        current["body_md"],
                        current["title"],
                        current["summary"],
                        json.dumps(current["aliases"], ensure_ascii=False),
                        json.dumps(prev_snapshot, ensure_ascii=False),
                        current["sensitivity"],
                        now,
                    ),
                )
                await self._refresh_index_conn(conn, journal)
                self._log(journal, "node.sync", f"[[{slug}|{new_title}]] synced from vault edit")

        await self._announce(
            "atlas.node.changed",
            {"slug": slug, "action": "updated", "version": new_version, "kind": new_kind},
        )
        return True

    async def ingest_external_file(
        self,
        slug: str,
        frontmatter: Mapping[str, Any],
        body_md: str,
        disk_hash: str,
    ) -> dict[str, Any]:
        validate_slug(slug)
        now = _now_iso()
        clean_body = body_md.replace("\r\n", "\n").strip("\n")
        title = str(frontmatter.get("title") or slug.replace("-", " ").title()).strip() or slug
        summary = str(frontmatter.get("summary") or "")
        cand_kind = str(frontmatter.get("kind") or "thought")
        kind = cand_kind if cand_kind in VALID_KINDS else "thought"
        cand_sens = str(frontmatter.get("sensitivity") or "normal")
        sensitivity = cand_sens if cand_sens in VALID_SENSITIVITIES else "normal"
        aliases = _dedupe_str_list(frontmatter.get("aliases") or []) if isinstance(frontmatter.get("aliases"), list) else []
        raw_refs = _dedupe_str_list(frontmatter.get("raw_refs") or []) if isinstance(frontmatter.get("raw_refs"), list) else []
        confidence = float(frontmatter["confidence"]) if frontmatter.get("confidence") is not None else 1.0
        extra_fm = _extract_custom_frontmatter(frontmatter)
        cluster_id = str(frontmatter["cluster_id"]) if frontmatter.get("cluster_id") else None

        async with self._vault_write() as journal:
            async with self.db.transaction() as conn:
                if cluster_id is not None:
                    c_exists = await (
                        await conn.execute("SELECT 1 FROM atlas_clusters WHERE id = ?", (cluster_id,))
                    ).fetchone()
                    if c_exists is None:
                        cluster_id = None

                existing_row = await (await conn.execute("SELECT * FROM atlas_nodes WHERE slug = ?", (slug,))).fetchone()
                if existing_row is not None:
                    existing = _node_from_row(existing_row)
                    if existing["deleted_at"] is None and existing["file_hash"] == disk_hash:
                        return existing
                    new_version = existing["version"] + 1
                    prev_snapshot = _build_revision_snapshot(existing)
                    await conn.execute(
                        """
                        UPDATE atlas_nodes
                        SET kind = ?, title = ?, summary = ?, body_md = ?, aliases_json = ?,
                            frontmatter_json = ?, raw_refs_json = ?, cluster_id = ?, sensitivity = ?, confidence = ?,
                            version = ?, file_hash = ?, updated_at = ?, deleted_at = NULL
                        WHERE slug = ?
                        """,
                        (
                            kind,
                            title,
                            summary,
                            clean_body,
                            json.dumps(aliases, ensure_ascii=False),
                            json.dumps(extra_fm, ensure_ascii=False),
                            json.dumps(raw_refs, ensure_ascii=False),
                            cluster_id,
                            sensitivity,
                            confidence,
                            new_version,
                            disk_hash,
                            now,
                            slug,
                        ),
                    )
                    await conn.execute(
                        """
                        INSERT INTO atlas_revisions(
                            id, node_slug, version, diff_unified, prev_body_md, prev_title, prev_summary,
                            prev_aliases_json, prev_frontmatter_json, prev_sensitivity, actor, reason, raw_id, created_at
                        ) VALUES (?, ?, ?, '', ?, ?, ?, ?, ?, ?, 'operator', 'obsidian_sync', NULL, ?)
                        """,
                        (
                            _new_id(),
                            slug,
                            new_version,
                            existing["body_md"],
                            existing["title"],
                            existing["summary"],
                            json.dumps(existing["aliases"], ensure_ascii=False),
                            json.dumps(prev_snapshot, ensure_ascii=False),
                            existing["sensitivity"],
                            now,
                        ),
                    )
                    action = "updated"
                else:
                    node_id = _new_id()
                    new_version = 1
                    await conn.execute(
                        """
                        INSERT INTO atlas_nodes(
                            id, slug, kind, title, summary, body_md, aliases_json, frontmatter_json,
                            raw_refs_json, cluster_id, sensitivity, confidence, version, file_hash,
                            created_at, updated_at, deleted_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, NULL)
                        """,
                        (
                            node_id,
                            slug,
                            kind,
                            title,
                            summary,
                            clean_body,
                            json.dumps(aliases, ensure_ascii=False),
                            json.dumps(extra_fm, ensure_ascii=False),
                            json.dumps(raw_refs, ensure_ascii=False),
                            cluster_id,
                            sensitivity,
                            confidence,
                            disk_hash,
                            now,
                            now,
                        ),
                    )
                    await conn.execute(
                        """
                        INSERT INTO atlas_revisions(
                            id, node_slug, version, diff_unified, prev_body_md, prev_title, prev_summary,
                            prev_aliases_json, prev_frontmatter_json, prev_sensitivity, actor, reason, raw_id, created_at
                        ) VALUES (?, ?, 1, '', '', '', '', '[]', '{}', ?, 'operator', 'obsidian_sync', NULL, ?)
                        """,
                        (_new_id(), slug, sensitivity, now),
                    )
                    action = "created"

                await self._upsert_fts_conn(
                    conn,
                    slug=slug,
                    title=title,
                    aliases=aliases,
                    summary=summary,
                    body_md=clean_body,
                )
                await self._refresh_index_conn(conn, journal)
                self._log(journal, f"node.{action}", f"[[{slug}|{title}]] imported from vault")
                row = await (await conn.execute("SELECT * FROM atlas_nodes WHERE slug = ?", (slug,))).fetchone()
                assert row is not None
                node = _node_from_row(row)

        await self._announce(
            "atlas.node.changed",
            {"slug": node["slug"], "action": action, "version": node["version"], "kind": node["kind"]},
        )
        return node

    async def delete_from_watcher(self, slug: str) -> bool:
        validate_slug(slug)
        now = _now_iso()
        async with self._vault_write() as journal:
            async with self.db.transaction() as conn:
                row = await (
                    await conn.execute("SELECT * FROM atlas_nodes WHERE slug = ? AND deleted_at IS NULL", (slug,))
                ).fetchone()
                if row is None:
                    return False
                node = _node_from_row(row)
                await conn.execute(
                    "UPDATE atlas_nodes SET deleted_at = ?, updated_at = ? WHERE slug = ?",
                    (now, now, slug),
                )
                await conn.execute("DELETE FROM atlas_nodes_fts WHERE slug = ?", (slug,))
                await conn.execute("DELETE FROM atlas_embeddings WHERE node_slug = ?", (slug,))
                await self._refresh_index_conn(conn, journal)
                self._log(journal, "node.delete", f"[[{slug}|{node['title']}]] (obsidian_deleted)")
        await self._announce(
            "atlas.node.changed",
            {"slug": slug, "action": "deleted", "version": node["version"], "kind": node["kind"]},
        )
        return True

    async def materialize_node_file(self, slug: str) -> None:
        validate_slug(slug)
        async with self._vault_write() as journal:
            async with self.db.transaction() as conn:
                row = await (
                    await conn.execute("SELECT * FROM atlas_nodes WHERE slug = ? AND deleted_at IS NULL", (slug,))
                ).fetchone()
                if row is None:
                    raise AtlasNotFound(f"Atlas node not found: {slug}")
                node = _node_from_row(row)
                cluster_name = await self._cluster_name_conn(conn, node["cluster_id"])
                fm_doc = _build_node_frontmatter(node, cluster_name=cluster_name)
                _, file_hash = self._write_node(journal, slug, fm_doc, node["body_md"])
                if file_hash != node["file_hash"]:
                    await conn.execute("UPDATE atlas_nodes SET file_hash = ? WHERE slug = ?", (file_hash, slug))

    async def _sensitive_slugs(self) -> set[str]:
        # Deleted, merged and once-sensitive pages count too, so a historical log line never leaks.
        rows = await self.db.fetchall(
            """
            SELECT slug FROM atlas_nodes WHERE sensitivity = 'sensitive'
            UNION
            SELECT DISTINCT node_slug AS slug FROM atlas_revisions WHERE prev_sensitivity = 'sensitive'
            """
        )
        return {str(row["slug"]) for row in rows if row["slug"]}

    async def read_index_md(self, *, include_sensitive: bool = False) -> str:
        """The vault's ``index.md`` as a caller outside the mode may see it, rendered from the database.

        The file on disk lists every page, sensitive ones too: it is the operator's own catalogue in
        Obsidian. Anything else reads it through here.
        """
        async with self.db.transaction() as conn:
            nodes = await self._index_rows_conn(conn, include_sensitive=include_sensitive)
            clusters = await self._clusters_conn(conn)
        return render_index_md(nodes, clusters)

    async def read_log_md(self, *, include_sensitive: bool = False) -> str:
        """The vault's ``log.md`` without the lines that name a sensitive page, unless asked for them."""
        log_path = self.vault_dir / "log.md"
        try:
            log_text = log_path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return ""
        if include_sensitive:
            return log_text
        sensitive_slugs = await self._sensitive_slugs()
        if not sensitive_slugs:
            return log_text
        return "".join(
            line for line in log_text.splitlines(keepends=True) if not _names_any_slug(line, sensitive_slugs)
        )

    async def export_vault_zip(self, *, include_sensitive: bool = False) -> bytes:
        self.ensure_ready()
        shield_sql = "" if include_sensitive else " AND sensitivity != 'sensitive'"
        node_rows = await self.db.fetchall(
            f"SELECT * FROM atlas_nodes WHERE deleted_at IS NULL{shield_sql} ORDER BY slug ASC"
        )
        exported_nodes = [_node_from_row(r) for r in node_rows]
        cluster_rows = await self.db.fetchall("SELECT * FROM atlas_clusters ORDER BY name ASC")
        clusters = [_cluster_from_row(r) for r in cluster_rows]
        raw_shield = "" if include_sensitive else f"WHERE NOT ({_SENSITIVE_RAW_SQL})"
        raw_rows = await self.db.fetchall(f"SELECT * FROM atlas_raw_items r {raw_shield} ORDER BY r.created_at ASC")

        # Raw items go out only when an exported page cites them, by id or by vault path: the pages
        # write either form, and matching ids alone dropped every file cited by its path.
        cited: set[str] = set()
        for node in exported_nodes:
            cited.update(node["raw_refs"])

        vault_root = self.vault_dir.resolve()
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
            schema_path = self.vault_dir / "schema.md"
            if schema_path.exists():
                archive.write(schema_path, arcname="schema.md")

            archive.writestr("index.md", render_index_md(exported_nodes, clusters).encode("utf-8"))
            if (self.vault_dir / "log.md").exists():
                archive.writestr("log.md", (await self.read_log_md(include_sensitive=include_sensitive)).encode("utf-8"))

            cluster_map = {c["id"]: c["name"] for c in clusters}
            for node in exported_nodes:
                slug = node["slug"]
                disk_file = wiki_path_for(self.vault_dir, slug)
                disk_bytes: bytes | None = None
                with contextlib.suppress(OSError):
                    disk_bytes = disk_file.read_bytes()
                if disk_bytes is not None and content_sha256(disk_bytes) == node["file_hash"]:
                    archive.writestr(f"wiki/{slug}.md", disk_bytes)
                else:
                    # The file differs from what the database vouches for: an edit not yet reconciled,
                    # which may be the one that marked the page sensitive. The export carries the
                    # database's copy, the one the shield above was applied to.
                    fm_doc = _build_node_frontmatter(node, cluster_name=cluster_map.get(node["cluster_id"] or ""))
                    archive.writestr(
                        f"wiki/{slug}.md",
                        render_node_markdown(fm_doc, node["body_md"]).encode("utf-8"),
                    )

            for raw_row in raw_rows:
                raw_id = str(raw_row["id"])
                rel_path = str(raw_row["path"])
                if not include_sensitive and raw_id not in cited and rel_path not in cited:
                    continue
                disk_raw = (self.vault_dir / rel_path).resolve()
                if not disk_raw.is_relative_to(vault_root):
                    logger.warning("Skipping raw item %s whose path leaves the vault", raw_id)
                    continue
                if disk_raw.is_file():
                    archive.write(disk_raw, arcname=rel_path)

        return buffer.getvalue()

    async def upsert_cluster(
        self,
        *,
        cluster_id: str | None = None,
        name: str,
        color_token: str = "",
        summary: str = "",
        node_count: int = 0,
    ) -> dict[str, Any]:
        clean_name = name.strip()
        if not clean_name:
            raise AtlasError("Cluster name must not be empty")
        cid = cluster_id or _new_id()
        now = _now_iso()
        async with self.db.transaction() as conn:
            await conn.execute(
                """
                INSERT INTO atlas_clusters(id, name, color_token, summary, node_count, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    color_token = excluded.color_token,
                    summary = excluded.summary,
                    node_count = excluded.node_count,
                    updated_at = excluded.updated_at
                """,
                (cid, clean_name, color_token, summary, int(node_count), now),
            )
            row = await (await conn.execute("SELECT * FROM atlas_clusters WHERE id = ?", (cid,))).fetchone()
            assert row is not None
            return _cluster_from_row(row)

    async def get_cluster(self, cluster_id: str) -> dict[str, Any] | None:
        row = await self.db.fetchone("SELECT * FROM atlas_clusters WHERE id = ?", (cluster_id,))
        return _cluster_from_row(row) if row is not None else None

    async def list_clusters(self) -> list[dict[str, Any]]:
        rows = await self.db.fetchall("SELECT * FROM atlas_clusters ORDER BY node_count DESC, name ASC")
        return [_cluster_from_row(r) for r in rows]

    async def replace_clusters(self, clusters: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        now = _now_iso()
        async with self._vault_write() as journal:
            async with self.db.transaction() as conn:
                await conn.execute("UPDATE atlas_nodes SET cluster_id = NULL")
                await conn.execute("DELETE FROM atlas_clusters")
                for item in clusters:
                    cid = str(item.get("id") or _new_id())
                    name = str(item["name"]).strip()
                    color_token = str(item.get("color_token") or "")
                    summary = str(item.get("summary") or "")
                    node_slugs = [str(s) for s in item.get("node_slugs") or []]
                    await conn.execute(
                        """
                        INSERT INTO atlas_clusters(id, name, color_token, summary, node_count, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (cid, name, color_token, summary, len(node_slugs), now),
                    )
                    if node_slugs:
                        placeholders = ", ".join("?" for _ in node_slugs)
                        await conn.execute(
                            f"UPDATE atlas_nodes SET cluster_id = ? WHERE slug IN ({placeholders}) AND deleted_at IS NULL",
                            [cid, *node_slugs],
                        )
                # Written now, not throttled: the clusters change the index's whole layout once, a night or
                # an operator's click, and behind the throttle the vault's catalogue kept the old sections
                # (and named no "Private pages") until some later write came along.
                await self._write_index_conn(conn, journal)
                rows = await (await conn.execute("SELECT * FROM atlas_clusters ORDER BY node_count DESC, name ASC")).fetchall()
                result = [_cluster_from_row(r) for r in rows]
                edge_count_row = await (await conn.execute("SELECT COUNT(*) AS c FROM atlas_edges")).fetchone()
                edge_count = int(edge_count_row["c"]) if edge_count_row else 0

        await self._announce(
            "atlas.graph.changed",
            {"edge_count": edge_count, "cluster_count": len(result), "reason": "clusters_recomputed"},
        )
        return result

    async def create_drop(
        self,
        *,
        raw_id: str | None = None,
        author_input: str = "",
        status: str = "queued",
        step: str = "",
        trace: Sequence[Any] = (),
        clarification: dict[str, Any] | None = None,
        created_nodes: Sequence[str] = (),
        error: str = "",
        drop_id: str | None = None,
    ) -> dict[str, Any]:
        """Open a drop. ``drop_id`` lets a caller name it first, so the files it registers before the drop
        exists can already carry ``drop:<id>`` as their source."""
        if status not in VALID_DROP_STATUSES:
            raise AtlasError(f"Unsupported drop status: {status!r}")
        drop_id = drop_id or _new_id()
        now = _now_iso()
        async with self.db.transaction() as conn:
            await conn.execute(
                """
                INSERT INTO atlas_drops(
                    id, raw_id, author_input, status, step, trace_json, clarification_json,
                    created_nodes_json, error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    drop_id,
                    raw_id,
                    author_input,
                    status,
                    step,
                    json.dumps(list(trace), ensure_ascii=False),
                    json.dumps(clarification, ensure_ascii=False) if clarification is not None else None,
                    json.dumps(list(created_nodes), ensure_ascii=False),
                    error,
                    now,
                    now,
                ),
            )
            row = await (await conn.execute("SELECT * FROM atlas_drops WHERE id = ?", (drop_id,))).fetchone()
            assert row is not None
            drop = _drop_from_row(row)
        await self._announce(
            "atlas.drop.updated",
            {
                "drop_id": drop["id"],
                "status": drop["status"],
                "step": drop["step"],
                "created_nodes": drop["created_nodes"],
            },
        )
        return drop

    async def update_drop(
        self,
        drop_id: str,
        *,
        status: str | None = None,
        step: str | None = None,
        trace: Sequence[Any] | None = None,
        clarification: dict[str, Any] | None = _UNSET,
        created_nodes: Sequence[str] | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        if status is not None and status not in VALID_DROP_STATUSES:
            raise AtlasError(f"Unsupported drop status: {status!r}")
        now = _now_iso()
        async with self.db.transaction() as conn:
            row = await (await conn.execute("SELECT * FROM atlas_drops WHERE id = ?", (drop_id,))).fetchone()
            if row is None:
                raise AtlasNotFound(f"Drop not found: {drop_id}")
            new_status = row["status"] if status is None else status
            new_step = row["step"] if step is None else step
            new_trace = row["trace_json"] if trace is None else json.dumps(list(trace), ensure_ascii=False)
            if clarification is _UNSET:
                new_clarification = row["clarification_json"]
            elif clarification is None:
                new_clarification = None
            else:
                new_clarification = json.dumps(clarification, ensure_ascii=False)
            new_nodes = (
                row["created_nodes_json"] if created_nodes is None else json.dumps(list(created_nodes), ensure_ascii=False)
            )
            new_error = row["error"] if error is None else error

            await conn.execute(
                """
                UPDATE atlas_drops
                SET status = ?, step = ?, trace_json = ?, clarification_json = ?,
                    created_nodes_json = ?, error = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_status, new_step, new_trace, new_clarification, new_nodes, new_error, now, drop_id),
            )
            updated = await (await conn.execute("SELECT * FROM atlas_drops WHERE id = ?", (drop_id,))).fetchone()
            assert updated is not None
            drop = _drop_from_row(updated)
        await self._announce(
            "atlas.drop.updated",
            {
                "drop_id": drop["id"],
                "status": drop["status"],
                "step": drop["step"],
                "created_nodes": drop["created_nodes"],
            },
        )
        return drop

    async def get_drop(self, drop_id: str) -> dict[str, Any] | None:
        row = await self.db.fetchone("SELECT * FROM atlas_drops WHERE id = ?", (drop_id,))
        return _drop_from_row(row) if row is not None else None

    async def list_drops(
        self, *, status: str | None = None, limit: int = 50, before: str | None = None
    ) -> list[dict[str, Any]]:
        """Newest first. ``before`` is a ``created_at`` cursor: the stream grows by the minute, so an
        offset would shift under a reader paging back."""
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if before:
            clauses.append("created_at < ?")
            params.append(before)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = await self.db.fetchall(
            f"SELECT * FROM atlas_drops {where_sql} ORDER BY created_at DESC, id DESC LIMIT ?", (*params, limit)
        )
        return [_drop_from_row(r) for r in rows]

    async def list_interrupted_drops(self) -> list[str]:
        """Ids of the drops a restart cut off, oldest first: ``queued``, ``processing``, and ``failed`` with the
        error ``cancelled``, which is how the pipeline marks a drop whose worker the shutdown stopped."""
        rows = await self.db.fetchall(
            """SELECT id FROM atlas_drops WHERE status IN ('queued', 'processing') OR (status = 'failed' AND error = 'cancelled')
               ORDER BY created_at ASC"""
        )
        return [str(r["id"]) for r in rows]

    async def unread_drops(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """The drops kept unread (finished as a page because nothing in them could be read), oldest first."""
        rows = await self.db.fetchall("SELECT * FROM atlas_drops WHERE status = 'done' AND step = 'kept' ORDER BY created_at ASC LIMIT ?", (limit,))
        return [_drop_from_row(r) for r in rows]

    async def atlas_spend_since(self, since: str) -> dict[str, Any]:
        """What Atlas's model calls booked in Usage since ``since``: money (None rows, unpriced, left out
        and counted), tokens and calls. Read from the ledger the provider writes, so it is what Usage says."""
        row = await self.db.fetchone(
            "SELECT coalesce(sum(cost_usd), 0) usd, coalesce(sum(input_tokens + output_tokens), 0) tokens, count(*) calls,"
            " coalesce(sum(cost_usd IS NULL), 0) unpriced FROM usage_events WHERE purpose LIKE 'atlas.%' AND at >= ?", (since,))
        if row is None:
            return {"usd": 0.0, "tokens": 0, "calls": 0, "unpriced": 0}
        return {"usd": round(float(row["usd"]), 6), "tokens": int(row["tokens"]), "calls": int(row["calls"]), "unpriced": int(row["unpriced"])}

    async def import_drops_spend(self, job: str) -> dict[str, Any]:
        """The drops one import made and what compiling them cost, summed from each drop's trace."""
        rows = await self.db.fetchall(
            "SELECT status, trace_json FROM atlas_drops WHERE json_extract(trace_json, '$[0].import') = ?", (job,))
        usd, tokens, compiled, waiting = 0.0, 0, 0, 0
        for row in rows:
            if row["status"] == "queued":
                waiting += 1
            for entry in _json_loads(row["trace_json"], []):
                if isinstance(entry, dict) and isinstance(entry.get("spend"), dict):
                    spent = entry["spend"]
                    usd += float(spent.get("cost_usd") or 0.0)
                    tokens += int(spent.get("input_tokens") or 0) + int(spent.get("output_tokens") or 0)
                    compiled += 1
        return {"drops": len(rows), "compiled": compiled, "waiting": waiting, "usd": round(usd, 6), "tokens": tokens}

    async def recent_drop_spend(self, limit: int = 40) -> list[dict[str, Any]]:
        """The spend entries of the drops finished last, newest first: the measured cost and pace of a drop."""
        rows = await self.db.fetchall(
            "SELECT trace_json, updated_at FROM atlas_drops WHERE status IN ('done', 'needs_clarification') AND trace_json LIKE '%\"spend\"%'"
            " ORDER BY updated_at DESC LIMIT ?", (limit,))
        out = []
        for row in rows:
            trace = _json_loads(row["trace_json"], [])
            entry = next((e for e in reversed(trace) if isinstance(e, dict) and isinstance(e.get("spend"), dict)), None)
            if entry is not None:
                out.append({**entry["spend"], "at": str(row["updated_at"])})
        return out

    async def questions_among_last(self, count: int) -> int:
        """How many of the last ``count`` drops asked the operator something."""
        row = await self.db.fetchone(
            "SELECT count(*) n FROM (SELECT trace_json FROM atlas_drops ORDER BY created_at DESC LIMIT ?) WHERE trace_json LIKE '%\"clarify\"%'", (count,))
        return int(row["n"]) if row is not None else 0

    async def kv_get(self, key: str) -> Any:
        row = await self.db.fetchone("SELECT value FROM kv WHERE key = ?", (key,))
        return _json_loads(row["value"], None) if row is not None else None

    async def kv_set(self, key: str, value: Any) -> None:
        await self.db.execute("INSERT INTO kv(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                              (key, json.dumps(value, ensure_ascii=False)))

    async def count_drops(self) -> dict[str, int]:
        """Drops per status."""
        rows = await self.db.fetchall("SELECT status, COUNT(*) AS n FROM atlas_drops GROUP BY status")
        return {str(r["status"]): int(r["n"]) for r in rows}

    async def first_revision_of_raws(self, slug: str, raw_ids: Sequence[str]) -> str | None:
        """The earliest revision of ``slug`` written from one of ``raw_ids``: undoing to it takes back
        everything those captures changed on the page."""
        if not raw_ids:
            return None
        marks = ",".join("?" for _ in raw_ids)
        row = await self.db.fetchone(
            f"SELECT id FROM atlas_revisions WHERE node_slug = ? AND raw_id IN ({marks}) ORDER BY version ASC LIMIT 1",
            (slug, *raw_ids),
        )
        return str(row["id"]) if row is not None else None

    async def edges_of_raws(self, raw_ids: Sequence[str]) -> list[dict[str, Any]]:
        """Every edge written from one of ``raw_ids``."""
        if not raw_ids:
            return []
        marks = ",".join("?" for _ in raw_ids)
        rows = await self.db.fetchall(f"SELECT * FROM atlas_edges WHERE raw_id IN ({marks})", tuple(raw_ids))
        return [_edge_from_row(r) for r in rows]

    async def create_lint_issue(
        self,
        *,
        kind: str,
        primary_slug: str,
        secondary_slug: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if kind not in VALID_LINT_KINDS:
            raise AtlasError(f"Unsupported lint issue kind: {kind!r}")
        validate_slug(primary_slug)
        if secondary_slug is not None:
            validate_slug(secondary_slug)
        issue_id = _new_id()
        now = _now_iso()
        async with self.db.transaction() as conn:
            await conn.execute(
                """
                INSERT INTO atlas_lint_issues(id, kind, primary_slug, secondary_slug, payload_json, status, created_at, resolved_at)
                VALUES (?, ?, ?, ?, ?, 'open', ?, NULL)
                """,
                (issue_id, kind, primary_slug, secondary_slug, json.dumps(dict(payload or {}), ensure_ascii=False), now),
            )
            row = await (await conn.execute("SELECT * FROM atlas_lint_issues WHERE id = ?", (issue_id,))).fetchone()
            assert row is not None
            return _lint_from_row(row)

    async def list_lint_issues(self, *, status: str | None = "open", limit: int = 100) -> list[dict[str, Any]]:
        if status is not None:
            if status not in VALID_LINT_STATUSES:
                raise AtlasError(f"Unsupported lint status: {status!r}")
            rows = await self.db.fetchall(
                "SELECT * FROM atlas_lint_issues WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                (status, limit),
            )
        else:
            rows = await self.db.fetchall(
                "SELECT * FROM atlas_lint_issues ORDER BY created_at DESC LIMIT ?",
                (limit,),
            )
        return [_lint_from_row(r) for r in rows]

    async def resolve_lint_issue(self, issue_id: str, *, status: str = "resolved") -> dict[str, Any]:
        if status not in VALID_LINT_STATUSES:
            raise AtlasError(f"Unsupported lint status: {status!r}")
        resolved_at = _now_iso() if status in ("resolved", "dismissed") else None
        async with self.db.transaction() as conn:
            row = await (await conn.execute("SELECT * FROM atlas_lint_issues WHERE id = ?", (issue_id,))).fetchone()
            if row is None:
                raise AtlasNotFound(f"Lint issue not found: {issue_id}")
            await conn.execute(
                "UPDATE atlas_lint_issues SET status = ?, resolved_at = ? WHERE id = ?",
                (status, resolved_at, issue_id),
            )
            updated = await (await conn.execute("SELECT * FROM atlas_lint_issues WHERE id = ?", (issue_id,))).fetchone()
            assert updated is not None
            return _lint_from_row(updated)

    async def create_reminder(
        self,
        *,
        node_slug: str,
        trigger_kind: str,
        trigger_value: str,
        status: str = "active",
        calendar_event_id: str | None = None,
    ) -> dict[str, Any]:
        validate_slug(node_slug)
        if trigger_kind not in VALID_REMINDER_KINDS:
            raise AtlasError(f"Unsupported reminder trigger_kind: {trigger_kind!r}")
        if status not in VALID_REMINDER_STATUSES:
            raise AtlasError(f"Unsupported reminder status: {status!r}")
        if not trigger_value.strip():
            raise AtlasError("Reminder trigger_value must not be empty")
        reminder_id = _new_id()
        now = _now_iso()
        async with self.db.transaction() as conn:
            await conn.execute(
                """
                INSERT INTO atlas_reminders(id, node_slug, trigger_kind, trigger_value, status, calendar_event_id, created_at, fired_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (reminder_id, node_slug, trigger_kind, trigger_value.strip(), status, calendar_event_id, now),
            )
            row = await (await conn.execute("SELECT * FROM atlas_reminders WHERE id = ?", (reminder_id,))).fetchone()
            assert row is not None
            return _reminder_from_row(row)

    async def list_reminders(self, *, status: str | None = None, node_slug: str | None = None) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            if status not in VALID_REMINDER_STATUSES:
                raise AtlasError(f"Unsupported reminder status: {status!r}")
            clauses.append("status = ?")
            params.append(status)
        if node_slug is not None:
            validate_slug(node_slug)
            clauses.append("node_slug = ?")
            params.append(node_slug)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = await self.db.fetchall(
            f"SELECT * FROM atlas_reminders {where_sql} ORDER BY created_at DESC",
            params,
        )
        return [_reminder_from_row(r) for r in rows]

    async def attach_reminder_event(self, reminder_id: str, calendar_event_id: str) -> dict[str, Any]:
        """Record the calendar event a date reminder became, so the page can name its event and a second
        booking of the same date is not made."""
        async with self.db.transaction() as conn:
            await conn.execute("UPDATE atlas_reminders SET calendar_event_id = ? WHERE id = ?", (calendar_event_id, reminder_id))
            row = await (await conn.execute("SELECT * FROM atlas_reminders WHERE id = ?", (reminder_id,))).fetchone()
            if row is None:
                raise AtlasNotFound(f"Reminder not found: {reminder_id}")
            return _reminder_from_row(row)

    async def update_reminder_status(self, reminder_id: str, status: str) -> dict[str, Any]:
        if status not in VALID_REMINDER_STATUSES:
            raise AtlasError(f"Unsupported reminder status: {status!r}")
        fired_at = _now_iso() if status == "fired" else None
        async with self.db.transaction() as conn:
            row = await (await conn.execute("SELECT * FROM atlas_reminders WHERE id = ?", (reminder_id,))).fetchone()
            if row is None:
                raise AtlasNotFound(f"Reminder not found: {reminder_id}")
            await conn.execute(
                "UPDATE atlas_reminders SET status = ?, fired_at = COALESCE(?, fired_at) WHERE id = ?",
                (status, fired_at, reminder_id),
            )
            updated = await (await conn.execute("SELECT * FROM atlas_reminders WHERE id = ?", (reminder_id,))).fetchone()
            assert updated is not None
            return _reminder_from_row(updated)

    async def save_tg_session(
        self,
        *,
        session_id: str | None = None,
        account_label: str = "",
        phone_masked: str = "",
        username: str = "",
        session_encrypted: bytes,
        api_id: int | None = None,
        api_hash_encrypted: bytes | None = None,
        allowlist: Sequence[str] = (),
        denylist: Sequence[str] = (),
        status: str = "active",
    ) -> dict[str, Any]:
        if status not in VALID_TG_STATUSES:
            raise AtlasError(f"Unsupported Telegram session status: {status!r}")
        sid = session_id or _new_id()
        now = _now_iso()
        async with self.db.transaction() as conn:
            await conn.execute(
                """
                INSERT INTO atlas_tg_sessions(
                    id, account_label, phone_masked, username, session_encrypted, api_id,
                    api_hash_encrypted, allowlist_json, denylist_json, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    account_label = excluded.account_label,
                    phone_masked = excluded.phone_masked,
                    username = excluded.username,
                    session_encrypted = excluded.session_encrypted,
                    api_id = excluded.api_id,
                    api_hash_encrypted = excluded.api_hash_encrypted,
                    allowlist_json = excluded.allowlist_json,
                    denylist_json = excluded.denylist_json,
                    status = excluded.status,
                    updated_at = excluded.updated_at
                """,
                (
                    sid,
                    account_label,
                    phone_masked,
                    username,
                    bytes(session_encrypted),
                    api_id,
                    bytes(api_hash_encrypted) if api_hash_encrypted is not None else None,
                    json.dumps(list(allowlist), ensure_ascii=False),
                    json.dumps(list(denylist), ensure_ascii=False),
                    status,
                    now,
                    now,
                ),
            )
            row = await (await conn.execute("SELECT * FROM atlas_tg_sessions WHERE id = ?", (sid,))).fetchone()
            assert row is not None
            return _tg_session_from_row(row)

    async def get_tg_session(self, session_id: str) -> dict[str, Any] | None:
        row = await self.db.fetchone("SELECT * FROM atlas_tg_sessions WHERE id = ?", (session_id,))
        return _tg_session_from_row(row) if row is not None else None

    async def list_tg_sessions(self) -> list[dict[str, Any]]:
        rows = await self.db.fetchall("SELECT * FROM atlas_tg_sessions ORDER BY updated_at DESC")
        return [_tg_session_from_row(r) for r in rows]

    async def update_tg_session_policy(
        self,
        session_id: str,
        *,
        allowlist: Sequence[str] | None = None,
        denylist: Sequence[str] | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        if status is not None and status not in VALID_TG_STATUSES:
            raise AtlasError(f"Unsupported Telegram session status: {status!r}")
        now = _now_iso()
        async with self.db.transaction() as conn:
            row = await (await conn.execute("SELECT * FROM atlas_tg_sessions WHERE id = ?", (session_id,))).fetchone()
            if row is None:
                raise AtlasNotFound(f"Telegram session not found: {session_id}")
            new_allow = row["allowlist_json"] if allowlist is None else json.dumps(list(allowlist), ensure_ascii=False)
            new_deny = row["denylist_json"] if denylist is None else json.dumps(list(denylist), ensure_ascii=False)
            new_status = row["status"] if status is None else status
            await conn.execute(
                """
                UPDATE atlas_tg_sessions
                SET allowlist_json = ?, denylist_json = ?, status = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_allow, new_deny, new_status, now, session_id),
            )
            updated = await (await conn.execute("SELECT * FROM atlas_tg_sessions WHERE id = ?", (session_id,))).fetchone()
            assert updated is not None
            return _tg_session_from_row(updated)

    async def delete_tg_session(self, session_id: str) -> bool:
        async with self.db.transaction() as conn:
            cur = await conn.execute("DELETE FROM atlas_tg_sessions WHERE id = ?", (session_id,))
            return cur.rowcount > 0

    async def create_import_job(
        self,
        *,
        session_id: str | None,
        source_kind: str,
        chat_id: str = "",
        chat_title: str = "",
        total_estimated: int = 0,
        status: str = "running",
    ) -> dict[str, Any]:
        if source_kind not in VALID_IMPORT_SOURCES:
            raise AtlasError(f"Unsupported import source_kind: {source_kind!r}")
        if status not in VALID_IMPORT_STATUSES:
            raise AtlasError(f"Unsupported import status: {status!r}")
        job_id = _new_id()
        now = _now_iso()
        async with self.db.transaction() as conn:
            await conn.execute(
                """
                INSERT INTO atlas_import_jobs(
                    id, session_id, source_kind, chat_id, chat_title, status, total_estimated,
                    processed_count, last_message_id, stats_json, error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, '{}', '', ?, ?)
                """,
                (job_id, session_id, source_kind, chat_id, chat_title, status, int(total_estimated), now, now),
            )
            row = await (await conn.execute("SELECT * FROM atlas_import_jobs WHERE id = ?", (job_id,))).fetchone()
            assert row is not None
            return _import_job_from_row(row)

    async def update_import_job(
        self,
        job_id: str,
        *,
        status: str | None = None,
        total_estimated: int | None = None,
        processed_count: int | None = None,
        last_message_id: int | None = None,
        stats: Mapping[str, Any] | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        if status is not None and status not in VALID_IMPORT_STATUSES:
            raise AtlasError(f"Unsupported import status: {status!r}")
        now = _now_iso()
        async with self.db.transaction() as conn:
            row = await (await conn.execute("SELECT * FROM atlas_import_jobs WHERE id = ?", (job_id,))).fetchone()
            if row is None:
                raise AtlasNotFound(f"Import job not found: {job_id}")
            new_status = row["status"] if status is None else status
            new_total = row["total_estimated"] if total_estimated is None else int(total_estimated)
            new_processed = row["processed_count"] if processed_count is None else int(processed_count)
            new_last_msg = row["last_message_id"] if last_message_id is None else int(last_message_id)
            new_stats = row["stats_json"] if stats is None else json.dumps(dict(stats), ensure_ascii=False)
            new_error = row["error"] if error is None else error

            await conn.execute(
                """
                UPDATE atlas_import_jobs
                SET status = ?, total_estimated = ?, processed_count = ?, last_message_id = ?,
                    stats_json = ?, error = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_status, new_total, new_processed, new_last_msg, new_stats, new_error, now, job_id),
            )
            updated = await (await conn.execute("SELECT * FROM atlas_import_jobs WHERE id = ?", (job_id,))).fetchone()
            assert updated is not None
            return _import_job_from_row(updated)

    async def get_import_job(self, job_id: str) -> dict[str, Any] | None:
        row = await self.db.fetchone("SELECT * FROM atlas_import_jobs WHERE id = ?", (job_id,))
        return _import_job_from_row(row) if row is not None else None

    async def list_import_jobs(self, *, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if status is not None:
            if status not in VALID_IMPORT_STATUSES:
                raise AtlasError(f"Unsupported import status: {status!r}")
            rows = await self.db.fetchall(
                "SELECT * FROM atlas_import_jobs WHERE status = ? ORDER BY updated_at DESC LIMIT ?",
                (status, limit),
            )
        else:
            rows = await self.db.fetchall(
                "SELECT * FROM atlas_import_jobs ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            )
        return [_import_job_from_row(r) for r in rows]

    # The wiki as memory: vocabulary, hierarchy, episodes, keys, dates, the journal of the background work.

    async def normalise_word(self, axis: str, word: str, *, actor: str, label_ru: str = "", label_en: str = "",
                             description: str = "") -> str:
        raise NotImplementedError

    async def vocabulary(self, axis: str | None = None) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def put_word(self, axis: str, word: str, *, canonical: str | None = None, label_ru: str, label_en: str,
                       description: str = "", inverse: str | None = None, actor: str) -> dict[str, Any]:
        raise NotImplementedError

    async def list_nodes_filtered(self, f: NodeFilter, *, limit: int = 50, cursor: str | None = None) -> dict[str, Any]:
        raise NotImplementedError

    async def reshape_node(self, slug: str, op: ReshapeOp, *, actor: str, reason: str, run_id: str | None = None,
                           expected_version: int | None = None, title: str | None = None, parent: str | None = None,
                           kind: str | None = None) -> dict[str, Any]:
        raise NotImplementedError

    async def split_node(self, slug: str, parts: Sequence[SplitPart], *, actor: str, reason: str,
                         run_id: str | None = None) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def archive_node(self, slug: str, *, reason: str, actor: str, run_id: str | None = None) -> dict[str, Any]:
        raise NotImplementedError

    async def restore_node(self, slug: str, *, actor: str) -> dict[str, Any]:
        raise NotImplementedError

    async def unmerge(self, source_slug: str, *, actor: str) -> dict[str, Any]:
        raise NotImplementedError

    async def seal_episode(self, *, title: str, level: Level, period_from: str, period_to: str, summary_md: str,
                           items: Sequence[EpisodeItem], parent_slug: str | None = None, actor: str,
                           run_id: str | None = None) -> dict[str, Any]:
        raise NotImplementedError

    async def episodes(self, *, period_from: str, period_to: str, level: Level | None = None, person: str | None = None,
                       include_sensitive: bool) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def unsealed_raws(self, *, level: Level, before: str, job: str | None = None, limit: int = 200) -> list[RawItemResult]:
        raise NotImplementedError

    async def put_key(self, provider: str, namespace: str, ext_id: str, slug: str) -> None:
        raise NotImplementedError

    async def page_by_key(self, provider: str, namespace: str, ext_id: str) -> str | None:
        raise NotImplementedError

    async def put_date(self, node_slug: str, on: str, what: str, *, raw_id: str | None = None, yearly: bool = False) -> None:
        raise NotImplementedError

    async def dates_between(self, start: str, end: str, *, include_sensitive: bool) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def stamp(self, slug: str, version: int, *, run_id: str | None) -> None:
        raise NotImplementedError

    async def journal_add(self, entry: Mapping[str, Any]) -> str:
        raise NotImplementedError

    async def journal(self, *, cursor: str | None = None, run_id: str | None = None) -> dict[str, Any]:
        raise NotImplementedError

    async def run_start(self, wake: str, job: str) -> str:
        raise NotImplementedError

    async def run_finish(self, run_id: str, result: JobResult, usage: Mapping[str, Any]) -> None:
        raise NotImplementedError
