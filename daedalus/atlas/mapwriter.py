"""The assistant's own map of its memory: ``overview`` (where things are) and ``filing`` (how it files them).

Both are written from the data by code, not by a model: the counts, the hubs, the clusters, the sources
and how far each import got, the kinds and relations in use. A model paraphrasing those numbers would
cost money every night and could get them wrong; the numbers themselves are what the assistant needs to
find its way. The pages are rewritten in place, each time with a revision, but only between the markers
of the generated part: whatever the operator wrote around them on either page stays as he wrote it.

The operator's ``schema.md`` stays his and wins wherever it and the ``filing`` page differ; the filing page
says so in its first line.

They are refreshed only when at least :data:`CHANGED_PAGES` pages changed since the last refresh, so a
quiet night leaves them alone.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from daedalus.atlas.model import JobResult, RunContext

SEEN_KEY = "atlas.life.map_seen"
"""The newest revision time the maps were written from."""
CHANGED_PAGES = 10
START = "<!-- atlas:generated -->"
END = "<!-- /atlas:generated -->"
HUBS = 12

OVERVIEW_TITLE = "Overview"
FILING_TITLE = "How I file things"


def spliced(body: str, generated: str) -> str:
    """``body`` with its generated part replaced by ``generated``; the operator's text around it untouched.
    With no markers (a new page, or the operator removed them) the generated part goes at the end."""
    block = f"{START}\n{generated.strip()}\n{END}"
    if START in body and END in body and body.index(START) < body.index(END):
        before, rest = body.split(START, 1)
        after = rest.split(END, 1)[1]
        return f"{before}{block}{after}"
    return f"{body.rstrip()}\n\n{block}\n" if body.strip() else f"{block}\n"


async def _overview(store: Any) -> str:
    db = store.db
    kinds = await db.fetchall("SELECT kind, count(*) n FROM atlas_nodes WHERE deleted_at IS NULL AND role = '' AND archived_at IS NULL"
                              " GROUP BY kind ORDER BY n DESC")
    roles = await db.fetchall("SELECT role, count(*) n FROM atlas_nodes WHERE deleted_at IS NULL AND role != '' GROUP BY role")
    levels = await db.fetchall("SELECT level, count(DISTINCT episode_slug) n, min(r.occurred_at) first, max(r.occurred_at) last"
                               " FROM atlas_episode_items i JOIN atlas_raw_items r ON r.id = i.raw_id GROUP BY level")
    hubs = await db.fetchall(
        "SELECT n.slug, n.title, n.kind, count(*) degree FROM atlas_nodes n JOIN atlas_edges e ON e.from_slug = n.slug OR e.to_slug = n.slug"
        " WHERE n.deleted_at IS NULL AND n.role = '' AND n.archived_at IS NULL AND n.sensitivity != 'sensitive'"
        " GROUP BY n.slug ORDER BY degree DESC, n.updated_at DESC LIMIT ?", (HUBS,))
    clusters = await db.fetchall("SELECT name, node_count size FROM atlas_clusters ORDER BY node_count DESC LIMIT 10")
    sources = await db.fetchall("SELECT source_kind, count(*) n, min(occurred_at) first, max(occurred_at) last FROM atlas_raw_items"
                                " GROUP BY source_kind ORDER BY n DESC")
    jobs = await store.list_import_jobs(limit=10)
    lines = [f"Written {datetime.now(UTC).date().isoformat()} from the wiki itself.", "", "## What is here"]
    lines += [f"- {r['n']} {r['kind']} pages" for r in kinds] or ["- no pages yet"]
    lines += [f"- {r['n']} {r['role']} pages" for r in roles if r["role"] != "episode"]
    lines += ["", "## The chronicle"]
    lines += [f"- {r['n']} {r['level']} episodes, {str(r['first'] or '')[:10]} to {str(r['last'] or '')[:10]}" for r in levels] or ["- no episodes yet"]
    lines += ["", "## Hubs (most linked)"]
    lines += [f"- [[{r['slug']}]] ({r['kind']}, {r['degree']} links)" for r in hubs] or ["- no links yet"]
    if clusters:
        lines += ["", "## Clusters"] + [f"- {r['name']} ({r['size']} pages)" for r in clusters]
    lines += ["", "## Sources"]
    lines += [f"- {r['source_kind']}: {r['n']} items, {str(r['first'] or '')[:10]} to {str(r['last'] or '')[:10]}" for r in sources] or ["- nothing yet"]
    for job in jobs:
        title = job["chat_title"] or job["chat_id"]
        lines.append(f"- Telegram import of {title}: {job['status']}, {job['processed_count']} messages read up to message {job['last_message_id']}")
    return "\n".join(lines)


async def _filing(store: Any) -> str:
    words = await store.vocabulary()
    counts = {str(r["kind"]): int(r["n"]) for r in await store.db.fetchall(
        "SELECT kind, count(*) n FROM atlas_nodes WHERE deleted_at IS NULL GROUP BY kind")}
    relations = {str(r["relation"]): int(r["n"]) for r in await store.db.fetchall("SELECT relation, count(*) n FROM atlas_edges GROUP BY relation")}
    kinds = sorted((w for w in words if w["axis"] == "kind" and not w.get("canonical")), key=lambda w: -counts.get(w["word"], 0))
    links = sorted((w for w in words if w["axis"] == "relation" and not w.get("canonical")), key=lambda w: -relations.get(w["word"], 0))
    synonyms = [w for w in words if w.get("canonical")]
    lines = ["The operator's schema.md is his and wins wherever it and this page differ.", "",
             "## Episodes and pages",
             "- An episode says what was: a day, week, month or quarter sealed over its raw items, with their exact words quoted.",
             "- A page says what is: a person, a project, a decision, a topic. A fact goes to a page only if it is about one and still holds.",
             "- A passing thought goes only to its day's episode; what repeats is lifted into a page later.",
             "- A week's episode is the parent of its days, a month's of its weeks; the profile's pages are children of [[you]].",
             "", "## Kinds in use"]
    lines += [f"- {w['word']} ({w.get('label_en') or w['word']}): {counts.get(w['word'], 0)}" + (" · new" if w.get("status") == "new" else "") for w in kinds]
    lines += ["", "## Relations in use"]
    lines += [f"- {w['word']} ({w.get('label_en') or w['word']}): {relations.get(w['word'], 0)}" for w in links]
    if synonyms:
        lines += ["", "## Words folded into others"] + [f"- {w['word']} → {w['canonical']}" for w in synonyms[:60]]
    lines += ["", "## Naming", "- A page is titled by what it is about, in the language of its material; never by a file name.",
              "- Two people who share a first name are two pages until something proves them one."]
    return "\n".join(lines)


async def _write(store: Any, role: str, title: str, generated: str, run_id: str) -> tuple[str, bool]:
    row = await store.db.fetchone("SELECT slug FROM atlas_nodes WHERE role = ? AND deleted_at IS NULL ORDER BY created_at LIMIT 1", (role,))
    if row is None:
        node = await store.create_node(title=title, kind="concept", body_md=spliced("", generated), summary=title, role=role, actor="agent",
                                       reason="the assistant's map, written first", run_id=run_id)
        return str(node["slug"]), True
    node = await store.get_node(str(row["slug"]), include_sensitive=True)
    body = spliced(node["body_md"], generated)
    if body == node["body_md"]:
        return node["slug"], False
    await store.patch_node(node["slug"], body_md=body, actor="agent", reason="the map refreshed", expected_version=node["version"], run_id=run_id)
    return node["slug"], True


async def refresh(ctx: RunContext) -> JobResult:
    """Rewrite both maps when enough has changed since the last time (or they do not exist yet)."""
    store = ctx.service.store
    seen = str(await store.kv_get(SEEN_KEY) or "")
    row = await store.db.fetchone(
        "SELECT count(DISTINCT r.node_slug) n, max(r.created_at) last FROM atlas_revisions r JOIN atlas_nodes n ON n.slug = r.node_slug"
        " WHERE r.created_at > ? AND n.role NOT IN ('overview', 'filing')", (seen,))
    changed, last = (int(row["n"]), row["last"]) if row is not None else (0, None)
    have = await store.db.fetchone("SELECT count(*) n FROM atlas_nodes WHERE role IN ('overview', 'filing') AND deleted_at IS NULL")
    pages = await store.db.fetchone("SELECT count(*) n FROM atlas_nodes WHERE role = '' AND deleted_at IS NULL")
    missing = int(have["n"] if have is not None else 0) < 2 and int(pages["n"] if pages is not None else 0) > 0
    if changed < CHANGED_PAGES and not missing:
        return JobResult(status="idle", summary=f"{changed} pages changed since the maps were written")
    written = []
    for role, title, build in (("overview", OVERVIEW_TITLE, _overview), ("filing", FILING_TITLE, _filing)):
        slug, did = await _write(store, role, title, await build(store), ctx.run_id)
        if did:
            written.append(slug)
    if last:
        await store.kv_set(SEEN_KEY, str(last))
    if not written:
        return JobResult(status="idle", summary="the maps already say this")
    return JobResult(status="done", summary=f"{changed} pages changed; maps rewritten",
                     journal=[{"actor": "agent", "action": "map", "summary": "rewrote the overview and the filing page", "slugs": written, "undo": {}}])


__all__ = ["CHANGED_PAGES", "END", "START", "refresh", "spliced"]
