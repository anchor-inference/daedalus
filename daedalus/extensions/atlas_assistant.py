"""Atlas speaking first: its suggestions, the morning brief and the reminders the operator asked for, delivered.

The rows and the rules live in :mod:`daedalus.atlas.nudges` and :mod:`daedalus.atlas.brief`; this module is
what they need of the host. It posts their notifications, answers a notification's buttons (in the Inbox,
on a lock screen and in Telegram), registers the background jobs on the mode's ``Life``, fires reminders on
the scheduler's tick, and answers Today's routes (:mod:`daedalus.extensions.api_atlas_today`).

Three rules hold here and nowhere else:

- **Nothing pings the phone by default.** Suggestions and the brief post in category ``assistant``, whose
  matrix row is in-app only; the brief's own channels are the mode's ``brief_telegram`` and ``brief_push``,
  both off. Only a reminder the operator asked for uses ``reminder``, which reaches his phone because he
  asked for that one thing.
- **A sensitive page is never named outside the mode.** A suggestion or a reminder that names a page
  which is not ordinary (normal, none of the host's roles, not archived) posts "Atlas has a suggestion" or
  "Atlas reminder" with no body; the words stay on Today. The brief's notification says only that the brief
  is ready (in the Inbox and on a push); the Telegram message, when chosen, carries
  :func:`daedalus.atlas.brief.outside_brief` and never the in-app text. Inside quiet hours, when the brief
  goes outside the app, its notification waits for their end instead of being lost (Today shows it at once).
- **"Do it" never acts outside the wiki unseen.** Opening a page, asking the assistant and collecting pages
  into a hub stay inside it. A date's "Add to calendar" is put among the buttons under the conversation (the
  ``SuggestNext`` path), with its title and day, and is booked only when that button is pressed.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote

from daedalus.atlas import brief as atlas_brief
from daedalus.atlas import review as atlas_review
from daedalus.atlas.model import Brief, JobResult, Nudge, RunContext
from daedalus.atlas.nudges import NudgeBook, nudge_dict, ordinary, scan_nudges
from daedalus.atlas.words import day_title, say
from daedalus.config import NotifyCells
from daedalus.extensions.api_atlas_chat import archivist_of
from daedalus.extensions.atlas import atlas_service
from daedalus.extensions.notifications import Action, ActionOutcome, ActionRefused, ActionRequest, Draft
from daedalus.host.notify_routing import in_quiet_hours
from daedalus.host.notify_text import render
from daedalus.tools.atlas_helpers import helper_spend

if TYPE_CHECKING:
    from daedalus.app import Application
    from daedalus.extensions.atlas import AtlasService

logger = logging.getLogger(__name__)

REF = "atlas-nudge"
"""``request_ref`` prefix of a suggestion's notification: ``atlas-nudge:<nudge id>:``."""
HOOK = "atlas_assistant"
GRACE = timedelta(hours=1)
"""How late a reminder may still fire: a restart or a sleeping machine, not an outage (as the calendar's)."""
JOBS = ("nudge_scan", "brief_prepare", "brief_publish", "weekly_review")
PUBLISHED_KEY = "atlas.brief.published"
"""kv: the local day the brief was last posted for, so a second publish the same day posts nothing."""
OUTSIDE_PENDING_KEY = "atlas.brief.outside_pending"
"""kv: the day of a brief published inside quiet hours whose notification (with its Telegram message or push) is owed."""


def _wiki_link(slug: str) -> str:
    return f"/app/atlas/wiki/{quote(slug, safe='')}"


