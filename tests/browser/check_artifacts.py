"""Artifacts in a browser: the list, a page, a design's canvas, versions and the chat's tab.

What it holds the app to: the list shows a chat's artifacts newest first and filters them by kind; a
page opens as one frame with exactly the sandbox the contract names, loaded from the frame base the
host gave; a design opens as a canvas of its artboards, each a live frame with its numbered name on a
strip, the index's heading and sticky drawn between them, its pages switchable from the page's name;
the view zooms (the menu on the percentage, the keys, Ctrl and the wheel around the cursor), fits,
and pans by a drag with the hand; zoomed in, the artboards far from the window are placeholders
rather than frames; an artboard is chosen with a click, focused with Enter, a double click or the
button on its strip, and left with Escape; Present runs through them with the arrows; an error a frame reports
lands on its strip; an older version is shown read only and restored; the event `artifact.changed`
brings the new version in and reloads only the artboard that changed; the chat's Artifacts tab lists
them and opens one beside the conversation. Nothing scrolls sideways at 1440 or at 390, where the
canvas pans with one finger and zooms with two. With SHOTS set, the pictures go there.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import screenshots as shots  # noqa: E402
from api_stub import expect_app  # noqa: E402
from artifacts_stub import DONE, ArtifactStub  # noqa: E402
from event_feed import EventFeed  # noqa: E402

BASE = shots.BASE
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
SHOTS = os.environ.get("SHOTS")
SCHEME = os.environ.get("SCHEME", "dark")
APP_ORIGIN = BASE.split("/app")[0]
PAGE = ArtifactStub.PAGE
DESIGN = ArtifactStub.DESIGN

WORDS = {
    "en": {"designs": "Designs", "any": "Any kind", "versions": "Versions", "restore": "Restore", "zoom_in": "Zoom in", "fit": "Show everything", "back": "Back", "counter": "{at} of {count}", "archive": "Archive", "tab": "All artifacts"},
    "ru": {"designs": "Дизайны", "any": "Любые", "versions": "Версии", "restore": "Восстановить", "zoom_in": "Приблизить", "fit": "Показать всё", "back": "Назад", "counter": "{at} из {count}", "archive": "Archive", "tab": "Все артефакты"},
}


def shot(page: Page, name: str) -> None:
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{name}.png", animations="disabled")


def watch(page: Page, stub: ArtifactStub, errors: list[str]) -> None:
    """Errors of the app's own page. What an artboard says on its console is the artboard's: the stub's
    Payment frame reports a missing key on purpose, and the app is checked for showing it, not for it.
    A script from elsewhere that the index asks for (Telegram's, outside Telegram) may fail to load on a
    machine with no network; that is the network's, not the app's."""
    door = stub.door.origin if stub.door else "-"
    page.on("pageerror", lambda error: errors.append(f"pageerror: {error}"))

    def console(message) -> None:  # type: ignore[no-untyped-def]
        if message.type != "error":
            return
        where = (message.location or {}).get("url", "")
        if where.startswith(door) or (where and not where.startswith(APP_ORIGIN)):
            return
        errors.append(f"console: {message.text} ({where})")

    page.on("console", console)


def route(page: Page, stub: ArtifactStub, feed: EventFeed | None = None) -> None:
    def answer(request_route) -> None:  # type: ignore[no-untyped-def]
        if stub.handle(request_route):
            return
        shots.stub(request_route)

    page.route("**/api/**", answer)
    if feed:
        page.route("**/api/events**", feed.route)


def no_sideways(page: Page, where: str) -> None:
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"{where}: the page scrolls sideways by {wide}px"


def zoom_value(page: Page) -> int:
    return int(page.locator(".cv-zoom").inner_text().strip().rstrip("%"))


def zoom_menu(page: Page, item: str) -> None:
    page.locator(".cv-zoom").click()
    page.get_by_role("menuitem", name=item).click()


def world_transform(page: Page) -> str:
    return page.locator(".af-world").evaluate("element => element.style.transform")


def desktop(browser, lang: str, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    words = WORDS[lang]
    stub = ArtifactStub(shots.S1)
    stub.start(APP_ORIGIN)
    feed = EventFeed()
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    watch(page, stub, errors)
    route(page, stub, feed)
    try:
        # The list: newest first, each row saying what it is, filtered by kind.
        page.goto(f"{BASE}/artifacts?session={shots.S1}&token=t&lang={lang}&scheme={SCHEME}")
        rows = page.locator(".list-row-wrap[data-artifact]")
        expect(rows).to_have_count(2, timeout=15000)
        assert [rows.nth(i).get_attribute("data-artifact") for i in range(2)] == [DESIGN, PAGE], "not newest first"
        expect(rows.first).to_contain_text("Checkout flow")
        no_sideways(page, "the list at 1440")
        shot(page, f"artifacts-list-{lang}-{SCHEME}")
        page.get_by_role("radio", name=words["designs"]).or_(page.get_by_role("button", name=words["designs"])).first.click()
        expect(rows).to_have_count(1)
        page.get_by_role("radio", name=words["any"]).or_(page.get_by_role("button", name=words["any"])).first.click()
        expect(rows).to_have_count(2)

        # A page: one frame, exactly the contract's sandbox, from the host's frame base.
        rows.nth(1).locator(".list-row").click()
        viewer = page.locator(f".af-viewer[data-artifact='{PAGE}']")
        expect(viewer).to_be_visible(timeout=10000)
        assert f"/app/artifacts/{PAGE}" in page.url, page.url
        frame = viewer.locator("iframe.af-page-frame")
        expect(frame).to_have_count(1)
        assert frame.get_attribute("sandbox") == "allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox", frame.get_attribute("sandbox")
        assert frame.get_attribute("referrerpolicy") == "no-referrer"
        assert (frame.get_attribute("src") or "").startswith(stub.door.origin + "/a/"), frame.get_attribute("src")  # type: ignore[union-attr]
        expect(page.frame_locator(".af-page-frame").locator("h1")).to_have_text("Simple, honest pricing", timeout=10000)
        expect(viewer.locator(".af-version")).to_contain_text("3")
        no_sideways(page, "the page at 1440")
        shot(page, f"artifacts-page-{lang}-{SCHEME}")

        # Versions: an older one read only, then restored as a new version.
        viewer.get_by_role("button", name=words["versions"]).click()
        drawer = viewer.locator(".af-versions")
        expect(drawer.locator(".af-version-row")).to_have_count(3)
        drawer.locator(".af-version-row[data-version='1']").click()
        older = viewer.locator(".af-older")
        expect(older).to_be_visible()
        expect(older.frame_locator("iframe").locator("h1")).to_have_text("Pricing", timeout=10000)
        shot(page, f"artifacts-versions-{lang}-{SCHEME}")
        older.get_by_role("button", name=words["restore"]).click()
        expect(older).to_have_count(0)
        expect(viewer.locator(".af-version")).to_contain_text("4")
        expect(drawer.locator(".af-version-row")).to_have_count(4)
        assert any(method == "POST" and path.endswith("/restore") and body == {"version": 1} for method, path, body in stub.calls), stub.calls
        expect(page.frame_locator(".af-page-frame").locator("h1")).to_have_text("Pricing", timeout=10000)

        # A design: its artboards live, each with its strip; the notes; its pages.
        page.goto(f"{BASE}/artifacts/{DESIGN}?token=t&lang={lang}&scheme={SCHEME}")
        canvas = page.locator(".af-canvas")
        expect(canvas).to_be_visible(timeout=10000)
        boards = page.locator(".af-board")
        expect(boards).to_have_count(4)
        expect(page.locator(".af-strip")).to_have_count(4)
        # The strips number the artboards in the order the index lists them.
        expect(page.locator(".af-strip[data-board='Cart.html'] .af-strip-name")).to_have_text("1. Cart")
        expect(page.locator(".af-strip[data-board='Done.html'] .af-strip-name")).to_have_text("4. Done")
        expect(page.locator("[data-el='t1'][data-type='text']")).to_have_text("Checkout, desktop and phone")
        expect(page.locator("[data-el='n1'][data-type='sticky']")).to_be_visible()
        # The tools at the foot, and the hand for what follows: this check looks, the others edit.
        expect(page.locator(".cv-toolbar [data-tool]")).to_have_count(7)
        expect(page.locator(".cv-toolbar [data-action='ask-agent']")).to_be_visible()
        canvas.focus()
        page.keyboard.press("h")
        expect(page.locator(".cv-toolbar [data-tool='hand']")).to_have_attribute("aria-pressed", "true")
        expect(page.locator(".af-board.live iframe")).to_have_count(4)
        for iframe in page.locator(".af-board iframe").all():
            assert iframe.get_attribute("sandbox") == "allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox"
        expect(page.frame_locator("[data-board='Cart.html'] iframe").locator("h1")).to_have_text("Your cart", timeout=10000)
        # The Payment frame reports an error through the bridge; its strip shows it.
        expect(page.locator(".af-strip[data-board='Payment.html'] .af-strip-error")).to_be_visible(timeout=10000)
        expect(page.locator(".af-strip[data-board='Cart.html'] .af-strip-error")).to_have_count(0)
        no_sideways(page, "the design at 1440")
        shot(page, f"artifacts-design-{lang}-{SCHEME}")

        # Zoom: the menu on the percentage, Ctrl and the wheel around the cursor, and the fit back.
        fitted = zoom_value(page)
        zoom_menu(page, words["zoom_in"])
        assert zoom_value(page) > fitted, (fitted, zoom_value(page))
        zoom_menu(page, words["fit"])
        assert zoom_value(page) == fitted
        box = canvas.bounding_box()
        assert box
        cart = page.locator(".af-board[data-board='Cart.html']").bounding_box()
        assert cart
        point = (cart["x"] + cart["width"] / 2, cart["y"] + cart["height"] / 2)
        page.mouse.move(*point)
        page.keyboard.down("Control")
        page.mouse.wheel(0, -300)
        page.keyboard.up("Control")
        page.wait_for_function(f"parseInt(document.querySelector('.cv-zoom').textContent) > {fitted}")
        after = page.locator(".af-board[data-board='Cart.html']").bounding_box()
        assert after and after["width"] > cart["width"]
        # The point under the cursor stays under it: the cart's middle is where it was.
        assert abs(after["x"] + after["width"] / 2 - point[0]) < 4 and abs(after["y"] + after["height"] / 2 - point[1]) < 4, (point, after)

        # Zoomed far into the middle, the artboards far from the window are placeholders, not frames.
        canvas.focus()
        page.keyboard.press("Shift+Digit1")
        assert zoom_value(page) == fitted
        for _ in range(12):
            page.keyboard.press("=")
        assert zoom_value(page) == 400, zoom_value(page)
        expect(page.locator(".af-board.waiting")).not_to_have_count(0)
        assert page.locator(".af-board.waiting iframe").count() == 0
        expect(page.locator(".af-board.waiting .af-board-wait").first).not_to_be_empty()
        page.keyboard.press("Shift+Digit1")
        expect(page.locator(".af-board.live iframe")).to_have_count(4)

        # A drag on the canvas pans it.
        before = world_transform(page)
        start = (box["x"] + box["width"] - 60, box["y"] + box["height"] - 90)
        page.mouse.move(*start)
        page.mouse.down()
        page.mouse.move(start[0] - 120, start[1] - 40, steps=6)
        page.mouse.up()
        assert world_transform(page) != before, "the drag did not pan"
        page.keyboard.press("Shift+Digit1")

        # Choose an artboard, focus it with Enter, step with the arrows, leave with Escape.
        page.locator(".af-board[data-board='Cart.html'] .af-board-shield").click()
        expect(page.locator(".af-board.selected")).to_have_attribute("data-board", "Cart.html")
        expect(page.locator(".af-board[data-board='Cart.html'] .af-board-shield")).to_have_count(0)
        page.keyboard.press("Enter")
        stage = page.locator(".af-stage.focus")
        expect(stage).to_be_visible()
        expect(stage.locator(".af-stage-name")).to_have_text("Cart")
        expect(stage.frame_locator("iframe").locator("h1")).to_have_text("Your cart", timeout=10000)
        shot(page, f"artifacts-focus-{lang}-{SCHEME}")
        page.keyboard.press("ArrowRight")
        expect(stage.locator(".af-stage-name")).to_have_text("Shipping")
        page.keyboard.press("Escape")
        expect(stage).to_have_count(0)
        # A double click on another artboard focuses it too.
        page.locator(".af-board[data-board='Done.html'] .af-board-shield").dblclick()
        expect(page.locator(".af-stage.focus .af-stage-name")).to_have_text("Done")
        page.keyboard.press("Escape")
        expect(page.locator(".af-stage")).to_have_count(0)
        # And so does the button at the end of an artboard's strip.
        strip = page.locator(".af-strip[data-board='Shipping.html']")
        strip.hover()
        strip.locator("[data-action='focus']").click()
        expect(page.locator(".af-stage.focus .af-stage-name")).to_have_text("Shipping")
        page.keyboard.press("Escape")
        expect(page.locator(".af-stage")).to_have_count(0)
        page.locator(".af-board[data-board='Done.html'] .af-board-shield").click()

        # Present runs through the artboards in order over the whole window.
        # From the artboard last focused (Done, the fourth), as the canvas chose it on the way out.
        canvas.focus()
        page.keyboard.press("Control+Enter")
        show = page.locator("body > .af-stage.present")
        expect(show).to_be_visible()
        expect(show.locator(".af-stage-count")).to_have_text(words["counter"].format(at=4, count=4))
        page.keyboard.press("ArrowLeft")
        expect(show.locator(".af-stage-count")).to_have_text(words["counter"].format(at=3, count=4))
        expect(show.frame_locator("iframe").locator("h1")).to_have_text("Payment", timeout=10000)
        show_box = show.bounding_box()
        assert show_box and show_box["width"] >= 1439 and show_box["height"] >= 899, show_box
        shot(page, f"artifacts-present-{lang}-{SCHEME}")
        page.keyboard.press("Escape")
        expect(show).to_have_count(0)

        # The design's pages, from the page's name at the top.
        pages = page.locator(".cv-top [data-action='pages']")
        expect(pages).to_have_text("Checkout")
        pages.click()
        page.get_by_role("menuitem", name=words["archive"]).click()
        expect(boards).to_have_count(1)
        expect(pages).to_have_text(words["archive"])
        expect(page.locator(".af-strip .af-strip-name")).to_have_text("1. Old cart")
        pages.click()
        page.get_by_role("menuitem", name="Checkout").click()
        expect(boards).to_have_count(4)

        # A new version arrives by the event: only the artboard that changed reloads.
        expect(page.locator(".af-board.live iframe")).to_have_count(4)
        cart_src = page.locator("[data-board='Cart.html'] iframe").get_attribute("src")
        done_src = page.locator("[data-board='Done.html'] iframe").get_attribute("src")
        made = stub.commit(DESIGN, {"Done.html": DONE.replace("Thank you, Alex", "Thanks again, Alex")}, label="Warmer thanks")
        for _ in range(40):
            if feed.connected():
                break
            page.wait_for_timeout(100)
        feed.send("artifact.changed", {"id": DESIGN, "version": made, "author": "agent", "paths": ["Done.html"]})
        expect(page.locator(".af-version")).to_contain_text(str(made), timeout=10000)
        expect(page.frame_locator("[data-board='Done.html'] iframe").locator("h1")).to_have_text("Thanks again, Alex", timeout=10000)
        assert page.locator("[data-board='Cart.html'] iframe").get_attribute("src") == cart_src, "an unchanged artboard reloaded"
        assert page.locator("[data-board='Done.html'] iframe").get_attribute("src") != done_src

        # The chat's tab: the chat's artifacts, one opened beside the conversation.
        page.goto(f"{BASE}/agents/{shots.S1}?panel=artifacts&token=t&lang={lang}&scheme={SCHEME}")
        pane = page.locator(".af-pane")
        expect(pane).to_be_visible(timeout=15000)
        expect(pane.locator(".list-row-wrap[data-artifact]")).to_have_count(2)
        expect(pane.locator(".af-pane-head a")).to_have_text(words["tab"])
        pane.locator(f".list-row-wrap[data-artifact='{PAGE}'] .list-row").click()
        framed = pane.locator(".af-viewer.narrow iframe.af-page-frame")
        expect(framed).to_be_visible(timeout=10000)
        # Version 1 restored earlier in this run is the live one now.
        expect(page.frame_locator(".af-pane iframe.af-page-frame").locator("h1")).to_have_text("Pricing", timeout=10000)
        # The frame fills the tab under its bar, not the browser's default 150 px.
        framed_box, pane_box = framed.bounding_box(), pane.bounding_box()
        assert framed_box and pane_box and framed_box["height"] > pane_box["height"] - 120, (framed_box, pane_box)
        assert "panel=artifacts" in page.url and f"artifact={PAGE}" in page.url, page.url
        assert page.evaluate("location.pathname").endswith(shots.S1)
        no_sideways(page, "the chat with its tab at 1440")
        shot(page, f"artifacts-pane-{lang}-{SCHEME}")
    finally:
        context.close()
        feed.close()
        stub.close()


def touch(session, kind: str, points: list[tuple[float, float]]) -> None:  # type: ignore[no-untyped-def]
    session.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": [{"x": x, "y": y, "id": i} for i, (x, y) in enumerate(points)]})


def phone(browser, lang: str, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    stub = ArtifactStub(shots.S1)
    stub.start(APP_ORIGIN)
    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, device_scale_factor=2)
    page = context.new_page()
    watch(page, stub, errors)
    route(page, stub)
    try:
        page.goto(f"{BASE}/artifacts?token=t&lang={lang}&scheme={SCHEME}")
        rows = page.locator(".list-row-wrap[data-artifact]")
        expect(rows).to_have_count(2, timeout=15000)
        no_sideways(page, "the list at 390")
        shot(page, f"artifacts-list-phone-{lang}-{SCHEME}")

        rows.nth(1).locator(".list-row").tap()
        frame = page.locator("iframe.af-page-frame")
        expect(frame).to_be_visible(timeout=10000)
        expect(page.frame_locator(".af-page-frame").locator("h1")).to_have_text("Simple, honest pricing", timeout=10000)
        box = frame.bounding_box()
        assert box and box["width"] >= 389, box
        no_sideways(page, "the page at 390")
        shot(page, f"artifacts-page-phone-{lang}-{SCHEME}")

        page.goto(f"{BASE}/artifacts/{DESIGN}?token=t&lang={lang}&scheme={SCHEME}")
        canvas = page.locator(".af-canvas")
        expect(canvas).to_be_visible(timeout=10000)
        expect(page.locator(".af-board")).to_have_count(4)
        no_sideways(page, "the design at 390")
        shot(page, f"artifacts-design-phone-{lang}-{SCHEME}")
        area = canvas.bounding_box()
        assert area
        session = context.new_cdp_session(page)
        # One finger pans.
        before = world_transform(page)
        x, y = area["x"] + area["width"] / 2, area["y"] + area["height"] - 120
        touch(session, "touchStart", [(x, y)])
        for step in range(1, 7):
            touch(session, "touchMove", [(x - step * 15, y - step * 10)])
        touch(session, "touchEnd", [])
        assert world_transform(page) != before, "one finger did not pan"
        # Two fingers pinch it closer.
        zoom = zoom_value(page)
        cx, cy = area["x"] + area["width"] / 2, area["y"] + area["height"] / 2
        touch(session, "touchStart", [(cx - 30, cy), (cx + 30, cy)])
        for step in range(1, 9):
            touch(session, "touchMove", [(cx - 30 - step * 12, cy), (cx + 30 + step * 12, cy)])
        touch(session, "touchEnd", [])
        assert zoom_value(page) > zoom, (zoom, zoom_value(page))
        no_sideways(page, "the design at 390 after the pinch")
    finally:
        context.close()
        stub.close()


def no_door(browser, lang: str, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    """An installation with no services address: the artifacts are listed, and one opened says calmly
    what is missing instead of failing."""
    stub = ArtifactStub(shots.S1, door=False)
    stub.start(APP_ORIGIN)
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    # The refusal is a 409 the browser logs as a resource that failed to load; that line is the test's
    # premise, not a fault. Everything else still counts.
    seen: list[str] = []
    watch(page, stub, seen)
    route(page, stub)
    try:
        page.goto(f"{BASE}/artifacts/{DESIGN}?token=t&lang={lang}&scheme={SCHEME}")
        expect(page.locator(".af-viewer .af-nodoor")).to_be_visible(timeout=15000)
        expect(page.locator(".af-viewer .af-title")).to_have_value("Checkout flow")
        assert page.locator(".af-viewer iframe").count() == 0
        errors.extend(line for line in seen if not ("409" in line and "/frame" in line))
    finally:
        context.close()
        stub.close()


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
            no_door(browser, lang, errors)
        browser.close()
    assert not errors, errors
    return shots.UNHANDLED.report()


if __name__ == "__main__":
    raise SystemExit(run())
