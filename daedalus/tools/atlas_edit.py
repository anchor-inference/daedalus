"""The assistant's edits over many pages at once, its undo, its whole read of a source, and a background pass on demand.

Each of these closed a gap the operator met: asked to remove one mention, the assistant archived eleven whole
pages (``WikiStrike`` strikes the words instead); asked to re-file a category, it changed pages one call at a
time (``WikiBulk``); it could not take back what it had just done (``WikiUndo``), read a long message past its
first six hundred characters (``RawRead``), or run the merge it was asked for (``LifeRun``). Every change here is
one journal entry with its undo, the entry the operator's Journal shows and undoes by the same rule.
"""

from __future__ import annotations

import json
from typing import Any

from protocore.contracts.tools import ToolContext
from protocore.contracts.types import ToolResult
from protocore.tools.decorator import tool

from daedalus.atlas import strike as strikes
from daedalus.atlas.markdown import SENSITIVITY_RANK, VALID_SENSITIVITIES
from daedalus.atlas.model import ROLES
from daedalus.atlas.removal import RemovalError, Wanted, _filter_slugs
from daedalus.atlas.settle import UNDOABLE, UndoRefused
from daedalus.atlas.words import say
from daedalus.security.untrusted import fenced
from daedalus.stores.atlas import AtlasError
from daedalus.tools import search_hint
from daedalus.tools._common import error, ok
from daedalus.tools.atlas import UNAVAILABLE, _manager, _service
from daedalus.tools.atlas_helpers import _turn_words

RAW_PAGE_CHARS = 8_000
"""One page of a source's text; a long one is read on with ``offset``."""
JOB_WAIT_SECONDS = 240.0
"""How long LifeRun waits for its job; past it the job goes on and the journal has the rest."""
LIFE_JOBS = {"settle": "settle", "consolidate": "consolidate", "hygiene": "hygiene", "map": "map_refresh", "episodes": "episodes_day",
             "rollup": "rollup", "profile": "profile_refresh"}
BULK_OPS = ("set_kind", "move", "sensitivity", "add_alias", "remove_alias", "link")
BULK_MOST = 500


async def _said(context: ToolContext) -> str:
    """The operator's own words in this turn; empty when something else started it or it cannot be told."""
    manager = _manager(context)
    try:
        state = await manager.get_state(context.session_id)
        return await _turn_words(manager, state, str(getattr(context, "run_id", "") or "")) if state is not None else ""
    except Exception:  # noqa: BLE001 — not knowing who spoke is treated as "not the operator", the safe side
        return ""


async def _set(service: Any, slugs: list[str] | None, kinds: list[str] | None, role: str | None, period_from: str, period_to: str,
               person: str, import_job: str, text: str) -> list[str]:
    if role is not None and role not in ROLES:
        raise AtlasError(f"role is one of {', '.join(r or 'none' for r in ROLES)}, not {role!r}")
    wanted = Wanted(slugs=[str(s) for s in slugs or []], kinds=[str(k) for k in kinds or []], role=role, period_from=period_from,
                    period_to=period_to, person=person, import_job=import_job, text=text)
    named = list(dict.fromkeys(s.strip() for s in wanted.slugs if s.strip()))
    found = await _filter_slugs(service, wanted) if wanted.filtered() else []
    return list(dict.fromkeys([*named, *found]))


