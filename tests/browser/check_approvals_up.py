"""A helper's request is answered under the leader's conversation, and the panel lists all that wait.

The leader's screen used to draw its approval card from the leader's own transcript alone, so a
subagent's refusal or a quick agent's ask for the operator's Chrome was announced ("1 action waits for
you") with nowhere to answer it, and the Overview's row focused a card that was not there. The host now
lists every request of the conversation and of the helpers under it (``waiting``), each with the session
that owns it; this drives that list in a real browser:

- the card under the conversation shows the newest request, says which helper asks and that one more
  waits, and its Allow goes to the session that owns the request;
- the Overview's Approval row and the card's "Show all" open the Approvals list, which names both askers
  and answers each request at its owner;
- a request a helper makes while the screen is open appears on the leader's screen by the host's event;
- on a desktop at 1920 and on a phone at 390, in the dark scheme, in English and in Russian.

    APP_URL=http://127.0.0.1:<port>/app python3 tests/browser/check_approvals_up.py

Exit 0 when every step holds; ``SHOTS=<dir>`` keeps a picture of each step.
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta

from check_composer import BASE, CHROMIUM, HOST, SESSION, UNHANDLED, stub
from event_feed import EventFeed
from playwright.sync_api import sync_playwright

SUB = "sub-publisher1"
QUICK = "quick-bill0001"
LEADER = {"session_id": SESSION, "name": "A session", "kind": "self"}
PUBLISHER = {"session_id": SUB, "name": "publisher", "kind": "subagent"}
PAYER = {"session_id": QUICK, "name": "pay the electricity bill", "kind": "quick"}
SUB_KEY = "0a1b2c3d4e5f"
CHROME_KEY = "f5e4d3c2b1a0"
LATE_KEY = "1234567890ab"


def ago(minutes: float) -> str:
    """A time relative to now, so the list's "waiting 3 min" and its countdown read as they would live."""
    return (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat()


def subagent_request(key: str = SUB_KEY, text: str = "npm publish --access public", at: str | None = None) -> dict:
    return {"id": f"policy:{SUB}:{key}", "type": "policy", "key": key, "owner": PUBLISHER, "asker": PUBLISHER, "tool": "Exec", "text": text, "at": at or ago(3), "similar": "npm publish*"}


def chrome_request() -> dict:
    return {
        "id": f"policy:{SESSION}:{CHROME_KEY}", "type": "chrome", "key": CHROME_KEY, "owner": LEADER, "asker": PAYER, "tool": "BrowserAskOperatorChrome",
        "text": "The agent asks to work in your Chrome «Work»", "at": ago(1), "until": ago(-7),
        "chrome": {"name": "Work", "reason": "the bank is signed in there"},
    }


HELPER = {"session_id": SUB, "name": "publisher", "title": "[sub] publisher", "status": "idle", "running": False, "kept": False, "model": "Claude Opus 5", "provider": "claude",
          "brief": "Publish the package once the tests pass", "last_activity_at": "2026-12-05T10:00:00Z"}


class Waiting:
    """The host's list of waiting requests, and the answers the app sent, by the session they went to."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.answers: list[tuple[str, str, str]] = []


WAITING = Waiting()


def route(route) -> None:  # type: ignore[no-untyped-def]
    """The composer's stub, with the leader's list of waiting requests and a helper's policy routes."""
    req = route.request
    path = req.url.split("?", 1)[0]
    rel = path[path.index("/api/"):]
    parts = rel.strip("/").split("/")
    if req.method == "POST" and len(parts) == 5 and parts[1] == "sessions" and parts[3] == "policy":
        owner, how = parts[2], parts[4]
        key = str((json.loads(req.post_data or "{}") or {}).get("key") or "")
        WAITING.answers.append((owner, how, key))
        WAITING.requests = [r for r in WAITING.requests if not (r["owner"]["session_id"] == owner and r["key"] == key)]
        if owner != SESSION:
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"key": key, "resolved": [key]}))
    if req.method == "GET" and rel == f"/api/sessions/{SESSION}/subagents":
        return route.fulfill(status=200, content_type="application/json", body=json.dumps({"subagents": [HELPER]}))
    if req.method == "GET" and rel == f"/api/sessions/{SESSION}":
        HOST.reads += 1
        body = {**HOST.detail(), "waiting": list(WAITING.requests), "subagents": [HELPER]}
        return route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    if req.method == "GET" and len(parts) >= 5 and parts[1] == "sessions" and parts[2] == SUB and parts[3:5] == ["policy", "similar"]:
        return route.fulfill(status=200, content_type="application/json", body=json.dumps({"similar": {"label": "npm publish*"}, "server": None, "project": {"available": False, "reason": "no family"}}))
    return stub(route)


def wait_for(page, check, timeout: float = 8.0) -> bool:  # type: ignore[no-untyped-def]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        page.wait_for_timeout(50)
    return check()


