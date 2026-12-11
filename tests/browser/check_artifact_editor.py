"""The design editor in a browser, end to end against the stub: choose an element, change it, save.

What it holds the app to. With the Select tool, the one a design opens with beside a wide window, the
artboards' pages stop taking presses and say which element the pointer chose; the panel opens over
the canvas's edge and shows it, the artboard's layers above its properties. A fill typed into the panel shows in the page at once,
without the page loading again, and a moment later the stub holds a new version whose source carries
the new inline style exactly where the element's style was, every other byte as written. A number
steps with the arrows. Undo walks both back, in the page and in the published source. Words are
edited in place with a double click. The layers tree chooses, hides and reorders; Delete, Ctrl+D and
Ctrl+G remove, copy and wrap; a tweak is turned live and saved as the default; the Code tab saves the
whole text with Ctrl+S. The panel's layout, padding, size, shadow and colour picker each write the
inline style the design skill teaches. A save that meets the agent's own change to the same artboard is made again
on the agent's text, and neither side's change is lost; Undo then takes the operator's change off the
agent's text and leaves the agent's. A save that did not reach the host is tried again from the bar.
A real browser numbers the elements of a document full of what trips a count exactly as the list
written beside it says, which is the list the source's parser is held to, and an edit of one of three
identical cards lands on that one. On a phone the design opens with the hand; the Select tool taken
from the bar brings the panel as a sheet under the canvas, the artboards fitted into what it leaves. With SHOTS set, the pictures go there.
"""

from __future__ import annotations

import json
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
# One document with what trips a count of elements, and the numbering the source's parser gives it.
# They live beside the app's own test, because the image builds the app from `miniapp/` alone.
TESTDATA = Path(__file__).resolve().parents[2] / "miniapp" / "src" / "artifacts" / "testdata"
NUMBERING = (TESTDATA / "artboard_numbering.html").read_text(encoding="utf-8")
NUMBERED = json.loads((TESTDATA / "artboard_numbering.json").read_text(encoding="utf-8"))
SHIPPING_FRAME = "[data-board='Shipping.html'] iframe"

