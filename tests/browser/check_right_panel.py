"""The right panel's strip of tabs, its Subagents tab and its Browser tab, at the widths the panel takes.

At a 1920 window, dark, in Russian and English:

- the strip of tabs, holding more tools than it shows, moves along under a plain mouse wheel; it
  scrolled only with Shift held, and the page under it does not move;
- with a helper open in the Subagents tab, the list of helpers stays closed while the panel is dragged
  wide, narrow and wide again and expanded over the chat; it opened by itself past 560 px. Its button
  still opens it, docked beside the conversation in a wide panel;
- the Browser tab keeps the list of actions under the picture, the whole width of the tool, in a
  narrow window, at the default panel width, dragged to 1000 px and expanded; a panel 900 px wide put
  it in a column beside the picture, from the first look.

With SHOTS set to a directory, a picture of each state is written there.

    cd miniapp && npm run build
    python3 tests/browser/serve_app.py <port> <root with app -> miniapp/dist> &
    APP_URL=http://127.0.0.1:<port>/app python3 tests/browser/check_right_panel.py

Exit 0 when every step holds.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_subagents_tab  # noqa: E402
from api_stub import DEFAULT_APP, expect_app  # noqa: E402
from browser_stub import render_scenes  # noqa: E402
from check_browser_panel_fit import ROOT, live, open_tool, set_panel_width  # noqa: E402
from screenshots import S1, S12, UNHANDLED, stub  # noqa: E402

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
SHOTS = os.environ.get("SHOTS")


def shot(page: Page, name: str) -> None:
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{name}.png")


def strip_wheel(browser, lang: str, problems: list[str]) -> None:  # type: ignore[no-untyped-def]
    say = lambda text: problems.append(f"[{lang} strip] {text}")  # noqa: E731
    context = browser.new_context(viewport={"width": 1920, "height": 1080}, color_scheme="dark")
    page = context.new_page()
    page.route("**/api/**", stub)
    page.goto(f"{BASE}/agents/{S1}?token=t&scheme=dark&lang={lang}&panel=overview", wait_until="networkidle")
    strip = page.locator(".panel .panel-tablist")
    expect(strip).to_be_visible(timeout=20000)
    set_panel_width(page, 400)
    # Open tools from the "+" until the strip holds more than it shows, even as icons alone.
    measure = "() => { const s = document.querySelector('.panel .panel-tablist'); return { left: s.scrollLeft, room: s.scrollWidth - s.clientWidth }; }"
    opened = 0
    # Measured on the Overview: the open tab shows its word, so which tab is open changes the room. A
    # couple of tabs past the edge, so the wheel has somewhere to go.
    while page.evaluate(measure)["room"] <= 60:
        page.locator(".panel .panel-add").click()
        page.wait_for_selector(".panel-tools [data-tool]", timeout=5000)
        rows = page.locator(".panel-tools [data-tool]:not(.open)")
        if not rows.count():
            page.keyboard.press("Escape")
            break
        rows.first.click()
        opened += 1
        page.locator('.panel .panel-tab[data-tab="overview"]').click()
        page.wait_for_timeout(200)
    before = page.evaluate(measure)
    if before["room"] <= 1:
        say(f"the strip never overflowed after opening {opened} tools: {before}")
        context.close()
        return
    if before["left"] > 1:
        say(f"the strip is not at its start on the Overview: {before}")
    box = strip.bounding_box()
    assert box
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.wheel(0, 120)
    page.wait_for_timeout(250)
    after = page.evaluate(measure)
    print(f"[{lang}] strip: {opened} tools opened, room {before['room']}px, scrolled {before['left']} -> {after['left']}")
    if after["left"] <= before["left"] + 1:
        say(f"a plain wheel did not move the strip: {before} -> {after}")
    page.mouse.wheel(0, 5000)
    page.wait_for_timeout(250)
    end = page.evaluate(measure)
    if abs(end["left"] - end["room"]) > 1:
        say(f"wheeling on did not reach the strip's end: {end}")
    page.mouse.wheel(0, -5000)
    page.wait_for_timeout(250)
    if page.evaluate(measure)["left"] > 1:
        say("wheeling back did not return the strip to its start")
    if page.evaluate("document.scrollingElement.scrollTop") != 0:
        say("the page moved under the strip")
    page.mouse.wheel(0, 360)
    page.wait_for_timeout(250)
    if lang == "ru":
        shot(page, "1-tab-strip-wheeled-ru")
    context.close()


def subagents_resize(browser, lang: str, problems: list[str]) -> None:  # type: ignore[no-untyped-def]
    say = lambda text: problems.append(f"[{lang} subagents] {text}")  # noqa: E731
    context = browser.new_context(viewport={"width": 1920, "height": 1080}, color_scheme="dark")
    page = context.new_page()
    page.route("**/api/**", stub)
    page.goto(f"{BASE}/agents/{S1}?token=t&scheme=dark&lang={lang}&panel=subagents&sub={S12}", wait_until="networkidle")
    scope = page.locator(".panel")
    toggle = scope.locator(".subagent-rail-toggle")
    expect(toggle).to_be_visible(timeout=20000)
    rail = scope.locator(".subagent-rail")

    def closed(label: str) -> None:
        page.wait_for_timeout(250)
        width = page.evaluate("() => Math.round(document.querySelector('.subagent-open').getBoundingClientRect().width)")
        roomy = page.evaluate("() => document.querySelector('.subagent-open').classList.contains('roomy')")
        print(f"[{lang}] subagents {label}: view {width}px, roomy {roomy}, list shown {rail.count() > 0}")
        if rail.count():
            say(f"{label}: the list of helpers opened by itself at a view {width}px wide")
        if toggle.get_attribute("aria-expanded") != "false":
            say(f"{label}: the list's button says it is open")

    closed("first look")
    for target in (900, 420, 1000):
        set_panel_width(page, target)
        closed(f"panel {target}")
    if not page.evaluate("() => document.querySelector('.subagent-open').classList.contains('roomy')"):
        say("a panel 1000 px wide is not wide enough to dock the list, so the check proves nothing")
    if lang == "ru":
        shot(page, "2-subagents-wide-list-closed-ru")
    page.keyboard.press("Control+Shift+Period")
    page.wait_for_selector(".panel.full", timeout=5000)
    closed("expanded")
    page.keyboard.press("Control+Shift+Period")
    page.wait_for_selector(".panel:not(.full)", timeout=5000)
    # By hand it still opens, beside the conversation in a panel with the room.
    toggle.click()
    expect(scope.locator(".subagent-rail.docked")).to_be_visible(timeout=5000)
    if lang == "ru":
        shot(page, "2-subagents-wide-list-opened-by-hand-ru")
    context.close()


def browser_log(browser, scenes, problems: list[str]) -> None:  # type: ignore[no-untyped-def]
    say = lambda text: problems.append(f"[browser] {text}")  # noqa: E731
    _, page = open_tool(browser, scenes)
    live(page)
    page.mouse.move(5, 5)
    place = f"""() => {{
      const main = document.querySelector('{ROOT} .bp-main').getBoundingClientRect();
      const pic = document.querySelector('{ROOT} .bp-stage-wrap').getBoundingClientRect();
      const log = document.querySelector('{ROOT} .bp-log').getBoundingClientRect();
      const open = document.querySelector('{ROOT} .bp-log').classList.contains('open');
      return {{ panel: Math.round(document.querySelector('.panel').getBoundingClientRect().width), open,
        below: log.top >= pic.bottom - 2, beside: log.left >= pic.right - 1,
        full: Math.abs(log.width - main.width) <= 1 && Math.abs(pic.width - main.width) <= 1 }};
    }}"""

    def check(label: str) -> None:
        page.wait_for_timeout(300)
        got = page.evaluate(place)
        print(f"[browser] {label}: {got}")
        if not got["open"]:
            say(f"{label}: the list of actions is not open in the panel")
        if got["beside"] or not got["below"] or not got["full"]:
            say(f"{label}: the list of actions is not under the picture across the tool's width: {got}")

    check("1920 default panel")
    page.set_viewport_size({"width": 1280, "height": 800})
    check("1280 default panel")
    page.set_viewport_size({"width": 1920, "height": 1080})
    for target in (400, 1000):
        set_panel_width(page, target)
        check(f"1920 panel {target}")
    shot(page, "3-browser-wide-panel-actions-below-ru")
    page.keyboard.press("Control+Shift+Period")
    page.wait_for_selector(".panel.full", timeout=5000)
    check("1920 expanded")
    shot(page, "3-browser-expanded-actions-below-ru")
    page.context.close()


def main() -> int:
    expect_app(BASE)
    check_subagents_tab.scene()
    problems: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        scenes = render_scenes(browser)
        steps = [(f"{lang} {name}", step, lang) for lang in ("ru", "en") for name, step in (("strip", strip_wheel), ("subagents", subagents_resize))]
        for label, step, lang in [*steps, ("browser", None, "ru")]:
            # Every step is looked at; the failures are listed together.
            try:
                browser_log(browser, scenes, problems) if step is None else step(browser, lang, problems)
            except Exception as exc:  # noqa: BLE001
                problems.append(f"[{label}] {' '.join(str(exc).split())[:300]}")
        browser.close()
    for problem in problems:
        print("FAIL", problem)
    if problems:
        return 1
    print("the strip wheels without Shift, the list of helpers opens only by hand, the actions stay under the picture: passed")
    return UNHANDLED.report()


if __name__ == "__main__":
    sys.exit(main())
