"""The weekly review on Today: what the week added to the wiki, what the background work settled, which threads the
operator left open and whom the week was about.

Built by code from the tables, as the morning brief is, so it costs no model call. It lives inside the mode: it may
name a sensitive page, since Today shows the wiki to its owner. Its notification is posted in category
``assistant`` with no text of its own (the words are on Today), so the category's matrix decides where it goes, and a
default installation keeps it in the app.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

KV_KEY = "atlas.review"
"""kv: the latest weekly review, as :func:`gather_week` returns it."""
DAYS = 7
TITLES_MAX = 5
THREADS_MAX = 8
PEOPLE_MAX = 5


async def gather_week(db: Any, *, now: datetime) -> dict[str, Any]:
    """The week before ``now`` in counts and a few titles: ``{from, to, at, added: {pages, episodes, drops},
    settled: {action: n}, pages: [{slug, title}], threads: [{slug, title, what}], people: [{slug, title, n}]}``."""
    since = (now - timedelta(days=DAYS)).astimezone(UTC).isoformat()
    added = await db.fetchone(
        "SELECT sum(CASE WHEN role = '' THEN 1 ELSE 0 END) AS pages, sum(CASE WHEN role = 'episode' THEN 1 ELSE 0 END) AS episodes"
        " FROM atlas_nodes WHERE deleted_at IS NULL AND archived_at IS NULL AND created_at >= ?", (since,))
    drops = await db.fetchone("SELECT count(*) AS n FROM atlas_drops WHERE status = 'done' AND updated_at >= ?", (since,))
    settled = await db.fetchall(
        "SELECT action, count(*) AS n FROM atlas_journal WHERE at >= ? AND undone_at IS NULL AND action != 'digest' GROUP BY action", (since,))
    pages = await db.fetchall(
        "SELECT slug, title FROM atlas_nodes WHERE deleted_at IS NULL AND archived_at IS NULL AND role = '' AND created_at >= ?"
        " ORDER BY created_at DESC LIMIT ?", (since, TITLES_MAX))
    threads = await db.fetchall(
        "SELECT slug, title, json_extract(frontmatter_json, '$.thread.what') AS what FROM atlas_nodes"
        " WHERE deleted_at IS NULL AND archived_at IS NULL AND json_extract(frontmatter_json, '$.thread.open') = 1"
        " ORDER BY updated_at DESC LIMIT ?", (THREADS_MAX,))
    # Whom the week was about: person pages linked to a page the week made or changed.
    people = await db.fetchall(
        """SELECT p.slug, p.title, count(DISTINCT o.slug) AS n FROM atlas_nodes p
           JOIN atlas_edges e ON e.from_slug = p.slug OR e.to_slug = p.slug
           JOIN atlas_nodes o ON o.slug = CASE WHEN e.from_slug = p.slug THEN e.to_slug ELSE e.from_slug END
           WHERE p.kind = 'person' AND p.deleted_at IS NULL AND p.archived_at IS NULL AND o.deleted_at IS NULL AND o.updated_at >= ?
           GROUP BY p.slug ORDER BY n DESC, p.title LIMIT ?""", (since, PEOPLE_MAX))
    return {
        "from": (now - timedelta(days=DAYS)).date().isoformat(), "to": now.date().isoformat(), "at": now.astimezone(UTC).isoformat(timespec="seconds"),
        "added": {"pages": int((added["pages"] if added else 0) or 0), "episodes": int((added["episodes"] if added else 0) or 0),
                  "drops": int(drops["n"]) if drops else 0},
        "settled": {str(r["action"]): int(r["n"]) for r in settled},
        "pages": [{"slug": str(r["slug"]), "title": str(r["title"])} for r in pages],
        "threads": [{"slug": str(r["slug"]), "title": str(r["title"]), "what": str(r["what"] or "")} for r in threads],
        "people": [{"slug": str(r["slug"]), "title": str(r["title"]), "n": int(r["n"])} for r in people],
    }


def empty(review: Mapping[str, Any]) -> bool:
    """A week in which nothing was added, nothing settled and no thread is open: not posted."""
    return not any(review["added"].values()) and not any(review["settled"].values()) and not review["threads"]


def current(review: Mapping[str, Any] | None, *, now: datetime) -> dict[str, Any] | None:
    """The stored review while it is this week's, so Today drops last week's once the next is due."""
    if not isinstance(review, Mapping) or not review.get("to"):
        return None
    try:
        made = datetime.fromisoformat(str(review["at"]))
    except ValueError:
        return None
    return dict(review) if now - made < timedelta(days=DAYS) else None


__all__ = ["DAYS", "KV_KEY", "current", "empty", "gather_week"]