WORDS = {
    "en": {
        "select": "Select elements to edit", "view": "Hand: pan and try the pages", "comment": "Comment", "undo": "Undo", "redo": "Redo",
        "fill": "Fill", "size": "Font size", "layers": "Layers", "tweaks": "Tweaks", "code": "Code", "properties": "Properties",
        "hide": "Hide the element", "show": "Show the element", "save_default": "Save as default", "merged": "Your changes were made again",
        "accent": "Accent", "width": "Width", "duplicate": "Duplicate", "fit": "Show everything",
        "grid": "Grid", "flex": "Flex", "column": "Down", "columns": "Columns", "gap": "Gap between items", "padding": "Padding", "padding_link": "One padding for all sides",
        "padding_top": "Padding at the top", "width_mode": "How the width is set", "fill_size": "Fill", "hug_size": "Hug", "shadow_add": "Add a shadow", "shadow_blur": "Shadow blur", "pick_fill": "Pick: Fill",
        "place_middle": "Middle, centre", "tracks": "Column tracks as written", "retry": "Not saved. Press to save again",
        "layout": "Layout", "min_width": "Minimum width", "opacity": "Opacity, percent", "opacity_slider": "Opacity, by dragging", "dashed": "Dashed", "none": "None",
        "border_width": "Border width", "link": "Where a press on it leads: an address or another artboard's file", "class": "The class attribute",
        "attribute": "A new attribute, written as name and value", "value_of": "Value of data-step", "remove_attr": "Remove data-step", "no_fill": "None",
    },
    "ru": {
        "select": "Выбирать элементы для правки", "view": "Рука: двигать холст и пробовать страницы", "comment": "Комментировать", "undo": "Отменить", "redo": "Вернуть",
        "fill": "Заливка", "size": "Размер шрифта", "layers": "Слои", "tweaks": "Настройки", "code": "Код", "properties": "Свойства",
        "hide": "Скрыть элемент", "show": "Показать элемент", "save_default": "Сохранить как исходные", "merged": "Ваши правки перенесены",
        "accent": "Accent", "width": "Ширина", "duplicate": "Дублировать", "fit": "Показать всё",
        "grid": "Сетка", "flex": "Ряд", "column": "В столбец", "columns": "Число колонок", "gap": "Зазор между элементами", "padding": "Внутренние поля", "padding_link": "Одно поле для всех сторон",
        "padding_top": "Поле сверху", "width_mode": "Как задана ширина", "fill_size": "Заполнить", "hug_size": "По контенту", "shadow_add": "Добавить тень", "shadow_blur": "Размытие тени", "pick_fill": "Выбрать: Заливка",
        "place_middle": "Посередине, по центру", "tracks": "Дорожки колонок, как записаны", "retry": "Не сохранено. Нажмите, чтобы сохранить ещё раз",
        "layout": "Раскладка", "min_width": "Минимальная ширина", "opacity": "Непрозрачность, проценты", "opacity_slider": "Непрозрачность, ползунок", "dashed": "Штрихи", "none": "Нет",
        "border_width": "Толщина рамки", "link": "Куда ведёт нажатие: адрес или файл другого артборда", "class": "Атрибут class",
        "attribute": "Новый атрибут: имя и значение", "value_of": "Значение data-step", "remove_attr": "Убрать data-step", "no_fill": "Нет",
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

        # With the hand every artboard is under its shield and there is no panel.
        tools = page.locator(".cv-toolbar")
        tools.locator("[data-tool='hand']").click()
        assert page.locator(".af-ed").count() == 0
        expect(page.locator(".af-board-shield")).to_have_count(4)

        # Select, the tool a design opens with: the pages answer the pointer themselves. The panel
        # waits for something to be chosen.
        tools.locator("[data-tool='select']").click()
        expect(tools.locator("[data-tool='select']")).to_have_attribute("aria-pressed", "true")
        expect(page.locator(".af-canvas.mode-select")).to_be_visible()
        expect(page.locator(".af-board-shield")).to_have_count(0)
        panel = page.locator(".af-ed")
        assert panel.count() == 0
        before = page.locator(".af-board[data-board='Cart.html']").bounding_box()
        alone = page.locator(".af-canvas").bounding_box()

        # A press in the page chooses the element under it; nothing of the page's own happens.
        cart.locator("html").evaluate("() => { window.__same = 1; }")
        src = page.locator(CART_FRAME).get_attribute("src")
        press(page, "h1")
        expect(panel.locator(".af-ed-tag")).to_have_text("h1", timeout=10000)
        # The panel stands at the right edge, under the top row, and the plane ends where it begins:
        # nothing on the canvas is under the panel. What was pressed was in sight and stays put.
        canvas_box, panel_box, top_box = page.locator(".af-canvas").bounding_box(), panel.bounding_box(), page.locator(".cv-top").bounding_box()
        assert alone and canvas_box and panel_box and top_box
        assert canvas_box["x"] + canvas_box["width"] <= panel_box["x"] + 0.5, (canvas_box, panel_box)
        assert canvas_box["width"] < alone["width"] - panel_box["width"] + 0.5, (alone, canvas_box, panel_box)
        assert panel_box["x"] + panel_box["width"] <= page.viewport_size["width"], panel_box
        assert panel_box["y"] >= top_box["y"] + top_box["height"] - 0.5 and panel_box["y"] + panel_box["height"] <= page.viewport_size["height"], (top_box, panel_box)
        tools_box = page.locator(".cv-toolbar").bounding_box()
        assert tools_box and abs(tools_box["x"] + tools_box["width"] / 2 - (canvas_box["x"] + canvas_box["width"] / 2)) <= 1, (tools_box, canvas_box)
        assert page.locator(".af-board[data-board='Cart.html']").bounding_box() == before, "opening the panel moved the canvas"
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
        # The properties scroll under the layers: the label is brought into view before it is pressed.
        label.scroll_into_view_if_needed()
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

        # Layers, above the properties: the artboard's elements in order; a row chooses, the eye hides
        # and shows.
        rows = panel.locator(".af-ed-tree .af-ed-layer")
        total = cart.locator("body *").count()
        expect(rows).to_have_count(total)
        expect(panel.locator(".af-ed-layer.selected .af-ed-layer-tag")).to_have_text("aside")
        shot(page, f"editor-layers-{lang}-{SCHEME}")
        nav = rows.filter(has=page.locator(".af-ed-layer-tag", has_text="nav")).first
        nav.hover()
        # Resting on a row outlines its element in the page, for as long as the pointer rests there.
        page.mouse.move(nav.bounding_box()["x"] + 80, nav.bounding_box()["y"] + 10)  # type: ignore[index]
        soft = "list => list.filter((box) => box.style.display !== 'none' && box.style.opacity === '0.55').length"
        expect(cart.locator("[data-dae-chrome] > div").first).to_have_css("display", "block")
        assert cart.locator("[data-dae-chrome] > div").evaluate_all(soft) == 1, "the row under the pointer is not outlined in the page"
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
        expect(page.locator(".af-save")).to_have_attribute("data-state", "conflict")

        # Undo after the merge takes the operator's change off the agent's text and leaves the
        # agent's; there is nothing further back, as every earlier text is without the agent's change.
        undo = page.get_by_role("button", name=words["undo"], exact=True)
        expect(undo).to_be_enabled()
        page.locator(".af-canvas").focus()
        page.keyboard.press("Control+z")
        expect(cart.locator("aside h3")).to_have_css("background-color", "rgba(0, 0, 0, 0)", timeout=10000)
        expect(undo).to_be_disabled()
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        assert live_text(stub) == merged.replace(";background-color:#e6f4ea", ""), "the undo after the merge did not give the agent's text back"
        assert "Qty 2" in live_text(stub)
        page.keyboard.press("Control+Shift+z")
        expect(cart.locator("aside h3")).to_have_css("background-color", "rgb(230, 244, 234)")
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        assert live_text(stub) == merged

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


def controls(browser, lang: str, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    """The panel's other controls, each once: what it writes is the inline style the design skill
    teaches, so the panel reads back what it wrote."""
    words = WORDS[lang]
    stub = ArtifactStub(shots.S1)
    stub.start(APP_ORIGIN)
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    # The one save this run cuts off on its way is a request the browser logs as failed.
    watch(page, stub, errors, allow=("ERR_FAILED",))
    route(page, stub)

    def style_of(selector: str) -> str:
        return page.frame_locator(CART_FRAME).locator(selector).first.get_attribute("style") or ""

    try:
        open_design(page, lang)
        cart = page.frame_locator(CART_FRAME)
        page.locator(".af-canvas").focus()
        page.keyboard.press("v")
        panel = page.locator(".af-ed")

        # A heading with no width of its own is as wide as its column, and the panel says so. Told to
        # hug, it is given the one width that does; told to fill again, it is given none.
        press(page, "h1")
        expect(panel.locator(".af-ed-tag")).to_have_text("h1", timeout=10000)
        width_mode = panel.locator(".dropdown-btn[aria-label^='" + words["width_mode"] + "']")
        expect(width_mode).to_contain_text(words["fill_size"])
        width_mode.click()
        page.get_by_role("option", name=words["hug_size"], exact=True).click()
        assert "width:fit-content" in style_of("h1"), style_of("h1")
        expect(width_mode).to_contain_text(words["hug_size"])
        width_mode.click()
        page.get_by_role("option", name=words["fill_size"], exact=True).click()
        assert "width" not in style_of("h1"), style_of("h1")
        expect(width_mode).to_contain_text(words["fill_size"])

        # A fill written as the artboard's variable is drawn in the artboard's colour, not in the
        # colour the same name has in the app around it.
        press(page, "aside button")
        expect(panel.locator(".af-ed-tag")).to_have_text("button", timeout=10000)
        expect(panel.get_by_role("textbox", name=words["fill"], exact=True)).to_have_value("var(--accent)")
        expect(panel.get_by_role("button", name=words["pick_fill"]).locator("span")).to_have_css("background-color", "rgb(232, 37, 26)")

        # A save cut off on its way says so on the bar, and a press there sends it again.
        page.route("**/api/artifacts/*/publish", lambda cut: cut.abort(), times=1)
        writes = len(publishes(stub))
        fill = panel.get_by_role("textbox", name=words["fill"], exact=True)
        fill.fill("#1f6feb")
        fill.press("Enter")
        retry = page.get_by_role("button", name=words["retry"])
        expect(retry).to_be_visible(timeout=10000)
        assert len(publishes(stub)) == writes and "#1f6feb" not in live_text(stub)
        retry.click()
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        assert "background:#1f6feb" in live_text(stub), "the save tried again did not carry the change"
        page.locator(".af-canvas").focus()
        page.keyboard.press("Control+z")
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        assert live_text(stub) == CART

        # A grid's columns are a count, written in the one shape the panel reads back. Tracks the
        # agent wrote its own way are shown as written until the count replaces them.
        press(page, "h1")
        expect(panel.locator(".af-ed-tag")).to_have_text("h1", timeout=10000)
        page.keyboard.press("Escape")
        expect(panel.locator(".af-ed-tag")).to_have_text("section")
        page.keyboard.press("Escape")
        expect(panel.locator(".af-ed-tag")).to_have_text("main")
        layout = panel.locator(".dropdown-btn[aria-label^='" + words["layout"] + "']")
        expect(layout).to_contain_text(words["grid"])
        columns = panel.get_by_role("textbox", name=words["columns"], exact=True)
        expect(columns).to_have_value("2")
        expect(panel.get_by_role("textbox", name=words["tracks"], exact=True)).to_have_value("1fr 360px")
        columns.focus()
        columns.press("ArrowUp")
        expect(cart.locator("main")).to_have_attribute("style", "flex:1;padding:48px;display:grid;grid-template-columns:repeat(3, minmax(0, 1fr));gap:48px")
        expect(columns).to_have_value("3")
        expect(panel.get_by_role("textbox", name=words["tracks"], exact=True)).to_have_count(0)
        # The page reports the tracks resolved into lengths; the count is still read from the source.
        columns.press("ArrowUp")
        columns.press("ArrowDown")
        expect(columns).to_have_value("3")
        assert "grid-template-columns:repeat(3, minmax(0, 1fr))" in style_of("main"), style_of("main")
        # Flex: the direction and the gap are the element's own.
        layout.click()
        page.get_by_role("option", name=words["flex"], exact=True).click()
        expect(cart.locator("main")).to_have_css("display", "flex")
        panel.get_by_role("radio", name=words["column"], exact=True).click()
        expect(cart.locator("main")).to_have_css("flex-direction", "column")
        gap = panel.get_by_role("textbox", name=words["gap"], exact=True)
        gap.fill("1.5rem")
        gap.press("Enter")
        assert "gap:1.5rem" in style_of("main"), style_of("main")
        expect(gap).to_have_value("1.5rem")
        # The nine places: one press sets where the items sit both ways.
        place = panel.get_by_role("radio", name=words["place_middle"], exact=True)
        expect(place).to_have_attribute("aria-checked", "false")
        place.click()
        assert "justify-content:center" in style_of("main") and "align-items:center" in style_of("main"), style_of("main")
        expect(place).to_have_attribute("aria-checked", "true")
        shot(page, f"editor-layout-{lang}-{SCHEME}")
        page.locator(".af-canvas").focus()
        page.keyboard.press("Control+z")
        expect(cart.locator("main")).not_to_have_attribute("style", "justify-content")

        # Padding, one value or four.
        press(page, "aside h3")
        expect(panel.locator(".af-ed-tag")).to_have_text("h3", timeout=10000)
        page.keyboard.press("Escape")
        expect(panel.locator(".af-ed-tag")).to_have_text("aside")
        padding = panel.get_by_role("textbox", name=words["padding"], exact=True)
        expect(padding).to_have_value("24")
        padding.fill("32")
        padding.press("Enter")
        assert "padding:32px" in style_of("aside"), style_of("aside")
        panel.get_by_role("button", name=words["padding_link"]).click()
        top = panel.get_by_role("textbox", name=words["padding_top"], exact=True)
        top.fill("8")
        top.press("Enter")
        assert "padding:8px 32px 32px 32px" in style_of("aside"), style_of("aside")

        # Fill the row: in a flex parent that is `flex: 1` along it, and a stretch across it.
        panel.get_by_role("combobox", name=words["width_mode"]).or_(panel.locator(".dropdown-btn[aria-label^='" + words["width_mode"] + "']")).first.click()
        page.get_by_role("option", name=words["fill_size"], exact=True).click()
        assert "align-self:stretch" in style_of("aside"), style_of("aside")

        # A shadow added, then moved by its fields.
        panel.get_by_role("button", name=words["shadow_add"]).click()
        expect(cart.locator("aside")).not_to_have_css("box-shadow", "none")
        blur = panel.get_by_role("textbox", name=words["shadow_blur"], exact=True)
        expect(blur).to_have_value("12")
        blur.fill("20")
        blur.press("Enter")
        assert "box-shadow:0 4px 20px rgba(0, 0, 0, 0.2)" in style_of("aside"), style_of("aside")

        # The picker: a drag across its plane shows on the page all the way, and is written once.
        writes = len(publishes(stub))
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        writes = len(publishes(stub))
        panel.get_by_role("button", name=words["pick_fill"]).click()
        plane = page.locator(".af-ed-plane")
        expect(plane).to_be_visible()
        box = plane.bounding_box()
        assert box
        page.mouse.move(box["x"] + 20, box["y"] + 20)
        page.mouse.down()
        page.mouse.move(box["x"] + box["width"] - 10, box["y"] + 30, steps=5)
        during = computed(page, "aside", "backgroundColor")
        # A colour that can be seen: the element had none, and the picker starts it opaque.
        assert during.startswith("rgb(") and during != "rgb(255, 255, 255)", during
        assert len(publishes(stub)) == writes, "a colour being dragged was saved before it was let go"
        page.mouse.up()
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        assert len(publishes(stub)) == writes + 1
        assert "background-color:#" in style_of("aside"), style_of("aside")
        expect(cart.locator("aside")).to_have_css("background-color", during)
        # The pointer has left the page: nothing in it is outlined as under the pointer any more.
        boxes = cart.locator("[data-dae-chrome] > div")
        assert boxes.evaluate_all("list => list.filter((box) => box.style.display !== 'none' && box.style.opacity === '0.55').length") == 0
        shot(page, f"editor-picker-{lang}-{SCHEME}")
        page.keyboard.press("Escape")
        expect(plane).to_have_count(0)

        more_sections(page, panel, stub, words, style_of)

        # Everything above is in the version the host has, as inline styles.
        text = live_text(stub)
        for piece in ("grid-template-columns:repeat(3, minmax(0, 1fr))", "flex-direction:column", "gap:1.5rem", "padding:8px 32px 32px 32px", "box-shadow:0 4px 20px rgba(0, 0, 0, 0.2)"):
            assert piece in text, piece
    finally:
        context.close()
        stub.close()


def uncut(panel, where: str) -> None:  # type: ignore[no-untyped-def]
    """No name of a field is cut short: each is as wide as its words, in the language on show."""
    cut = panel.locator(".af-ed-row-label, .af-ed-section-title").evaluate_all(
        "list => list.filter((label) => label.offsetParent && label.scrollWidth > label.clientWidth + 1).map((label) => `${label.textContent} ${label.scrollWidth}>${label.clientWidth}`)"
    )
    assert not cut, (where, cut)
    assert panel.locator(".af-ed-row-label").count() >= 6, where


def more_sections(page: Page, panel, stub: ArtifactStub, words: dict[str, str], style_of) -> None:  # type: ignore[no-untyped-def]
    """The sections the panel has besides size, layout and fill: the fields behind a section's plus,
    opacity by its slider, the border drawn as its line, a link, one element as a file, and the
    element's own attributes."""
    cart = page.frame_locator(CART_FRAME)
    press(page, "h1")
    expect(panel.locator(".af-ed-tag")).to_have_text("h1", timeout=10000)
    uncut(panel, "an element's properties")

    # The least and the most a size may be are behind the section's plus, and shut again by it.
    size = panel.locator("[data-section='size']")
    least = panel.get_by_role("textbox", name=words["min_width"], exact=True)
    expect(least).to_have_count(0)
    size.locator("[data-more]").click()
    least.fill("240")
    least.press("Enter")
    assert "min-width:240px" in style_of("h1"), style_of("h1")
    uncut(panel, "the size section with its extra rows")

    # Opacity: a number, and a slider that writes the same property.
    opacity = panel.get_by_role("textbox", name=words["opacity"], exact=True)
    expect(opacity).to_have_value("100")
    opacity.fill("40")
    opacity.press("Enter")
    assert "opacity:0.4" in style_of("h1"), style_of("h1")
    slider = panel.get_by_role("slider", name=words["opacity_slider"], exact=True)
    expect(slider).to_have_value("40")
    slider.focus()
    slider.press("ArrowRight")
    expect(opacity).to_have_value("41")
    expect(cart.locator("h1")).to_have_css("opacity", "0.41")

    # A fill there is none of says so in words.
    expect(panel.get_by_role("textbox", name=words["fill"], exact=True)).to_have_value(words["no_fill"])

    # The border: its line is chosen by its drawing, and its width and colour come with it.
    width = panel.get_by_role("textbox", name=words["border_width"], exact=True)
    expect(width).to_have_count(0)
    expect(panel.get_by_role("radio", name=words["none"], exact=True)).to_have_attribute("aria-checked", "true")
    panel.get_by_role("radio", name=words["dashed"], exact=True).click()
    expect(cart.locator("h1")).to_have_css("border-top-style", "dashed")
    expect(width).to_have_value("1")
    uncut(panel, "an element with a border")

    # A link: an element that is not an anchor is wrapped in one that takes no room of its own.
    expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
    link = panel.get_by_role("textbox", name=words["link"], exact=True)
    expect(link).to_have_value("")
    link.fill("Shipping.html")
    link.press("Enter")
    expect(cart.locator("a[href='Shipping.html'] > h1")).to_have_count(1, timeout=10000)
    expect(cart.locator("a[href='Shipping.html']")).to_have_css("display", "contents")
    expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
    assert '<a href="Shipping.html"' in live_text(stub), "the link is not in the version the host has"
    # Chosen again, the heading reads its link from the anchor round it, and rewrites that one.
    press(page, "h1")
    expect(panel.locator(".af-ed-tag")).to_have_text("h1", timeout=10000)
    link = panel.get_by_role("textbox", name=words["link"], exact=True)
    expect(link).to_have_value("Shipping.html")
    link.fill("Payment.html")
    link.press("Enter")
    expect(cart.locator("a[href='Payment.html'] > h1")).to_have_count(1, timeout=10000)
    expect(cart.locator("a:has(> h1)")).to_have_count(1)

    # One element as a file: the host is asked for the artboard, cut to the element's address.
    expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
    export = panel.locator("[data-section='export']")
    expect(export.locator("[data-export-element]")).to_have_count(0)
    export.locator(".af-ed-section-title").click()
    asked = len(stub.exports)
    with page.expect_download() as download:
        export.locator("[data-export-element='svg']").click()
    assert download.value.suggested_filename.endswith(".svg"), download.value.suggested_filename
    assert len(stub.exports) == asked + 1
    sent = stub.exports[-1]
    assert sent["format"] == "svg" and sent["paths"] == ["Cart.html"] and "scale" not in sent, sent
    address = cart.locator("h1").evaluate(
        "element => { const steps = []; for (let at = element; at.parentElement && at !== at.ownerDocument.body; at = at.parentElement) steps.unshift(Array.prototype.indexOf.call(at.parentElement.children, at)); return steps.join('/'); }"
    )
    assert sent["element"] == address, (sent, address)
    with page.expect_download() as download:
        export.locator("[data-export-element='png']").click()
    assert download.value.suggested_filename.endswith(".png") and stub.exports[-1]["scale"] == 2 and stub.exports[-1]["element"] == address, stub.exports[-1]

    # The element's own attributes: its class, and any other by its name.
    advanced = panel.locator("[data-section='advanced']")
    advanced.locator(".af-ed-section-title").click()
    name = panel.get_by_role("textbox", name=words["class"], exact=True)
    name.fill("title wide")
    name.press("Enter")
    expect(cart.locator("h1")).to_have_class("title wide")
    added = panel.get_by_role("textbox", name=words["attribute"], exact=True)
    added.fill('data-step="1"')
    added.press("Enter")
    expect(cart.locator("h1")).to_have_attribute("data-step", "1")
    value = panel.get_by_role("textbox", name=words["value_of"], exact=True)
    expect(value).to_have_value("1")
    value.fill("2")
    value.press("Enter")
    expect(cart.locator("h1")).to_have_attribute("data-step", "2")
    uncut(panel, "the attributes")
    panel.get_by_role("button", name=words["remove_attr"]).click()
    expect(cart.locator("h1")).not_to_have_attribute("data-step", "2")
    expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
    text = live_text(stub)
    for piece in ("min-width:240px", "opacity:0.41", 'class="title wide"', '<a href="Payment.html"'):
        assert piece in text, piece
    assert "data-step" not in text


def numbering(browser, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    """A real browser's count of a document's elements against the list the source's parser is held
    to, and an edit that has to land on one of several identical elements."""
    stub = ArtifactStub(shots.S1)
    stub.start(APP_ORIGIN)
    stub.commit(DESIGN, {"Shipping.html": NUMBERING}, label="Numbering")
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    watch(page, stub, errors)
    route(page, stub)
    try:
        open_design(page, "en")
        board = page.frame_locator(SHIPPING_FRAME)
        expect(board.locator("h1")).to_have_text("Numbering & nesting", timeout=10000)
        live = board.locator("body").evaluate(
            """body => Array.from(body.querySelectorAll('*')).map((element) => {
                const found = window.__daeAddress.of(element);
                const back = found && window.__daeAddress.resolve(found.tid, found.path) === element;
                return found && back ? `${found.tid}:${found.path}:${element.localName}` : `? ${element.localName}`;
            })"""
        )
        assert live == NUMBERED, [pair for pair in zip(live, NUMBERED, strict=False) if pair[0] != pair[1]][:6] or (len(live), len(NUMBERED))

        page.locator(".af-canvas").focus()
        page.keyboard.press("v")
        panel = page.locator(".af-ed")
        # The second of three cards written alike: the change is in the second, and only there.
        price = '<b class="price" style="font-size:20px">$9</b>'
        press(page, ".card:nth-child(2) .price", SHIPPING_FRAME)
        expect(panel.locator(".af-ed-tag")).to_have_text("b", timeout=10000)
        fill = panel.get_by_role("textbox", name=WORDS["en"]["fill"], exact=True)
        fill.fill("#ffe066")
        fill.press("Enter")
        expect(board.locator(".card:nth-child(2) .price")).to_have_css("background-color", "rgb(255, 224, 102)")
        expect(board.locator(".card:nth-child(1) .price")).to_have_css("background-color", "rgba(0, 0, 0, 0)")
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        second = NUMBERING.index(price, NUMBERING.index(price) + 1)
        changed = '<b class="price" style="font-size:20px;background-color:#ffe066">$9</b>'
        assert live_text(stub, "Shipping.html") == NUMBERING[:second] + changed + NUMBERING[second + len(price) :], "the edit did not land on the second card alone"
        # A list item nobody closed, three lists deep, behind a head that ended early.
        press(page, "ul ul li:first-child", SHIPPING_FRAME)
        expect(panel.locator(".af-ed-tag")).to_have_text("li", timeout=10000)
        fill = panel.get_by_role("textbox", name=WORDS["en"]["fill"], exact=True)
        fill.fill("#e6f4ea")
        fill.press("Enter")
        expect(board.locator("ul ul li").first).to_have_css("background-color", "rgb(230, 244, 234)")
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        assert '<ul><li style="background-color: #e6f4ea;">Deep<li>Deeper</ul>' in live_text(stub, "Shipping.html")
        shot(page, f"editor-numbering-{SCHEME}")
        # The element the parser opened by itself has no place in the source, and the panel says so
        # rather than writing into its neighbour's tag.
        press(page, "p > i", SHIPPING_FRAME)
        expect(panel.locator(".af-ed-tag")).to_have_text("i", timeout=10000)
        before = live_text(stub, "Shipping.html")
        fill = panel.get_by_role("textbox", name=WORDS["en"]["fill"], exact=True)
        fill.fill("#ffe066")
        fill.press("Enter")
        expect(page.locator(".toast, [role='status']").filter(has_text="cannot be changed here").first).to_be_visible(timeout=10000)
        assert live_text(stub, "Shipping.html") == before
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
        # A design opens with the hand here, where a finger pans; choosing is asked for from the bar.
        tools = page.locator(".cv-toolbar")
        expect(tools.locator("[data-tool='hand']")).to_have_attribute("aria-pressed", "true")
        tools.locator("[data-tool='select']").tap()
        sheet = page.locator(".af-ed.sheet")
        expect(sheet).to_be_visible()
        # The sheet stands under the canvas, which keeps the room above it. Measured once the screen
        # has settled: it slides in, and a box read on the way is not where the sheet ends up.
        page.wait_for_function("() => document.querySelector('.af-ed.sheet').getBoundingClientRect().bottom <= window.innerHeight + 1")
        canvas_box, sheet_box = page.locator(".af-canvas").bounding_box(), sheet.bounding_box()
        assert canvas_box and sheet_box and canvas_box["y"] + canvas_box["height"] <= sheet_box["y"] + 1, (canvas_box, sheet_box)
        assert sheet_box["width"] >= 389 and sheet_box["y"] + sheet_box["height"] <= 844 + 1, sheet_box
        # The canvas has less room now, and fitted itself into it: every artboard is above the sheet.
        page.wait_for_function(
            """() => {
                const canvas = document.querySelector('.af-canvas').getBoundingClientRect();
                const boards = Array.from(document.querySelectorAll('.af-board'));
                return boards.length > 0 && boards.every((board) => { const box = board.getBoundingClientRect(); return box.top >= canvas.top && box.bottom <= canvas.bottom + 1 && box.left >= canvas.left - 1 && box.right <= canvas.right + 1; });
            }""",
            timeout=10000,
        )
        cart = page.frame_locator(CART_FRAME)
        expect(cart.locator("h1")).to_have_text("Your cart", timeout=10000)
        page.touchscreen.tap(*point(page, "h1"))
        expect(sheet.locator(".af-ed-tag")).to_have_text("h1", timeout=10000)
        uncut(sheet, "the sheet on a phone")
        # Nothing in the sheet is wider than the sheet: its rows of fields fit a phone's width.
        assert sheet.locator(".af-ed-props").evaluate("list => list.scrollWidth <= list.clientWidth + 1"), "the sheet's fields scroll sideways"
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
        numbering(browser, errors)
        for lang in os.environ.get("LANGS", "en,ru").split(","):
            desktop(browser, lang, errors)
            controls(browser, lang, errors)
            phone(browser, lang, errors)
        browser.close()
    assert not errors, errors
    return shots.UNHANDLED.report()


if __name__ == "__main__":
    raise SystemExit(run())
