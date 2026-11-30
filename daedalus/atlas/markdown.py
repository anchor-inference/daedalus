"""Obsidian-compatible Markdown vault synchronization, YAML frontmatter, wikilinks, and watcher.

Every node in SQLite is mirrored atomically to ``vault_dir / "wiki" / f"{slug}.md"``. A SHA-256
``file_hash`` of the exact UTF-8 bytes written lets startup reconciliation and ``watchfiles``
ignore echoes from Daedalus's own writes while picking up manual edits made in Obsidian.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import math
import re
import secrets
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from watchfiles import Change, awatch

from daedalus.atlas.words import kind_label, say, sensitivity_word
from daedalus.host.filesystem import write_untranslated
from daedalus.slugs import PAGE_SLUG_MAX, is_page_slug, page_slug_from

if TYPE_CHECKING:
    from daedalus.stores.atlas import AtlasStore

logger = logging.getLogger(__name__)

# The built-in words: the vocabulary's seed and the words the app has labels for. They are not a limit; a
# kind or relation outside them is taken through :meth:`daedalus.stores.atlas.AtlasStore.normalise_word`.
VALID_KINDS: tuple[str, ...] = (
    "thought",
    "image",
    "link",
    "file",
    "concept",
    "decision",
    "quote",
    "event",
    "person",
    "project",
)

VALID_RELATIONS: tuple[str, ...] = (
    "supports",
    "contradicts",
    "mentions",
    "inspired_by",
    "part_of",
    "recommended_by",
    "derived_from",
    "uses",
    "supersedes",
)

VALID_SENSITIVITIES: tuple[str, ...] = ("normal", "private", "sensitive")

SENSITIVITY_RANK: dict[str, int] = {
    "normal": 0,
    "private": 1,
    "sensitive": 2,
}

CANONICAL_FRONTMATTER_ORDER: tuple[str, ...] = (
    "id",
    "slug",
    "kind",
    "role",
    "parent",
    "title",
    "aliases",
    "cluster",
    "cluster_id",
    "sensitivity",
    "confidence",
    "raw_refs",
    "version",
    "updated_at",
    "settled",
    "archived",
    "archive_reason",
)

FRONTMATTER_MAX_BYTES = 64 * 1024
"""The largest YAML header read from a page. A real one is a few hundred bytes; the cap keeps a file
dropped into the vault by hand from making the parser build a document the size of the file."""

NODE_FILE_MAX_BYTES = 4 * 1024 * 1024
"""The largest page file reconcile and the watcher read. Past it the file is left alone with a warning:
a pasted log or a mis-saved binary would otherwise be diffed, indexed and copied into every revision."""

WIKILINK_RE = re.compile(r"(?<!!)\[\[([^\]|#\n]+?)(#[^\]|\n]+)?(?:\|([^\]\n]+))?\]\]")
_CODE_SPAN_OR_FENCE_RE = re.compile(r"(```[\s\S]*?```|~~~[\s\S]*?~~~|`[^`\n]+`)")

DEFAULT_SCHEMA_MD = """# Atlas Knowledge Vault Schema

This file documents the ontology used by Daedalus Atlas and Obsidian. Operator edits to this file
are preserved across restarts and vault syncs.

## Node Kinds
- `thought` — quick notes, observations, reflections
- `image` — photos, screenshots, diagrams, visual captures
- `link` — saved web pages, articles, bookmarks
- `file` — documents, PDFs, transcripts, attachments
- `concept` — durable ideas, frameworks, mental models
- `decision` — choices made with rationale and alternatives
- `quote` — attributed excerpts and highlights
- `event` — meetings, trips, milestones, dated happenings
- `person` — people, contacts, authors
- `project` — ongoing initiatives and multi-step efforts

## Edge Relations (directed, always with a non-empty `why`)
- `supports`
- `contradicts`
- `mentions`
- `inspired_by`
- `part_of`
- `recommended_by`
- `derived_from`
- `uses`
- `supersedes`

