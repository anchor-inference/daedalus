"""SQLite and Obsidian vault store for Daedalus Atlas mode.

All writes keep SQLite (``atlas_nodes``, ``atlas_nodes_fts``, ``atlas_revisions``) and the
Markdown vault (``wiki/<slug>.md``, ``index.md``, ``log.md``) consistent inside a single
``Database.transaction()``. Read, search, graph-neighbor, and export queries enforce the
Sensitive Shield (``sensitivity != 'sensitive' AND deleted_at IS NULL``) directly in SQL
whenever ``include_sensitive=False``.
"""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import io
import json
import logging
import mimetypes
import secrets
import zipfile
from collections.abc import Awaitable, Callable, Mapping, Sequence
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
    VaultPaths,
    append_log_entry,
    ensure_vault_layout,
    render_index_md,
    render_node_markdown,
    rewrite_wikilinks,
    slugify_node,
    validate_slug,
    wiki_path_for,
    write_node_file,
)
from daedalus.host.filesystem import write_atomically, write_untranslated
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
_CANONICAL_FM_KEYS: frozenset[str] = frozenset((*CANONICAL_FRONTMATTER_ORDER, "summary"))

Publish = Callable[..., Awaitable[Any]]


class AtlasError(ValueError):
    """Base validation/domain error for Atlas operations."""

    status = 400


class AtlasNotFound(AtlasError):
    status = 404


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
    # Normalize YAML-parsed types (for example datetime.date) into JSON-safe values.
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


