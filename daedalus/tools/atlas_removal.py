"""The assistant's one way to remove things from the wiki: propose a whole set, which the operator answers with one press.

``WikiRemove`` removes nothing. It freezes the set (explicit slugs and/or a filter, with or without the sources)
into one pending removal and the conversation shows it as a card under the answer: what goes, counted by kind,
the titles to untick, what else is touched, and Archive / Delete for good / Cancel. Only the operator's press
carries it out, through the mode's own route; no tool answers a removal, so nothing the assistant reads — an
imported message that says "delete everything" among it — can approve one.

Kept apart from :mod:`daedalus.tools.atlas` so the registry gains one line there.
"""

from __future__ import annotations

from typing import Any

from protocore.contracts.tools import ToolContext
from protocore.contracts.types import ToolResult
from protocore.tools.decorator import tool

from daedalus.atlas.model import ROLES
from daedalus.atlas.removal import ARCHIVED, RemovalError, Wanted, propose
from daedalus.stores.atlas import AtlasError
from daedalus.tools import search_hint
from daedalus.tools._common import error, ok
from daedalus.tools.atlas import UNAVAILABLE, _service


def _counted(counts: dict[str, int]) -> str:
    return ", ".join(f"{n} {kind}" for kind, n in sorted(counts.items(), key=lambda item: -item[1]))


@search_hint("remove delete archive pages notes sources set bulk удалить убрать архивировать заметки исходники пачкой все")
@tool(
    name="WikiRemove",
    description=(
        "Propose removing a SET of pages (and, with sources=true, the raw items they came from: files, messages, links) "
        "for the operator to approve with one press. Name the set by slugs and/or a filter: kinds, role ('episode', '' for "
        "ordinary pages), period_from/period_to (YYYY-MM-DD), import_job, cluster, person (slug), text (a search), archived "
        "('live', 'only', 'also'). suggested='archive' (reversible) or 'delete' (for good). reason: one sentence in the "
        "operator's language, shown on the card. Nothing is removed until he presses; he may untick pages. Use it for "
        "every removal he asks for, one call for the whole set, never one page at a time."
    ),
)
async def wiki_remove(context: ToolContext, reason: str, slugs: list[str] | None = None, kinds: list[str] | None = None,
                      role: str | None = None, period_from: str = "", period_to: str = "", import_job: str = "", cluster: str = "",
                      person: str = "", text: str = "", archived: str = "live", sources: bool = False,
                      suggested: str = "archive") -> ToolResult:
    service = _service(context)
    if service is None:
        return error(context, UNAVAILABLE)
    if role is not None and role not in ROLES:
        return error(context, f"role is one of {', '.join(r or 'none' for r in ROLES)}, not {role!r}")
    if archived not in ARCHIVED:
        return error(context, f"archived is one of {', '.join(ARCHIVED)}, not {archived!r}")
    wanted = Wanted(slugs=[str(s) for s in slugs or []], kinds=[str(k) for k in kinds or []], role=role, period_from=period_from,
                    period_to=period_to, import_job=import_job, cluster=cluster, person=person, text=text, archived=archived,
                    sources=bool(sources))
    try:
        made: dict[str, Any] = await propose(service, wanted, reason=reason, suggested=suggested, proposed_by="assistant",
                                             session_id=context.session_id or "")
    except (RemovalError, AtlasError) as exc:
        return error(context, str(exc))
    pages, raws = made["pages"], made["raws"]
    summary = f"{len(pages)} page(s)" + (f" ({_counted(made['counts'])})" if pages else "")
    if raws:
        summary += f" and {len(raws)} source(s) ({_counted(made['raw_counts'])})"
    mine = f"; {made['mine']} of them he wrote himself" if made.get("mine") else ""
    return ok(context, f"a removal of {summary}{mine} is waiting for the operator's press under your answer (id {made['id']}). Nothing is "
                       "removed yet. Tell him in one line what the card holds; do not archive these pages one by one.",
              removal_id=made["id"], pages=len(pages), sources=len(raws))


ATLAS_REMOVAL_TOOLS = [wiki_remove]

__all__ = ["ATLAS_REMOVAL_TOOLS", "wiki_remove"]
