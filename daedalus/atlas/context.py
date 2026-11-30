"""What is always in the Atlas assistant's context, and what it is told again when that changes.

The block rides in the turn context of the session's first run, never in the system prompt, so the cached
prefix stays the same bytes; later turns carry only the sections whose hash moved, each resent whole, the way
:mod:`daedalus.memory.render` sends the memory block. Each section has its own budget and is cut from the bottom
of its own lines, never into another section, so a long schema never pushes the agenda out.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from protocore.contracts.runtime_constants import LoopConstants
from protocore.runtime.token_counting import estimate_tokens

from daedalus.atlas.model import ContextBlock, NodeFilter
from daedalus.atlas.prompts import read_schema

BUDGETS: dict[str, int] = {"state": 80, "overview": 1200, "filing": 600, "schema": 3000, "profile": 800, "agenda": 400, "threads": 400}
"""Tokens per section, in the order the sections are sent."""
HARD_CAP_TOKENS = 7000
_RC = LoopConstants()
"""The core's per-script ratios (the estimate the loop itself plans the context window with)."""
FULL_OPEN = "<atlas-context>"
"""Wraps the whole block, so a turn can tell whether the history still holds one (a compaction removes it)."""


def tokens_of(text: str) -> int:
    """The core's estimate of what ``text`` costs, each script at its own ratio. A flat three characters a token
    let a Russian section run past its budget: Cyrillic is about two and a half characters a token."""
    return estimate_tokens(text, _RC)


def _cut(text: str, tokens: int) -> str:
    """The text's leading lines that fit ``tokens``; a cut says so, so the model knows there is more to read."""
    if tokens_of(text) <= tokens:
        return text
    tail = "\n… (cut here; WikiRead has the rest)"
    room = tokens - tokens_of(tail)
    kept: list[str] = []
    used = 0
    for line in text.splitlines():
        cost = tokens_of(line + "\n")
        if used + cost > room:
            break
        kept.append(line)
        used += cost
    return "\n".join(kept) + tail


def _titled(title: str, body: str) -> str:
    return f"{title}\n{body}" if body else ""


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def _page(store: Any, role: str) -> dict[str, Any] | None:
    row = await store.db.fetchone(
        "SELECT slug FROM atlas_nodes WHERE role = ? AND deleted_at IS NULL AND archived_at IS NULL ORDER BY parent_slug IS NOT NULL, created_at LIMIT 1",
        (role,))
    return await store.get_node(str(row["slug"]), include_sensitive=True) if row is not None else None


async def _state(service: Any, now: datetime) -> str:
    store = service.store
    row = await store.db.fetchone(
        """SELECT count(*) AS pages, sum(role = 'episode') AS episodes, sum(kind = 'person') AS people, sum(settled = 0) AS unsettled
           FROM atlas_nodes WHERE deleted_at IS NULL AND archived_at IS NULL""")
    drops = await store.drop_counts()
    compiling = drops.get("queued", 0) + drops.get("processing", 0)
    lines = [f"{row['pages'] or 0} pages ({row['episodes'] or 0} episodes, {row['people'] or 0} people), "
             f"{row['unsettled'] or 0} filed in doubt, {compiling} drops being filed."]
    for job in await store.list_import_jobs(status="running", limit=3):
        lines.append(f"Import of {job['chat_title'] or job['source_kind']}: {job['processed_count']} of {job['total_estimated'] or '?'}.")
    config = service.config
    day = now.astimezone(UTC).date().isoformat()
    compile_spend = await store.db.fetchone(
        "SELECT coalesce(sum(cost_usd), 0) AS c FROM usage_events WHERE purpose LIKE 'atlas.%' AND purpose NOT LIKE 'atlas.life%' AND at >= ?", (day,))
    life_spend = await store.db.fetchone(
        "SELECT coalesce(sum(cost_usd), 0) AS c FROM usage_events WHERE purpose LIKE 'atlas.life%' AND at >= ?", ((now - timedelta(hours=24)).isoformat(),))
    # Rounded to cents: a section resent for every tenth of a cent would cost more than it says.
    lines.append(f"Spent today: compiling ${float(compile_spend['c']):.2f} of ${config.usd_per_day:.2f}; "
                 f"background ${float(life_spend['c']):.2f} of ${config.life_usd_per_day:.2f} (24 h).")
    return "\n".join(lines)


async def _filing(service: Any) -> str:
    page = await _page(service.store, "filing")
    words = await service.store.vocabulary()
    kinds = ", ".join(f"{w['word']} {w['count']}" for w in words if w["axis"] == "kind" and w["canonical"] is None and w["count"])
    relations = ", ".join(f"{w['word']} {w['count']}" for w in words if w["axis"] == "relation" and w["canonical"] is None and w["count"])
    vocabulary = f"Kinds in use: {kinds or 'none yet'}.\nRelations in use: {relations or 'none yet'}."
    return f"{page['body_md'].strip()}\n\n{vocabulary}" if page is not None and page["body_md"].strip() else vocabulary


