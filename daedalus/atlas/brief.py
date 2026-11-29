"""The morning brief on Today, and the reduced form of it that may leave the machine.

The brief is gathered by code from what the wiki and the operator's own calendar already hold: the dates of
this week (his notes' dates, calendar events, planner tasks due), the reminders he asked for that fall in
it, the open threads he wrote to himself and never closed, and one line of what was reorganised overnight.
Every item is structured (:attr:`Brief.items`), and each page an item names carries its sensitivity and role,
because the in-app text and the text sent to Telegram are two different things built from the same items.

:func:`outside_brief` is the second one. It is built from the items and never from ``text_md``, so nothing
the in-app text says can reach it by accident. It may carry the date and a count line, titles of ordinary
pages, a date's ``what`` only when its page is ordinary, reminder titles only when their page is ordinary
(otherwise "1 private reminder"), and the overnight line as counts. It never carries a page body, a quote,
the profile, a private or sensitive title, a calendar event's or a task's title (those are not pages, and
"ordinary" is a property only a page has), or a memory line.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

from daedalus.atlas.model import Brief
from daedalus.atlas.nudges import next_on, ordinary, zone_of
from daedalus.host.notify_text import render
from daedalus.stores.calendar import CalendarStore
from daedalus.stores.planner import PlannerStore

logger = logging.getLogger(__name__)

KV_KEY = "atlas.brief"
"""kv: the latest brief, as :func:`brief_dict` writes it."""
OFFER_KEY = "atlas.brief.telegram_offered"
"""kv: set once the brief's one-time "send this to Telegram" offer was answered either way."""
WEEK_DAYS = 7
THREADS_MAX = 8
ITEMS_PER_SECTION = 12
OUTSIDE_TITLE_MAX = 80


def page_ref(row: Mapping[str, Any]) -> dict[str, Any]:
    """What an item says about its page: enough for the outside rule, never the body."""
    return {
        "slug": str(row["slug"]), "title": str(row["title"]),
        "sensitivity": str(row["sensitivity"] or "normal"), "role": str(row["role"] or "") if "role" in row.keys() else "",
        "archived": bool(row["archived_at"]) if "archived_at" in row.keys() else False,
    }


async def live_page(db: Any, slug: str) -> dict[str, Any] | None:
    """The page as it is now: a reminder made on an ordinary page that was marked sensitive since is sensitive."""
    row = await db.fetchone("SELECT slug, title, sensitivity, role, archived_at FROM atlas_nodes WHERE slug = ? AND deleted_at IS NULL", (slug,))
    return page_ref(row) if row is not None else None


async def gather(service: Any, *, now: datetime, zone: str) -> list[dict[str, Any]]:
    """Every item of the brief for the local day of ``now`` and the six after it."""
    tz = zone_of(zone)
    today = now.astimezone(tz).date()
    last = today + timedelta(days=WEEK_DAYS - 1)
    db = service.store.db
    items: list[dict[str, Any]] = []
    for row in await db.fetchall(
        "SELECT d.on_date, d.what, d.yearly, n.slug, n.title, n.sensitivity, n.role, n.archived_at FROM atlas_dates d"
        " JOIN atlas_nodes n ON n.slug = d.node_slug WHERE n.deleted_at IS NULL ORDER BY d.on_date",
    ):
        on = next_on(str(row["on_date"]), bool(row["yearly"]), today)
        if on is None or not today <= on <= last:
            continue
        items.append({"section": "date", "on": on.isoformat(), "what": str(row["what"] or ""), "yearly": bool(row["yearly"]), "page": page_ref(row)})
    items.extend(await _calendar(db, today, last, tz))
    for row in await db.fetchall(
        "SELECT r.id, r.title, r.due_at, r.pages_json FROM atlas_nudges r WHERE r.kind = 'remind' AND r.status = 'queued'"
        " AND r.due_at >= ? AND r.due_at < ? ORDER BY r.due_at",
        (datetime.combine(today, datetime.min.time(), tz).astimezone(UTC).isoformat(),
         datetime.combine(last + timedelta(days=1), datetime.min.time(), tz).astimezone(UTC).isoformat()),
    ):
        pages = json.loads(row["pages_json"] or "[]")
        page = await live_page(db, str(pages[0]["slug"])) if pages else None
        items.append({"section": "reminder", "at": str(row["due_at"]), "text": str(row["title"]), "page": page})
    for row in await db.fetchall(
        "SELECT slug, title, sensitivity, role, archived_at, updated_at, json_extract(frontmatter_json, '$.thread.what') AS what,"
        " json_extract(frontmatter_json, '$.thread.since') AS since FROM atlas_nodes WHERE deleted_at IS NULL AND archived_at IS NULL"
        " AND json_extract(frontmatter_json, '$.thread.open') IN (1, 'true') ORDER BY updated_at LIMIT ?",
        (THREADS_MAX,),
    ):
        items.append({"section": "thread", "what": str(row["what"] or ""), "since": str(row["since"] or row["updated_at"])[:10], "page": page_ref(row)})
    overnight = await _overnight(db, now)
    if overnight:
        items.append({"section": "overnight", "counts": overnight})
    return items