@search_hint("strike remove mention passage line link from pages redact вычеркнуть убрать упоминание строку ссылку из страниц")
@tool(
    name="WikiStrike",
    description=(
        "Remove a mention from pages, keeping the pages; never archive a page to drop a line. match alone lists the lines "
        "holding it; then edits [{slug, old, new}]: old exact from the page, new what stands instead (empty, or the "
        "sentence rewritten). drop_lines=true strikes each line holding match."
    ),
)
async def wiki_strike(context: ToolContext, what: str, match: str = "", edits: list[dict[str, Any]] | None = None, slugs: list[str] | None = None,
                      drop_lines: bool = False) -> ToolResult:
    service = _service(context)
    if service is None:
        return error(context, UNAVAILABLE)
    store = service.store
    try:
        planned: dict[str, list[tuple[str, str]]] = {}
        for item in edits or []:
            if not isinstance(item, dict) or not str(item.get("slug") or "").strip():
                return error(context, "every edit is {slug, old, new}")
            planned.setdefault(str(item["slug"]).strip(), []).append((str(item.get("old") or ""), str(item.get("new") or "")))
        if not planned:
            found = await strikes.find(store, match, slugs=[s for s in slugs or [] if s.strip()])
            if not found:
                return ok(context, f"no live page holds {match.strip()!r}", count=0)
            if not drop_lines:
                listing = "\n".join(f"- [[{p['slug']}]] {p['title']}" + "".join(f"\n  > {line}" for line in p["lines"])
                                    + (f"\n  (+{p['more_lines']} more lines)" if p["more_lines"] else "")
                                    + (f"\n  (a sealed message holds it: {len(p['raws'])})" if p["raws"] else "") for p in found)
                return ok(context, f"{len(found)} page(s) hold it:\n" + fenced(listing, kind="wiki lines", origin="a strike's search",
                                                                                source="the operator's Atlas wiki", quoted_by="a page")
                          + "\nNow call again with edits for all of them in one call (or drop_lines=true).", count=len(found))
            for page in found:
                node = await store.get_node(page["slug"], include_sensitive=True)
                lines = strikes.lines_with(str(node["body_md"]), match) if node else []
                planned[page["slug"]] = [(line + "\n", "") for line in dict.fromkeys(lines)] if lines else []
        pages = await strikes.plan(store, planned, match=match)
    except AtlasError as exc:
        return error(context, str(exc))
    if len(pages) <= strikes.DIRECT_MOST and await _said(context):
        done = await strikes.apply(store, pages, what=what or match, actor="agent", lang=service.language(), key=f"strike:{context.run_id}:{pages[0].slug}")
        await strikes.reembed(service, done["written"])
        return ok(context, f"struck from {done['pages']} page(s)" + (f", {done['messages']} message(s) let go" if done["messages"] else "")
                  + f"; WikiUndo entries=[{done['journal']!r}] takes it back.", journal=done["journal"])
    try:
        made = await strikes.propose(store, pages, what=what or match, session_id=context.session_id or "")
    except AtlasError as exc:
        return error(context, str(exc))
    return ok(context, f"a strike from {len(pages)} page(s) is waiting for the operator's press under your answer (id {made['id']}); "
                       "nothing is changed yet. Say in one line what the card holds.", strike_id=made["id"], pages=len(pages))


