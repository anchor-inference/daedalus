"""The knowledge graph: the stub's three hundred pages and nine hundred edges drawn on a canvas that
keeps answering while the layout settles (the longest task is measured and bounded), the cluster
layout, a filter, the contradictions, search that flies to a page, the inspector of a node and of an
edge with its reason, a link added with a required reason and deleted again, the neighbourhood of a
page by its deep link, the list of what is on screen for the keyboard, and the phone's bottom sheet."""
from __future__ import annotations

import os

from api_stub import ATLAS, DEFAULT_APP, expect_app
from playwright.sync_api import sync_playwright
from screenshots import UNHANDLED, stub

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
LONGEST_TASK_MS = 250
"""The longest main-thread task allowed while the graph settles: a frame's slice of simulation is
about seven milliseconds, so anything near this means the layout ran in one block."""

BIG_LONGEST_TASK_MS = 500
"""At three thousand nodes the answer itself is a few megabytes of JSON to parse; that task and React's
first render of the page are the longest, and the layout's slices must stay well under them."""
BIG_SETTLE_MS = 30000

WATCH_LONG_TASKS = """(() => {
  window.__long = [];
  new PerformanceObserver((list) => { for (const e of list.getEntries()) window.__long.push(e.duration); }).observe({ type: "longtask", buffered: true });
})();"""


