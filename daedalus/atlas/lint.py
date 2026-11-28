"""The wiki's hygiene: four checks, a forgotten page or two brought back, and the nightly pass that runs them.

The checks write ``atlas_lint_issues`` and are safe to run any number of times: an issue already open
for the same pages is not opened again, one the operator dismissed is not raised again, and an open
issue whose cause is gone (the orphan got a link, the contradiction was unlinked) is closed as resolved.

- ``conflict``: two pages linked by ``contradicts``. The compiler's own findings are opened when a drop is
  written (:func:`daedalus.atlas.ingest.apply_proposal`) and stay until the operator settles them.
- ``orphan``: a page with no edge and no ``[[wikilink]]`` in or out.
- ``duplicate``: two pages with the same title, one's title the other's alias, near-identical titles of
  one kind, or vectors that are nearly the same.
- ``stale``: a page whose dated fact has passed since it was last touched, or a page untouched for a long
  time that an active page still links to.

Scheduling is not here: :func:`nightly` is what the scheduler calls, and :func:`next_run` when.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from difflib import SequenceMatcher
from typing import Any

from daedalus.atlas.embeddings import Embedder, cosine, refresh_stale, stored_vectors
from daedalus.atlas.graph import recompute_communities
from daedalus.atlas.ingest import found_dates, normalised
from daedalus.atlas.markdown import extract_wikilinks
from daedalus.stores.atlas import VALID_LINT_KINDS, AtlasError, AtlasStore

logger = logging.getLogger(__name__)

TITLE_RATIO = 0.92
"""Two titles this alike (difflib's ratio) on pages of the same kind are reported as duplicates."""
VECTOR_TWINS = 0.93
"""Two page vectors this close are reported as duplicates whatever their titles say."""
VECTOR_SCAN_PAGES = 1500
"""Above this many pages the pairwise vector scan is skipped without numpy: it is quadratic in pure Python."""


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _pair(a: str, b: str | None) -> tuple[str, str | None]:
    """An unordered pair in a fixed order, so A–B and B–A are one issue."""
    if b is None or a <= b:
        return a, b
    return b, a


async def _pages(store: AtlasStore) -> dict[str, dict[str, Any]]:
    rows = await store.db.fetchall(
        "SELECT slug, kind, title, summary, body_md, aliases_json, sensitivity, updated_at FROM atlas_nodes WHERE deleted_at IS NULL"
    )
    pages: dict[str, dict[str, Any]] = {}
    import json  # Lazy: only the alias column needs decoding here

    for row in rows:
        page = dict(row)
        try:
            aliases = json.loads(page.pop("aliases_json") or "[]")
        except json.JSONDecodeError:
            aliases = []
        page["aliases"] = [str(a) for a in aliases if isinstance(a, str)]
        pages[str(row["slug"])] = page
    return pages


async def _edges(store: AtlasStore) -> list[dict[str, Any]]:
    rows = await store.db.fetchall(
        """
        SELECT e.id, e.from_slug, e.to_slug, e.relation, e.why, e.confidence FROM atlas_edges e
        JOIN atlas_nodes nf ON nf.slug = e.from_slug JOIN atlas_nodes nt ON nt.slug = e.to_slug
        WHERE nf.deleted_at IS NULL AND nt.deleted_at IS NULL ORDER BY e.id
        """
    )
    return [dict(r) for r in rows]


def _conflicts(edges: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str | None], dict[str, Any]]:
    found: dict[tuple[str, str | None], dict[str, Any]] = {}
    for edge in edges:
        if edge["relation"] == "contradicts":
            found.setdefault(_pair(edge["from_slug"], edge["to_slug"]), {"source": "edge", "edge_id": edge["id"], "why": edge["why"]})
    return found


def _orphans(pages: Mapping[str, Mapping[str, Any]], edges: Sequence[Mapping[str, Any]]) -> dict[tuple[str, str | None], dict[str, Any]]:
    touched = {e["from_slug"] for e in edges} | {e["to_slug"] for e in edges}
    by_title = {normalised(p["title"]): slug for slug, p in pages.items()}
    linked: set[str] = set()
    for slug, page in pages.items():
        for link in extract_wikilinks(str(page["body_md"] or "")):
            target = link.target if link.target in pages else by_title.get(normalised(link.target))
            if target and target != slug:
                linked.update((slug, target))
    return {(slug, None): {"reason": "no edges and no links in or out"} for slug in sorted(pages) if slug not in touched and slug not in linked}