async def _calendar(db: Any, first: date, last: date, tz: Any) -> list[dict[str, Any]]:
    """Calendar events and planner tasks of the week, as dated items with no page."""
    found: list[dict[str, Any]] = []
    start = datetime.combine(first, datetime.min.time(), tz).astimezone(UTC).isoformat()
    end = datetime.combine(last + timedelta(days=1), datetime.min.time(), tz).astimezone(UTC).isoformat()
    try:
        calendars = [str(row["id"]) for row in await db.fetchall("SELECT id FROM calendars")]
        if calendars:
            for event in (await CalendarStore(db).occurrences(start, end, calendars, include_hidden_groups=True))[:ITEMS_PER_SECTION]:
                on = event.get("start_date") or str(event["start_at"])[:10]
                found.append({"section": "event", "on": on, "title": str(event["title"]), "source": "calendar"})
        for task in (await PlannerStore(db).tasks(start=start, end=end))[:ITEMS_PER_SECTION]:
            if task.get("done_at"):
                continue
            found.append({"section": "event", "on": str(task.get("due_date") or str(task.get("scheduled_start") or "")[:10]),
                          "title": str(task["title"]), "source": "planner"})
    except Exception:  # noqa: BLE001 — a brief without the calendar beats no brief
        logger.warning("atlas brief: the calendar could not be read", exc_info=True)
    return found


async def _overnight(db: Any, now: datetime) -> dict[str, int]:
    """What the background work did in the last day, as counts by action: the one overnight line."""
    since = (now - timedelta(hours=24)).isoformat()
    rows = await db.fetchall("SELECT action, count(*) AS n FROM atlas_journal WHERE at >= ? AND undone_at IS NULL GROUP BY action", (since,))
    return {str(row["action"]): int(row["n"]) for row in rows}


def counts(items: Sequence[Mapping[str, Any]]) -> Counter[str]:
    return Counter(str(item["section"]) for item in items)


def headline(items: Sequence[Mapping[str, Any]], lang: str) -> str:
    """The one line the collapsed Today card shows, counts only, so it is the same inside and out."""
    found = counts(items)
    parts = []
    dated = found["date"] + found["event"]
    if dated:
        parts.append(render("atlas.brief.count.dates", lang, n=dated))
    if found["reminder"]:
        parts.append(render("atlas.brief.count.reminders", lang, n=found["reminder"]))
    if found["thread"]:
        parts.append(render("atlas.brief.count.threads", lang, n=found["thread"]))
    return " · ".join(parts) or render("atlas.brief.nothing", lang)


def _day(on: str, lang: str) -> str:
    try:
        value = date.fromisoformat(on[:10])
    except ValueError:
        return on
    months = render("atlas.brief.months", lang).split(",")
    return f"{value.day} {months[value.month - 1]}"


def text_md(items: Sequence[Mapping[str, Any]], day: str, lang: str) -> str:
    """The brief as the app shows it, inside the mode: every item, sensitive pages included, linked."""
    lines = [f"**{render('atlas.brief.title', lang, day=_day(day, lang))}** · {headline(items, lang)}"]
    dated = sorted((i for i in items if i["section"] in ("date", "event")), key=lambda i: str(i["on"]))
    if dated:
        lines += ["", f"**{render('atlas.brief.section.dates', lang)}**"]
        for item in dated[:ITEMS_PER_SECTION]:
            if item["section"] == "date":
                page = item["page"]
                lines.append(f"- {_day(item['on'], lang)} — {item['what'] or page['title']} ([[{page['slug']}]])")
            else:
                lines.append(f"- {_day(item['on'], lang)} — {item['title']}")
    reminders = [i for i in items if i["section"] == "reminder"]
    if reminders:
        lines += ["", f"**{render('atlas.brief.section.reminders', lang)}**"]
        lines += [f"- {_day(i['at'], lang)} — {i['text']}" + (f" ([[{i['page']['slug']}]])" if i.get("page") else "") for i in reminders[:ITEMS_PER_SECTION]]
    threads = [i for i in items if i["section"] == "thread"]
    if threads:
        lines += ["", f"**{render('atlas.brief.section.threads', lang)}**"]
        lines += [f"- {i['what'] or i['page']['title']} ([[{i['page']['slug']}]])" for i in threads]
    overnight = next((i for i in items if i["section"] == "overnight"), None)
    if overnight:
        lines += ["", overnight_line(overnight["counts"], lang)]
    return "\n".join(lines)


