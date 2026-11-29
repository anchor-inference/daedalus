"""The shapes the wiki's memory is spoken in: what a filter asks for, what an episode seals, what a background
job is handed and gives back, a suggestion and the morning brief.

The store (:class:`daedalus.stores.atlas.AtlasStore`) implements :class:`MemoryStore`; the background work
(:mod:`daedalus.atlas.life`), the suggestions and the brief build on these types and never on the store's
rows directly, so each can change its own tables without the others noticing.

Two words are kept apart on purpose. A page's ``kind`` is the agent's word (``recipe``, ``person``), open and
normalised through the vocabulary. Its ``role`` is the host's: the host reads it to build the assistant's
context and to keep the profile and the maps out of every reader outside the mode, so it is a closed set.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol

if TYPE_CHECKING:
    from daedalus.atlas.life import Budget
    from daedalus.stores.atlas import RawItemResult

Role = Literal["", "episode", "overview", "filing", "profile"]
Level = Literal["day", "week", "month", "quarter", "arc"]
Axis = Literal["kind", "relation"]
ReshapeOp = Literal["rename", "move", "set_kind", "split", "archive", "restore"]

ROLES: tuple[str, ...] = ("", "episode", "overview", "filing", "profile")
LEVELS: tuple[str, ...] = ("day", "week", "month", "quarter", "arc")
HOST_ROLES_HIDDEN_OUTSIDE: tuple[str, ...] = ("profile", "overview", "filing")
"""Roles no reader outside the mode sees: the profile is about the operator, and the two maps summarise
everything, sensitive pages included."""


@dataclass(slots=True)
class NodeFilter:
    """What a listing or a search is narrowed to. Every field is a SQL condition on the same query, so a filter
    never widens what ``include_sensitive=False`` hides. ``period_from``/``period_to`` overlap the page's
    ``occurred_from``/``occurred_to`` (an episode's is its period); ``person`` is a person page's slug."""

    kinds: list[str] | None = None
    role: Role | None = None
    parent: str | None = None
    settled: bool | None = None
    archived: bool = False
    period_from: str | None = None
    period_to: str | None = None
    person: str | None = None
    episode: str | None = None
    import_job: str | None = None
    include_sensitive: bool = False


@dataclass(slots=True)
class EpisodeItem:
    """One raw item an episode seals, with the exact words quoted from it (empty = the raw is cited, not quoted)."""

    raw_id: str
    quote: str = ""


@dataclass(slots=True)
class SplitPart:
    """One page cut out of an overgrown one; ``sections`` are the source's headings that move into it."""

    title: str
    kind: str
    body_md: str
    summary: str
    sections: list[str]


@dataclass(slots=True)
class Wake:
    """A reason for the background work to run now, and the jobs it runs, in order."""

    name: str
    jobs: list[str]
    reason: str


@dataclass(slots=True)
class RunContext:
    """What one background job is handed: its run's id (every revision it writes carries it), the wake that
    started it, the time, the spend gate to ask before each model call, and the Atlas service."""

    run_id: str
    wake: str
    now: datetime
    budget: Budget
    service: Any
    lang: str = ""
    """The operator's language: what the run's summary and its journal entries are worded in."""


@dataclass(slots=True)
class JobResult:
    """How a job ended. ``idle`` is "nothing new, nothing spent": no model call and no journal entry."""

    status: Literal["idle", "done", "capped", "failed"]
    summary: str = ""
    journal: list[dict] = field(default_factory=list)


@dataclass(slots=True)
class Nudge:
    id: str
    kind: str
    subject_key: str
    title: str
    body: str
    pages: list[dict]
    action: dict
    score: float
    status: str
    due_at: str
    created_at: str


@dataclass(slots=True)
class Brief:
    """The morning brief. ``items`` are structured, so what may leave the machine is built from them and never
    from ``text_md``."""

    date: str
    items: list[dict]
    text_md: str
    prepared_at: str
    model: str
    cost_usd: float | None


@dataclass(slots=True)
class ContextBlock:
    """The assistant's always-present context, as named sections in a fixed order. Each section is sent whole
    or not at all, so a hash per section says exactly what the model was already told."""

    sections: dict[str, str] = field(default_factory=dict)

    def text(self) -> str:
        return "\n\n".join(f"<atlas-{name}>\n{body}\n</atlas-{name}>" for name, body in self.sections.items() if body)


class MemoryStore(Protocol):
    """The store's operations on the wiki as memory. Each write is one or more revisions, carrying ``run_id``
    when a background pass made it."""

    async def normalise_word(self, axis: Axis, word: str, *, actor: str, label_ru: str = "", label_en: str = "",
                             description: str = "") -> str: ...
    async def vocabulary(self, axis: Axis | None = None) -> list[dict]: ...
    async def put_word(self, axis: Axis, word: str, *, canonical: str | None = None, label_ru: str, label_en: str,
                       description: str = "", inverse: str | None = None, actor: str) -> dict: ...
    async def list_nodes_filtered(self, f: NodeFilter, *, limit: int = 50, cursor: str | None = None) -> dict: ...
    async def search_hybrid(self, query: str, *, f: NodeFilter, limit: int) -> list: ...
    async def reshape_node(self, slug: str, op: ReshapeOp, *, actor: str, reason: str, run_id: str | None = None,
                           expected_version: int | None = None, title: str | None = None, parent: str | None = None,
                           kind: str | None = None) -> dict: ...
    async def split_node(self, slug: str, parts: Sequence[SplitPart], *, actor: str, reason: str,
                         run_id: str | None = None) -> list[dict]: ...
    async def archive_node(self, slug: str, *, reason: str, actor: str, run_id: str | None = None) -> dict: ...
    async def restore_node(self, slug: str, *, actor: str) -> dict: ...
    async def unmerge(self, source_slug: str, *, actor: str) -> dict: ...
    async def seal_episode(self, *, title: str, level: Level, period_from: str, period_to: str, summary_md: str,
                           items: Sequence[EpisodeItem], parent_slug: str | None = None, actor: str,
                           run_id: str | None = None) -> dict: ...
    async def episodes(self, *, period_from: str, period_to: str, level: Level | None = None, person: str | None = None,
                       include_sensitive: bool) -> list[dict]: ...
    async def unsealed_raws(self, *, level: Level, before: str, job: str | None = None,
                            limit: int = 200) -> list[RawItemResult]: ...
    async def put_key(self, provider: str, namespace: str, ext_id: str, slug: str) -> None: ...
    async def page_by_key(self, provider: str, namespace: str, ext_id: str) -> str | None: ...
    async def put_date(self, node_slug: str, on: str, what: str, *, raw_id: str | None = None, yearly: bool = False) -> None: ...
    async def dates_between(self, start: str, end: str, *, include_sensitive: bool) -> list[dict]: ...
    async def stamp(self, slug: str, version: int, *, run_id: str | None) -> None: ...
    async def journal_add(self, entry: Mapping[str, Any]) -> str: ...
    async def journal(self, *, cursor: str | None = None, run_id: str | None = None) -> dict: ...
    async def run_start(self, wake: str, job: str) -> str: ...
    async def run_finish(self, run_id: str, result: JobResult, usage: Mapping[str, Any]) -> None: ...


__all__ = [
    "HOST_ROLES_HIDDEN_OUTSIDE",
    "LEVELS",
    "ROLES",
    "Axis",
    "Brief",
    "ContextBlock",
    "EpisodeItem",
    "JobResult",
    "Level",
    "MemoryStore",
    "NodeFilter",
    "Nudge",
    "ReshapeOp",
    "Role",
    "RunContext",
    "SplitPart",
    "Wake",
]