def inside(page, selector: str, width: int, height: int) -> bool:  # type: ignore[no-untyped-def]
    box = page.locator(selector).first.bounding_box()
    return bool(box) and box["x"] >= -1 and box["y"] >= -1 and box["x"] + box["width"] <= width + 1 and box["y"] + box["height"] <= height + 1  # type: ignore[index]


def scenario(browser, width: int, height: int, phone: bool, lang: str, shots: str | None) -> list[str]:  # type: ignore[no-untyped-def]
    problems: list[str] = []
    where = f"{'phone' if phone else 'desktop'}-{lang}"
    ru = lang == "ru"
    feed = EventFeed()
    context = browser.new_context(viewport={"width": width, "height": height}, color_scheme="dark", is_mobile=phone, has_touch=phone)
    try:
        HOST.status = "running"
        HOST.open = [CHROME_KEY]
        WAITING.requests = [subagent_request(), chrome_request()]
        WAITING.answers = []
        page = context.new_page()
        page.route("**/api/**", route)
        page.route("**/api/events**", feed.route)
        page.goto(f"{BASE}/agents/{SESSION}?token=t&scheme=dark&lang={lang}")
        page.wait_for_selector(".composer .approval-card", timeout=15000)
        wait_for(page, feed.connected)
        card = page.locator(".composer .approval-card")
        text = card.inner_text()
        # The newest request is the quick agent's Chrome ask, on the leader's own card, saying who asks.
        if ("Быстрый агент «pay the electricity bill»" if ru else "Quick agent «pay the electricity bill»") not in text:
            problems.append(f"{where}: the card does not say which helper asks ({text!r})")
        if "Work" not in text:
            problems.append(f"{where}: the card does not name the Chrome asked for ({text!r})")
        if not card.locator("[data-action='show-all']").count():
            problems.append(f"{where}: the card does not say another request waits")
        if not inside(page, ".composer .approval-card", width, height):
            problems.append(f"{where}: the card is outside the screen")
        if shots:
            page.screenshot(path=os.path.join(shots, f"card-{where}.png"))

        # The way to all of them: the card's "Show all" opens the Approvals list.
        card.locator("[data-action='show-all']").click()
        try:
            page.wait_for_selector(".reqs .req", timeout=5000)
        except Exception:  # noqa: BLE001 — said as a problem, not raised
            problems.append(f"{where}: Show all did not open the list of requests")
            return problems
        items = page.locator(".reqs .req")
        if items.count() != 2:
            problems.append(f"{where}: the list shows {items.count()} requests, not 2")
        listed = page.locator(".reqs").inner_text()
        for asker in (("Субагент «publisher»", "Быстрый агент «pay the electricity bill»") if ru else ("Subagent «publisher»", "Quick agent «pay the electricity bill»")):
            if asker not in listed:
                problems.append(f"{where}: the list does not name {asker!r}")
        if "npm publish --access public" not in listed:
            problems.append(f"{where}: the list does not say what the subagent asks to run")
        if not page.locator(".reqs .req [data-left]").count():
            problems.append(f"{where}: the list does not say how long the quick agent still waits")
        if not inside(page, ".reqs .req", width, height):
            problems.append(f"{where}: the first request of the list is outside the screen")
        if shots:
            page.wait_for_timeout(600)  # the phone's sheet slides in
            page.screenshot(path=os.path.join(shots, f"list-{where}.png"))

        # Allowed from the list: the answer goes to the subagent, which owns the request.
        page.locator(f".reqs .req[data-request='policy:{SUB}:{SUB_KEY}'] [data-action='allow']").click()
        if not wait_for(page, lambda: (SUB, "grant", SUB_KEY) in WAITING.answers):
            problems.append(f"{where}: Allow in the list did not reach the subagent's session ({WAITING.answers})")
        if not wait_for(page, lambda: page.locator(".reqs .req").count() == 1):
            problems.append(f"{where}: the answered request stayed in the list")

        # A request the subagent makes now reaches the leader's screen by the host's event, no reload.
        WAITING.requests = [subagent_request(LATE_KEY, "npm run release", ago(0)), *WAITING.requests]
        WAITING.requests.sort(key=lambda r: r["at"])
        feed.send("approvals.changed", {"owner_session_id": SUB, "request_id": LATE_KEY, "change": "pending"}, session=SESSION)
        if not wait_for(page, lambda: page.locator(f".reqs .req[data-request='policy:{SUB}:{LATE_KEY}']").count() == 1):
            problems.append(f"{where}: a new request of a helper did not reach the leader's list by the event")

        # Refused from the list: the subagent's own refuse route.
        page.locator(f".reqs .req[data-request='policy:{SUB}:{LATE_KEY}'] [data-action='deny']").click()
        if not wait_for(page, lambda: (SUB, "refuse", LATE_KEY) in WAITING.answers):
            problems.append(f"{where}: Refuse in the list did not reach the subagent's session ({WAITING.answers})")

        # The Chrome ask, allowed on the card under the conversation: the leader's own session owns it.
        if phone:
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
        allow = page.locator(".composer .approval-card [data-action='allow']")
        if not wait_for(page, lambda: allow.count() == 1):
            problems.append(f"{where}: the card under the conversation is gone before the Chrome ask was answered")
        else:
            allow.click()
            if not wait_for(page, lambda: (SESSION, "grant", CHROME_KEY) in WAITING.answers):
                problems.append(f"{where}: Allow on the card did not reach the leader's session ({WAITING.answers})")
            if not wait_for(page, lambda: page.locator(".composer .approval-card").count() == 0):
                problems.append(f"{where}: the card stayed after the last request was answered")

        # Nothing waits: the Overview has no Approval row.
        HOST.open = []
        feed.send("approvals.changed", {"owner_session_id": SUB, "request_id": LATE_KEY, "change": "resolved"}, session=SESSION)
        page.wait_for_timeout(600)
        if page.locator(".ov-diff-row", has_text="Разрешение" if ru else "Approval").count():
            problems.append(f"{where}: the Overview still lists an approval when nothing waits")
    finally:
        context.close()
        feed.close()
        HOST.open = []
        HOST.status = "idle"
        WAITING.requests = []
    return problems


