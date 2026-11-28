"""A page's meaning as a vector, from the model the conversation index already ships.

The wiki brings no model of its own: the conversation search (:mod:`daedalus.search.service`) holds
the local ONNX encoder and memory borrows it the same way (:func:`daedalus.extensions.memory.text_vectors`).
When that encoder is off, not downloaded yet or busy, :class:`SearchIndexEmbedder` answers ``None`` and
everything that wanted a vector falls back to words: aliases and full-text search find pages without it.

Vectors live in ``atlas_embeddings`` as little-endian float32, one row per page, with the hash of the
text they were made from, so a page is encoded again only when its text changed.
"""

from __future__ import annotations

import hashlib
import math
import struct
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Protocol

from daedalus.stores.atlas import AtlasStore

PAGE_CHARS = 2000
"""Of a page, what is encoded: the title, the aliases, the summary and the start of the body. The model
reads 256 tokens anyway; more text only costs time."""


class Embedder(Protocol):
    model_id: str
    """Recorded beside each vector: a vector of one model is never compared with another's."""

    async def vectors(self, texts: Sequence[str], *, query: bool = False) -> list[list[float]] | None:
        """Normalised vectors (length one) for ``texts`` in order, or ``None`` when the model cannot answer now."""
        ...


class SearchIndexEmbedder:
    """The conversation index's encoder, used only when it is loaded and idle, as memory uses it."""

    def __init__(self, search: Any) -> None:
        self.search = search

    @property
    def model_id(self) -> str:
        from daedalus.speech.embedding_catalog import MODEL  # Lazy: the catalog is needed only with a live index

        return MODEL.id

    async def vectors(self, texts: Sequence[str], *, query: bool = False) -> list[list[float]] | None:
        from daedalus.search.service import offload  # Lazy: the search service loads its store

        search = self.search
        if search is None or search.reason() != "ready" or search.encoder is None or search.busy():
            return None
        out: list[list[float]] = []
        for text in texts:
            async with search.lock:
                encoder = search.encoder
                if encoder is None:
                    return None
                out.append(await offload(lambda t=text, e=encoder: e.encode(t[:PAGE_CHARS], query=query)))
        return out


def pack(vector: Sequence[float]) -> bytes:
    return struct.pack(f"<{len(vector)}f", *vector)


def unpack(blob: bytes, dimension: int) -> list[float]:
    if len(blob) != dimension * 4:
        return []
    return list(struct.unpack(f"<{dimension}f", blob))


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


def page_text(node: Mapping[str, Any]) -> str:
    """What of a page is encoded: everything that says what it is about, before how it says it."""
    aliases = ", ".join(str(a) for a in node.get("aliases") or [])
    parts = [str(node.get("title") or ""), aliases, str(node.get("summary") or ""), str(node.get("body_md") or "")]
    return "\n".join(p for p in parts if p)[:PAGE_CHARS]


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def refresh_page(store: AtlasStore, slug: str, embedder: Embedder | None) -> bool:
    """Encode the page again if its text changed since its vector was made; ``True`` when a vector was written.

    Called after every write the ingest makes, and by the nightly pass for pages edited by hand in
    the vault. A page deleted meanwhile, or an encoder that cannot answer, writes nothing."""
    if embedder is None:
        return False
    node = await store.get_node(slug, include_sensitive=True)
    if node is None:
        return False
    text = page_text(node)
    digest = text_hash(text)
    row = await store.db.fetchone("SELECT model, content_hash FROM atlas_embeddings WHERE node_slug = ?", (slug,))
    if row is not None and row["content_hash"] == digest and row["model"] == embedder.model_id:
        return False
    vectors = await embedder.vectors([text])
    if not vectors or not vectors[0]:
        return False
    await upsert_vector(store, slug, embedder.model_id, vectors[0], digest)
    return True


async def refresh_stale(store: AtlasStore, embedder: Embedder | None, *, limit: int = 200) -> int:
    """Encode up to ``limit`` pages whose vector is missing, from another model, or older than their text."""
    if embedder is None:
        return 0
    rows = await store.db.fetchall(
        """
        SELECT n.slug FROM atlas_nodes n
        LEFT JOIN atlas_embeddings e ON e.node_slug = n.slug
        WHERE n.deleted_at IS NULL AND (e.node_slug IS NULL OR e.model != ? OR e.updated_at < n.updated_at)
        ORDER BY n.updated_at DESC, n.slug ASC
        LIMIT ?
        """,
        (embedder.model_id, limit),
    )
    written = 0
    for row in rows:
        written += await refresh_page(store, str(row["slug"]), embedder)
    return written


async def upsert_vector(store: AtlasStore, slug: str, model: str, vector: Sequence[float], digest: str) -> None:
    """One page's vector written; the store has no method for ``atlas_embeddings`` yet."""
    now = datetime.now(UTC).isoformat(timespec="milliseconds")
    async with store.db.transaction() as conn:
        await conn.execute(
            """
            INSERT INTO atlas_embeddings(node_slug, model, dimension, content_hash, vector, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(node_slug) DO UPDATE SET
                model = excluded.model, dimension = excluded.dimension, content_hash = excluded.content_hash,
                vector = excluded.vector, updated_at = excluded.updated_at
            """,
            (slug, model, len(vector), digest, pack(vector), now),
        )


async def stored_vectors(store: AtlasStore, model: str, *, include_sensitive: bool = False) -> dict[str, list[float]]:
    """Every live page's vector of ``model``, the sensitive ones only when asked for, in SQL."""
    shield = "" if include_sensitive else " AND n.sensitivity != 'sensitive'"
    rows = await store.db.fetchall(
        f"""
        SELECT e.node_slug, e.dimension, e.vector FROM atlas_embeddings e
        JOIN atlas_nodes n ON n.slug = e.node_slug
        WHERE n.deleted_at IS NULL AND e.model = ?{shield}
        """,
        (model,),
    )
    out: dict[str, list[float]] = {}
    for row in rows:
        vector = unpack(bytes(row["vector"]), int(row["dimension"]))
        if vector:
            out[str(row["node_slug"])] = vector
    return out


async def nearest_pages(
    store: AtlasStore,
    text: str,
    embedder: Embedder | None,
    *,
    include_sensitive: bool = False,
    limit: int = 12,
    min_similarity: float = 0.35,
) -> list[tuple[str, float]]:
    """The pages closest in meaning to ``text``, best first, as (slug, cosine); empty without a model.

    A plain scan: a personal wiki has thousands of pages, not millions, and a scan of 312-dimension
    vectors over a few thousand rows takes milliseconds."""
    if embedder is None or not text.strip():
        return []
    asked = await embedder.vectors([text[:PAGE_CHARS]], query=True)
    if not asked or not asked[0]:
        return []
    query = asked[0]
    scored = [
        (slug, cosine(query, vector))
        for slug, vector in (await stored_vectors(store, embedder.model_id, include_sensitive=include_sensitive)).items()
    ]
    scored = [(slug, score) for slug, score in scored if score >= min_similarity]
    scored.sort(key=lambda item: (-item[1], item[0]))
    return scored[:limit]


__all__ = [
    "PAGE_CHARS",
    "Embedder",
    "SearchIndexEmbedder",
    "cosine",
    "nearest_pages",
    "pack",
    "page_text",
    "refresh_page",
    "refresh_stale",
    "stored_vectors",
    "text_hash",
    "unpack",
    "upsert_vector",
]
