"""Drag chats from the sidebar into the split view with real pointer events, and refuse what does not behave.

The grid's rules have a unit test (miniapp/src/splitgrid.test.ts); this is the part that only exists in
a browser: a row picked up with the mouse draws the snap preview over the conversation, the preview has
the size the dropped chat then really takes, a helper's row from the sidebar lands as its own live pane,
the middle of a pane replaces its chat, one side panel stands beside the whole grid and follows the
focus, the gutters drag, a pane maximises and closes, the arrangement survives a reload, a chat the host
no longer has closes its pane, two panes stream at once, and a phone or a narrow window draws only the
focused chat.

    cd miniapp && npm run build
    mkdir -p /tmp/app-root && ln -s "$PWD/miniapp/dist" /tmp/app-root/app
    python3 tests/browser/serve_app.py 8163 /tmp/app-root &
    APP_URL=http://127.0.0.1:8163/app python3 tests/browser/check_split_grid.py

Exit 0 when every step holds. ``SHOTS=<dir>`` keeps a picture of the preview and of the grid, in English
and Russian, dark and light.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from api_stub import DEFAULT_APP, expect_app  # noqa: E402
from screenshots import P1, S1, S2, S3, S4, S6, S12, UNHANDLED, stub  # noqa: E402

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
SHOTS = Path(os.environ["SHOTS"]) if os.environ.get("SHOTS") else None
GONE = "0ff0ff0ff0ff"
# A pixel or two of rounding between the preview's percentages and the panes' calc() is the same place.
SLACK = 3


def open_page(context, route: str, lang: str = "en", scheme: str = "dark") -> Page:  # type: ignore[no-untyped-def]
    page = context.new_page()
    # A step that cannot find its element says so in seconds rather than after Playwright's half minute.
    page.set_default_timeout(15000)
    page.route("**/api/**", stub)
    page.goto(f"{BASE}/{route}{'&' if '?' in route else '?'}token=t&scheme={scheme}&lang={lang}")
    page.wait_for_selector(".split-cell .chat-scroll .timeline", timeout=15000)
    page.wait_for_timeout(500)
    return page


def stored(layout: dict) -> str:
    """An init script that puts a grid in the window's own storage before the app reads it."""
    return f"try {{ sessionStorage.setItem('daedalus.split', {json.dumps(json.dumps(layout))}); }} catch (e) {{}}"


def cells(page: Page) -> list[tuple[str, int, int, int, int]]:
    return [tuple(c) for c in page.evaluate("""() => [...document.querySelectorAll('.split-cell:not([hidden])')].map(c => {
        const r = c.getBoundingClientRect();
        return [c.dataset.pane, Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)];
    })""")]


def rect_of(page: Page, selector: str) -> tuple[int, int, int, int] | None:
    box = page.locator(selector).first.bounding_box() if page.locator(selector).count() else None
    return (round(box["x"]), round(box["y"]), round(box["width"]), round(box["height"])) if box else None


def near(a: tuple[int, ...] | None, b: tuple[int, ...] | None) -> bool:
    return a is not None and b is not None and all(abs(x - y) <= SLACK for x, y in zip(a, b, strict=True))


def focused(page: Page) -> str | None:
    el = page.locator(".split-cell.focused")
    return el.get_attribute("data-pane") if el.count() else None


