"""The canvas's own elements in a browser, end to end against the stub: draw, move, line up, save.

The stub's board is a design with no artboards: cards in two sections joined by labelled arrows, a
picture, a sticky, a pen stroke and a page shown live. What this holds the app to. Every element of
the index is drawn, the picture from the door's ``_blob/`` and the page in its own frame. A sticky is
put down with its tool and typed into at once; a shape is dragged out, and the menu beside the tool
gives the other shapes; an arrow dragged from one card to another is tied to both by their ids. Each
is saved as one more item of ``canvas.json``, the rest of the file as it was. A drag that comes
within reach of another item's edge lands exactly on it, with the guide drawn while it does; with Alt
held it lands where the pointer left it and no guide is drawn. Three chosen with Shift are lined up
by the panel's row, and one Undo takes all three back. A swatch of the panel recolours, a double
click edits the words in place, Delete and Ctrl+D remove and copy. A comment left with the Comment
tool on a card is anchored to the card by its id. A save that meets the agent's own change to the
index is made again over the agent's file, and neither change is lost. What is chosen, or the whole
page, is exported as a picture and a PDF, downloaded. On a phone the tools fit the foot and a tap
with the sticky tool puts one down. On the design that has artboards: the Text tool, the pen, a new
artboard from the Frame tool, a marquee, a resize by a handle, copy and paste, the stacking order
and a new page.

``CANVAS_SAMPLES`` (see the stub) adds boards converted from a database copy: each is opened and held
to drawing every element with no error of the page. With SHOTS set, the pictures go there.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import screenshots as shots  # noqa: E402
from api_stub import expect_app  # noqa: E402
from artifacts_stub import BOARD as SEEDED  # noqa: E402
from artifacts_stub import ArtifactStub, sample_files  # noqa: E402

BASE = shots.BASE
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
SHOTS = os.environ.get("SHOTS")
SCHEME = os.environ.get("SCHEME", "dark")
APP_ORIGIN = BASE.split("/app")[0]
BOARD = ArtifactStub.BOARD

WORDS = {
    "en": {"post": "Comment", "selection": "Selection", "whole": "Whole canvas", "merged": "Your changes were made again"},
    "ru": {"post": "Оставить", "selection": "Выделенное", "whole": "Весь холст", "merged": "Ваши правки перенесены"},
}


def shot(page: Page, name: str) -> None:
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{name}.png", animations="disabled")


def watch(page: Page, stub: ArtifactStub, errors: list[str], allow: tuple[str, ...] = ()) -> None:
    """Errors of the app's own page; what a framed page says on its console is that page's."""
    door = stub.door.origin if stub.door else "-"
    page.on("pageerror", lambda error: errors.append(f"pageerror: {error}"))

    def console(message) -> None:  # type: ignore[no-untyped-def]
        if message.type != "error":
            return
        where = (message.location or {}).get("url", "")
        if where.startswith(door) or (where and not where.startswith(APP_ORIGIN)):
            return
        if any(word in message.text for word in allow):
            return
        errors.append(f"console: {message.text} ({where})")

    page.on("console", console)


def route(page: Page, stub: ArtifactStub) -> None:
    def answer(request_route) -> None:  # type: ignore[no-untyped-def]
        if stub.handle(request_route):
            return
        shots.stub(request_route)

    page.route("**/api/**", answer)


def open_board(page: Page, lang: str, id_: str = BOARD) -> None:
    page.goto(f"{BASE}/artifacts/{id_}?token=t&lang={lang}&scheme={SCHEME}")
    expect(page.locator(".af-canvas")).to_be_visible(timeout=15000)
    expect(page.locator(".af-world [data-el][data-type]").first).to_be_visible(timeout=15000)


def element(stub: ArtifactStub, id_: str) -> dict:
    return stub.canvas()["elements"][id_]


def saved(page: Page, stub: ArtifactStub, count: int) -> None:
    """The save has gone through: ``count`` publishes in all, and the bar says so."""
    for _ in range(100):
        if len(stub.publishes) >= count:
            break
        page.wait_for_timeout(50)
    assert len(stub.publishes) == count, (len(stub.publishes), count)
    expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)


def box_of(page: Page, id_: str) -> dict:
    box = page.locator(f".af-world [data-el='{id_}']").bounding_box()
    assert box, id_
    return box


def middle(page: Page, id_: str) -> tuple[float, float]:
    box = box_of(page, id_)
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def scale_of(page: Page) -> float:
    """Screen pixels per unit of the canvas, from a card whose width the index gives."""
    return box_of(page, "idea")["width"] / SEEDED["elements"]["idea"]["w"]


def to_screen(page: Page, x: float, y: float) -> tuple[float, float]:
    """Where a point of the canvas is on the screen, from a card whose place the index gives."""
    box, scale = box_of(page, "idea"), scale_of(page)
    idea = SEEDED["elements"]["idea"]
    return box["x"] + (x - idea["x"]) * scale, box["y"] + (y - idea["y"]) * scale


def drag(page: Page, start: tuple[float, float], end: tuple[float, float], *, hold: bool = False) -> None:
    page.mouse.move(*start)
    page.mouse.down()
    page.mouse.move((start[0] + end[0]) / 2, (start[1] + end[1]) / 2, steps=4)
    page.mouse.move(*end, steps=4)
    if not hold:
        page.mouse.up()


def tool(page: Page, name: str) -> None:
    page.locator(f".cv-toolbar [data-tool='{name}']").click()
    expect(page.locator(f".cv-toolbar [data-tool='{name}']")).to_have_attribute("aria-pressed", "true")


def desktop(browser, lang: str, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    words = WORDS[lang]
    stub = ArtifactStub(shots.S1, board=True)
    stub.start(APP_ORIGIN)
    context = browser.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True)
    page = context.new_page()
    # The one refusal this run asks for (the save that meets the agent's change) is a 409 the browser logs.
    watch(page, stub, errors, allow=("409",))
    route(page, stub)
    try:
        open_board(page, lang)
        canvas = page.locator(".af-canvas")
        drawn = page.locator(".af-world [data-el][data-type]")

        # Every element of the index is drawn, each as what it is; there are no artboards.
        expect(drawn).to_have_count(len(SEEDED["elements"]))
        assert page.locator(".af-board").count() == 0
        for kind in ("text", "sticky", "shape", "section", "arrow", "path", "image", "embed"):
            assert page.locator(f".af-world [data-el][data-type='{kind}']").count() == sum(1 for item in SEEDED["elements"].values() if item["type"] == kind), kind
        # A card's words are markdown; a section says its name; an arrow carries its label.
        expect(page.locator("[data-el='idea'] :is(h2, h3)")).to_have_text("Idea")
        expect(page.locator("[data-el='draft'] li")).to_have_count(2)
        expect(page.locator("[data-el='plan'] .cv-section-title")).to_have_text("Plan: ready")
        expect(page.locator(".cv-arrow-label", has_text="approved")).to_be_visible()
        # The picture comes from the door, beside the files; the page is shown live in its own frame.
        picture = page.locator("[data-el='pic'] img")
        assert (picture.get_attribute("src") or "").startswith(stub.door.origin + "/a/") and (picture.get_attribute("src") or "").endswith("_blob/" + stub.ASSET), picture.get_attribute("src")  # type: ignore[union-attr]
        page.wait_for_function("() => document.querySelector(\"[data-el='pic'] img\").naturalWidth > 0", timeout=10000)
        expect(page.locator("[data-el='live']").frame_locator("iframe").locator("h1")).to_have_text("Simple, honest pricing", timeout=15000)
        # The tools, Select in hand; the panel waits for something to be chosen.
        expect(page.locator(".cv-toolbar [data-tool='select']")).to_have_attribute("aria-pressed", "true")
        assert page.locator(".af-ed").count() == 0
        shot(page, f"canvas-board-{lang}-{SCHEME}")

        writes = 0
        # A drag that comes within reach of another item's edge lands exactly on it, the guide drawn
        # while it does. The sticky's top is taken to the foot of the section beside it, three units short.
        note = SEEDED["elements"]["note"]
        scale = scale_of(page)
        start = middle(page, "note")
        target = SEEDED["elements"]["ship"]["y"] + SEEDED["elements"]["ship"]["h"]
        drag(page, start, (start[0], start[1] + round((target + 3 - note["y"]) * scale)), hold=True)
        guide = page.locator(f".cv-overlay [data-guide='y'][data-at='{target}']")
        expect(guide.first).to_be_visible()
        shot(page, f"canvas-guides-{lang}-{SCHEME}")
        page.mouse.up()
        expect(page.locator(".cv-overlay [data-guide]")).to_have_count(0)
        saved(page, stub, writes + 1)
        writes += 1
        assert element(stub, "note")["y"] == target and element(stub, "note")["x"] == note["x"], element(stub, "note")

        # With Alt held the same kind of drag lands where the pointer left it, and no guide is drawn.
        near = SEEDED["elements"]["ship"]["y"]
        start = middle(page, "note")
        page.keyboard.down("Alt")
        drag(page, start, (start[0], start[1] + round((near + 3 - target) * scale)), hold=True)
        assert page.locator(".cv-overlay [data-guide]").count() == 0, "a guide was drawn with Alt held"
        page.mouse.up()
        page.keyboard.up("Alt")
        saved(page, stub, writes + 1)
        writes += 1
        landed = element(stub, "note")["y"]
        assert landed != near and abs(landed - (near + 3)) <= 2, (landed, near)

        # The panel came with the first thing chosen, over the right edge. Put away by hand, it stays
        # away until it is asked for.
        page.keyboard.press("Escape")
        panel = page.locator(".af-ed")
        expect(panel).to_be_visible()
        panel.locator(".af-ed-head .iconbtn").click()
        expect(panel).to_have_count(0)

        # A sticky: its tool, a press on the empty canvas, and the words typed at once.
        canvas.focus()
        page.keyboard.press("s")
        expect(page.locator(".cv-toolbar [data-tool='sticky']")).to_have_attribute("aria-pressed", "true")
        page.mouse.click(*to_screen(page, 1500, 480))
        field = page.locator(".cv-field")
        expect(field).to_be_focused()
        page.keyboard.type("Call the printer")
        page.keyboard.press("Escape")
        expect(field).to_have_count(0)
        expect(page.locator(".cv-toolbar [data-tool='select']")).to_have_attribute("aria-pressed", "true")
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        made = {key: item for key, item in stub.canvas()["elements"].items() if key not in SEEDED["elements"]}
        assert len(made) == 1, made
        sticky_id, sticky = next(iter(made.items()))
        assert sticky["type"] == "sticky" and sticky["text"] == "Call the printer" and sticky["page"] == "p1", sticky
        assert abs(sticky["x"] + sticky["w"] / 2 - 1500) <= 2 and abs(sticky["y"] + sticky["h"] / 2 - 480) <= 2, sticky
        assert stub.canvas()["order"][-1] == sticky_id, stub.canvas()["order"]
        expect(page.locator(f"[data-el='{sticky_id}']")).to_contain_text("Call the printer")
        writes = len(stub.publishes)
        assert writes >= 3, writes
        # Every write is the index alone, over the version the app had, the items it did not touch as written.
        assert all(set(each["files"]) == {"canvas.json"} for each in stub.publishes), [list(each["files"]) for each in stub.publishes]
        assert all(stub.canvas()["elements"][key] == item for key, item in SEEDED["elements"].items() if key != "note")

        # A shape: dragged out with its tool.
        page.keyboard.press("Escape")
        canvas.focus()
        page.keyboard.press("r")
        drag(page, to_screen(page, 60, 700), to_screen(page, 300, 820))
        saved(page, stub, writes + 1)
        writes += 1
        made = {key: item for key, item in stub.canvas()["elements"].items() if key not in SEEDED["elements"] and key != sticky_id}
        assert len(made) == 1, made
        rect_id, rect = next(iter(made.items()))
        assert rect["type"] == "shape" and rect["shape"] == "rect", rect
        assert abs(rect["x"] - 60) <= 12 and abs(rect["y"] - 700) <= 12 and abs(rect["w"] - 240) <= 20 and abs(rect["h"] - 120) <= 20, rect
        # The menu beside the tool gives the other shapes: an ellipse.
        page.locator(".cv-toolbar [data-tool-menu='shapes']").click()
        page.locator("[data-shape='ellipse']").click()
        drag(page, to_screen(page, 400, 700), to_screen(page, 560, 800))
        saved(page, stub, writes + 1)
        writes += 1
        ellipse_id = next(key for key, item in stub.canvas()["elements"].items() if item.get("shape") == "ellipse" and key not in SEEDED["elements"])
        expect(page.locator(f"[data-el='{ellipse_id}']")).to_be_visible()

        # An arrow: dragged from one card to another, it is tied to both by their ids.
        page.locator(".cv-toolbar [data-tool-menu='shapes']").click()
        page.locator("[data-shape='arrow']").click()
        drag(page, middle(page, rect_id), middle(page, ellipse_id))
        saved(page, stub, writes + 1)
        writes += 1
        arrow = next(item for key, item in stub.canvas()["elements"].items() if item["type"] == "arrow" and key not in SEEDED["elements"])
        assert arrow["from"]["id"] == rect_id and arrow["to"]["id"] == ellipse_id, arrow
        # Drawn from one middle to the other, it leaves by the side that faces the other shape.
        assert arrow["from"]["side"] == "right" and arrow["to"]["side"] == "left", arrow
        expect(page.locator(".af-world [data-el][data-type='arrow']")).to_have_count(6)
        shot(page, f"canvas-drawn-{lang}-{SCHEME}")

        # Three chosen with Shift are lined up by the panel's row, as one step.
        page.mouse.click(*to_screen(page, 30, 140))
        page.keyboard.down("Shift")
        page.mouse.click(*middle(page, "price"))
        page.mouse.click(*middle(page, rect_id))
        page.keyboard.up("Shift")
        expect(page.locator(".cv-overlay [data-outline]")).to_have_count(3)
        assert panel.count() == 0, "the panel came back without being asked for"
        page.locator(".cv-top [data-action='panel']").click()
        expect(panel).to_be_visible()
        before = {key: element(stub, key)["x"] for key in ("idea", "price", rect_id)}
        assert len(set(before.values())) > 1, before
        panel.locator(".cv-align [data-align='left']").click()
        saved(page, stub, writes + 1)
        writes += 1
        after = {key: element(stub, key)["x"] for key in ("idea", "price", rect_id)}
        assert set(after.values()) == {min(before.values())}, (before, after)
        shot(page, f"canvas-aligned-{lang}-{SCHEME}")
        canvas.focus()
        page.keyboard.press("Control+z")
        saved(page, stub, writes + 1)
        writes += 1
        assert {key: element(stub, key)["x"] for key in before} == before, "Undo did not take the three back together"

        # One card chosen: the panel is about it, and a swatch recolours it.
        page.keyboard.press("Escape")
        page.mouse.click(*to_screen(page, 400, 140))
        expect(panel.locator("[data-panel='element']")).to_be_visible()
        expect(page.locator(".cv-overlay [data-handle]")).to_have_count(8)
        # No name of a field is cut short, in the language on show.
        cut = panel.locator(".af-ed-row-label, .af-ed-section-title").evaluate_all(
            "list => list.filter((label) => label.offsetParent && label.scrollWidth > label.clientWidth + 1).map((label) => `${label.textContent} ${label.scrollWidth}>${label.clientWidth}`)"
        )
        assert not cut and panel.locator(".af-ed-row-label").count() >= 6, cut
        shot(page, f"canvas-properties-{lang}-{SCHEME}")
        panel.locator("[data-paint='fill'] [data-color='purple']").click()
        saved(page, stub, writes + 1)
        writes += 1
        assert element(stub, "draft")["style"]["fill"] == "purple", element(stub, "draft")
        assert element(stub, "draft")["style"]["align"] == "left", "the rest of the card's style was lost"

        # A double click edits the words in place.
        page.mouse.dblclick(*to_screen(page, 400, 140))
        expect(field).to_be_focused()
        page.keyboard.press("Control+a")
        page.keyboard.type("Draft it today")
        page.keyboard.press("Escape")
        saved(page, stub, writes + 1)
        writes += 1
        assert element(stub, "draft")["text"] == "Draft it today", element(stub, "draft")

        # Delete takes the chosen away, and Undo brings it back with the arrow tied to it as it was;
        # Ctrl+D copies it.
        arrows = lambda: [item for item in stub.canvas()["elements"].values() if item["type"] == "arrow" and isinstance(item.get("to"), dict) and item["to"].get("id") == ellipse_id]  # noqa: E731
        assert len(arrows()) == 1
        # What was drawn below the rest lies under the tools' bar. Fitted to the window, the whole
        # canvas is in what the panel and the bar leave of the plane: nothing is under either.
        canvas.focus()
        page.keyboard.press("Shift+1")
        page.wait_for_timeout(300)
        plane, bar, side = canvas.bounding_box(), page.locator(".cv-toolbar").bounding_box(), panel.bounding_box()
        assert plane and bar and side and plane["x"] + plane["width"] <= side["x"] + 0.5, (plane, side)
        for box in page.locator(".af-world [data-el]:not([data-type='arrow'])").evaluate_all("list => list.map((each) => { const r = each.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; })"):
            assert box[0] >= plane["x"] and box[2] <= plane["x"] + plane["width"] and box[1] >= plane["y"] and box[3] <= bar["y"], (box, plane, bar)
        page.mouse.click(*middle(page, ellipse_id))
        canvas.focus()
        page.keyboard.press("Delete")
        saved(page, stub, writes + 1)
        writes += 1
        assert ellipse_id not in stub.canvas()["elements"] and ellipse_id not in stub.canvas()["order"]
        assert not arrows(), "an arrow is still tied to an element that is gone"
        page.keyboard.press("Control+z")
        saved(page, stub, writes + 1)
        writes += 1
        assert stub.canvas()["elements"][ellipse_id]["shape"] == "ellipse" and len(arrows()) == 1
        page.mouse.click(*middle(page, ellipse_id))
        canvas.focus()
        page.keyboard.press("Control+d")
        saved(page, stub, writes + 1)
        writes += 1
        assert sum(1 for item in stub.canvas()["elements"].values() if item.get("shape") == "ellipse" and item["y"] >= 600) == 2

        # The agent changes the index while the operator's copy is the older one: the operator's next
        # save is refused, made again over the agent's file, and neither change is lost.
        def renamed(index: dict) -> dict:
            index["elements"]["head"]["text"] = "Launch plan, spring"
            return index

        stub.agent_writes_canvas(renamed)
        page.keyboard.press("Escape")
        page.mouse.click(*middle(page, "review"))
        canvas.focus()
        page.keyboard.press("ArrowDown")
        expect(page.locator(".toast, [role='status']").filter(has_text=words["merged"]).first).to_be_visible(timeout=10000)
        # The bar keeps saying the save met another's change until the next one goes straight through.
        expect(page.locator(".af-save")).to_have_attribute("data-state", "conflict", timeout=10000)
        assert element(stub, "review")["y"] == SEEDED["elements"]["review"]["y"] + 1, element(stub, "review")
        assert element(stub, "head")["text"] == "Launch plan, spring", "the agent's change was written over"
        expect(page.locator("[data-el='head']")).to_have_text("Launch plan, spring", timeout=10000)

        # A comment left on a card is anchored to the card by its id, and its pin stands on the card.
        page.keyboard.press("Escape")
        page.locator(".af-ed .af-ed-head .iconbtn").click()
        canvas.focus()
        page.keyboard.press("c")
        expect(page.locator(".af-canvas.mode-comment")).to_be_visible()
        page.mouse.click(*middle(page, "launch"))
        box = page.locator(".af-cm-new")
        expect(box).to_be_visible(timeout=5000)
        shot(page, f"canvas-comment-{lang}-{SCHEME}")
        box.locator(".af-cm-field").fill("Is the date fixed?")
        box.get_by_role("button", name=words["post"]).click()
        expect(box).to_have_count(0, timeout=5000)
        thread = stub.threads[BOARD][0]
        assert thread["anchor"]["address"] == "canvas.json#launch", thread["anchor"]
        assert 0 <= thread["anchor"]["x"] <= 1 and 0 <= thread["anchor"]["y"] <= 1, thread["anchor"]
        pin, card = page.locator(".af-cm-pin").bounding_box(), box_of(page, "launch")
        assert pin and card["x"] - 30 <= pin["x"] <= card["x"] + card["width"] and card["y"] - 30 <= pin["y"] <= card["y"] + card["height"], (pin, card)
        canvas.focus()
        page.keyboard.press("v")

        # Export: what is chosen, then the whole page, as a picture and as a PDF, downloaded.
        page.mouse.click(*middle(page, "price"))
        page.keyboard.down("Shift")
        page.mouse.click(*middle(page, "launch"))
        page.keyboard.up("Shift")
        page.locator("[data-action='export']").click()
        menu = page.locator(".af-export")
        expect(menu).to_be_visible()
        menu.get_by_role("radio", name=words["selection"]).or_(menu.get_by_role("button", name=words["selection"])).first.click()
        with page.expect_download() as caught:
            menu.locator("[data-export='png2']").click()
        assert Path(caught.value.path()).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        assert stub.exports[-1] == {"format": "png", "scale": 2, "whole_canvas": True, "page": "p1", "theme": SCHEME, "select": ["price", "launch"]}, stub.exports[-1]
        menu.get_by_role("radio", name=words["whole"]).or_(menu.get_by_role("button", name=words["whole"])).first.click()
        shot(page, f"canvas-export-{lang}-{SCHEME}")
        with page.expect_download() as caught:
            menu.locator("[data-export='png1']").click()
        assert stub.exports[-1] == {"format": "png", "scale": 1, "whole_canvas": True, "page": "p1", "theme": SCHEME}, stub.exports[-1]
        assert caught.value.suggested_filename == f"launch-board-v{stub.artifacts[BOARD]['version']}.png", caught.value.suggested_filename
        with page.expect_download() as caught:
            menu.locator("[data-export='pdf']").click()
        assert stub.exports[-1] == {"format": "pdf", "whole_canvas": True, "page": "p1", "theme": SCHEME}, stub.exports[-1]
        assert Path(caught.value.path()).read_bytes()[:5] == b"%PDF-"
        assert page.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 0, "the canvas scrolls sideways at 1440"
    finally:
        context.close()
        stub.close()


def more_tools(browser, lang: str, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    """The rest of the tools and keys, on the design that has artboards: words typed where the Text
    tool is pressed, a stroke of the pen, a new artboard dragged out with the Frame tool, a marquee,
    a handle dragged, copy and paste, the stacking order, a nudge, a new page."""
    design = ArtifactStub.DESIGN
    stub = ArtifactStub(shots.S1)
    stub.start(APP_ORIGIN)
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    watch(page, stub, errors)
    route(page, stub)

    def index() -> dict:
        return stub.canvas(design)

    def settled() -> None:
        page.wait_for_timeout(900)
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)

    try:
        page.goto(f"{BASE}/artifacts/{design}?token=t&lang={lang}&scheme={SCHEME}")
        canvas = page.locator(".af-canvas")
        expect(page.locator(".af-board.live iframe")).to_have_count(4, timeout=15000)
        seeded = index()
        sticky = page.locator("[data-el='n1']")
        box = sticky.bounding_box()
        assert box
        scale = box["width"] / seeded["elements"]["n1"]["w"]

        def at(x: float, y: float) -> tuple[float, float]:
            # From an artboard nothing here moves, read each time: the canvas slides to keep what is
            # chosen in sight when the panel takes its room.
            cart, placed = page.locator(".af-board[data-board='Cart.html']").bounding_box(), seeded["boards"]["Cart.html"]
            assert cart
            return cart["x"] + (x - placed["x"]) * scale, cart["y"] + (y - placed["y"]) * scale

        # Text: its tool, a press on the empty canvas, the words, and a press elsewhere to finish.
        canvas.focus()
        page.keyboard.press("t")
        page.mouse.click(*at(1400, 1000))
        expect(page.locator(".cv-field")).to_be_focused()
        page.keyboard.type("Open questions")
        page.keyboard.press("Escape")
        settled()
        words = {key: item for key, item in index()["elements"].items() if key not in seeded["elements"]}
        assert len(words) == 1 and next(iter(words.values()))["type"] == "text" and next(iter(words.values()))["text"] == "Open questions", words
        text_id = next(iter(words))
        assert abs(words[text_id]["x"] - 1400) <= 3 and abs(words[text_id]["y"] - 1000) <= 3, words

        # The pen: a stroke is a path of the points it went through, thinned.
        page.keyboard.press("Escape")
        canvas.focus()
        page.keyboard.press("p")
        start = at(1400, 1200)
        page.mouse.move(*start)
        page.mouse.down()
        for step in range(1, 13):
            page.mouse.move(start[0] + step * 12, start[1] + (18 if step % 2 else -18))
        page.mouse.up()
        settled()
        stroke = next(item for key, item in index()["elements"].items() if item["type"] == "path")
        assert 3 <= len(stroke["points"]) <= 13 and stroke["points"][0] == [0, 0], stroke
        expect(page.locator(".af-world [data-el][data-type='path']")).to_have_count(1)
        page.keyboard.press("v")

        # A frame: dragged out, it is a new artboard with a page of its own, numbered after the others.
        canvas.focus()
        page.keyboard.press("f")
        drag(page, at(1400, 1400), at(1790, 1700))
        expect(page.locator(".af-board")).to_have_count(5, timeout=10000)
        settled()
        added = {path: board for path, board in index()["boards"].items() if path not in seeded["boards"]}
        assert len(added) == 1, added
        frame_path, frame = next(iter(added.items()))
        assert frame_path.endswith(".html") and abs(frame["w"] - 390) <= 12 and abs(frame["h"] - 300) <= 12 and frame["page"] == "p1", (frame_path, frame)
        files = stub.files_of(design, "live") or {}
        assert frame_path in files and b"<!doctype html>" in stub.blobs[files[frame_path]].lower(), "the new artboard has no page of its own"
        expect(page.locator(f".af-strip[data-board='{frame_path}'] .af-strip-name")).to_contain_text("5. ")
        expect(page.locator(f".af-board[data-board='{frame_path}'] iframe")).to_have_count(1, timeout=10000)
        # Chosen as it was made, the artboard is what the panel is about: a width typed there is its width.
        panel = page.locator(".af-ed [data-panel='boards']")
        expect(panel).to_be_visible()
        shot(page, f"canvas-frame-{lang}-{SCHEME}")
        width = panel.locator("[data-section='size'] input").first
        expect(width).to_have_value(str(frame["w"]))
        width.fill("420")
        width.press("Enter")
        settled()
        assert index()["boards"][frame_path]["w"] == 420 and index()["boards"][frame_path]["h"] == frame["h"], index()["boards"][frame_path]
        # The artboard as a file, from the panel's own section: the host is asked for that page alone.
        export = panel.locator("[data-section='export']")
        export.locator(".af-ed-section-title").click()
        asked = len(stub.exports)
        with page.expect_download() as download:
            export.locator("[data-export-board='svg']").click()
        assert download.value.suggested_filename.endswith(".svg"), download.value.suggested_filename
        assert len(stub.exports) == asked + 1 and stub.exports[-1] == {"format": "svg", "paths": [frame_path]}, stub.exports[-1]
        with page.expect_download():
            export.locator("[data-export-board='png']").click()
        assert stub.exports[-1] == {"format": "png", "paths": [frame_path], "scale": 2}, stub.exports[-1]

        # A marquee round the sticky and the words chooses both; a nudge with Shift moves both by ten.
        page.keyboard.press("Escape")
        if page.locator(".af-ed").count():
            page.locator(".af-ed .af-ed-head .iconbtn").click()
        drag(page, at(900, 880), at(1700, 1130))
        expect(page.locator(".cv-overlay [data-outline]")).to_have_count(2)
        canvas.focus()
        page.keyboard.press("Shift+ArrowRight")
        settled()
        assert index()["elements"]["n1"]["x"] == seeded["elements"]["n1"]["x"] + 10 and index()["elements"][text_id]["x"] == words[text_id]["x"] + 10
        page.keyboard.press("Control+z")
        settled()
        assert index()["elements"]["n1"]["x"] == seeded["elements"]["n1"]["x"]

        # A handle dragged resizes the sticky; the size is said under it while it is.
        page.keyboard.press("Escape")
        page.mouse.click(*at(1100, 1000))
        handle = page.locator(".cv-overlay [data-handle='se']")
        expect(handle).to_be_visible()
        # The panel has come up beside the plane, and the sticky is slid into what is left of it.
        page.wait_for_timeout(500)
        plane, held = canvas.bounding_box(), sticky.bounding_box()
        assert plane and held and held["x"] + held["width"] <= plane["x"] + plane["width"], (plane, held)
        grip = handle.bounding_box()
        assert grip
        from_point = (grip["x"] + grip["width"] / 2, grip["y"] + grip["height"] / 2)
        # Alt lets the edge go where the pointer does: without it the edge would settle on a
        # neighbour's, and how near "near" is depends on the zoom the window gave the canvas.
        page.keyboard.down("Alt")
        drag(page, from_point, (from_point[0] + 60 * scale, from_point[1] + 40 * scale), hold=True)
        expect(page.locator(".cv-overlay .cv-size")).to_be_visible()
        page.mouse.up()
        page.keyboard.up("Alt")
        settled()
        resized = index()["elements"]["n1"]
        assert abs(resized["w"] - (seeded["elements"]["n1"]["w"] + 60)) <= 12 and abs(resized["h"] - (seeded["elements"]["n1"]["h"] + 40)) <= 12, resized
        assert resized["x"] == seeded["elements"]["n1"]["x"] and resized["y"] == seeded["elements"]["n1"]["y"], resized

        # Copy and paste make another; the bracket with Ctrl sends the chosen one to the back.
        canvas.focus()
        page.keyboard.press("Control+c")
        page.keyboard.press("Control+v")
        settled()
        stickies = [key for key, item in index()["elements"].items() if item["type"] == "sticky"]
        assert len(stickies) == 2, stickies
        pasted = next(key for key in stickies if key != "n1")
        assert index()["order"][-1] == pasted, index()["order"]
        page.keyboard.press("Control+BracketLeft")
        settled()
        assert index()["order"][0] == pasted, index()["order"]

        # A new page from the page's menu: empty, and the canvas goes to it.
        page.keyboard.press("Escape")
        pages = page.locator(".cv-top [data-action='pages']")
        pages.click()
        page.get_by_role("menuitem").last.click()
        expect(page.locator(".af-board")).to_have_count(0, timeout=10000)
        settled()
        assert len(index()["pages"]) == 3, index()["pages"]
        expect(pages).to_have_text(index()["pages"][-1]["name"])
        # Every write was over the version before it: nothing was refused on the way.
        assert all(isinstance(each.get("base_version"), int) for each in stub.publishes)
    finally:
        context.close()
        stub.close()


def phone(browser, lang: str, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    stub = ArtifactStub(shots.S1, board=True)
    stub.start(APP_ORIGIN)
    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, device_scale_factor=2)
    page = context.new_page()
    watch(page, stub, errors)
    route(page, stub)
    try:
        open_board(page, lang)
        expect(page.locator(".af-world [data-el][data-type]")).to_have_count(len(SEEDED["elements"]))
        # The hand is the tool here, and the bar of tools fits the foot of the screen.
        bar = page.locator(".cv-toolbar")
        expect(bar.locator("[data-tool='hand']")).to_have_attribute("aria-pressed", "true")
        bar_box = bar.bounding_box()
        assert bar_box and bar_box["x"] >= 0 and bar_box["x"] + bar_box["width"] <= 390 and bar_box["y"] + bar_box["height"] <= 844, bar_box
        # Undo and the zoom stay in reach, under the page's name.
        corner = page.locator(".cv-corner").bounding_box()
        assert corner and corner["x"] >= 0 and corner["x"] + corner["width"] <= 390 and corner["y"] + corner["height"] < bar_box["y"], (corner, bar_box)
        assert page.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 0, "the canvas scrolls sideways at 390"
        shot(page, f"canvas-board-phone-{lang}-{SCHEME}")
        # A tap with the sticky tool puts one down, ready to be typed into.
        bar.locator("[data-tool='sticky']").tap()
        area = page.locator(".af-canvas").bounding_box()
        assert area
        page.touchscreen.tap(area["x"] + area["width"] / 2, area["y"] + area["height"] - 160)
        expect(page.locator(".cv-field")).to_be_visible()
        page.keyboard.type("From the phone")
        page.keyboard.press("Escape")
        expect(page.locator(".af-save")).to_have_attribute("data-state", "saved", timeout=10000)
        assert any(item.get("text") == "From the phone" and item["type"] == "sticky" for item in stub.canvas()["elements"].values())
        shot(page, f"canvas-sticky-phone-{lang}-{SCHEME}")
        # Chosen, its properties come as a sheet under the canvas: every name whole, nothing wider
        # than the screen.
        bar.locator("[data-tool='select']").tap()
        made = next(key for key, item in stub.canvas()["elements"].items() if item.get("text") == "From the phone")
        spot = page.locator(f"[data-el='{made}']").bounding_box()
        assert spot
        page.touchscreen.tap(spot["x"] + spot["width"] / 2, spot["y"] + spot["height"] / 2)
        if not page.locator(".af-ed.sheet").count():
            page.locator(".cv-top [data-action='panel']").tap()
        sheet = page.locator(".af-ed.sheet")
        expect(sheet.locator("[data-panel='element']")).to_be_visible()
        cut = sheet.locator(".af-ed-row-label, .af-ed-section-title").evaluate_all(
            "list => list.filter((label) => label.offsetParent && label.scrollWidth > label.clientWidth + 1).map((label) => `${label.textContent} ${label.scrollWidth}>${label.clientWidth}`)"
        )
        assert not cut and sheet.locator(".af-ed-row-label").count() >= 4, cut
        assert sheet.locator("[data-panel='element']").evaluate("panel => panel.scrollWidth <= panel.clientWidth + 1"), "the sheet's fields scroll sideways"
        assert page.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 0
        shot(page, f"canvas-properties-phone-{lang}-{SCHEME}")
    finally:
        context.close()
        stub.close()


def samples(browser, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    """Boards converted from a database copy, when the run names any: each draws all it holds."""
    count = len(sample_files(os.environ.get("CANVAS_SAMPLES", "")))
    if not count:
        return
    stub = ArtifactStub(shots.S1, board=True)
    stub.start(APP_ORIGIN)
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    watch(page, stub, errors)
    route(page, stub)
    try:
        for number in range(1, count + 1):
            id_ = f"sample{number}"
            index = stub.canvas(id_)
            page.goto(f"{BASE}/artifacts/{id_}?token=t&scheme={SCHEME}")
            expect(page.locator(".af-canvas")).to_be_visible(timeout=15000)
            first = index.get("pages", [{}])[0].get("id")
            here = [key for key, item in index.get("elements", {}).items() if item.get("page", first) == first]
            expect(page.locator(".af-world [data-el][data-type]")).to_have_count(len(here), timeout=15000)
            page.wait_for_timeout(400)
            shot(page, f"sample-{number}-{SCHEME}")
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
            more_tools(browser, lang, errors)
            phone(browser, lang, errors)
        samples(browser, errors)
        browser.close()
    assert not errors, errors
    return shots.UNHANDLED.report()


if __name__ == "__main__":
    raise SystemExit(run())
