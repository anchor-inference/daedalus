"""Every right-click menu goes away the ways a reader expects: a left click or a tap anywhere outside it,
Escape, a scroll, the window losing the focus, and another menu opening.

The left click is pressed twice for each kind of menu: once elsewhere on the screen, and once inside
the very thing that was right-clicked (the message, the row, the file) away from the menu. The second
is the one that failed: the menu spared every press inside what it was opened over, as if that were
the button that opens it, so a menu over a long answer stayed through every click but a scroll.

    cd miniapp && npm run build
    python3 tests/browser/serve_app.py 8183 /tmp/app-root &
    APP_URL=http://127.0.0.1:8183/app python3 tests/browser/check_context_menu_close.py

Exit status is the number of checks that failed.
"""
from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path

from playwright.sync_api import Locator, Page, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from api_stub import DEFAULT_APP  # noqa: E402
from screenshots import S1, S2, stub  # noqa: E402

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
MENU = ".context-menu"

failures = 0


def check(ok: bool, what: str) -> None:
    global failures
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        failures += 1


def gone(page: Page) -> bool:
    """Whether no context menu is drawn, given the moment a closing menu takes to leave."""
    try:
        page.wait_for_function("() => !document.querySelector('.context-menu')", timeout=2000)
        return True
    except Exception:  # noqa: BLE001 — a timeout is the answer, not an error
        return False


def free_point(page: Page, inside: dict | None = None) -> tuple[float, float] | None:
    """A point outside the open menu: inside ``inside`` (a box) when given, else anywhere on the screen,
    where the element under it belongs to the page and not to the menu."""
    return page.evaluate("""inside => {
      const menu = document.querySelector('.context-menu').getBoundingClientRect();
      const box = inside ?? { x: 0, y: 0, width: innerWidth, height: innerHeight };
      for (let fy = 0.15; fy < 1; fy += 0.1) for (let fx = 0.1; fx < 1; fx += 0.1) {
        const x = box.x + box.width * fx, y = box.y + box.height * fy;
        if (x < 4 || y < 4 || x > innerWidth - 4 || y > innerHeight - 4) continue;
        if (x >= menu.left - 8 && x <= menu.right + 8 && y >= menu.top - 8 && y <= menu.bottom + 8) continue;
        const under = document.elementFromPoint(x, y);
        // A link or a button would do something of its own; text is what a reader clicks to dismiss.
        if (!under || under.closest('.menu, a, button, input, textarea, [contenteditable], [role=button], iframe')) continue;
        return [x, y];
      }
      return null;
    }""", inside)


def open_menu(page: Page, target: Locator) -> bool:
    target.scroll_into_view_if_needed()
    target.click(button="right")
    try:
        page.wait_for_selector(MENU, timeout=3000)
        return True
    except Exception:  # noqa: BLE001
        return False


def closes_on_click(page: Page, name: str, target: Callable[[], Locator], reload: Callable[[], None]) -> None:
    """Opens ``target``'s menu twice: closed by a click inside the target, then by one elsewhere."""
    for where in ("inside what was right-clicked", "elsewhere on the screen"):
        reload()
        owner = target()
        if not open_menu(page, owner):
            check(False, f"{name}: the right click opens a menu")
            return
        point = free_point(page, owner.bounding_box() if where.startswith("inside") else None)
        if point is None:
            check(False, f"{name}: a free point {where} to click on")
            continue
        page.mouse.click(*point)
        check(gone(page), f"{name}: a left click {where} closes the menu")


def run() -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=CHROMIUM)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        page.route("**/api/**", stub)

        def chat(panel: str = "") -> Callable[[], None]:
            def go() -> None:
                page.goto(f"{BASE}/agents/{S1}?token=t&lang=en{'&panel=' + panel if panel else ''}")
                page.wait_for_selector(".answer", timeout=15000)
            return go

        kinds: list[tuple[str, Callable[[], Locator], Callable[[], None]]] = [
            ("a chat in the left column", lambda: page.locator(f".sidebar .sb-chat[data-session='{S2}']"), chat()),
            ("a pinned page in the left column", lambda: page.locator(".sb-pinned-nav a.sb-nav[data-nav]").nth(1), chat()),
            ("an answer", lambda: page.locator(".answer").first, chat()),
            ("the operator's message", lambda: page.locator(".msg.user").first, chat()),
            ("a file in the files pane", lambda: page.locator(".explorer [data-path='NOTES.md']"), chat("files")),
            ("a task card on the chat's board", lambda: page.locator(".task-card-wrap").first, chat("board")),
        ]
        for name, target, reload in kinds:
            closes_on_click(page, name, target, reload)

        # A selection in the composer: the editing menu, which is hung from the field that has the focus.
        chat()()
        field = page.locator(".composer-field").first
        field.fill("A draft with a selection")
        field.evaluate("""el => { el.focus(); const text = el.querySelector('[data-line]').firstChild; const range = document.createRange(); range.setStart(text, 2); range.setEnd(text, 7);
          getSelection().removeAllRanges(); getSelection().addRange(range); const r = el.getBoundingClientRect(); el.dispatchEvent(new MouseEvent('contextmenu', { bubbles:true, cancelable:true, clientX:r.left + 60, clientY:r.top + 10 })); }""")
        page.wait_for_selector(MENU)
        point = free_point(page)
        check(point is not None, "the composer: a free point to click on")
        if point:
            page.mouse.click(*point)
            check(gone(page), "the composer's editing menu: a left click elsewhere closes it")

        answer = lambda: page.locator(".answer").first  # noqa: E731
        chat()()
        open_menu(page, answer())
        page.keyboard.press("Escape")
        check(gone(page), "Escape closes the menu")

        open_menu(page, answer())
        page.mouse.move(700, 300)
        page.mouse.wheel(0, 240)
        check(gone(page), "a scroll of the page under it closes the menu")

        open_menu(page, answer())
        page.evaluate("() => window.dispatchEvent(new Event('blur'))")
        check(gone(page), "the window losing the focus closes the menu (a click into a frame or another program)")

        open_menu(page, answer())
        page.locator(".chat button[aria-label='Session actions']").first.click()
        page.wait_for_selector(".menu[role=menu]:not(.context-menu)", timeout=3000)
        check(gone(page) and page.locator(".menu[role=menu]").count() == 1, "opening another menu closes the right-click one and leaves only the new one")
        page.keyboard.press("Escape")

        # A second right click elsewhere is one menu at the new point, not two.
        open_menu(page, answer())
        first = page.locator(MENU).bounding_box()
        open_menu(page, page.locator(f".sidebar .sb-chat[data-session='{S2}']"))
        second = page.locator(MENU).bounding_box()
        check(page.locator(MENU).count() == 1 and first is not None and second is not None and first["x"] != second["x"],
              "a right click on something else moves the one menu there")
        page.keyboard.press("Escape")
        page.close()

        # A tap: a touch screen beside a mouse, the menu opened with the mouse and dismissed with a finger.
        touch = browser.new_context(viewport={"width": 1440, "height": 900}, has_touch=True)
        page = touch.new_page()
        page.route("**/api/**", stub)
        chat()()
        open_menu(page, answer())
        point = free_point(page, answer().bounding_box())
        check(point is not None, "a tap: a free point inside the answer")
        if point:
            page.touchscreen.tap(*point)
            check(gone(page), "a tap inside the answer, away from the menu, closes it")
        touch.close()
        browser.close()


if __name__ == "__main__":
    run()
    print(f"{failures} failed")
    sys.exit(failures)