## Sensitivity Levels
- `normal` — visible everywhere including `@atlas` bridges and standard exports
- `private` — personal context visible in Atlas and bridges when explicitly enabled
- `sensitive` — protected at the SQL query layer; excluded from `@atlas` chats and standard exports
"""


class MarkdownError(ValueError):
    """Raised when a vault path, slug, or YAML frontmatter document is invalid."""


class _NoAliasLoader(yaml.SafeLoader):
    """A safe loader that refuses anchors and aliases.

    ``safe_load`` shares an aliased node rather than copying it, so the parse itself is cheap, but the
    store serialises the extra keys to JSON, which copies every reference: nine levels of nine aliases
    turned a few hundred bytes of frontmatter into a billion list items and hung the reconcile. No page
    the store writes uses an alias, and Obsidian does not write them either.
    """

    def compose_node(self, parent: Any, index: Any) -> Any:  # type: ignore[override]
        if self.check_event(yaml.AliasEvent):
            event = self.peek_event()
            raise yaml.composer.ComposerError(None, None, "aliases are not accepted in Atlas frontmatter", event.start_mark)
        node = super().compose_node(parent, index)
        if getattr(node, "anchor", None):
            raise yaml.composer.ComposerError(None, None, "anchors are not accepted in Atlas frontmatter", node.start_mark)
        return node


@dataclass(frozen=True, slots=True)
class VaultPaths:
    root: Path
    raw_dir: Path
    wiki_dir: Path
    index_path: Path
    log_path: Path
    schema_path: Path


@dataclass(frozen=True, slots=True)
class WikiLink:
    target: str
    alias: str | None
    raw: str


@dataclass(frozen=True, slots=True)
class ReconcileStats:
    checked: int = 0
    updated: int = 0
    ingested: int = 0
    deleted: int = 0
    skipped: int = 0


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def content_sha256(data: str | bytes) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def slugify_node(title: str, *, fallback_prefix: str = "node") -> str:
    """Turn ``title`` into a valid NFC lowercase slug, falling back to a short random token."""
    candidate = page_slug_from(title, limit=min(54, PAGE_SLUG_MAX))
    if candidate and is_page_slug(candidate):
        return candidate
    prefix = page_slug_from(fallback_prefix, limit=16) or "node"
    return f"{prefix}-{secrets.token_hex(4)}"


def validate_slug(slug: str) -> str:
    """Ensure ``slug`` is a safe single-segment page slug without path traversal characters."""
    if not is_page_slug(slug):
        raise MarkdownError(f"Invalid Atlas node slug: {slug!r}")
    return slug


def wiki_path_for(vault_dir: Path, slug: str) -> Path:
    """Resolve ``vault_dir / 'wiki' / f'{slug}.md'`` and assert it remains inside ``wiki/``."""
    safe_slug = validate_slug(slug)
    wiki_dir = (vault_dir / "wiki").resolve()
    target = (wiki_dir / f"{safe_slug}.md").resolve()
    if not target.is_relative_to(wiki_dir) or target.parent != wiki_dir:
        raise MarkdownError(f"Wiki path escapes vault directory: {slug!r}")
    return target


def ensure_vault_layout(vault_dir: Path) -> VaultPaths:
    """Ensure ``raw/``, ``wiki/``, ``index.md``, ``log.md``, and ``schema.md`` exist without clobbering edits."""
    raw_dir = vault_dir / "raw"
    wiki_dir = vault_dir / "wiki"
    raw_dir.mkdir(parents=True, exist_ok=True)
    wiki_dir.mkdir(parents=True, exist_ok=True)

    index_path = vault_dir / "index.md"
    log_path = vault_dir / "log.md"
    schema_path = vault_dir / "schema.md"

    if not index_path.exists():
        write_untranslated(index_path, "# Atlas Index\n\n_No nodes yet._\n")
    if not log_path.exists():
        write_untranslated(log_path, "# Atlas Log\n\n")
    if not schema_path.exists():
        write_untranslated(schema_path, DEFAULT_SCHEMA_MD)

    return VaultPaths(
        root=vault_dir,
        raw_dir=raw_dir,
        wiki_dir=wiki_dir,
        index_path=index_path,
        log_path=log_path,
        schema_path=schema_path,
    )


def _normalize_str_list(value: Any, field_name: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        item = value.strip()
        return [item] if item else []
    if isinstance(value, list):
        result: list[str] = []
        for entry in value:
            if entry is None:
                continue
            text = str(entry).strip()
            if text:
                result.append(text)
        return result
    raise MarkdownError(f"Frontmatter field {field_name!r} must be a list of strings")


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Parse optional YAML frontmatter and return ``(metadata_dict, body_markdown)``."""
    normalized = text.lstrip("\ufeff").replace("\r\n", "\n")
    if not (normalized == "---" or normalized.startswith("---\n")):
        return {}, normalized.strip("\n")

    lines = normalized.split("\n")
    closing_index: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            closing_index = idx
            break
    if closing_index is None:
        raise MarkdownError("Unterminated YAML frontmatter block")

    yaml_text = "\n".join(lines[1:closing_index])
    body = "\n".join(lines[closing_index + 1 :]).strip("\n")

    if not yaml_text.strip():
        return {}, body
    if len(yaml_text.encode("utf-8")) > FRONTMATTER_MAX_BYTES:
        raise MarkdownError(f"YAML frontmatter is larger than {FRONTMATTER_MAX_BYTES} bytes")

    try:
        parsed = yaml.load(yaml_text, Loader=_NoAliasLoader)  # noqa: S506 - a SafeLoader subclass
    except yaml.YAMLError as exc:
        raise MarkdownError(f"Malformed YAML frontmatter: {exc}") from exc

    if parsed is None:
        return {}, body
    if not isinstance(parsed, dict):
        raise MarkdownError("YAML frontmatter must be a mapping")

    try:
        meta: dict[str, Any] = {str(k): v for k, v in parsed.items()}
    except TypeError as exc:
        raise MarkdownError("YAML frontmatter keys must be plain values") from exc
    if "aliases" in meta:
        meta["aliases"] = _normalize_str_list(meta["aliases"], "aliases")
    if "raw_refs" in meta:
        meta["raw_refs"] = _normalize_str_list(meta["raw_refs"], "raw_refs")
    if "version" in meta and meta["version"] is not None:
        try:
            meta["version"] = int(meta["version"])
        except (TypeError, ValueError) as exc:
            raise MarkdownError("Frontmatter 'version' must be an integer") from exc
    if "confidence" in meta and meta["confidence"] is not None:
        try:
            parsed_conf = float(meta["confidence"])
        except (TypeError, ValueError) as exc:
            raise MarkdownError("Frontmatter 'confidence' must be numeric") from exc
        if not math.isfinite(parsed_conf):
            raise MarkdownError("Frontmatter confidence must be a finite number")
        meta["confidence"] = parsed_conf
    for str_key in ("id", "slug", "kind", "title", "summary", "cluster", "cluster_id", "sensitivity", "updated_at"):
        if str_key in meta and meta[str_key] is not None:
            meta[str_key] = str(meta[str_key])
    return meta, body


