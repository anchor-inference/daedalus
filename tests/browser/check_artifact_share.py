"""A link to an artifact, in a browser against the stub: made, opened by a stranger, turned off.

What it holds the app to. The Share button of a design and of a page opens a popover that makes the
link, shows it as a whole address of this origin, copies it, lets it follow the latest version or
stay on the one on screen, and turns it off. A shared artifact says so in its header and in the
list. The address opens in a browser that has nothing of the app's: no token, and not one request to
``/api/``. There a page fills the window in a sandboxed frame; a design is its canvas, with its
artboards live, its elements drawn, its pages, the zoom, an artboard opened alone and Present, and
with nothing to edit, comment on or ask. A link pinned to a version keeps showing that version after
a newer one is written, and one that follows shows the newer. A link turned off says so calmly to
whoever opens it, and a link made again has another address. On a phone the shared canvas fits the
screen. With SHOTS set, the pictures go there.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from playwright.sync_api import BrowserContext, Page, expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import screenshots as shots  # noqa: E402
from api_stub import expect_app  # noqa: E402
from artifacts_stub import DONE, ArtifactStub  # noqa: E402

BASE = shots.BASE
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
SHOTS = os.environ.get("SHOTS")
SCHEME = os.environ.get("SCHEME", "dark")
APP_ORIGIN = BASE.split("/app")[0]
PAGE = ArtifactStub.PAGE
DESIGN = ArtifactStub.DESIGN
SANDBOX = "allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox"

WORDS = {
    "en": {"gone": "This link does not exist or has been turned off.", "archive": "Archive", "locale": "en-US"},
    "ru": {"gone": "Такой ссылки нет или её отключили.", "archive": "Archive", "locale": "ru-RU"},
}


def shot(page: Page, name: str) -> None:
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{name}.png", animations="disabled")


def watch(page: Page, errors: list[str], allow: tuple[str, ...] = ()) -> None:
    """Errors of the page itself; what a framed artifact says on its console is the artifact's."""
    page.on("pageerror", lambda error: errors.append(f"pageerror: {error}"))

    def console(message) -> None:  # type: ignore[no-untyped-def]
        if message.type != "error":
            return
        where = (message.location or {}).get("url", "")
        if "/share/" in where and "/a/" in where:
            return
        if not where.startswith(APP_ORIGIN) or any(word in message.text for word in allow):
            return
        errors.append(f"console: {message.text} ({where})")

    page.on("console", console)


def route(page: Page, stub: ArtifactStub) -> None:
    def answer(request_route) -> None:  # type: ignore[no-untyped-def]
        if stub.handle(request_route):
            return
        shots.stub(request_route)

    page.route("**/api/**", answer)


def stranger(browser, stub: ArtifactStub, asked: list[str], locale: str, *, phone: bool = False, scheme: str = "dark") -> BrowserContext:  # type: ignore[no-untyped-def]
    """A browser with nothing of the app's: the stub answers ``/share/``, and every request to
    ``/api/`` is written down and refused, because the page behind a link must make none. The page
    speaks the visitor's language, which it has only from the browser."""
    size = {"width": 390, "height": 844} if phone else {"width": 1440, "height": 900}
    context = browser.new_context(viewport=size, color_scheme=scheme, locale=locale, **({"is_mobile": True, "has_touch": True, "device_scale_factor": 2} if phone else {}))

    def refuse(request_route) -> None:  # type: ignore[no-untyped-def]
        asked.append(request_route.request.url)
        request_route.fulfill(status=401, content_type="application/json", body='{"detail":"unauthorized"}')

    context.route("**/api/**", refuse)
    context.route("**/share/**", lambda request_route: stub.handle(request_route) or request_route.abort())
    return context


def share(page: Page) -> tuple[str, str]:
    """Make the link from the open popover; the address shown and the token in it."""
    popover = page.locator(".af-share .af-share-body")
    expect(popover).to_have_attribute("data-share-state", "off", timeout=5000)
    popover.locator("[data-action='share-create']").click()
    expect(popover).to_have_attribute("data-share-state", "on", timeout=5000)
    address = popover.locator(".af-share-url").input_value()
    assert address.startswith(f"{APP_ORIGIN}/share/") and address.endswith("/"), address
    return address, address.rstrip("/").rsplit("/", 1)[-1]


