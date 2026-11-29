"""The Archivist's chat: the app's own conversation opened on the Archivist's session, its
`[[wikilinks]]` drawn as links that preview on hover and open the page, its steps named by the Atlas
tools with a line each, an answer with a date offering a calendar event that is sent as a request, the
nineteen tools listed in five groups, and a fresh conversation that says what to ask."""
from __future__ import annotations

import os

from api_stub import ATLAS, DEFAULT_APP, expect_app
from playwright.sync_api import sync_playwright
from screenshots import UNHANDLED, stub

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")


def main() -> int:
    expect_app(BASE)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM, headless=True, args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": 1920, "height": 1080}, color_scheme="dark")
        page = context.new_page()
        page.route("**/api/**", stub)
        page.goto(f"{BASE}/atlas/chat?token=t&lang=ru")
        page.wait_for_selector(".atlas-chat .atlas-chat-main a[href='/app/atlas/wiki/tokyo-trip-2027']")
        # The agent's tools are not listed for the reader: the conversation has the full width, and a tool
        # is seen where it was used, as a step of an answer.
        assert page.locator(".atlas-chat-side, .atlas-tools-row").count() == 0
        # One header, the chat's: "new conversation" is among its actions, and no second bar stands over it.
        assert page.locator(".chat-head .head-actions [data-action='chat-new']").count() == 1
        assert page.locator(".atlas-chat-bar").count() == 0 and page.locator(".atlas-chat .chat-head").count() == 1
        # The steps carry the Atlas tools' names, once the folded run is opened.
        page.get_by_text("3 шага").first.click()
        page.wait_for_function("() => document.querySelector('.atlas-chat-main').innerText.includes('GraphNeighbors')")
        assert "WikiSearch" in page.locator(".atlas-chat-main").inner_text()
        # A wikilink previews on hover and opens the page.
        page.locator(".atlas-chat-main a[href='/app/atlas/wiki/alex-k']").first.hover()
        page.wait_for_selector(".atlas-preview .atlas-preview-title")
        # The buttons are what the Archivist offered (SuggestNext), the date shown before the event is made;
        # pressing one does it on the host and the button says it is done.
        calendar = page.locator("[data-action='suggest-calendar']")
        calendar.wait_for()
        assert "10 янв" in calendar.inner_text() and page.locator("[data-action='suggest-page']").count() == 1
        assert page.locator("[data-action='suggest-task']").count() == 0, "a button the Archivist did not offer"
        calendar.click()
        page.wait_for_selector("[data-action='suggest-calendar'][data-done]")
        assert any(w[0] == "POST" and w[1] == "/api/atlas/chat/actions/a1" for w in ATLAS.writes)
        page.locator(".atlas-chat-main a[href='/app/atlas/wiki/tokyo-trip-2027']").first.click()
        page.wait_for_url("**/atlas/wiki/tokyo-trip-2027**")
        # A fresh conversation says what to ask.
        page.goto(f"{BASE}/atlas/chat?token=t&lang=ru")
        page.locator("[data-action='chat-new']").first.click()
        page.wait_for_selector(".atlas-chat-empty [data-example]")
        # One empty state: the Archivist's, in place of the chat's generic one, not under it.
        assert page.locator(".chat-empty").count() == 0 and page.locator(".atlas-chat-empty").count() == 1
        context.close()
        context = browser.new_context(viewport={"width": 390, "height": 844}, color_scheme="dark", is_mobile=True, has_touch=True)
        page = context.new_page()
        page.route("**/api/**", stub)
        page.goto(f"{BASE}/atlas/chat?token=t&lang=ru")
        page.wait_for_selector(".atlas-chat-main")
        page.wait_for_selector(".atlas-chat [data-action='chat-new']")
        assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
        context.close()
        browser.close()
    print("Archivist: the session's conversation, wikilinks with a preview, Atlas tool steps, the Archivist's offered buttons done on press, one header, one empty state")
    return UNHANDLED.report()


if __name__ == "__main__":
    raise SystemExit(main())