def main() -> int:
    expect_app(BASE)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM, headless=True, args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": 1920, "height": 1080}, color_scheme="dark")
        page = context.new_page()
        page.route("**/api/**", stub)
        page.add_init_script(WATCH_LONG_TASKS)
        page.goto(f"{BASE}/atlas/memory/graph?token=t&lang=ru")
        page.wait_for_selector(".atlas-graph-canvas canvas[data-nodes='300']")
        # Responsive while the layout settles: a click on a control answers within a frame or two.
        page.wait_for_timeout(300)
        page.locator("[data-action='graph-filters']").click()
        page.wait_for_selector(".atlas-graph-filters")
        page.locator("[data-action='graph-filters']").click()
        page.wait_for_timeout(3500)
        longest = page.evaluate("() => Math.max(0, ...window.__long)")
        nodes_in_dom = page.evaluate("() => document.querySelectorAll('*').length")
        print(f"graph: longest task {longest:.0f} ms while settling, {nodes_in_dom} DOM nodes")
        assert longest < LONGEST_TASK_MS, longest
        # The legend, folded by default, names the clusters, and a click on one isolates it.
        page.locator("[data-action='legend']").click()
        assert page.locator(".atlas-graph-legend .atlas-legend-row").count() >= 10
        first = page.locator(".atlas-legend-row").first
        cluster = first.get_attribute("data-cluster")
        first.click()
        wanted = sum(1 for n in ATLAS.live() if n["cluster_id"] == cluster)
        page.wait_for_function(f"() => Number(document.querySelector('.atlas-graph-canvas canvas').dataset.nodes) === {wanted}")
        page.locator(f".atlas-legend-row[data-cluster='{cluster}']").click()
        page.wait_for_function("() => Number(document.querySelector('.atlas-graph-canvas canvas').dataset.nodes) === 300")
        page.locator("[data-action='legend']").click()
        assert page.locator(".atlas-legend-row").count() == 0
        # A page found by its title: the inspector shows its kind, cluster and links with their reasons.
        page.locator(".atlas-graph-search input").fill("Graphify — детерминированные AST-графы для кодовых баз")
        page.locator(".atlas-graph-search input").press("Enter")
        page.wait_for_selector(".atlas-graph-insp [data-inspect='node'][data-slug='graphify']")
        assert page.locator(".atlas-insp-edge").count() >= 1
        assert page.locator("[data-inspect='node'] .atlas-kind-chip").count() == 1
        # An edge in full: its relation and why.
        page.locator(".atlas-insp-edge").first.click()
        page.wait_for_selector("[data-inspect='edge'] .atlas-insp-whyfull")
        assert page.locator(".atlas-insp-whyfull").inner_text().strip()
        # Adding a link needs a reason.
        page.locator("[data-action='edge-new']").click()
        form = page.locator("[data-form='add-edge']")
        form.locator("input").nth(0).fill("Алекс К.")
        form.locator(".atlas-picker-option").first.click()
        form.locator("input").nth(0).fill("Поездка в Токио")
        form.locator(".atlas-picker-option").first.click()
        assert form.locator("[data-action='edge-save']").is_disabled()
        form.locator("textarea").fill("Алекс советует места для этой поездки")
        before = len(ATLAS.edges)
        form.locator("[data-action='edge-save']").click()
        page.wait_for_selector("[data-inspect='edge']")
        assert len(ATLAS.edges) == before + 1
        # And deleting one asks first.
        page.locator("[data-action='edge-delete']").click()
        page.locator(".confirm .btn.danger, [role='dialog'] .btn.danger").last.click()
        page.wait_for_function("() => !document.querySelector(\"[data-inspect='edge']\")")
        assert len(ATLAS.edges) == before
        # The cluster layout and the contradictions mode.
        page.locator(".atlas-graph-bar [role='radio']").nth(1).click()
        page.locator(".atlas-graph-bar [role='radio']").nth(3).click()
        page.wait_for_function("() => { const c = document.querySelector('.atlas-graph-canvas canvas'); return c && Number(c.dataset.nodes) < 300 && Number(c.dataset.edges) > 0; }")
        contradictions = sum(1 for e in ATLAS.live_edges() if e["relation"] == "contradicts")
        assert int(page.locator(".atlas-graph-canvas canvas").get_attribute("data-edges")) == contradictions
        page.locator(".atlas-graph-bar [role='radio']").nth(2).click()
        # A filter by kind narrows the canvas.
        page.locator("[data-action='graph-filters']").click()
        page.locator(".atlas-fchip[data-kind='person']").click()
        page.wait_for_function("() => Number(document.querySelector('.atlas-graph-canvas canvas').dataset.nodes) === 30")
        page.locator("[data-action='graph-clear']").click()
        # The keyboard's way in: the list of what is on screen.
        page.locator("[data-action='graph-list']").click()
        page.wait_for_selector(".atlas-graph-listview .atlas-listnode")
        page.locator(".atlas-graph-listview .atlas-listnode").first.focus()
        page.keyboard.press("Enter")
        page.wait_for_selector("[data-inspect='node']")
        # The deep link opens a neighbourhood.
        page.goto(f"{BASE}/atlas/memory/graph?focus=tokyo-trip-2027&token=t&lang=ru")
        page.wait_for_selector(".atlas-graph-focus")
        page.wait_for_selector("[data-inspect='node'][data-slug='tokyo-trip-2027']")
        assert int(page.locator(".atlas-graph-canvas canvas").get_attribute("data-nodes")) < 300
        context.close()
        # Three thousand pages and nine thousand edges: the page stays responsive while they settle.
        context = browser.new_context(viewport={"width": 1920, "height": 1080}, color_scheme="dark")
        page = context.new_page()
        page.route("**/api/**", stub)
        page.add_init_script(WATCH_LONG_TASKS)
        page.goto(f"{BASE}/atlas/memory/graph?big=1&token=t&lang=ru")
        page.wait_for_selector(".atlas-graph-canvas canvas[data-nodes='3000']", timeout=60000)
        page.locator("[data-action='graph-filters']").click()
        page.wait_for_selector(".atlas-graph-filters", timeout=2000)
        page.wait_for_selector(".atlas-graph-canvas canvas[data-settled='1']", timeout=60000)
        settle = int(page.locator(".atlas-graph-canvas canvas").get_attribute("data-settle-ms"))
        longest = page.evaluate("() => Math.max(0, ...window.__long)")
        nodes_in_dom = page.evaluate("() => document.querySelectorAll('*').length")
        print(f"graph at 3000/9000: settled in {settle} ms, longest task {longest:.0f} ms, {nodes_in_dom} DOM nodes")
        assert longest < BIG_LONGEST_TASK_MS, longest
        assert settle < BIG_SETTLE_MS, settle
        context.close()
        # A phone: the canvas full width, the inspector a bottom sheet, nothing past the edges.
        context = browser.new_context(viewport={"width": 390, "height": 844}, color_scheme="dark", is_mobile=True, has_touch=True)
        page = context.new_page()
        page.route("**/api/**", stub)
        page.goto(f"{BASE}/atlas/memory/graph?focus=graphify&token=t&lang=ru")
        page.wait_for_selector(".atlas-graph-canvas canvas")
        page.wait_for_selector(".atlas-graph-sheet [data-inspect='node']")
        assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
        box = page.locator(".atlas-graph-stage").bounding_box()
        assert box and box["x"] >= 8 and box["x"] + box["width"] <= 390 - 8, box
        context.close()
        browser.close()
    print("Graph: settles without a long task, legend, search flies, node and edge inspected, link added with a reason and deleted, clusters, contradictions, kind filter, list for the keyboard, neighbourhood, phone sheet")
    return UNHANDLED.report()


if __name__ == "__main__":
    raise SystemExit(main())
