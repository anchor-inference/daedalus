"""Hygiene: the four kinds as tabs with counts, a contradiction resolved from the two pages side by
side, a duplicate merged after the preview of what moves, an orphan linked to a suggestion, a stale
fact kept, a finding dismissed, and a pass run by hand with its progress and a new finding at the end."""
from __future__ import annotations

import os

from api_stub import ATLAS, DEFAULT_APP, expect_app
from playwright.sync_api import sync_playwright
from screenshots import UNHANDLED, stub

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")


def count(page, kind: str) -> int:  # type: ignore[no-untyped-def]
    return int(page.locator(f".atlas-lint-tabs [data-tab='{kind}'] .tab-count").inner_text())


def main() -> int:
    expect_app(BASE)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM, headless=True, args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": 1366, "height": 768}, color_scheme="dark")
        page = context.new_page()
        page.route("**/api/**", stub)
        page.goto(f"{BASE}/atlas/memory/journal?token=t&lang=ru")
        page.wait_for_selector(".atlas-lint-card[data-kind='conflict']")
        assert count(page, "conflict") == 6 and count(page, "orphan") == 8 and count(page, "duplicate") == 6 and count(page, "stale") == 5
        assert page.locator(".atlas-seren-card").count() == 2
        # A contradiction: the two pages side by side, the words that differ marked, keep B.
        card = page.locator(".atlas-lint-card[data-kind='conflict']").first
        assert card.locator(".atlas-lint-side").count() == 2
        assert card.locator(".atlas-lint-diff del").count() >= 1 and card.locator(".atlas-lint-diff ins").count() >= 1
        issue = card.get_attribute("data-issue")
        card.locator("[data-action='keep-b']").click()
        page.wait_for_function(f"() => !document.querySelector(\"[data-issue='{issue}']\")")
        assert ATLAS.lint[issue]["status"] == "resolved"
        assert count(page, "conflict") == 5
        # A duplicate: what a merge moves is shown, then merged; the merged page is gone from the wiki.
        page.locator(".atlas-lint-tabs [data-tab='duplicate']").click()
        card = page.locator(".atlas-lint-card[data-kind='duplicate']").first
        card.locator("[data-preview='merge'] li").first.wait_for()
        issue = card.get_attribute("data-issue")
        secondary = ATLAS.lint[issue]["secondary_slug"]
        card.locator("[data-action='merge']").click()
        page.wait_for_function(f"() => !document.querySelector(\"[data-issue='{issue}']\")")
        assert ATLAS.nodes[secondary]["deleted_at"], "the merged page is gone"
        # An orphan linked to its suggestion.
        page.locator(".atlas-lint-tabs [data-tab='orphan']").click()
        card = page.locator(".atlas-lint-card[data-kind='orphan']").first
        edges = len(ATLAS.edges)
        card.locator("[data-action='link']").first.click()
        page.wait_for_function("() => document.querySelectorAll(\".atlas-lint-card[data-kind='orphan']\").length === 7")
        assert len(ATLAS.edges) == edges + 1
        # Stale: still true; and a dismiss.
        page.locator(".atlas-lint-tabs [data-tab='stale']").click()
        page.locator(".atlas-lint-card[data-kind='stale'] [data-action='still-true']").first.click()
        page.wait_for_function("() => document.querySelectorAll(\".atlas-lint-card[data-kind='stale']\").length === 4")
        page.locator(".atlas-lint-card[data-kind='stale'] [data-action='dismiss']").first.click()
        page.wait_for_function("() => document.querySelectorAll(\".atlas-lint-card[data-kind='stale']\").length === 3")
        # A pass by hand: progress, then a new stale finding.
        page.locator("[data-action='lint-run']").click()
        page.wait_for_selector(".atlas-lint-progress[data-state='running']")
        page.wait_for_function("() => document.querySelectorAll(\".atlas-lint-card[data-kind='stale']\").length === 4", timeout=15000)
        page.wait_for_function("() => !document.querySelector('.atlas-lint-progress')")
        context.close()
        context = browser.new_context(viewport={"width": 390, "height": 844}, color_scheme="dark", is_mobile=True, has_touch=True)
        page = context.new_page()
        page.route("**/api/**", stub)
        page.goto(f"{BASE}/atlas/memory/journal?token=t&lang=ru")
        page.wait_for_selector(".atlas-lint-card")
        assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
        box = page.locator(".atlas-lint-card").first.bounding_box()
        assert box and box["x"] >= 8 and box["x"] + box["width"] <= 390 - 8, box
        context.close()
        browser.close()
    print("Hygiene: counted tabs, contradiction kept B, duplicate merged after its preview, orphan linked, stale kept and dismissed, a pass run by hand found one more")
    return UNHANDLED.report()


if __name__ == "__main__":
    raise SystemExit(main())
