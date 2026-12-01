"""Removing a set of pages (and, if he wants, what they came from) on the operator's one press.

The assistant names a set: explicit slugs, a filter of the kind ``WikiList`` and ``WikiSearch`` take, or both, and
whether the sources go too. Nothing is removed then. :func:`propose` freezes the set as it stands (a page made
after it is not in it) into one pending removal, and the operator answers it once, in the conversation or in
Memory: archive (reversible), delete for good, or cancel, with any page or source unticked to keep it. The press
is the only way a removal is carried out: no tool answers one, so no text the assistant read (an imported message
saying "delete everything" among it) can approve its own removal.

Archive and delete are both decisions the background life respects for ever (see
:meth:`daedalus.stores.atlas.AtlasStore.dismiss_for`): an archived page is never written back, its messages never
sealed into a day again. Delete for good also takes the rows, the history and the files, and leaves only
tombstones (hashes and source refs, no content) so an import skips what was removed.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from daedalus.atlas.model import NodeFilter
from daedalus.atlas.words import say
from daedalus.stores.atlas import AtlasConflict, AtlasError, AtlasNotFound, raw_name

EXPIRES = timedelta(days=3)
"""How long a proposed removal waits for its answer. Long enough for a question asked at night to be answered the
next evening; short enough that a set frozen last week is not approved as if it were today's."""
MAX_PAGES = 2000
"""The most pages one removal holds: a filter that finds more is refused with the count, to be narrowed."""
FILTER_ROWS = 100
ARCHIVED = ("live", "only", "also")
ACTIONS = ("archive", "delete", "cancel")


class RemovalError(AtlasError):
    """A removal that cannot be proposed or answered as asked; the message says why."""

    status = 422
    code = "atlas.removal"


@dataclass(slots=True)
class Wanted:
    """What the assistant (or the operator in Memory) asked to remove: the union of ``slugs`` and of what the filter
    finds, plus pages made only from ``raws``. An empty filter finds nothing, so a set is never "everything" by
    omission."""

    slugs: list[str] = field(default_factory=list)
    raws: list[str] = field(default_factory=list)
    kinds: list[str] = field(default_factory=list)
    role: str | None = None
    period_from: str = ""
    period_to: str = ""
    import_job: str = ""
    cluster: str = ""
    person: str = ""
    text: str = ""
    archived: str = "live"
    sources: bool = False

    def filtered(self) -> bool:
        return bool(self.kinds or self.role is not None or self.period_from or self.period_to or self.import_job or self.cluster
                    or self.person or self.text.strip())


def _now() -> datetime:
    return datetime.now(UTC)


RAW_GROUPS = ("image", "link", "message", "voice", "video", "document", "other")


def raw_group(source_kind: str, mime: str, path: str) -> str:
    """What a source is, in the operator's words: a picture, a link, a message, a voice note, a video, a document."""
    mime = (mime or "").lower()
    if mime.startswith("image/"):
        return "image"
    if mime.startswith("audio/") or source_kind == "voice":
        return "voice"
    if mime.startswith("video/"):
        return "video"
    if source_kind == "web" or path.endswith("source.md") or path.endswith("clip.md"):
        return "link"
    if mime.startswith("text/") or path.endswith("message.txt"):
        return "message"
    if mime:
        return "document"
    return "other"


