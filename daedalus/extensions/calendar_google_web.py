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

Playwright is imported inside the functions: it is an optional extra, and the host boots without it.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol
from urllib.parse import quote, urlencode, urlparse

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
    """This host cannot run the browser the session needs (no Playwright, or no screen to sign in on)."""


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
    """What the calendar service needs from a signed-in browser. The fake in the tests and the
    Playwright driver below are the two implementations."""

    async def sign_in(self) -> dict[str, Any]: ...
    async def calendars(self, state: Mapping[str, Any]) -> list[WebCalendar]: ...
    async def secret_address(self, state: Mapping[str, Any], calendar_id: str) -> str: ...
    async def create(self, state: Mapping[str, Any], calendar_id: str, event: WebEvent) -> None: ...
    async def update(self, state: Mapping[str, Any], calendar_id: str, event_id: str, event: WebEvent) -> None: ...
    async def delete(self, state: Mapping[str, Any], calendar_id: str, event_id: str) -> None: ...
    async def self_test(self, state: Mapping[str, Any]) -> SelfTest: ...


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


class PlaywrightGoogleWeb:
    """The steps above run in a Chromium the host starts itself, with the session's saved cookies.

    Signing in needs a screen: Google's sign-in (password, passkey, second factor) is done by the
    operator by hand in a visible window, which is why this works on a host with a display (the
    desktop install) and says so plainly on one without (the server container).
    """

    def __init__(self, *, base: str = BASE, chrome_path: str = "", headless: bool = True, timeout_ms: int = 30_000, visible_sign_in: bool = True) -> None:
        self.base = base.rstrip("/")
        self.chrome_path = chrome_path
        self.headless = headless
        self.visible_sign_in = visible_sign_in
        """Off only in the test, where the fake sign-in page signs itself in and no one is watching."""
        self.timeout_ms = timeout_ms

    async def _launch(self, headless: bool) -> Any:
        try:
            from playwright.async_api import async_playwright  # Lazy: an optional extra; the host boots without it.
        except ImportError as exc:
            raise SessionUnavailable("this host has no Playwright; connect with the secret iCal address instead") from exc
        runner = await async_playwright().start()
        try:
            browser = await runner.chromium.launch(headless=headless, executable_path=self.chrome_path or None)
        except Exception as exc:
            await runner.stop()
            # A visible window on a host with no screen (the server container) fails here.
            reason = "signing in needs a screen, which this host has not" if not headless else "the browser did not start"
            raise SessionUnavailable(f"{reason}; connect with the secret iCal address instead") from exc
        return runner, browser

    async def _page(self, state: Mapping[str, Any]) -> tuple[Any, Any, Any, Any]:
        runner, browser = await self._launch(self.headless)
        context = await browser.new_context(storage_state=dict(state))  # type: ignore[arg-type]
        page = await context.new_page()
        page.set_default_timeout(self.timeout_ms)
        return runner, browser, context, page

    @staticmethod
    async def _close(runner: Any, browser: Any) -> None:
        try:
            await browser.close()
        finally:
            await runner.stop()

    async def _goto(self, page: Any, url: str, step: str) -> None:
        try:
            await page.goto(url, wait_until="domcontentloaded")
        except Exception as exc:
            raise StepFailed(step, f"the page did not open ({type(exc).__name__})") from exc
        if _signed_out(page.url):
            raise SessionExpired("Google asks to sign in again")

    async def sign_in(self) -> dict[str, Any]:
        runner, browser = await self._launch(not self.visible_sign_in)
        try:
            context = await browser.new_context()
            page = await context.new_page()
            await page.goto(self.base + "/calendar/u/0/r", wait_until="domcontentloaded")
            # The operator signs in by hand; the session is taken once the calendar itself is shown.
            await page.wait_for_url(re.compile(re.escape(self.base) + r"/calendar/u/0/r.*"), timeout=10 * 60 * 1000)
            await self._goto(page, self.base + "/calendar/u/0/r/settings", "open")
            try:
                await page.wait_for_selector(SELECTORS["calendar_list"], timeout=60_000)
            except Exception as exc:
                raise StepFailed("calendars", "signed in, but no calendar list on the settings page") from exc
            return dict(await context.storage_state())
        finally:
            await self._close(runner, browser)

    async def calendars(self, state: Mapping[str, Any]) -> list[WebCalendar]:
        runner, browser, _, page = await self._page(state)
        try:
            await self._goto(page, self.base + "/calendar/u/0/r/settings", "open")
            try:
                await page.wait_for_selector(SELECTORS["calendar_list"])
            except Exception as exc:
                raise StepFailed("calendars", "no calendar list on the page") from exc
            found = await page.eval_on_selector_all(
                SELECTORS["calendar_list"],
                "items => items.map(item => ({id: item.dataset.calendarId, name: (item.getAttribute('aria-label') || item.textContent || '').trim(),"
                " color: item.dataset.color || '', writable: item.dataset.access !== 'reader', primary: item.dataset.primary === 'true'}))",
            )
        finally:
            await self._close(runner, browser)
        seen: dict[str, WebCalendar] = {}
        for item in found:
            if item.get("id") and item["id"] not in seen:
                seen[item["id"]] = WebCalendar(id=item["id"], name=item.get("name") or item["id"], color=item.get("color") or "#34a853", writable=bool(item.get("writable", True)), primary=bool(item.get("primary")))
        return list(seen.values())

    async def secret_address(self, state: Mapping[str, Any], calendar_id: str) -> str:
        runner, browser, _, page = await self._page(state)
        try:
            await self._goto(page, settings_url(calendar_id, self.base), "secret_address")
            text = await page.content()
        finally:
            await self._close(runner, browser)
        found = ICAL_ADDRESS.search(text.replace("&amp;", "&"))
        if found is None:
            raise StepFailed("secret_address", "the settings page shows no secret iCal address (an administrator may have turned it off)")
        return found.group(0)

    async def _save(self, page: Any, url: str, step: str, button: str) -> None:
        await self._goto(page, url, step)
        try:
            await page.click(SELECTORS[button])
            await page.wait_for_load_state("networkidle")
        except Exception as exc:
            raise StepFailed(step, f"the {button} button was not found or did not respond") from exc

    async def create(self, state: Mapping[str, Any], calendar_id: str, event: WebEvent) -> None:
        runner, browser, _, page = await self._page(state)
        try:
            await self._save(page, create_url(calendar_id, event, self.base), "create", "save")
        finally:
            await self._close(runner, browser)

    async def update(self, state: Mapping[str, Any], calendar_id: str, event_id: str, event: WebEvent) -> None:
        # The editor of an existing event has no address that fills it, so the old event is replaced:
        # the new one is created first and the old one removed only after, which loses nothing if
        # the second step breaks (a duplicate the next read shows, never a missing event).
        await self.create(state, calendar_id, event)
        await self.delete(state, calendar_id, event_id)

    async def delete(self, state: Mapping[str, Any], calendar_id: str, event_id: str) -> None:
        runner, browser, _, page = await self._page(state)
        try:
            await self._save(page, edit_url(calendar_id, event_id, self.base), "delete", "delete")
        finally:
            await self._close(runner, browser)

    async def self_test(self, state: Mapping[str, Any]) -> SelfTest:
        reports: list[StepReport] = []

        def failed(step: str, detail: str) -> SelfTest:
            reports.append(StepReport(step, False, detail))
            return SelfTest(False, reports)

        try:
            runner, browser, _, page = await self._page(state)
        except SessionUnavailable as exc:
            return failed("open", str(exc))
        try:
            try:
                await page.goto(self.base + "/calendar/u/0/r/settings", wait_until="domcontentloaded")
            except Exception as exc:
                return failed("open", f"the calendar did not open ({type(exc).__name__})")
            reports.append(StepReport("open", True))
            if _signed_out(page.url):
                return failed("signed_in", "Google asks to sign in again")
            reports.append(StepReport("signed_in", True))
            ids = await page.eval_on_selector_all(SELECTORS["calendar_list"], "items => items.map(item => item.dataset.calendarId)")
            if not ids:
                return failed("calendars", "no calendar list on the page")
            reports.append(StepReport("calendars", True, f"{len(ids)} found"))
            await page.goto(settings_url(ids[0], self.base), wait_until="domcontentloaded")
            if ICAL_ADDRESS.search((await page.content()).replace("&amp;", "&")) is None:
                return failed("secret_address", "the settings page shows no secret iCal address")
            reports.append(StepReport("secret_address", True))
            await page.goto(create_url(ids[0], WebEvent(title="check", start_at=datetime.now(UTC).isoformat(), end_at=datetime.now(UTC).isoformat()), self.base), wait_until="domcontentloaded")
            # Only looked at, never pressed: the self-test must not create an event.
            if await page.query_selector(SELECTORS["save"]) is None:
                return failed("editor", "the event editor has no save button")
            reports.append(StepReport("editor", True))
            return SelfTest(True, reports)
        finally:
            await self._close(runner, browser)
