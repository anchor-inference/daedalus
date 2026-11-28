"""The catalogue of kinds: ten cards with their counts, pictures opened as a grid of real thumbnails,
people as cards, the rest as rows, filters that narrow the list, and a page of a kind made in place."""
from __future__ import annotations

import os

from api_stub import ATLAS, DEFAULT_APP, choose_option, expect_app
from playwright.sync_api import sync_playwright
from screenshots import UNHANDLED, stub

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")


def main() -> int:
    expect_app(BASE)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM, headless=True, args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": 1366, "height": 768}, color_scheme="light")
        page = context.new_page()
        page.route("**/api/**", stub)
        page.goto(f"{BASE}/atlas/kinds?token=t&lang=en")
        page.wait_for_selector(".atlas-kind-card")
        assert page.locator(".atlas-kind-card").count() == 10
        assert page.locator(".atlas-kind-card[data-kind='person'] .atlas-kind-n").inner_text() == "30"
        page.locator(".atlas-kind-card[data-kind='image']").click()
        page.wait_for_selector(".atlas-items.layout-grid .atlas-tile")
        page.wait_for_function("() => [...document.querySelectorAll('.atlas-tile img')].filter(i => i.complete && i.naturalWidth > 0).length >= 6")
        page.goto(f"{BASE}/atlas/kinds/person?token=t&lang=en")
        page.wait_for_selector(".atlas-items.layout-cards .atlas-card")
        page.goto(f"{BASE}/atlas/kinds/file?token=t&lang=en")
        page.wait_for_selector(".atlas-items.layout-rows .atlas-row")
        everything = page.locator(".atlas-row").count()
        choose_option(page, page.locator(".atlas-filters .dropdown-btn").nth(1), "sensitive")
        page.wait_for_function(f"() => document.querySelectorAll('.atlas-row').length < {everything}")
        assert page.locator(".atlas-row .atlas-sens-mark").count() == page.locator(".atlas-row").count()
        # A title wraps rather than squeezing beside the cluster and the time.
        assert page.locator(".atlas-row-title").first.evaluate("e => e.getBoundingClientRect().width > 300")
        page.locator("[data-action='kind-new']").click()
        page.locator(".atlas-quick-new input").fill("Договор на ремонт кухни")
        page.locator("[data-action='kind-create']").click()
        page.wait_for_selector(".atlas-article .atlas-kind-chip[data-kind='file']")
        assert any(n["title"] == "Договор на ремонт кухни" and n["kind"] == "file" for n in ATLAS.nodes.values())
        context.close()
        browser.close()
    print("Kinds: ten counted cards, a grid of real thumbnails, cards for people, rows filtered by privacy, a page made in place")
    return UNHANDLED.report()


if __name__ == "__main__":
    raise SystemExit(main())