def render_node_markdown(frontmatter: Mapping[str, Any], body_md: str) -> str:
    """Serialize node frontmatter in canonical key order plus normalized Markdown body."""
    ordered: dict[str, Any] = {}
    for key in CANONICAL_FRONTMATTER_ORDER:
        if key in frontmatter and frontmatter[key] is not None:
            ordered[key] = frontmatter[key]
    for key in sorted(frontmatter):
        if key not in ordered and frontmatter[key] is not None:
            ordered[key] = frontmatter[key]

    yaml_text = yaml.safe_dump(
        ordered,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        width=120,
    )
    clean_body = body_md.replace("\r\n", "\n").strip("\n")
    if clean_body:
        return f"---\n{yaml_text}---\n\n{clean_body}\n"
    return f"---\n{yaml_text}---\n"


def write_node_file(
    vault_dir: Path,
    slug: str,
    frontmatter: Mapping[str, Any],
    body_md: str,
) -> tuple[Path, str]:
    """Write ``wiki/<slug>.md`` atomically and return ``(path, sha256_hex)``."""
    ensure_vault_layout(vault_dir)
    path = wiki_path_for(vault_dir, slug)
    rendered = render_node_markdown(frontmatter, body_md)
    write_untranslated(path, rendered)
    return path, content_sha256(rendered)


