"""When Atlas speaks first: the kinds of nudge, the rule that decides whether one deserves the operator's
attention, and what it learns from how he answers.

The code detects, and nothing here asks a model anything: a nudge is a row of ``atlas_nudges`` made from
something the wiki already holds (a date, an open thread, a cluster no page ties together). Whether it is
shown is :func:`worth`, a pure function of the candidate, the state and the time, tested as a table the way
:func:`daedalus.host.notify_routing.decide` is. The rules, in the order they apply:

1. **Muted.** A mute on the subject, on any page it names or on its kind drops it, for good.
2. **Repeat.** The same subject shown within ``nudge_repeat_days`` drops it, unless what it is about
   changed since (its hash differs): a date moved is news, the same date again is not.
3. **Weight.** A kind the operator kept dismissing (learned weight under 0.3) is kept for the weekly
   review and never shown on its own.
4. **Score.** ``base(kind) × importance × freshness × weight``; under 0.5 drops it.
5. **Budget.** At most ``nudges_per_day`` are shown in one local day. A candidate past it waits in the
   queue, best first, and expires after three days: a thing worth saying on Monday and still unsaid on
   Thursday has stopped being worth it.
6. **Quiet hours** (the Notifications page's own setting, not a second one): a shown nudge stays inside
   the app while they hold. The notification router applies the same window to the channels; the verdict
   says so too, so Today can tell why the phone stayed quiet.

Each kind exists because a person would accept being told it:

- ``date``: a date he wrote down comes up within a week, and again the day before.
- ``thread``: something he meant to do or find out, written to himself, untouched for two weeks.
- ``synthesis``: three or more things on one subject within two weeks, with no page tying them together.
- ``contradiction``: two recent pages that say opposite things.
- ``person``: only for someone he asked to keep in touch with ("every 14 days"); never inferred.

The morning brief is not a nudge either: it is posted once a day by :mod:`daedalus.atlas.brief` and opens
Today. ``remind`` is not one: a reminder he asked for fires through the ``reminder`` category at its time,
outside this gate, because he asked for that one thing. Nothing infers "you have not talked to N".
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from daedalus.atlas.model import JobResult, Nudge, RunContext
from daedalus.atlas.words import say
from daedalus.host.notify_routing import in_quiet_hours
from daedalus.host.notify_text import render
from daedalus.stores import recurrence

logger = logging.getLogger(__name__)

KINDS = ("date", "thread", "synthesis", "contradiction", "person")
"""Every kind of nudge. A reminder the operator asked for is a row of the same table, of kind ``remind``,
but it fires at its time through the ``reminder`` category and never passes :func:`worth`."""
REMIND = "remind"

BASE: dict[str, float] = {"date": 1.0, "thread": 1.0, "synthesis": 0.9, "contradiction": 1.0, "person": 1.0}
"""How much each kind is worth before the page it is about and its age are counted. A synthesis is a
little below the rest because it is the one kind the operator did not write himself."""

TIMELESS = frozenset({"date", "person"})
"""Kinds about a moment rather than a page's age: a birthday next week is no less worth saying because the
page holding it was written a year ago."""

WEIGHTY_KINDS = frozenset({"person", "decision"})
"""Page kinds that weigh more: a decision or a person matters more than a passing thought with as many links."""

SHOW_AT = 0.5
WEIGHT_MIN, WEIGHT_MAX, WEIGHT_REVIEW_ONLY = 0.2, 1.5, 0.3
FRESH_HALF_LIFE_DAYS = 30.0
QUEUE_DAYS = 3
SNOOZE_DAYS = (1, 3)
""""Later" puts a nudge off one day, then three; the third "Later" lets it go."""

Choice = Literal["do", "later", "never"]
Outcome = Literal["show", "queue", "review", "drop"]


@dataclass(frozen=True, slots=True)
class Candidate:
    """Something the scan found that might be said, reduced to what the decision reads."""

    kind: str
    subject_key: str
    """What it is about, stable across scans: ``date:<slug>:<day>:<lead>``, ``thread:<slug>``…"""
    subject_hash: str = ""
    """A digest of what it says; a changed hash is news even within the repeat window."""
    pages: tuple[str, ...] = ()
    degree: int = 0
    """Links of its most connected page."""
    weighty: bool = False
    """It names a profile, person or decision page."""
    touched_at: datetime | None = None
    """When its newest page was last changed; ignored for the timeless kinds."""


@dataclass(frozen=True, slots=True)
class NudgeState:
    """What the decision knows besides the candidate, read once per scan."""

    mutes: frozenset[str] = frozenset()
    """Muted subjects: a subject key, a page slug, or ``kind:<kind>``."""
    shown: Mapping[str, tuple[datetime, str]] = field(default_factory=dict)
    """Per subject key, when it was last shown and the hash it had then."""
    shown_today: int = 0
    weights: Mapping[str, float] = field(default_factory=dict)
    quiet_hours: str = ""
    timezone: str = ""


@dataclass(frozen=True, slots=True)
class Policy:
    """The two numbers of ``[atlas]`` the decision reads; a value, so a test needs no configuration."""

    per_day: int = 3
    repeat_days: int = 30


@dataclass(frozen=True, slots=True)
class Verdict:
    outcome: Outcome
    reason: str
    score: float = 0.0
    outside: bool = False
    """Whether it may leave the app now (false inside quiet hours, and for anything not shown)."""


def importance(degree: int, weighty: bool) -> float:
    return (math.log(max(0, degree) + 1) + 1) * (1.5 if weighty else 1.0)


def freshness(kind: str, touched_at: datetime | None, now: datetime) -> float:
    if kind in TIMELESS or touched_at is None:
        return 1.0
    age = max(0.0, (now - touched_at).total_seconds() / 86400)
    return 0.5 ** (age / FRESH_HALF_LIFE_DAYS)


def score(c: Candidate, weights: Mapping[str, float], now: datetime) -> float:
    return BASE.get(c.kind, 0.0) * importance(c.degree, c.weighty) * freshness(c.kind, c.touched_at, now) * weights.get(c.kind, 1.0)


def muted_by(c: Candidate, mutes: frozenset[str]) -> str:
    """The mute that silences ``c``, or ``""``."""
    for subject in (c.subject_key, f"kind:{c.kind}", *c.pages):
        if subject in mutes:
            return subject
    return ""


def worth(candidate: Candidate, state: NudgeState, config: Policy, now: datetime) -> Verdict:
    """Whether ``candidate`` is shown now, queued behind today's budget, kept for the review, or dropped."""
    if candidate.kind not in BASE:
        return Verdict("drop", f"not a scored kind: {candidate.kind}")
    if mute := muted_by(candidate, state.mutes):
        return Verdict("drop", f"muted: {mute}")
    last = state.shown.get(candidate.subject_key)
    if last is not None and now - last[0] < timedelta(days=config.repeat_days) and last[1] == candidate.subject_hash:
        return Verdict("drop", "repeat")
    value = score(candidate, state.weights, now)
    if state.weights.get(candidate.kind, 1.0) < WEIGHT_REVIEW_ONLY:
        return Verdict("review", "kept for the weekly review: this kind was dismissed too often", value)
    if value < SHOW_AT:
        return Verdict("drop", f"score {value:.2f} under {SHOW_AT}", value)
    if state.shown_today >= config.per_day:
        return Verdict("queue", f"today's {config.per_day} already shown", value)
    quiet = in_quiet_hours(state.quiet_hours, state.timezone, now)
    return Verdict("show", "quiet hours: in the app only" if quiet else "shown", value, outside=not quiet)