async def _filter_slugs(service: Any, wanted: Wanted) -> list[str]:
    """The pages the filter finds, every one of them (not a first page), refused past :data:`MAX_PAGES`."""
    store = service.store
    archived = wanted.archived if wanted.archived in ARCHIVED else "live"
    out: list[str] = []
    for state in ([False] if archived == "live" else [True] if archived == "only" else [False, True]):
        f = NodeFilter(kinds=wanted.kinds or None, role=wanted.role, archived=state, period_from=wanted.period_from or None,
                       period_to=wanted.period_to or None, person=wanted.person or None, import_job=wanted.import_job or None,
                       include_sensitive=True)
        if wanted.text.strip():
            found = await service.search(wanted.text.strip(), include_sensitive=True, limit=MAX_PAGES + 1, f=f)
            out += [str(n["slug"]) for n in found if not wanted.cluster or n.get("cluster_id") == wanted.cluster]
        else:
            cursor = None
            while True:
                page = await store.list_nodes_filtered(f, limit=FILTER_ROWS, cursor=cursor)
                out += [str(n["slug"]) for n in page["items"] if not wanted.cluster or n.get("cluster_id") == wanted.cluster]
                cursor = page["next"]
                if not cursor or len(out) > MAX_PAGES:
                    break
        if len(out) > MAX_PAGES:
            raise RemovalError(f"the filter finds more than {MAX_PAGES} pages; narrow it (a period, a kind, an import)")
    return out


async def _refs_of(store: Any, slugs: Sequence[str]) -> dict[str, set[str]]:
    """Each page's raws, by id: the ones it cites and, for an episode, the ones it seals."""
    out: dict[str, set[str]] = {s: set() for s in slugs}
    for start in range(0, len(slugs), 400):
        part = list(slugs[start:start + 400])
        marks = ", ".join("?" for _ in part)
        for row in await store.db.fetchall(
                f"""SELECT n.slug, r.id FROM atlas_nodes n, json_each(n.raw_refs_json) ref JOIN atlas_raw_items r ON r.id = ref.value OR r.path = ref.value
                    WHERE n.slug IN ({marks})""", part):
            out[str(row["slug"])].add(str(row["id"]))
        for row in await store.db.fetchall(f"SELECT episode_slug, raw_id FROM atlas_episode_items WHERE episode_slug IN ({marks})", part):
            out[str(row["episode_slug"])].add(str(row["raw_id"]))
    return out


async def _cited_outside(store: Any, raw_ids: Sequence[str], inside: set[str]) -> set[str]:
    """The raws among ``raw_ids`` a page outside the set still rests on. An episode outside the set (the week over a
    removed day) does not keep them: it loses those messages, and the card says which episodes do."""
    used: set[str] = set()
    ids = list(raw_ids)
    for start in range(0, len(ids), 400):
        part = ids[start:start + 400]
        marks = ", ".join("?" for _ in part)
        for row in await store.db.fetchall(
                f"""SELECT r.id, n.slug FROM atlas_raw_items r JOIN atlas_nodes n ON n.deleted_at IS NULL AND n.role != 'episode'
                    JOIN json_each(n.raw_refs_json) ref ON ref.value = r.id OR ref.value = r.path WHERE r.id IN ({marks})""", part):
            if str(row[1]) not in inside:
                used.add(str(row[0]))
    return used


async def _made_only_from(store: Any, raw_ids: set[str]) -> list[str]:
    """Ordinary pages every source of which is among ``raw_ids``: removing a source removes the pages made from it alone."""
    if not raw_ids:
        return []
    ids = list(raw_ids)
    marks = ", ".join("?" for _ in ids)
    candidates = [str(r["slug"]) for r in await store.db.fetchall(
        f"""SELECT DISTINCT n.slug FROM atlas_nodes n, json_each(n.raw_refs_json) ref JOIN atlas_raw_items r ON r.id = ref.value OR r.path = ref.value
            WHERE n.deleted_at IS NULL AND n.role = '' AND r.id IN ({marks})""", ids)]
    refs = await _refs_of(store, candidates)
    return [s for s in candidates if refs[s] and refs[s] <= raw_ids]


