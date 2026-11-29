"""Atlas is a third mode beside Agents and Orchestration: the mode menu reaches it and leaves it, its
column names its eight places (its own Settings last), the palette and the capture key find it from any screen, Companion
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
        assert names[:8] == ["Поток", "Архивариус", "Вики", "Типы", "Граф", "Источники", "Гигиена", "Настройки"], names
        # The mode's own Settings, last in the list with the gear, opens inside the mode with the mode's rows.
        assert page.locator(".atlas-nav [data-nav='atlas-settings'] svg").count() == 1
        page.locator(".atlas-sidebar [data-nav='atlas-settings']").click()
        page.wait_for_selector(".atlas-settings [data-setting='atlas.compile_preset']")
        for row in ("atlas.enabled", "atlas.vault", "atlas.vision_preset", "atlas.concurrent_drops", "atlas.usd_per_day", "atlas.usd_per_import",
                    "atlas.questions_open", "atlas.max_file_mb", "atlas.nightly"):
            assert page.locator(f".atlas-settings [data-setting='{row}']").count() == 1, row
        assert page.url.split("?")[0].endswith("/app/atlas/settings"), page.url
        assert page.locator(".atlas-sidebar").count() == 1, "the mode's column stays beside its settings"
        # Every place has its name in full: none is cut to fit the column.
        assert page.locator(".atlas-nav .sb-nav-t").evaluate_all("els => els.every(e => e.scrollWidth <= e.clientWidth + 1)")
        assert page.locator(".atlas-archivist").inner_text().strip(), "the Archivist's state is said in the column"
        assert page.locator(".atlas-cluster-row").count() >= 10
        page.locator(".atlas-sidebar [data-nav='atlas-graph']").click()
        page.wait_for_selector(".atlas-graph[data-atlas-view='graph']")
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
        page.locator(".palette-sheet .combo-input").fill("Атлас: Настройки")
        page.wait_for_timeout(300)
        assert any("Атлас: Настройки" in row for row in page.locator(".palette-row").all_inner_texts())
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
        for path in ("/atlas", "/atlas/settings", "/atlas/wiki", "/atlas/wiki/tokyo-trip-2027", "/atlas/kinds/image", "/atlas/kinds/person"):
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
    print("Atlas mode: reached and left from the mode menu, its eight places named with its own Settings, the palette and the capture key find it, Companion intact, a phone's drawer and pages fit 390 px")
    return UNHANDLED.report()


if __name__ == "__main__":
    raise SystemExit(main())