def drag_to(page: Page, source: str, fx: float, fy: float, *, release: bool = True, shot: str | None = None) -> dict:
    """Press on `source`, move the mouse in steps to the point at shares (fx, fy) of the grid, and let go.

    Real mouse events: Chromium turns them into the HTML drag the rows start, as a hand would.
    Returns the zone and the preview's rectangle as they stood just before the release.
    """
    row = page.locator(source).first
    row.scroll_into_view_if_needed()
    box = row.bounding_box()
    grid = page.locator(".split-cells").bounding_box()
    assert box and grid, f"nothing to drag at {source}"
    x0, y0 = box["x"] + min(40, box["width"] / 2), box["y"] + box["height"] / 2
    x1, y1 = grid["x"] + grid["width"] * fx, grid["y"] + grid["height"] * fy
    page.mouse.move(x0, y0)
    page.mouse.down()
    for i in range(1, 13):
        page.mouse.move(x0 + (x1 - x0) * i / 12, y0 + (y1 - y0) * i / 12)
        page.wait_for_timeout(25)
    page.wait_for_timeout(250)
    seen = {
        "zone": page.locator(".split-drop").get_attribute("data-zone") if page.locator(".split-drop").count() else None,
        "preview": rect_of(page, ".split-drop-preview"),
        "what": page.locator(".split-drop-what").inner_text() if page.locator(".split-drop-what").count() else "",
    }
    if shot and SHOTS:
        page.screenshot(path=str(SHOTS / f"{shot}.png"))
    if release:
        page.mouse.up()
        page.wait_for_timeout(700)
    return seen


def reveal(page: Page, project: str) -> None:
    """Open a project's folder in the sidebar: the column folds every project but the focused chat's."""
    head = page.locator(f".sidebar [data-project='{project}'] > [data-project-head]")
    if head.get_attribute("aria-expanded") != "true":
        head.click()
        page.wait_for_timeout(300)


def grid_rect(page: Page) -> tuple[int, int, int, int]:
    return rect_of(page, ".split-cells")  # type: ignore[return-value]