@search_hint("bulk retag set kind move under parent link many pages sensitivity alias пачкой сменить вид переместить связать много страниц")
@tool(
    name="WikiBulk",
    description=(
        "One change to a set of pages (slugs and/or filter: kinds, role, period_from/to, person, import_job, text). op: "
        "set_kind, move (value parent), sensitivity, add_alias, remove_alias, link (value target, relation, why)."
    ),
)
async def wiki_bulk(context: ToolContext, op: str, reason: str, value: str = "", slugs: list[str] | None = None, kinds: list[str] | None = None,
                    role: str | None = None, period_from: str = "", period_to: str = "", person: str = "", import_job: str = "", text: str = "",
                    relation: str = "mentions", why: str = "", operator_confirmed: bool = False) -> ToolResult:
    service = _service(context)
    if service is None:
        return error(context, UNAVAILABLE)
    store = service.store
    if op not in BULK_OPS:
        return error(context, f"op is one of {', '.join(BULK_OPS)}, not {op!r}")
    if not reason.strip():
        return error(context, "say why these pages change; the journal shows it")
    try:
        chosen = await _set(service, slugs, kinds, role, period_from, period_to, person, import_job, text)
    except (AtlasError, RemovalError) as exc:
        return error(context, str(exc))
    if not chosen:
        return error(context, "the set is empty: name slugs or a filter that finds pages")
    if len(chosen) > BULK_MOST:
        return error(context, f"{len(chosen)} pages; one call changes at most {BULK_MOST}: narrow it")
    if op == "sensitivity" and value not in VALID_SENSITIVITIES:
        return error(context, f"value is one of {', '.join(VALID_SENSITIVITIES)}")
    if op == "set_kind":
        try:
            value = await store.normalise_word("kind", value, actor="agent")
        except AtlasError as exc:
            return error(context, str(exc))
    if op == "link" and (not why.strip() or await store.get_node(value, include_sensitive=True) is None):
        return error(context, "link takes value = an existing target slug and why, one sentence")
    if op in ("add_alias", "remove_alias") and not value.strip():
        return error(context, "an alias is a word or a name")
    versions: dict[str, int] = {}
    links: list[list[str]] = []
    refused: list[str] = []
    why_text = f"bulk {op}: {reason.strip()}"[:200]
    for slug in chosen:
        node = await store.get_node(slug, include_sensitive=True)
        if node is None:
            refused.append(f"{slug}: no page")
            continue
        try:
            if op == "link":
                if slug != value:
                    await store.link_nodes(slug, value, relation, why.strip(), 0.9)
                    links.append([slug, value, relation])
                continue
            if op == "set_kind":
                if node["kind"] == value:
                    continue
                changed = await store.reshape_node(slug, "set_kind", actor="agent", reason=reason, kind=value)
            elif op == "move":
                if (node.get("parent_slug") or "") == value:
                    continue
                changed = await store.reshape_node(slug, "move", actor="agent", reason=reason, parent=value or None)
            elif op == "sensitivity":
                if node["sensitivity"] == value:
                    continue
                # Lowering lets a page reach the ordinary chats; only the operator's own word does that.
                if SENSITIVITY_RANK[value] < SENSITIVITY_RANK[node["sensitivity"]] and not operator_confirmed:
                    refused.append(f"{slug}: lowering sensitivity needs operator_confirmed=true (he said so in this conversation)")
                    continue
                changed = await store.patch_node(slug, sensitivity=value, reason=why_text, actor="agent")
            else:
                aliases = [a for a in node["aliases"] if a.casefold() != value.strip().casefold()]
                aliases = [*aliases, value.strip()] if op == "add_alias" else aliases
                if aliases == node["aliases"]:
                    continue
                changed = await store.patch_node(slug, aliases=aliases, reason=why_text, actor="agent")
            versions[slug] = int(changed["version"])
        except AtlasError as exc:
            refused.append(f"{slug}: {exc}")
    touched = [*versions, *(link[0] for link in links)]
    if not touched:
        return ok(context, "nothing changed" + ("; refused: " + "; ".join(refused[:10]) if refused else ""), count=0)
    entry = await store.journal_add({"actor": "agent", "action": "changed", "slugs": touched[:200],
                                     "summary": say(service.language(), "journal.changed", what=reason.strip()[:160], pages=len(touched)),
                                     "undo": {"op": "revert", "versions": versions, "links": links}})
    more = f"; refused {len(refused)}: " + "; ".join(refused[:5]) if refused else ""
    return ok(context, f"{op} on {len(touched)} page(s), journal entry {entry}{more}", journal=entry, count=len(touched))


@search_hint("undo take back revert last action journal history отменить вернуть откатить журнал")
@tool(
    name="WikiUndo",
    description=(
        "Take back changes by journal entry: entries (ids), or run (a background run). Without either, lists the recent "
        "entries. Refused when a page changed since."
    ),
)
async def wiki_undo(context: ToolContext, entries: list[str] | None = None, run: str = "") -> ToolResult:
    service = _service(context)
    if service is None:
        return error(context, UNAVAILABLE)
    store = service.store
    if run.strip():
        entries = [e["id"] for e in (await store.journal(run_id=run.strip(), limit=200))["entries"]]
    if not entries:
        recent = (await store.journal(limit=15))["entries"]
        lines = [f"- {e['id']} {e['at'][:16]} {e['actor']} {e['action']}: {e['summary'][:120]}"
                 + (" (undone)" if e["undone_at"] else "" if (e.get("undo") or {}).get("op") in UNDOABLE else " (cannot be undone)") for e in recent]
        return ok(context, "\n".join(lines) or "the journal is empty", count=len(recent))
    done: list[str] = []
    failed: list[str] = []
    for entry_id in entries:
        row = await store.db.fetchone("SELECT undo_json FROM atlas_journal WHERE id = ?", (entry_id,))
        if row is None:
            failed.append(f"{entry_id}: no such entry")
            continue
        if (json.loads(row["undo_json"] or "{}") or {}).get("op") not in UNDOABLE:
            failed.append(f"{entry_id}: cannot be undone")
            continue
        try:
            result = await service.undo_journal(entry_id)
            done.append(f"{entry_id} ({len(result['reverted'])} page(s))")
        except UndoRefused as exc:
            failed.append(f"{entry_id}: {exc} ({len(exc.later)} later change(s))")
        except AtlasError as exc:
            failed.append(f"{entry_id}: {exc}")
    return ok(context, ("undone: " + ", ".join(done) if done else "nothing undone") + ("; not: " + "; ".join(failed) if failed else ""),
              count=len(done))