def _duplicates(pages: Mapping[str, Mapping[str, Any]], vectors: Mapping[str, Sequence[float]]) -> dict[tuple[str, str | None], dict[str, Any]]:
    """Pairs that are probably one page twice. Titles are compared within blocks of a shared word, so
    a wiki of thousands of pages costs thousands of comparisons, not millions."""
    found: dict[tuple[str, str | None], dict[str, Any]] = {}
    names: dict[str, set[str]] = defaultdict(set)
    for slug, page in pages.items():
        names[normalised(page["title"])].add(slug)
    for slug, page in pages.items():
        for alias in page["aliases"]:
            for other in names.get(normalised(alias), ()):
                if other != slug:
                    found.setdefault(_pair(slug, other), {"reason": "one's title is the other's alias", "signal": "alias"})
    for slugs in names.values():
        ordered = sorted(slugs)
        for index, a in enumerate(ordered):
            for b in ordered[index + 1:]:
                found[_pair(a, b)] = {"reason": "the same title", "signal": "title"}
    blocks: dict[str, set[str]] = defaultdict(set)
    for slug, page in pages.items():
        for word in normalised(page["title"]).split():
            if len(word) >= 4:
                blocks[word[:5]].add(slug)
    compared: set[tuple[str, str | None]] = set()
    for members in blocks.values():
        if len(members) > 200:
            continue  # a word shared by hundreds of titles ("заметка") says nothing about duplicates
        ordered = sorted(members)
        for index, a in enumerate(ordered):
            for b in ordered[index + 1:]:
                key = _pair(a, b)
                if key in found or key in compared:
                    continue
                compared.add(key)
                if pages[a]["kind"] != pages[b]["kind"]:
                    continue
                ratio = SequenceMatcher(None, normalised(pages[a]["title"]), normalised(pages[b]["title"])).ratio()
                if ratio >= TITLE_RATIO:
                    found[key] = {"reason": f"titles {ratio:.0%} alike", "signal": "title", "similarity": round(ratio, 4)}
    for (a, b), similarity in _vector_twins(vectors):
        key = _pair(a, b)
        if key not in found:
            found[key] = {"reason": f"meaning {similarity:.0%} alike", "signal": "vector", "similarity": round(similarity, 4)}
    return found