async def _profile(service: Any) -> str:
    store = service.store
    root = await _page(store, "profile")
    lines: list[str] = []
    if root is not None:
        lead = root["body_md"].split("\n## ", 1)[0].strip()
        if lead:
            lines.append(lead)
        for child in (await store.list_nodes_filtered(NodeFilter(parent=root["slug"], include_sensitive=True), limit=20))["items"]:
            if child["kind"] == "wishes" and child["body_md"].strip():
                lines.append(f"Standing wishes:\n{child['body_md'].strip()}")
    people = (await store.people(include_sensitive=True))[:12]
    if people:
        lines.append("People: " + "; ".join(f"[[{p['slug']}]] {p['title']}" + (f" — {p['summary']}" if p["summary"] else "") for p in people))
    projects = await store.db.fetchall(
        "SELECT slug, title, summary FROM atlas_nodes WHERE kind = 'project' AND deleted_at IS NULL AND archived_at IS NULL "
        "ORDER BY updated_at DESC LIMIT 8")
    if projects:
        lines.append("Projects: " + "; ".join(f"[[{r['slug']}]] {r['title']}" + (f" — {r['summary']}" if r["summary"] else "") for r in projects))
    return "\n".join(lines)


async def _agenda(service: Any, now: datetime) -> str:
    store = service.store
    start = now.date().isoformat()
    end = (now.date() + timedelta(days=7)).isoformat()
    lines = [f"- {d['on']} [[{d['node_slug']}]] {d['what'] or d['title']}" + (" (every year)" if d["yearly"] else "")
             for d in await store.dates_between(start, end, include_sensitive=True)]
    events = await store.db.fetchall(
        "SELECT title, start_at FROM calendar_events WHERE dirty != 'delete' AND substr(start_at, 1, 10) BETWEEN ? AND ? ORDER BY start_at LIMIT 12",
        (start, end))
    lines += [f"- {str(r['start_at'])[:16].replace('T', ' ')} calendar: {r['title']}" for r in events]
    tasks = await store.db.fetchall(
        "SELECT title, due_date FROM planner_tasks WHERE done_at IS NULL AND due_date IS NOT NULL AND due_date <= ? ORDER BY due_date LIMIT 12", (end,))
    lines += [f"- {r['due_date']} to do: {r['title']}" for r in tasks]
    reminders = await store.db.fetchall(
        """SELECT r.trigger_value, n.slug, n.title FROM atlas_reminders r JOIN atlas_nodes n ON n.slug = r.node_slug
           WHERE r.status = 'active' AND r.trigger_kind = 'date' AND substr(r.trigger_value, 1, 10) <= ? ORDER BY r.trigger_value LIMIT 12""",
        (end,))
    lines += [f"- {str(r['trigger_value'])[:16].replace('T', ' ')} remind: [[{r['slug']}]] {r['title']}" for r in reminders]
    return "\n".join(sorted(lines)) if lines else "Nothing dated in the next 7 days."


async def _threads(service: Any) -> str:
    store = service.store
    rows = await store.db.fetchall(
        """SELECT slug, title, json_extract(frontmatter_json, '$.thread.what') AS what FROM atlas_nodes
           WHERE deleted_at IS NULL AND archived_at IS NULL AND json_extract(frontmatter_json, '$.thread.open') = 1
           ORDER BY updated_at ASC LIMIT 8""")
    lines = [f"- open: [[{r['slug']}]] {r['what'] or r['title']}" for r in rows]
    nudges = await store.db.fetchall("SELECT title FROM atlas_nudges WHERE status = 'shown' ORDER BY shown_at DESC LIMIT 5")
    lines += [f"- suggested, not answered yet: {r['title']}" for r in nudges]
    last = await store.db.fetchone(
        "SELECT job, summary, finished_at FROM atlas_runs WHERE status = 'done' AND summary != '' ORDER BY finished_at DESC LIMIT 1")
    if last is not None:
        lines.append(f"- last background run ({last['job']}, {str(last['finished_at'])[:16].replace('T', ' ')}): {last['summary']}")
    return "\n".join(lines)


async def assistant_context(service: Any, *, now: datetime) -> ContextBlock:
    """Every section, each within its budget and the whole under the hard cap. Read at the start of each turn,
    so an edit of ``schema.md`` in Obsidian reaches the next answer as a changed section."""
    overview = await _page(service.store, "overview")
    raw = {
        "state": await _state(service, now),
        "overview": overview["body_md"].strip() if overview is not None else "",
        "filing": await _filing(service),
        "schema": _titled("The operator's schema.md; it wins over filing where they differ:",
                          (await asyncio.to_thread(read_schema, service.vault_dir)).strip()),
        "profile": await _profile(service),
        "agenda": await _agenda(service, now),
        "threads": await _threads(service),
    }
    sections: dict[str, str] = {}
    spent = 0
    for name, budget in BUDGETS.items():
        text = _cut(raw[name], min(budget, max(0, HARD_CAP_TOKENS - spent)))
        if text:
            sections[name] = text
            spent += tokens_of(text)
    return ContextBlock(sections)


def delta(told: Mapping[str, str], current: ContextBlock) -> tuple[str, dict[str, str]]:
    """What to send this turn given what was ``told`` (section to hash), and the hashes to record after it.

    Nothing told: the whole block. Otherwise only the sections whose hash moved, each whole under a line saying
    it changed; a section that went empty is said to be empty. Unchanged sections cost nothing."""
    hashes = {name: _hash(body) for name, body in current.sections.items()}
    if not told:
        return f"{FULL_OPEN}\n{current.text()}\n</atlas-context>", hashes
    parts = []
    for name, body in current.sections.items():
        if told.get(name) != hashes[name]:
            parts.append(f"- Atlas changed since you were last told: {name}\n<atlas-{name}>\n{body}\n</atlas-{name}>")
    for name in told:
        if name not in hashes:
            parts.append(f"- Atlas changed since you were last told: {name} is now empty")
    return "\n".join(parts), hashes


__all__ = ["BUDGETS", "FULL_OPEN", "HARD_CAP_TOKENS", "assistant_context", "delta", "tokens_of"]
