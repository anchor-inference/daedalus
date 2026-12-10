"""A whiteboard in a browser: the board drawn from board.json, saved as artifact versions, and what
replaced the canvas around it.

What it holds the app to: a whiteboard opens in the artifact viewer as a board of its cards, its group
and its edges; a picture asset shows from the app's own authenticated route; a node that shows another
artifact is a live frame with exactly the contract's sandbox, loaded from that artifact's own frame
base; a drag is saved as one new version of board.json, published on the version the board was read
at; when the agent wrote the board meanwhile the save is refused (409), and the board reads the
agent's version, keeps the operator's drag on top of it and saves again, so both stay; the agent's
write announced by `artifact.changed` appears without a reload; Undo is saved like any change; an
older version is shown read only; a new whiteboard starts empty and its first card is version 1; an
old `/app/canvas/<id>` link lands on the whiteboard the canvas became, and an unknown one on the list;
the chat header counts the chat's artifacts and opens their tab. Nothing scrolls sideways at 1440 or
at 390. With SHOTS set, the pictures go there.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import screenshots as shots  # noqa: E402
from api_stub import expect_app  # noqa: E402
from artifacts_stub import OLD_CANVAS, ArtifactStub  # noqa: E402
from event_feed import EventFeed  # noqa: E402

BASE = shots.BASE
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
SHOTS = os.environ.get("SHOTS")
APP_ORIGIN = BASE.split("/app")[0]
WHITEBOARD = ArtifactStub.WHITEBOARD
SANDBOX = "allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox"
WORDS = {
    "en": {"new": "New whiteboard", "versions": "Versions", "chat": "Chat artifacts"},
    "ru": {"new": "Новая доска", "versions": "Версии", "chat": "Артефакты чата"},
}


def shot(page: Page, name: str) -> None:
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{name}.png", animations="disabled")


def watch(page: Page, stub: ArtifactStub, errors: list[str]) -> None:
    """Errors of the app's own page; a refused save (409) is the premise of one step, not a fault."""
    door = stub.door.origin if stub.door else "-"
    page.on("pageerror", lambda error: errors.append(f"pageerror: {error}"))

    def console(message) -> None:  # type: ignore[no-untyped-def]
        if message.type != "error":
            return
        where = (message.location or {}).get("url", "")
        if where.startswith(door) or (where and not where.startswith(APP_ORIGIN)):
            return
        if "409" in message.text or "404" in message.text:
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