def overnight_line(found: Mapping[str, int], lang: str) -> str:
    total = sum(found.values())
    return render("atlas.brief.overnight", lang, n=total)


def outside_brief(brief: Brief, lang: str = "") -> str:
    """The brief as it may leave the machine (Telegram): built from the items alone, under the rules above."""
    items = brief.items
    lines = [f"{render('atlas.brief.title', lang, day=_day(brief.date, lang))} · {headline(items, lang)}"]
    private_dates = 0
    dated: list[str] = []
    for item in sorted((i for i in items if i["section"] == "date"), key=lambda i: str(i["on"])):
        if ordinary(item.get("page")):
            title = item["page"]["title"][:OUTSIDE_TITLE_MAX]
            what = str(item.get("what") or "")[:OUTSIDE_TITLE_MAX]
            shown = f"{what} ({title})" if what and what != title else title
            dated.append(f"• {_day(item['on'], lang)} — {shown}")
        else:
            private_dates += 1
    events = sum(1 for i in items if i["section"] == "event")
    if dated or private_dates or events:
        lines.append("")
        lines += dated
        if private_dates:
            lines.append("• " + render("atlas.brief.private_dates", lang, n=private_dates))
        if events:
            lines.append("• " + render("atlas.brief.events", lang, n=events))
    reminders = [i for i in items if i["section"] == "reminder"]
    if reminders:
        lines.append("")
        hidden = 0
        for item in reminders:
            if ordinary(item.get("page")):
                lines.append(f"• {_day(item['at'], lang)} — {item['page']['title'][:OUTSIDE_TITLE_MAX]}")
            else:
                hidden += 1
        if hidden:
            lines.append("• " + render("atlas.brief.private_reminders", lang, n=hidden))
    threads = [i for i in items if i["section"] == "thread"]
    if threads:
        shown = [i["page"]["title"][:OUTSIDE_TITLE_MAX] for i in threads if ordinary(i.get("page"))]
        lines.append("")
        lines.append(render("atlas.brief.section.threads", lang) + ": " + (", ".join(shown) if shown else str(len(threads))))
        if shown and len(shown) < len(threads):
            lines[-1] += " " + render("atlas.brief.and_private", lang, n=len(threads) - len(shown))
    overnight = next((i for i in items if i["section"] == "overnight"), None)
    if overnight:
        lines += ["", overnight_line(overnight["counts"], lang)]
    return "\n".join(lines)


def brief_dict(brief: Brief, *, lang: str = "", offer_telegram: bool = False) -> dict[str, Any]:
    """The brief as the routes send it: the model's fields, the headline, and whether Today offers, this
    once, to send it to Telegram as well."""
    return {"date": brief.date, "items": brief.items, "text_md": brief.text_md, "prepared_at": brief.prepared_at,
            "model": brief.model, "cost_usd": brief.cost_usd, "headline": headline(brief.items, lang), "offer_telegram": offer_telegram}


def brief_from(value: Mapping[str, Any] | None) -> Brief | None:
    if not isinstance(value, Mapping) or not value.get("date"):
        return None
    return Brief(date=str(value["date"]), items=list(value.get("items") or []), text_md=str(value.get("text_md") or ""),
                 prepared_at=str(value.get("prepared_at") or ""), model=str(value.get("model") or ""), cost_usd=value.get("cost_usd"))


def build(items: list[dict[str, Any]], *, now: datetime, zone: str, lang: str) -> Brief:
    """The brief from its items, phrased by code: the cost of a brief is no model call at all."""
    day = now.astimezone(zone_of(zone)).date().isoformat()
    return Brief(date=day, items=items, text_md=text_md(items, day, lang), prepared_at=now.isoformat(timespec="seconds"), model="", cost_usd=0.0)


__all__ = ["KV_KEY", "OFFER_KEY", "brief_dict", "brief_from", "build", "gather", "headline", "ordinary", "outside_brief", "text_md"]