def desktop(browser, lang: str = "en", scheme: str = "dark") -> list[str]:  # type: ignore[no-untyped-def]
    problems: list[str] = []
    tag = f"{lang}-{scheme}"
    context = browser.new_context(viewport={"width": 1600, "height": 900}, color_scheme=scheme)
    # The panel starts open, as it does for most operators: the preview must leave its column alone.
    context.add_init_script("try { localStorage.setItem('daedalus.session.panel', 'overview'); } catch (e) {}")
    page = open_page(context, f"agents/{S1}", lang, scheme)
    gx, gy, gw, gh = grid_rect(page)
    print(tag, "grid", (gx, gy, gw, gh), "panel", rect_of(page, ".split-panel > .panel"))
    if not page.locator(".split-panel > .panel").count():
        problems.append("a lone chat's panel is not in the grid's panel column")

    # 1. A chat row to the right edge: the right half, previewed at exactly the size it takes.
    seen = drag_to(page, f".sidebar [data-session='{S2}']", 0.97, 0.5, shot=f"split-preview-half-{tag}")
    print(tag, "right edge:", seen)
    if seen["zone"] != f"{S1}:right":
        problems.append(f"the right edge offered {seen['zone']!r}, not a split to the right")
    half = (gx + gw // 2, gy, gw // 2, gh)
    if not near(seen["preview"], half):
        problems.append(f"the right half was previewed at {seen['preview']}, not {half}")
    after = cells(page)
    print(tag, "after the first drop:", after)
    mine = next((c for c in after if c[0] == S2), None)
    if len(after) != 2 or not mine or not near(seen["preview"], mine[1:]):
        problems.append(f"the dropped chat stands at {mine}, not where the preview showed {seen['preview']}")
    if focused(page) != S2 or f"/agents/{S2}" not in page.url:
        problems.append(f"the dropped chat is not the focused one: focused={focused(page)} url={page.url}")

    # 2. The bottom band of the left pane: the lower half of the left column.
    seen = drag_to(page, f".sidebar [data-session='{S4}']", 0.25, 0.93)
    print(tag, "bottom band:", seen)
    if seen["zone"] != f"{S1}:bottom":
        problems.append(f"the bottom band offered {seen['zone']!r}")
    placed = next((c for c in cells(page) if c[0] == S4), None)
    if not placed or not near(seen["preview"], placed[1:]) or abs(placed[3] - gw // 2) > SLACK or abs(placed[4] - gh // 2) > SLACK:
        problems.append(f"the bottom band put the chat at {placed}, preview {seen['preview']}")

    # 3. A helper from the sidebar, to the right edge of the right column: thirds, and a live pane of its own.
    reveal(page, P1)
    page.locator(f".sidebar [data-session='{S1}'] .sb-fold").click()
    page.wait_for_selector(f".sidebar [data-subagent='{S12}']", timeout=5000)
    seen = drag_to(page, f".sidebar [data-subagent='{S12}']", 0.98, 0.5, shot=f"split-preview-third-{tag}")
    print(tag, "helper to the right edge:", seen)
    helper = next((c for c in cells(page) if c[0] == S12), None)
    if not helper or abs(helper[3] - gw / 3) > SLACK or not near(seen["preview"], helper[1:]):
        problems.append(f"the helper's third is {helper}, preview {seen['preview']}")
    if not page.locator(f".split-cell[data-pane='{S12}'] .chat-crumbs .leader-link").count():
        problems.append("the helper's pane is not its own conversation (no way back to its leader)")

    # 4. The middle of a pane replaces its chat, and says so.
    seen = drag_to(page, f".sidebar [data-session='{S6}']", 0.83, 0.5, shot=f"split-preview-replace-{tag}")
    print(tag, "middle:", seen)
    if seen["zone"] != f"{S12}:center" or not seen["what"]:
        problems.append(f"the middle of the helper's pane offered {seen['zone']!r} ({seen['what']!r})")
    ids = [c[0] for c in cells(page)]
    if S12 in ids or S6 not in ids or len(ids) != 4:
        problems.append(f"the replacement left {ids}")

    # 5. One side panel, beside the whole grid, and it follows the focus to another pane.
    page.locator(f".split-cell[data-pane='{S1}'] .chat-scroll").click(position={"x": 40, "y": 40})
    page.wait_for_timeout(500)
    panels = page.locator(".panel").count()
    print(tag, "focus on S1:", focused(page), page.url, "panels", panels)
    if focused(page) != S1 or f"/agents/{S1}" not in page.url:
        problems.append(f"a press in another pane did not move the focus there: {focused(page)} {page.url}")
    if panels != 1 or not page.locator(".split-panel > .panel").count():
        problems.append(f"{panels} panels are drawn, not one beside the grid")
    lit = page.locator(".split-cell .panel-switch.on")
    if lit.count() != 1 or not page.locator(".split-cell.focused .panel-switch.on").count():
        problems.append(f"{lit.count()} panes show the panel's switch on, not the focused one alone")
    if SHOTS:
        page.screenshot(path=str(SHOTS / f"split-grid-{tag}.png"))

    # 6. The column gutter drags, and the arrangement survives a reload.
    gutter = page.locator(".split-gutter.x").first
    g = gutter.bounding_box()
    assert g
    page.mouse.move(g["x"] + g["width"] / 2, g["y"] + 300)
    page.mouse.down()
    for i in range(1, 6):
        page.mouse.move(g["x"] + g["width"] / 2 + 20 * i, g["y"] + 300)
        page.wait_for_timeout(30)
    page.mouse.up()
    page.wait_for_timeout(400)
    before = sorted(cells(page))
    left = next(c for c in before if c[0] == S1)
    print(tag, "after the gutter:", before)
    if abs(left[3] - (gw // 3 + 100)) > 6:
        problems.append(f"the gutter moved the left column to {left[3]} px, not {gw // 3 + 100}")
    page.reload()
    page.wait_for_selector(".split-cell .chat-scroll .timeline", timeout=15000)
    page.wait_for_timeout(800)
    again = sorted(cells(page))
    print(tag, "after a reload:", again, focused(page))
    if [c[0] for c in again] != [c[0] for c in before] or not all(near(a[1:], b[1:]) for a, b in zip(again, before, strict=True)):
        problems.append(f"the reload drew {again}, not {before}")

    # 7. A pane's title is its handle: dropped on another pane's middle, the two trade places.
    seen = drag_to(page, f".split-cell[data-pane='{S4}'] .chat-identity", 0.83, 0.5)
    ids_at = {c[0]: c[1] for c in cells(page)}
    print(tag, "title to the middle:", seen, ids_at)
    if seen["zone"] != f"{S6}:center" or not ids_at.get(S4, 0) > ids_at.get(S6, 10**6):
        problems.append(f"moving a pane by its title did not trade places with {S6}: {ids_at}")

    # 8. Maximise, back to the grid, close.
    page.locator(f".split-cell[data-pane='{S1}'] .split-zoom").click()
    page.wait_for_timeout(400)
    shown = cells(page)
    print(tag, "maximised:", shown)
    if len(shown) != 1 or shown[0][0] != S1 or not near(shown[0][1:], grid_rect(page)):
        problems.append(f"maximising drew {shown}")
    page.locator(f".split-cell[data-pane='{S1}'] .split-zoom").click()
    page.wait_for_timeout(400)
    if len(cells(page)) != 4:
        problems.append(f"back to the grid drew {len(cells(page))} panes")
    page.locator(f".split-cell[data-pane='{S6}'] .split-close").click()
    page.wait_for_timeout(500)
    ids = [c[0] for c in cells(page)]
    print(tag, "after closing:", ids, focused(page))
    if S6 in ids or len(ids) != 3:
        problems.append(f"closing a pane left {ids}")
    context.close()
    return problems


def gone(browser) -> list[str]:  # type: ignore[no-untyped-def]
    """A pane whose chat the host no longer has closes on the reload that finds it gone."""
    problems: list[str] = []
    context = browser.new_context(viewport={"width": 1600, "height": 900}, color_scheme="dark")
    context.add_init_script(stored({"columns": [{"panes": [S1], "width": 0.5, "split": 0.5}, {"panes": [GONE, S2], "width": 0.5, "split": 0.5}], "focus": S1, "zoom": None}))
    page = context.new_page()
    page.route("**/api/**", stub)
    page.route(f"**/api/sessions/{GONE}**", lambda route: route.fulfill(status=404, content_type="application/json", body='{"detail": "Not Found"}'))
    page.goto(f"{BASE}/agents/{S1}?token=t&scheme=dark&lang=en")
    page.wait_for_selector(".split-cell .chat-scroll .timeline", timeout=15000)
    page.wait_for_timeout(1500)
    ids = [c[0] for c in cells(page)]
    print("gone:", ids)
    if GONE in ids or sorted(ids) != sorted([S1, S2]):
        problems.append(f"a chat the host does not have still holds a pane: {ids}")
    context.close()
    return problems


def narrow(browser) -> list[str]:  # type: ignore[no-untyped-def]
    """A phone and a window under the desktop width draw the focused chat only; the grid waits."""
    problems: list[str] = []
    grid = {"columns": [{"panes": [S1], "width": 0.5, "split": 0.5}, {"panes": [S2], "width": 0.5, "split": 0.5}], "focus": S1, "zoom": None}
    for width, height in ((390, 844), (900, 800)):
        context = browser.new_context(viewport={"width": width, "height": height}, color_scheme="dark", has_touch=width < 500)
        context.add_init_script(stored(grid))
        page = context.new_page()
        page.route("**/api/**", stub)
        page.goto(f"{BASE}/agents/{S1}?token=t&scheme=dark&lang=en")
        page.wait_for_selector(".chat-scroll .timeline", timeout=15000)
        page.wait_for_timeout(600)
        chats = page.locator(".chat").count()
        print(f"narrow {width}: split={page.locator('.split').count()} chats={chats}")
        if page.locator(".split").count() or chats != 1:
            problems.append(f"a {width}px window drew a grid ({chats} chats)")
        kept = page.evaluate("() => sessionStorage.getItem('daedalus.split')")
        if not kept or S2 not in kept:
            problems.append(f"a {width}px window forgot the grid it does not draw")
        context.close()
    return problems


class Streams:
    """Each session's stream, held open: a delta every 40 ms whose words name the session."""

    def __init__(self) -> None:
        streams = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *args: object) -> None:
                return

            def do_GET(self) -> None:  # noqa: N802
                sid = self.path.rsplit("/", 1)[-1].split("?")[0]
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                try:
                    self.wfile.write(f'event: message_start\ndata: {{"run_id": "live-{sid}"}}\n\n'.encode())
                    self.wfile.flush()
                    n = 0
                    while not streams.done.is_set() and n < 2000:
                        frame = json.dumps({"delta": {"type": "text_delta", "text": f"{sid[:4]}-{n} "}})
                        self.wfile.write(f"event: content_block_delta\ndata: {frame}\n\n".encode())
                        self.wfile.flush()
                        n += 1
                        time.sleep(0.04)
                except (BrokenPipeError, ConnectionResetError):
                    return

        self.done = threading.Event()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.done.set()
        self.server.shutdown()


def streaming(browser) -> list[str]:  # type: ignore[no-untyped-def]
    """Two panes stream at once, each its own run's words, neither waiting for the other."""
    problems: list[str] = []
    streams = Streams()
    # Both chats running as the host reads them: the bakery chat with its run, and its helper link-check.
    # A chat the host calls idle drops its streamed words at the next read, whatever the stream says.
    stub.running = True  # type: ignore[attr-defined]
    context = browser.new_context(viewport={"width": 1600, "height": 900}, color_scheme="dark")
    context.add_init_script(stored({"columns": [{"panes": [S1], "width": 0.5, "split": 0.5}, {"panes": [S12], "width": 0.5, "split": 0.5}], "focus": S1, "zoom": None}))
    page = context.new_page()
    page.route("**/api/**", stub)
    def to_stream(sid: str):  # type: ignore[no-untyped-def]
        # A handler of its own per session: Playwright passes the request as a second argument, which
        # would take the place of a default argument carrying the id.
        return lambda route: route.continue_(url=f"http://127.0.0.1:{streams.port}/stream/{sid}")

    for sid in (S1, S12):
        page.route(f"**/api/sessions/{sid}/stream*", to_stream(sid))
    page.goto(f"{BASE}/agents/{S1}?token=t&scheme=dark&lang=en")
    page.wait_for_selector(".split-cell .chat-scroll .timeline", timeout=15000)
    read = """(sid) => { const el = document.querySelector(`.split-cell[data-pane="${sid}"] .answer.streaming`); return el ? el.textContent : ""; }"""
    try:
        page.wait_for_function(f"() => [{json.dumps(S1)}, {json.dumps(S12)}].every(s => document.querySelector(`.split-cell[data-pane=\"${{s}}\"] .answer.streaming`))", timeout=15000)
    except Exception:  # noqa: BLE001 - the step's own message says what was missing
        problems.append("the two panes did not both start streaming")
    first = {sid: page.evaluate(read, sid) for sid in (S1, S12)}
    page.wait_for_timeout(1200)
    second = {sid: page.evaluate(read, sid) for sid in (S1, S12)}
    print("streaming:", {sid: (len(first[sid]), len(second[sid])) for sid in first})
    for sid in (S1, S12):
        if len(second[sid]) <= len(first[sid]):
            problems.append(f"the pane of {sid} stopped streaming while the other streamed")
        other = S12 if sid == S1 else S1
        if other[:4] + "-" in second[sid]:
            problems.append(f"the pane of {sid} shows the other run's words")
    if SHOTS:
        page.screenshot(path=str(SHOTS / "split-streaming.png"))
    context.close()
    streams.close()
    stub.running = False  # type: ignore[attr-defined]
    return problems


def run() -> int:
    problems: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        problems += desktop(browser)
        if SHOTS:
            problems += desktop(browser, "ru", "light")
        problems += gone(browser)
        problems += narrow(browser)
        problems += streaming(browser)
        browser.close()
    print("problems:", problems or "none")
    return 1 if problems else 0


if __name__ == "__main__":
    expect_app(BASE)
    failed = run()
    sys.exit(failed or UNHANDLED.report())
