"""Exact counts over the wiki and its originals, for the assistant's "how many …" questions.

Asked how many of the operator's own notes and how many screenshots an import had brought, the assistant
counted by hand: two hundred raw messages read twice, six chronicle windows, seven pages read whole and
twenty-seven searches, nine of which found nothing because a search wants every word of a query in one
page. A count is a query, and the store already filters pages the way the assistant thinks of them; this
tool groups what the filter matches and says the numbers, with a few examples of each group to check
the count against.
"""

from __future__ import annotations

from typing import Any

from protocore.contracts.tools import ToolContext
from protocore.contracts.types import ToolResult
from protocore.tools.decorator import tool

from daedalus.stores.atlas import AtlasError
from daedalus.tools import search_hint
from daedalus.tools._common import error, ok
from daedalus.tools.atlas import UNAVAILABLE, _filter, _service

PAGE_GROUPS = {
    "kind": "n.kind",
    "role": "coalesce(nullif(n.role, ''), 'page')",
    "month": "coalesce(substr(n.occurred_from, 1, 7), 'undated')",
    "sensitivity": "n.sensitivity",
    "settled": "CASE n.settled WHEN 1 THEN 'settled' ELSE 'in doubt' END",
    "parent": "coalesce(n.parent_slug, '(none)')",
}
RAW_GROUPS = {
    "source": "r.source_kind",
    "form": ("CASE WHEN r.mime LIKE 'image/%' THEN 'picture' WHEN r.mime LIKE 'audio/%' OR r.mime LIKE 'video/%' THEN 'recording or video'"
             " WHEN r.mime = 'text/uri-list' THEN 'link' WHEN r.mime LIKE 'text/%' THEN 'text' ELSE 'file' END"),
    "month": "coalesce(substr(coalesce(r.occurred_at, r.created_at), 1, 7), 'undated')",
    "status": "r.status",
}
EXAMPLES = 3
WORDS_MAX = 8


def _any_of(column: str, terms: list[str]) -> tuple[str, list[str]]:
    """``column`` holds any of ``terms``, in any of the three cases a word is written in. SQLite's ``lower``
    and ``LIKE`` fold ASCII only, so "Паспорт" never matched "паспорт": the spellings are listed instead."""
    spellings = list(dict.fromkeys(form for term in terms for form in (term.lower(), term.capitalize(), term.upper())))
    return "(" + " OR ".join(f"{column} LIKE ?" for _ in spellings) + ")", [f"%{form}%" for form in spellings]


@search_hint("count how many number total group by statistics aggregate сколько посчитать количество всего статистика сгруппировать")
@tool(
    name="WikiCount",
    description=(
        "Count exactly instead of searching and adding up. of='pages' counts live pages, grouped by kind, role, month (when "
        "it happened), sensitivity, settled or parent; the filters are WikiSearch's (kinds, role, period_from/period_to, "
        "person, episode, import_job, settled, archived=true for the archive). of='raws' counts the originals in raw/, "
        "grouped by source (tg, web, file, voice, drop), form (picture, text, link, file, recording), month or status, "
        "within period_from/period_to and source. words narrows either to items whose text holds ANY of the given words "
        "(page title, aliases, summary and body; a raw's text as read). Each group comes with a few examples to check against."
    ),
)
async def wiki_count(context: ToolContext, of: str = "pages", by: str = "kind", words: list[str] | None = None, kinds: list[str] | None = None,
                     role: str | None = None, period_from: str = "", period_to: str = "", person: str = "", episode: str = "",
                     import_job: str = "", settled: bool | None = None, archived: bool = False, source: str = "") -> ToolResult:
    service = _service(context)
    if service is None:
        return error(context, UNAVAILABLE)
    terms = [w.strip().casefold() for w in (words or []) if w and w.strip()][:WORDS_MAX]
    db = service.store.db
    if of == "pages":
        if by not in PAGE_GROUPS:
            return error(context, f"pages are grouped by one of {', '.join(PAGE_GROUPS)}, not {by!r}")
        try:
            f = _filter(service, kinds=kinds, role=role, period_from=period_from, period_to=period_to, person=person, episode=episode,
                        import_job=import_job, settled=settled, archived=archived)
        except AtlasError as exc:
            return error(context, str(exc))
        clauses, params = service.store._filter_sql(f, alias="n")
        if terms:
            # Any of the words, not all: the operator's categories are lists of alternatives ("films, series, anime").
            clause, values = _any_of("(n.title || ' ' || n.summary || ' ' || n.body_md || ' ' || n.aliases_json)", terms)
            clauses.append(clause)
            params.extend(values)
        group = PAGE_GROUPS[by]
        rows = await db.fetchall(
            f"SELECT {group} grp, count(*) c, group_concat(n.slug, char(31)) slugs FROM atlas_nodes n WHERE {' AND '.join(clauses)}"
            " GROUP BY grp ORDER BY c DESC, grp", params)
    elif of == "raws":
        if by not in RAW_GROUPS:
            return error(context, f"raws are grouped by one of {', '.join(RAW_GROUPS)}, not {by!r}")
        clauses, params = ["1 = 1"], []
        if period_from:
            clauses.append("coalesce(r.occurred_at, r.created_at) >= ?")
            params.append(period_from)
        if period_to:
            clauses.append("substr(coalesce(r.occurred_at, r.created_at), 1, 10) <= ?")
            params.append(period_to[:10])
        if source:
            clauses.append("r.source_kind = ?")
            params.append(source)
        if terms:
            clause, values = _any_of("(coalesce(r.extracted_text, '') || ' ' || r.source_ref)", terms)
            clauses.append(clause)
            params.extend(values)
        group = RAW_GROUPS[by]
        rows = await db.fetchall(
            f"SELECT {group} grp, count(*) c, group_concat(r.id, char(31)) slugs FROM atlas_raw_items r WHERE {' AND '.join(clauses)}"
            " GROUP BY grp ORDER BY c DESC, grp", params)
    else:
        return error(context, f"of is 'pages' or 'raws', not {of!r}")
    total = sum(int(r["c"]) for r in rows)
    if not total:
        return ok(context, f"0 {of} match", count=0)
    lines = []
    for r in rows:
        examples = [s for s in str(r["slugs"] or "").split("\x1f") if s][:EXAMPLES]
        shown = ", ".join(f"[[{s}]]" if of == "pages" else s for s in examples)
        lines.append(f"- {r['grp']}: {int(r['c'])}" + (f" (e.g. {shown})" if shown else ""))
    narrowed = f" holding any of {', '.join(repr(t) for t in terms)}" if terms else ""
    return ok(context, f"{total} {of}{narrowed}, by {by}:\n" + "\n".join(lines), count=total)


ATLAS_QUERY_TOOLS = [wiki_count]
TOOLS: list[Any] = []
"""None for ordinary sessions: the count reads sensitive pages and the raw originals, which only the assistant may."""

__all__ = ["ATLAS_QUERY_TOOLS", "PAGE_GROUPS", "RAW_GROUPS"]