def render_index_md(
    nodes: Sequence[Mapping[str, Any]],
    clusters: Sequence[Mapping[str, Any]],
    *,
    lang: str = "",
    labels: Mapping[str, Mapping[str, str]] | None = None,
) -> str:
    """Render deterministic ``index.md`` grouped by cluster with wikilinks and metadata, in the operator's language
    and with the vocabulary's labels for the kinds: the vault is his, and it read "Atlas Index … `concept`"."""
    labels = labels or {}
    outside = say(lang, "index.unclustered")
    cluster_names: dict[str, str] = {}
    for cluster in clusters:
        cid = str(cluster.get("id") or "")
        if cid:
            cluster_names[cid] = str(cluster.get("name") or cid)

    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for node in nodes:
        cid = str(node.get("cluster_id") or "")
        group_label = cluster_names.get(cid, cid) if cid else outside
        grouped.setdefault(group_label, []).append(node)

    lines = [
        f"# {say(lang, 'index.title')}",
        "",
        say(lang, "index.totals", n=len(nodes), clusters=len(clusters)),
        "",
    ]
    if not nodes:
        lines.append(f"_{say(lang, 'index.empty')}_")
        return "\n".join(lines) + "\n"

    sorted_groups = sorted(grouped.keys(), key=lambda name: (name == outside, name.lower()))
    for group in sorted_groups:
        lines.append(f"## {group}")
        lines.append("")
        group_nodes = sorted(grouped[group], key=lambda n: (str(n.get("title") or "").lower(), str(n.get("slug") or "")))
        for node in group_nodes:
            slug = str(node["slug"])
            title = str(node.get("title") or slug)
            kind = str(node.get("kind") or "thought")
            sensitivity = str(node.get("sensitivity") or "normal")
            aliases = node.get("aliases") or []
            badge = f", {sensitivity_word(sensitivity, lang)}" if sensitivity != "normal" else ""
            alias_note = f" — {say(lang, 'index.aliases')}: {', '.join(str(a) for a in aliases)}" if aliases else ""
            lines.append(f"- [[{slug}|{title}]] ({kind_label(kind, labels, lang).lower()}{badge}){alias_note}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def append_log_entry(
    vault_dir: Path,
    action: str,
    summary: str,
    *,
    timestamp: str | None = None,
) -> None:
    """Append one chronological entry to ``log.md``.

    The entry is appended in place. Reading the whole log and renaming a rewritten copy over it made
    every page write cost the size of the log, which only grows: an import of a few thousand messages
    spent most of its time copying the journal of its own earlier writes.
    """
    paths = ensure_vault_layout(vault_dir)
    ts = timestamp or _now_iso()
    clean_summary = " ".join(summary.splitlines()).strip()
    entry = f"- **{ts}** `{action}` — {clean_summary}\n".encode()
    with paths.log_path.open("a+b") as handle:
        handle.seek(0, 2)
        if handle.tell() > 0:
            handle.seek(-1, 2)
            if handle.read(1) != b"\n":
                # The operator's own last line had no newline; the entry must not join it.
                entry = b"\n" + entry
        handle.seek(0, 2)
        handle.write(entry)


def _strip_code(text: str) -> str:
    return _CODE_SPAN_OR_FENCE_RE.sub("", text)