def _vector_twins(vectors: Mapping[str, Sequence[float]]) -> list[tuple[tuple[str, str], float]]:
    slugs = sorted(vectors)
    if len(slugs) < 2:
        return []
    try:
        import numpy as np  # Lazy: the optional runtime; without it a small wiki is scanned in Python
    except ImportError:
        if len(slugs) > VECTOR_SCAN_PAGES:
            logger.info("atlas lint: %d pages and no numpy; vector duplicates not checked", len(slugs))
            return []
        out = []
        for index, a in enumerate(slugs):
            for b in slugs[index + 1:]:
                score = cosine(vectors[a], vectors[b])
                if score >= VECTOR_TWINS:
                    out.append(((a, b), score))
        return out
    dimension = len(vectors[slugs[0]])
    usable = [s for s in slugs if len(vectors[s]) == dimension]
    matrix = np.asarray([vectors[s] for s in usable], dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    matrix = matrix / np.where(norms == 0, 1, norms)
    scores = matrix @ matrix.T
    rows, cols = np.where(np.triu(scores, k=1) >= VECTOR_TWINS)
    return [((usable[i], usable[j]), float(scores[i, j])) for i, j in zip(rows.tolist(), cols.tolist(), strict=True)]


async def _stale(store: AtlasStore, pages: Mapping[str, Mapping[str, Any]], edges: Sequence[Mapping[str, Any]], *, now: datetime, stale_days: int) -> dict[tuple[str, str | None], dict[str, Any]]:
    found: dict[tuple[str, str | None], dict[str, Any]] = {}
    today = now.date()
    reminders = await store.db.fetchall("SELECT node_slug, trigger_value FROM atlas_reminders WHERE trigger_kind = 'date' AND status IN ('active', 'pending', 'fired')")
    dated: dict[str, list[date]] = defaultdict(list)
    for row in reminders:
        try:
            dated[str(row["node_slug"])].append(date.fromisoformat(str(row["trigger_value"])[:10]))
        except ValueError:
            continue
    for slug, page in pages.items():
        if page["kind"] in ("event", "decision", "project"):
            dated[slug].extend(date.fromisoformat(d) for d in found_dates(str(page["body_md"] or "")))
    for slug, dates in sorted(dated.items()):
        page = pages.get(slug)
        updated = _parse(page["updated_at"]) if page else None
        if page is None or updated is None:
            continue
        passed = [d for d in dates if updated.date() <= d < today]
        if passed and max(dates) < today:
            found[(slug, None)] = {"reason": f"its date {max(passed).isoformat()} has passed since it was last touched", "signal": "date", "date": max(passed).isoformat()}
    cutoff = now - timedelta(days=stale_days)
    for edge in edges:
        source, target = pages.get(edge["from_slug"]), pages.get(edge["to_slug"])
        if source is None or target is None:
            continue
        source_updated, target_updated = _parse(source["updated_at"]), _parse(target["updated_at"])
        if source_updated is None or target_updated is None:
            continue
        if source_updated >= cutoff and target_updated < cutoff and (edge["to_slug"], None) not in found:
            days = (now - target_updated).days
            found[(edge["to_slug"], None)] = {"reason": f"untouched for {days} days while {source['title']} still links to it", "signal": "neglected",
                                             "referenced_by": edge["from_slug"], "days": days}
    return found


async def run_lint(
    store: AtlasStore,
    *,
    checks: Sequence[str] | None = None,
    stale_days: int = 180,
    embedder: Embedder | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run the checks and bring ``atlas_lint_issues`` up to date; returns what opened, what closed, and the open counts.

    The checks read every page, sensitive ones included: an issue is shown only inside the mode, and
    a duplicate passport scan is as much a duplicate as any other."""
    wanted = list(checks or VALID_LINT_KINDS)
    unknown = [c for c in wanted if c not in VALID_LINT_KINDS]
    if unknown:
        raise AtlasError(f"Unknown lint check(s): {', '.join(unknown)}")
    moment = now or datetime.now(UTC)
    pages = await _pages(store)
    edges = await _edges(store)
    vectors = await stored_vectors(store, embedder.model_id, include_sensitive=True) if embedder is not None else {}
    findings: dict[str, dict[tuple[str, str | None], dict[str, Any]]] = {}
    if "conflict" in wanted:
        findings["conflict"] = _conflicts(edges)
    if "orphan" in wanted:
        findings["orphan"] = _orphans(pages, edges)
    if "duplicate" in wanted:
        findings["duplicate"] = _duplicates(pages, vectors)
    if "stale" in wanted:
        findings["stale"] = await _stale(store, pages, edges, now=moment, stale_days=stale_days)

    rows = await store.db.fetchall("SELECT id, kind, primary_slug, secondary_slug, status, payload_json FROM atlas_lint_issues WHERE status IN ('open', 'dismissed')")
    known: dict[tuple[str, str, str | None], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        known[(str(row["kind"]), *_pair(str(row["primary_slug"]), row["secondary_slug"]))].append(dict(row))
    created: list[dict[str, Any]] = []
    resolved: list[str] = []
    for kind, found in findings.items():
        for (primary, secondary), payload in sorted(found.items(), key=lambda item: (item[0][0], item[0][1] or "")):
            if known.get((kind, primary, secondary)):
                continue
            created.append(await store.create_lint_issue(kind=kind, primary_slug=primary, secondary_slug=secondary, payload=payload))
        for (issue_kind, primary, secondary), issues in known.items():
            if issue_kind != kind or (primary, secondary) in found:
                continue
            for issue in issues:
                # A conflict the compiler raised has no edge behind it: only the operator settles it.
                if issue["status"] == "open" and '"source": "compiler"' not in str(issue["payload_json"]):
                    await store.resolve_lint_issue(str(issue["id"]), status="resolved")
                    resolved.append(str(issue["id"]))
    return {"created": created, "resolved": resolved, "counts": await open_counts(store)}


async def open_counts(store: AtlasStore) -> dict[str, int]:
    """The ``atlas.lint.ready`` payload: open issues by kind and in all."""
    rows = await store.db.fetchall("SELECT kind, COUNT(*) AS c FROM atlas_lint_issues WHERE status = 'open' GROUP BY kind")
    by_kind = {str(r["kind"]): int(r["c"]) for r in rows}
    return {
        "open_count": sum(by_kind.values()),
        "conflicts": by_kind.get("conflict", 0),
        "orphans": by_kind.get("orphan", 0),
        "duplicates": by_kind.get("duplicate", 0),
        "stale": by_kind.get("stale", 0),
    }


_TOKEN = re.compile(r"[^\W\d_]{4,}", re.UNICODE)


def _words(page: Mapping[str, Any]) -> set[str]:
    text = normalised(" ".join([str(page.get("title") or ""), " ".join(page.get("aliases") or []), str(page.get("summary") or ""), str(page.get("body_md") or "")[:1500]]))
    return {w[:6] for w in _TOKEN.findall(text)}


async def serendipity(
    store: AtlasStore,
    *,
    count: int = 2,
    recent_days: int = 7,
    forgotten_days: int = 60,
    include_sensitive: bool = False,
    embedder: Embedder | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """One or two pages untouched for a long while that are close to what was touched this week.

    Not already linked to a recent page — a neighbour the operator just saw is no surprise. Scored by
    meaning when vectors exist, else by shared words; nothing is returned rather than something
    unrelated when nothing scores."""
    if count <= 0:
        return []
    moment = now or datetime.now(UTC)
    pages = await _pages(store)
    if not include_sensitive:
        pages = {s: p for s, p in pages.items() if p["sensitivity"] != "sensitive"}
    recent = {s for s, p in pages.items() if (u := _parse(p["updated_at"])) and u >= moment - timedelta(days=recent_days)}
    forgotten = {s for s, p in pages.items() if (u := _parse(p["updated_at"])) and u < moment - timedelta(days=forgotten_days)}
    if not recent or not forgotten:
        return []
    near: set[str] = set()
    for edge in await _edges(store):
        if edge["from_slug"] in recent:
            near.add(edge["to_slug"])
        if edge["to_slug"] in recent:
            near.add(edge["from_slug"])
    vectors = await stored_vectors(store, embedder.model_id, include_sensitive=include_sensitive) if embedder is not None else {}
    recent_words = {s: _words(pages[s]) for s in recent}
    scored: list[tuple[float, str, str]] = []
    for slug in sorted(forgotten - near - recent):
        best, because = 0.0, ""
        for other in sorted(recent):
            if slug in vectors and other in vectors:
                score = cosine(vectors[slug], vectors[other])
            else:
                mine, theirs = _words(pages[slug]), recent_words[other]
                score = len(mine & theirs) / max(1, min(len(mine), len(theirs))) * 0.8 if mine and theirs else 0.0
            if score > best:
                best, because = score, other
        if best >= 0.3:
            scored.append((best, slug, because))
    scored.sort(key=lambda item: (-item[0], item[1]))
    out = []
    for score, slug, because in scored[:count]:
        page = pages[slug]
        updated = _parse(page["updated_at"])
        out.append({
            "slug": slug, "title": page["title"], "kind": page["kind"], "summary": page["summary"], "score": round(score, 4),
            "days_since_update": (moment - updated).days if updated else None, "related_to": because,
            "why": f"Close to {pages[because]['title']}, which you touched recently.",
        })
    return out


async def nightly(
    store: AtlasStore,
    *,
    stale_days: int = 180,
    serendipity_count: int = 2,
    embedder: Embedder | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The nightly hygiene: vectors brought up to date, the four checks, the clusters recomputed, and the
    forgotten pages picked; announces ``atlas.lint.ready`` and returns its payload with the rest.

    Each part runs even when one before it failed, and the summary names the failure: a broken
    encoder should not stop the duplicates from being found."""
    summary: dict[str, Any] = {"errors": []}
    try:
        summary["vectors"] = await refresh_stale(store, embedder)
    except Exception as exc:  # noqa: BLE001
        logger.warning("atlas nightly: vectors not refreshed", exc_info=True)
        summary["errors"].append(f"vectors: {exc}")
    try:
        lint = await run_lint(store, stale_days=stale_days, embedder=embedder, now=now)
        summary["created"], summary["resolved"] = len(lint["created"]), len(lint["resolved"])
    except Exception as exc:  # noqa: BLE001
        logger.warning("atlas nightly: lint failed", exc_info=True)
        summary["errors"].append(f"lint: {exc}")
    try:
        clusters = await recompute_communities(store)
        summary["clusters"], summary["bridges"] = len(clusters["clusters"]), len(clusters["bridges"])
    except Exception as exc:  # noqa: BLE001
        logger.warning("atlas nightly: clusters not recomputed", exc_info=True)
        summary["errors"].append(f"clusters: {exc}")
    try:
        summary["serendipity"] = await serendipity(store, count=serendipity_count, embedder=embedder, now=now)
    except Exception as exc:  # noqa: BLE001
        logger.warning("atlas nightly: serendipity failed", exc_info=True)
        summary["errors"].append(f"serendipity: {exc}")
    counts = await open_counts(store)
    summary.update(counts)
    await store._announce("atlas.lint.ready", counts)
    return summary


def next_run(now: datetime, hour: int) -> datetime:
    """The next time the nightly pass starts: ``hour`` o'clock in ``now``'s own time zone, strictly after ``now``."""
    candidate = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    return candidate if candidate > now else candidate + timedelta(days=1)


__all__ = ["next_run", "nightly", "open_counts", "run_lint", "serendipity"]