def overview_row(browser, width: int, height: int, phone: bool, shots: str | None) -> list[str]:  # type: ignore[no-untyped-def]
    """The Overview's Approval row opens the list, where it used to focus a card that was not there."""
    problems: list[str] = []
    where = "phone" if phone else "desktop"
    feed = EventFeed()
    context = browser.new_context(viewport={"width": width, "height": height}, color_scheme="dark", is_mobile=phone, has_touch=phone)
    try:
        HOST.status = "running"
        WAITING.requests = [subagent_request()]
        page = context.new_page()
        page.route("**/api/**", route)
        page.route("**/api/events**", feed.route)
        page.goto(f"{BASE}/agents/{SESSION}?token=t&scheme=dark&lang=en&panel=overview")
        page.wait_for_selector(".composer .approval-card", timeout=15000)
        row = page.locator(".ov-diff-row", has_text="Approval")
        if not wait_for(page, lambda: row.count() == 1):
            problems.append(f"{where}: the Overview has no Approval row while a helper's request waits")
            return problems
        row.first.click()
        try:
            page.wait_for_selector(".reqs .req", timeout=5000)
        except Exception:  # noqa: BLE001
            problems.append(f"{where}: the Overview's Approval row did not open the list")
        if shots:
            page.wait_for_timeout(600)
            page.screenshot(path=os.path.join(shots, f"overview-{where}.png"))
    finally:
        context.close()
        feed.close()
        HOST.status = "idle"
        WAITING.requests = []
    return problems


def subagents_tab(browser, width: int, height: int, phone: bool, shots: str | None) -> list[str]:  # type: ignore[no-untyped-def]
    """A helper that waits on the operator says so on its card in the Subagents tab, and leads to the list."""
    problems: list[str] = []
    where = "phone" if phone else "desktop"
    feed = EventFeed()
    context = browser.new_context(viewport={"width": width, "height": height}, color_scheme="dark", is_mobile=phone, has_touch=phone)
    try:
        WAITING.requests = [subagent_request()]
        page = context.new_page()
        page.route("**/api/**", route)
        page.route("**/api/events**", feed.route)
        page.goto(f"{BASE}/agents/{SESSION}?token=t&scheme=dark&lang=ru&panel=subagents")
        try:
            page.wait_for_selector("[data-subagent-asks]", timeout=10000)
        except Exception:  # noqa: BLE001
            problems.append(f"{where}: the waiting helper's card does not say it waits for approval")
            return problems
        if shots:
            page.wait_for_timeout(600)
            page.screenshot(path=os.path.join(shots, f"subagents-{where}-ru.png"))
        page.locator("[data-subagent-asks]").first.click()
        try:
            page.wait_for_selector(".reqs .req", timeout=5000)
        except Exception:  # noqa: BLE001
            problems.append(f"{where}: the helper's waiting mark does not lead to the list")
    finally:
        context.close()
        feed.close()
        WAITING.requests = []
    return problems


def main() -> int:
    shots = os.environ.get("SHOTS")
    if shots:
        os.makedirs(shots, exist_ok=True)
    problems: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        for lang in ("en", "ru"):
            problems += scenario(browser, 1920, 1080, False, lang, shots)
            problems += scenario(browser, 390, 844, True, lang, shots)
        problems += overview_row(browser, 1920, 1080, False, shots)
        problems += overview_row(browser, 390, 844, True, shots)
        problems += subagents_tab(browser, 1920, 1080, False, shots)
        problems += subagents_tab(browser, 390, 844, True, shots)
        browser.close()
    print("problems:", problems or "none")
    return 1 if problems else 0


if __name__ == "__main__":
    failed = main()
    sys.exit(failed or UNHANDLED.report())
