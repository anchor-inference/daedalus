"""Today, the mode's home: the conversation with the assistant and the day around it. Its steps are said in words
and no tool of the assistant is named anywhere on the page; its wikilinks preview and open the page; what it
offered under an answer is done on press; the composer asks and saves, and a lone link saves by default; a nudge
is done, put off or muted; what it did is undone; the model chip says what answers and at what price. On a phone
the composer is inside the screen with the day as a card above the conversation, and an empty vault is a first
screen with three starters and no empty panels."""
from __future__ import annotations

import os
import sys

from api_stub import ATLAS, DEFAULT_APP, expect_app
from playwright.sync_api import Page, sync_playwright
from screenshots import UNHANDLED, stub

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from daedalus.config import ATLAS_TOOLS  # noqa: E402

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")

NAMED = """names => {
  const html = document.body.innerText + ' ' + [...document.querySelectorAll('*')].flatMap(e => [...e.attributes].map(a => a.value)).join(' ');
  return names.filter(n => new RegExp('\\\\b' + n + '\\\\b').test(html));
}"""
"""Which of the assistant's tool names the page shows, in its text or any attribute."""


def named_tools(page: Page) -> list[str]:
    return page.evaluate(NAMED, list(ATLAS_TOOLS))


def main() -> int:
    expect_app(BASE)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM, headless=True, args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": 1920, "height": 1080}, color_scheme="dark")
        page = context.new_page()
        page.route("**/api/**", stub)
        page.goto(f"{BASE}/atlas?token=t&lang=ru")
        page.wait_for_selector(".atlas-today a[href='/app/atlas/memory/pages/tokyo-trip-2027']")
        # One header, the page's: the chat's own is not drawn over it, and the chip names the model with its price.
        assert page.locator(".atlas-today .chat-head").count() == 0
        chip = page.locator(".pagehead .atlas-model-chip")
        assert "Claude Opus 5" in chip.inner_text() and "$25.00" in chip.inner_text(), chip.inner_text()
        # The day beside the conversation: the brief, three nudges, what was done, the state.
        day = page.locator(".atlas-today-day")
        for part in ("brief", "nudges", "did", "state"):
            assert day.locator(f"[data-part='{part}']").count() == 1, part
        assert day.locator(".atlas-nudge").count() == 3
        box = day.bounding_box()
        assert box and box["width"] >= 340, box
        talk = page.locator(".atlas-today-talk").bounding_box()
        assert talk and talk["width"] >= 720, talk
        # The steps, opened, are sentences: no tool of the assistant is named anywhere on the page.
        page.get_by_text("3 шага").first.click()
        page.wait_for_function("() => document.querySelector('.atlas-today-talk').innerText.includes('Искал в памяти')")
        assert named_tools(page) == [], named_tools(page)
        # A wikilink previews on hover and opens the page.
        page.locator(".atlas-today-talk a[href='/app/atlas/memory/pages/alex-k']").first.hover()
        page.wait_for_selector(".atlas-preview .atlas-preview-title")
        calendar = page.locator("[data-action='suggest-calendar']")
        calendar.click()
        page.wait_for_selector("[data-action='suggest-calendar'][data-done]")
        # A slug-only wikilink reads as the page's title, and still goes to the page.
        links = page.locator(".atlas-today-talk a[href='/app/atlas/memory/pages/tokyo-trip-2027']").all_inner_texts()
        assert links and all(text.strip() != "tokyo-trip-2027" for text in links), links
        # The brief's one offer to go to Telegram: answered once, gone, and not offered again.
        offer = day.locator("[data-part='telegram-offer']")
        assert "08:30" in offer.locator("[data-action='offer-yes']").inner_text()
        offer.locator("[data-action='offer-no']").click()
        page.wait_for_selector("[data-part='telegram-offer']", state="detached")
        assert ("POST", "/api/atlas/today/brief/telegram", {"on": False}) in ATLAS.writes
        # A nudge: Later puts it off and Never mutes its subject, each sent to the host.
        page.locator(".atlas-nudge[data-nudge='n2'] [data-action='nudge-later']").click()
        page.locator(".atlas-nudge[data-nudge='n3'] [data-action='nudge-never']").click()
        page.wait_for_function("() => document.querySelectorAll('.atlas-today-day .atlas-nudge').length === 1")
        assert ("POST", "/api/atlas/nudges/n2/act", {"choice": "later"}) in ATLAS.writes
        assert any(m["subject"].startswith("person:") for m in ATLAS._mutes)
        # What the assistant did is undone from here.
        day.locator("[data-entry='j1'] [data-action='did-undo']").click()
        page.wait_for_function("() => document.querySelector(\"[data-entry='j1'] [data-action='did-undo']\")?.disabled")
        assert any(w[1] == "/api/atlas/journal/j1/undo" for w in ATLAS.writes)
        # Save keeps the field as a drop and asks nothing; a lone link saves on Enter.
        field = page.locator(".atlas-today .composer-field")
        drops = len(ATLAS.drops)
        field.fill("Записать: Марина пришлёт смету в пятницу")
        page.locator("[data-action='composer-save']").click()
        page.wait_for_timeout(600)
        assert len(ATLAS.drops) == drops + 1, "Save made a drop"
        field.fill("https://example.org/article")
        assert page.locator(".composer .roundbtn.primary").get_attribute("aria-label") == "Сохранить"
        field.press("Enter")
        page.wait_for_timeout(600)
        assert len(ATLAS.drops) == drops + 2, "a lone link is saved, not asked about"
        # Do it on a date opens its page.
        page.locator(".atlas-nudge[data-nudge='n1'] [data-action='nudge-do']").click()
        page.wait_for_url("**/atlas/memory/pages/tokyo-trip-2027**")
        context.close()

        # The nudges answered above are put back, so the phone's card has its three again.
        for nudge in ATLAS._nudges().values():
            nudge["status"] = "shown"
        phone = browser.new_context(viewport={"width": 390, "height": 844}, color_scheme="dark", is_mobile=True, has_touch=True)
        page = phone.new_page()
        page.route("**/api/**", stub)
        page.goto(f"{BASE}/atlas?token=t&lang=ru")
        page.wait_for_selector(".atlas-today .composer-field")
        page.wait_for_selector(".atlas-daycard")
        page.wait_for_timeout(500)
        # The composer and its send are inside the screen, the page itself does not scroll, nothing is wider.
        for selector in (".atlas-today .composer-field", ".atlas-today .composer .roundbtn.primary", "[data-action='composer-save']"):
            r = page.locator(selector).bounding_box()
            assert r and r["y"] >= 0 and r["y"] + r["height"] <= 844 and r["x"] >= 0 and r["x"] + r["width"] <= 390, (selector, r)
        assert page.evaluate("() => document.documentElement.scrollHeight <= window.innerHeight + 1 && document.documentElement.scrollWidth <= 390")
        card = page.locator(".atlas-daycard").bounding_box()
        assert card and card["x"] >= 15 and card["x"] + card["width"] <= 375, card
        # The day's line is part of the flow: the conversation starts under it and nothing of it is covered.
        covered = page.evaluate("""() => { const c = document.querySelector('.atlas-daycard').getBoundingClientRect();
          const list = document.querySelector('.atlas-today .chat-body').getBoundingClientRect();
          return list.top + 1 < c.bottom ? 'the list starts under the card' : ''; }""")
        assert not covered, covered
        line = page.locator(".atlas-daycard-line").evaluate("e => [e.scrollWidth > e.clientWidth ? getComputedStyle(e).textOverflow : 'fits', e.getBoundingClientRect().right]")
        assert line[0] in ("fits", "ellipsis") and line[1] <= 375, line
        # The phone's header is the title and "new conversation"; the model is named once, in the composer,
        # and keeps at least ten letters of its name there.
        assert page.locator(".pagehead .atlas-model-chip").count() == 0
        model = page.locator(".atlas-today .composer .model-select, .atlas-today .composer [class*='model']").first.inner_text()
        assert len(model.split("\n")[0].rstrip("…")) >= 10 or "…" not in model, model
        page.locator("[data-action='day-toggle']").click()
        page.wait_for_selector(".atlas-daycard .atlas-nudge [data-action='nudge-do']")
        assert named_tools(page) == []
        # An empty vault: who the assistant is, three starters, the composer, and no empty panel.
        ATLAS.blank = True
        try:
            page.goto(f"{BASE}/atlas?token=t&lang=ru")
            page.wait_for_selector(".atlas-hero.first [data-starter]")
            assert page.locator(".atlas-hero.first [data-starter]").count() == 3
            assert page.locator(".atlas-daycard, .atlas-today-day, .chat-empty").count() == 0
            r = page.locator(".atlas-today .composer-field").bounding_box()
            assert r and r["y"] + r["height"] <= 844
        finally:
            ATLAS.blank = False
        phone.close()
        browser.close()
    print("Today: steps in words and no tool named, wikilinks, offered actions, nudges done, put off and muted, undo, Save and a lone link saved, the model and its price; on a phone the composer inside the screen and an empty vault's first screen")
    return UNHANDLED.report()


if __name__ == "__main__":
    raise SystemExit(main())
