"""Google Calendar in the connected-calendars sheet: the account list and the three ways to connect.

The list carries a Google calendar read by its secret address, a signed-in Google account with three
calendars whose session Google wants renewed, and a CalDAV account. Picking Google shows the secret
address first, signing in second, and the OAuth client of one's own folded away; signing in waits,
then offers the calendars to keep.

Run against the built app served by tests/browser/serve_app.py, as the other calendar checks are.
With ``CALENDAR_SHOTS=<dir>`` it also photographs the sheet at the sizes the screen is judged at.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
import screenshots as shots  # noqa: E402
from api_stub import expect_app  # noqa: E402
from browser_stub import BrowserStub, render_scenes  # noqa: E402
from calendar_stub import ZONE, CalendarStub  # noqa: E402

BASE = os.environ.get("APP_URL", "http://127.0.0.1:8163/app")
CHROMIUM = os.environ.get("CHROMIUM") or None
SHOTS = os.environ.get("CALENDAR_SHOTS", "")

WORDS = {
    "en": {"menu": "Calendar menu", "connections": "Connected calendars", "google": "Google Calendar", "reauth": "Sign in again", "choose": "Choose calendars",
           "address": "Secret address in iCal format", "advanced": "Advanced: your own Google Cloud OAuth client", "sign": "Sign in to Google", "keep": "Keep these", "back": "All providers"},
    "ru": {"menu": "Меню календаря", "connections": "Подключённые календари", "google": "Google Календарь", "reauth": "Войти снова", "choose": "Выбрать календари",
           "address": "Секретный адрес в формате iCal", "advanced": "Расширенно: свой OAuth-клиент Google Cloud", "sign": "Войти в Google", "keep": "Сохранить выбор", "back": "Все провайдеры"},
}


def shot(page: Page, name: str) -> None:
    if SHOTS:
        page.wait_for_timeout(300)
        page.screenshot(path=str(Path(SHOTS) / f"calendar-{name}.png"))


def run(browser, scenes, lang: str, width: int, height: int, scheme: str, *, full: bool) -> None:  # type: ignore[no-untyped-def]
    words = WORDS[lang]
    stub = CalendarStub(lang=lang, plan=False)
    # The connection's own browser, on a sign-in page: what the operator signs in with.
    live = BrowserStub(scenes)
    live.add("v-gcal-stub", scene="signin", owner_kind="service", owner_id="gcal-stub", owner_label="Google Calendar")
    phone = width < 600
    context = browser.new_context(viewport={"width": width, "height": height}, is_mobile=phone, has_touch=phone, timezone_id=ZONE, locale="en-GB" if lang == "en" else "ru-RU", color_scheme=scheme)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/api/**", lambda route: stub.fulfil(route) or shots.stub(route))
    live.install(page)
    page.goto(f"{BASE}/calendar?token=t&lang={lang}")
    page.get_by_role("button", name=words["menu"]).click()
    page.get_by_role("menuitem", name=words["connections"]).click()
    sheet = page.get_by_role("dialog", name=words["connections"])
    session = sheet.locator(".cal-account", has_text="someone@example.org")
    expect(session.get_by_role("alert")).to_be_visible()
    expect(session.get_by_role("button", name=words["reauth"])).to_be_visible()
    expect(session.locator(".cal-gcal-kept li")).to_have_count(3)
    expect(sheet.locator(".cal-account", has_text="calendar.google.com")).to_be_visible()
    tag = f"{width}-{scheme}-{lang}"
    shot(page, f"connections-{tag}")
    if full:
        session.get_by_role("button", name=words["choose"]).click()
        expect(session.locator(".cal-gcal-list input[type=checkbox]")).to_have_count(3)
        shot(page, f"chooser-{tag}")
        session.get_by_role("button", name=words["choose"]).click()
    sheet.get_by_role("button", name=words["google"]).click()
    expect(page.get_by_label(words["address"])).to_be_visible()
    expect(page.locator("details.cal-advanced")).not_to_have_attribute("open", "")
    shot(page, f"google-{tag}")
    if full:
        address = page.get_by_label(words["address"])
        address.fill("https://example.org/feed.ics")
        expect(page.locator("form.cal-gcal-option button[type=submit]")).to_be_disabled()
        address.fill("https://calendar.google.com/calendar/ical/someone%40example.org/private-0123456789abcdef/basic.ics")
        page.locator("form.cal-gcal-option button[type=submit]").click()
        expect(page.locator(".cal-gcal-read")).to_contain_text("241")
        stub.google_signed_in = False
        page.get_by_role("button", name=words["sign"]).click()
        expect(page.locator(".cal-signin")).to_be_visible()
        # The live view of the connection's browser, inside the card.
        page.locator(".cal-signin-live .bv").first.wait_for(timeout=10000)
        page.wait_for_timeout(800)
        page.locator(".cal-signin").scroll_into_view_if_needed()
        shot(page, f"signin-{tag}")
        stub.google_signed_in = True
        expect(page.get_by_role("button", name=words["keep"])).to_be_visible(timeout=8000)
        page.get_by_role("button", name=words["keep"]).click()
        page.get_by_text(words["advanced"]).wait_for(state="detached", timeout=8000)
    assert not errors, errors
    context.close()


def main() -> int:
    expect_app(BASE)
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=CHROMIUM)
        scenes = render_scenes(browser)
        run(browser, scenes, "en", 1920, 1080, "dark", full=True)
        run(browser, scenes, "ru", 1920, 1080, "dark", full=True)
        run(browser, scenes, "ru", 1366, 768, "dark", full=True)
        run(browser, scenes, "ru", 390, 844, "dark", full=True)
        run(browser, scenes, "en", 1920, 1080, "light", full=False)
        browser.close()
    print("calendar google: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
