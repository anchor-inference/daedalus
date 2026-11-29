"""The stream of drops: a drop is drawn the moment it is sent and fills in as it is compiled, a
question is answered in place and the drop settles, Undo takes back what a drop changed, a failed drop
is retried, a deep link opens the stream at its drop, and the pictures, the voice note and the files
of a drop are drawn by what they are."""
from __future__ import annotations

import os

from api_stub import ATLAS, DEFAULT_APP, expect_app
from playwright.sync_api import sync_playwright
from screenshots import UNHANDLED, stub

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")


def main() -> int:
    expect_app(BASE)
    asking = next(d for d in ATLAS.drops.values() if d["status"] == "needs_clarification" and d["clarification"]["options"][0]["id"] == "calendar")
    failed = next(d for d in ATLAS.drops.values() if d["status"] == "failed")
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM, headless=True, args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        page = context.new_page()
        page.route("**/api/**", stub)
        page.goto(f"{BASE}/atlas/sources/incoming?token=t&lang=ru")
        page.wait_for_selector(".atlas-drop")
        # Thirty drops in the first page, windowed: a screenful of cards is in the page, the rest are spacers.
        drawn = page.locator(".atlas-drop").count()
        assert 2 < drawn < 30, drawn
        # What was dropped is drawn by what it is: a picture decodes, a voice note has its player.
        page.wait_for_function("() => [...document.querySelectorAll('.atlas-thumb img')].some(i => i.complete && i.naturalWidth > 0)")
        assert page.locator(".atlas-audio").count() >= 1
        assert page.locator(".atlas-file").count() >= 1
        # Sent: on screen before the host has answered, then compiled step by step, then a question.
        page.locator(".atlas-composer-field").fill("Проверить визу до 20 января, Kenji говорил про сроки")
        page.locator("[data-action='drop-send']").click()
        page.wait_for_function("() => document.querySelector('.atlas-drop')?.textContent.includes('визу')", timeout=1500)
        page.wait_for_function("() => document.querySelector('.atlas-drop')?.dataset.status === 'processing' && document.querySelector('.atlas-drop .atlas-step.st-running')", timeout=8000)
        page.wait_for_function("() => document.querySelector('.atlas-drop')?.dataset.status === 'needs_clarification' && document.querySelector('.atlas-drop .atlas-clarify')", timeout=15000)
        fresh = page.locator(".atlas-drop").first
        assert fresh.locator(".atlas-made").count() >= 1, "the pages a drop made are links on it"
        fresh.locator(".atlas-clarify [data-option='calendar']").click()
        page.wait_for_function("() => document.querySelector('.atlas-drop')?.dataset.status === 'done'")
        assert any(w[1].endswith("/clarify") and w[2] == {"option": "calendar", "text": ""} for w in ATLAS.writes)
        # The fixture's own question, answered in the operator's words.
        card = page.locator(f".atlas-drop[data-drop='{asking['id']}']")
        card.locator(".atlas-clarify-free input").fill("Только напомнить за неделю")
        card.locator(".atlas-clarify-free button[type=submit]").click()
        page.wait_for_selector(f".atlas-drop[data-drop='{asking['id']}'][data-status='done']")
        # Undo: the pages the drop created or patched are taken back, and the links say so.
        card.locator("[data-action='drop-undo']").click()
        page.wait_for_function(f"() => !document.querySelector(\".atlas-drop[data-drop='{asking['id']}'] [data-action='drop-undo']\")")
        assert ATLAS.nodes["tokyo-trip-2027"]["deleted_at"], "the page the drop created is gone"
        ATLAS.nodes["tokyo-trip-2027"]["deleted_at"] = None
        # A failed drop says why and is tried again.
        bad = page.locator(f".atlas-drop[data-drop='{failed['id']}']")
        bad.scroll_into_view_if_needed()
        assert "PNG" in bad.locator(".atlas-failed").inner_text()
        bad.locator("[data-action='drop-retry']").click()
        page.wait_for_function(f"() => document.querySelector(\".atlas-drop[data-drop='{failed['id']}']\")?.dataset.status !== 'failed'")
        # A deep link to a drop opens the stream with that drop in view and marked.
        older = sorted(ATLAS.drops.values(), key=lambda d: d["created_at"])[12]
        page.goto(f"{BASE}/atlas/sources/incoming/{older['id']}?token=t&lang=ru")
        page.wait_for_selector(f".atlas-drop.focused[data-drop='{older['id']}']")
        assert page.locator(".atlas-drop.focused").evaluate("e => { const r = e.getBoundingClientRect(); return r.top >= 0 && r.top < innerHeight; }")
        # Older drops come in pages.
        page.goto(f"{BASE}/atlas/sources/incoming?token=t&lang=ru")
        page.wait_for_selector(".atlas-drop")
        before = page.locator(".atlas-drop").count()
        page.locator(".atlas-more button").click()
        page.wait_for_function(f"() => document.querySelectorAll('.atlas-drop').length > {before}")
        # A filled stream on a wide screen: the composer heads a column, the drops under a label and by day,
        # and beside them what the mode knows.
        page.goto(f"{BASE}/atlas/sources/incoming?token=t&lang=ru")
        page.wait_for_selector(".atlas-drop")
        assert page.locator(".atlas-stream-label").count() == 1 and page.locator(".atlas-day").count() >= 1, (page.locator(".atlas-stream-label").count(), page.locator(".atlas-day").count())
        side = page.locator(".atlas-drops-side")
        side.wait_for()
        assert side.locator("[data-count='pages'] dd").inner_text().strip().isdigit()
        # Who compiles and what it costs, each model line a link to the mode's settings, and the queue's pause.
        compile_side = side.locator("[data-side='compile']")
        assert "DeepSeek V4 Flash" in compile_side.locator("[data-link='compile-model']").inner_text()
        assert "DeepSeek V4 Flash" in compile_side.locator("[data-link='vision-model']").inner_text()
        assert compile_side.locator("[data-link='compile-model']").get_attribute("href", timeout=2000).endswith("/atlas/settings")
        assert "$" in compile_side.locator("[data-spend='today']").inner_text()
        spent = page.locator(".atlas-drop-spend").first
        assert "deepseek-flash" in spent.inner_text() and "$0.0011" in spent.inner_text(), spent.inner_text()
        composer = page.locator(".atlas-composer").bounding_box()
        header = page.locator(".page-header, header").first.bounding_box()
        assert composer and header and composer["y"] - (header["y"] + header["height"]) >= 12, "the composer is stuck to the header"
        # An empty vault: a first screen, not a box stuck to the top of a blank page.
        ATLAS.empty = True
        try:
            page.goto(f"{BASE}/atlas/sources/incoming?token=t&lang=ru")
            hero = page.locator(".atlas-hero")
            hero.wait_for()
            assert hero.locator(".atlas-hero-title").inner_text().strip(), "the first screen says what this place is"
            assert page.locator(".atlas-drop-hint").count() == 5
            box = page.locator(".atlas-hero .atlas-composer").bounding_box()
            area = page.locator(".main").first.bounding_box() or {"x": 0, "width": 1440}
            assert box and abs(box["x"] + box["width"] / 2 - (area["x"] + area["width"] / 2)) < 40 and box["width"] >= 560, (box, area)
            assert 900 * 0.2 < box["y"] < 900 * 0.7, f"the composer is not the centre of the first screen: {box}"
            page.locator(".atlas-drop-hint[data-hint='thought']").click()
            assert page.evaluate("document.activeElement?.classList.contains('atlas-composer-field')")
            page.locator(".atlas-drop-hint[data-hint='link']").click()
            assert page.locator(".atlas-composer-field").input_value() == "https://"
            page.locator(".atlas-composer-field").fill("")
            with page.expect_file_chooser() as chooser:
                page.locator(".atlas-drop-hint[data-hint='picture']").click()
            assert "image" in (chooser.value.element.get_attribute("accept") or "")
            assert [a.get_attribute("data-link") for a in page.locator(".atlas-hero-links a").all()] == ["telegram", "vault", "archivist"]
            phone = browser.new_context(viewport={"width": 390, "height": 844}, color_scheme="dark", is_mobile=True, has_touch=True)
            small = phone.new_page()
            small.route("**/api/**", stub)
            small.goto(f"{BASE}/atlas/sources/incoming?token=t&lang=ru")
            small.locator(".atlas-hero").wait_for()
            field = small.locator(".atlas-hero .atlas-composer").bounding_box()
            assert field and field["y"] + field["height"] > 844 - 160, f"on a phone the composer belongs at the bottom: {field}"
            assert small.evaluate("document.documentElement.scrollWidth") <= 390
            ATLAS.empty = False
            small.goto(f"{BASE}/atlas/sources/incoming?token=t&lang=ru")
            small.wait_for_selector(".atlas-drop")
            dock = small.locator(".atlas-composer-dock .atlas-composer")
            dock.wait_for()
            spot = dock.bounding_box()
            assert spot and spot["y"] + spot["height"] > 844 - 40, f"the phone's composer is not docked at the bottom: {spot}"
            assert small.evaluate("document.documentElement.scrollWidth") <= 390
            phone.close()
        finally:
            ATLAS.empty = False
        context.close()
        browser.close()
    print("Drops: drawn at once, compiled step by step, a question answered by a button and by words, undone, retried, deep-linked, paged")
    return UNHANDLED.report()


if __name__ == "__main__":
    raise SystemExit(main())