def until(page: Page, check, what: str, seconds: float = 10) -> None:  # type: ignore[no-untyped-def]
    """Wait on the page, not on the clock: the stub answers routes only while Playwright is waiting,
    so a plain sleep would hold back the very request it waits for."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if check():
            return
        page.wait_for_timeout(100)
    raise AssertionError(f"never happened: {what}")


def no_sideways(page: Page, where: str) -> None:
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"{where}: the page scrolls sideways by {wide}px"


def node(page: Page, node_id: str):  # type: ignore[no-untyped-def]
    return page.locator(f".wb-node[data-node='{node_id}']")


def drag(page: Page, node_id: str, dx: float, dy: float) -> None:
    box = node(page, node_id).bounding_box()
    assert box is not None, node_id
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    for step in range(1, 9):
        page.mouse.move(x + dx * step / 8, y + dy * step / 8)
    page.mouse.up()


def board_node(stub: ArtifactStub, node_id: str) -> dict:
    return next(item for item in stub.board()["nodes"] if item["id"] == node_id)


def desktop(browser, lang: str, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    words = WORDS[lang]
    stub = ArtifactStub(shots.S1, whiteboard=True)
    stub.start(APP_ORIGIN)
    feed = EventFeed()
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    watch(page, stub, errors)
    route(page, stub, feed)
    try:
        page.goto(f"{BASE}/artifacts/{WHITEBOARD}?session={shots.S1}&token=t&lang={lang}&scheme=dark")
        board = page.locator(f".af-viewer[data-artifact='{WHITEBOARD}'] .wb-board")
        expect(board).to_be_visible(timeout=15000)
        expect(page.locator(".wb-node")).to_have_count(5)
        expect(page.locator(".wb-edge")).to_have_count(2)
        expect(node(page, "grp").locator(".wb-group-label")).to_have_text("Launch plan")
        expect(node(page, "idea")).to_contain_text("A pricing page for the team plan")
        expect(page.locator(".wb-edge-label")).to_have_text("then")

        # The picture is the whiteboard's asset, read from the app's own route and shown from memory.
        picture = node(page, "pic").locator("img.wb-image")
        expect(picture).to_be_visible(timeout=10000)
        assert picture.get_attribute("src").startswith("blob:"), picture.get_attribute("src")
        assert any(call[1] == f"/api/artifacts/{WHITEBOARD}/assets/{ArtifactStub.ASSET}" for call in stub.calls), "the picture was not read from the asset route"

        # The pricing page, live: the contract's sandbox, from the page artifact's own frame base.
        frame = node(page, "live").locator("iframe")
        expect(frame).to_have_count(1, timeout=10000)
        assert frame.get_attribute("sandbox") == SANDBOX, frame.get_attribute("sandbox")
        assert frame.get_attribute("src").startswith(f"{stub.door.origin}/a/"), frame.get_attribute("src")
        expect(page.frame_locator(".wb-node[data-node='live'] iframe").locator(".plans")).to_be_visible(timeout=10000)
        expect(node(page, "live").locator(".wb-frame-name")).to_have_text("Pricing page")
        no_sideways(page, "the whiteboard at 1440")
        shot(page, f"whiteboard-{lang}")

        # A drag is one save: board.json whole, on the version the board was read at.
        before = board_node(stub, "draft")["x"]
        drag(page, "draft", 120, 40)
        until(page, lambda: len(stub.publishes) == 1, "the drag was saved")
        assert stub.publishes[0]["base_version"] == 1, stub.publishes[0]
        assert list(stub.publishes[0]["files"]) == ["board.json"], stub.publishes[0]
        text = stub.publishes[0]["files"]["board.json"]
        assert text.startswith('{\n\t"nodes":[\n\t\t{') and not text.endswith("\n"), text[:80]
        assert board_node(stub, "draft")["x"] > before, "the drag did not move the card in the saved board"
        expect(page.locator(".wb-status[data-status='saved']")).to_be_visible(timeout=5000)

        # The agent writes the board meanwhile, and this window does not hear of it: its next save is
        # refused, and the board takes the agent's card in with the operator's drag on top.
        stub.agent_writes_board(lambda current: {**current, "nodes": [*current["nodes"], {"id": "agentcard", "type": "text", "text": "From the agent", "x": 0, "y": 600, "width": 240, "height": 80}]})
        idea = board_node(stub, "idea")["y"]
        drag(page, "idea", 0, 140)
        until(page, lambda: len(stub.publishes) == 3, "the refused save was made again")
        assert [item["base_version"] for item in stub.publishes] == [1, 2, 3], [item["base_version"] for item in stub.publishes]
        expect(node(page, "agentcard")).to_be_visible(timeout=5000)
        assert board_node(stub, "idea")["y"] > idea, "the operator's drag was lost in the replay"
        assert any(item["id"] == "agentcard" for item in stub.board()["nodes"]), "the agent's card was lost in the replay"
        assert stub.artifacts[WHITEBOARD]["version"] == 4

        # The agent's next write is announced, and the board shows it without anyone touching it.
        made = stub.agent_writes_board(lambda current: {**current, "nodes": [*current["nodes"], {"id": "second", "type": "text", "text": "Second thought", "x": 300, "y": 600, "width": 240, "height": 80}]})
        feed.send("artifact.changed", {"id": WHITEBOARD, "version": made, "author": "agent", "paths": ["board.json"], "change": "updated"})
        expect(node(page, "second")).to_be_visible(timeout=10000)
        assert len(stub.publishes) == 3, "taking the agent's version in saved something"

        # Undo takes the last drag back, and is saved like any change.
        board.focus()
        page.keyboard.press("Control+z")
        until(page, lambda: len(stub.publishes) == 4, "the undo was saved")
        assert board_node(stub, "idea")["y"] == idea, (board_node(stub, "idea"), idea)
        assert stub.publishes[3]["base_version"] == made

        # An older version is the same board, read only.
        page.get_by_role("button", name=words["versions"]).click()
        page.locator(".af-version-row[data-version='1']").click()
        older = page.locator(".af-older .wb-board.read-only")
        expect(older).to_be_visible(timeout=10000)
        expect(older.locator(".wb-node")).to_have_count(5)
        assert older.locator(".wb-toolbar").count() == 0
        shot(page, f"whiteboard-older-{lang}")

        # An old canvas link lands on the whiteboard it became; one nobody knows, on the list.
        page.goto(f"{BASE}/canvas/{OLD_CANVAS}?token=t&lang={lang}")
        page.wait_for_url(f"**/app/artifacts/{WHITEBOARD}", timeout=10000)
        expect(page.locator(f".af-viewer[data-artifact='{WHITEBOARD}'] .wb-board")).to_be_visible(timeout=10000)
        page.goto(f"{BASE}/canvas/ffffffffffffffffffffffffffffffff?token=t&lang={lang}")
        page.wait_for_url("**/app/artifacts", timeout=10000)

        # A new whiteboard: an empty board, whose first card is its first version.
        page.goto(f"{BASE}/artifacts?session={shots.S1}&token=t&lang={lang}&scheme=dark")
        # Opened from a chat, the list is the chat's, which is where a new whiteboard belongs.
        page.get_by_role("button", name=words["new"]).click()
        page.wait_for_url("**/app/artifacts/new*", timeout=10000)
        made_id = page.url.split("/app/artifacts/")[1].split("?")[0]
        fresh = page.locator(f".af-viewer[data-artifact='{made_id}'] .wb-board")
        expect(fresh).to_be_visible(timeout=10000)
        expect(fresh.locator(".wb-node")).to_have_count(0)
        expect(fresh.locator(".wb-empty-hint")).to_be_visible()
        area = fresh.bounding_box()
        assert area is not None
        page.mouse.dblclick(area["x"] + area["width"] / 2, area["y"] + area["height"] / 2)
        page.keyboard.type("First card")
        page.keyboard.press("Escape")
        until(page, lambda: any(call[1] == f"/api/artifacts/{made_id}/publish" for call in stub.calls), "the first card was saved")
        first = stub.publishes[-1]
        assert first["base_version"] == 0, first
        assert json.loads(first["files"]["board.json"])["nodes"][0]["text"] == "First card", first
        assert stub.artifacts[made_id]["type"] == "whiteboard" and stub.artifacts[made_id]["session_id"] == shots.S1

        # The chat's header counts its artifacts and opens their tab beside the conversation.
        page.goto(f"{BASE}/agents/{shots.S1}?token=t&lang={lang}&scheme=dark")
        button = page.get_by_role("button", name=f"{words['chat']} ({len(stub.artifacts)})")
        expect(button).to_be_visible(timeout=15000)
        button.click()
        expect(page.locator(".af-pane")).to_contain_text("Launch board", timeout=10000)
    finally:
        context.close()
        stub.close()


def phone(browser, lang: str, errors: list[str]) -> None:  # type: ignore[no-untyped-def]
    stub = ArtifactStub(shots.S1, whiteboard=True)
    stub.start(APP_ORIGIN)
    context = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True, device_scale_factor=2)
    page = context.new_page()
    watch(page, stub, errors)
    route(page, stub)
    try:
        page.goto(f"{BASE}/artifacts/{WHITEBOARD}?token=t&lang={lang}&scheme=dark")
        expect(page.locator(".wb-board")).to_be_visible(timeout=15000)
        expect(page.locator(".wb-node")).to_have_count(5)
        no_sideways(page, "the whiteboard at 390")
        shot(page, f"whiteboard-phone-{lang}")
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