class Assistant:
    """The host's side of the suggestions, the brief and the reminders."""

    def __init__(self, app: Application) -> None:
        self.app = app
        self.book = NudgeBook(app.db)
        self._registered: int | None = None
        self._acting: dict[str, asyncio.Lock] = {}

    # -- what the rules read of the host

    def service(self) -> AtlasService | None:
        return atlas_service(self.app)

    def language(self) -> str:
        """The operator's language setting (the one the wiki writes in), so a suggestion's title and the brief
        read in his language. Before, it was the language of whichever window reported last, and a nudge scanned
        before any window reported came out in English on a Russian installation, never to change."""
        chosen = str(getattr(getattr(self.app.config, "translation", None), "operator_language", "") or "").strip().lower()[:2]
        if chosen:
            return chosen
        notifications = self.app.notifications
        return notifications.language() if notifications is not None else ""

    def zone(self) -> str:
        presence = getattr(self.app.manager, "presence", None) if self.app.manager is not None else None
        return presence.locale()[1] if presence is not None else ""

    def settings(self) -> dict[str, Any]:
        atlas = self.app.config.atlas
        return {"zone": self.zone(), "quiet_hours": self.app.config.notifications.quiet_hours, "per_day": atlas.nudges_per_day,
                "repeat_days": atlas.nudge_repeat_days, "lang": self.language()}

    async def _publish(self, event: str, payload: dict[str, Any]) -> None:
        if self.app.manager is not None:
            try:
                await self.app.manager.bus.publish(event, payload)
            except Exception:  # noqa: BLE001 — Today refetches on its next open either way
                logger.warning("atlas: %s not announced", event, exc_info=True)

    # -- the jobs

    def register_jobs(self, service: Any) -> None:
        """Put the three jobs on the mode's background work. Called on every tick, so a mode switched off
        and on again (a new service, a new ``Life``) gets them again without a restart."""
        life = getattr(service, "life", None)
        if life is None or self._registered == id(life):
            return
        life.register("nudge_scan", needs_model=False, run=self.scan)
        life.register("brief_prepare", needs_model=False, run=self.prepare_brief)
        life.register("brief_publish", needs_model=False, run=self.publish_brief)
        life.register("weekly_review", needs_model=False, run=self.weekly_review)
        self._registered = id(life)

    async def scan(self, ctx: RunContext) -> JobResult:
        return await scan_nudges(ctx, book=self.book, settings=self.settings, deliver=self.deliver)

    async def tick(self, now: datetime) -> None:
        """The scheduler's tick: reminders fire at their minute whatever the background work is doing."""
        service = self.service()
        if service is None:
            return
        self.register_jobs(service)
        try:
            await self.fire_reminders(now)
        except Exception:  # noqa: BLE001 — tried again on the next tick
            logger.exception("atlas: reminders not fired")
        try:
            await self.deliver_owed_brief(now)
        except Exception:  # noqa: BLE001 — tried again on the next tick
            logger.exception("atlas: the brief held over quiet hours not delivered")

    # -- delivery

    async def deliver(self, nudge: Nudge, outside: bool) -> dict[str, Any]:
        """A shown suggestion as an Inbox entry in category ``assistant``, with its three buttons.

        ``outside`` false (quiet hours) needs nothing extra here: the router holds back every channel but
        the app inside quiet hours, for this category as for every other."""
        notifications = self.app.notifications
        if notifications is None:
            return {"skipped": "no notifications"}
        lang = self.language()
        named = all(ordinary(page) for page in nudge.pages)
        # The body (a date's or a thread's own words) stays on Today: it is the compiler's reading of the
        # operator's text and may quote someone else; a notification names the page and no more.
        title = str(nudge.action.get("outside_title") or nudge.title) if named else render("atlas.nudge.private", lang)
        body = ""
        view = await notifications.post(Draft(
            "assistant", title, body, kind=f"atlas_{nudge.kind}", link=f"/app/atlas?nudge={nudge.id}",
            actions=(Action("do", render("atlas.nudge.do", lang), "primary", quick=True), Action("later", render("atlas.nudge.later", lang), quick=True),
                     Action("never", render("atlas.nudge.never", lang), "ghost")),
            request_ref=f"{REF}:{nudge.id}:", dedupe_key=f"{REF}:{nudge.id}", source="atlas",
        ))
        await self._publish("atlas.nudge", {"id": nudge.id, "status": nudge.status})
        await self._publish("atlas.today", {"changed": True})
        return {"notification": view["id"] if view else None, "outside": outside, "named": named}

    async def fire_reminders(self, now: datetime | None = None) -> int:
        """Post every reminder whose moment came, once: each is claimed before it is posted."""
        now = now or datetime.now(UTC)
        notifications = self.app.notifications
        if notifications is None:
            return 0
        lang = self.language()
        posted = 0
        for nudge in await self.book.claim_due_reminders(now, grace=GRACE):
            page = await atlas_brief.live_page(self.app.db, nudge.pages[0]["slug"]) if nudge.pages else None
            reminder_id = nudge.action.get("reminder_id")
            if reminder_id:
                await self.app.db.execute("UPDATE atlas_reminders SET status = 'fired', fired_at = ? WHERE id = ?", (now.isoformat(), reminder_id))
            private = page is not None and not ordinary(page)
            try:
                await notifications.post(Draft(
                    "reminder", render("atlas.reminder.private", lang) if private else nudge.title,
                    "" if private or page is None else page["title"], kind="atlas_reminder",
                    link=_wiki_link(page["slug"]) if page else "/app/atlas", dedupe_key=f"atlas-remind:{nudge.id}", source="atlas",
                ))
                posted += 1
            except Exception:  # noqa: BLE001 — one undeliverable reminder must not stop the others
                logger.exception("atlas: reminder %s not posted", nudge.id)
        if posted:
            await self._publish("atlas.today", {"changed": True})
        return posted

    # -- the brief

    async def latest_brief(self) -> Brief | None:
        return atlas_brief.brief_from(await self.app.db.kv_get(atlas_brief.KV_KEY, None))

    async def regenerate(self, now: datetime | None = None, *, service: Any = None) -> Brief:
        """Gather the brief again and keep it; ``service`` is the one a background run was handed, if any."""
        service = service or self.service()
        if service is None:
            raise LookupError("Atlas is not running")
        now = now or datetime.now(UTC)
        items = await atlas_brief.gather(service, now=now, zone=self.zone())
        made = atlas_brief.build(items, now=now, zone=self.zone(), lang=self.language())
        await self.app.db.kv_set(atlas_brief.KV_KEY, atlas_brief.brief_dict(made))
        await self._publish("atlas.today", {"changed": True})
        return made

    async def prepare_brief(self, ctx: RunContext) -> JobResult:
        if not self.app.config.atlas.brief:
            return JobResult("idle")
        made = await self.regenerate(ctx.now, service=ctx.service)
        return JobResult("done", say(self.language(), "brief.prepared", day=day_title(date.fromisoformat(made.date), self.language()), n=len(made.items)))

    async def publish_brief(self, ctx: RunContext) -> JobResult:
        """Post the brief once for its day: Today's notification, and Telegram or a push only when chosen."""
        atlas = self.app.config.atlas
        if not atlas.brief or self.app.notifications is None:
            return JobResult("idle")
        day = atlas_brief.build([], now=ctx.now, zone=self.zone(), lang="").date
        if await self.app.db.kv_get(PUBLISHED_KEY, "") == day:
            return JobResult("idle")
        made = await self.latest_brief()
        if made is None or made.date != day:
            made = await self.regenerate(ctx.now, service=ctx.service)
        await self.app.db.kv_set(PUBLISHED_KEY, day)
        if not [item for item in made.items if item["section"] != "overnight"]:
            # Nothing needs him: Today says so, and nothing is posted.
            return JobResult("done", say(self.language(), "brief.empty", day=day_title(date.fromisoformat(made.date), self.language())))
        if (atlas.brief_push or atlas.brief_telegram) and self._quiet(ctx.now):
            # Quiet hours hold the phone back; before, the brief's Telegram message and push were simply lost for
            # that day. Today shows the brief at once; its notification (Inbox, push, Telegram) is owed until the
            # quiet hours end. Posting the Inbox row now and the push later would not work: the router takes the
            # later post for a repeat of the open row and sounds nothing.
            await self.app.db.kv_set(OUTSIDE_PENDING_KEY, made.date)
            await self._publish("atlas.today", {"changed": True})
            return JobResult("done", say(self.language(), "brief.quiet", day=day_title(date.fromisoformat(made.date), self.language())))
        await self._post_brief(made, push=atlas.brief_push)
        if atlas.brief_telegram:
            await self.app.notifications.tell_telegram(render("atlas.brief.ready", self.language()), atlas_brief.outside_brief(made, self.language()))
        await self._publish("atlas.today", {"changed": True})
        return JobResult("done", say(self.language(), "brief.posted", day=day_title(date.fromisoformat(made.date), self.language())))

    def _quiet(self, now: datetime) -> bool:
        return in_quiet_hours(self.app.config.notifications.quiet_hours, self.zone(), now)

    async def _post_brief(self, made: Brief, *, push: bool) -> None:
        """The brief's notification: in the Inbox always, on a push when chosen, and saying only that the brief is
        ready. The text is on Today; a push used to carry it, past the lock screen. Telegram is not among the
        cells: its message carries the outside text and is sent apart (:meth:`NotificationService.tell_telegram`)."""
        notifications = self.app.notifications
        if notifications is None:
            return
        cells = NotifyCells(in_app="on", push="on" if push else "off", desktop="off", telegram="off")
        await notifications.post(Draft(
            "assistant", render("atlas.brief.ready", self.language()), "", kind="atlas_brief", link="/app/atlas",
            dedupe_key=f"atlas-brief:{made.date}", source="atlas", cells=cells,
        ))

    async def deliver_owed_brief(self, now: datetime) -> bool:
        """At the first tick after quiet hours, the brief's notification held back by them; nothing once its day
        passed (the next brief is on its way)."""
        owed = await self.app.db.kv_get(OUTSIDE_PENDING_KEY, "")
        if not owed or self._quiet(now) or self.app.notifications is None:
            return False
        await self.app.db.execute("DELETE FROM kv WHERE key = ?", (OUTSIDE_PENDING_KEY,))
        made = await self.latest_brief()
        today = atlas_brief.build([], now=now, zone=self.zone(), lang="").date
        if made is None or made.date != owed or owed != today:
            return False
        atlas = self.app.config.atlas
        await self._post_brief(made, push=atlas.brief_push)
        if atlas.brief_telegram:
            await self.app.notifications.tell_telegram(render("atlas.brief.ready", self.language()), atlas_brief.outside_brief(made, self.language()))
        return True

    async def weekly_review(self, ctx: RunContext) -> JobResult:
        """The week on Today, counted by code (no model call), and one Inbox entry saying it is there. Its
        notification has no text and no channels of its own: the category's matrix keeps it in the app unless the
        operator turned more on. A week with nothing in it is not posted."""
        made = await atlas_review.gather_week(self.app.db, now=ctx.now)
        if atlas_review.empty(made):
            return JobResult("idle", say(self.language(), "run.idle"))
        await self.app.db.kv_set(atlas_review.KV_KEY, made)
        if self.app.notifications is not None:
            await self.app.notifications.post(Draft(
                "assistant", render("atlas.review.ready", self.language()), "", kind="atlas_review", link="/app/atlas",
                dedupe_key=f"atlas-review:{made['to']}", source="atlas",
            ))
        await self._publish("atlas.today", {"changed": True})
        added = made["added"]
        return JobResult("done", say(self.language(), "review.done", day=day_title(date.fromisoformat(made["to"]), self.language()), pages=added["pages"],
                                     episodes=added["episodes"], threads=len(made["threads"])))

    async def offer_telegram(self) -> bool:
        """Whether Today offers, this once, to send the brief to Telegram: a bot is bound, it is off, never answered."""
        notifications = self.app.notifications
        if self.app.config.atlas.brief_telegram or notifications is None or not notifications.telegram_bound():
            return False
        return not await self.app.db.kv_get(atlas_brief.OFFER_KEY, False)

    async def answer_offer(self, on: bool) -> None:
        await self.app.db.kv_set(atlas_brief.OFFER_KEY, True)
        if on and not self.app.config.atlas.brief_telegram:
            config = self.app.config
            await self.app.save_config(config.model_copy(update={"atlas": config.atlas.model_copy(update={"brief_telegram": True})}))

    # -- the answers

    async def act(self, nudge_id: str, choice: Literal["do", "later", "never"], *, via: str = "app", from_notification: bool = False) -> dict[str, Any]:
        """Do it, Later or Never about this, from Today, the Inbox, a lock screen or Telegram; the first answer wins.

        Raises ``LookupError`` (no such suggestion) and ``ValueError`` (already answered). "Do it" is done
        before it is recorded, under one lock per suggestion: a hub page that could not be written leaves the
        suggestion waiting rather than marked done with nothing done, and two taps cannot both do it."""
        async with self._acting.setdefault(nudge_id, asyncio.Lock()):
            current = await self.book.get(nudge_id)
            if current is None or current.kind == "remind":
                raise LookupError(nudge_id)
            if current.status not in ("shown", "queued"):
                raise ValueError(f"already answered: {current.status}")
            result = await self._do(current) if choice == "do" else None
            nudge, learned = await self.book.decide(nudge_id, choice, datetime.now(UTC))
        resolution = render({"do": "atlas.nudge.done", "later": "atlas.nudge.put_off", "never": "atlas.nudge.muted"}[choice], self.language())
        if not from_notification and self.app.notifications is not None:
            await self.app.notifications.resolve(f"{REF}:{nudge.id}:", resolution, via=via)
        await self._publish("atlas.nudge", {"id": nudge.id, "status": nudge.status})
        await self._publish("atlas.today", {"changed": True})
        shown: dict[str, Any] = {"nudge": nudge_dict(nudge), "resolution": resolution}
        if learned:
            shown["learned"] = learned
        if result is not None:
            shown["result"] = result
        return shown

    async def _do(self, nudge: Nudge) -> dict[str, Any]:
        action = nudge.action
        kind = action.get("type")
        office = archivist_of(self.app)
        if kind == "ask" and office is not None and self.app.manager is not None:
            session_id = await office.ensure()
            page = next((p for p in nudge.pages if p["slug"] == action.get("page")), nudge.pages[0] if nudge.pages else None)
            text = render("atlas.nudge.ask.thread", self.language(), slug=page["slug"] if page else "", title=page["title"] if page else nudge.title)
            await self.app.manager.submit(session_id, text, as_answer=False, origin="operator", via="app")
            return {"type": "asked", "session_id": session_id, "link": "/app/atlas"}
        if kind == "collect":
            return await self._collect(nudge)
        link = str(action.get("link") or "/app/atlas")
        result: dict[str, Any] = {"type": "opened", "link": link}
        calendar = action.get("calendar")
        service = self.service()
        if calendar and office is not None and service is not None:
            # Offered, not booked: the button under the conversation names the day and the title, and the
            # existing route books it only when he presses it.
            session_id = await office.ensure()
            current = await service.offered(session_id) or {"actions": [], "at": datetime.now(UTC).isoformat(timespec="seconds")}
            offered = {"id": f"n{nudge.id[:10]}", "kind": "calendar", "title": str(calendar["title"])[:120], "date": str(calendar["date"]),
                       "page": str(calendar["page"]), "done": None}
            actions = [a for a in current["actions"] if a["id"] != offered["id"]] + [offered]
            await service.offer(session_id, {"actions": actions[-3:], "at": current["at"]})
            result |= {"session_id": session_id, "offered": [offered]}
        return result

    async def _collect(self, nudge: Nudge) -> dict[str, Any]:
        """One provisional hub page linking the pages of a subject, and those pages moved under it: all in the wiki."""
        service = self.service()
        if service is None:
            raise LookupError("Atlas is not running")
        slugs = [str(s) for s in nudge.action.get("pages") or [p["slug"] for p in nudge.pages]]
        title = str(nudge.action.get("title") or nudge.title)[:120]
        lines = [render("atlas.nudge.hub", self.language()), ""] + [f"- [[{slug}]]" for slug in slugs]
        hub = await service.create_page(title=title, kind="concept", body_md="\n".join(lines), actor="agent", reason="collected from a suggestion the operator accepted")
        for slug in slugs:
            try:
                await service.store.reshape_node(slug, "move", actor="agent", reason=f"collected under [[{hub['slug']}]]", parent=hub["slug"])
            except Exception:  # noqa: BLE001 — the hub links every page either way; a page that cannot move stays where it is
                logger.warning("atlas: %s not moved under %s", slug, hub["slug"], exc_info=True)
        return {"type": "collected", "link": _wiki_link(hub["slug"]), "slug": hub["slug"]}

    async def resolve_action(self, request: ActionRequest) -> ActionOutcome:
        """A suggestion's button pressed on its notification: ``atlas-nudge:<id>:`` with ``do``, ``later`` or ``never``."""
        if request.action not in ("do", "later", "never"):
            raise ActionRefused(f"this suggestion offers no {request.action!r}")
        try:
            shown = await self.act(request.scope, request.action, via=request.via, from_notification=True)  # type: ignore[arg-type]
        except LookupError:
            raise ActionRefused("this suggestion is gone") from None
        except ValueError as exc:
            raise ActionRefused(str(exc)) from None
        return ActionOutcome(shown["resolution"])

    # -- Today

    async def today(self) -> dict[str, Any]:
        service = self.service()
        if service is None:
            raise LookupError("Atlas is not running")
        db = self.app.db
        made = await self.latest_brief()
        lang = self.language()
        nudges = [nudge_dict(n) for n in await self.book.listing()]
        run = await db.fetchone("SELECT id, finished_at, summary FROM atlas_runs WHERE status = 'done' ORDER BY finished_at DESC LIMIT 1")
        did = None
        if run is not None:
            entries = await db.fetchall("SELECT id, at, action, summary FROM atlas_journal WHERE run_id = ? ORDER BY at DESC LIMIT 3", (run["id"],))
            did = {"run_id": str(run["id"]), "at": str(run["finished_at"] or ""), "summary": str(run["summary"]),
                   "entries": [{"id": str(e["id"]), "at": str(e["at"]), "action": str(e["action"]), "summary": str(e["summary"])} for e in entries]}
        unsettled = await db.fetchone("SELECT count(*) AS n FROM atlas_nodes WHERE settled = 0 AND deleted_at IS NULL")
        since = (datetime.now(UTC) - timedelta(hours=24)).isoformat()
        life = await db.fetchone("SELECT coalesce(sum(cost_usd), 0) AS usd FROM usage_events WHERE purpose LIKE 'atlas.life%' AND at >= ?", (since,))
        compile_today = (await service.store.atlas_spend_since(datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()))["usd"]
        atlas = self.app.config.atlas
        next_run = getattr(service.life, "next_run_at", None)
        if callable(next_run):
            next_run = await next_run()
        return {
            "brief": atlas_brief.brief_dict(made, lang=lang, offer_telegram=await self.offer_telegram()) if made is not None else None,
            "review": atlas_review.current(await db.kv_get(atlas_review.KV_KEY, None), now=datetime.now(UTC),
                                           muted=frozenset(m["subject"] for m in await self.book.mutes())),
            "nudges": nudges,
            "did": did,
            "state": {
                "compiling": service.compiling, "unsettled": int(unsettled["n"]) if unsettled else 0,
                "spend": {"compile_today": compile_today, "life_24h": float(life["usd"]) if life else 0.0,
                          "helpers_24h": (await helper_spend(db))["usd"],
                          "caps": {"compile": atlas.usd_per_day, "life": atlas.life_usd_per_day, "helpers": atlas.helpers_usd_per_day}},
                "next_run_at": next_run,
            },
        }


def assistant_of(app: Application) -> Assistant | None:
    found = app.extensions.get(HOOK)
    return found if isinstance(found, Assistant) else None


async def install(app: Application) -> list[asyncio.Task[None]]:
    assistant = Assistant(app)
    app.extensions[HOOK] = assistant
    if app.notifications is not None:
        app.notifications.register_resolver(REF, assistant.resolve_action)
    periodic = getattr(app.extensions.get("scheduler"), "periodic", None)
    if isinstance(periodic, list):
        periodic.append(assistant.tick)
    return []


__all__ = ["GRACE", "HOOK", "JOBS", "REF", "Assistant", "assistant_of", "install"]
