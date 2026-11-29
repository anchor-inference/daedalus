"""The background life's own jobs, registered on :class:`daedalus.atlas.life.Life` by name.

Each job takes a :class:`RunContext` and answers a :class:`JobResult`; it asks the context's budget before
every model call and books the call under its own purpose, so the page can say what each kind of work
cost today. The suggestions and the brief register their jobs from their own module; this one never
imports theirs.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from daedalus.atlas import budget as life_budget
from daedalus.atlas import episodes, mapwriter, profile
from daedalus.atlas.life import IMPORTS_KEY, Life
from daedalus.atlas.model import JobResult, RunContext
from daedalus.atlas.words import say, waiting

logger = logging.getLogger(__name__)

CHUNK = 50
"""Groups one settle chunk judges; a consolidation runs chunk after chunk until nothing is left or the cap holds."""
CHUNKS_PER_RUN = 40


async def hygiene(ctx: RunContext) -> JobResult:
    """The nightly hygiene as it always ran (checks, vectors, clusters, unread drops read again, moot questions
    closed): code and the local encoder only, no model call."""
    summary = await ctx.service.hygiene(ctx.now)
    # The counts behind it stay in the log; the operator reads one sentence, never the statistics line it was.
    logger.info("atlas hygiene: %s", {k: v for k, v in summary.items() if isinstance(v, int | float | str)})
    return JobResult(status="done", summary=say(ctx.lang, "hygiene", issues=int(summary.get("created") or 0), clusters=int(summary.get("clusters") or 0)))


async def episodes_day(ctx: RunContext) -> JobResult:
    return await episodes.write_days(ctx)


async def rollup(ctx: RunContext) -> JobResult:
    return await episodes.rollup(ctx)


async def settle(ctx: RunContext) -> JobResult:
    """Addresses nobody read looked up first (link-only pages and pages filed in doubt, within the pass's own cap),
    then the pages filed in doubt judged again: only those changed since their stamp. Before, only the Sources
    button looked pages up, so a link-only page stayed a bare address until the operator found that button."""
    looked = await ctx.service.enrich_in_background(ctx.budget)
    report: dict[str, Any] = {}
    entries = await ctx.service.settle(run_id=ctx.run_id, budget=ctx.budget, report=report)
    cut: dict[str, Any] = {}
    splits = await ctx.service.split_oversized(run_id=ctx.run_id, budget=ctx.budget, report=cut)
    report = {**report, "calls": int(report.get("calls") or 0) + looked["calls"] + int(cut.get("calls") or 0),
              "stopped": bool(report.get("stopped") or looked["stopped"] or cut.get("stopped"))}
    prefix = [say(ctx.lang, "settle.looked", n=looked["patched"])] if looked["patched"] else []
    prefix += [say(ctx.lang, "settle.split", n=len(splits))] if splits else []
    return _settled([*entries, *splits], report, ctx, prefix)


def _settled(entries: list[dict[str, Any]], report: Mapping[str, Any], ctx: RunContext, prefix: Sequence[str] = ()) -> JobResult:
    if report.get("stopped"):
        return JobResult(status="capped", summary="; ".join([*prefix, say(ctx.lang, "settle.capped", n=len(entries), why=waiting(ctx.lang, ctx.budget.refused))]))
    if not report.get("calls"):
        return JobResult(status="idle", summary="; ".join([*prefix, say(ctx.lang, "run.idle")]) if prefix else say(ctx.lang, "run.idle"))
    merged = sum(1 for e in entries if e.get("action") == "merged")
    linked = sum(1 for e in entries if e.get("action") == "marked_same")
    return JobResult(status="done", summary="; ".join([*prefix, say(ctx.lang, "settle.done", merged=merged, linked=linked)]))


async def consolidate(ctx: RunContext) -> JobResult:
    """After an import: its pages settled in chunks of :data:`CHUNK` groups until nothing is left or the cap holds.
    Each chunk stamps the pages it took in, so a restart or the next wake resumes after the last chunk."""
    service = ctx.service
    state: dict[str, str] = dict(await service.store.kv_get(IMPORTS_KEY) or {})
    pending = [j for j in await service.finished_imports() if state.get(j) not in ("consolidated", "done")]
    if not pending:
        return JobResult(status="idle", summary=say(ctx.lang, "run.idle"))
    total: list[dict[str, Any]] = []
    calls = 0
    for job in pending:
        for _ in range(CHUNKS_PER_RUN):
            report: dict[str, Any] = {}
            entries = await service.settle(job=job, limit=CHUNK, run_id=ctx.run_id, budget=ctx.budget, report=report)
            total += entries
            calls += int(report.get("calls") or 0)
            if report.get("stopped"):
                state[job] = "tried"
                await service.store.kv_set(IMPORTS_KEY, state)
                return JobResult(status="capped", summary=say(ctx.lang, "consolidate.capped", n=len(total), why=waiting(ctx.lang, ctx.budget.refused)))
            if not report.get("groups"):
                break
        state[job] = "consolidated"
        await service.store.kv_set(IMPORTS_KEY, state)
    merged = sum(1 for e in total if e.get("action") == "merged")
    status = "done" if calls else "idle"
    return JobResult(status=status, summary=say(ctx.lang, "consolidate.done", n=len(pending), merged=merged, linked=len(total) - merged))


async def digest(ctx: RunContext) -> JobResult:
    """What each consolidated import became, as one journal entry the operator reads: messages, day episodes,
    pages, merges. Counted by code from the drops and the journal; no model call."""
    service = ctx.service
    state: dict[str, str] = dict(await service.store.kv_get(IMPORTS_KEY) or {})
    ready = [j for j, s in state.items() if s == "consolidated"]
    if not ready:
        return JobResult(status="idle", summary=say(ctx.lang, "run.idle"))
    journal = []
    for job in ready:
        counts = await service.import_digest(job)
        journal.append({"actor": "agent", "action": "digest", "summary": say(ctx.lang, "journal.digest", title=counts["title"], messages=counts["messages"],
                                                                               episodes=len(counts["episodes"]), pages=len(counts["pages"])),
                        "slugs": counts["episodes"][:40],
                        "undo": {}})
        state[job] = "done"
    await service.store.kv_set(IMPORTS_KEY, state)
    return JobResult(status="done", summary=say(ctx.lang, "digest.done", n=len(ready)), journal=journal)


VOCABULARY_PROMPT = """You keep the wiki's vocabulary of page kinds and link relations. New words were used since the last look.
For each, answer whether to keep it or fold it into an existing word as a synonym. One JSON object and nothing else:
{"words": [{"axis": "kind | relation", "word": "<new word>", "action": "keep | fold", "into": "<existing word when folding>",
            "label_ru": "...", "label_en": "...", "why": "one sentence"}]}
Fold only when the new word means the same as an existing one; a narrower or different word is kept."""


async def vocabulary_review(ctx: RunContext) -> JobResult:
    """The words the compiler introduced (``status='new'``) kept or folded into an existing word, pages of a
    folded kind re-labelled through the store with a revision each. Nothing new, no call."""
    store = ctx.service.store
    words = [w for w in await store.vocabulary() if w.get("status") == "new"]
    if not words:
        return JobResult(status="idle", summary=say(ctx.lang, "run.idle"))
    ask = ctx.service.background_ask()
    known = [{"axis": w["axis"], "word": w["word"], "label_en": w.get("label_en")} for w in await store.vocabulary() if w.get("status") != "new"]
    material = {"new": [{"axis": w["axis"], "word": w["word"], "label_en": w.get("label_en"), "label_ru": w.get("label_ru"),
                         "description": w.get("description")} for w in words[:40]], "existing": known[:120]}
    with ctx.budget.booked(life_budget.PURPOSE_VOCABULARY):
        if ask is None or not await ctx.budget.allow(life_budget.PURPOSE_VOCABULARY, episodes.estimate_usd(ctx.budget.model(), len(json.dumps(material)))):
            return JobResult(status="capped", summary=say(ctx.lang, "vocabulary.capped", n=len(words), why=waiting(ctx.lang, ctx.budget.refused or "no model")))
        answer = await ask([{"role": "system", "content": VOCABULARY_PROMPT}, {"role": "user", "content": json.dumps(material, ensure_ascii=False)}])
    try:
        data = json.JSONDecoder().raw_decode(answer[answer.find("{"):])[0] if "{" in answer else {}
    except json.JSONDecodeError:
        data = {}
    existing = {(w["axis"], w["word"]) for w in known}
    journal, folded = [], 0
    for item in data.get("words") or []:
        if not isinstance(item, Mapping):
            continue
        axis, word, action = str(item.get("axis") or ""), str(item.get("word") or ""), str(item.get("action") or "")
        new = next((w for w in words if w["axis"] == axis and w["word"] == word), None)
        if new is None:
            continue
        into = str(item.get("into") or "")
        labels = {"label_ru": str(item.get("label_ru") or new.get("label_ru") or word), "label_en": str(item.get("label_en") or new.get("label_en") or word)}
        if action == "fold" and (axis, into) in existing:
            await store.put_word(axis, word, canonical=into, actor="agent", **labels)
            slugs = []
            if axis == "kind":
                found = await store.list_nodes_filtered(_kind_filter(word), limit=500)
                for node in found.get("nodes") or found.get("items") or []:
                    await store.reshape_node(node["slug"], "set_kind", actor="agent", reason=f"the word {word} folded into {into}",
                                             run_id=ctx.run_id, kind=into)
                    slugs.append(node["slug"])
            folded += 1
            journal.append({"actor": "agent", "action": "vocabulary", "summary": say(ctx.lang, "journal.vocabulary", word=word, into=into)[:500],
                            "slugs": slugs, "undo": {}})
        elif action == "keep":
            await store.put_word(axis, word, actor="agent", **labels)
    return JobResult(status="done", summary=say(ctx.lang, "vocabulary.done", n=len(words), folded=folded), journal=journal)


def _kind_filter(word: str) -> Any:
    from daedalus.atlas.model import NodeFilter  # Lazy: kept beside its one use

    return NodeFilter(kinds=[word], include_sensitive=True)


async def map_refresh(ctx: RunContext) -> JobResult:
    return await mapwriter.refresh(ctx)


async def profile_refresh(ctx: RunContext) -> JobResult:
    return await profile.refresh(ctx)


def register_jobs(life: Life) -> None:
    """The background life's own jobs; the suggestions and the brief add theirs beside them."""
    life.register("hygiene", needs_model=False, run=hygiene)
    life.register("episodes_day", needs_model=True, run=episodes_day)
    life.register("settle", needs_model=True, run=settle)
    life.register("consolidate", needs_model=True, run=consolidate)
    life.register("rollup", needs_model=True, run=rollup)
    life.register("digest", needs_model=False, run=digest)
    life.register("vocabulary_review", needs_model=True, run=vocabulary_review)
    life.register("map_refresh", needs_model=False, run=map_refresh)
    life.register("profile_refresh", needs_model=True, run=profile_refresh)


__all__ = ["CHUNK", "register_jobs"]