def learn(weights: Mapping[str, float], kind: str, choice: Choice, *, expired: bool = False) -> dict[str, float]:
    """The weights after one answer: "Do it" ×1.1, "Never about this" ×0.6, a third "Later" ×0.8.

    A "Later" that only snoozes teaches nothing: putting a thing off is not saying it was unwelcome."""
    factor = {"do": 1.1, "never": 0.6}.get(choice, 0.8 if expired else 1.0)
    current = weights.get(kind, 1.0)
    return {**weights, kind: round(min(WEIGHT_MAX, max(WEIGHT_MIN, current * factor)), 4)}


def snooze(later_count: int, now: datetime) -> datetime | None:
    """When a nudge put off for the ``later_count``-th time (1-based) comes back; None once it expires."""
    if later_count > len(SNOOZE_DAYS):
        return None
    return now + timedelta(days=SNOOZE_DAYS[later_count - 1])


def subject_hash(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()[:16]


def zone_of(name: str) -> Any:
    return recurrence.zone(name or "UTC")


def next_on(on_date: str, yearly: bool, today: date) -> date | None:
    try:
        on = date.fromisoformat(on_date[:10])
    except ValueError:
        return None
    if not yearly:
        return on
    for year in (today.year, today.year + 1):
        try:
            candidate = on.replace(year=year)
        except ValueError:  # the 29th of February in a year without one is kept for the 28th
            candidate = date(year, 2, 28)
        if candidate >= today:
            return candidate
    return None


def local_day(now: datetime, zone: str) -> str:
    try:
        tz = ZoneInfo(zone) if zone else None
    except (ZoneInfoNotFoundError, ValueError):
        tz = None
    return (now.astimezone(tz) if tz is not None else now.astimezone()).date().isoformat()


# -- the rows: what was found, shown and answered ---------------------------------------------------


WEIGHTS_KEY = "atlas.nudge_weights"
"""kv: the learned weight of each kind, 0.2 to 1.5, starting at 1."""
THREAD_IDLE_DAYS, THREAD_FORGOTTEN_DAYS = 14, 120
SYNTHESIS_DAYS, SYNTHESIS_MIN = 14, 3
CONTRADICTION_DAYS = 30
DATE_LEADS = (7, 1)
OPEN_STATUSES = ("queued", "shown", "later")
PAGE_MUTED_KINDS = frozenset({"date", "thread", "person"})
"""Kinds about one page: "Never about this" mutes the page, so no other nudge of any kind names it again.
The others (a cluster, a pair) mute their subject, because the pages in them may well be worth a word alone."""


@dataclass(slots=True)
class Found:
    """A candidate with what it would say: the title shown, the pages it names, what "Do it" does."""

    candidate: Candidate
    title: str
    pages: list[dict[str, Any]]
    action: dict[str, Any]
    body: str = ""


def _now_iso(now: datetime) -> str:
    return now.astimezone(UTC).isoformat(timespec="seconds")


def nudge_from_row(row: Any) -> Nudge:
    return Nudge(
        id=str(row["id"]), kind=str(row["kind"]), subject_key=str(row["subject_key"]), title=str(row["title"]), body=str(row["body"]),
        pages=json.loads(row["pages_json"] or "[]"), action=json.loads(row["action_json"] or "{}"), score=float(row["score"]),
        status=str(row["status"]), due_at=str(row["due_at"] or ""), created_at=str(row["created_at"]),
    )


def nudge_dict(nudge: Nudge) -> dict[str, Any]:
    """The route shape of a nudge; ``sensitive`` tells the screen not to repeat its title outside the mode."""
    return {"id": nudge.id, "kind": nudge.kind, "subject_key": nudge.subject_key, "title": nudge.title, "body": nudge.body,
            "pages": nudge.pages, "action": nudge.action, "score": round(nudge.score, 3), "status": nudge.status,
            "due_at": nudge.due_at, "created_at": nudge.created_at, "sensitive": not all(ordinary(p) for p in nudge.pages),
            # How many pages it is about, for the app to word: the title used to end in a bare "(3)".
            "count": len(nudge.pages)}


def ordinary(page: Mapping[str, Any] | None) -> bool:
    """A page whose title may be said outside the mode: normal, none of the host's roles, not archived."""
    return bool(page) and page.get("sensitivity") == "normal" and not page.get("role") and not page.get("archived")  # type: ignore[union-attr]


def _page(row: Any, prefix: str = "") -> dict[str, Any]:
    return {"slug": str(row[f"{prefix}slug"]), "title": str(row[f"{prefix}title"]), "sensitivity": str(row[f"{prefix}sensitivity"] or "normal"),
            "role": str(row[f"{prefix}role"] or ""), "archived": bool(row[f"{prefix}archived_at"])}


def _when(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


async def dated_rows(db: Any) -> list[Any]:
    """Every date the wiki knows, with its page: ``atlas_dates``, and a hand drop's date that the pipeline wrote
    only as a date reminder of its page. A reminder made by ``RemindMe`` is not a date: it fires on its own.
    One row per page and day, the one with words preferred."""
    rows = await db.fetchall(
        "SELECT d.on_date, d.what, d.yearly, n.slug, n.title, n.kind, n.sensitivity, n.role, n.archived_at FROM atlas_dates d"
        " JOIN atlas_nodes n ON n.slug = d.node_slug WHERE n.deleted_at IS NULL AND n.archived_at IS NULL"
        " UNION ALL SELECT substr(r.trigger_value, 1, 10), '', 0, n.slug, n.title, n.kind, n.sensitivity, n.role, n.archived_at"
        " FROM atlas_reminders r JOIN atlas_nodes n ON n.slug = r.node_slug WHERE r.trigger_kind = 'date' AND r.status IN ('active', 'pending')"
        " AND n.deleted_at IS NULL AND n.archived_at IS NULL AND r.id NOT IN (SELECT json_extract(action_json, '$.reminder_id') FROM atlas_nudges"
        " WHERE kind = 'remind' AND json_extract(action_json, '$.reminder_id') IS NOT NULL)",
    )
    seen: dict[tuple[str, str], Any] = {}
    for row in rows:
        key = (str(row["slug"]), str(row["on_date"])[:10])
        if key not in seen or (not seen[key]["what"] and row["what"]):
            seen[key] = row
    return sorted(seen.values(), key=lambda r: str(r["on_date"]))


class NudgeBook:
    """``atlas_nudges``, ``atlas_nudge_mutes`` and the learned weights: the scan, the queue and the answers.

    Nothing here posts anything. Showing a nudge is ``deliver``, handed in by the host's side
    (:mod:`daedalus.extensions.atlas_assistant`), which owns the notifications; so the decision and the rows
    are testable over a database alone, and a nudge that is shown and one that is only recorded differ by
    the one call."""

    def __init__(self, db: Any) -> None:
        self.db = db

    # -- weights and mutes

    async def weights(self) -> dict[str, float]:
        value = await self.db.kv_get(WEIGHTS_KEY, {})
        return {str(k): float(v) for k, v in value.items()} if isinstance(value, dict) else {}

    async def mutes(self) -> list[dict[str, Any]]:
        rows = await self.db.fetchall("SELECT subject, reason, created_at FROM atlas_nudge_mutes ORDER BY created_at DESC")
        return [{"subject": str(r["subject"]), "reason": str(r["reason"]), "created_at": str(r["created_at"])} for r in rows]

    async def mute(self, subject: str, reason: str, now: datetime) -> None:
        await self.db.execute("INSERT OR IGNORE INTO atlas_nudge_mutes(subject, reason, created_at) VALUES (?, ?, ?)", (subject, reason[:300], _now_iso(now)))

    async def unmute(self, subject: str) -> bool:
        async with self.db.transaction() as conn:
            cursor = await conn.execute("DELETE FROM atlas_nudge_mutes WHERE subject = ?", (subject,))
            gone = cursor.rowcount > 0
            await cursor.close()
        return gone

    async def state(self, now: datetime, *, zone: str, quiet_hours: str, repeat_days: int) -> NudgeState:
        since = _now_iso(now - timedelta(days=max(repeat_days, 1)))
        shown: dict[str, tuple[datetime, str]] = {}
        today = local_day(now, zone)
        count = 0
        for row in await self.db.fetchall(
            "SELECT subject_key, subject_hash, shown_at, kind FROM atlas_nudges WHERE shown_at IS NOT NULL AND shown_at >= ? AND kind != ? ORDER BY shown_at",
            (since, REMIND),
        ):
            at = _when(row["shown_at"])
            if at is None:
                continue
            shown[str(row["subject_key"])] = (at, str(row["subject_hash"]))
            if local_day(at, zone) == today:
                count += 1
        mutes = frozenset(m["subject"] for m in await self.mutes())
        return NudgeState(mutes=mutes, shown=shown, shown_today=count, weights=await self.weights(), quiet_hours=quiet_hours, timezone=zone)

    # -- reading

    async def get(self, nudge_id: str) -> Nudge | None:
        row = await self.db.fetchone("SELECT * FROM atlas_nudges WHERE id = ?", (nudge_id,))
        return nudge_from_row(row) if row is not None else None

    async def listing(self, status: str | None = None, *, limit: int = 50) -> list[Nudge]:
        """Nudges of one status, or, with none named, the ones waiting for an answer: shown and not decided."""
        if status:
            rows = await self.db.fetchall("SELECT * FROM atlas_nudges WHERE status = ? AND kind != ? ORDER BY coalesce(shown_at, created_at) DESC LIMIT ?",
                                          (status, REMIND, limit))
        else:
            rows = await self.db.fetchall("SELECT * FROM atlas_nudges WHERE status = 'shown' AND kind != ? ORDER BY score DESC, shown_at DESC LIMIT ?",
                                          (REMIND, limit))
        return [nudge_from_row(r) for r in rows]

    # -- the scan

    async def detect(self, now: datetime, *, zone: str) -> list[Found]:
        """Every candidate the wiki holds now, before any rule: code and SQL only."""
        found: list[Found] = []
        found += await self._dates(now, zone)
        found += await self._threads(now)
        found += await self._syntheses(now)
        found += await self._contradictions(now)
        found += await self._people(now)
        return found

    async def _degree(self, slug: str) -> int:
        row = await self.db.fetchone("SELECT count(*) AS n FROM atlas_edges WHERE from_slug = ? OR to_slug = ?", (slug, slug))
        return int(row["n"]) if row is not None else 0

    async def _dates(self, now: datetime, zone: str) -> list[Found]:
        today = now.astimezone(zone_of(zone)).date()
        found: list[Found] = []
        for row in await dated_rows(self.db):
            on = next_on(str(row["on_date"]), bool(row["yearly"]), today)
            if on is None:
                continue
            days = (on - today).days
            if not 0 < days <= DATE_LEADS[0]:
                continue
            lead = DATE_LEADS[1] if days <= DATE_LEADS[1] else DATE_LEADS[0]
            page = _page(row)
            what = str(row["what"] or "") or page["title"]
            booked = await self.db.fetchone(
                "SELECT 1 FROM atlas_reminders WHERE node_slug = ? AND substr(trigger_value, 1, 10) = ? AND calendar_event_id IS NOT NULL",
                (page["slug"], on.isoformat()),
            )
            action: dict[str, Any] = {"type": "open", "link": f"/app/atlas/wiki/{page['slug']}"}
            if booked is None:
                # "Add to calendar" is offered, never done: Do it opens the page and puts the event, with its
                # date and title, among the buttons under the conversation, where it is booked only when pressed.
                action["calendar"] = {"title": what[:120], "date": on.isoformat(), "page": page["slug"]}
            candidate = Candidate("date", f"date:{page['slug']}:{on.isoformat()}:{lead}", subject_hash(what, on.isoformat()), (page["slug"],),
                                  await self._degree(page["slug"]), row["kind"] in WEIGHTY_KINDS or page["role"] == "profile")
            found.append(Found(candidate, "", [page], action, body=what if what != page["title"] else ""))
            found[-1].action["day"] = on.isoformat()
        return found

    async def _threads(self, now: datetime) -> list[Found]:
        idle = _now_iso(now - timedelta(days=THREAD_IDLE_DAYS))
        forgotten = _now_iso(now - timedelta(days=THREAD_FORGOTTEN_DAYS))
        rows = await self.db.fetchall(
            "SELECT slug, title, kind, sensitivity, role, archived_at, updated_at, json_extract(frontmatter_json, '$.thread.what') AS what"
            " FROM atlas_nodes WHERE deleted_at IS NULL AND archived_at IS NULL AND json_extract(frontmatter_json, '$.thread.open') IN (1, 'true')"
            " AND updated_at < ? AND updated_at >= ?",
            (idle, forgotten),
        )
        found = []
        for row in rows:
            page, what = _page(row), str(row["what"] or "")
            candidate = Candidate("thread", f"thread:{page['slug']}", subject_hash(what), (page["slug"],), await self._degree(page["slug"]),
                                  row["kind"] in WEIGHTY_KINDS, _when(row["updated_at"]))
            found.append(Found(candidate, "", [page], {"type": "ask", "page": page["slug"]}, body=what))
        return found

    async def _syntheses(self, now: datetime) -> list[Found]:
        since = _now_iso(now - timedelta(days=SYNTHESIS_DAYS))
        rows = await self.db.fetchall(
            "SELECT n.slug, n.title, n.kind, n.sensitivity, n.role, n.archived_at, n.updated_at, n.parent_slug, n.cluster_id, c.name AS cluster"
            " FROM atlas_nodes n JOIN atlas_clusters c ON c.id = n.cluster_id WHERE n.deleted_at IS NULL AND n.archived_at IS NULL"
            " AND n.role = '' AND n.created_at >= ? ORDER BY n.cluster_id, n.created_at",
            (since,),
        )
        groups: dict[str, list[Any]] = {}
        for row in rows:
            groups.setdefault(str(row["cluster_id"]), []).append(row)
        found = []
        for cluster_id, members in groups.items():
            if len(members) < SYNTHESIS_MIN:
                continue
            parents = {r["parent_slug"] for r in members}
            if len(parents) == 1 and None not in parents:
                continue  # already gathered under one page
            slugs = sorted(str(r["slug"]) for r in members)
            marks = ",".join("?" * len(slugs))
            hub = await self.db.fetchone(
                f"SELECT from_slug FROM atlas_edges WHERE to_slug IN ({marks}) GROUP BY from_slug HAVING count(DISTINCT to_slug) >= ?",
                (*slugs, len(slugs)),
            )
            if hub is not None:
                continue  # some page already links to every one of them
            pages = [_page(r) for r in members]
            newest = max((w for w in (_when(r["updated_at"]) for r in members) if w is not None), default=None)
            candidate = Candidate("synthesis", f"synthesis:{cluster_id}", subject_hash(slugs), tuple(slugs), len(slugs) - 1, False, newest)
            found.append(Found(candidate, "", pages, {"type": "collect", "pages": slugs, "title": str(members[0]["cluster"]) or pages[0]["title"]}))
        return found

    async def _contradictions(self, now: datetime) -> list[Found]:
        since = _now_iso(now - timedelta(days=CONTRADICTION_DAYS))
        rows = await self.db.fetchall(
            "SELECT a.slug AS a_slug, a.title AS a_title, a.sensitivity AS a_sensitivity, a.role AS a_role, a.archived_at AS a_archived_at,"
            " a.kind AS a_kind, a.updated_at AS a_updated, b.slug AS b_slug, b.title AS b_title, b.sensitivity AS b_sensitivity, b.role AS b_role,"
            " b.archived_at AS b_archived_at, b.kind AS b_kind, b.updated_at AS b_updated FROM atlas_edges e"
            " JOIN atlas_nodes a ON a.slug = e.from_slug JOIN atlas_nodes b ON b.slug = e.to_slug"
            " WHERE e.relation = 'contradicts' AND a.deleted_at IS NULL AND b.deleted_at IS NULL AND a.archived_at IS NULL AND b.archived_at IS NULL",
        )
        found = []
        for row in rows:
            weighty = row["a_kind"] == "decision" or row["b_kind"] == "decision" or "profile" in (row["a_role"], row["b_role"])
            recent = str(row["a_updated"]) >= since and str(row["b_updated"]) >= since
            if not (recent or weighty):
                continue
            pages = [_page(row, "a_"), _page(row, "b_")]
            touched = max(w for w in (_when(row["a_updated"]), _when(row["b_updated"]), now - timedelta(days=CONTRADICTION_DAYS)) if w is not None)
            candidate = Candidate("contradiction", f"contradiction:{pages[0]['slug']}:{pages[1]['slug']}",
                                  subject_hash(row["a_updated"], row["b_updated"]), (pages[0]["slug"], pages[1]["slug"]), 1, weighty, touched)
            found.append(Found(candidate, "", pages, {"type": "open", "link": f"/app/atlas/wiki/{pages[0]['slug']}", "pages": [p["slug"] for p in pages]}))
        return found

    async def _people(self, now: datetime) -> list[Found]:
        rows = await self.db.fetchall(
            "SELECT n.slug, n.title, n.kind, n.sensitivity, n.role, n.archived_at, n.updated_at, n.occurred_to,"
            " coalesce(json_extract(n.frontmatter_json, '$.wish.contact_every'), json_extract(n.frontmatter_json, '$.contact_every')) AS every,"
            " (SELECT max(e.created_at) FROM atlas_edges e WHERE e.to_slug = n.slug OR e.from_slug = n.slug) AS linked"
            " FROM atlas_nodes n WHERE n.deleted_at IS NULL AND n.archived_at IS NULL AND n.kind = 'person'",
        )
        found = []
        for row in rows:
            try:
                every = int(row["every"] or 0)
            except (TypeError, ValueError):
                continue
            if every <= 0:
                continue  # never inferred: only someone the operator asked to keep in touch with
            last = max((w for w in (_when(row["updated_at"]), _when(row["occurred_to"]), _when(row["linked"])) if w is not None), default=None)
            if last is None or now - last <= timedelta(days=every):
                continue
            page = _page(row)
            candidate = Candidate("person", f"person:{page['slug']}", subject_hash(_now_iso(last)), (page["slug"],), await self._degree(page["slug"]), True)
            found.append(Found(candidate, "", [page], {"type": "open", "link": f"/app/atlas/wiki/{page['slug']}"}))
        return found

    async def open_subjects(self) -> set[str]:
        """Subjects with a nudge still waiting (queued, shown, put off): a scan never makes a second one."""
        rows = await self.db.fetchall("SELECT DISTINCT subject_key FROM atlas_nudges WHERE status IN ('queued', 'shown', 'later')")
        return {str(r["subject_key"]) for r in rows}

    async def _insert(self, found: Found, verdict: Verdict, *, title: str, status: str, now: datetime, run_id: str | None) -> Nudge:
        nudge_id = uuid.uuid4().hex
        at = _now_iso(now)
        await self.db.execute(
            "INSERT INTO atlas_nudges(id, kind, subject_key, subject_hash, title, body, pages_json, action_json, score, status, due_at, shown_at,"
            " run_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (nudge_id, found.candidate.kind, found.candidate.subject_key, found.candidate.subject_hash, title[:300], found.body[:2000],
             json.dumps(found.pages, ensure_ascii=False), json.dumps(found.action, ensure_ascii=False), verdict.score, status, at,
             at if status == "shown" else None, run_id, at),
        )
        nudge = await self.get(nudge_id)
        assert nudge is not None
        return nudge

    async def _show(self, nudge_id: str, now: datetime) -> Nudge | None:
        """A queued nudge shown now, by the one caller whose update finds it still queued."""
        async with self.db.transaction() as conn:
            cursor = await conn.execute("UPDATE atlas_nudges SET status = 'shown', shown_at = ? WHERE id = ? AND status = 'queued'", (_now_iso(now), nudge_id))
            won = cursor.rowcount == 1
            await cursor.close()
        return await self.get(nudge_id) if won else None

    async def scan(self, now: datetime, *, zone: str, quiet_hours: str, policy: Policy, lang: str,
                   deliver: Deliver, run_id: str | None = None) -> dict[str, int]:
        """One pass: expire and wake what waits, find what is new, show what is worth it within today's budget.

        Returns counts (shown, queued, dropped, review, expired). Showing is ``deliver``'s call; a nudge is
        written as shown before it is delivered, so a crash between the two loses one delivery rather than
        making the next scan show it twice."""
        tally = {"shown": 0, "queued": 0, "dropped": 0, "review": 0, "expired": 0}
        at = _now_iso(now)
        async with self.db.transaction() as conn:
            cursor = await conn.execute(
                "UPDATE atlas_nudges SET status = 'expired', decided_at = ? WHERE status = 'queued' AND kind != ? AND created_at < ?",
                (at, REMIND, _now_iso(now - timedelta(days=QUEUE_DAYS))),
            )
            tally["expired"] = cursor.rowcount
            await cursor.close()
            # Put off and now due again: back in the queue, to be shown before anything new.
            await conn.execute("UPDATE atlas_nudges SET status = 'queued', score = score + 1, created_at = ? WHERE status = 'later' AND snooze_until <= ?", (at, at))
        state = await self.state(now, zone=zone, quiet_hours=quiet_hours, repeat_days=policy.repeat_days)
        waiting = await self.open_subjects()
        fresh = [f for f in await self.detect(now, zone=zone) if f.candidate.subject_key not in waiting]
        fresh.sort(key=lambda f: score(f.candidate, state.weights, now), reverse=True)
        for found in fresh:
            verdict = worth(found.candidate, state, policy, now)
            if verdict.outcome in ("drop", "review"):
                tally["dropped" if verdict.outcome == "drop" else "review"] += 1
                continue
            found.action["outside_title"] = title_of(found, lang, outside=True)
            await self._insert(found, verdict, title=title_of(found, lang), status="queued", now=now, run_id=run_id)
            tally["queued"] += 1
        shown_today = state.shown_today
        mutes = state.mutes
        for row in await self.db.fetchall("SELECT * FROM atlas_nudges WHERE status = 'queued' AND kind != ? ORDER BY score DESC, created_at", (REMIND,)):
            if shown_today >= policy.per_day:
                break
            nudge = nudge_from_row(row)
            if any(m in mutes for m in (nudge.subject_key, f"kind:{nudge.kind}", *(p["slug"] for p in nudge.pages))):
                await self.db.execute("UPDATE atlas_nudges SET status = 'never', decided_at = ? WHERE id = ?", (at, nudge.id))
                continue
            shown = await self._show(nudge.id, now)
            if shown is None:
                continue
            shown_today += 1
            tally["shown"] += 1
            tally["queued"] = max(0, tally["queued"] - 1)
            outside = not in_quiet_hours(quiet_hours, zone, now)
            try:
                delivered = await deliver(shown, outside)
            except Exception:  # noqa: BLE001 — the nudge stands on Today whether or not a notification went out
                logger.warning("atlas: nudge %s shown but not delivered", shown.id, exc_info=True)
                delivered = {"failed": True}
            await self.db.execute("UPDATE atlas_nudges SET delivered_json = ? WHERE id = ?", (json.dumps(delivered, ensure_ascii=False, default=str), shown.id))
        return tally

    # -- the answers

    async def decide(self, nudge_id: str, choice: Choice, now: datetime) -> tuple[Nudge, str]:
        """Record an answer; returns the nudge as it now stands and what was learned ("muted <subject>", …).

        Raises ``LookupError`` for no such nudge and ``ValueError`` when it was already answered: the first
        answer wins, as a notification's does."""
        nudge = await self.get(nudge_id)
        if nudge is None or nudge.kind == REMIND:
            raise LookupError(nudge_id)
        if nudge.status not in ("shown", "queued"):
            raise ValueError(f"already answered: {nudge.status}")
        at = _now_iso(now)
        weights = await self.weights()
        learned = ""
        if choice == "later":
            count = int(nudge.action.get("later_count") or 0) + 1
            until = snooze(count, now)
            action = {**nudge.action, "later_count": count}
            if until is None:
                status, learned = "expired", "put off three times"
                weights = learn(weights, nudge.kind, "later", expired=True)
            else:
                status = "later"
            await self.db.execute("UPDATE atlas_nudges SET status = ?, snooze_until = ?, decided_at = ?, action_json = ? WHERE id = ? AND status IN ('shown', 'queued')",
                                  (status, _now_iso(until) if until else None, at, json.dumps(action, ensure_ascii=False), nudge_id))
        elif choice == "never":
            subject = nudge.pages[0]["slug"] if nudge.kind in PAGE_MUTED_KINDS and nudge.pages else nudge.subject_key
            await self.mute(subject, nudge.title, now)
            learned = f"muted {subject}"
            weights = learn(weights, nudge.kind, "never")
            await self.db.execute("UPDATE atlas_nudges SET status = 'never', decided_at = ? WHERE id = ?", (at, nudge_id))
        else:
            weights = learn(weights, nudge.kind, "do")
            await self.db.execute("UPDATE atlas_nudges SET status = 'done', decided_at = ? WHERE id = ?", (at, nudge_id))
        await self.db.kv_set(WEIGHTS_KEY, weights)
        updated = await self.get(nudge_id)
        assert updated is not None
        return updated, learned

    # -- reminders the operator asked for

    async def create_reminder(self, text: str, at: datetime, *, page: Mapping[str, Any] | None, reminder_id: str | None, now: datetime) -> Nudge:
        """A reminder of ``text`` at ``at``: a row of kind ``remind``, fired once by :meth:`due_reminders`."""
        if at.tzinfo is None:
            raise ValueError("the reminder's time needs its offset")
        nudge_id = uuid.uuid4().hex
        pages = [dict(page)] if page else []
        action = {"type": "open", "link": f"/app/atlas/memory/pages/{page['slug']}" if page else "/app/atlas", "reminder_id": reminder_id}
        await self.db.execute(
            "INSERT INTO atlas_nudges(id, kind, subject_key, subject_hash, title, body, pages_json, action_json, score, status, due_at, created_at)"
            " VALUES (?, ?, ?, '', ?, '', ?, ?, 1, 'queued', ?, ?)",
            (nudge_id, REMIND, f"remind:{nudge_id}", text.strip()[:300], json.dumps(pages, ensure_ascii=False), json.dumps(action, ensure_ascii=False),
             _now_iso(at), _now_iso(now)),
        )
        made = await self.get(nudge_id)
        assert made is not None
        return made

    async def claim_due_reminders(self, now: datetime, *, grace: timedelta) -> list[Nudge]:
        """Reminders whose moment came, each claimed (marked fired) before it is returned for posting.

        Claimed first, as the calendar's reminders are: a restart between the claim and the post loses that
        one reminder, where the other order would repeat every reminder of the last hour after each restart.
        One whose moment passed longer than ``grace`` ago (the host was down) is marked fired unposted:
        "at 10:00" arriving at three in the afternoon is noise."""
        at = _now_iso(now)
        rows = await self.db.fetchall("SELECT * FROM atlas_nudges WHERE kind = ? AND status = 'queued' AND due_at <= ? ORDER BY due_at", (REMIND, at))
        claimed: list[Nudge] = []
        for row in rows:
            async with self.db.transaction() as conn:
                cursor = await conn.execute("UPDATE atlas_nudges SET status = 'shown', shown_at = ? WHERE id = ? AND status = 'queued'", (at, row["id"]))
                won = cursor.rowcount == 1
                await cursor.close()
            if not won:
                continue
            due = _when(row["due_at"])
            if due is not None and now - due > grace:
                await self.db.execute("UPDATE atlas_nudges SET status = 'expired', decided_at = ? WHERE id = ?", (at, row["id"]))
                continue
            nudge = await self.get(str(row["id"]))
            if nudge is not None:
                claimed.append(nudge)
        return claimed


Deliver = Callable[[Nudge, bool], Awaitable[dict[str, Any]]]
"""Shows a nudge outside Today (a notification); the flag says whether it may leave the app now."""


def title_of(found: Found, lang: str, *, outside: bool = False) -> str:
    """The nudge's words. A page that may not be named outside the mode is still named here: the title is
    shown on Today, inside the mode; whether a notification may say it is decided where it is posted.
    ``outside`` names a date by its page's title rather than the compiler's words about it, which may
    quote someone else."""
    page = found.pages[0] if found.pages else {"title": "", "slug": ""}
    kind = found.candidate.kind
    if kind == "date":
        months = render("atlas.brief.months", lang).split(",")
        day = found.action.get("day", "")
        shown = f"{int(day[8:10])} {months[int(day[5:7]) - 1]}" if len(day) >= 10 else day
        return render("atlas.nudge.date", lang, day=shown, title=page["title"] if outside else found.body or page["title"])
    if kind == "synthesis":
        return render("atlas.nudge.synthesis", lang, title=found.action.get("title") or page["title"], n=len(found.pages))
    if kind == "contradiction":
        return render("atlas.nudge.contradiction", lang, title=page["title"], other=found.pages[1]["title"] if len(found.pages) > 1 else "")
    return render(f"atlas.nudge.{kind}", lang, title=page["title"])


async def scan_nudges(ctx: RunContext, *, book: NudgeBook, settings: Callable[[], Mapping[str, Any]], deliver: Deliver) -> JobResult:
    """The ``nudge_scan`` job: code only, so it never asks the budget for anything."""
    found = settings()
    tally = await book.scan(ctx.now, zone=str(found.get("zone") or ""), quiet_hours=str(found.get("quiet_hours") or ""),
                            policy=Policy(per_day=int(found.get("per_day", 3)), repeat_days=int(found.get("repeat_days", 30))),
                            lang=str(found.get("lang") or ""), deliver=deliver, run_id=ctx.run_id)
    if not any(tally.values()):
        return JobResult("idle", say(ctx.lang, "run.idle"))
    return JobResult("done", say(ctx.lang, "nudges.done", shown=tally.get("shown", 0), queued=tally.get("queued", 0)))