def extract_wikilinks(body_md: str) -> list[WikiLink]:
    """Extract ``[[target]]`` / ``[[target|alias]]`` wikilinks outside embeds and code blocks."""
    cleaned = _strip_code(body_md.replace("\r\n", "\n"))
    seen: set[tuple[str, str | None]] = set()
    links: list[WikiLink] = []
    for match in WIKILINK_RE.finditer(cleaned):
        target = match.group(1).strip()
        alias = match.group(3).strip() if match.group(3) else None
        if not target:
            continue
        key = (target, alias)
        if key in seen:
            continue
        seen.add(key)
        links.append(WikiLink(target=target, alias=alias, raw=match.group(0)))
    return links


def rewrite_wikilinks(body_md: str, old_targets: Iterable[str], new_target: str) -> str:
    """Rewrite matching wikilink targets to ``new_target`` while preserving headings, aliases, and code blocks."""
    normalized_targets = {t.strip().casefold() for t in old_targets if t and t.strip()}
    if not normalized_targets:
        return body_md

    def _replace_match(match: re.Match[str]) -> str:
        target = match.group(1).strip()
        heading = match.group(2) or ""
        alias = match.group(3)
        if target.casefold() not in normalized_targets:
            return match.group(0)
        if alias is not None:
            return f"[[{new_target}{heading}|{alias}]]"
        return f"[[{new_target}{heading}]]"

    segments = _CODE_SPAN_OR_FENCE_RE.split(body_md)
    rebuilt: list[str] = []
    for index, segment in enumerate(segments):
        if index % 2 == 1:
            rebuilt.append(segment)
        else:
            rebuilt.append(WIKILINK_RE.sub(_replace_match, segment))
    return "".join(rebuilt)


def _wiki_md_filter(change: Change, path_str: str) -> bool:
    path = Path(path_str)
    name = path.name
    if name.startswith(".") or not name.endswith(".md"):
        return False
    return change in (Change.added, Change.modified, Change.deleted)


async def reconcile_vault(store: AtlasStore, *, materialize_missing: bool = False) -> ReconcileStats:
    """Bring SQLite in line with ``wiki/*.md``, using ``file_hash`` to skip the store's own writes.

    A page whose file is gone is soft-deleted, as the watcher does when it sees the deletion live: a
    file removed while the host was down otherwise stayed a live page with nothing behind it, shown in
    the app and searched, until a write recreated the file the operator had deleted. With
    ``materialize_missing`` the file is written back from the database instead. When the folder holds
    no page at all while the database holds some, nothing is deleted: that is a vault that is not
    mounted or was moved, and deleting every page on a missing mount is not a repair.
    """
    paths = ensure_vault_layout(store.vault_dir)
    live_nodes = await store.list_nodes(include_sensitive=True, limit=1_000_000)
    by_slug = {node["slug"]: node for node in live_nodes}

    checked = 0
    updated = 0
    ingested = 0
    deleted = 0
    skipped = 0
    seen_slugs: set[str] = set()

    for md_path in sorted(paths.wiki_dir.glob("*.md")):
        if md_path.name.startswith("."):
            continue
        slug = md_path.stem
        if not is_page_slug(slug):
            logger.warning("Skipping vault markdown file with non-slug name: %s", md_path.name)
            continue
        if not md_path.is_file():
            continue
        # Seen even when it cannot be read or parsed below: the operator's file is there, and a page
        # whose file will not parse is not a page whose file was deleted.
        seen_slugs.add(slug)
        checked += 1
        raw_bytes = _read_page_file(md_path)
        if raw_bytes is None:
            skipped += 1
            continue
        disk_hash = content_sha256(raw_bytes)
        existing = by_slug.get(slug)
        if existing is not None and existing.get("file_hash") == disk_hash:
            skipped += 1
            continue

        try:
            text = raw_bytes.decode("utf-8")
            frontmatter, body_md = parse_frontmatter(text)
        except (UnicodeDecodeError, MarkdownError) as exc:
            logger.warning("Failed to parse vault markdown %s: %s", md_path.name, exc)
            skipped += 1
            continue

        if existing is not None:
            changed = await store.apply_external_edit(slug, frontmatter, body_md, disk_hash)
            if changed:
                updated += 1
            else:
                skipped += 1
        else:
            from daedalus.stores.atlas import AtlasRemoved  # Lazy: the store imports this module

            try:
                await store.ingest_external_file(slug, frontmatter, body_md, disk_hash)
            except AtlasRemoved:
                skipped += 1
                continue
            ingested += 1

    missing = [slug for slug in by_slug if slug not in seen_slugs]
    if materialize_missing:
        for slug in missing:
            await store.materialize_node_file(slug)
            updated += 1
    elif missing and not seen_slugs:
        logger.warning("The vault's wiki folder holds no page while %d are live; deleting none of them", len(missing))
    else:
        for slug in missing:
            if await store.delete_from_watcher(slug):
                deleted += 1

    await store.refresh_index()
    return ReconcileStats(
        checked=checked,
        updated=updated,
        ingested=ingested,
        deleted=deleted,
        skipped=skipped,
    )


