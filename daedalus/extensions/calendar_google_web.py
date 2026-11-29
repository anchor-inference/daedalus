"""Every step that depends on how Google Calendar's own web pages look, and nothing else.

Google offers no way to read or write a calendar with only a signed-in browser: the documented API
wants an OAuth client, and the web app's internal requests are undocumented and change without
notice. So the session is used for as little as possible. It reads the list of calendars and each
calendar's secret iCal address once, from the settings pages; from then on every read goes through
that address, which is a stable public format and needs no session at all. Only writes (create,
change, delete) drive the event editor, and they are off unless the operator turns them on.

Everything here breaks when Google changes its markup. That is why it is all in one file, why each
step has a name the self-test reports, and why the markup it expects is described by
:data:`MARKUP_VERSION` — when a step breaks, this is the one file to read and change.

The browser is the host's own browser contour (:mod:`daedalus.browser.service`), in a group and a
profile that belong to a service owner: the operator signs in through the app's live view of it, the
cookies stay in the browser daemon's profile and never reach the host, and no agent's tool can name
that profile. The host only reads page content (``page.evaluate``) and moves the page
(``page.navigate``), as the operator, which the daemon lets through whoever holds the controls.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol
from urllib.parse import quote, urlencode, urlparse

from daedalus.browser.model import Forbidden, NotFound

MARKUP_VERSION = "2026-11, unverified: list at /calendar/u/0/r/settings, a calendar's at /calendar/u/0/r/settings/calendar/<id>, editor at /calendar/u/0/r/eventedit"
"""The shape of Google Calendar's pages these steps were written against. UNVERIFIED against Google:
the addresses and selectors below were written from memory of the pages and have been run only
against a fake served on loopback (tests/integration/test_calendar_google_web_real.py). The
operator's "check the connection" is the first place a real page is met; until it passes there,
treat every step here as a guess."""

BASE = "https://calendar.google.com"
SIGN_IN_HOSTS = ("accounts.google.com",)
SIGN_IN_PATHS = ("/ServiceLogin", "/v3/signin", "/signin")
"""Where Google sends a browser whose session is gone. The path is checked too, so a page served
from elsewhere (the fake in the tests) is recognised the same way."""
ICAL_ADDRESS = re.compile(r"https://calendar\.google\.com/calendar/ical/[^\s\"'<>]+/private-[0-9a-f]+/basic\.ics")
"""A calendar's secret iCal address as the settings page prints it."""

SELECTORS = {  # Unverified against Google; see MARKUP_VERSION.
    "calendar_list": "[data-calendar-id]",
    "save": "button[aria-label='Save'], [role='button'][jsname='x8hlje']",
    "delete": "button[aria-label='Delete event'], [role='button'][aria-label='Delete']",
    "editor_title": "input[aria-label='Title'], input[aria-label='Add title']",
}
"""What the steps look for on Google's pages. The calendar list is read from the calendar ids the
page carries on each entry; the editor is reached by address, so only the save and delete buttons
and the title field are looked for by markup."""

STEPS = ("open", "signed_in", "calendars", "secret_address", "editor")
"""The steps the self-test walks, in order; the first one that fails is the one reported."""


class SessionExpired(RuntimeError):
    """Google sent the browser to its sign-in page: the session is gone or was challenged."""


class SessionUnavailable(RuntimeError):
    """This installation has no browser daemon to sign in with."""


class StepFailed(RuntimeError):
    """One named step did not find what it expected on Google's page."""

    def __init__(self, step: str, detail: str) -> None:
        super().__init__(f"{step}: {detail}")
        self.step = step
        self.detail = detail


@dataclass(slots=True)
class WebCalendar:
    id: str
    name: str
    color: str = "#34a853"
    writable: bool = True
    primary: bool = False


@dataclass(slots=True)
class WebEvent:
    """What the editor is given. ``marker`` is the line that lets a later read find the event again."""

    title: str
    start_at: str
    end_at: str
    all_day: bool = False
    timezone: str = "UTC"
    description: str = ""
    location: str = ""
    marker: str = ""


@dataclass(slots=True)
class StepReport:
    step: str
    ok: bool
    detail: str = ""


@dataclass(slots=True)
class SelfTest:
    ok: bool
    steps: list[StepReport] = field(default_factory=list)
    markup_version: str = MARKUP_VERSION

    def view(self) -> dict[str, Any]:
        return {"ok": self.ok, "markup_version": self.markup_version, "steps": [{"step": s.step, "ok": s.ok, "detail": s.detail} for s in self.steps]}