class AtlasStore:
    """Persistent Atlas knowledge graph, raw store, and Obsidian vault synchronizer."""

    def __init__(self, db: Database, vault_dir: Path, *, publish: Publish | None = None) -> None:
        self.db = db
        self.vault_dir = Path(vault_dir)
        self.wiki_dir = self.vault_dir / "wiki"
        self.raw_dir = self.vault_dir / "raw"
        self.publish = publish
        self._vault_lock = asyncio.Lock()

    def ensure_ready(self) -> VaultPaths:
        return ensure_vault_layout(self.vault_dir)

    async def _announce(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.publish is None:
            return
        try:
            await self.publish(event_type, payload)
        except Exception:
            logger.warning("Failed to publish %s event", event_type, exc_info=True)

    async def _refresh_index_conn(self, conn: aiosqlite.Connection) -> None:
        self.ensure_ready()
        node_rows = await (
            await conn.execute(
                "SELECT * FROM atlas_nodes WHERE deleted_at IS NULL ORDER BY updated_at DESC, slug ASC"
            )
        ).fetchall()
        cluster_rows = await (
            await conn.execute("SELECT * FROM atlas_clusters ORDER BY name ASC")
        ).fetchall()
        nodes = [_node_from_row(r) for r in node_rows]
        clusters = [_cluster_from_row(r) for r in cluster_rows]
        write_untranslated(self.vault_dir / "index.md", render_index_md(nodes, clusters))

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

    # -- raw items -------------------------------------------------------------------------------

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
        async with self._vault_lock:
            async with self.db.transaction() as conn:
                existing = await (
                    await conn.execute("SELECT * FROM atlas_raw_items WHERE sha256 = ?", (sha256,))
                ).fetchone()
                if existing is not None:
                    result = _raw_from_row(existing, deduplicated=True)
                    disk_path = self.vault_dir / result.path
                    if not disk_path.exists():
                        write_atomically(disk_path, data)
                    return result

                raw_id = _new_id()
                created_at = _now_iso()
                rel_path = f"raw/{_today_ymd()}/{raw_id}-{stem[:64]}{ext_part}"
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

    async def get_raw_item(self, raw_id: str) -> RawItemResult | None:
        row = await self.db.fetchone("SELECT * FROM atlas_raw_items WHERE id = ?", (raw_id,))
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

    async def list_raw_items(self, *, source_kind: str | None = None, limit: int = 100) -> list[RawItemResult]:
        if source_kind is not None:
            rows = await self.db.fetchall(
                "SELECT * FROM atlas_raw_items WHERE source_kind = ? ORDER BY created_at DESC LIMIT ?",
                (source_kind, limit),
            )
        else:
            rows = await self.db.fetchall(
                "SELECT * FROM atlas_raw_items ORDER BY created_at DESC LIMIT ?",
                (limit,),
            )
        return [_raw_from_row(r, deduplicated=False) for r in rows]

    # -- nodes & revisions -----------------------------------------------------------------------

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

        clean_aliases = _dedupe_str_list(aliases)
        clean_raw_refs = _dedupe_str_list(raw_refs)
        extra_fm = dict(frontmatter) if frontmatter else {}
        now = _now_iso()
        node_id = _new_id()

        async with self._vault_lock:
            async with self.db.transaction() as conn:
                if slug is not None:
                    safe_slug = validate_slug(slug)
                    existing = await (
                        await conn.execute("SELECT 1 FROM atlas_nodes WHERE slug = ?", (safe_slug,))
                    ).fetchone()
                    if existing is not None:
                        raise AtlasConflict(f"Atlas node slug already exists: {safe_slug}")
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
                _, file_hash = write_node_file(self.vault_dir, safe_slug, fm_doc, node_payload["body_md"])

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
                await self._refresh_index_conn(conn)
                append_log_entry(self.vault_dir, "node.create", f"[[{safe_slug}|{clean_title}]] ({kind})")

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
        now = _now_iso()

        async with self._vault_lock:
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

                diff_unified = "".join(
                    difflib.unified_diff(
                        current["body_md"].splitlines(keepends=True),
                        new_body.splitlines(keepends=True),
                        fromfile=f"a/{slug}.md",
                        tofile=f"b/{slug}.md",
                    )
                )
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
                _, file_hash = write_node_file(self.vault_dir, slug, fm_doc, new_body)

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
                await self._refresh_index_conn(conn)
                append_log_entry(self.vault_dir, "node.patch", f"[[{slug}|{new_title}]] v{new_version}: {reason.strip()}")

                updated_row = await (await conn.execute("SELECT * FROM atlas_nodes WHERE slug = ?", (slug,))).fetchone()
                assert updated_row is not None
                updated = _node_from_row(updated_row)

        await self._announce(
            "atlas.node.changed",
            {"slug": updated["slug"], "action": "updated", "version": updated["version"], "kind": updated["kind"]},
        )
        return updated

    async def list_revisions(self, slug: str, *, limit: int = 50) -> list[dict[str, Any]]:
        validate_slug(slug)
        rows = await self.db.fetchall(
            """
            SELECT * FROM atlas_revisions
            WHERE node_slug = ?
            ORDER BY version DESC, created_at DESC, rowid DESC
            LIMIT ?
            """,
            (slug, limit),
        )
        return [_revision_from_row(r) for r in rows]

    async def undo_node(self, slug: str, revision_id: str | None = None) -> dict[str, Any]:
        validate_slug(slug)
        now = _now_iso()

        async with self._vault_lock:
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

                diff_unified = "".join(
                    difflib.unified_diff(
                        current["body_md"].splitlines(keepends=True),
                        restored_body.splitlines(keepends=True),
                        fromfile=f"a/{slug}.md",
                        tofile=f"b/{slug}.md",
                    )
                )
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
                _, file_hash = write_node_file(self.vault_dir, slug, fm_doc, restored_body)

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
                await self._refresh_index_conn(conn)
                append_log_entry(self.vault_dir, "node.undo", f"[[{slug}|{restored_title}]] restored to v{new_version} (from {rev['id']})")

                updated_row = await (await conn.execute("SELECT * FROM atlas_nodes WHERE slug = ?", (slug,))).fetchone()
                assert updated_row is not None
                updated = _node_from_row(updated_row)

        await self._announce(
            "atlas.node.changed",
            {"slug": updated["slug"], "action": "updated", "version": updated["version"], "kind": updated["kind"]},
        )
        return updated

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

        async with self._vault_lock:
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
                wiki_path_for(self.vault_dir, slug).unlink(missing_ok=True)
                await self._refresh_index_conn(conn)
                append_log_entry(self.vault_dir, "node.delete", f"[[{slug}|{current['title']}]] ({reason})")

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

        async with self._vault_lock:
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

                # Re-point edges while avoiding self-loops and UNIQUE(from_slug, to_slug, relation) collisions.
                edge_rows = await (
                    await conn.execute(
                        "SELECT * FROM atlas_edges WHERE from_slug = ? OR to_slug = ?",
                        (source_slug, source_slug),
                    )
                ).fetchall()
                for edge_row in edge_rows:
                    new_from = target_slug if edge_row["from_slug"] == source_slug else str(edge_row["from_slug"])
                    new_to = target_slug if edge_row["to_slug"] == source_slug else str(edge_row["to_slug"])
                    if new_from == new_to:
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
                        await conn.execute("DELETE FROM atlas_edges WHERE id = ?", (edge_row["id"],))
                    else:
                        await conn.execute(
                            "UPDATE atlas_edges SET from_slug = ?, to_slug = ? WHERE id = ?",
                            (new_from, new_to, edge_row["id"]),
                        )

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

                # Rewrite wikilinks in all other live nodes that point to the merged source.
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
                    _, other_hash = write_node_file(self.vault_dir, other["slug"], other_fm, rewritten)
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

                new_version = target["version"] + 1
                diff_unified = "".join(
                    difflib.unified_diff(
                        target["body_md"].splitlines(keepends=True),
                        combined_body.splitlines(keepends=True),
                        fromfile=f"a/{target_slug}.md",
                        tofile=f"b/{target_slug}.md",
                    )
                )
                prev_snapshot = _build_revision_snapshot(target)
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
                _, file_hash = write_node_file(self.vault_dir, target_slug, fm_doc, combined_body)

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
                wiki_path_for(self.vault_dir, source_slug).unlink(missing_ok=True)
                await self._refresh_index_conn(conn)
                append_log_entry(
                    self.vault_dir,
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

    # -- read / search / Sensitive Shield --------------------------------------------------------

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

    # -- edges & graph neighbors -----------------------------------------------------------------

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

    # -- vault watcher / reconciler hooks --------------------------------------------------------

    async def apply_external_edit(
        self,
        slug: str,
        frontmatter: Mapping[str, Any],
        body_md: str,
        disk_hash: str,
    ) -> bool:
        validate_slug(slug)
        now = _now_iso()

        async with self._vault_lock:
            async with self.db.transaction() as conn:
                row = await (
                    await conn.execute("SELECT * FROM atlas_nodes WHERE slug = ? AND deleted_at IS NULL", (slug,))
                ).fetchone()
                if row is None:
                    return False
                current = _node_from_row(row)
                if current["file_hash"] == disk_hash:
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
                diff_unified = "".join(
                    difflib.unified_diff(
                        current["body_md"].splitlines(keepends=True),
                        clean_body.splitlines(keepends=True),
                        fromfile=f"a/{slug}.md",
                        tofile=f"b/{slug}.md",
                    )
                )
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
                await self._refresh_index_conn(conn)
                append_log_entry(self.vault_dir, "node.sync", f"[[{slug}|{new_title}]] synced from vault edit")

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

        async with self._vault_lock:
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
                await self._refresh_index_conn(conn)
                append_log_entry(self.vault_dir, f"node.{action}", f"[[{slug}|{title}]] imported from vault")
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
        async with self._vault_lock:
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
                await self._refresh_index_conn(conn)
                append_log_entry(self.vault_dir, "node.delete", f"[[{slug}|{node['title']}]] (obsidian_deleted)")
        await self._announce(
            "atlas.node.changed",
            {"slug": slug, "action": "deleted", "version": node["version"], "kind": node["kind"]},
        )
        return True

    async def materialize_node_file(self, slug: str) -> None:
        validate_slug(slug)
        async with self._vault_lock:
            async with self.db.transaction() as conn:
                row = await (
                    await conn.execute("SELECT * FROM atlas_nodes WHERE slug = ? AND deleted_at IS NULL", (slug,))
                ).fetchone()
                if row is None:
                    raise AtlasNotFound(f"Atlas node not found: {slug}")
                node = _node_from_row(row)
                cluster_name = await self._cluster_name_conn(conn, node["cluster_id"])
                fm_doc = _build_node_frontmatter(node, cluster_name=cluster_name)
                _, file_hash = write_node_file(self.vault_dir, slug, fm_doc, node["body_md"])
                if file_hash != node["file_hash"]:
                    await conn.execute("UPDATE atlas_nodes SET file_hash = ? WHERE slug = ?", (file_hash, slug))

    # -- ZIP export (Sensitive Shield enforced in SQL) -------------------------------------------

    async def export_vault_zip(self, *, include_sensitive: bool = False) -> bytes:
        self.ensure_ready()
        shield_sql = "" if include_sensitive else " AND sensitivity != 'sensitive'"
        node_rows = await self.db.fetchall(
            f"SELECT * FROM atlas_nodes WHERE deleted_at IS NULL{shield_sql} ORDER BY slug ASC"
        )
        exported_nodes = [_node_from_row(r) for r in node_rows]
        cluster_rows = await self.db.fetchall("SELECT * FROM atlas_clusters ORDER BY name ASC")
        clusters = [_cluster_from_row(r) for r in cluster_rows]
        raw_rows = await self.db.fetchall("SELECT * FROM atlas_raw_items ORDER BY created_at ASC")

        allowed_raw_ids: set[str] = set()
        for node in exported_nodes:
            allowed_raw_ids.update(node["raw_refs"])

        sensitive_slugs: set[str] = set()
        if not include_sensitive:
            # Include soft-deleted, merged, and previously sensitive nodes so historical log.md entries never leak.
            sens_rows = await self.db.fetchall(
                """
                SELECT slug FROM atlas_nodes WHERE sensitivity = 'sensitive'
                UNION
                SELECT DISTINCT node_slug AS slug FROM atlas_revisions WHERE prev_sensitivity = 'sensitive'
                """
            )
            sensitive_slugs = {str(s_row["slug"]) for s_row in sens_rows if s_row["slug"]}

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
            schema_path = self.vault_dir / "schema.md"
            if schema_path.exists():
                archive.write(schema_path, arcname="schema.md")

            index_md = render_index_md(exported_nodes, clusters)
            archive.writestr("index.md", index_md.encode("utf-8"))

            log_path = self.vault_dir / "log.md"
            if log_path.exists():
                log_text = log_path.read_text(encoding="utf-8")
                if not include_sensitive and sensitive_slugs:
                    filtered_lines = [
                        line
                        for line in log_text.splitlines(keepends=True)
                        if not any(
                            f"[[{s}|" in line or f"[[{s}]]" in line or f"[[{s}#" in line
                            for s in sensitive_slugs
                        )
                    ]
                    log_text = "".join(filtered_lines)
                archive.writestr("log.md", log_text.encode("utf-8"))

            cluster_map = {c["id"]: c["name"] for c in clusters}
            for node in exported_nodes:
                slug = node["slug"]
                disk_file = wiki_path_for(self.vault_dir, slug)
                if disk_file.exists():
                    archive.write(disk_file, arcname=f"wiki/{slug}.md")
                else:
                    fm_doc = _build_node_frontmatter(node, cluster_name=cluster_map.get(node["cluster_id"] or ""))
                    archive.writestr(
                        f"wiki/{slug}.md",
                        render_node_markdown(fm_doc, node["body_md"]).encode("utf-8"),
                    )

            for raw_row in raw_rows:
                raw_id = str(raw_row["id"])
                rel_path = str(raw_row["path"])
                if not include_sensitive and raw_id not in allowed_raw_ids:
                    continue
                disk_raw = self.vault_dir / rel_path
                if disk_raw.exists() and disk_raw.is_file():
                    archive.write(disk_raw, arcname=rel_path)

        return buffer.getvalue()

    # -- clusters --------------------------------------------------------------------------------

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
        async with self._vault_lock:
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
                await self._refresh_index_conn(conn)
                rows = await (await conn.execute("SELECT * FROM atlas_clusters ORDER BY node_count DESC, name ASC")).fetchall()
                result = [_cluster_from_row(r) for r in rows]
                edge_count_row = await (await conn.execute("SELECT COUNT(*) AS c FROM atlas_edges")).fetchone()
                edge_count = int(edge_count_row["c"]) if edge_count_row else 0

        await self._announce(
            "atlas.graph.changed",
            {"edge_count": edge_count, "cluster_count": len(result), "reason": "clusters_recomputed"},
        )
        return result

    # -- drops -----------------------------------------------------------------------------------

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
    ) -> dict[str, Any]:
        if status not in VALID_DROP_STATUSES:
            raise AtlasError(f"Unsupported drop status: {status!r}")
        drop_id = _new_id()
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

    async def list_drops(self, *, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if status is not None:
            rows = await self.db.fetchall(
                "SELECT * FROM atlas_drops WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                (status, limit),
            )
        else:
            rows = await self.db.fetchall(
                "SELECT * FROM atlas_drops ORDER BY created_at DESC LIMIT ?",
                (limit,),
            )
        return [_drop_from_row(r) for r in rows]

    # -- lint issues -----------------------------------------------------------------------------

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

    # -- reminders -------------------------------------------------------------------------------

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

    # -- telegram sessions -----------------------------------------------------------------------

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

    # -- import jobs -----------------------------------------------------------------------------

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
