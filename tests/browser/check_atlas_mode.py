"""Atlas is a third mode beside Agents and Orchestration: the mode menu reaches it and leaves it, its
column names its seven places, the palette and the capture key find it from any screen, Companion
is still where it was, and a phone draws the same column in its drawer with nothing wider than the
screen."""
from __future__ import annotations

import os

from api_stub import DEFAULT_APP, drawer_go, expect_app, open_drawer, switch_mode
from playwright.sync_api import sync_playwright
from screenshots import UNHANDLED, stub

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")


def main() -> int:
    expect_app(BASE)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM, headless=True, args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
        page = context.new_page()
        page.route("**/api/**", stub)
        page.goto(f"{BASE}/agents?token=t&lang=ru")
        page.wait_for_selector("nav.sidebar .sb-mode")
        switch_mode(page, "atlas")
        page.wait_for_selector(".atlas-sidebar [data-nav='atlas-wiki']")
        assert page.url.split("?")[0].endswith("/app/atlas"), page.url
        names = page.locator(".atlas-nav .sb-nav-t").all_inner_texts()
        assert names[:7] == ["Поток", "Вики", "Типы", "Граф", "Архивариус", "Источники", "Гигиена"], names
        # Every place has its name in full: none is cut to fit the column.
        assert page.locator(".atlas-nav .sb-nav-t").evaluate_all("els => els.every(e => e.scrollWidth <= e.clientWidth + 1)")
        assert page.locator(".atlas-archivist").inner_text().strip(), "the Archivist's state is said in the column"
        assert page.locator(".atlas-cluster-row").count() >= 10
        # The four places another screen fills are routed already.
        page.locator(".atlas-sidebar [data-nav='atlas-graph']").click()
        page.wait_for_selector(".atlas-placeholder[data-atlas-view='graph']")
        switch_mode(page, "orchestration")
        page.wait_for_url("**/app/orchestration**")
        switch_mode(page, "atlas")
        page.wait_for_selector(".atlas-sidebar")
        switch_mode(page, "agents")
        page.wait_for_url("**/app/agents**")
        page.wait_for_selector("nav.sidebar:not(.atlas-sidebar)")
        page.goto(f"{BASE}/companion?token=t&lang=ru")
        page.wait_for_selector(".pagehead h1, .companion", timeout=15000)
        assert "/app/companion" in page.url
        # The palette knows Atlas's places; the capture key opens from a screen of another mode.
        page.goto(f"{BASE}/inbox?token=t&lang=ru")
        page.wait_for_selector(".pagehead")
        page.keyboard.press("Control+k")
        page.wait_for_selector(".palette-sheet .combo-input")
        page.locator(".palette-sheet .combo-input").fill("Атлас: Вики")
        page.wait_for_timeout(300)
        assert any("Атлас: Вики" in row for row in page.locator(".palette-row").all_inner_texts())
        page.keyboard.press("Escape")
        page.keyboard.press("Control+Shift+Space")
        page.wait_for_selector(".atlas-capture-field")
        page.keyboard.press("Escape")
        page.wait_for_selector(".atlas-capture-field", state="detached")
        # A reload in Atlas comes back to Atlas: the mode is remembered.
        page.goto(f"{BASE}/atlas/wiki?token=t&lang=ru")
        page.wait_for_selector(".atlas-tree")
        page.goto(f"{BASE}?token=t&lang=ru")
        page.wait_for_url("**/app/atlas**")
        context.close()

        phone = browser.new_context(viewport={"width": 390, "height": 844}, color_scheme="dark", is_mobile=True, has_touch=True)
        page = phone.new_page()
        page.route("**/api/**", stub)
        page.goto(f"{BASE}/atlas?token=t&lang=ru")
        page.wait_for_selector(".atlas-drop")
        open_drawer(page)
        page.wait_for_selector(".ph-drawer-root.open .atlas-nav [data-nav='atlas-kinds']")
        page.locator(".ph-drawer-root.open [data-nav='atlas-kinds']").click()
        page.wait_for_selector(".atlas-kind-card")
        for path in ("/atlas", "/atlas/wiki", "/atlas/wiki/tokyo-trip-2027", "/atlas/kinds/image", "/atlas/kinds/person"):
            page.goto(f"{BASE}{path}?token=t&lang=ru")
            page.wait_for_selector(".atlas-page", timeout=15000)
            page.wait_for_timeout(500)
            width = page.evaluate("Math.max(document.documentElement.scrollWidth, document.querySelector('.main').scrollWidth)")
            assert width <= 390, f"{path} is {width}px wide on a 390px phone"
            # Every block keeps the page's gutters: nothing touches the screen's edges.
            touching = page.evaluate("""() => [...document.querySelectorAll('.atlas-drop, .atlas-composer, .atlas-kind-card, .atlas-card, .atlas-tile, .atlas-article, .atlas-tree-row')]
              .filter(e => { const r = e.getBoundingClientRect(); return r.width && (r.left < 8 || r.right > 382); }).map(e => e.className)""")
            assert not touching, f"{path}: {touching[:3]}"
        page.goto(f"{BASE}/atlas/kinds?token=t&lang=ru")
        page.wait_for_selector(".atlas-kind-card")
        drawer_go(page, "atlas-wiki")
        page.wait_for_selector(".atlas-tree")
        phone.close()
        browser.close()
    print("Atlas mode: reached and left from the mode menu, its seven places named, the palette and the capture key find it, Companion intact, a phone's drawer and pages fit 390 px")
    return UNHANDLED.report()


if __name__ == "__main__":
    raise SystemExit(main())