class GoogleWeb(Protocol):
    """What the calendar service needs from the signed-in browser. :class:`ContourGoogleWeb` is the
    one implementation; the unit tests use a fake of it."""

    async def open_sign_in(self) -> str:
        """Open Google Calendar in the service's browser and return its group, for the live view."""
        ...

    async def signed_in(self) -> bool:
        """Whether the browser now shows the calendar rather than Google's sign-in."""
        ...

    async def calendars(self) -> list[WebCalendar]: ...
    async def secret_address(self, calendar_id: str) -> str: ...
    async def create(self, calendar_id: str, event: WebEvent) -> None: ...
    async def update(self, calendar_id: str, event_id: str, event: WebEvent) -> None: ...
    async def delete(self, calendar_id: str, event_id: str) -> None: ...
    async def self_test(self) -> SelfTest: ...

    async def forget(self) -> None:
        """Close the browser and delete its profile: the sign-in goes with the connection."""
        ...


def settings_url(calendar_id: str, base: str = BASE) -> str:
    """The settings page of one calendar: its id, base64 without padding, in the path."""
    encoded = base64.urlsafe_b64encode(calendar_id.encode()).decode().rstrip("=")
    return f"{base}/calendar/u/0/r/settings/calendar/{encoded}"


def _stamp(value: str, all_day: bool) -> str:
    moment = datetime.fromisoformat(value).astimezone(UTC)
    return moment.strftime("%Y%m%d") if all_day else moment.strftime("%Y%m%dT%H%M%SZ")


def create_url(calendar_id: str, event: WebEvent, base: str = BASE) -> str:
    """The editor opened already filled in: Google's public "add to calendar" template address,
    which has stayed the same for years, so creating needs only the save button from the markup."""
    details = event.description + (f"\n\n{event.marker}" if event.marker else "")
    query = {
        "action": "TEMPLATE", "text": event.title, "details": details, "location": event.location, "src": calendar_id,
        "dates": f"{_stamp(event.start_at, event.all_day)}/{_stamp(event.end_at, event.all_day)}",
    }
    if not event.all_day:
        query["ctz"] = event.timezone
    return f"{base}/calendar/render?{urlencode(query)}"


def edit_url(calendar_id: str, event_id: str, base: str = BASE) -> str:
    """One existing event's editor: its id and its calendar's, joined by a space, in base64."""
    eid = base64.urlsafe_b64encode(f"{event_id} {calendar_id}".encode()).decode().rstrip("=")
    return f"{base}/calendar/u/0/r/eventedit/{quote(eid)}"


def event_id_of(uid: str) -> str:
    """The id the editor wants, from the UID the iCal feed carries (``<id>@google.com``)."""
    return uid.removesuffix("@google.com")


def _signed_out(url: str) -> bool:
    parsed = urlparse(url)
    return (parsed.hostname or "") in SIGN_IN_HOSTS or parsed.path.startswith(SIGN_IN_PATHS)


LIST_SCRIPT = (
    "JSON.stringify(Array.from(document.querySelectorAll(SELECTOR)).map(item => ({id: item.dataset.calendarId,"
    " name: (item.getAttribute('aria-label') || item.textContent || '').trim(), color: item.dataset.color || '',"
    " writable: item.dataset.access !== 'reader', primary: item.dataset.primary === 'true'})))"
)
CLICK_SCRIPT = "(() => { const found = document.querySelector(SELECTOR); if (!found) return 'missing'; found.click(); return 'clicked'; })()"
ADDRESS_SCRIPT = (
    "JSON.stringify([...(document.documentElement.innerHTML.match(/https:\\/\\/calendar\\.google\\.com\\/calendar\\/ical\\/[^\\s\"'<>]+\\/basic\\.ics/g) || []),"
    " ...Array.from(document.querySelectorAll('input, textarea')).map(field => field.value).filter(value => value.includes('/calendar/ical/'))])"
)
"""Every iCal address on the page, from its markup and from its fields' values (a field's value set by
script is not in the markup). Only these come back: a settings page is far larger than one read."""


def _with(script: str, selector: str) -> str:
    """A script with one of :data:`SELECTORS` put in as a JavaScript string."""
    return script.replace("SELECTOR", json.dumps(SELECTORS[selector]))


SETTLE_SECONDS = 3.0
"""How long a pressed button is given to save before the next step: Google saves by a request of its
own, and the result is confirmed only by reading the feed afterwards."""