@search_hint("read source whole raw original message full text прочитать исходник целиком оригинал сообщение полный текст")
@tool(
    name="RawRead",
    description="Read a source whole: raw_id, or slug for the page's original(s). Long text comes in pages; pass offset to go on.",
)
async def raw_read(context: ToolContext, raw_id: str = "", slug: str = "", offset: int = 0) -> ToolResult:
    service = _service(context)
    if service is None:
        return error(context, UNAVAILABLE)
    store = service.store
    if not raw_id.strip() and slug.strip():
        node = await store.get_node(slug.strip(), include_sensitive=True)
        if node is None:
            return error(context, f"no page {slug!r}")
        refs = list(node["raw_refs"])
        if node["role"] == "episode":
            refs += [str(i["raw_id"]) for i in await store.episode_items(node["slug"], include_sensitive=True)]
        refs = list(dict.fromkeys(refs))
        if len(refs) != 1:
            listing = "\n".join(f"- {r}" for r in refs[:60]) or "- none"
            return ok(context, f"[[{slug}]] rests on {len(refs)} source(s); read one by raw_id:\n{listing}", count=len(refs))
        raw_id = refs[0]
    raw = await store.get_raw_item(raw_id.strip(), include_sensitive=True)
    if raw is None:
        return error(context, f"no source {raw_id!r}")
    shielded = await store.get_raw_item(raw.id, include_sensitive=False) is None
    text = raw.extracted_text or ""
    start = max(0, int(offset))
    part = text[start:start + RAW_PAGE_CHARS]
    rest = len(text) - start - len(part)
    head = (f"{raw.id} {raw.path} ({raw.source_kind}, {raw.mime}, {len(text)} characters)" + (" · sensitive: stays in Atlas" if shielded else ""))
    more = f"\n… {rest} more characters: offset={start + len(part)}" if rest > 0 else ""
    body = part or ("(not read yet: MediaAnalyze reads it)" if not text else "(past the end)")
    return ok(context, head + "\n" + fenced(body, kind="outside text", origin=f"raw item {raw.id}", source="a source the operator kept",
                                         quoted_by="a page") + more, raw_id=raw.id, chars=len(text))


@search_hint("run background pass now merge consolidate settle hygiene map episodes rollup profile пройтись объединить разобрать сейчас")
@tool(
    name="LifeRun",
    description=(
        "Run one background pass now when he asks: job settle, consolidate, hygiene, map, episodes, rollup or profile. "
        "Spends from Atlas's caps."
    ),
)
async def life_run(context: ToolContext, job: str) -> ToolResult:
    service = _service(context)
    if service is None:
        return error(context, UNAVAILABLE)
    name = LIFE_JOBS.get(job.strip().lower())
    if name is None:
        return error(context, f"job is one of {', '.join(LIFE_JOBS)}, not {job!r}")
    try:
        run_id, result = await service.life.run_job(name, wait=JOB_WAIT_SECONDS)
    except ValueError as exc:
        return error(context, str(exc))
    if result is None:
        return ok(context, f"{job} is still running (run {run_id}); its journal will say what it did", run_id=run_id)
    entries = (await service.store.journal(run_id=run_id, limit=20))["entries"]
    lines = "\n".join(f"- {e['id']} {e['summary'][:160]}" for e in entries)
    return ok(context, f"{job}: {result.status} — {result.summary}" + (f"\n{lines}" if lines else ""), run_id=run_id, status=result.status)


ATLAS_EDIT_TOOLS = [wiki_strike, wiki_bulk, wiki_undo, raw_read, life_run]

__all__ = ["ATLAS_EDIT_TOOLS", "LIFE_JOBS"]
