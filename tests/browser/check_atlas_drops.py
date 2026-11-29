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
        page.goto(f"{BASE}/atlas?token=t&lang=ru")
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
        assert "MediaAnalyze" in bad.locator(".atlas-failed").inner_text()
        bad.locator("[data-action='drop-retry']").click()
        page.wait_for_function(f"() => document.querySelector(\".atlas-drop[data-drop='{failed['id']}']\")?.dataset.status !== 'failed'")
        # A deep link to a drop opens the stream with that drop in view and marked.
        older = sorted(ATLAS.drops.values(), key=lambda d: d["created_at"])[12]
        page.goto(f"{BASE}/atlas/drop/{older['id']}?token=t&lang=ru")
        page.wait_for_selector(f".atlas-drop.focused[data-drop='{older['id']}']")
        assert page.locator(".atlas-drop.focused").evaluate("e => { const r = e.getBoundingClientRect(); return r.top >= 0 && r.top < innerHeight; }")
        # Older drops come in pages.
        page.goto(f"{BASE}/atlas?token=t&lang=ru")
        page.wait_for_selector(".atlas-drop")
        before = page.locator(".atlas-drop").count()
        page.locator(".atlas-more button").click()
        page.wait_for_function(f"() => document.querySelectorAll('.atlas-drop').length > {before}")
        context.close()
        browser.close()
    print("Drops: drawn at once, compiled step by step, a question answered by a button and by words, undone, retried, deep-linked, paged")
    return UNHANDLED.report()


if __name__ == "__main__":
    raise SystemExit(main())