class ContourGoogleWeb:
    """The steps above, run in the browser contour's group of one service owner.

    ``browsers`` is the host's :class:`daedalus.browser.service.Browsers`; ``owner`` its
    ``Owner("service", "gcal-…")``. Every call is the operator's (``origin.actor``), so it passes while
    the operator holds the controls in the live view, and the network wall applies as to any page.
    """

    def __init__(self, browsers: Any, owner: Any, *, base: str = BASE, timeout_ms: int = 30_000) -> None:
        self.browsers = browsers
        self.owner = owner
        self.base = base.rstrip("/")
        self.timeout_ms = timeout_ms

    def _origin(self) -> dict[str, Any]:
        return dict(self.browsers.origin(actor="operator"))

    async def _group(self, url: str = "") -> tuple[str, str]:
        """The service's open group and its active tab, opening the browser when it is not running."""
        opened = await self.browsers.open(self.owner, url=url or None, actor="operator")
        group = str(opened["group"]["id"])
        tab = str((opened.get("tab") or {}).get("id") or "")
        if not tab:
            listing = await self.browsers.call(group, "tab.list", {"group_id": group}, what="listing the tabs")
            tabs = [t for t in listing.get("tabs") or [] if isinstance(t, dict)]
            if not tabs:
                raise StepFailed("open", "the browser has no tab")
            tab = str(next((t for t in tabs if t.get("active")), tabs[0])["id"])
        return group, tab

    async def _navigate(self, url: str) -> tuple[str, str, dict[str, Any]]:
        group, tab = await self._group()
        result = await self.browsers.call(group, "page.navigate", {"tab_id": tab, "url": url, "origin": self._origin(), "timeout_ms": self.timeout_ms},
                                          what="opening the page", timeout=self.timeout_ms / 1000 + 10)
        return group, tab, result

    async def _goto(self, url: str, step: str) -> tuple[str, str]:
        try:
            group, tab, result = await self._navigate(url)
        except Exception as exc:
            raise StepFailed(step, f"the page did not open ({type(exc).__name__})") from exc
        if _signed_out(str(result.get("url") or "")):
            raise SessionExpired("Google asks to sign in again")
        if result.get("error"):
            raise StepFailed(step, f"the page did not load: {str(result['error'])[:200]}")
        return group, tab

    async def _eval(self, group: str, tab: str, expression: str, step: str) -> str:
        try:
            result = await self.browsers.call(group, "page.evaluate", {"tab_id": tab, "expression": expression, "max_chars": 50_000, "origin": self._origin()},
                                              what="reading the page", timeout=30)
        except Exception as exc:
            raise StepFailed(step, f"the page could not be read ({type(exc).__name__})") from exc
        if result.get("exception"):
            raise StepFailed(step, "the page could not be read")
        if _signed_out(str(result.get("url") or "")):
            raise SessionExpired("Google asks to sign in again")
        return str(result.get("value") or "")

    async def open_sign_in(self) -> str:
        group, _ = await self._group(self.base + "/calendar/u/0/r")
        return group

    async def signed_in(self) -> bool:
        group, tab = await self._group()
        try:
            url = await self._eval(group, tab, "location.href", "signed_in")
        except SessionExpired:
            return False
        return url.startswith(self.base + "/calendar/") and not _signed_out(url)

    async def calendars(self) -> list[WebCalendar]:
        group, tab = await self._goto(self.base + "/calendar/u/0/r/settings", "open")
        found = json.loads(await self._eval(group, tab, _with(LIST_SCRIPT, "calendar_list"), "calendars") or "[]")
        if not found:
            raise StepFailed("calendars", "no calendar list on the settings page")
        seen: dict[str, WebCalendar] = {}
        for item in found:
            if item.get("id") and item["id"] not in seen:
                seen[item["id"]] = WebCalendar(id=item["id"], name=item.get("name") or item["id"], color=item.get("color") or "#34a853",
                                               writable=bool(item.get("writable", True)), primary=bool(item.get("primary")))
        return list(seen.values())

    async def secret_address(self, calendar_id: str) -> str:
        group, tab = await self._goto(settings_url(calendar_id, self.base), "secret_address")
        text = await self._eval(group, tab, ADDRESS_SCRIPT, "secret_address")
        found = ICAL_ADDRESS.search(text.replace("&amp;", "&"))
        if found is None:
            raise StepFailed("secret_address", "the settings page shows no secret iCal address (an administrator may have turned it off)")
        return found.group(0)

    async def _press(self, url: str, step: str, button: str) -> None:
        group, tab = await self._goto(url, step)
        if await self._eval(group, tab, _with(CLICK_SCRIPT, button), step) != "clicked":
            raise StepFailed(step, f"the {button} button was not found")
        await asyncio.sleep(SETTLE_SECONDS)

    async def create(self, calendar_id: str, event: WebEvent) -> None:
        await self._press(create_url(calendar_id, event, self.base), "create", "save")

    async def update(self, calendar_id: str, event_id: str, event: WebEvent) -> None:
        # The editor of an existing event has no address that fills it, so the old event is replaced:
        # the new one is created first and the old one removed only after, which loses nothing if
        # the second step breaks (a duplicate the next read shows, never a missing event).
        await self.create(calendar_id, event)
        await self.delete(calendar_id, event_id)

    async def delete(self, calendar_id: str, event_id: str) -> None:
        await self._press(edit_url(calendar_id, event_id, self.base), "delete", "delete")

    async def self_test(self) -> SelfTest:
        reports: list[StepReport] = []

        def failed(step: str, detail: str) -> SelfTest:
            reports.append(StepReport(step, False, detail))
            return SelfTest(False, reports)

        try:
            _, _, result = await self._navigate(self.base + "/calendar/u/0/r/settings")
        except Exception as exc:
            return failed("open", f"the calendar did not open ({type(exc).__name__})")
        reports.append(StepReport("open", True))
        if _signed_out(str(result.get("url") or "")):
            return failed("signed_in", "Google asks to sign in again")
        reports.append(StepReport("signed_in", True))
        try:
            group, tab = await self._group()
            ids = json.loads(await self._eval(group, tab, _with("JSON.stringify(Array.from(document.querySelectorAll(SELECTOR)).map(item => item.dataset.calendarId))", "calendar_list"), "calendars") or "[]")
            if not ids:
                return failed("calendars", "no calendar list on the settings page")
            reports.append(StepReport("calendars", True, f"{len(ids)} found"))
            group, tab = await self._goto(settings_url(ids[0], self.base), "secret_address")
            if ICAL_ADDRESS.search((await self._eval(group, tab, ADDRESS_SCRIPT, "secret_address")).replace("&amp;", "&")) is None:
                return failed("secret_address", "the settings page shows no secret iCal address")
            reports.append(StepReport("secret_address", True))
            moment = datetime.now(UTC).isoformat()
            group, tab = await self._goto(create_url(ids[0], WebEvent(title="check", start_at=moment, end_at=moment), self.base), "editor")
            # Only looked at, never pressed: the self-test must not create an event.
            if await self._eval(group, tab, _with("String(!!document.querySelector(SELECTOR))", "save"), "editor") != "true":
                return failed("editor", "the event editor has no save button")
            reports.append(StepReport("editor", True))
        except SessionExpired:
            return failed("signed_in", "Google asks to sign in again")
        except StepFailed as exc:
            return failed(exc.step, exc.detail)
        return SelfTest(True, reports)

    async def forget(self) -> None:
        profile = f"service-{self.owner.id}"[:64]
        rows = await self.browsers.db.fetchall(
            "SELECT DISTINCT env, browser_id FROM browser_groups WHERE owner_kind = ? AND owner_id = ? AND status = 'open'", (self.owner.kind, self.owner.id),
        )
        await self.browsers.close_owned(self.owner.kind, self.owner.id, actor="operator")
        # Closing the group leaves its browser running a while, and the profile is in use until it
        # stops. The browser is this profile's alone, so stopping it ends nobody else's work.
        for row in rows:
            if row["browser_id"]:
                with contextlib.suppress(NotFound):
                    await self.browsers.close_browser(row["env"], row["browser_id"], actor="operator")
        envs = {row["env"] for row in rows} or {row["env"] for row in await self.browsers.db.fetchall("SELECT env FROM browser_profiles WHERE id = ?", (profile,))}
        for env in envs:
            for attempt in range(20):
                try:
                    await self.browsers.profile_action(env, profile, "delete", actor="operator")
                    break
                except NotFound:
                    # The daemon never made it (a sign-in that was never opened); the host's row goes anyway.
                    await self.browsers.db.execute("DELETE FROM browser_profiles WHERE env = ? AND id = ?", (env, profile))
                    break
                except Forbidden:
                    if attempt == 19:
                        raise
                    await asyncio.sleep(0.5)