def _read_page_file(path: Path) -> bytes | None:
    """The page file's bytes, or None when it vanished, is not a regular file, or is too large.

    A file removed between the folder listing and the read, or a folder named like a page, raised out
    of reconcile and stopped every later page from being looked at.
    """
    try:
        size = path.stat().st_size
        if not path.is_file():
            return None
        if size > NODE_FILE_MAX_BYTES:
            logger.warning("Skipping vault page %s: %d bytes is over the %d byte limit", path.name, size, NODE_FILE_MAX_BYTES)
            return None
        return path.read_bytes()
    except OSError as exc:
        logger.warning("Could not read vault page %s: %s", path.name, exc)
        return None


async def watch_vault(
    store: AtlasStore,
    *,
    stop_event: asyncio.Event,
    debounce_ms: int = 800,
    force_polling: bool | None = None,
) -> None:
    """Watch ``vault_dir / 'wiki'`` for manual Obsidian edits and sync them back into SQLite."""
    paths = ensure_vault_layout(store.vault_dir)
    await reconcile_vault(store)

    async for changes in awatch(
        paths.wiki_dir,
        watch_filter=_wiki_md_filter,
        debounce=debounce_ms,
        stop_event=stop_event,
        recursive=False,
        force_polling=force_polling,
    ):
        for change, changed_path_str in changes:
            try:
                await _apply_watched_change(store, change, Path(changed_path_str))
            except Exception:
                # One bad page must not end the watch: before this, a single refused edit raised out of
                # the loop and every later edit in Obsidian went unseen until the next start.
                logger.warning("Could not sync vault change on %s", changed_path_str, exc_info=True)


async def _apply_watched_change(store: AtlasStore, change: Change, changed_path: Path) -> None:
    slug = changed_path.stem
    if not is_page_slug(slug):
        return
    if change == Change.deleted:
        if not changed_path.exists():
            await store.delete_from_watcher(slug)
        return
    raw_bytes = _read_page_file(changed_path)
    if raw_bytes is None:
        return
    disk_hash = content_sha256(raw_bytes)
    existing = await store.get_node(slug, include_sensitive=True)
    if existing is not None and existing.get("file_hash") == disk_hash:
        # The store's own write coming back through the watcher.
        return
    try:
        frontmatter, body_md = parse_frontmatter(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, MarkdownError) as exc:
        logger.warning("Ignoring invalid vault edit on %s: %s", changed_path.name, exc)
        return
    if existing is not None:
        await store.apply_external_edit(slug, frontmatter, body_md, disk_hash)
    else:
        from daedalus.stores.atlas import AtlasRemoved  # Lazy: the store imports this module

        with contextlib.suppress(AtlasRemoved):
            await store.ingest_external_file(slug, frontmatter, body_md, disk_hash)