async def resolve(service: Any, wanted: Wanted) -> tuple[list[str], list[str]]:
    """The frozen set: the pages (explicit, filtered, and those made only from the named raws) and, when the sources go
    too, the raws they rest on that no page outside the set still needs, plus the raws named. Unknown slugs and raws
    are refused by name, so a typo is not silently a smaller set."""
    store = service.store
    slugs = list(dict.fromkeys(str(s).strip() for s in wanted.slugs if str(s).strip()))
    missing = [s for s in slugs if await store.get_node(s, include_sensitive=True) is None]
    if missing:
        raise RemovalError(f"no page {', '.join(missing[:10])}")
    if wanted.filtered():
        slugs += [s for s in await _filter_slugs(service, wanted) if s not in slugs]
    named_raws = list(dict.fromkeys(str(r).strip() for r in wanted.raws if str(r).strip()))
    if named_raws:
        known = {str(r["id"]) for r in await store.db.fetchall(
            f"SELECT id FROM atlas_raw_items WHERE id IN ({', '.join('?' for _ in named_raws)})", named_raws)}
        unknown = [r for r in named_raws if r not in known]
        if unknown:
            raise RemovalError(f"no source {', '.join(unknown[:10])}")
        slugs += [s for s in await _made_only_from(store, set(named_raws)) if s not in slugs]
    if len(slugs) > MAX_PAGES:
        raise RemovalError(f"{len(slugs)} pages is more than one removal holds ({MAX_PAGES}); split it")
    raws: list[str] = []
    if wanted.sources or named_raws:
        refs = await _refs_of(store, slugs)
        # An episode's raws go with it only when they are named: an episode is a summary of messages that usually
        # also stand behind other pages, and deleting the messages under a removed day is a choice of its own.
        under = {r for s, found in refs.items() for r in found} if wanted.sources else set()
        candidates = list(dict.fromkeys([*named_raws, *sorted(under)]))
        shared = await _cited_outside(store, candidates, set(slugs))
        raws = [r for r in candidates if r not in shared or r in named_raws]
    if not slugs and not raws:
        raise RemovalError("the set is empty: name pages (slugs) or a filter that finds some")
    return slugs, raws


async def _page_entry(store: Any, slug: str) -> dict[str, Any] | None:
    node = await store.get_node(slug, include_sensitive=True)
    if node is None:
        return None
    mine = await store.db.fetchone("SELECT 1 FROM atlas_revisions WHERE node_slug = ? AND actor IN ('operator', 'watcher') LIMIT 1", (slug,))
    return {"slug": slug, "title": node["title"], "kind": node["kind"], "role": node["role"], "level": node["frontmatter"].get("level", ""),
            "mine": mine is not None, "sensitivity": node["sensitivity"], "archived": bool(node["archived_at"]),
            "when": (node.get("occurred_from") or node.get("created_at") or "")[:10]}


