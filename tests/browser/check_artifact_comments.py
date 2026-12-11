"""Comments, export, links in Play and the view context, in a browser against the stub.

What it holds the app to. In Comment mode (the bar's button, or C) a press on an element of an artboard
opens a small box where it landed; what is written there becomes a thread pinned to that element by
its address, with the spot as fractions of the element's box, and a numbered pin on the element. The
pin opens the thread: a reply lands in it, Resolve puts the pin away and the panel's Resolved list
brings it back. A comment asked to go to the agent says what came of it: kept with no chat to send it
to, or sent, by the checkbox, by `@agent` in the words, or by the button under a message kept earlier.
The agent's answer arriving as an `artifact.comments` event shows in the open thread. A press on the
empty canvas pins a comment to the canvas itself. When the agent rewrites an artboard so an older
thread's address names nothing, its pin stays where the element was, marked. A page artifact takes
comments the same way over its one frame.

Export downloads the file the host made under the host's name, for this artboard or the whole canvas,
shows the host's notes, and says calmly when the installation has no browser to draw with.

In a focused artboard and in Present a link to another artboard moves there, Back returns, and a link
out of the artifact opens a new tab.

Beside a chat, a message sent while an element is chosen carries `artifact_context` naming it; the
chip over the composer says so, and pressed, leaves it off that one message.

With SHOTS set, the pictures go there, for SCHEME and every language in LANGS, desktop and phone.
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
from event_feed import EventFeed  # noqa: E402

BASE = shots.BASE
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
SHOTS = os.environ.get("SHOTS")
SCHEME = os.environ.get("SCHEME", "dark")
APP_ORIGIN = BASE.split("/app")[0]
DESIGN = ArtifactStub.DESIGN
PAGE = ArtifactStub.PAGE
CART_FRAME = "[data-board='Cart.html'] iframe"
SHIPPING_FRAME = "[data-board='Shipping.html'] iframe"
H1_ADDRESS = "Cart.html#10:0/1/0/0"

WORDS = {
    "en": {
        "comment": "Comment", "select": "Select elements to edit", "view": "Hand: pan and try the pages", "post": "Comment", "post_agent": "Comment and send",
        "reply": "Reply", "resolve": "Resolve", "reopen": "Reopen", "resolved": "Resolved", "comments": "Comments", "export": "Export", "whole": "Whole canvas", "all": "All artboards",
        "you": "Y", "agent": "A", "back": "Back", "context": "Context: Cart · 1 element", "page_comments": "Comment on the page", "nobrowser": "no browser component", "canvas": "Canvas",
    },
    "ru": {
        "comment": "Комментировать", "select": "Выбирать элементы для правки", "view": "Рука: двигать холст и пробовать страницы", "post": "Оставить", "post_agent": "Оставить и отправить",
        "reply": "Ответить", "resolve": "Решено", "reopen": "Открыть снова", "resolved": "Решённые", "comments": "Комментарии", "export": "Экспорт", "whole": "Весь холст", "all": "Все макеты",
        "you": "В", "agent": "А", "back": "Назад", "context": "Контекст: Cart · 1 элемент", "page_comments": "Комментировать страницу", "nobrowser": "нет компонента браузера", "canvas": "Холст",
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


def route(page: Page, stub: ArtifactStub, feed: EventFeed | None = None) -> None:
    def answer(request_route) -> None:  # type: ignore[no-untyped-def]
        if stub.handle(request_route):
            return
        shots.stub(request_route)

    page.route("**/api/**", answer)
    if feed:
        page.route("**/api/events**", feed.route)


def point(page: Page, frame: str, selector: str) -> tuple[float, float]:
    """The middle of an element of a frame drawn under a CSS scale, in the window's pixels: the frame's
    box on the screen, and the element's box inside it times the scale (a locator's own click does not
    account for the scale)."""
    handle = page.locator(frame).first
    box = handle.bounding_box()
    width = handle.evaluate("element => element.offsetWidth")
    assert box and width
    scale = box["width"] / width
    rect = page.frame_locator(frame).first.locator(selector).first.evaluate("element => { const r = element.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }")
    return box["x"] + rect[0] * scale, box["y"] + rect[1] * scale


def press(page: Page, frame: str, selector: str) -> None:
    # A stage opens with a short zoom: the point is read once the frame's box holds still.
    last = None
    for _ in range(40):
        box = page.locator(frame).first.bounding_box()
        if box == last:
            break
        last = box
        page.wait_for_timeout(50)
    x, y = point(page, frame, selector)
    page.mouse.click(x, y)


def empty_spot(page: Page) -> tuple[float, float]:
    """A point of the canvas with nothing on it: no artboard, note, pin or control."""
    spot = page.evaluate("""() => {
        const canvas = document.querySelector(".af-canvas");
        const box = canvas.getBoundingClientRect();
        for (let y = box.bottom - 40; y > box.top + 40; y -= 24) {
            for (let x = box.left + 40; x < box.right - 40; x += 24) {
                const hit = document.elementFromPoint(x, y);
                if (hit && (hit === canvas || hit.classList.contains("af-world"))) return [x, y];
            }
        }
        return null;
    }""")
    assert spot, "the canvas has no empty spot"
    return spot[0], spot[1]


def threads(stub: ArtifactStub, id_: str = DESIGN) -> list[dict]:
    return stub.threads.get(id_, [])


def write_comment(page: Page, text: str, *, agent: bool = False, button: str) -> None:
    box = page.locator(".af-cm-new")
    expect(box).to_be_visible(timeout=5000)
    box.locator(".af-cm-field").fill(text)
    if agent:
        box.locator(".af-cm-agent input").check()
    box.get_by_role("button", name=button).click()
    expect(box).to_have_count(0, timeout=5000)


def open_design(page: Page, lang: str) -> None:
    page.goto(f"{BASE}/artifacts/{DESIGN}?token=t&lang={lang}&scheme={SCHEME}")
    expect(page.locator(".af-canvas")).to_be_visible(timeout=15000)
    expect(page.locator(".af-board.live iframe")).to_have_count(4)
    expect(page.frame_locator(CART_FRAME).locator("h1")).to_have_text("Your cart", timeout=10000)


def comments(browser, lang: str, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    words = WORDS[lang]
    stub = ArtifactStub(shots.S1)
    stub.start(APP_ORIGIN)
    feed = EventFeed()
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    watch(page, stub, errors)
    route(page, stub, feed)
    try:
        open_design(page, lang)

        # Comment mode: the button and the key. The pages point at elements; nothing is chosen to edit.
        page.get_by_role("button", name=words["comment"], exact=True).click()
        expect(page.locator(".af-canvas.mode-comment")).to_be_visible()
        expect(page.locator(".af-board-shield")).to_have_count(0)
        # The panel, asked for from the top row, lists the threads while comments are being left.
        assert page.locator(".af-ed").count() == 0
        page.locator(".cv-top [data-action='panel']").click()
        expect(page.locator(".af-ed[data-tab='comments']")).to_be_visible()

        # A press on the cart's heading opens the box there; the thread is pinned to the heading.
        press(page, CART_FRAME, "h1")
        write_comment(page, "The heading should say how many items.", button=words["post"])
        expect(page.locator(".af-cm-pin")).to_have_count(1, timeout=5000)
        made = threads(stub)[0]
        assert made["anchor"]["address"] == H1_ADDRESS and made["anchor"]["file"] == "Cart.html", made["anchor"]
        assert 0 <= made["anchor"]["x"] <= 1 and 0 <= made["anchor"]["y"] <= 1 and made["anchor"]["version"] == 2, made["anchor"]
        # The pin stands on the heading.
        pin = page.locator(".af-cm-pin[data-thread='t1']").bounding_box()
        frame = page.locator(CART_FRAME).bounding_box()
        assert pin and frame and frame["x"] <= pin["x"] <= frame["x"] + frame["width"] and frame["y"] <= pin["y"] + pin["height"] <= frame["y"] + frame["height"] / 2, (pin, frame)

        # The pin is a round mark with its author's letter, not a number: the number is the list's.
        mark = page.locator(".af-cm-pin[data-thread='t1']")
        expect(mark).to_have_text(words["you"])
        expect(mark).to_have_attribute("data-author", "operator")
        expect(mark).to_have_css("border-radius", "50%")
        assert pin["width"] == pin["height"], pin

        # The pin opens the thread: a reply lands in it.
        page.locator(".af-cm-pin[data-thread='t1']").click()
        card = page.locator(".af-cm-thread[data-thread-card='t1']")
        expect(card).to_be_visible()
        card.locator(".af-cm-field").fill("And the total under it.")
        card.get_by_role("button", name=words["reply"], exact=True).click()
        expect(card.locator(".af-cm-message")).to_have_count(2, timeout=5000)
        assert len(threads(stub)[0]["messages"]) == 2

        # The agent answers; the event brings the answer into the open thread.
        stub.agent_replies(DESIGN, "t1", "Done: the heading reads «Your cart (3)».")
        feed.send("artifact.comments", stub.comment_events[-1])
        expect(card.locator(".af-cm-message.agent")).to_have_count(1, timeout=10000)
        shot(page, f"comments-thread-{lang}-{SCHEME}")

        # Resolve puts the pin away; the Resolved list brings the thread back.
        card.get_by_role("button", name=words["resolve"]).click()
        expect(page.locator(".af-cm-thread[data-thread-card='t1'] .af-cm-face.operator")).to_have_text(words["you"])
        page.keyboard.press("Escape")
        expect(page.locator(".af-cm-thread")).to_have_count(0)
        expect(page.locator(".af-cm-pin")).to_have_count(0)
        assert threads(stub)[0]["status"] == "resolved"
        # The menu beside the Comment button shows the resolved pins on the canvas, and hides them.
        more = page.locator(".cv-top [data-split='comments'] .cv-split-more")
        more.click()
        page.get_by_role("menuitemcheckbox").click()
        expect(page.locator(".af-cm-pin[data-thread='t1']")).to_have_count(1)
        page.get_by_role("menuitemcheckbox").click()
        expect(page.locator(".af-cm-pin")).to_have_count(0)
        page.keyboard.press("Escape")
        page.locator(".af-cm-filter button").nth(1).click()
        page.locator(".af-cm-rowitem[data-thread-row='t1']").click()
        expect(page.locator(".af-cm-thread[data-thread-card='t1']")).to_be_visible()
        expect(page.locator(".af-cm-pin[data-thread='t1']")).to_have_count(1)
        page.locator(".af-cm-thread").get_by_role("button", name=words["reopen"]).click()
        expect(page.locator(".af-cm-filter button").nth(0)).to_contain_text("1")
        page.keyboard.press("Escape")
        page.locator(".af-cm-filter button").nth(0).click()

        # Sent to the agent with no chat to take it: kept, and said calmly; sent again once there is one.
        stub.delivery = "no_chat"
        press(page, CART_FRAME, "strong")
        write_comment(page, "Is the brand mark final?", agent=True, button=words["post_agent"])
        card = page.locator(".af-cm-thread[data-thread-card='t2']")
        expect(card.locator("[data-delivery='no_chat']")).to_be_visible(timeout=5000)
        assert threads(stub)[1]["messages"][0]["sent_to_agent"] is False
        shot(page, f"comments-nochat-{lang}-{SCHEME}")
        stub.delivery = "sent"
        card.locator(".af-cm-resend").click()
        expect(card.locator("[data-delivery='sent']")).to_be_visible(timeout=5000)
        expect(card.locator(".af-cm-sent")).to_be_visible()
        assert threads(stub)[1]["messages"][0]["sent_to_agent"] is True
        page.keyboard.press("Escape")

        # `@agent` in the words sends it, and the box says so before it goes. The panel is put away
        # first: it lies over the right edge, where the second artboard's heading is.
        page.locator(".af-ed .af-ed-head .iconbtn").click()
        expect(page.locator(".af-ed")).to_have_count(0)
        expect(page.locator(".af-canvas.mode-comment")).to_be_visible()
        press(page, SHIPPING_FRAME, "h1")
        box = page.locator(".af-cm-new")
        expect(box).to_be_visible()
        box.locator(".af-cm-field").fill("@agent make this heading friendlier")
        expect(box.locator(".af-cm-mention")).to_be_visible()
        expect(box.locator(".af-cm-agent input")).to_be_checked()
        shot(page, f"comments-mention-{lang}-{SCHEME}")
        box.get_by_role("button", name=words["post_agent"]).click()
        expect(page.locator(".af-cm-thread[data-thread-card='t3'] [data-delivery='sent']")).to_be_visible(timeout=5000)
        assert threads(stub)[2]["anchor"]["address"].startswith("Shipping.html#"), threads(stub)[2]["anchor"]
        page.keyboard.press("Escape")

        # A press on the empty canvas pins a comment to the canvas itself.
        x, y = empty_spot(page)
        page.mouse.click(x, y)
        expect(page.locator(".af-cm-new .af-cm-about")).to_contain_text(words["canvas"])
        write_comment(page, "Leave room here for a promo strip.", button=words["post"])
        anchor = threads(stub)[3]["anchor"]
        assert "address" not in anchor and isinstance(anchor.get("x"), (int, float)), anchor
        expect(page.locator(".af-cm-pin")).to_have_count(4)
        # A thread the agent began carries the agent's letter in the agent's colour.
        mine = page.locator(".af-cm-pin[data-thread='t2']").evaluate("pin => getComputedStyle(pin).backgroundColor")
        stub.threads[DESIGN][3]["messages"][0]["author"] = "agent"
        stub.comment_event(DESIGN, "t4", "replied", "agent")
        feed.send("artifact.comments", stub.comment_events[-1])
        theirs = page.locator(".af-cm-pin.agent[data-thread='t4']")
        expect(theirs).to_have_text(words["agent"], timeout=10000)
        assert theirs.evaluate("pin => getComputedStyle(pin).backgroundColor") != mine, "the agent's pin is the operator's colour"
        shot(page, f"comments-canvas-{lang}-{SCHEME}")
        stub.threads[DESIGN][3]["messages"][0]["author"] = "operator"
        stub.comment_event(DESIGN, "t4", "replied", "operator")
        feed.send("artifact.comments", stub.comment_events[-1])
        expect(page.locator(".af-cm-pin.operator[data-thread='t4']")).to_be_visible(timeout=10000)

        # The agent rewrites the cart so the heading's address names nothing: its pin stays, marked.
        made_version = stub.commit(DESIGN, {"Cart.html": CART.replace('<strong style="font-size:22px;letter-spacing:-.01em">Northwind</strong>', "")}, label="No brand mark")
        feed.send("artifact.changed", {"id": DESIGN, "version": made_version, "author": "agent", "paths": ["Cart.html"]})
        expect(page.locator(".af-cm-pin.changed[data-thread='t1']")).to_be_visible(timeout=10000)
        expect(page.locator(".af-cm-pin.changed[data-thread='t3']")).to_have_count(0)
        shot(page, f"comments-changed-{lang}-{SCHEME}")

        # C is the key for the mode; H leaves it.
        page.keyboard.press("h")
        expect(page.locator(".af-canvas.mode-view")).to_be_visible()
        page.locator(".af-canvas").focus()
        page.keyboard.press("c")
        expect(page.locator(".af-canvas.mode-comment")).to_be_visible()

        # A page takes comments over its one frame.
        page.goto(f"{BASE}/artifacts/{PAGE}?token=t&lang={lang}&scheme={SCHEME}")
        expect(page.frame_locator("iframe.af-page-frame").locator("h1")).to_be_visible(timeout=15000)
        page.get_by_role("button", name=words["page_comments"]).click()
        page.frame_locator("iframe.af-page-frame").locator("h1").click()
        write_comment(page, "Say what the trial includes.", button=words["post"])
        expect(page.locator(".af-page-wrap .af-cm-pin")).to_have_count(1, timeout=5000)
        page_anchor = threads(stub, PAGE)[0]["anchor"]
        assert page_anchor["address"].startswith("index.html#") and page_anchor["file"] == "index.html", page_anchor
        shot(page, f"comments-page-{lang}-{SCHEME}")
    finally:
        context.close()
        feed.close()
        stub.close()


def export(browser, lang: str, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    words = WORDS[lang]
    stub = ArtifactStub(shots.S1)
    stub.start(APP_ORIGIN)
    context = browser.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True)
    page = context.new_page()
    # The one refusal this run asks for (no browser to draw with) is a 503 the browser logs.
    watch(page, stub, errors, allow=("503",))
    route(page, stub)
    try:
        open_design(page, lang)
        # The button at the end of an artboard's strip downloads that artboard as a picture.
        strip = page.locator(".af-strip[data-board='Shipping.html']")
        strip.hover()
        with page.expect_download() as caught:
            strip.locator("[data-action='download']").click()
        assert caught.value.suggested_filename == "checkout-flow-shipping-v2.png", caught.value.suggested_filename
        assert stub.exports[-1] == {"format": "png", "scale": 2, "paths": ["Shipping.html"]}, stub.exports[-1]

        # The cart chosen by its name: "this artboard" is the cart.
        page.locator(".af-strip[data-board='Cart.html'] .af-strip-name").click()
        page.locator("[data-action='export']").click()
        menu = page.locator(".af-export")
        expect(menu).to_be_visible()
        shot(page, f"export-menu-{lang}-{SCHEME}")
        with page.expect_download() as caught:
            menu.locator("[data-export='png2']").click()
        download = caught.value
        assert download.suggested_filename == "checkout-flow-cart-v2.png", download.suggested_filename
        assert Path(download.path()).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        assert stub.exports[-1] == {"format": "png", "scale": 2, "paths": ["Cart.html"]}, stub.exports[-1]
        expect(menu.locator(".af-export-notes li")).to_have_count(1)
        shot(page, f"export-done-{lang}-{SCHEME}")

        with page.expect_download() as caught:
            menu.locator("[data-export='html']").click()
        assert caught.value.suggested_filename == "checkout-flow-cart-v2.html", caught.value.suggested_filename
        assert b"Your cart" in Path(caught.value.path()).read_bytes()

        # The whole canvas is one drawing of the page on screen, artboards and elements, in the theme
        # on screen: a picture, a PDF of one page its size, or an SVG. Never a paper size.
        menu.get_by_role("radio", name=words["whole"]).or_(menu.get_by_role("button", name=words["whole"])).first.click()
        expect(menu.locator("[data-export='pdf']")).to_have_count(1)
        expect(menu.locator("[data-export='pdf-a4'], [data-export='pdf-letter'], [data-export='html']")).to_have_count(0)
        with page.expect_download() as caught:
            menu.locator("[data-export='png1']").click()
        assert stub.exports[-1] == {"format": "png", "scale": 1, "whole_canvas": True, "page": "p1", "theme": SCHEME}, stub.exports[-1]
        assert caught.value.suggested_filename.endswith(".png")
        with page.expect_download() as caught:
            menu.locator("[data-export='pdf']").click()
        assert stub.exports[-1] == {"format": "pdf", "whole_canvas": True, "page": "p1", "theme": SCHEME}, stub.exports[-1]
        assert caught.value.suggested_filename == "checkout-flow-v2.pdf", caught.value.suggested_filename
        assert Path(caught.value.path()).read_bytes()[:5] == b"%PDF-"

        # No browser: said plainly, and HTML and ZIP still work.
        stub.export_refusal = (503, {"error": "no_browser", "detail": "this installation has no headless browser"})
        menu.get_by_role("radio", name=words["whole"]).or_(menu.get_by_role("button", name=words["whole"])).first.click()
        menu.locator("[data-export='png2']").click()
        expect(menu.locator(".af-export-status.failed")).to_contain_text(words["nobrowser"], timeout=5000)
        shot(page, f"export-nobrowser-{lang}-{SCHEME}")
        page.keyboard.press("Escape")
        page.locator("[data-action='export']").click()
        menu.get_by_role("radio", name=words["all"]).or_(menu.get_by_role("button", name=words["all"])).first.click()
        with page.expect_download() as caught:
            menu.locator("[data-export='zip']").click()
        assert caught.value.suggested_filename == "checkout-flow-v2.zip", caught.value.suggested_filename
        assert Path(caught.value.path()).read_bytes()[:2] == b"PK"
    finally:
        context.close()
        stub.close()


def play(browser, lang: str, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    words = WORDS[lang]
    stub = ArtifactStub(shots.S1)
    stub.start(APP_ORIGIN)
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    # A link out of the artifact opens a tab; nothing leaves the machine for it.
    context.route("https://example.org/**", lambda outside: outside.fulfill(status=200, content_type="text/html", body="<p>help</p>"))
    page = context.new_page()
    watch(page, stub, errors)
    route(page, stub)
    try:
        open_design(page, lang)
        # Focused, with the hand: the link to the cart moves there, Back returns.
        page.locator(".af-canvas").focus()
        page.keyboard.press("h")
        page.locator(".af-board[data-board='Done.html'] .af-board-shield").dblclick()
        stage = page.locator(".af-stage.focus")
        expect(stage.locator(".af-stage-name")).to_have_text("Done", timeout=5000)
        # The page follows links once the app has told it it is in Play.
        expect(page.frame_locator(".af-stage-frame").locator("html[data-dae-mode='play'] #again")).to_be_visible(timeout=10000)
        press(page, ".af-stage-frame", "#again")
        expect(stage.locator(".af-stage-name")).to_have_text("Cart", timeout=5000)
        expect(page.frame_locator(".af-stage-frame").locator("h1")).to_have_text("Your cart", timeout=10000)
        shot(page, f"play-back-{lang}-{SCHEME}")
        stage.get_by_role("button", name=words["back"], exact=True).click()
        expect(stage.locator(".af-stage-name")).to_have_text("Done", timeout=5000)
        expect(stage.locator(".af-stage-back")).to_have_count(0)

        # A link out of the artifact: a new tab.
        expect(page.frame_locator(".af-stage-frame").locator("html[data-dae-mode='play'] #help")).to_be_visible(timeout=10000)
        with page.expect_popup() as caught:
            press(page, ".af-stage-frame", "#help")
        assert caught.value.url.startswith("https://example.org/help"), caught.value.url
        caught.value.close()
        expect(stage.locator(".af-stage-name")).to_have_text("Done")

        # Present: the same, with the counter moving to the cart and back.
        # The key goes to the stage, not to the page in its frame the link was pressed in.
        stage.focus()
        page.keyboard.press("Escape")
        expect(page.locator(".af-stage")).to_have_count(0)
        page.locator(".af-canvas").focus()
        page.keyboard.press("Control+Enter")
        present = page.locator("body > .af-stage.present")
        expect(present).to_be_visible(timeout=5000)
        expect(present.locator(".af-stage-count")).to_contain_text("4")
        expect(page.frame_locator(".af-stage.present .af-stage-frame").locator("html[data-dae-mode='play'] #again")).to_be_visible(timeout=10000)
        press(page, ".af-stage.present .af-stage-frame", "#again")
        expect(page.frame_locator(".af-stage.present .af-stage-frame").locator("h1")).to_have_text("Your cart", timeout=10000)
        expect(present.locator(".af-stage-count")).to_contain_text("1")
        shot(page, f"play-present-{lang}-{SCHEME}")
        present.locator(".af-stage-back").click()
        expect(present.locator(".af-stage-count")).to_contain_text("4", timeout=5000)
        present.focus()
        page.keyboard.press("Escape")
    finally:
        context.close()
        stub.close()


def view_context(browser, lang: str, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    words = WORDS[lang]
    stub = ArtifactStub(shots.S1)
    stub.start(APP_ORIGIN)
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    watch(page, stub, errors)
    route(page, stub)
    try:
        page.goto(f"{BASE}/agents/{shots.S1}?panel=artifacts&artifact={DESIGN}&token=t&lang={lang}&scheme={SCHEME}")
        expect(page.locator(".af-pane .af-canvas")).to_be_visible(timeout=15000)
        expect(page.frame_locator(f".af-pane {CART_FRAME}").locator("h1")).to_have_text("Your cart", timeout=15000)
        page.locator(".af-pane .cv-toolbar [data-tool='select']").click()
        press(page, f".af-pane {CART_FRAME}", "h1")
        chip = page.locator(".composer .af-context-chip")
        expect(chip).to_have_text(words["context"], timeout=5000)
        shot(page, f"context-chip-{lang}-{SCHEME}")

        # A message carries what is chosen.
        page.locator(".composer .composer-field").fill("Make this red")
        page.locator(".composer [data-action=send]").click()
        page.wait_for_function("() => !document.querySelector('.composer .composer-field').value")
        assert stub.sent, "nothing was sent"
        sent = stub.sent[-1][1]
        viewed = sent.get("artifact_context")
        assert viewed, sent
        assert viewed["artifact_id"] == DESIGN and viewed["version"] == 2 and viewed["mode"] == "canvas", viewed
        assert viewed["selected"] == [H1_ADDRESS], viewed
        assert viewed["selection"] == [{"id": H1_ADDRESS, "kind": "element", "label": "Your cart"}], viewed
        assert viewed["dirty"] is False and viewed["edits"] == 0 and "Cart.html" in viewed["visible"], viewed
        assert set(viewed) <= {"artifact_id", "version", "mode", "page", "visible", "selected", "selection", "words", "dirty", "edits", "errored", "first_error"}, viewed

        # Pressed, the chip leaves the context off the next message only.
        chip.click()
        expect(chip).to_have_attribute("data-context", "dropped")
        page.locator(".composer .composer-field").fill("Unrelated question")
        page.locator(".composer [data-action=send]").click()
        page.wait_for_function("() => !document.querySelector('.composer .composer-field').value")
        assert len(stub.sent) == 2 and "artifact_context" not in stub.sent[-1][1], stub.sent[-1]
        expect(chip).to_have_attribute("data-context", "on")
        page.locator(".composer .composer-field").fill("Back to the heading")
        page.locator(".composer [data-action=send]").click()
        page.wait_for_function("() => !document.querySelector('.composer .composer-field').value")
        assert len(stub.sent) == 3 and stub.sent[-1][1].get("artifact_context", {}).get("selected") == [H1_ADDRESS], stub.sent[-1]
    finally:
        context.close()
        stub.close()


def phone_shots(browser, lang: str, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    """The comment box, a thread and the export menu on a phone: pictures, and no page errors."""
    words = WORDS[lang]
    stub = ArtifactStub(shots.S1)
    stub.start(APP_ORIGIN)
    context = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True, device_scale_factor=2)
    page = context.new_page()
    watch(page, stub, errors)
    route(page, stub)
    try:
        page.goto(f"{BASE}/artifacts/{PAGE}?token=t&lang={lang}&scheme={SCHEME}")
        expect(page.frame_locator("iframe.af-page-frame").locator("h1")).to_be_visible(timeout=15000)
        page.get_by_role("button", name=words["page_comments"]).click()
        page.frame_locator("iframe.af-page-frame").locator("h1").tap()
        expect(page.locator(".af-cm-new")).to_be_visible(timeout=5000)
        page.locator(".af-cm-new .af-cm-field").fill("Shorter on a phone, please.")
        shot(page, f"comments-phone-new-{lang}-{SCHEME}")
        page.locator(".af-cm-new").get_by_role("button", name=words["post"]).click()
        expect(page.locator(".af-cm-pin")).to_have_count(1, timeout=5000)
        page.locator(".af-cm-pin").click()
        expect(page.locator(".af-cm-thread")).to_be_visible()
        shot(page, f"comments-phone-thread-{lang}-{SCHEME}")
        page.keyboard.press("Escape")
        page.locator("[data-action='export']").click()
        expect(page.locator(".af-export").first).to_be_visible()
        shot(page, f"export-phone-{lang}-{SCHEME}")
        wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        assert wide <= 0, f"the page scrolls sideways by {wide}px"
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
            comments(browser, lang, errors)
            export(browser, lang, errors)
            play(browser, lang, errors)
            view_context(browser, lang, errors)
            phone_shots(browser, lang, errors)
        browser.close()
    assert not errors, errors
    return shots.UNHANDLED.report()


if __name__ == "__main__":
    raise SystemExit(run())
