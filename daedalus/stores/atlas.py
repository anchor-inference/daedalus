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
import sqlite3
import struct
import time
import zipfile
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiosqlite

from daedalus.atlas.markdown import (
    CANONICAL_FRONTMATTER_ORDER,
    SENSITIVITY_RANK,
    VALID_KINDS,
    VALID_SENSITIVITIES,
    WIKILINK_RE,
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
from daedalus.atlas.model import LEVELS, ROLES, EpisodeItem, JobResult, Level, NodeFilter, ReshapeOp, SplitPart
from daedalus.atlas.scrub import GONE, Traces
from daedalus.atlas.scrub import words as scrub_words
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

def _squash(text: str) -> str:
    """Text with every run of whitespace as one space, for comparing a quote with the words it quotes."""
    return " ".join(text.split())


def _period_end(day_or_time: str) -> str:
    """A window's end as an upper bound: a bare day takes in that whole day."""
    return f"{day_or_time}T99" if len(day_or_time) == 10 else day_or_time


def page_sections(body: str) -> dict[str, str]:
    """A page's ``## `` sections by heading, in order."""
    out: dict[str, str] = {}
    current: str | None = None
    for line in body.splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
            out[current] = ""
        elif current is not None:
            out[current] += line + "\n"
    return {k: v.strip() for k, v in out.items()}


def _lead(body: str) -> str:
    """What a page says before its first ``## `` heading."""
    return body.split("\n## ", 1)[0].strip() if not body.startswith("## ") else ""


_WORD_RE = re.compile(r"[\w][\w'.-]*", re.UNICODE)
"""A word as :func:`daedalus.stores.sqlite.fts_query` cuts one, for building the alias phrase."""

ARCHIVED_SQL = "{t}archived_at IS NOT NULL"
"""Whether a page was archived from the hygiene screen. An archived page leaves the default listings, the
search and the graph; it stays readable by its address and in the listing's "archived" filter."""

OUTSIDE_SQL = "{t}sensitivity != 'sensitive' AND {t}role NOT IN ('profile', 'overview', 'filing') AND {t}archived_at IS NULL"
"""What a reader outside the mode may see of a page, with ``{t}`` the table's alias and its dot (or empty):
never a sensitive page, never the profile (it is about the operator) or the two maps (they summarise
everything, sensitive pages included), never an archived page. Every query of this module that runs with
``include_sensitive=False`` carries it, which a test checks by reading the source."""


def outside(alias: str = "") -> str:
    """:data:`OUTSIDE_SQL` for the table called ``alias`` in the query, in parentheses."""
    return "(" + OUTSIDE_SQL.format(t=f"{alias}." if alias else "") + ")"


_OUT, _OUT_N, _OUT_O, _OUT_A, _OUT_B, _OUT_NF, _OUT_NT, _OUT_PN, _OUT_P = (outside(a) for a in ("", "n", "o", "a", "b", "nf", "nt", "pn", "p"))


_SENSITIVE_RAW_SQL = f"""
    (
        EXISTS (
            SELECT 1 FROM atlas_nodes sn, json_each(sn.raw_refs_json) ref
            WHERE (sn.sensitivity = 'sensitive' OR sn.role IN ('profile', 'overview', 'filing')) AND (ref.value = r.id OR ref.value = r.path)
        )
        OR EXISTS (
            SELECT 1 FROM atlas_drops d, json_each(d.created_nodes_json) made
            JOIN atlas_nodes dn ON dn.slug = made.value
            WHERE d.raw_id = r.id AND (dn.sensitivity = 'sensitive' OR dn.role IN ('profile', 'overview', 'filing'))
        )
    )
    AND NOT EXISTS (
        SELECT 1 FROM atlas_nodes pn, json_each(pn.raw_refs_json) ref
        WHERE pn.deleted_at IS NULL AND {_OUT_PN} AND (ref.value = r.id OR ref.value = r.path)
    )
"""
"""True for a raw item ``r`` that only sensitive pages stand on: a sensitive page cites it (by id or by
vault path) or a drop turned it into a sensitive page, and no live page outside the shield cites it.
Deleted sensitive pages count, so deleting the page does not make the scan behind it public. An item a
normal page also cites stays visible with that page, as the export always shipped it."""
_AUTHORED_BY = """EXISTS (SELECT 1 FROM json_each({raw}.ocr_json, '$.author.keys') au JOIN atlas_keys ak
                           ON ak.provider = json_extract(au.value, '$[0]') AND ak.namespace = json_extract(au.value, '$[1]')
                              AND ak.ext_id = json_extract(au.value, '$[2]')
                           WHERE ak.node_slug = ?)"""
"""True for a raw item ``{raw}`` that the person whose page is the parameter wrote: one of the message's author keys
(recorded by the import) is bound to that page. Matched by key, so a message from Masha is hers whatever her name
is written as, and a namesake's is not."""
_CANONICAL_FM_KEYS: frozenset[str] = frozenset((*CANONICAL_FRONTMATTER_ORDER, "summary"))

Publish = Callable[..., Awaitable[Any]]


class AtlasError(ValueError):
    """Base validation/domain error for Atlas operations. ``code`` is what a route sends for the app to word: the
    message is an internal sentence (with a slug in it), never the text the operator reads."""

    status = 400
    code = "atlas.refused"


class AtlasNotFound(AtlasError):
    status = 404
    code = "atlas.not_found"


class QuoteNotFound(AtlasError):
    """An episode quoted words its raw item does not hold: a quote is the operator's exact words or nothing."""


class AlreadySealed(AtlasError):
    """A raw item is already sealed into an episode at that level; reopening one means archiving it with a reason."""


class VocabularyRefused(AtlasError):
    """A kind or relation that is not a well-formed word, or a new one past the vocabulary's caps."""


class AtlasConflict(AtlasError):
    status = 409
    code = "atlas.conflict"


class AtlasRemoved(AtlasConflict):
    """What is being stored is what the operator deleted for good, and the way in is not his own hand: a
    background path (an import, a lookup, the vault's watcher) keeps it out. ``removed_at`` says when."""

    code = "atlas.removed"

    def __init__(self, message: str, removed_at: str) -> None:
        super().__init__(message)
        self.removed_at = removed_at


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
    revived: str = ""
    """When the operator had deleted these bytes for good, if his own drop just brought them back."""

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
    """A page as callers see it. ``frontmatter`` is the page's header as its file carries it: the keys only the
    page has, plus ``role``, ``parent``, ``settled``, ``archived`` and ``archive_reason`` read from their columns,
    so a caller that edits the header and passes it back moves those columns the same way the file would."""
    aliases = _json_loads(row["aliases_json"], [])
    stored = _json_loads(row["frontmatter_json"], {})
    raw_refs = _json_loads(row["raw_refs_json"], [])
    node = {
        "id": str(row["id"]),
        "slug": str(row["slug"]),
        "kind": str(row["kind"]),
        "title": str(row["title"]),
        "summary": str(row["summary"]),
        "body_md": str(row["body_md"]),
        "aliases": [str(a) for a in aliases] if isinstance(aliases, list) else [],
        "frontmatter": {},
        "raw_refs": [str(r) for r in raw_refs] if isinstance(raw_refs, list) else [],
        "cluster_id": str(row["cluster_id"]) if row["cluster_id"] is not None else None,
        "sensitivity": str(row["sensitivity"]),
        "confidence": float(row["confidence"]),
        "version": int(row["version"]),
        "file_hash": str(row["file_hash"]),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
        "deleted_at": str(row["deleted_at"]) if row["deleted_at"] is not None else None,
        "role": str(row["role"]),
        "parent_slug": str(row["parent_slug"]) if row["parent_slug"] is not None else None,
        "settled": bool(row["settled"]),
        "settled_version": int(row["settled_version"]),
        "archived_at": str(row["archived_at"]) if row["archived_at"] is not None else None,
        "archive_reason": str(row["archive_reason"]),
        "occurred_from": str(row["occurred_from"]) if row["occurred_from"] is not None else None,
        "occurred_to": str(row["occurred_to"]) if row["occurred_to"] is not None else None,
    }
    node["frontmatter"] = {**(stored if isinstance(stored, dict) else {}), **_structure_header(node)}
    return node


STRUCTURE_KEYS: tuple[str, ...] = ("role", "parent", "settled", "archived", "archive_reason")
"""Header keys that are columns, not the page's own frontmatter."""


def _structure_header(node: Mapping[str, Any]) -> dict[str, Any]:
    """The header lines the columns stand for; a default (no role, no parent, settled, not archived) writes none."""
    header: dict[str, Any] = {}
    if node.get("role"):
        header["role"] = node["role"]
    if node.get("parent_slug"):
        header["parent"] = f"[[{node['parent_slug']}]]"
    if node.get("settled") is False:
        header["settled"] = False
    if node.get("archived_at"):
        header["archived"] = node["archived_at"]
        if node.get("archive_reason"):
            header["archive_reason"] = node["archive_reason"]
    return header


def _falsy(value: Any) -> bool:
    return value is None or value is False or value == 0 or str(value).strip().lower() in ("", "false", "no", "0")


def parent_from_header(value: Any) -> str | None:
    """``[[slug]]``, ``[[slug|Title]]`` or a bare slug, as Obsidian or the operator writes a parent."""
    text = str(value or "").strip()
    if text.startswith("[[") and text.endswith("]]"):
        text = text[2:-2].split("|", 1)[0].split("#", 1)[0]
    text = text.strip()
    return text if text and is_page_slug(text) else None


def _split_header(frontmatter: Mapping[str, Any], current: Mapping[str, Any] | None, *, now: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """A header passed to a write, cut into the page's own keys and the columns it moves.

    ``settled``, ``archived`` and ``archive_reason`` were header keys before they were columns, and every
    writer passes the whole header back, so a missing key means "not": the page is settled and not archived.
    ``role`` and ``parent`` move only when the key is there, since a writer that built a fresh header for a
    page under a parent did not mean to take it out."""
    own = {str(k): v for k, v in frontmatter.items() if str(k) not in STRUCTURE_KEYS}
    columns: dict[str, Any] = {"settled": 0 if "settled" in frontmatter and _falsy(frontmatter["settled"]) else 1}
    archived = frontmatter.get("archived")
    if _falsy(archived):
        columns["archived_at"], columns["archive_reason"] = None, ""
    else:
        text = str(archived)
        previous = current.get("archived_at") if current else None
        columns["archived_at"] = text if re.match(r"^\d{4}-\d{2}-\d{2}", text) else (previous or now)
        columns["archive_reason"] = str(frontmatter.get("archive_reason") or "")
    if "role" in frontmatter:
        role = str(frontmatter.get("role") or "")
        if role in ROLES:
            columns["role"] = role
    if "parent" in frontmatter:
        columns["parent_slug"] = parent_from_header(frontmatter.get("parent"))
    return own, columns


WORD_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
"""A kind or relation: English, so one vocabulary serves both languages, and short enough to be a label key."""
WORD_CAPS: dict[str, int] = {"kind": 40, "relation": 30}
"""The most words an axis holds, synonyms aside. A vocabulary that grows without bound stops being one:
past this, a new word is refused with the nearest existing words, and the writer picks one of them."""


def word_key(word: str) -> str:
    """Lower-cased, with spaces and dashes as underscores: the form a word is looked up and stored in."""
    return re.sub(r"[\s-]+", "_", str(word).strip().lower())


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


REWRITE_KEY = "atlas.episodes.rewrite"
"""kv: the live episodes that lost messages to a removal and wait for the roll-up to write them again."""
KEPT_OUT_KEY = "atlas.removed.kept_out"
"""kv: how many times each background path brought back something deleted for good, ``{way: n}``."""
REMEMBERED_REF = re.compile(r"^(tg:|https?://|helper:)")
"""A source ref that names one thing (a Telegram message, an address, a helper's file) and so is remembered when
its source is deleted. A hand drop's ref says only where it was dropped from ("app"), which every drop shares."""


def source_keys(source_ref: str) -> list[str]:
    """The keys a removed source is remembered by: its ref, and for an album (``tg:<chat>:<first>-<last>``) each
    end as a message of its own, since a later import may read the album's messages one by one."""
    ref = source_ref.strip()
    if not ref or not REMEMBERED_REF.match(ref):
        return []
    keys = [ref]
    head, _, ids = ref.rpartition(":")
    if head and "-" in ids:
        keys += [f"{head}:{part}" for part in ids.split("-") if part]
    return keys


def page_key(slug: str) -> str:
    """A deleted page's tombstone key: a hash of its slug, so the vault's file of that name coming back (a sync
    restoring it) is known for what it is, while the slug itself, words of its title, is kept nowhere."""
    return "page:" + hashlib.sha256(slug.encode("utf-8")).hexdigest()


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
            if str(key) not in STRUCTURE_KEYS:
                fm[str(key)] = value
    fm["id"] = node["id"]
    fm["slug"] = node["slug"]
    # A kind written by hand that the vocabulary could not take stays in the file as the operator wrote it.
    fm["kind"] = fm.pop("kind_written", None) or node["kind"]
    fm.update(_structure_header(node))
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
        "role": node.get("role", ""),
        "parent_slug": node.get("parent_slug"),
        "settled": node.get("settled", True),
        "settled_version": int(node.get("settled_version", 0)),
        "archived_at": node.get("archived_at"),
        "archive_reason": node.get("archive_reason", ""),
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
        self.language: Callable[[], str] = lambda: ""
        """The operator's language, what ``index.md`` is written in; the Atlas service sets it from his setting."""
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
        rendered = await self._render_index_conn(conn, include_sensitive=True)
        try:
            if index_path.read_text(encoding="utf-8") == rendered:
                return
        except (OSError, UnicodeDecodeError):
            pass
        if journal is not None:
            journal.remember(index_path)
        write_untranslated(index_path, rendered)

    async def _render_index_conn(self, conn: aiosqlite.Connection, *, include_sensitive: bool) -> str:
        """``index.md`` in the operator's language with the vocabulary's labels: the one way it is rendered, for the
        file and for every reader (the Memory screen read a second, English rendering)."""
        words = await (await conn.execute("SELECT word, label_ru, label_en FROM atlas_vocabulary WHERE axis = 'kind'")).fetchall()
        labels = {str(w["word"]): {"label_ru": str(w["label_ru"] or ""), "label_en": str(w["label_en"] or "")} for w in words}
        return render_index_md(await self._index_rows_conn(conn, include_sensitive=include_sensitive), await self._clusters_conn(conn),
                               lang=self.language(), labels=labels)

    async def _index_rows_conn(self, conn: aiosqlite.Connection, *, include_sensitive: bool) -> list[dict[str, Any]]:
        # Only the columns the index shows. Reading every body to list titles made each page write
        # read the whole wiki.
        shield = "" if include_sensitive else f" AND {_OUT}"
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

    async def _live_slug_conn(self, conn: aiosqlite.Connection, slug: str) -> bool:
        return await (await conn.execute("SELECT 1 FROM atlas_nodes WHERE slug = ? AND deleted_at IS NULL", (slug,))).fetchone() is not None

    async def _period_conn(self, conn: aiosqlite.Connection, raw_refs: Sequence[str]) -> tuple[str | None, str | None]:
        """When the sources a page stands on happened: the first and last ``occurred_at`` among them."""
        if not raw_refs:
            return None, None
        marks = ", ".join("?" for _ in raw_refs)
        row = await (await conn.execute(
            f"SELECT min(occurred_at) AS a, max(occurred_at) AS b FROM atlas_raw_items WHERE id IN ({marks}) OR path IN ({marks})",
            (*raw_refs, *raw_refs))).fetchone()
        return (row["a"], row["b"]) if row is not None else (None, None)

    async def _check_parent_conn(self, conn: aiosqlite.Connection, slug: str, parent: str | None) -> None:
        """A parent must be a live page, and no page may end up its own ancestor. The walk is bounded, so a
        hierarchy damaged by hand still answers instead of looping."""
        if parent is None:
            return
        if parent == slug:
            raise AtlasError(f"{slug} cannot be its own parent")
        if not await self._live_slug_conn(conn, parent):
            raise AtlasNotFound(f"Parent page not found: {parent}")
        seen = parent
        for _ in range(16):
            row = await (await conn.execute("SELECT parent_slug FROM atlas_nodes WHERE slug = ?", (seen,))).fetchone()
            if row is None or row["parent_slug"] is None:
                return
            seen = str(row["parent_slug"])
            if seen == slug:
                raise AtlasError(f"{parent} is under {slug}: moving {slug} there would make a cycle")
        raise AtlasError(f"{parent} is more than 16 levels deep")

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
        removed: str = "refuse",
        way: str = "background",
    ) -> RawItemResult:
        """Keep the bytes as a raw item (the same bytes once: a second call returns the first item).

        Bytes or a source the operator deleted for good meet his decision here, whichever way they come in.
        ``removed="refuse"`` (every background path: an import, a lookup, a helper's result) raises
        :class:`AtlasRemoved` and counts it under ``way``; ``removed="lift"`` is his own hand dropping it again,
        a fresh decision: it is stored, the tombstone is lifted, and the result's ``revived`` says when he had
        deleted it, for the drop's quiet note."""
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
        try:
            return await self._register_raw(data, sha256, source_kind, source_ref, inferred_mime, stem, ext_part, extracted_text, ocr_json,
                                            status, removed, way)
        except AtlasRemoved:
            await self.count_kept_out(way)
            raise

    async def _register_raw(self, data: bytes, sha256: str, source_kind: str, source_ref: str, inferred_mime: str, stem: str, ext_part: str,
                            extracted_text: str, ocr_json: dict[str, Any] | None, status: str, removed: str, way: str) -> RawItemResult:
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

                revived = ""
                keys = [sha256, *source_keys(source_ref)]
                stone = await (await conn.execute(
                    f"SELECT removed_at FROM atlas_tombstones WHERE kind IN ('sha256', 'source') AND key IN ({', '.join('?' for _ in keys)}) ORDER BY removed_at DESC LIMIT 1",
                    keys)).fetchone()
                if stone is not None:
                    if removed != "lift":
                        raise AtlasRemoved(f"the operator deleted this for good on {str(stone['removed_at'])[:10]}; it is kept out unless he drops it in himself",
                                           str(stone["removed_at"]))
                    revived = str(stone["removed_at"])
                    await conn.execute(f"DELETE FROM atlas_tombstones WHERE kind IN ('sha256', 'source') AND key IN ({', '.join('?' for _ in keys)})", keys)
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
                return replace(_raw_from_row(row, deduplicated=False), revived=revived)

    async def count_kept_out(self, way: str) -> None:
        """One more thing a background path brought that the operator had deleted, counted by the way it came."""
        counts = await self.kept_out()
        counts[way] = counts.get(way, 0) + 1
        await self.kv_set(KEPT_OUT_KEY, counts)

    async def kept_out(self) -> dict[str, int]:
        """How many times each background path came back with something deleted for good and was kept out."""
        found = await self.kv_get(KEPT_OUT_KEY)
        return {str(k): int(v) for k, v in found.items()} if isinstance(found, dict) else {}

    async def get_raw_item(self, raw_id: str, *, include_sensitive: bool = False) -> RawItemResult | None:
        shield = "" if include_sensitive else f" AND NOT ({_SENSITIVE_RAW_SQL})"
        row = await self.db.fetchone(f"SELECT * FROM atlas_raw_items r WHERE r.id = ?{shield}", (raw_id,))
        return _raw_from_row(row, deduplicated=False) if row is not None else None

    async def set_raw_author(self, raw_ids: Sequence[str], author: Mapping[str, Any]) -> None:
        """Record who wrote a message on its raw items (``ocr_json.author``: ``{name, keys}``), what the person
        filter and People match against the keys bound to a person page."""
        keys = [[str(part) for part in key] for key in author.get("keys") or [] if isinstance(key, list | tuple) and len(key) == 3 and all(key)]
        if not raw_ids or not keys:
            return
        value = json.dumps({"name": str(author.get("name") or ""), "keys": keys}, ensure_ascii=False)
        await self.db.execute(f"UPDATE atlas_raw_items SET ocr_json = json_set(ocr_json, '$.author', json(?)) WHERE id IN ({','.join('?' for _ in raw_ids)})",
                              (value, *raw_ids))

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
            if ocr_json is not None and "author" not in ocr_json and (author := _json_loads(row["ocr_json"], {}).get("author")):
                # Who wrote the message is not part of reading it: a reading replaces what was read, never who wrote it.
                ocr_json = {**ocr_json, "author": author}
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
        role: str = "",
        parent: str | None = None,
        run_id: str | None = None,
        period: tuple[str, str] | None = None,
    ) -> dict[str, Any]:
        """A new page. ``kind`` goes through the vocabulary (a new well-formed word is taken); ``role`` is the
        host's and closed; ``period`` is set by an episode, whose period is what it covers rather than the
        dates of its sources."""
        clean_title = title.strip()
        if not clean_title:
            raise AtlasError("Node title must not be empty")
        if role not in ROLES:
            raise AtlasError(f"Unsupported role: {role!r}")
        if sensitivity not in VALID_SENSITIVITIES:
            raise AtlasError(f"Unsupported sensitivity: {sensitivity!r}")
        if actor not in VALID_ACTORS:
            raise AtlasError(f"Unsupported actor: {actor!r}")

        _check_body_size(body_md)
        clean_aliases = _dedupe_str_list(aliases)
        clean_raw_refs = _dedupe_str_list(raw_refs)
        now = _now_iso()
        extra_fm, columns = _split_header(frontmatter or {}, None, now=now)
        node_id = _new_id()

        async with self._vault_write() as journal:
            async with self.db.transaction() as conn:
                kind = await self._normalise_conn(conn, "kind", kind, actor=actor)
                if parent is not None:
                    columns["parent_slug"] = parent
                if columns.get("parent_slug") and not await self._live_slug_conn(conn, columns["parent_slug"]):
                    raise AtlasNotFound(f"Parent page not found: {columns['parent_slug']}")
                occurred = period or await self._period_conn(conn, clean_raw_refs)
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
                    "role": role,
                    "parent_slug": columns.get("parent_slug"),
                    "settled": bool(columns["settled"]),
                    "archived_at": columns["archived_at"],
                    "archive_reason": columns["archive_reason"],
                }
                fm_doc = _build_node_frontmatter(node_payload, cluster_name=cluster_name)
                _, file_hash = self._write_node(journal, safe_slug, fm_doc, node_payload["body_md"])

                await conn.execute(
                    """
                    INSERT INTO atlas_nodes(
                        id, slug, kind, title, summary, body_md, aliases_json, frontmatter_json,
                        raw_refs_json, cluster_id, sensitivity, confidence, version, file_hash,
                        created_at, updated_at, deleted_at, role, parent_slug, settled, archived_at, archive_reason,
                        occurred_from, occurred_to
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?)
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
                        role,
                        columns.get("parent_slug"),
                        columns["settled"],
                        columns["archived_at"],
                        columns["archive_reason"],
                        occurred[0],
                        occurred[1],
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
                        prev_aliases_json, prev_frontmatter_json, prev_sensitivity, actor, reason, raw_id, created_at, run_id
                    ) VALUES (?, ?, 1, '', '', '', '', '[]', '{}', ?, ?, ?, ?, ?, ?)
                    """,
                    (_new_id(), safe_slug, sensitivity, actor, reason, raw_id, now, run_id),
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
        role: str | None = None,
        parent: str | None = _UNSET,
        settled_version: int | None = None,
        run_id: str | None = None,
        period: tuple[str | None, str | None] | None = None,
    ) -> dict[str, Any]:
        """Change a page; each change is one revision. A ``frontmatter`` passed is the whole header (as
        :func:`_node_from_row` gives it), so ``settled`` or ``archived`` left out of it clear them. ``parent``
        None takes the page out from under its parent; ``settled_version`` stamps the version a pass left it at."""
        if not reason or not reason.strip():
            raise AtlasError("Patch reason must not be empty")
        if actor not in VALID_ACTORS:
            raise AtlasError(f"Unsupported actor: {actor!r}")
        if role is not None and role not in ROLES:
            raise AtlasError(f"Unsupported role: {role!r}")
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
                new_kind = current["kind"] if kind is None else await self._normalise_conn(conn, "kind", kind, actor=actor)
                new_summary = current["summary"] if summary is None else summary
                new_body = current["body_md"] if body_md is None else body_md.replace("\r\n", "\n")
                new_aliases = current["aliases"] if aliases is None else _dedupe_str_list(aliases)
                new_extra_fm, columns = _split_header(current["frontmatter"] if frontmatter is None else frontmatter, current, now=now)
                if actor == "operator" and frontmatter is None and (body_md is not None or title is not None or summary is not None):
                    # The operator's own edit settles a page filed in doubt; the doubt stays in this revision.
                    columns["settled"] = 1
                    new_extra_fm.pop("doubt", None)
                if role is not None:
                    columns["role"] = role
                if parent is not _UNSET:
                    columns["parent_slug"] = parent
                structure = {key: columns.get(key, current[key]) for key in ("role", "parent_slug", "archived_at", "archive_reason")}
                structure["settled"] = bool(columns["settled"])
                if structure["parent_slug"] != current["parent_slug"]:
                    await self._check_parent_conn(conn, slug, structure["parent_slug"])
                new_cluster_id = current["cluster_id"] if cluster_id is _UNSET else cluster_id
                new_sensitivity = current["sensitivity"] if sensitivity is None else sensitivity
                new_confidence = current["confidence"] if confidence is None else float(confidence)

                merged_refs = list(current["raw_refs"]) if raw_refs is None else list(raw_refs)
                if raw_ref:
                    merged_refs.append(raw_ref)
                new_raw_refs = _dedupe_str_list(merged_refs)
                new_version = current["version"] + 1
                # An episode's period is what it covers; another page's follows the sources it cites.
                if period is not None:
                    occurred = period
                elif structure["role"] == "episode":
                    occurred = (current["occurred_from"], current["occurred_to"])
                else:
                    occurred = await self._period_conn(conn, new_raw_refs)
                stamp = current["settled_version"] if settled_version is None else int(settled_version)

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
                    **structure,
                }
                fm_doc = _build_node_frontmatter(updated_payload, cluster_name=cluster_name)
                _, file_hash = self._write_node(journal, slug, fm_doc, new_body)

                await conn.execute(
                    """
                    UPDATE atlas_nodes
                    SET kind = ?, title = ?, summary = ?, body_md = ?, aliases_json = ?,
                        frontmatter_json = ?, raw_refs_json = ?, cluster_id = ?, sensitivity = ?,
                        confidence = ?, version = ?, file_hash = ?, updated_at = ?,
                        role = ?, parent_slug = ?, settled = ?, archived_at = ?, archive_reason = ?, settled_version = ?,
                        occurred_from = ?, occurred_to = ?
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
                        structure["role"],
                        structure["parent_slug"],
                        int(structure["settled"]),
                        structure["archived_at"],
                        structure["archive_reason"],
                        stamp,
                        occurred[0],
                        occurred[1],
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
                        prev_aliases_json, prev_frontmatter_json, prev_sensitivity, actor, reason, raw_id, created_at, run_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                        run_id,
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
            else f"""
              AND prev_sensitivity != 'sensitive'
              AND NOT EXISTS (SELECT 1 FROM atlas_nodes n WHERE n.slug = node_slug AND NOT {_OUT_N})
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
                restored_extra_fm, columns = _split_header(
                    dict(prev_fm.get("frontmatter")) if isinstance(prev_fm.get("frontmatter"), dict) else current["frontmatter"],
                    current, now=now,
                )
                # What a reshape changed beside the text is in the snapshot's own keys; a snapshot written
                # before they existed restores them from its header, as the columns came from there.
                structure = {
                    "role": str(prev_fm.get("role", columns.get("role", current["role"]))),
                    "parent_slug": prev_fm.get("parent_slug", columns.get("parent_slug", current["parent_slug"])),
                    "settled": bool(prev_fm.get("settled", columns["settled"])),
                    "archived_at": prev_fm.get("archived_at", columns["archived_at"]),
                    "archive_reason": str(prev_fm.get("archive_reason", columns["archive_reason"]) or ""),
                }
                if structure["role"] not in ROLES:
                    structure["role"] = current["role"]
                if structure["parent_slug"] is not None and not await self._live_slug_conn(conn, structure["parent_slug"]):
                    structure["parent_slug"] = None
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
                    **structure,
                }
                fm_doc = _build_node_frontmatter(restored_payload, cluster_name=cluster_name)
                _, file_hash = self._write_node(journal, slug, fm_doc, restored_body)

                await conn.execute(
                    "UPDATE atlas_nodes SET role = ?, parent_slug = ?, settled = ?, archived_at = ?, archive_reason = ? WHERE slug = ?",
                    (structure["role"], structure["parent_slug"], int(structure["settled"]), structure["archived_at"],
                     structure["archive_reason"], slug),
                )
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
        if updated.get("deleted_at") is None and not updated.get("archived_at"):
            # An undo that brings a removed page back is the operator's own: what its removal dismissed returns too.
            await self.undismiss(slug)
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
        decided: bool = False,
    ) -> dict[str, Any]:
        """Take a page out (its last revision brings it back). ``decided`` when the operator removed it, so its
        raws are dismissed as an archive's are and nothing in the background writes it again."""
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
        if decided:
            sealed = [str(r["raw_id"]) for r in await self.db.fetchall("SELECT raw_id FROM atlas_episode_items WHERE episode_slug = ?", (slug,))]
            await self.dismiss_for(current, sealed=sealed)
            if current.get("role") == "episode":
                await self.above_lose(str((current.get("frontmatter") or {}).get("level") or ""), sealed)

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
        shield = "" if include_sensitive else f" AND {_OUT}"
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
            clauses.append(f"{_OUT}")
        if sensitivity is not None:
            if sensitivity not in VALID_SENSITIVITIES:
                raise AtlasError(f"Unsupported sensitivity: {sensitivity!r}")
            clauses.append("sensitivity = ?")
            params.append(sensitivity)
        if kinds:
            clean_kinds = [word_key(k) for k in kinds if WORD_RE.match(word_key(k))]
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
            clauses.append(f"{_OUT_N}")
        if kinds:
            clean_kinds = [word_key(k) for k in kinds if WORD_RE.match(word_key(k))]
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
            clauses.append(f"{_OUT_N}")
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
        shield = "" if include_sensitive else f"AND {_OUT_O}"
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
        shield = "" if include_sensitive else f"AND {_OUT}"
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

    async def link_targets(self, *, include_sensitive: bool = False, with_archived: bool = False) -> list[dict[str, Any]]:
        """Every live page, small: ``{slug, title, aliases, kind, sensitivity, updated_at}``, for resolving
        wikilinks and for the candidate search's alias hits. An archived page is left out unless asked for: a
        filing that found it by its name patched it, and a settle pass merged it back into a live page."""
        shield = "" if include_sensitive else f"AND {_OUT}"
        if not with_archived:
            shield += " AND archived_at IS NULL"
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
        shield = "" if include_sensitive else f"AND {_OUT_N}"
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
            clauses.append(f"{_OUT_N}")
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
        shield = "" if include_sensitive else f"AND {_OUT}"
        kinds = {str(r["kind"]): int(r["n"]) for r in await self.db.fetchall(
            f"SELECT kind, COUNT(*) AS n FROM atlas_nodes WHERE deleted_at IS NULL {shield} GROUP BY kind")}
        edge_shield = "" if include_sensitive else f"AND {_OUT_A} AND {_OUT_B}"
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
            "kinds": {**dict.fromkeys(VALID_KINDS, 0), **kinds},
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
        shield = "" if include_sensitive else f"AND {_OUT_N}"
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
        """Every live page's vector of ``model``, the sensitive ones only when asked for, in SQL; never an archived
        page's, so the nearest pages a filing or the duplicate check finds are pages still in use."""
        shield = " AND n.archived_at IS NULL" if include_sensitive else f" AND {_OUT_N}"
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
        shield = "" if include_sensitive else f" AND {_OUT_N}"
        rows = await self.db.fetchall(
            f"""SELECT n.slug, bm25(atlas_nodes_fts, 0.0, 4.0, 3.0, 2.0, 1.0) AS rank
                FROM atlas_nodes_fts f JOIN atlas_nodes n ON n.slug = f.slug
                WHERE atlas_nodes_fts MATCH ? AND n.deleted_at IS NULL AND n.archived_at IS NULL{shield}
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
        between two live pages, the sensitive ones only when asked for, in SQL. Archived pages are not in it:
        the hygiene found orphans among them and the communities kept them."""
        shield = " AND archived_at IS NULL" if include_sensitive else f" AND {_OUT}"
        nodes = await self.db.fetchall(
            f"SELECT slug, kind, title, summary, sensitivity, cluster_id, updated_at FROM atlas_nodes WHERE deleted_at IS NULL{shield}"
        )
        edge_shield = " AND nf.archived_at IS NULL AND nt.archived_at IS NULL" if include_sensitive else f" AND {_OUT_NF} AND {_OUT_NT}"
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
        """Every live page with its body and aliases, for the hygiene checks; an archived one is not checked."""
        rows = await self.db.fetchall(
            "SELECT slug, kind, title, summary, body_md, aliases_json, sensitivity, updated_at FROM atlas_nodes"
            " WHERE deleted_at IS NULL AND archived_at IS NULL"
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
        shield = "" if include_sensitive else f" AND {_OUT_N}"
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
            WHERE n.deleted_at IS NULL AND n.archived_at IS NULL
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
            clean_kinds = [word_key(k) for k in kinds if WORD_RE.match(word_key(k))]
            if not clean_kinds:
                return []
        if f is not None:
            # The filter's own fields win, so a caller cannot widen its shield by passing the old arguments too.
            filters, filter_params = self._filter_sql(f, alias="n")
        else:
            filters = ["n.deleted_at IS NULL", f"NOT {ARCHIVED_SQL.format(t='n.')}"]
            filter_params = []
            if not include_sensitive:
                filters.append(f"{_OUT_N}")
        if clean_kinds and f is None:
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
        actor: str = "agent",
    ) -> dict[str, Any]:
        """Link two pages. ``relation`` goes through the vocabulary: ``related`` is stored as ``mentions``, a new
        well-formed word is taken as new."""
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
            relation = await self._normalise_conn(conn, "relation", relation, actor=actor)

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
            clean_relations = [word_key(r) for r in relations if WORD_RE.match(word_key(r))]
            if not clean_relations:
                return {"nodes": [root], "edges": []}

        visited_nodes: dict[str, dict[str, Any]] = {slug: root}
        seen_edges: dict[str, dict[str, Any]] = {}
        frontier: list[str] = [slug]

        shield_sql = "" if include_sensitive else f" AND {_OUT_NF} AND {_OUT_NT}"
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
            node_shield = "" if include_sensitive else f" AND {_OUT}"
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
                new_kind, kind_doubt = await self._kind_from_file_conn(conn, frontmatter.get("kind"), current["kind"])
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
                structure = await self._structure_from_file_conn(conn, slug, frontmatter, current, now=now)
                # The operator's own edit settles the page: the doubt stays in the revision this writes.
                new_extra_fm.pop("doubt", None)
                if kind_doubt:
                    new_extra_fm.update(kind_doubt)
                    structure["settled"] = False
                clean_body = body_md.replace("\r\n", "\n").strip("\n")
                new_version = current["version"] + 1
                diff_unified = _unified_diff(current["body_md"], clean_body, slug)
                prev_snapshot = _build_revision_snapshot(current)
                occurred = (current["occurred_from"], current["occurred_to"]) if structure["role"] == "episode" else await self._period_conn(conn, new_raw_refs)
                await conn.execute(
                    "UPDATE atlas_nodes SET role = ?, parent_slug = ?, settled = ?, archived_at = ?, archive_reason = ?, "
                    "occurred_from = ?, occurred_to = ? WHERE slug = ?",
                    (structure["role"], structure["parent_slug"], int(structure["settled"]), structure["archived_at"],
                     structure["archive_reason"], occurred[0], occurred[1], slug),
                )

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
        """A page file the store did not write: a new page, or a page brought back. Not a page the operator
        deleted for good or one a merge folded away: a sync restoring its file is not him writing it, so it is
        kept out (:class:`AtlasRemoved`, counted under ``watcher``) and the stale file left alone."""
        validate_slug(slug)
        removed_at = await self.page_kept_out(slug)
        if removed_at is not None:
            await self.count_kept_out("watcher")
            raise AtlasRemoved(f"{slug} was removed on {removed_at[:10]}; its file came back and is not filed", removed_at)
        now = _now_iso()
        clean_body = body_md.replace("\r\n", "\n").strip("\n")
        title = str(frontmatter.get("title") or slug.replace("-", " ").title()).strip() or slug
        summary = str(frontmatter.get("summary") or "")
        cand_sens = str(frontmatter.get("sensitivity") or "normal")
        sensitivity = cand_sens if cand_sens in VALID_SENSITIVITIES else "normal"
        aliases = _dedupe_str_list(frontmatter.get("aliases") or []) if isinstance(frontmatter.get("aliases"), list) else []
        raw_refs = _dedupe_str_list(frontmatter.get("raw_refs") or []) if isinstance(frontmatter.get("raw_refs"), list) else []
        confidence = float(frontmatter["confidence"]) if frontmatter.get("confidence") is not None else 1.0
        extra_fm = _extract_custom_frontmatter(frontmatter)
        cluster_id = str(frontmatter["cluster_id"]) if frontmatter.get("cluster_id") else None

        async with self._vault_write() as journal:
            async with self.db.transaction() as conn:
                kind, kind_doubt = await self._kind_from_file_conn(conn, frontmatter.get("kind"), "thought")
                if kind_doubt:
                    extra_fm.update(kind_doubt)
                if cluster_id is not None:
                    c_exists = await (
                        await conn.execute("SELECT 1 FROM atlas_clusters WHERE id = ?", (cluster_id,))
                    ).fetchone()
                    if c_exists is None:
                        cluster_id = None

                existing_row = await (await conn.execute("SELECT * FROM atlas_nodes WHERE slug = ?", (slug,))).fetchone()
                existing = _node_from_row(existing_row) if existing_row is not None else None
                if existing is not None and existing["deleted_at"] is None and existing["file_hash"] == disk_hash:
                    return existing
                structure = await self._structure_from_file_conn(conn, slug, frontmatter, existing, now=now)
                if kind_doubt:
                    structure["settled"] = False
                if existing_row is not None:
                    assert existing is not None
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

                occurred = await self._period_conn(conn, raw_refs)
                await conn.execute(
                    "UPDATE atlas_nodes SET role = ?, parent_slug = ?, settled = ?, archived_at = ?, archive_reason = ?, "
                    "occurred_from = coalesce(occurred_from, ?), occurred_to = coalesce(occurred_to, ?) WHERE slug = ?",
                    (structure["role"], structure["parent_slug"], int(structure["settled"]), structure["archived_at"],
                     structure["archive_reason"], occurred[0], occurred[1], slug),
                )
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

    async def _kind_from_file_conn(self, conn: aiosqlite.Connection, written: Any, fallback: str) -> tuple[str, dict[str, Any]]:
        """A kind as a file names it. A hand edit is never refused: a word the vocabulary cannot take is kept as
        written in the file, and the column gets ``thought`` with a doubt saying why."""
        if written is None or not str(written).strip():
            return fallback, {}
        try:
            return await self._normalise_conn(conn, "kind", str(written), actor="watcher"), {}
        except VocabularyRefused as exc:
            return "thought", {"kind_written": str(written), "doubt": {"kind": str(written), "reasons": [str(exc)]}}

    async def _structure_from_file_conn(self, conn: aiosqlite.Connection, slug: str, frontmatter: Mapping[str, Any],
                                        current: Mapping[str, Any] | None, *, now: str) -> dict[str, Any]:
        """The columns a page file's header stands for. In a file a missing ``parent`` is a parent taken out (the
        store writes one whenever there is one); a missing or unknown ``role`` keeps the host's, since the role is
        how the profile and the maps are kept out of every reader outside the mode. A parent the store cannot
        take (gone, or a cycle) keeps the one before."""
        _own, columns = _split_header(frontmatter, current, now=now)
        role = columns.get("role", current["role"] if current else "")
        parent = parent_from_header(frontmatter.get("parent"))
        if parent != (current["parent_slug"] if current else None):
            try:
                await self._check_parent_conn(conn, slug, parent)
            except AtlasError:
                parent = current["parent_slug"] if current else None
        return {"role": role, "parent_slug": parent, "settled": bool(columns["settled"]),
                "archived_at": columns["archived_at"], "archive_reason": columns["archive_reason"]}

    async def page_kept_out(self, slug: str) -> str | None:
        """When the page of this slug was deleted for good or folded into another by a merge, or None: either way
        a decision, which a file reappearing in the vault does not undo."""
        stone = await self.db.fetchone("SELECT removed_at FROM atlas_tombstones WHERE kind = 'page' AND key = ?", (page_key(slug),))
        if stone is not None:
            return str(stone["removed_at"])
        merged = await self.db.fetchone(
            """SELECT n.deleted_at FROM atlas_nodes n WHERE n.slug = ? AND n.deleted_at IS NOT NULL
               AND EXISTS (SELECT 1 FROM atlas_revisions v WHERE v.reason LIKE ? AND v.node_slug != n.slug)""", (slug, f"merge:{slug}:%"))
        return str(merged["deleted_at"]) if merged is not None else None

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
            SELECT slug FROM atlas_nodes WHERE sensitivity = 'sensitive' OR role IN ('profile', 'overview', 'filing')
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
            return await self._render_index_conn(conn, include_sensitive=include_sensitive)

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
        shield_sql = "" if include_sensitive else f" AND {_OUT}"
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
        """What compiling booked in Usage since ``since`` (every Atlas purpose but the background life's, which
        has its own rolling cap): money (None rows, unpriced, left out and counted), tokens and calls. Read from
        the ledger the provider writes, so it is what Usage says. Summing ``atlas.%`` alone let a night of
        roll-ups pause the operator's drops the next morning."""
        row = await self.db.fetchone(
            "SELECT coalesce(sum(cost_usd), 0) usd, coalesce(sum(input_tokens + output_tokens), 0) tokens, count(*) calls,"
            " coalesce(sum(cost_usd IS NULL), 0) unpriced FROM usage_events WHERE purpose LIKE 'atlas.%' AND purpose NOT LIKE 'atlas.life%'"
            " AND at >= ?", (since,))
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

    async def _normalise_conn(self, conn: aiosqlite.Connection, axis: str, word: str, *, actor: str, label_ru: str = "",
                              label_en: str = "", description: str = "") -> str:
        if axis not in WORD_CAPS:
            raise VocabularyRefused(f"Unknown vocabulary axis: {axis!r}")
        key = word_key(word)
        row = await (await conn.execute("SELECT word, canonical FROM atlas_vocabulary WHERE axis = ? AND word = ?", (axis, key))).fetchone()
        if row is not None:
            return str(row["canonical"] or row["word"])
        rows = await (await conn.execute("SELECT word FROM atlas_vocabulary WHERE axis = ? AND canonical IS NULL", (axis,))).fetchall()
        known = [str(r["word"]) for r in rows]
        nearest = difflib.get_close_matches(key, known, n=3, cutoff=0.5)
        hint = f"; nearest: {', '.join(nearest)}" if nearest else ""
        if not WORD_RE.match(key):
            raise VocabularyRefused(f"{word!r} is not a {axis}: a word of 2 to 32 latin letters, digits or underscores{hint}")
        if len(known) >= WORD_CAPS[axis]:
            raise VocabularyRefused(f"No new {axis} past {WORD_CAPS[axis]}; use an existing one{hint}")
        readable = key.replace("_", " ")
        await conn.execute(
            "INSERT INTO atlas_vocabulary(axis, word, canonical, label_ru, label_en, description, inverse, status, created_by, created_at) "
            "VALUES (?, ?, NULL, ?, ?, ?, NULL, 'new', ?, ?)",
            (axis, key, label_ru.strip() or readable, label_en.strip() or readable, description.strip(), actor, _now_iso()),
        )
        return key

    async def normalise_word(self, axis: str, word: str, *, actor: str, label_ru: str = "", label_en: str = "",
                             description: str = "") -> str:
        """The vocabulary's word for ``word``: itself when known, its canonical word for a synonym, or a new word
        (status ``new``, for the nightly review to keep or fold) when it is well formed and the axis has room.
        Raises :class:`VocabularyRefused` otherwise, naming the nearest words. Labels not given are the word."""
        async with self.db.transaction() as conn:
            return await self._normalise_conn(conn, axis, word, actor=actor, label_ru=label_ru, label_en=label_en,
                                              description=description)

    async def vocabulary(self, axis: str | None = None) -> list[dict[str, Any]]:
        """Every word with how many live pages (kinds) or edges (relations) use it, most used first."""
        rows = await self.db.fetchall(
            """
            SELECT v.*, CASE v.axis
                WHEN 'kind' THEN (SELECT count(*) FROM atlas_nodes n WHERE n.kind = v.word AND n.deleted_at IS NULL)
                ELSE (SELECT count(*) FROM atlas_edges e WHERE e.relation = v.word) END AS count
            FROM atlas_vocabulary v
            WHERE (? IS NULL OR v.axis = ?)
            ORDER BY v.axis, v.canonical IS NOT NULL, count DESC, v.word
            """,
            (axis, axis),
        )
        return [
            {"axis": str(r["axis"]), "word": str(r["word"]), "canonical": r["canonical"], "label_ru": str(r["label_ru"]),
             "label_en": str(r["label_en"]), "description": str(r["description"]), "inverse": r["inverse"],
             "status": str(r["status"]), "created_by": str(r["created_by"]), "created_at": str(r["created_at"]),
             "count": int(r["count"])}
            for r in rows
        ]

    async def put_word(self, axis: str, word: str, *, canonical: str | None = None, label_ru: str, label_en: str,
                       description: str = "", inverse: str | None = None, actor: str) -> dict[str, Any]:
        """Add or relabel a word, or make it a synonym of ``canonical``. Folding a word that pages or edges use
        into another re-labels them, each page with a revision, so the review's fold can be undone page by page."""
        key = word_key(word)
        if axis not in WORD_CAPS:
            raise VocabularyRefused(f"Unknown vocabulary axis: {axis!r}")
        target = word_key(canonical) if canonical else None
        async with self.db.transaction() as conn:
            if target is not None:
                if target == key:
                    raise VocabularyRefused(f"{key!r} cannot be its own synonym")
                found = await (await conn.execute("SELECT canonical FROM atlas_vocabulary WHERE axis = ? AND word = ?", (axis, target))).fetchone()
                if found is None:
                    raise VocabularyRefused(f"{target!r} is not a {axis} yet")
                target = str(found["canonical"] or target)
            elif not WORD_RE.match(key):
                raise VocabularyRefused(f"{word!r} is not a {axis}: a word of 2 to 32 latin letters, digits or underscores")
            existing = await (await conn.execute("SELECT * FROM atlas_vocabulary WHERE axis = ? AND word = ?", (axis, key))).fetchone()
            if existing is None and target is None:
                count = (await (await conn.execute("SELECT count(*) AS c FROM atlas_vocabulary WHERE axis = ? AND canonical IS NULL", (axis,))).fetchone())["c"]
                if count >= WORD_CAPS[axis]:
                    raise VocabularyRefused(f"No new {axis} past {WORD_CAPS[axis]}")
            status = "active" if existing is None or str(existing["status"]) == "new" else str(existing["status"])
            await conn.execute(
                """
                INSERT INTO atlas_vocabulary(axis, word, canonical, label_ru, label_en, description, inverse, status, created_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(axis, word) DO UPDATE SET canonical = excluded.canonical, label_ru = excluded.label_ru,
                    label_en = excluded.label_en, description = excluded.description, inverse = excluded.inverse, status = excluded.status
                """,
                (axis, key, target, label_ru.strip(), label_en.strip(), description.strip(), inverse, status, actor, _now_iso()),
            )
            # Synonyms of the folded word follow it to the word it now stands for.
            if target is not None:
                await conn.execute("UPDATE atlas_vocabulary SET canonical = ? WHERE axis = ? AND canonical = ?", (target, axis, key))
                if axis == "relation":
                    await conn.execute("UPDATE OR IGNORE atlas_edges SET relation = ? WHERE relation = ?", (target, key))
                    await conn.execute("DELETE FROM atlas_edges WHERE relation = ?", (key,))
        if target is not None and axis == "kind":
            for row in await self.db.fetchall("SELECT slug FROM atlas_nodes WHERE kind = ? AND deleted_at IS NULL", (key,)):
                await self.patch_node(str(row["slug"]), kind=target, reason=f"kind {key} folded into {target}", actor=actor if actor in VALID_ACTORS else "agent")
        return next(w for w in await self.vocabulary(axis) if w["word"] == key)

    def _filter_sql(self, f: NodeFilter, *, alias: str = "n") -> tuple[list[str], list[Any]]:
        """A :class:`NodeFilter` as SQL conditions on ``alias``; the shield is one of them unless the filter asks
        for sensitive pages, so no field of a filter can reach past it."""
        t = f"{alias}."
        clauses = [f"{t}deleted_at IS NULL"]
        params: list[Any] = []
        if not f.include_sensitive:
            clauses.append(outside(alias))
        elif f.archived:
            clauses.append(f"{t}archived_at IS NOT NULL")
        else:
            clauses.append(f"{t}archived_at IS NULL")
        if f.kinds:
            kinds = [word_key(k) for k in f.kinds]
            clauses.append(f"{t}kind IN ({', '.join('?' for _ in kinds)})")
            params.extend(kinds)
        if f.role is not None:
            clauses.append(f"{t}role = ?")
            params.append(f.role)
        if f.parent is not None:
            clauses.append(f"{t}parent_slug = ?")
            params.append(f.parent)
        if f.settled is not None:
            clauses.append(f"{t}settled = ?")
            params.append(1 if f.settled else 0)
        # Overlap: a page whose period starts before the window ends and ends after it starts.
        if f.period_from is not None:
            clauses.append(f"coalesce({t}occurred_to, {t}occurred_from) >= ?")
            params.append(f.period_from)
        if f.period_to is not None:
            clauses.append(f"{t}occurred_from <= ?")
            params.append(_period_end(f.period_to))
        if f.person is not None:
            clauses.append(f"""(EXISTS (SELECT 1 FROM atlas_edges pe WHERE (pe.from_slug = {t}slug AND pe.to_slug = ?)
                                                                   OR (pe.to_slug = {t}slug AND pe.from_slug = ?))
                               OR EXISTS (SELECT 1 FROM atlas_episode_items pi, atlas_nodes pp, json_each(pp.raw_refs_json) pr
                                          JOIN atlas_raw_items praw ON praw.id = pr.value OR praw.path = pr.value
                                          WHERE pi.episode_slug = {t}slug AND pi.raw_id = praw.id AND pp.deleted_at IS NULL
                                            AND (pp.slug = ? OR EXISTS (SELECT 1 FROM atlas_edges pq
                                                 WHERE (pq.from_slug = pp.slug AND pq.to_slug = ?) OR (pq.to_slug = pp.slug AND pq.from_slug = ?))))
                               OR EXISTS (SELECT 1 FROM json_each({t}raw_refs_json) ar
                                          JOIN atlas_raw_items araw ON araw.id = ar.value OR araw.path = ar.value
                                          WHERE {_AUTHORED_BY.format(raw="araw")}))""")
            params.extend([f.person, f.person, f.person, f.person, f.person, f.person])
        if f.episode is not None:
            clauses.append(f"""{t}slug != ? AND EXISTS (SELECT 1 FROM atlas_episode_items ei, json_each({t}raw_refs_json) er
                                                       JOIN atlas_raw_items eraw ON eraw.id = er.value OR eraw.path = er.value
                                                       WHERE ei.episode_slug = ? AND ei.raw_id = eraw.id)""")
            params.extend([f.episode, f.episode])
        if f.import_job is not None:
            clauses.append(f"""EXISTS (SELECT 1 FROM atlas_drops jd, json_each(jd.created_nodes_json) jm
                                       WHERE jm.value = {t}slug AND json_extract(jd.trace_json, '$[0].import') = ?)""")
            params.append(f.import_job)
        return clauses, params

    async def list_nodes_filtered(self, f: NodeFilter, *, limit: int = 50, cursor: str | None = None) -> dict[str, Any]:
        """Pages matching ``f`` with no query, newest change first: ``{items, next}``, where ``next`` is the
        cursor of the following page or None. The cursor is the last row's change time and slug, so pages
        written while the operator scrolls neither repeat nor go missing."""
        clauses, params = self._filter_sql(f, alias="n")
        if cursor:
            at, _, last = cursor.partition("|")
            clauses.append("(n.updated_at < ? OR (n.updated_at = ? AND n.slug > ?))")
            params.extend([at, at, last])
        rows = await self.db.fetchall(
            f"SELECT n.* FROM atlas_nodes n WHERE {' AND '.join(clauses)} ORDER BY n.updated_at DESC, n.slug ASC LIMIT ?",
            [*params, limit + 1],
        )
        items = [_node_from_row(r) for r in rows[:limit]]
        more = len(rows) > limit
        return {"items": items, "next": f"{items[-1]['updated_at']}|{items[-1]['slug']}" if more and items else None}

    async def _may_reshape_conn(self, conn: aiosqlite.Connection, current: Mapping[str, Any], run_id: str | None, *,
                                placing: bool = False) -> None:
        """A background pass reshapes a page only once something changed since a pass last left it (a newer
        version, or a raw citing it that arrived after), and not a fourth time in 30 days: a page reshaped
        that often is one the passes disagree about, and only the operator or new material moves it on.

        ``placing`` (a page with no parent given its first) is exempt from the first rule: it re-decides nothing.
        Without the exemption a day episode sealed by one pass was refused its week by the roll-up of the next,
        and the refusal failed the whole roll-up."""
        if run_id is None:
            return
        if current["version"] <= current["settled_version"] and not placing:
            newer = await (await conn.execute(
                """SELECT 1 FROM json_each(?) ref JOIN atlas_raw_items r ON r.id = ref.value OR r.path = ref.value
                   WHERE r.created_at > (SELECT coalesce(max(created_at), '') FROM atlas_revisions WHERE node_slug = ? AND version = ?)
                   LIMIT 1""",
                (json.dumps(current["raw_refs"]), current["slug"], current["settled_version"]))).fetchone()
            if newer is None:
                raise AtlasConflict(f"{current['slug']} has not changed since a pass last left it")
        since = datetime.fromtimestamp(time.time() - 30 * 86400, UTC).isoformat()
        count = (await (await conn.execute(
            "SELECT count(*) AS c FROM atlas_revisions WHERE node_slug = ? AND run_id IS NOT NULL AND reason LIKE 'reshape:%' AND created_at >= ?",
            (current["slug"], since))).fetchone())["c"]
        if count >= 3:
            raise AtlasConflict(f"{current['slug']} was reshaped {count} times in 30 days; it waits for the operator or new material")

    async def reshape_node(self, slug: str, op: ReshapeOp, *, actor: str, reason: str, run_id: str | None = None,
                           expected_version: int | None = None, title: str | None = None, parent: str | None = None,
                           kind: str | None = None) -> dict[str, Any]:
        """One structural change, as a revision whose reason starts ``reshape:<op>``. ``rename`` changes the title
        only (the slug is the page's identity; the old title becomes an alias), ``move`` sets or clears the parent,
        ``set_kind`` re-labels through the vocabulary, ``archive``/``restore`` as their methods. A pass's change
        stamps the page as left at its new version. ``split`` takes parts: see :meth:`split_node`."""
        if not reason or not reason.strip():
            raise AtlasError("A reshape says why")
        if op == "archive":
            return await self.archive_node(slug, reason=reason, actor=actor, run_id=run_id, expected_version=expected_version)
        if op == "restore":
            return await self.restore_node(slug, actor=actor, expected_version=expected_version)
        if op == "split":
            raise AtlasError("split takes its parts: use split_node")
        current = await self.get_node(slug, include_sensitive=True)
        if current is None:
            raise AtlasNotFound(f"Atlas node not found: {slug}")
        async with self.db.transaction() as conn:
            await self._may_reshape_conn(conn, current, run_id, placing=op == "move" and not current.get("parent_slug") and bool(parent))
        why = f"reshape:{op}: {reason.strip()}"
        if op == "rename":
            clean = (title or "").strip()
            if not clean:
                raise AtlasError("rename takes a title")
            aliases = _dedupe_str_list([*current["aliases"], current["title"]]) if clean != current["title"] else current["aliases"]
            changed = await self.patch_node(slug, title=clean, aliases=aliases, reason=why, actor=actor, run_id=run_id,
                                            expected_version=expected_version)
        elif op == "move":
            changed = await self.patch_node(slug, parent=parent or None, reason=why, actor=actor, run_id=run_id,
                                            expected_version=expected_version)
        elif op == "set_kind":
            if not kind:
                raise AtlasError("set_kind takes a kind")
            changed = await self.patch_node(slug, kind=kind, reason=why, actor=actor, run_id=run_id, expected_version=expected_version)
        else:
            raise AtlasError(f"Unknown reshape: {op!r}")
        if run_id is not None:
            await self.stamp(slug, changed["version"], run_id=run_id)
            changed = await self.get_node(slug, include_sensitive=True) or changed
        return changed

    async def split_node(self, slug: str, parts: Sequence[SplitPart], *, actor: str, reason: str,
                         run_id: str | None = None) -> list[dict[str, Any]]:
        """Cut an overgrown page into parts under it. Each part is a new page with ``parent_slug = slug``, its
        body the listed sections of the source; the source becomes the hub, its body cut to its lead plus a
        link to each part. Edges stay on the source. Returns the new pages; :meth:`unsplit_node` takes it back."""
        if not parts:
            raise AtlasError("A split names its parts")
        source = await self.get_node(slug, include_sensitive=True)
        if source is None:
            raise AtlasNotFound(f"Atlas node not found: {slug}")
        async with self.db.transaction() as conn:
            await self._may_reshape_conn(conn, source, run_id)
        sections = page_sections(source["body_md"])
        taken: set[str] = set()
        made: list[dict[str, Any]] = []
        why = f"reshape:split: {reason.strip()}"
        for part in parts:
            wanted = [h for h in part.sections if h in sections]
            taken.update(wanted)
            body = part.body_md.strip() or "\n\n".join(f"## {h}\n\n{sections[h]}".rstrip() for h in wanted)
            made.append(await self.create_node(
                title=part.title, kind=part.kind or source["kind"], body_md=body, summary=part.summary,
                raw_refs=source["raw_refs"], sensitivity=source["sensitivity"], actor=actor, reason=why, parent=slug, run_id=run_id,
            ))
        lead = _lead(source["body_md"])
        kept = "\n\n".join(f"## {h}\n\n{text}".rstrip() for h, text in sections.items() if h not in taken)
        links = "\n".join(f"- [[{p['slug']}|{p['title']}]]" for p in made)
        body = "\n\n".join(x for x in (lead, kept, f"## Parts\n\n{links}") if x.strip())
        hub = await self.patch_node(slug, body_md=body, reason=why, actor=actor, run_id=run_id, expected_version=source["version"])
        if run_id is not None:
            await self.stamp(slug, hub["version"], run_id=run_id)
        return made

    async def unsplit_node(self, slug: str, parts: Sequence[str], *, actor: str) -> dict[str, Any]:
        """Take a split back as one operation: the hub's body as it was before its split revision, and every part
        the split made archived with the reason. Everything is checked before anything is written (the hub has a
        split revision, each part is a live page under the hub), so a refused undo leaves the hub and its parts
        as they were. Before, undoing a split was two steps the caller had to get right — archive the parts,
        then undo the hub's revision — and a caller that stopped between them left a hub linking to archived
        pages. Returns the hub."""
        hub = await self.get_node(slug, include_sensitive=True)
        if hub is None:
            raise AtlasNotFound(f"Atlas node not found: {slug}")
        row = await self.db.fetchone(
            "SELECT id FROM atlas_revisions WHERE node_slug = ? AND reason LIKE 'reshape:split:%' ORDER BY version DESC, rowid DESC LIMIT 1",
            (slug,))
        if row is None:
            raise AtlasError(f"{slug} was never split")
        live = []
        for part in dict.fromkeys(parts):
            node = await self.get_node(part, include_sensitive=True)
            if node is None or node["archived_at"]:
                continue
            if node.get("parent_slug") != slug:
                raise AtlasConflict(f"{part} is no longer a part of {slug}")
            live.append(part)
        restored = await self.undo_node(slug, str(row["id"]))
        for part in live:
            await self.archive_node(part, reason=f"the split of {slug} was undone", actor=actor)
        return restored

    async def archive_node(self, slug: str, *, reason: str, actor: str, run_id: str | None = None,
                           expected_version: int | None = None) -> dict[str, Any]:
        """Take a page out of the listings, the search, the graph and every reader outside the mode, with why.
        It stays readable by its address in the mode, and :meth:`restore_node` brings it back. An archived
        episode gives up its raws; what it sealed is kept on it for a restore.

        An archive made outside a background run (``run_id`` None: the operator, or the assistant on his word)
        is a decision, and :meth:`dismiss_for` makes the background life respect it. Before, the episode's
        raws were handed back "so a later pass can seal them again", and the night's chronicle did exactly that
        minutes after the operator had the days removed: ten day episodes and five weeks came back."""
        if not reason or not reason.strip():
            raise AtlasError("Archiving says why")
        node = await self.get_node(slug, include_sensitive=True)
        if node is None:
            raise AtlasNotFound(f"Atlas node not found: {slug}")
        if node["archived_at"]:
            raise AtlasConflict(f"{slug} is already archived")
        header = {**node["frontmatter"], "archived": _now_iso(), "archive_reason": reason.strip()}
        if node["role"] == "episode":
            sealed = await self.db.fetchall("SELECT raw_id, level, quote, position FROM atlas_episode_items WHERE episode_slug = ? ORDER BY position", (slug,))
            header["unsealed_items"] = [dict(r) for r in sealed]
            await self.db.execute("DELETE FROM atlas_episode_items WHERE episode_slug = ?", (slug,))
        changed = await self.patch_node(slug, frontmatter=header, reason=f"reshape:archive: {reason.strip()}", actor=actor,
                                        run_id=run_id, expected_version=expected_version)
        if run_id is not None:
            await self.stamp(slug, changed["version"], run_id=run_id)
        else:
            sealed_ids = [str(r["raw_id"]) for r in header.get("unsealed_items") or []]
            await self.dismiss_for(node, sealed=sealed_ids)
            if node["role"] == "episode":
                await self.above_lose(str(node["frontmatter"].get("level") or ""), sealed_ids)
        return changed

    async def above_lose(self, level: str, raw_ids: Sequence[str]) -> list[str]:
        """An episode the operator removed takes its messages out of the live periods above it: the week over a
        removed day, the month over a removed week. Those lose the messages and are written again without them
        by the next roll-up (:data:`REWRITE_KEY`), so the week's text stops telling the removed day. The days
        under a removed week are left as they are: he removed the week, not them. Returns the episodes marked."""
        if level not in LEVELS or not raw_ids:
            return []
        above = list(LEVELS[LEVELS.index(level) + 1:])
        if not above:
            return []
        ids = list(dict.fromkeys(str(r) for r in raw_ids))
        marked: set[str] = set()
        async with self.db.transaction() as conn:
            for start in range(0, len(ids), 400):
                part = ids[start:start + 400]
                marks = ", ".join("?" for _ in part)
                rows = await (await conn.execute(
                    f"""SELECT DISTINCT i.episode_slug FROM atlas_episode_items i JOIN atlas_nodes n ON n.slug = i.episode_slug
                        WHERE i.raw_id IN ({marks}) AND i.level IN ({', '.join('?' for _ in above)})
                          AND n.deleted_at IS NULL AND n.archived_at IS NULL""", [*part, *above])).fetchall()
                found = [str(r["episode_slug"]) for r in rows]
                if found:
                    await conn.execute(
                        f"DELETE FROM atlas_episode_items WHERE raw_id IN ({marks}) AND episode_slug IN ({', '.join('?' for _ in found)})", [*part, *found])
                    marked |= set(found)
            if marked:
                row = await (await conn.execute("SELECT value FROM kv WHERE key = ?", (REWRITE_KEY,))).fetchone()
                waiting = [str(x) for x in (_json_loads(row["value"], []) if row is not None else [])]
                await conn.execute("INSERT OR REPLACE INTO kv(key, value) VALUES (?, ?)",
                                   (REWRITE_KEY, json.dumps(list(dict.fromkeys([*waiting, *sorted(marked)])))))
        return sorted(marked)

    async def episodes_to_rewrite(self) -> list[str]:
        """The live episodes that lost messages to a removal and wait to be written again."""
        found = await self.kv_get(REWRITE_KEY)
        return [str(s) for s in found] if isinstance(found, list) else []

    async def rewritten(self, slug: str) -> None:
        await self.kv_set(REWRITE_KEY, [s for s in await self.episodes_to_rewrite() if s != slug])

    async def reseal_episode(self, slug: str, *, title: str, summary_md: str, items: Sequence[EpisodeItem], run_id: str | None) -> dict[str, Any]:
        """Write an episode again in place over ``items`` (what it still holds after a removal): its title, its
        text and its quotes, so the same page, with its place in the timeline and its children, stops telling
        what was removed."""
        node = await self.get_node(slug, include_sensitive=True)
        if node is None or node["role"] != "episode":
            raise AtlasNotFound(f"no episode {slug}")
        level = str(node["frontmatter"].get("level") or "")
        raw_ids = list(dict.fromkeys(item.raw_id for item in items))
        rows = {str(r["id"]): r for r in await self.db.fetchall(
            f"SELECT * FROM atlas_raw_items WHERE id IN ({', '.join('?' for _ in raw_ids) or 'NULL'})", raw_ids)} if raw_ids else {}
        kept = [item for item in items if item.raw_id in rows]
        for item in kept:
            if item.quote and _squash(item.quote) not in _squash(str(rows[item.raw_id]["extracted_text"])):
                raise QuoteNotFound(f"{item.quote[:80]!r} is not in raw {item.raw_id}")
        quotes = [f"> {item.quote.strip()}\n> — {str(rows[item.raw_id]['occurred_at'] or rows[item.raw_id]['created_at'])[:10]}"
                  for item in kept if item.quote.strip()]
        body = summary_md.strip() + (("\n\n## Quotes\n\n" + "\n\n".join(quotes)) if quotes else "")
        changed = await self.patch_node(slug, title=title, body_md=body, summary=_lead(summary_md)[:300], raw_refs=[i.raw_id for i in kept],
                                        reason=f"rewritten without what was removed ({level})", actor="agent", run_id=run_id,
                                        expected_version=node["version"])
        async with self.db.transaction() as conn:
            await conn.execute("DELETE FROM atlas_episode_items WHERE episode_slug = ?", (slug,))
            for position, item in enumerate(kept):
                await conn.execute("INSERT OR IGNORE INTO atlas_episode_items(episode_slug, raw_id, level, quote, position) VALUES (?, ?, ?, ?, ?)",
                                   (slug, item.raw_id, level, item.quote.strip(), position))
        return changed

    async def restore_node(self, slug: str, *, actor: str, expected_version: int | None = None) -> dict[str, Any]:
        """Bring an archived page back (an ordinary revision, so its Undo archives it again). An episode seals
        again whatever of its raws no other episode took at that level meanwhile."""
        node = await self.get_node(slug, include_sensitive=True)
        if node is None:
            raise AtlasNotFound(f"Atlas node not found: {slug}")
        if not node["archived_at"]:
            raise AtlasConflict(f"{slug} is not archived")
        header = {k: v for k, v in node["frontmatter"].items() if k not in ("archived", "archive_reason", "unsealed_items")}
        # Only the operator (or the assistant on his word) restores, and what the archive dismissed comes back with it.
        await self.undismiss(slug)
        for item in node["frontmatter"].get("unsealed_items") or []:
            await self.db.execute(
                "INSERT OR IGNORE INTO atlas_episode_items(episode_slug, raw_id, level, quote, position) VALUES (?, ?, ?, ?, ?)",
                (slug, item.get("raw_id"), item.get("level"), item.get("quote") or "", int(item.get("position") or 0)),
            )
        return await self.patch_node(slug, frontmatter=header, reason="restored from the archive", actor=actor,
                                     expected_version=expected_version)

    async def unmerge(self, source_slug: str, *, actor: str) -> dict[str, Any]:
        """Undo the merge that folded ``source_slug`` away: the survivor's merge revision is reverted and the
        merged page revived with its edges and reminders. Returns ``{"survivor", "revived"}``."""
        validate_slug(source_slug)
        row = await self.db.fetchone(
            "SELECT id, node_slug FROM atlas_revisions WHERE reason LIKE ? ORDER BY created_at DESC, version DESC LIMIT 1",
            (f"merge:{source_slug}:%",),
        )
        if row is None:
            raise AtlasNotFound(f"No merge of {source_slug} to undo")
        if await self.get_node(source_slug, include_sensitive=True) is not None:
            raise AtlasConflict(f"{source_slug} is not merged away")
        survivor = await self.undo_node(str(row["node_slug"]), str(row["id"]))
        revived = await self.get_node(source_slug, include_sensitive=True)
        if revived is None:
            raise AtlasConflict(f"{source_slug} could not be brought back")
        return {"survivor": survivor, "revived": revived}

    async def seal_episode(self, *, title: str, level: Level, period_from: str, period_to: str, summary_md: str,
                           items: Sequence[EpisodeItem], parent_slug: str | None = None, actor: str,
                           run_id: str | None = None) -> dict[str, Any]:
        """Write what happened over a period as an episode page sealing its raw items, each quote the raw's own
        words. A quote is checked against the raw's text (and its drop's typed text) after whitespace is
        normalised: one that is not there raises :class:`QuoteNotFound` and nothing is written. A raw already
        sealed at this level raises :class:`AlreadySealed`. The episode is sensitive when any raw it seals
        stands only on sensitive pages, so sealing never moves words past the shield."""
        if level not in LEVELS:
            raise AtlasError(f"Unsupported episode level: {level!r}")
        if not items:
            raise AtlasError("An episode seals at least one raw item")
        raw_ids = list(dict.fromkeys(item.raw_id for item in items))
        marks = ", ".join("?" for _ in raw_ids)
        rows = {str(r["id"]): r for r in await self.db.fetchall(f"SELECT * FROM atlas_raw_items WHERE id IN ({marks})", raw_ids)}
        missing = [raw_id for raw_id in raw_ids if raw_id not in rows]
        if missing:
            raise AtlasNotFound(f"Raw items not found: {', '.join(missing)}")
        typed = {str(r["raw_id"]): str(r["author_input"]) for r in await self.db.fetchall(
            f"SELECT raw_id, author_input FROM atlas_drops WHERE raw_id IN ({marks})", raw_ids)}
        for item in items:
            if item.quote and _squash(item.quote) not in _squash(str(rows[item.raw_id]["extracted_text"])) \
                    and _squash(item.quote) not in _squash(typed.get(item.raw_id, "")):
                raise QuoteNotFound(f"{item.quote[:80]!r} is not in raw {item.raw_id}")
        sealed = await self.db.fetchall(
            f"SELECT raw_id, episode_slug FROM atlas_episode_items WHERE level = ? AND raw_id IN ({marks})", [level, *raw_ids])
        if sealed:
            raise AlreadySealed(", ".join(f"{r['raw_id']} is in [[{r['episode_slug']}]]" for r in sealed))
        sensitive = await self.db.fetchone(f"SELECT 1 FROM atlas_raw_items r WHERE r.id IN ({marks}) AND {_SENSITIVE_RAW_SQL} LIMIT 1", raw_ids)
        quotes = [f"> {item.quote.strip()}\n> — {str(rows[item.raw_id]['occurred_at'] or rows[item.raw_id]['created_at'])[:10]}"
                  for item in items if item.quote.strip()]
        body = summary_md.strip() + (("\n\n## Quotes\n\n" + "\n\n".join(quotes)) if quotes else "")
        node = await self.create_node(
            title=title, kind="episode", body_md=body, summary=_lead(summary_md)[:300], raw_refs=raw_ids,
            frontmatter={"level": level}, sensitivity="sensitive" if sensitive else "normal", actor=actor,
            reason=f"sealed a {level} episode", role="episode", parent=parent_slug, run_id=run_id,
            period=(period_from, period_to),
        )
        try:
            await self.db.executemany(
                "INSERT INTO atlas_episode_items(episode_slug, raw_id, level, quote, position) VALUES (?, ?, ?, ?, ?)",
                [(node["slug"], item.raw_id, level, item.quote.strip(), position) for position, item in enumerate(items)],
            )
        except sqlite3.IntegrityError as exc:
            await self.soft_delete_node(node["slug"], actor="system", reason="sealed elsewhere meanwhile")
            raise AlreadySealed(str(exc)) from None
        return node

    async def episodes(self, *, period_from: str, period_to: str, level: Level | None = None, person: str | None = None,
                       include_sensitive: bool) -> list[dict[str, Any]]:
        """Episodes overlapping the window, earliest first, each with its level, raw count, children and people."""
        f = NodeFilter(role="episode", period_from=period_from, period_to=period_to, person=person, include_sensitive=include_sensitive)
        clauses, params = self._filter_sql(f, alias="n")
        if level is not None:
            clauses.append("json_extract(n.frontmatter_json, '$.level') = ?")
            params.append(level)
        rows = await self.db.fetchall(
            f"""SELECT n.*, (SELECT count(*) FROM atlas_episode_items i WHERE i.episode_slug = n.slug) AS raw_count
                FROM atlas_nodes n WHERE {' AND '.join(clauses)} ORDER BY n.occurred_from ASC, n.slug ASC""",
            params,
        )
        if not rows:
            return []
        slugs = [str(r["slug"]) for r in rows]
        marks = ", ".join("?" for _ in slugs)
        children: dict[str, list[str]] = {}
        for r in await self.db.fetchall(
                f"SELECT n.slug, n.parent_slug FROM atlas_nodes n WHERE n.parent_slug IN ({marks}) AND n.role = 'episode' AND {_OUT_N if not include_sensitive else 'n.deleted_at IS NULL'} ORDER BY n.occurred_from",
                slugs):
            children.setdefault(str(r["parent_slug"]), []).append(str(r["slug"]))
        people: dict[str, list[dict[str, str]]] = {}
        shield = f"AND {_OUT_P}" if not include_sensitive else ""
        for r in await self.db.fetchall(
                f"""SELECT e.from_slug AS ep, p.slug, p.title FROM atlas_edges e JOIN atlas_nodes p ON p.slug = e.to_slug
                    WHERE e.from_slug IN ({marks}) AND p.kind = 'person' AND p.deleted_at IS NULL {shield}
                    UNION SELECT e.to_slug AS ep, p.slug, p.title FROM atlas_edges e JOIN atlas_nodes p ON p.slug = e.from_slug
                    WHERE e.to_slug IN ({marks}) AND p.kind = 'person' AND p.deleted_at IS NULL {shield}""",
                [*slugs, *slugs]):
            people.setdefault(str(r["ep"]), []).append({"slug": str(r["slug"]), "title": str(r["title"])})
        out = []
        for r in rows:
            node = _node_from_row(r)
            out.append({
                "slug": node["slug"], "title": node["title"], "level": node["frontmatter"].get("level", ""),
                "period_from": node["occurred_from"], "period_to": node["occurred_to"], "summary": node["summary"],
                "raw_count": int(r["raw_count"]), "parent_slug": node["parent_slug"], "children": children.get(node["slug"], []),
                "people": sorted(people.get(node["slug"], []), key=lambda p: p["title"]), "sensitivity": node["sensitivity"],
            })
        return out

    async def episode_items(self, slug: str, *, include_sensitive: bool) -> list[dict[str, Any]]:
        """What an episode sealed, in order: each raw with its quote and when it happened."""
        rows = await self.db.fetchall(
            f"""SELECT i.raw_id, i.level, i.quote, i.position, r.occurred_at, r.path, r.mime
                FROM atlas_episode_items i JOIN atlas_raw_items r ON r.id = i.raw_id JOIN atlas_nodes n ON n.slug = i.episode_slug
                WHERE i.episode_slug = ? {'' if include_sensitive else f'AND {_OUT_N}'} ORDER BY i.position""",
            (slug,),
        )
        return [{"raw_id": str(r["raw_id"]), "level": str(r["level"]), "quote": str(r["quote"]), "position": int(r["position"]),
                 "occurred_at": r["occurred_at"], "name": raw_name(str(r["path"])), "mime": str(r["mime"])} for r in rows]

    async def unsealed_raws(self, *, level: Level, before: str, job: str | None = None, limit: int = 200) -> list[RawItemResult]:
        """Raw items that happened before ``before`` and no live episode seals at ``level``, oldest first;
        ``job`` narrows them to one import's. A dismissed raw (its pages or episode removed by a decision) is
        never among them: the chronicle does not write a removed day again, and a roll-up leaves it out."""
        params: list[Any] = [level, before]
        job_sql = ""
        if job is not None:
            job_sql = """AND EXISTS (SELECT 1 FROM atlas_drops d WHERE (d.raw_id = r.id
                             OR EXISTS (SELECT 1 FROM json_each(d.trace_json, '$[0].files') f WHERE f.value = r.id))
                             AND json_extract(d.trace_json, '$[0].import') = ?)"""
            params.append(job)
        rows = await self.db.fetchall(
            f"""SELECT r.* FROM atlas_raw_items r
                WHERE NOT EXISTS (SELECT 1 FROM atlas_episode_items i WHERE i.raw_id = r.id AND i.level = ?)
                  AND NOT EXISTS (SELECT 1 FROM atlas_dismissals dm WHERE dm.raw_id = r.id)
                  AND coalesce(r.occurred_at, r.created_at) < ? {job_sql}
                ORDER BY coalesce(r.occurred_at, r.created_at) ASC, r.id ASC LIMIT ?""",
            [*params, limit],
        )
        return [_raw_from_row(r) for r in rows]

    async def people(self, query: str = "", *, include_sensitive: bool) -> list[dict[str, Any]]:
        """Person pages with when they were last mentioned (the latest a page linked to them happened), how often in
        the last 30 days, their open threads and a standing wish. One query for all of them: People is opened on a
        phone over thousands of pages."""
        since = datetime.fromtimestamp(datetime.now(UTC).timestamp() - 30 * 86400, UTC).isoformat()
        rows = await self.db.fetchall(
            f"""
            SELECT p.*,
                   (SELECT max(coalesce(o.occurred_to, o.updated_at)) FROM atlas_edges e JOIN atlas_nodes o
                        ON o.slug = CASE WHEN e.from_slug = p.slug THEN e.to_slug ELSE e.from_slug END
                    WHERE (e.from_slug = p.slug OR e.to_slug = p.slug) AND o.deleted_at IS NULL) AS last_seen_at,
                   (SELECT count(*) FROM atlas_edges e JOIN atlas_nodes o
                        ON o.slug = CASE WHEN e.from_slug = p.slug THEN e.to_slug ELSE e.from_slug END
                    WHERE (e.from_slug = p.slug OR e.to_slug = p.slug) AND o.deleted_at IS NULL
                      AND coalesce(o.occurred_to, o.updated_at) >= ?) AS mentions_30d,
                   (SELECT count(*) FROM atlas_edges e JOIN atlas_nodes o
                        ON o.slug = CASE WHEN e.from_slug = p.slug THEN e.to_slug ELSE e.from_slug END
                    WHERE (e.from_slug = p.slug OR e.to_slug = p.slug) AND o.deleted_at IS NULL
                      AND json_extract(o.frontmatter_json, '$.thread.open') = 1) AS open_threads,
                   (SELECT max(coalesce(w.occurred_at, w.created_at)) FROM atlas_keys wk
                        JOIN atlas_raw_items w ON EXISTS (SELECT 1 FROM json_each(w.ocr_json, '$.author.keys') wa
                            WHERE json_extract(wa.value, '$[0]') = wk.provider AND json_extract(wa.value, '$[1]') = wk.namespace
                              AND json_extract(wa.value, '$[2]') = wk.ext_id)
                    WHERE wk.node_slug = p.slug) AS last_wrote_at,
                   (SELECT count(*) FROM atlas_keys wk
                        JOIN atlas_raw_items w ON EXISTS (SELECT 1 FROM json_each(w.ocr_json, '$.author.keys') wa
                            WHERE json_extract(wa.value, '$[0]') = wk.provider AND json_extract(wa.value, '$[1]') = wk.namespace
                              AND json_extract(wa.value, '$[2]') = wk.ext_id)
                    WHERE wk.node_slug = p.slug AND coalesce(w.occurred_at, w.created_at) >= ?) AS wrote_30d
            FROM atlas_nodes p
            WHERE p.kind = 'person' AND p.deleted_at IS NULL AND p.archived_at IS NULL {'' if include_sensitive else 'AND ' + _OUT_P}
            """,
            (since, since),
        )
        needle = query.strip().lower().replace("ё", "е")
        people = []
        for row in rows:
            aliases = [str(a) for a in _json_loads(row["aliases_json"], [])]
            if needle and not any(needle in text.lower().replace("ё", "е") for text in (str(row["title"]), *aliases)):
                continue
            frontmatter = _json_loads(row["frontmatter_json"], {})
            wish = frontmatter.get("wish") if isinstance(frontmatter, dict) else None
            # A message they wrote is a mention as much as a page linked to them: the later of the two is when they were last seen.
            seen = max((str(v) for v in (row["last_seen_at"], row["last_wrote_at"]) if v), default=None)
            people.append({"slug": str(row["slug"]), "title": str(row["title"]), "summary": str(row["summary"]), "aliases": aliases,
                           "last_seen_at": seen or row["occurred_to"] or row["updated_at"],
                           "mentions_30d": int(row["mentions_30d"] or 0) + int(row["wrote_30d"] or 0), "open_threads": int(row["open_threads"] or 0),
                           "wish": wish, "sensitivity": str(row["sensitivity"])})
        return sorted(people, key=lambda p: (str(p["last_seen_at"] or ""), p["title"]), reverse=True)

    async def put_key(self, provider: str, namespace: str, ext_id: str, slug: str) -> None:
        """Bind an exact outside identity (a Telegram user id) to a page, so a message from it lands there with no
        name guessed. A key gives no rights. Binding it again moves it, and the page it left keeps a revision
        saying so, so a wrong first binding is visible and undone in that page's history."""
        validate_slug(slug)
        key = (provider.strip(), namespace.strip(), str(ext_id).strip())
        if not all(key):
            raise AtlasError("A key has a provider, a namespace and an id")
        before = await self.page_by_key(*key)
        if before == slug:
            return
        if await self.get_node(slug, include_sensitive=True) is None:
            raise AtlasNotFound(f"Atlas node not found: {slug}")
        await self.db.execute(
            "INSERT INTO atlas_keys(provider, namespace, ext_id, node_slug, created_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(provider, namespace, ext_id) DO UPDATE SET node_slug = excluded.node_slug",
            (*key, slug, _now_iso()),
        )
        if before is not None and await self.get_node(before, include_sensitive=True) is not None:
            await self.patch_node(before, reason=f"key {':'.join(key)} moved to [[{slug}]]", actor="system")

    async def page_by_key(self, provider: str, namespace: str, ext_id: str) -> str | None:
        row = await self.db.fetchone(
            "SELECT k.node_slug FROM atlas_keys k JOIN atlas_nodes n ON n.slug = k.node_slug "
            "WHERE k.provider = ? AND k.namespace = ? AND k.ext_id = ? AND n.deleted_at IS NULL",
            (provider, namespace, str(ext_id)),
        )
        return str(row["node_slug"]) if row is not None else None

    async def keys_of(self, slug: str) -> list[dict[str, str]]:
        rows = await self.db.fetchall("SELECT provider, namespace, ext_id FROM atlas_keys WHERE node_slug = ? ORDER BY created_at", (slug,))
        return [{"provider": str(r["provider"]), "namespace": str(r["namespace"]), "ext_id": str(r["ext_id"])} for r in rows]

    async def put_date(self, node_slug: str, on: str, what: str, *, raw_id: str | None = None, yearly: bool = False) -> None:
        """Keep a date a page names (``YYYY-MM-DD``); the same date and words on a page are kept once."""
        validate_slug(node_slug)
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", on[:10]):
            raise AtlasError(f"Not a date: {on!r}")
        await self.db.execute(
            "INSERT OR IGNORE INTO atlas_dates(id, node_slug, on_date, what, raw_id, yearly, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (_new_id(), node_slug, on[:10], what.strip(), raw_id, 1 if yearly else 0, _now_iso()),
        )

    async def dates_between(self, start: str, end: str, *, include_sensitive: bool) -> list[dict[str, Any]]:
        """Dates from ``start`` to ``end`` inclusive, earliest first. A yearly date (a birthday) is found every
        year on its month and day, with ``on`` its date in the window's year."""
        start, end = start[:10], end[:10]
        shield = "" if include_sensitive else f"AND {_OUT_N}"
        rows = await self.db.fetchall(
            f"""SELECT d.*, n.title, n.sensitivity FROM atlas_dates d JOIN atlas_nodes n ON n.slug = d.node_slug
                WHERE n.deleted_at IS NULL {shield}
                  AND ((d.yearly = 0 AND d.on_date BETWEEN ? AND ?) OR d.yearly = 1)""",
            (start, end),
        )
        out = []
        for r in rows:
            on = str(r["on_date"])
            if r["yearly"]:
                # The first time its month and day come round on or after the window's start.
                hit = f"{start[:4]}{on[4:]}"
                if hit < start:
                    hit = f"{int(start[:4]) + 1:04d}{on[4:]}"
                if hit > end:
                    continue
                on = hit
            out.append({"id": str(r["id"]), "node_slug": str(r["node_slug"]), "title": str(r["title"]), "on": on,
                        "on_date": str(r["on_date"]), "what": str(r["what"]), "raw_id": r["raw_id"], "yearly": bool(r["yearly"]),
                        "sensitivity": str(r["sensitivity"])})
        return sorted(out, key=lambda d: (d["on"], d["title"]))

    async def dismiss_for(self, node: Mapping[str, Any], *, sealed: Sequence[str] = (), by: str | None = None) -> int:
        """Remember that the operator removed ``node`` (archived or deleted it, himself or through the assistant), so
        the background life never writes it again: the raws an episode ``sealed`` and the raws only removed pages
        cite are dismissed under ``by`` (the page's slug unless said), open hygiene findings about it are closed and
        the suggestions naming it expire. A raw another live page still cites stays, since that page rests on it.
        Returns how many raws were dismissed."""
        slug = str(node["slug"])
        key = by or slug
        now = _now_iso()
        refs = [str(r) for r in node.get("raw_refs") or []]
        async with self.db.transaction() as conn:
            ids = set(str(r) for r in sealed)
            if node.get("role") != "episode" and refs:
                marks = ", ".join("?" for _ in refs)
                rows = await (await conn.execute(
                    f"""SELECT r.id FROM atlas_raw_items r WHERE (r.id IN ({marks}) OR r.path IN ({marks}))
                        AND NOT EXISTS (SELECT 1 FROM atlas_nodes o, json_each(o.raw_refs_json) oref
                                        WHERE o.slug != ? AND o.deleted_at IS NULL AND o.archived_at IS NULL AND o.role = ''
                                          AND (oref.value = r.id OR oref.value = r.path))""",
                    (*refs, *refs, slug))).fetchall()
                ids |= {str(r["id"]) for r in rows}
            for raw_id in ids:
                await conn.execute("INSERT OR IGNORE INTO atlas_dismissals(raw_id, by_key, at) SELECT id, ?, ? FROM atlas_raw_items WHERE id = ?",
                                   (key, now, raw_id))
            await conn.execute(
                "UPDATE atlas_lint_issues SET status = 'dismissed', resolved_at = ? WHERE status = 'open' AND (primary_slug = ? OR secondary_slug = ?)",
                (now, slug, slug))
            await conn.execute(
                """UPDATE atlas_nudges SET status = 'expired', decided_at = ? WHERE status IN ('queued', 'shown', 'later')
                   AND EXISTS (SELECT 1 FROM json_each(atlas_nudges.pages_json) p
                               WHERE CASE p.type WHEN 'object' THEN json_extract(p.value, '$.slug') ELSE p.value END = ?)""",
                (now, slug))
        return len(ids)

    async def undismiss(self, by: str) -> None:
        """Take back what :meth:`dismiss_for` remembered under ``by``: the operator restored the page."""
        await self.db.execute("DELETE FROM atlas_dismissals WHERE by_key = ?", (by,))

    async def removed_sources(self, refs: Sequence[str]) -> set[str]:
        """Which of these source refs (``tg:<chat>:<message>``) the operator removed: deleted for good (a tombstone)
        or kept but dismissed with the pages made from them. An import skips them, so a removal stays one."""
        clean = [str(r) for r in refs if r]
        if not clean:
            return set()
        marks = ", ".join("?" for _ in clean)
        rows = await self.db.fetchall(
            f"""SELECT key AS ref FROM atlas_tombstones WHERE kind = 'source' AND key IN ({marks})
                UNION SELECT r.source_ref FROM atlas_raw_items r JOIN atlas_dismissals d ON d.raw_id = r.id WHERE r.source_ref IN ({marks})""",
            (*clean, *clean))
        return {str(r["ref"]) for r in rows}

    async def purge(self, slugs: Sequence[str], raw_ids: Sequence[str], *, removal_id: str) -> dict[str, int]:
        """Delete pages and raw items for good, which nothing undoes: the rows and everything that hangs off them
        (revisions, the search index, vectors, links, dates, reminders, hygiene findings, episode items, keys,
        the suggestions naming them), their journal lines, the drops that carried the raws, and the files of
        both in the vault. What is left is a tombstone per raw (its hash and source ref, no content), so an
        import never brings the same thing back, and a dismissal of the raws a deleted page rested on but that
        stay (pages only), so the chronicle never writes them again. ``log.md`` gets a count, no title.

        Returns ``{pages, raws, bytes}``: how many were deleted."""
        pages = list(dict.fromkeys(str(s) for s in slugs))
        raws = list(dict.fromkeys(str(r) for r in raw_ids))
        now = _now_iso()
        key = f"removal:{removal_id}"
        gone = {"pages": 0, "raws": 0, "bytes": 0}
        rewritten: set[str] = set()
        # The live periods that told what goes are written again without it: the ones above a deleted episode,
        # and every one that sealed a deleted source (the cascade takes the source out from under it).
        for start in range(0, len(pages), 400):
            part = pages[start:start + 400]
            by_level: dict[str, list[str]] = {}
            for row in await self.db.fetchall(f"SELECT level, raw_id FROM atlas_episode_items WHERE episode_slug IN ({', '.join('?' for _ in part)})", part):
                by_level.setdefault(str(row["level"]), []).append(str(row["raw_id"]))
            for level, ids in by_level.items():
                await self.above_lose(level, ids)
        if raws:
            sealing = {str(r["episode_slug"]) for start in range(0, len(raws), 400) for r in await self.db.fetchall(
                f"SELECT DISTINCT episode_slug FROM atlas_episode_items WHERE raw_id IN ({', '.join('?' for _ in raws[start:start + 400])})", raws[start:start + 400])}
            if sealing - set(pages):
                await self.kv_set(REWRITE_KEY, list(dict.fromkeys([*await self.episodes_to_rewrite(), *sorted(sealing - set(pages))])))
        async with self._vault_write() as journal:
            async with self.db.transaction() as conn:
                async def rows(sql: str, params: Sequence[Any]) -> list[aiosqlite.Row]:
                    return list(await (await conn.execute(sql, tuple(params))).fetchall())

                # What the deleted text looks like, read before it goes: the words it left in other rows are
                # found by it afterwards (see :mod:`daedalus.atlas.scrub`).
                traces = await self._traces_conn(conn, pages, raws)

                for start in range(0, len(pages), 400):
                    part = pages[start:start + 400]
                    marks = ", ".join("?" for _ in part)
                    found = await rows(f"SELECT * FROM atlas_nodes WHERE slug IN ({marks})", part)
                    # The raws these pages rested on that stay (pages only, or shared): dismissed before the episode
                    # items go with the pages, or the night would find the day unsealed and write it again.
                    sealed = await rows(f"SELECT raw_id FROM atlas_episode_items WHERE episode_slug IN ({marks})", part)
                    kept = {str(r["raw_id"]) for r in sealed}
                    for node in found:
                        refs = [str(r) for r in _json_loads(node["raw_refs_json"], [])]
                        if refs:
                            ref_marks = ", ".join("?" for _ in refs)
                            kept |= {str(r["id"]) for r in await rows(
                                f"SELECT id FROM atlas_raw_items WHERE id IN ({ref_marks}) OR path IN ({ref_marks})", [*refs, *refs])}
                    for raw_id in kept - set(raws):
                        await conn.execute("INSERT OR IGNORE INTO atlas_dismissals(raw_id, by_key, at) SELECT id, ?, ? FROM atlas_raw_items WHERE id = ?",
                                           (key, now, raw_id))
                    await conn.execute(f"DELETE FROM atlas_nodes_fts WHERE slug IN ({marks})", part)
                    await conn.execute(
                        f"""DELETE FROM atlas_nudges WHERE EXISTS (SELECT 1 FROM json_each(atlas_nudges.pages_json) p
                            WHERE CASE p.type WHEN 'object' THEN json_extract(p.value, '$.slug') ELSE p.value END IN ({marks}))""", part)
                    await conn.execute(f"DELETE FROM atlas_nodes WHERE slug IN ({marks})", part)
                    for slug in part:
                        self._unlink_node(journal, slug)
                    gone["pages"] += len(found)
                purged = set(pages)
                if purged:
                    for entry in await rows("SELECT id, slugs_json FROM atlas_journal WHERE slugs_json != '[]'", ()):
                        named = [str(s) for s in _json_loads(entry["slugs_json"], [])]
                        if not purged & set(named):
                            continue
                        left = [s for s in named if s not in purged]
                        if left:
                            await conn.execute("UPDATE atlas_journal SET slugs_json = ? WHERE id = ?", (json.dumps(left), entry["id"]))
                        else:
                            # A line about only what is gone would keep its title in the journal after a delete for good.
                            await conn.execute("DELETE FROM atlas_journal WHERE id = ?", (entry["id"],))
                    for drop in await rows("SELECT id, created_nodes_json FROM atlas_drops WHERE created_nodes_json != '[]'", ()):
                        made = [str(s) for s in _json_loads(drop["created_nodes_json"], [])]
                        left = [s for s in made if s.removeprefix("patched:") not in purged]
                        if len(left) != len(made):
                            await conn.execute("UPDATE atlas_drops SET created_nodes_json = ? WHERE id = ?", (json.dumps(left), drop["id"]))
                for start in range(0, len(raws), 400):
                    part = raws[start:start + 400]
                    marks = ", ".join("?" for _ in part)
                    found = await rows(f"SELECT id, sha256, source_ref, path, size, coalesce(occurred_at, created_at) AS at FROM atlas_raw_items WHERE id IN ({marks})", part)
                    refs: set[str] = set()
                    for raw in found:
                        await conn.execute("INSERT OR IGNORE INTO atlas_tombstones(key, kind, occurred_at, removed_at, removal_id) VALUES (?, 'sha256', ?, ?, ?)",
                                           (str(raw["sha256"]), raw["at"], now, removal_id))
                        for ref in source_keys(str(raw["source_ref"])):
                            refs.add(ref)
                            await conn.execute("INSERT OR IGNORE INTO atlas_tombstones(key, kind, occurred_at, removed_at, removal_id) VALUES (?, 'source', ?, ?, ?)",
                                               (ref, raw["at"], now, removal_id))
                        path = self.vault_dir / str(raw["path"])
                        journal.remember(path)
                        path.unlink(missing_ok=True)
                        gone["bytes"] += int(raw["size"] or 0)
                    ids = {str(r["id"]) for r in found}
                    # The drop that carried a raw holds the message's words as typed: it goes with the raw.
                    for drop in await rows("SELECT id, raw_id, trace_json FROM atlas_drops", ()):
                        trace = _json_loads(drop["trace_json"], [])
                        first = trace[0] if isinstance(trace, list) and trace and isinstance(trace[0], dict) else {}
                        files = {str(f) for f in first.get("files") or []}
                        if str(drop["raw_id"] or "") in ids or files & ids or (first.get("source") and str(first.get("source")) in refs):
                            await conn.execute("DELETE FROM atlas_drops WHERE id = ?", (drop["id"],))
                    await conn.execute(f"DELETE FROM atlas_raw_items WHERE id IN ({marks})", part)
                    gone["raws"] += len(found)
                for slug in pages:
                    await conn.execute(
                        "INSERT OR IGNORE INTO atlas_tombstones(key, kind, occurred_at, removed_at, removal_id) VALUES (?, 'page', NULL, ?, ?)",
                        (page_key(slug), now, removal_id))
                rewritten = await self._scrub_conn(conn, traces, journal)
                await self._refresh_index_conn(conn, journal)
                self._log(journal, "removal", f"{gone['pages']} pages and {gone['raws']} sources deleted for good")
        await self._settle_deleted_text(rewritten)
        await self._announce("atlas.node.changed", {"slug": "", "action": "deleted", "version": 0, "kind": ""})
        return gone

    async def _traces_conn(self, conn: aiosqlite.Connection, pages: Sequence[str], raws: Sequence[str]) -> Traces:
        """The marks of what is about to be deleted: the pages' titles, slugs, every version of their text, and
        the sources' text (read from the file for a text source, since a message's words live there too). Its
        rare words are the ones nothing that stays uses: the pages left (episodes, maps and the profile aside,
        which are written from the rest and are cleaned themselves) and the sources left."""
        traces = Traces(slugs=set(pages))
        deleted: list[str] = []
        gone = set(pages)
        for start in range(0, len(pages), 400):
            part = list(pages[start:start + 400])
            marks = ", ".join("?" for _ in part)
            for row in await (await conn.execute(f"SELECT title, summary, body_md, aliases_json FROM atlas_nodes WHERE slug IN ({marks})", part)).fetchall():
                traces.add_name(str(row["title"]))
                for alias in _json_loads(row["aliases_json"], []):
                    traces.add_name(str(alias))
                deleted += [str(row["title"]), str(row["summary"] or ""), str(row["body_md"] or "")]
            for row in await (await conn.execute(
                    f"SELECT prev_title, prev_summary, prev_body_md FROM atlas_revisions WHERE node_slug IN ({marks})", part)).fetchall():
                deleted += [str(row["prev_title"] or ""), str(row["prev_summary"] or ""), str(row["prev_body_md"] or "")]
        for start in range(0, len(raws), 400):
            part = list(raws[start:start + 400])
            marks = ", ".join("?" for _ in part)
            for row in await (await conn.execute(f"SELECT id, path, mime, extracted_text, ocr_json FROM atlas_raw_items WHERE id IN ({marks})", part)).fetchall():
                deleted += [str(row["extracted_text"] or ""), json.dumps(_json_loads(row["ocr_json"], {}), ensure_ascii=False)]
                path = self.vault_dir / str(row["path"])
                if str(row["mime"] or "").startswith("text/") and path.is_file() and path.stat().st_size <= 2_000_000:
                    deleted.append(path.read_text(encoding="utf-8", errors="replace"))
            for row in await (await conn.execute(f"SELECT author_input FROM atlas_drops WHERE raw_id IN ({marks})", part)).fetchall():
                deleted.append(str(row["author_input"] or ""))
        for text in deleted:
            traces.add_text(text)
        surviving: set[str] = set()
        kept_lines = Traces()
        for row in await (await conn.execute(
                "SELECT slug, title, summary, body_md, aliases_json FROM atlas_nodes WHERE deleted_at IS NULL AND role = ''")).fetchall():
            if str(row["slug"]) not in gone:
                # A link to a deleted page names it by its slug, which are the deleted title's words: not the
                # surviving page's own, and the link goes below anyway.
                body = WIKILINK_RE.sub(lambda m: "" if m.group(1).strip() in gone else m.group(0), str(row["body_md"] or ""))
                own = " ".join((str(row["title"]), str(row["summary"] or ""), str(row["aliases_json"] or "")))
                surviving |= scrub_words(own + " " + body)
                kept_lines.add_text(body)
        deleted_raws = set(raws)
        for row in await (await conn.execute("SELECT id, extracted_text FROM atlas_raw_items")).fetchall():
            if str(row["id"]) not in deleted_raws:
                surviving |= scrub_words(str(row["extracted_text"] or ""))
                kept_lines.add_text(str(row["extracted_text"] or ""))
        traces.keep_rare(deleted, surviving)
        # A line a page or source that stays also holds word for word is that one's too, and its history keeps it.
        traces.lines -= kept_lines.lines
        return traces

    async def _scrub_conn(self, conn: aiosqlite.Connection, traces: Traces, journal: _VaultJournal) -> set[str]:
        """Take the deleted text out of every row that copied it, and out of ``log.md``. Returns the pages whose own
        text changed, to be written to the vault and embedded again.

        Where the text can live, found by reading every writer of these tables: other pages' history (a merge's
        diff, a split, a patch that quoted it), the pages written from others (episodes, the two maps, the
        profile), wikilinks in ordinary pages, the journal and the runs' summaries, suggestions, hygiene
        findings, drops' traces and questions, clusters' names, dates, links' reasons, episode quotes, import
        stats, removals, the brief and the weekly review (kv), the notifications Atlas posted, and the log."""
        if traces.empty():
            return set()
        changed: set[str] = set()
        derived = ("episode", "overview", "filing", "profile")

        def unlink(body: str) -> str:
            def plain(match: re.Match[str]) -> str:
                target = match.group(1).strip()
                if target not in traces.slugs:
                    return match.group(0)
                return (match.group(3) or GONE).strip()
            return WIKILINK_RE.sub(plain, body)

        # A page that stays but is named by the deleted words (a day episode titled after the deleted thing, a dead
        # row of it) gets a new slug first; ON UPDATE CASCADE carries its revisions, items and links, and every text
        # naming the old slug is pointed at the new one before the cleaning below.
        for row in await (await conn.execute("SELECT id, slug, title, role, deleted_at FROM atlas_nodes")).fetchall():
            slug = str(row["slug"])
            if slug in traces.slugs or not (row["role"] in derived or row["deleted_at"]) or not traces.hits(slug.replace("-", " ")):
                continue
            title = traces.text(str(row["title"])).replace(GONE, "").strip() or str(row["role"] or "page")
            fresh = await self._unique_slug_conn(conn, title)
            if traces.hits(fresh.replace("-", " ")):
                fresh = await self._unique_slug_conn(conn, f"{row['role'] or 'page'} {str(row['id'])[:8]}")
            await conn.execute("UPDATE atlas_nodes SET slug = ? WHERE id = ?", (fresh, row["id"]))
            await conn.execute("UPDATE atlas_nodes_fts SET slug = ? WHERE slug = ?", (fresh, slug))
            await conn.execute("UPDATE atlas_dismissals SET by_key = ? WHERE by_key = ?", (fresh, slug))
            traces.renamed[slug] = fresh
            if row["deleted_at"] is None:
                self._unlink_node(journal, slug)
        for row in await (await conn.execute("SELECT * FROM atlas_nodes")).fetchall():
            node = dict(row)
            body = str(node["body_md"] or "")
            if node["role"] in derived or node["deleted_at"]:
                fixed = {"title": traces.text(str(node["title"])), "summary": traces.text(str(node["summary"] or "")), "body_md": traces.text(body),
                         "aliases_json": traces.json_text(node["aliases_json"]), "frontmatter_json": traces.json_text(node["frontmatter_json"]),
                         "archive_reason": traces.text(str(node["archive_reason"] or ""))}
                fixed["title"] = fixed["title"].strip() or GONE
            else:
                fixed = {"body_md": unlink(traces.rename(body))}
            fixed = {k: v for k, v in fixed.items() if (v or "") != (node[k] or "")}
            if not fixed:
                continue
            await conn.execute(f"UPDATE atlas_nodes SET {', '.join(f'{k} = ?' for k in fixed)} WHERE slug = ?", (*fixed.values(), node["slug"]))
            if node["deleted_at"] is None:
                changed.add(str(node["slug"]))
                merged = {**node, **fixed}
                await self._upsert_fts_conn(conn, slug=str(node["slug"]), title=str(merged["title"]), aliases=_json_loads(merged["aliases_json"], []),
                                            summary=str(merged["summary"] or ""), body_md=str(merged["body_md"] or ""))
                await conn.execute("DELETE FROM atlas_embeddings WHERE node_slug = ?", (node["slug"],))
        columns = {
            "atlas_revisions": ("id", ["diff_unified", "prev_body_md", "prev_title", "prev_summary", "reason"], ["prev_aliases_json", "prev_frontmatter_json"]),
            "atlas_journal": ("id", ["summary"], ["undo_json"]),
            "atlas_runs": ("id", ["summary", "error"], []),
            "atlas_nudges": ("id", ["title", "body"], ["pages_json", "action_json", "delivered_json"]),
            "atlas_nudge_mutes": ("subject", ["reason"], []),
            "atlas_lint_issues": ("id", [], ["payload_json"]),
            "atlas_drops": ("id", ["author_input", "error"], ["trace_json", "clarification_json"]),
            "atlas_clusters": ("id", ["name", "summary"], []),
            "atlas_dates": ("id", ["what"], []),
            "atlas_edges": ("id", ["why"], []),
            "atlas_import_jobs": ("id", ["error"], ["stats_json"]),
            "atlas_removals": ("id", ["reason"], ["pages_json", "result_json"]),
        }
        for table, (key, texts, jsons) in columns.items():
            for row in await (await conn.execute(f"SELECT {', '.join([key, *texts, *jsons])} FROM {table}")).fetchall():
                fixed = {c: traces.text(str(row[c])) for c in texts if row[c] is not None}
                fixed |= {c: traces.json_text(row[c]) for c in jsons if row[c] is not None}
                fixed = {c: v for c, v in fixed.items() if v != row[c]}
                if fixed:
                    await conn.execute(f"UPDATE {table} SET {', '.join(f'{c} = ?' for c in fixed)} WHERE {key} = ?", (*fixed.values(), row[key]))
        for row in await (await conn.execute("SELECT rowid, quote FROM atlas_episode_items")).fetchall():
            if traces.hits(str(row["quote"])):
                await conn.execute("UPDATE atlas_episode_items SET quote = '' WHERE rowid = ?", (row["rowid"],))
        for row in await (await conn.execute("SELECT key, value FROM kv WHERE key LIKE 'atlas.%'")).fetchall():
            fixed_value = traces.json_text(row["value"])
            if fixed_value != row["value"]:
                await conn.execute("UPDATE kv SET value = ? WHERE key = ?", (fixed_value, row["key"]))
        for row in await (await conn.execute("SELECT id, title, body, actions_json FROM notifications WHERE source = 'atlas'")).fetchall():
            fixed = {"title": traces.text(str(row["title"])), "body": traces.text(str(row["body"])), "actions_json": traces.json_text(row["actions_json"])}
            fixed = {c: v for c, v in fixed.items() if v != row[c]}
            if fixed:
                await conn.execute(f"UPDATE notifications SET {', '.join(f'{c} = ?' for c in fixed)} WHERE id = ?", (*fixed.values(), row["id"]))
        log = self.vault_dir / "log.md"
        if log.is_file():
            before = log.read_text(encoding="utf-8")
            after = traces.text(before)
            if after != before:
                journal.remember(log)
                write_atomically(log, after.encode("utf-8"))
        return changed

    async def _settle_deleted_text(self, slugs: set[str]) -> None:
        """After a delete for good: the pages cleaned of its words are written to the vault again (their old file
        still held them) and the search index's leftovers of the deleted rows are merged away. ``secure_delete``
        for the purge's own writes would come too late for pages the index had already written."""
        for slug in sorted(slugs):
            with contextlib.suppress(AtlasNotFound):
                await self.materialize_node_file(slug)
        await self.db.execute("INSERT INTO atlas_nodes_fts(atlas_nodes_fts) VALUES ('optimize')")

    async def removed_count(self, prefix: str, *, since: str | None = None) -> int:
        """How many messages under ``prefix`` (``tg:<chat>:``, or ``tg:`` for every chat) an import would skip as
        removed, from ``since`` on: the import's estimate says so before it starts."""
        like = prefix.replace("%", "").replace("_", "") + "%"
        row = await self.db.fetchone(
            """SELECT count(*) AS n FROM (
                   SELECT key FROM atlas_tombstones WHERE kind = 'source' AND key LIKE ? AND key NOT LIKE '%-%' AND coalesce(occurred_at, '') >= ?
                   UNION SELECT r.source_ref FROM atlas_raw_items r JOIN atlas_dismissals d ON d.raw_id = r.id
                   WHERE r.source_ref LIKE ? AND coalesce(r.occurred_at, r.created_at) >= ?)""",
            (like, since or "", like, since or ""))
        return int(row["n"]) if row else 0

    async def stamp(self, slug: str, version: int, *, run_id: str | None) -> None:
        """Mark the version a pass left the page at; a pass reshapes it again only once something moved past it."""
        await self.db.execute("UPDATE atlas_nodes SET settled_version = ? WHERE slug = ?", (int(version), slug))

    async def journal_add(self, entry: Mapping[str, Any]) -> str:
        """One line of what the wiki did by itself. ``entry`` holds ``action`` and may hold ``id``, ``run_id``,
        ``at``, ``actor``, ``summary``, ``slugs``, ``revision_ids`` and ``undo`` (what reverts it)."""
        entry_id = str(entry.get("id") or _new_id())
        await self.db.execute(
            """INSERT OR REPLACE INTO atlas_journal(id, run_id, at, actor, action, summary, slugs_json, revision_ids_json, undo_json, undone_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (entry_id, entry.get("run_id"), str(entry.get("at") or _now_iso()), str(entry.get("actor") or "agent"),
             str(entry["action"]), str(entry.get("summary") or ""), json.dumps(list(entry.get("slugs") or []), ensure_ascii=False),
             json.dumps(list(entry.get("revision_ids") or [])), json.dumps(dict(entry.get("undo") or {}), ensure_ascii=False),
             entry.get("undone_at")),
        )
        return entry_id

    async def journal(self, *, cursor: str | None = None, run_id: str | None = None, limit: int = 50) -> dict[str, Any]:
        """Journal entries newest first: ``{entries, next}``."""
        clauses, params = ["1 = 1"], []
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if cursor:
            at, _, last = cursor.partition("|")
            clauses.append("(at < ? OR (at = ? AND id > ?))")
            params.extend([at, at, last])
        rows = await self.db.fetchall(
            f"SELECT * FROM atlas_journal WHERE {' AND '.join(clauses)} ORDER BY at DESC, id ASC LIMIT ?", [*params, limit + 1])
        entries = [{"id": str(r["id"]), "run_id": r["run_id"], "at": str(r["at"]), "actor": str(r["actor"]), "action": str(r["action"]),
                    "summary": str(r["summary"]), "slugs": _json_loads(r["slugs_json"], []), "revision_ids": _json_loads(r["revision_ids_json"], []),
                    "undo": _json_loads(r["undo_json"], {}), "undone_at": r["undone_at"]} for r in rows[:limit]]
        more = len(rows) > limit
        return {"entries": entries, "next": f"{entries[-1]['at']}|{entries[-1]['id']}" if more and entries else None}

    async def run_start(self, wake: str, job: str) -> str:
        run_id = _new_id()
        await self.db.execute("INSERT INTO atlas_runs(id, wake, job, started_at, status) VALUES (?, ?, ?, ?, 'running')",
                              (run_id, wake, job, _now_iso()))
        return run_id

    async def run_finish(self, run_id: str, result: JobResult, usage: Mapping[str, Any]) -> None:
        """Close a run with how it ended and what it spent (``calls``, ``input_tokens``, ``output_tokens``,
        ``cost_usd``, ``error``)."""
        await self.db.execute(
            """UPDATE atlas_runs SET finished_at = ?, status = ?, calls = ?, input_tokens = ?, output_tokens = ?, cost_usd = ?,
                                     summary = ?, error = ? WHERE id = ?""",
            (_now_iso(), result.status, int(usage.get("calls") or 0), int(usage.get("input_tokens") or 0),
             int(usage.get("output_tokens") or 0), usage.get("cost_usd"), result.summary, str(usage.get("error") or ""), run_id),
        )