async def propose(service: Any, wanted: Wanted, *, reason: str, suggested: str = "archive", proposed_by: str = "assistant",
                  session_id: str = "") -> dict[str, Any]:
    """Freeze the set and keep it as one pending removal; returns its view. Nothing is removed here."""
    if not reason.strip():
        raise RemovalError("say in one sentence why these go; the operator reads it on the card")
    if suggested not in ("archive", "delete"):
        raise RemovalError("suggested is archive or delete")
    slugs, raws = await resolve(service, wanted)
    pages = [p for p in [await _page_entry(service.store, s) for s in slugs] if p is not None]
    removal_id = secrets.token_hex(6)
    now = _now()
    await service.store.db.execute(
        """INSERT INTO atlas_removals(id, session_id, proposed_by, reason, suggested, sources, pages_json, raws_json, status, created_at, expires_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
        (removal_id, session_id, proposed_by, reason.strip()[:500], suggested, int(bool(raws)), json.dumps(pages, ensure_ascii=False),
         json.dumps(raws), now.isoformat(), (now + EXPIRES).isoformat()))
    return await view(service.store, removal_id)


async def _row(store: Any, removal_id: str) -> Mapping[str, Any]:
    row = await store.db.fetchone("SELECT * FROM atlas_removals WHERE id = ?", (removal_id,))
    if row is None:
        raise AtlasNotFound(f"no removal {removal_id}")
    if row["status"] == "pending" and str(row["expires_at"]) < _now().isoformat():
        await store.db.execute("UPDATE atlas_removals SET status = 'expired' WHERE id = ? AND status = 'pending'", (removal_id,))
        row = await store.db.fetchone("SELECT * FROM atlas_removals WHERE id = ?", (removal_id,))
    return dict(row) if row is not None else {}


async def view(store: Any, removal_id: str) -> dict[str, Any]:
    """The card: what goes, counted by kind; the titles grouped; the sources by kind and size; what else is touched
    (links from pages that stay, episodes that lose messages, sources kept because other pages use them); the pages
    the operator wrote himself. Pages gone since the proposal are left out of the counts."""
    row = await _row(store, removal_id)
    base = {"id": row["id"], "status": row["status"], "reason": row["reason"], "suggested": row["suggested"], "proposed_by": row["proposed_by"],
            "session_id": row["session_id"], "created_at": row["created_at"], "expires_at": row["expires_at"],
            "result": json.loads(row["result_json"] or "{}")}
    if row["status"] != "pending":
        return {**base, "pages": [], "raws": [], "counts": {}, "raw_counts": {}, "bytes": 0, "effects": {}}
    frozen = json.loads(row["pages_json"] or "[]")
    live = {str(r["slug"]) for r in await store.db.fetchall(
        f"SELECT slug FROM atlas_nodes WHERE deleted_at IS NULL AND slug IN ({', '.join('?' for _ in frozen) or 'NULL'})",
        [p["slug"] for p in frozen])} if frozen else set()
    pages = [p for p in frozen if p["slug"] in live]
    counts: dict[str, int] = {}
    for page in pages:
        key = "episode" if page["role"] == "episode" else page["kind"]
        counts[key] = counts.get(key, 0) + 1
    raw_ids = json.loads(row["raws_json"] or "[]")
    raws: list[dict[str, Any]] = []
    if raw_ids:
        for start in range(0, len(raw_ids), 400):
            part = raw_ids[start:start + 400]
            for r in await store.db.fetchall(
                    f"SELECT id, source_kind, mime, path, size, coalesce(occurred_at, created_at) AS at FROM atlas_raw_items WHERE id IN ({', '.join('?' for _ in part)})",
                    part):
                raws.append({"id": str(r["id"]), "group": raw_group(str(r["source_kind"]), str(r["mime"]), str(r["path"])),
                             "size": int(r["size"] or 0), "when": str(r["at"] or "")[:10], "name": str(r["path"]).rsplit("/", 1)[-1]})
    raw_counts: dict[str, int] = {}
    for raw in raws:
        raw_counts[raw["group"]] = raw_counts.get(raw["group"], 0) + 1
    inside = [p["slug"] for p in pages]
    effects: dict[str, Any] = {"links": [], "links_total": 0, "episodes": [], "kept_sources": 0}
    if inside:
        marks = ", ".join("?" for _ in inside)
        linked = await store.db.fetchall(
            f"""SELECT n.slug, n.title, count(*) AS n FROM atlas_edges e JOIN atlas_nodes n
                ON n.slug = CASE WHEN e.from_slug IN ({marks}) THEN e.to_slug ELSE e.from_slug END
                WHERE (e.from_slug IN ({marks}) OR e.to_slug IN ({marks})) AND n.slug NOT IN ({marks})
                  AND n.deleted_at IS NULL AND n.archived_at IS NULL AND n.role = ''
                GROUP BY n.slug ORDER BY n DESC, n.title LIMIT 50""", [*inside, *inside, *inside, *inside])
        effects["links"] = [{"slug": str(r["slug"]), "title": str(r["title"]), "n": int(r["n"])} for r in linked[:12]]
        effects["links_total"] = len(linked)
    if raws:
        ids = [r["id"] for r in raws]
        marks = ", ".join("?" for _ in ids)
        params: list[Any] = [*ids, *inside]
        losing = await store.db.fetchall(
            f"""SELECT n.slug, n.title, count(*) AS n FROM atlas_episode_items i JOIN atlas_nodes n ON n.slug = i.episode_slug
                WHERE i.raw_id IN ({marks}) AND n.deleted_at IS NULL AND n.archived_at IS NULL
                  {f"AND n.slug NOT IN ({', '.join('?' for _ in inside)})" if inside else ''}
                GROUP BY n.slug ORDER BY n DESC LIMIT 12""", params)
        effects["episodes"] = [{"slug": str(r["slug"]), "title": str(r["title"]), "n": int(r["n"])} for r in losing]
    if row["sources"] and inside:
        refs = await _refs_of(store, inside)
        under = {r for found in refs.values() for r in found}
        effects["kept_sources"] = len(under - {r["id"] for r in raws})
    return {**base, "pages": pages, "raws": raws, "counts": counts, "raw_counts": raw_counts,
            "bytes": sum(r["size"] for r in raws), "mine": sum(1 for p in pages if p.get("mine")), "effects": effects}


EXPIRED_SHOWN = timedelta(days=7)
"""How long a removal that ran out unanswered stays under the conversation as its quiet line "the proposal expired",
so a card that waited three days does not simply vanish and leave him wondering whether it was carried out."""


GROUP_SQL = """CASE WHEN lower(r.mime) LIKE 'image/%' THEN 'image'
    WHEN lower(r.mime) LIKE 'audio/%' OR r.source_kind = 'voice' THEN 'voice'
    WHEN lower(r.mime) LIKE 'video/%' THEN 'video'
    WHEN r.source_kind = 'web' OR r.path LIKE '%source.md' OR r.path LIKE '%clip.md' THEN 'link'
    WHEN lower(r.mime) LIKE 'text/%' OR r.path LIKE '%message.txt' THEN 'message'
    WHEN r.mime != '' THEN 'document' ELSE 'other' END"""
""":func:`raw_group` in SQL, so the list filters and counts by it over thousands of sources without reading them."""
STATE_SQL = """CASE WHEN EXISTS (SELECT 1 FROM atlas_dismissals d WHERE d.raw_id = r.id) THEN 'set_aside'
    WHEN r.status = 'failed' THEN 'unread' WHEN r.status = 'pending' THEN 'waiting' ELSE 'read' END"""
SOURCES_PAGE = 200


def origin_of(source_kind: str, source_ref: str) -> dict[str, str]:
    """Where a source came from, as the list names it: Telegram (a chat), a site (its host), a helper, a hand drop."""
    ref = source_ref or ""
    if ref.startswith("tg:"):
        return {"kind": "telegram", "where": ref.split(":")[1] if ref.count(":") >= 2 else ""}
    if ref.startswith(("http://", "https://")):
        return {"kind": "web", "where": ref.split("/")[2] if ref.count("/") >= 2 else ref}
    if ref.startswith("helper:"):
        return {"kind": "helper", "where": ref.split(":")[1]}
    return {"kind": "drop" if source_kind in ("drop", "voice", "file") or ref.startswith("drop:") else source_kind, "where": ""}


async def sources_page(store: Any, *, text: str = "", group: str = "", state: str = "", offset: int = 0, limit: int = SOURCES_PAGE) -> dict[str, Any]:
    """Every source (raw item) newest first: what it is, where from, when, how big, which pages cite it, and whether
    it was read; filtered by kind and state and searched by name, address and text; one page of them with the
    totals by kind for the filter's counts. Sensitive ones are listed too: the list lives in the mode."""
    clauses, params = ["1 = 1"], []
    needle = text.strip()
    if needle:
        like = "%" + needle.replace("%", "").replace("_", "") + "%"
        clauses.append("""(r.path LIKE ? OR r.source_ref LIKE ? OR r.extracted_text LIKE ? OR EXISTS (
            SELECT 1 FROM atlas_nodes n, json_each(n.raw_refs_json) ref WHERE (ref.value = r.id OR ref.value = r.path)
            AND n.deleted_at IS NULL AND n.title LIKE ?))""")
        params += [like, like, like, like]
    where = " AND ".join(clauses)
    totals = {str(row["g"]): int(row["n"]) for row in await store.db.fetchall(
        f"SELECT {GROUP_SQL} AS g, count(*) AS n FROM atlas_raw_items r WHERE {where} GROUP BY g", params)}
    narrowed, narrow_params = where, list(params)
    if group in RAW_GROUPS:
        narrowed += f" AND {GROUP_SQL} = ?"
        narrow_params.append(group)
    if state in ("read", "unread", "waiting", "set_aside"):
        narrowed += f" AND {STATE_SQL} = ?"
        narrow_params.append(state)
    total = await store.db.fetchone(f"SELECT count(*) AS n FROM atlas_raw_items r WHERE {narrowed}", narrow_params)
    rows = await store.db.fetchall(
        f"""SELECT r.id, r.source_kind, r.source_ref, r.path, r.mime, r.size, coalesce(r.occurred_at, r.created_at) AS at, substr(r.extracted_text, 1, 240) AS lead,
                   {GROUP_SQL} AS g, {STATE_SQL} AS state
            FROM atlas_raw_items r WHERE {narrowed} ORDER BY at DESC, r.id DESC LIMIT ? OFFSET ?""",
        [*narrow_params, max(1, min(limit, 500)), max(0, offset)])
    ids = [str(r["id"]) for r in rows]
    cited: dict[str, list[dict[str, str]]] = {}
    if ids:
        marks = ", ".join("?" for _ in ids)
        for row in await store.db.fetchall(
                f"""SELECT r.id, n.slug, n.title FROM atlas_raw_items r JOIN atlas_nodes n ON n.deleted_at IS NULL AND n.archived_at IS NULL
                    JOIN json_each(n.raw_refs_json) ref ON ref.value = r.id OR ref.value = r.path
                    WHERE r.id IN ({marks}) ORDER BY n.role != '', n.updated_at DESC""", ids):
            cited.setdefault(str(row["id"]), []).append({"slug": str(row["slug"]), "title": str(row["title"])})
    # A message is named by its first words and a link by its address: "message.txt" a thousand times says nothing.
    def named(r: Any) -> str:
        ref = str(r["source_ref"] or "")
        if str(r["g"]) == "link" and ref.startswith(("http://", "https://")):
            return ref[:200]
        if str(r["g"]) == "message" and str(r["lead"] or "").strip():
            return " ".join(str(r["lead"]).split())[:140]
        return raw_name(str(r["path"]))

    items = [{"id": str(r["id"]), "group": str(r["g"]), "name": named(r), "mime": str(r["mime"] or ""), "size": int(r["size"] or 0),
              "at": str(r["at"] or ""), "origin": origin_of(str(r["source_kind"]), str(r["source_ref"] or "")), "state": str(r["state"]),
              "pages": cited.get(str(r["id"]), [])[:3], "pages_total": len(cited.get(str(r["id"]), []))} for r in rows]
    return {"items": items, "total": int(total["n"]) if total else 0, "offset": max(0, offset), "groups": totals,
            "kept_out": await store.kept_out()}


async def pending(store: Any, session_id: str) -> list[dict[str, Any]]:
    """The removals of a conversation still waiting for an answer, newest first, and those that ran out unanswered
    in the last :data:`EXPIRED_SHOWN` (their status says so; the card draws them as one line)."""
    since = (_now() - EXPIRED_SHOWN).isoformat()
    rows = await store.db.fetchall(
        """SELECT id FROM atlas_removals WHERE session_id = ? AND (status = 'pending' OR (status = 'expired' AND expires_at >= ?))
           ORDER BY created_at DESC LIMIT 5""", (session_id, since))
    out = []
    for row in rows:
        found = await view(store, str(row["id"]))
        if found["status"] in ("pending", "expired"):
            out.append(found)
    return out


async def answer(service: Any, removal_id: str, action: str, *, keep: Sequence[str] = (), keep_raws: Sequence[str] = (),
                 lang: str = "") -> dict[str, Any]:
    """The operator's press: carry the frozen set out (less what he unticked) or cancel it. Answered once: a second
    press, or one after it expired, is refused with :class:`AtlasConflict`."""
    if action not in ACTIONS:
        raise RemovalError(f"action is one of {', '.join(ACTIONS)}")
    store = service.store
    current = await _row(store, removal_id)
    if current["status"] != "pending":
        raise AtlasConflict(f"this removal was already {current['status']}")
    async with store.db.transaction() as conn:
        claimed = await conn.execute("UPDATE atlas_removals SET status = 'done', answered_at = ? WHERE id = ? AND status = 'pending'",
                                     (_now().isoformat(), removal_id))
        if claimed.rowcount != 1:
            raise AtlasConflict("this removal was answered meanwhile")
    if action == "cancel":
        await store.db.execute("UPDATE atlas_removals SET status = 'cancelled', pages_json = '[]', raws_json = '[]' WHERE id = ?", (removal_id,))
        return await view(store, removal_id)
    kept = set(keep)
    slugs = [p["slug"] for p in json.loads(current["pages_json"] or "[]") if p["slug"] not in kept]
    raws = [r for r in json.loads(current["raws_json"] or "[]") if r not in set(keep_raws)]
    reason = str(current["reason"] or "")
    if action == "archive":
        archived: list[str] = []
        for slug in slugs:
            try:
                await store.archive_node(slug, reason=reason or "removed on the operator's word", actor="operator")
                archived.append(slug)
            except (AtlasConflict, AtlasNotFound):
                continue
        if raws:
            now = _now().isoformat()
            await store.db.executemany("INSERT OR IGNORE INTO atlas_dismissals(raw_id, by_key, at) SELECT id, ?, ? FROM atlas_raw_items WHERE id = ?",
                                       [(f"removal:{removal_id}", now, r) for r in raws])
        result = {"action": "archive", "pages": len(archived), "raws": len(raws)}
        await store.journal_add({"actor": "operator", "action": "removed", "slugs": archived[:200],
                                 "summary": say(lang, "journal.removed.archive", pages=len(archived), raws=len(raws), why=reason)[:500],
                                 "undo": {"op": "restore", "slugs": archived, "removal": removal_id}})
    else:
        gone = await store.purge(slugs, raws, removal_id=removal_id)
        result = {"action": "delete", **gone}
        # No title of what was deleted is kept anywhere: the journal says how many, the removal row forgets the set.
        await store.journal_add({"actor": "operator", "action": "removed", "slugs": [],
                                 "summary": say(lang, "journal.removed.delete", pages=gone["pages"], raws=gone["raws"]), "undo": {}})
    # A period he unticked on the card stays as it reads: the removal does not rewrite (or archive, once emptied)
    # what he chose to keep, though the periods above what went are otherwise written again without it.
    for slug in kept:
        await store.rewritten(slug)
    await store.db.execute("UPDATE atlas_removals SET result_json = ?, pages_json = '[]', raws_json = '[]', reason = ? WHERE id = ?",
                           (json.dumps(result), reason if action == "archive" else "", removal_id))
    return await view(store, removal_id)


async def restore_set(store: Any, slugs: Sequence[str], removal_id: str = "") -> list[str]:
    """Undo of an archived set from the journal: every page still archived comes back, and the sources set aside with it."""
    back: list[str] = []
    for slug in slugs:
        node = await store.get_node(str(slug), include_sensitive=True)
        if node is not None and node["archived_at"]:
            await store.restore_node(str(slug), actor="operator")
            back.append(str(slug))
    if removal_id:
        await store.undismiss(f"removal:{removal_id}")
    return back


__all__ = ["ACTIONS", "EXPIRED_SHOWN", "EXPIRES", "MAX_PAGES", "RAW_GROUPS", "RemovalError", "Wanted", "answer", "pending", "propose", "raw_group", "resolve",
           "restore_set", "sources_page", "view"]
