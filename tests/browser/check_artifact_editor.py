"""The design editor in a browser, end to end against the stub: choose an element, change it, save.

What it holds the app to. In Select mode the artboards' pages stop taking presses and say which
element the pointer chose; the panel shows it. A fill typed into the panel shows in the page at once,
without the page loading again, and a moment later the stub holds a new version whose source carries
the new inline style exactly where the element's style was, every other byte as written. A number
steps with the arrows. Undo walks both back, in the page and in the published source. Words are
edited in place with a double click. The layers list chooses, hides and reorders; Delete, Ctrl+D and
Ctrl+G remove, copy and wrap; a tweak is turned live and saved as the default; the Code tab saves the
whole text with Ctrl+S. A save that meets the agent's own change to the same artboard is made again
on the agent's text, and neither side's change is lost. On a phone the panel is a sheet under the
canvas. With SHOTS set, the pictures go there.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import screenshots as shots  # noqa: E402
from api_stub import expect_app  # noqa: E402
from artifacts_stub import CART, ArtifactStub  # noqa: E402

BASE = shots.BASE
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
SHOTS = os.environ.get("SHOTS")
SCHEME = os.environ.get("SCHEME", "dark")
APP_ORIGIN = BASE.split("/app")[0]
DESIGN = ArtifactStub.DESIGN
CART_FRAME = "[data-board='Cart.html'] iframe"
H1 = '<h1 style="margin:0 0 24px;font-size:40px;letter-spacing:-.02em">Your cart</h1>'

WORDS = {
    "en": {
        "select": "Select elements to edit", "view": "Hand: pan and try the pages", "comment": "Comment (coming later)", "undo": "Undo", "redo": "Redo",
        "fill": "Fill", "size": "Font size", "layers": "Layers", "tweaks": "Tweaks", "code": "Code", "properties": "Properties",
        "hide": "Hide the element", "show": "Show the element", "save_default": "Save as default", "merged": "Your changes were made again",
        "accent": "Accent", "width": "Width", "duplicate": "Duplicate", "fit": "Show everything",
    },
    "ru": {
        "select": "Выбирать элементы для правки", "view": "Рука: двигать холст и пробовать страницы", "comment": "Комментарии (появятся позже)", "undo": "Отменить", "redo": "Вернуть",
        "fill": "Заливка", "size": "Размер шрифта", "layers": "Слои", "tweaks": "Настройки", "code": "Код", "properties": "Свойства",
        "hide": "Скрыть элемент", "show": "Показать элемент", "save_default": "Сохранить как исходные", "merged": "Ваши правки перенесены",
        "accent": "Accent", "width": "Ширина", "duplicate": "Дублировать", "fit": "Показать всё",
    },
}


def shot(page: Page, name: str) -> None:
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{name}.png", animations="disabled")


def watch(page: Page, stub: ArtifactStub, errors: list[str], allow: tuple[str, ...] = ()) -> None:
    """Errors of the app's own page; what an artboard says on its console is the artboard's."""
    door = stub.door.origin if stub.door else "-"
    page.on("pageerror", lambda error: errors.append(f"pageerror: {error}"))

    def console(message) -> None:  # type: ignore[no-untyped-def]
        if message.type != "error":
            return
        where = (message.location or {}).get("url", "")
        if where.startswith(door) or (where and not where.startswith(APP_ORIGIN)):
            return
        if any(piece in message.text for piece in allow):
            return
        errors.append(f"console: {message.text} ({where})")

    page.on("console", console)


def route(page: Page, stub: ArtifactStub) -> None:
    def answer(request_route) -> None:  # type: ignore[no-untyped-def]
        if stub.handle(request_route):
            return
        shots.stub(request_route)

    page.route("**/api/**", answer)


def live_text(stub: ArtifactStub, path: str = "Cart.html") -> str:
    files = stub.files_of(DESIGN, "live") or {}
    return stub.blobs[files[path]].decode()


def publishes(stub: ArtifactStub) -> list[dict]:
    return [body for method, path, body in stub.calls if method == "POST" and path.endswith("/publish")]


def saved(page: Page, stub: ArtifactStub, count: int) -> None:
    """The indicator says saved, and the stub has taken that many writes."""
    expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
    assert len(publishes(stub)) >= count, (len(publishes(stub)), count)


def computed(page: Page, selector: str, prop: str, frame: str = CART_FRAME) -> str:
    return page.frame_locator(frame).locator(selector).first.evaluate("(element, name) => getComputedStyle(element)[name]", prop)


def point(page: Page, selector: str, frame: str = CART_FRAME, nth: int = 0) -> tuple[float, float]:
    """The middle of an element of an artboard, in the window's pixels. The artboard's frame is drawn
    under the canvas's scale, which a locator's own click does not account for, so the pointer is
    aimed by hand: the frame's box on the screen, and the element's box inside it times the scale."""
    box = page.locator(frame).bounding_box()
    width = float(page.locator(frame).get_attribute("width") or 0)
    assert box and width
    scale = box["width"] / width
    rect = page.frame_locator(frame).locator(selector).nth(nth).evaluate("element => { const r = element.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }")
    return box["x"] + rect[0] * scale, box["y"] + rect[1] * scale


def press(page: Page, selector: str, frame: str = CART_FRAME, *, shift: bool = False, double: bool = False) -> None:
    x, y = point(page, selector, frame)
    if shift:
        page.keyboard.down("Shift")
    if double:
        page.mouse.dblclick(x, y)
    else:
        page.mouse.click(x, y)
    if shift:
        page.keyboard.up("Shift")


def open_design(page: Page, lang: str) -> None:
    page.goto(f"{BASE}/artifacts/{DESIGN}?token=t&lang={lang}&scheme={SCHEME}")
    expect(page.locator(".af-canvas")).to_be_visible(timeout=15000)
    expect(page.locator(".af-board.live iframe")).to_have_count(4)
    expect(page.frame_locator(CART_FRAME).locator("h1")).to_have_text("Your cart", timeout=10000)


def desktop(browser, lang: str, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    words = WORDS[lang]
    stub = ArtifactStub(shots.S1)
    stub.start(APP_ORIGIN)
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    # The one refusal this run asks for (the save that meets the agent's change) is a 409 the browser
    # logs as a resource that failed to load.
    watch(page, stub, errors, allow=("409",))
    route(page, stub)
    try:
        open_design(page, lang)
        cart = page.frame_locator(CART_FRAME)

        # Viewing: no panel, every artboard under its shield, and the Comment mode waits for later.
        assert page.locator(".af-ed").count() == 0
        expect(page.get_by_role("button", name=words["comment"])).to_be_disabled()
        assert page.locator(".af-board-shield").count() == 4

        # Select: the pages answer the pointer themselves, and the panel stands beside the canvas.
        page.get_by_role("button", name=words["select"]).click()
        expect(page.locator(".af-canvas.mode-select")).to_be_visible()
        expect(page.locator(".af-board-shield")).to_have_count(0)
        panel = page.locator(".af-ed")
        expect(panel).to_be_visible()
        canvas_box, panel_box = page.locator(".af-canvas").bounding_box(), panel.bounding_box()
        assert canvas_box and panel_box and canvas_box["x"] + canvas_box["width"] <= panel_box["x"] + 1, "the panel covers the canvas"

        # A press in the page chooses the element under it; nothing of the page's own happens.
        cart.locator("html").evaluate("() => { window.__same = 1; }")
        src = page.locator(CART_FRAME).get_attribute("src")
        press(page, "h1")
        expect(panel.locator(".af-ed-tag")).to_have_text("h1", timeout=10000)
        expect(page.locator(".af-board.selected")).to_have_attribute("data-board", "Cart.html")
        expect(page.locator(".af-board.dim")).to_have_count(3)
        expect(page.locator(".af-strip.dim")).to_have_count(3)
        expect(cart.locator("[data-dae-chrome]")).to_have_count(1)
        assert cart.locator("body [data-dae-chrome]").count() == 0, "the outlines are counted among the page's elements"
        shot(page, f"editor-properties-{lang}-{SCHEME}")

        # Fill: in the page at once, in a new version a moment later, as one more declaration.
        fill = panel.get_by_role("textbox", name=words["fill"], exact=True)
        fill.fill("#ffe066")
        fill.press("Enter")
        expect(cart.locator("h1")).to_have_css("background-color", "rgb(255, 224, 102)")
        saved(page, stub, 1)
        first = publishes(stub)[0]
        assert first["base_version"] == 2, first["base_version"]
        assert list(first["files"]) == ["Cart.html"], list(first["files"])
        with_fill = H1.replace('">Your', ';background-color:#ffe066">Your')
        assert first["files"]["Cart.html"] == CART.replace(H1, with_fill), "the published source is not the original with one declaration added"
        expect(page.locator(".af-version")).to_contain_text("3")
        # The page did not load again for its own change.
        assert cart.locator("html").evaluate("() => window.__same") == 1, "the artboard reloaded for the operator's own edit"
        assert page.locator(CART_FRAME).get_attribute("src") == src
        expect(panel.get_by_role("textbox", name=words["fill"], exact=True)).to_have_value("#FFE066")

        # A number steps with the arrows; Shift takes ten at a time.
        size = panel.get_by_role("textbox", name=words["size"], exact=True)
        expect(size).to_have_value("40")
        size.focus()
        size.press("ArrowUp")
        expect(cart.locator("h1")).to_have_css("font-size", "41px")
        size.press("Shift+ArrowUp")
        expect(cart.locator("h1")).to_have_css("font-size", "51px")
        expect(size).to_have_value("51")
        # Dragging a field's label changes its value, and writes it once at the end.
        writes = len(publishes(stub))
        label = panel.locator(".af-ed-num", has=page.get_by_role("textbox", name=words["width"], exact=True)).locator(".af-ed-num-label")
        box = label.bounding_box()
        assert box
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.mouse.down()
        page.mouse.move(box["x"] + box["width"] / 2 + 30, box["y"] + box["height"] / 2, steps=6)
        dragged = computed(page, "h1", "width")
        page.mouse.up()
        assert dragged != "auto" and "width:" in (cart.locator("h1").get_attribute("style") or ""), dragged
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        assert "width:" in live_text(stub)
        assert len(publishes(stub)) - writes <= 2, "a drag was saved at every step"

        # Undo, by its button and by its key from the canvas: the page and the source both go back.
        undo = page.get_by_role("button", name=words["undo"], exact=True)
        undo.click()
        expect(cart.locator("h1")).not_to_have_attribute("style", "width", timeout=5000)
        page.locator(".af-canvas").focus()
        page.keyboard.press("Control+z")
        page.keyboard.press("Control+z")
        expect(cart.locator("h1")).to_have_css("font-size", "40px")
        expect(cart.locator("h1")).to_have_css("background-color", "rgb(255, 224, 102)")
        page.keyboard.press("Control+z")
        expect(cart.locator("h1")).to_have_css("background-color", "rgba(0, 0, 0, 0)")
        expect(undo).to_be_disabled()
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        assert live_text(stub) == CART, "undone to the start, the source is not the original"
        assert cart.locator("html").evaluate("() => window.__same") == 1, "an undo of styles reloaded the artboard"
        page.keyboard.press("Control+Shift+z")
        expect(cart.locator("h1")).to_have_css("background-color", "rgb(255, 224, 102)")
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        assert live_text(stub) == CART.replace(H1, with_fill)

        # Words, edited where they stand.
        press(page, "h1", double=True)
        expect(cart.locator("h1")).to_have_attribute("contenteditable", "plaintext-only")
        page.keyboard.type("Basket & more")
        page.keyboard.press("Enter")
        expect(cart.locator("h1")).to_have_text("Basket & more")
        expect(cart.locator("h1")).not_to_have_attribute("contenteditable", "plaintext-only")
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        assert ">Basket &amp; more</h1>" in live_text(stub), live_text(stub)[:400]

        # Shift adds to what is chosen; Escape steps out to the parent, from inside the page too.
        press(page, "aside h3")
        press(page, "aside button", shift=True)
        expect(panel.locator(".af-ed-what-text")).to_contain_text("2")
        press(page, "aside button")
        expect(panel.locator(".af-ed-tag")).to_have_text("button")
        page.keyboard.press("Escape")
        expect(panel.locator(".af-ed-tag")).to_have_text("aside")

        # Layers: the artboard's elements in order; a row chooses, the eye hides and shows.
        panel.get_by_role("tab", name=words["layers"]).click()
        rows = panel.locator(".af-ed-layer")
        total = cart.locator("body *").count()
        expect(rows).to_have_count(total)
        expect(panel.locator(".af-ed-layer.selected .af-ed-layer-tag")).to_have_text("aside")
        shot(page, f"editor-layers-{lang}-{SCHEME}")
        nav = rows.filter(has=page.locator(".af-ed-layer-tag", has_text="nav")).first
        nav.hover()
        nav.get_by_role("button", name=words["hide"]).click()
        expect(cart.locator("nav")).to_have_css("display", "none")
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        assert 'data-dae-display="flex"' in live_text(stub) and "display:none" in live_text(stub)
        nav.get_by_role("button", name=words["show"]).click()
        expect(cart.locator("nav")).to_have_css("display", "flex")
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        assert "data-dae-display" not in live_text(stub)

        # A row dragged among its siblings moves the element among them in the source.
        steps = rows.filter(has=page.locator(".af-ed-layer-tag", has_text="span"))
        assert cart.locator("nav span").nth(0).inner_text() == "Cart"
        steps.nth(0).drag_to(steps.nth(1), target_position={"x": 60, "y": 22})
        expect(cart.locator("nav span").nth(0)).to_have_text("Shipping", timeout=5000)
        expect(cart.locator("nav span").nth(1)).to_have_text("Cart")
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        moved = live_text(stub)
        assert moved.index(">Shipping</span>") < moved.index(">Cart</span>"), "the source does not have the new order"

        # Delete, and the undo that brings it back by loading the page again.
        rows.filter(has=page.locator(".af-ed-layer-tag", has_text="h3")).first.click()
        expect(cart.locator("aside h3")).to_have_count(1)
        page.locator(".af-canvas").focus()
        page.keyboard.press("Delete")
        expect(cart.locator("aside h3")).to_have_count(0)
        expect(rows).to_have_count(total - 1)
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        assert "<h3" not in live_text(stub)
        page.keyboard.press("Control+z")
        expect(cart.locator("aside h3")).to_have_count(1, timeout=10000)
        expect(rows).to_have_count(total)
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        assert "<h3" in live_text(stub)
        # The page loaded again for that; it is told the mode and what is chosen once it is ready.
        expect(cart.locator("html")).to_have_attribute("data-dae-mode", "select", timeout=10000)

        # Duplicate and wrap, by their keys.
        press(page, "aside button")
        page.keyboard.press("Control+d")
        expect(cart.locator("aside button")).to_have_count(2)
        page.keyboard.press("Control+g")
        expect(cart.locator("aside > div > button")).to_have_count(1)
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        assert live_text(stub).count("<button") == 2 and '<div style="display: flex; gap: 8px;"><button' in live_text(stub)
        page.keyboard.press("Control+z")
        page.keyboard.press("Control+z")
        expect(cart.locator("aside button")).to_have_count(1, timeout=10000)
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)

        # Tweaks: turned live on every artboard that declares it, then written as the default.
        panel.get_by_role("tab", name=words["tweaks"]).click()
        accent = panel.locator("[data-tweak='--accent']").get_by_role("textbox")
        expect(accent).to_have_value("#E8251A")
        accent.fill("#1f6feb")
        accent.press("Enter")
        expect(cart.locator("aside button")).to_have_css("background-color", "rgb(31, 111, 235)")
        expect(page.frame_locator("[data-board='Done.html'] iframe").locator("html")).to_have_attribute("style", "--accent: #1f6feb; --density: cozy;", timeout=5000)
        assert '"default":"#e8251a"' in live_text(stub)
        panel.get_by_role("button", name=words["save_default"]).click()
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        assert '"--accent":{"editor":"color","default":"#1f6feb","label":"Accent"}' in live_text(stub)

        # Code: the artboard's source, saved whole with Ctrl+S.
        press(page, "h1")
        panel.get_by_role("tab", name=words["code"]).click()
        code = panel.locator(".cm-content")
        expect(code).to_be_visible(timeout=15000)
        expect(code).to_contain_text("<!doctype html>")
        expect(panel.locator(".af-code-chosen").first).to_be_visible()
        shot(page, f"editor-code-{lang}-{SCHEME}")
        code.click()
        page.keyboard.press("Control+End")
        page.keyboard.type("<!-- reviewed -->")
        page.keyboard.press("Control+s")
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        assert live_text(stub).endswith("<!-- reviewed -->"), live_text(stub)[-60:]

        # The agent writes the same artboard; the operator's next save meets it and is made again on
        # the agent's text. Both changes are in the version that results.
        panel.get_by_role("tab", name=words["properties"]).click()
        press(page, "aside h3")
        expect(panel.locator(".af-ed-tag")).to_have_text("h3")
        stub.commit(DESIGN, {"Cart.html": live_text(stub).replace("Qty 1", "Qty 2")}, label="Two of each")
        fill = panel.get_by_role("textbox", name=words["fill"], exact=True)
        fill.fill("#e6f4ea")
        fill.press("Enter")
        expect(page.locator(".toast, [role='status']").filter(has_text=words["merged"]).first).to_be_visible(timeout=10000)
        expect(cart.locator("aside h3")).to_have_css("background-color", "rgb(230, 244, 234)", timeout=10000)
        expect(cart.locator("section b").first).to_be_visible()
        merged = live_text(stub)
        assert "Qty 2" in merged and "background-color:#e6f4ea" in merged, "one side's change was lost in the merge"
        refused = [body for body in publishes(stub) if body["files"]["Cart.html"].count("Qty 2") == 0 and "#e6f4ea" in body["files"]["Cart.html"]]
        assert len(refused) == 1, "the refused save is not among the calls"

        # Back to viewing: the shields return, the panel goes, the pages are themselves again.
        page.locator(".af-canvas").focus()
        page.keyboard.press("h")
        expect(page.locator(".af-ed")).to_have_count(0)
        expect(page.locator(".af-board-shield")).not_to_have_count(0)
        expect(cart.locator("html")).to_have_attribute("data-dae-mode", "view")
        assert page.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 0
    finally:
        context.close()
        stub.close()


def phone(browser, lang: str, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    words = WORDS[lang]
    stub = ArtifactStub(shots.S1)
    stub.start(APP_ORIGIN)
    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, device_scale_factor=2)
    page = context.new_page()
    watch(page, stub, errors)
    route(page, stub)
    try:
        page.goto(f"{BASE}/artifacts/{DESIGN}?token=t&lang={lang}&scheme={SCHEME}")
        expect(page.locator(".af-canvas")).to_be_visible(timeout=15000)
        expect(page.locator(".af-board.live iframe")).not_to_have_count(0)
        page.get_by_role("button", name=words["select"]).tap()
        sheet = page.locator(".af-ed.sheet")
        expect(sheet).to_be_visible()
        # The sheet stands under the canvas, which keeps the room above it. Measured once the screen
        # has settled: it slides in, and a box read on the way is not where the sheet ends up.
        page.wait_for_function("() => document.querySelector('.af-ed.sheet').getBoundingClientRect().bottom <= window.innerHeight + 1")
        canvas_box, sheet_box = page.locator(".af-canvas").bounding_box(), sheet.bounding_box()
        assert canvas_box and sheet_box and canvas_box["y"] + canvas_box["height"] <= sheet_box["y"] + 1, (canvas_box, sheet_box)
        assert sheet_box["width"] >= 389 and sheet_box["y"] + sheet_box["height"] <= 844 + 1, sheet_box
        # The canvas has less room now; fitted again, every artboard is above the sheet.
        page.get_by_role("button", name=words["fit"]).tap()
        cart = page.frame_locator(CART_FRAME)
        expect(cart.locator("h1")).to_have_text("Your cart", timeout=10000)
        page.touchscreen.tap(*point(page, "h1"))
        expect(sheet.locator(".af-ed-tag")).to_have_text("h1", timeout=10000)
        fill = sheet.get_by_role("textbox", name=words["fill"], exact=True)
        fill.fill("#ffe066")
        fill.press("Enter")
        expect(cart.locator("h1")).to_have_css("background-color", "rgb(255, 224, 102)")
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        assert "background-color:#ffe066" in live_text(stub)
        assert page.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 0, "the editor scrolls sideways at 390"
        shot(page, f"editor-sheet-{lang}-{SCHEME}")
        # The source is shown and not typed into here.
        sheet.get_by_role("tab", name=words["code"]).tap()
        code = sheet.locator(".cm-content")
        expect(code).to_be_visible(timeout=15000)
        expect(code).to_have_attribute("contenteditable", "false")
        assert sheet.locator(".af-ed-foot").count() == 0
        shot(page, f"editor-sheet-code-{lang}-{SCHEME}")
        # Folded away, the canvas has the view again.
        sheet.locator(".af-ed-head .iconbtn").tap()
        expect(page.locator(".af-ed")).to_have_count(0)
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
        browser.close()
    assert not errors, errors
    return shots.UNHANDLED.report()


if __name__ == "__main__":
    raise SystemExit(run())
