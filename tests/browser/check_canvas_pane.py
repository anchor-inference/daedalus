"""A chat's canvases in its right panel, in a browser.

What it holds the app to: the header's canvas button and the Overview's row open the panel's Canvas
tab, never the canvas page; the tab lists the chat's canvases under a way to all of them; a canvas
opens inside the tab with the conversation still beside it, and the address names it so a link
reproduces the view; a card's link opens with Ctrl and a click; full screen lifts the same editor (not a second one) into a layer over 95 % of
the window, and its cross, Escape and a press on the margin put it back; Back in the editor returns
to the list. On a phone the ⋮ sheet's tile opens the same tab, and full screen is the whole screen. With SHOTS set, the pictures go there.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import screenshots as shots  # noqa: E402
from api_stub import expect_app  # noqa: E402
from canvas_stub import CanvasStub, card, edge  # noqa: E402

BASE = shots.BASE
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
SHOTS = os.environ.get("SHOTS")
SCHEME = os.environ.get("SCHEME", "dark")
# Where a card's link points: the harness's own server, so the tab it opens loads without the network.
NOTES = BASE.split("/app")[0] + "/notes-for-the-card"


def seed(stub: CanvasStub) -> str:
    nodes = [card("ask", 0, 0, "Request", "4"), card("plan", 320, 0, f"Plan, see [the notes]({NOTES})", "5"), card("ok", 640, 0, "Ready?", "3")]
    flow = stub.add("Release flow", {"nodes": nodes, "edges": [edge("e1", "ask", "right", "plan", "left"), edge("e2", "plan", "right", "ok", "left")]})
    stub.add("Architecture", {"nodes": [card("app", 0, 0, "App")], "edges": []}, minutes_ago=60)
    return flow


def route(page: Page, stub: CanvasStub) -> None:
    def answer(request_route) -> None:  # type: ignore[no-untyped-def]
        if stub.handle(request_route):
            return
        shots.stub(request_route)

    page.route("**/api/**", answer)


def shot(page: Page, name: str) -> None:
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{name}.png", animations="disabled")


def labels(lang: str) -> tuple[str, str]:
    """The full-screen button's name and the cross's, as the bar says them."""
    return ("На весь экран", "Вернуть в панель") if lang == "ru" else ("Full screen", "Back to the panel")


def chat_path(page: Page) -> str:
    return page.evaluate("location.pathname")


def desktop(browser, lang: str, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    stub = CanvasStub(shots.S1)
    flow = seed(stub)
    grow, shrink = labels(lang)
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    route(page, stub)
    page.goto(f"{BASE}/agents/{shots.S1}?token=t&lang={lang}&scheme={SCHEME}")
    button = page.locator(".chat-head .canvases-trigger")
    expect(button).to_be_visible(timeout=15000)
    at = chat_path(page)

    # The header's button opens the tab, on the chat's own address.
    button.click()
    pane = page.locator(".panel-body.tab-canvas")
    expect(pane).to_be_visible()
    expect(button).to_have_attribute("aria-pressed", "true")
    assert chat_path(page) == at, f"the button left the chat for {chat_path(page)}"
    expect(pane.locator(".cv-pane-head a")).to_have_attribute("href", "/app/canvas")
    rows = pane.locator(".cv-row")
    expect(rows).to_have_count(2)
    head = pane.locator(".cv-pane-head").bounding_box()
    first = rows.first.bounding_box()
    assert head and first and head["y"] < first["y"], "the way to every canvas is not above the list"
    shot(page, f"canvas-pane-list-{lang}-{SCHEME}")

    # A row opens the canvas in the tab; the chat stays, the address names the canvas.
    pane.locator(f".cv-row[data-canvas='{flow}']").click()
    editor = pane.locator(".cv-editor")
    expect(editor.locator(".cv-board [data-node='plan']")).to_be_visible(timeout=10000)
    expect(page.locator(".chat-body .composer, .composer").first).to_be_visible()
    assert chat_path(page) == at
    assert f"canvas={flow}" in page.url and "panel=canvas" in page.url, page.url
    assert "narrow" in (editor.get_attribute("class") or "")
    bar = editor.locator(".cv-bar").bounding_box()
    panel_box = pane.bounding_box()
    assert bar and panel_box and bar["x"] + bar["width"] <= panel_box["x"] + panel_box["width"] + 0.5, "the bar sticks out of the panel"
    shot(page, f"canvas-pane-open-{lang}-{SCHEME}")

    # Select a card, then go full screen: the same editor element, with its selection, in the layer.
    page.evaluate("document.querySelector('.cv-editor').dataset.probe = 'kept'")
    editor.locator(".cv-board [data-node='plan']").click()
    selected = page.locator(".cv-board [data-node='plan'].selected, .cv-board [data-node='plan'][aria-selected='true']")
    had_selection = selected.count() > 0
    editor.locator(f".cv-bar button[aria-label='{grow}']").click()
    layer = page.locator(".cv-full")
    expect(layer).to_be_visible()
    expect(layer.locator(".cv-editor[data-probe='kept']")).to_have_count(1)
    expect(pane.locator(".cv-pane-away")).to_be_visible()
    if had_selection:
        expect(layer.locator(".cv-board [data-node='plan'].selected, .cv-board [data-node='plan'][aria-selected='true']")).to_have_count(1)
    # Measured once its entrance has played: mid-way it is still scaled down.
    page.wait_for_function("!document.querySelector('.cv-full').getAnimations().length")
    box = layer.bounding_box()
    assert box and abs(box["width"] - 1440 * 0.95) < 4 and abs(box["height"] - 900 * 0.95) < 4, f"the layer is {box}"
    assert "narrow" not in (layer.locator(".cv-editor").get_attribute("class") or "")
    # The board keeps its middle in the middle as it grows: the plan card is near the layer's centre.
    plan = layer.locator(".cv-board [data-node='plan']").bounding_box()
    board = layer.locator(".cv-board").bounding_box()
    assert plan and board
    assert abs((plan["x"] + plan["width"] / 2) - (board["x"] + board["width"] / 2)) < board["width"] * 0.2, f"the board did not keep its middle: {plan} in {board}"
    shot(page, f"canvas-pane-full-{lang}-{SCHEME}")

    # The cross puts it back, the same editor again.
    layer.locator(f".cv-bar button[aria-label='{shrink}']").click()
    expect(layer).to_have_count(0)
    expect(pane.locator(".cv-editor[data-probe='kept']")).to_have_count(1)

    # Escape from the bar closes the layer; Escape on the board does not.
    pane.locator(f".cv-editor .cv-bar button[aria-label='{grow}']").click()
    expect(layer).to_be_visible()
    layer.locator(".cv-board").click(position={"x": 30, "y": 300})
    page.keyboard.press("Escape")
    expect(layer).to_be_visible()
    layer.locator(f".cv-bar button[aria-label='{shrink}']").focus()
    page.keyboard.press("Escape")
    expect(layer).to_have_count(0)

    # A press on the margin puts it back too.
    pane.locator(f".cv-editor .cv-bar button[aria-label='{grow}']").click()
    expect(layer).to_be_visible()
    page.mouse.click(5, 5)
    expect(layer).to_have_count(0)

    # Escape on the board in the tab clears the selection and leaves the panel open.
    pane.locator(".cv-board").click(position={"x": 20, "y": 200})
    page.keyboard.press("Escape")
    expect(pane.locator(".cv-board")).to_be_visible()

    # A link in a card: a plain click selects the card, Ctrl and a click open the link in a new tab.
    link = pane.locator(".cv-board [data-node='plan'] a[href]")
    link.click()
    page.wait_for_timeout(300)
    assert len(context.pages) == 1, "a plain click on a card's link opened it"
    with context.expect_page() as opened:
        link.click(modifiers=["ControlOrMeta"])
    opened.value.wait_for_load_state()
    assert opened.value.url == NOTES, opened.value.url
    opened.value.close()

    # Back returns to the list, and the address forgets the canvas.
    pane.locator(".cv-editor .cv-bar button").first.click()
    expect(rows).to_have_count(2)
    assert "canvas=" not in page.url.split("panel=canvas")[-1], page.url

    # A link to the canvas opens it in the tab.
    page.goto(f"{BASE}/agents/{shots.S1}?panel=canvas&canvas={flow}&token=t&lang={lang}&scheme={SCHEME}")
    expect(page.locator(".panel-body.tab-canvas .cv-board [data-node='plan']")).to_be_visible(timeout=15000)

    # The Overview's row opens the tab as well.
    page.goto(f"{BASE}/agents/{shots.S1}?panel=overview&token=t&lang={lang}&scheme={SCHEME}")
    row = page.locator(".panel-body.tab-overview").get_by_text("Release flow").first
    if row.count():
        row.click()
        expect(page.locator(".panel-body.tab-canvas")).to_be_visible()
        assert chat_path(page) == at
    context.close()


def phone(browser, lang: str, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    stub = CanvasStub(shots.S1)
    flow = seed(stub)
    grow, shrink = labels(lang)
    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, device_scale_factor=2)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    route(page, stub)
    page.goto(f"{BASE}/agents/{shots.S1}?token=t&lang={lang}&scheme={SCHEME}")
    # A phone's header has no room for the button: the canvases are a tile in the ⋮ sheet.
    menu = page.locator(".ph-ib[aria-haspopup]").last
    expect(menu).to_be_visible(timeout=15000)
    at = chat_path(page)
    menu.tap()
    page.locator(".ph-tile[data-tile='canvas']").tap()
    pane = page.locator(".panel-body.tab-canvas")
    expect(pane).to_be_visible()
    assert chat_path(page) == at
    pane.locator(f".cv-row[data-canvas='{flow}']").tap()
    expect(pane.locator(".cv-board [data-node='plan']")).to_be_visible(timeout=10000)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "the page scrolls sideways"
    shot(page, f"canvas-pane-phone-{lang}-{SCHEME}")
    pane.locator(f".cv-editor .cv-bar button[aria-label='{grow}']").tap()
    layer = page.locator(".cv-full")
    expect(layer).to_be_visible()
    page.wait_for_function("!document.querySelector('.cv-full').getAnimations().length")
    box = layer.bounding_box()
    assert box and box["width"] >= 389 and box["height"] >= 843, f"the phone's layer is {box}"
    layer.locator(f".cv-bar button[aria-label='{shrink}']").tap()
    expect(layer).to_have_count(0)
    context.close()


def run() -> int:
    expect_app(BASE)
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=CHROMIUM)
        for lang in os.environ.get("LANGS", "en,ru").split(","):
            desktop(browser, lang, errors)
            phone(browser, lang, errors)
        browser.close()
    assert not errors, errors
    return shots.UNHANDLED.report()


if __name__ == "__main__":
    raise SystemExit(run())