def desktop(browser, lang: str, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    words = WORDS[lang]
    stub = ArtifactStub(shots.S1)
    stub.start(APP_ORIGIN)
    context = browser.new_context(viewport={"width": 1440, "height": 900}, permissions=["clipboard-read", "clipboard-write"])
    page = context.new_page()
    watch(page, errors)
    route(page, stub)
    asked: list[str] = []
    try:
        # A design: not shared yet, and the button in the canvas's top row says so.
        page.goto(f"{BASE}/artifacts/{DESIGN}?token=t&lang={lang}&scheme={SCHEME}")
        expect(page.locator(".af-board.live iframe")).to_have_count(4, timeout=15000)
        button = page.locator(".cv-top [data-action='share']")
        expect(button).to_have_attribute("data-shared", "false")
        assert page.locator(".af-shared-mark").count() == 0
        button.click()
        address, token = share(page)
        popover = page.locator(".af-share .af-share-body")
        shot(page, f"share-popover-{lang}-{SCHEME}")
        assert stub.shares[DESIGN] == {"token": token, "version": None}, stub.shares
        # Copied whole, as it is shown.
        popover.locator("[data-action='share-copy']").click()
        page.wait_for_function("async (want) => (await navigator.clipboard.readText()) === want", arg=address, timeout=5000)
        # The header and the button say the artifact is shared.
        expect(button).to_have_attribute("data-shared", "true")
        expect(page.locator(".af-shared-mark")).to_be_visible()

        # A stranger opens the address: the canvas, and nothing to edit it with.
        outside = stranger(browser, stub, asked, words["locale"])
        guest = outside.new_page()
        watch(guest, errors)
        guest.goto(address)
        view = guest.locator(".sh-view[data-share='design']")
        expect(view).to_be_visible(timeout=15000)
        expect(guest).to_have_title("Checkout flow")
        expect(view.locator(".af-board.live iframe")).to_have_count(4, timeout=15000)
        frame = view.locator("[data-board='Cart.html'] iframe")
        assert (frame.get_attribute("src") or "").startswith(f"{APP_ORIGIN}/share/{token}/a/Cart.html"), frame.get_attribute("src")
        assert frame.get_attribute("sandbox") == SANDBOX, frame.get_attribute("sandbox")
        expect(guest.frame_locator("[data-board='Cart.html'] iframe").locator("h1")).to_have_text("Your cart", timeout=10000)
        expect(view.locator("[data-el='t1']")).to_have_text("Checkout, desktop and phone")
        expect(view.locator("[data-el='n1'][data-type='sticky']")).to_be_visible()
        for gone in (".cv-toolbar", "[data-action='share']", "[data-action='export']", "[data-action='panel']", "[data-split='comments']", ".af-ed", ".af-cm-pin", ".af-title", "[data-action='versions']", ".af-save"):
            assert guest.locator(gone).count() == 0, f"the shared view shows {gone}"
        shot(guest, f"share-design-{lang}-{SCHEME}")
        # The zoom, the pages, an artboard alone and Present all work.
        canvas = view.locator(".af-canvas")
        zoom = int(view.locator(".cv-zoom").inner_text().strip().rstrip("%"))
        canvas.focus()
        guest.keyboard.press("=")
        assert int(view.locator(".cv-zoom").inner_text().strip().rstrip("%")) > zoom
        guest.keyboard.press("Shift+Digit1")
        strip = view.locator(".af-strip[data-board='Shipping.html']")
        strip.hover()
        strip.locator("[data-action='focus']").click()
        expect(guest.locator(".af-stage.focus .af-stage-name")).to_have_text("Shipping")
        guest.keyboard.press("Escape")
        expect(guest.locator(".af-stage")).to_have_count(0)
        assert view.locator(".af-strip [data-action='download']").count() == 0, "a stranger is offered a download the host would refuse"
        view.locator(".cv-top [data-split='play'] .iconbtn").first.click()
        show = guest.locator("body > .af-stage.present")
        expect(show).to_be_visible()
        expect(show.frame_locator("iframe").locator("h1")).to_have_text("Your cart", timeout=10000)
        guest.keyboard.press("Escape")
        expect(show).to_have_count(0)
        pages = view.locator(".cv-top [data-action='pages']")
        pages.click()
        guest.get_by_role("menuitem", name=words["archive"]).click()
        expect(view.locator(".af-board")).to_have_count(1)
        # A press and a drag move the view and change nothing: there is nothing to write to.
        assert guest.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 0, "the shared view scrolls sideways at 1440"
        assert not asked, f"the shared page asked the app's API: {asked}"

        # The link follows the latest version: a new one shows to whoever opens it next.
        made = stub.commit(DESIGN, {"Done.html": DONE.replace("Thank you, Alex", "Thanks again, Alex")})
        guest.goto(address)
        expect(guest.frame_locator("[data-board='Done.html'] iframe").locator("h1")).to_have_text("Thanks again, Alex", timeout=15000)
        # Pinned to the version on screen, it stays there whatever is written after.
        page.reload()
        expect(page.locator(".af-board.live iframe")).to_have_count(4, timeout=15000)
        page.locator(".cv-top [data-action='share']").click()
        popover = page.locator(".af-share .af-share-body")
        expect(popover).to_have_attribute("data-share-state", "on", timeout=5000)
        assert popover.locator(".af-share-url").input_value() == address, "the link's address changed between visits"
        popover.locator(".segmented button").nth(1).click()
        for _ in range(50):
            if stub.shares[DESIGN]["version"] == made:
                break
            page.wait_for_timeout(100)
        assert stub.shares[DESIGN] == {"token": token, "version": made}, stub.shares
        stub.commit(DESIGN, {"Done.html": DONE.replace("Thank you, Alex", "A third wording")})
        guest.goto(address)
        expect(guest.frame_locator("[data-board='Done.html'] iframe").locator("h1")).to_have_text("Thanks again, Alex", timeout=15000)

        # Turned off: the address says so to whoever opens it, and the artifact is no longer marked.
        popover.locator("[data-action='share-revoke']").click()
        expect(popover).to_have_attribute("data-share-state", "off", timeout=5000)
        assert DESIGN not in stub.shares
        expect(page.locator(".cv-top [data-action='share']")).to_have_attribute("data-shared", "false")
        late = outside.new_page()
        answer = late.goto(address)
        assert answer is not None and answer.status == 404, answer and answer.status
        assert late.locator("#root").count() == 0 and "turned off" in late.locator("body").inner_text(), "a dead link served the viewer"
        late.close()
        # Made again, the link is another address; the old one stays dead.
        again, _ = share(page)
        assert again != address, "a link turned off came back under its old address"
        page.keyboard.press("Escape")
        # Turned off between the page and what it draws from, the page itself says so, in the
        # visitor's language. The 404 it was told is the one error its console holds.
        gone_errors: list[str] = []
        late = outside.new_page()
        watch(late, gone_errors)
        late.route("**/share/*/meta", lambda request_route: request_route.fulfill(status=404, content_type="text/plain", body="this link does not exist or has been turned off"))
        late.goto(again)
        note = late.locator(".sh-note[data-share='gone']")
        expect(note).to_be_visible(timeout=15000)
        expect(note).to_contain_text(words["gone"])
        shot(late, f"share-gone-{lang}-{SCHEME}")
        errors.extend(line for line in gone_errors if "404" not in line)
        late.close()

        # A page: the same button in the header; the stranger sees the page filling the window.
        page.goto(f"{BASE}/artifacts/{PAGE}?token=t&lang={lang}&scheme={SCHEME}")
        expect(page.frame_locator("iframe.af-page-frame").locator("h1")).to_be_visible(timeout=15000)
        page.locator(".af-viewer [data-action='share']").click()
        page_address, page_token = share(page)
        page.keyboard.press("Escape")
        reader = outside.new_page()
        watch(reader, errors)
        reader.goto(page_address)
        whole = reader.locator("iframe.sh-page[data-share='page']")
        expect(whole).to_be_visible(timeout=15000)
        assert whole.get_attribute("sandbox") == SANDBOX and (whole.get_attribute("src") or "").startswith(f"{APP_ORIGIN}/share/{page_token}/a/index.html"), whole.get_attribute("src")
        expect(reader.frame_locator("iframe.sh-page").locator("h1")).to_have_text("Simple, honest pricing", timeout=10000)
        box = whole.bounding_box()
        assert box and box["width"] >= 1439 and box["height"] >= 899, box
        shot(reader, f"share-page-{lang}-{SCHEME}")
        assert not asked, f"the shared page asked the app's API: {asked}"

        # The list marks what is shared.
        page.goto(f"{BASE}/artifacts?session={shots.S1}&token=t&lang={lang}&scheme={SCHEME}")
        rows = page.locator(".list-row-wrap[data-artifact]")
        expect(rows).to_have_count(2, timeout=15000)
        expect(page.locator(f".list-row-wrap[data-artifact='{PAGE}'] .af-glyph-link[data-shared]")).to_be_visible()
        expect(page.locator(f".list-row-wrap[data-artifact='{DESIGN}'] .af-glyph-link[data-shared]")).to_be_visible()
        shot(page, f"share-list-{lang}-{SCHEME}")
        outside.close()
    finally:
        context.close()
        stub.close()


def phone(browser, lang: str, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    """The shared canvas on a phone, in the light theme the visitor's system asks for."""
    stub = ArtifactStub(shots.S1, board=True)
    stub.start(APP_ORIGIN)
    asked: list[str] = []
    try:
        for id_ in (DESIGN, ArtifactStub.BOARD):
            status, link, _mime = stub.answer("POST", f"{APP_ORIGIN}/api/artifacts/{id_}/share", {})[:3]
            assert status == 200, link
            outside = stranger(browser, stub, asked, WORDS[lang]["locale"], phone=True, scheme="light")
            guest = outside.new_page()
            watch(guest, errors)
            guest.goto(f"{APP_ORIGIN}{link['url_path']}")
            view = guest.locator(".sh-view[data-share='design']")
            expect(view).to_be_visible(timeout=15000)
            assert guest.evaluate("document.documentElement.dataset.scheme") == "light"
            if id_ == DESIGN:
                expect(view.locator(".af-board")).to_have_count(4, timeout=15000)
            else:
                expect(view.locator(".af-world [data-el][data-type]")).not_to_have_count(0, timeout=15000)
                # The picture of the board comes through the link's own address.
                guest.wait_for_function("() => { const picture = document.querySelector(\"[data-el='pic'] img\"); return picture && picture.naturalWidth > 0; }", timeout=10000)
            assert guest.locator(".cv-toolbar").count() == 0
            assert guest.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 0, "the shared view scrolls sideways at 390"
            shot(guest, f"share-phone-{'design' if id_ == DESIGN else 'board'}-{lang}")
            outside.close()
        assert not asked, f"the shared page asked the app's API: {asked}"
    finally:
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
