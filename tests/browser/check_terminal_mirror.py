"""A conversation that runs in a terminal (``dae --remote-control``), in a real browser.

The agent, its tools and its model are on the operator's computer and the host keeps a copy, so the
screen differs from every other chat's in what it must not offer as much as in what it shows. Online,
the header says it is live in the terminal; what was typed there is marked; a waiting edit shows its
change, and a refusal with words is sent with them; the models are the terminal's own; the tasks stand
over the field; and nothing that would ask the host to work in the session is in the menu or the composer.
With the terminal closed the field gives way to the command that brings the session back, the row says so,
and the transcript stays. In English and Russian, on a desktop and a phone.

    cd miniapp && npm run build
    mkdir -p /tmp/app-root && ln -sfn "$PWD/miniapp/dist" /tmp/app-root/app
    python3 tests/browser/serve_app.py 8163 /tmp/app-root &
    APP_URL=http://127.0.0.1:8163/app python3 tests/browser/check_terminal_mirror.py

``SHOTS=<dir>`` also writes the pictures there. Exit status is the number of failed checks.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import screenshots as shots  # noqa: E402
from api_stub import expect_app, folders  # noqa: E402

BASE = shots.BASE
SHOTS = os.environ.get("SHOTS", "")
WORDS = {
    "en": {"online": "Live in the terminal", "offline": "Terminal offline", "from": "from the terminal", "deny": "Refuse", "tell": "Refuse and tell", "delete": "Delete",
           "banned": ["Share", "Clear", "Move", "Schedules", "MCP"]},
    "ru": {"online": "Идёт в терминале", "offline": "Терминал не подключён", "from": "из терминала", "deny": "Отклонить", "tell": "Отклонить и объяснить", "delete": "Удалить",
           "banned": ["Поделиться", "Очистить", "Перенести", "Расписания", "MCP"]},
}

SM = "5a6b7c8d9e0f"
PM = "6b7c8d9e0f1a"
KEY = "0123456789ab"
CWD = "/home/you/work/bakery"
RESUME = "dae --resume s-7f3a --remote-control"
PATCH = "--- a/menu.py\n+++ b/menu.py\n@@ -1,3 +1,3 @@\n def price(item):\n-    return item.cost\n+    return round(item.cost * 1.2, 2)\n \n"

shots.PROJECTS.append({"id": PM, "name": "bakery", "folders": folders(CWD), "created_at": shots.ago(hours=3), "settings": {"snapshots": False, "ephemeral": True},
                       "sessions": [{"id": SM, "title": "Add VAT to the menu", "running": False}]})
shots.FOLDER_COUNTS[PM] = {"total": 1, "active": 0, "loops": 0, "last_message_at": shots.ago(minutes=2)}
REMOTE: dict[str, object] = {"device_id": "dev-laptop", "device_name": "laptop", "cwd": CWD, "connected": True, "disconnected_at": None, "guard": None, "waiting": None, "mirror": "online"}
MIRROR: dict[str, object] = {"state": "online", "resume": "s-7f3a", "model": "one", "model_label": "Model One", "effort": "high", "usage": {},
                             "todos": [{"text": "Read the price list", "status": "done"}, {"text": "Round to cents", "status": "active"}, {"text": "Run the tests", "status": "pending"}]}
ROW = shots.session(SM, "Add VAT to the menu", "Model One", last=shots.ago(minutes=1), project=PM, kind="remote", controlling=("remote",))
ROW["remote"] = REMOTE
shots.SESSIONS.insert(0, ROW)
POSTED: list[tuple[str, dict[str, object]]] = []
OPEN = {"approval": True}


def said(seq: int, role: str, text: str = "", **more: object) -> dict[str, object]:
    return {"seq": seq, "role": role, "text": text, "thinking": "", "tool_calls": [], "tool_results": [], "created_at": shots.ago(minutes=9 - seq), "run_id": "r1", **more}


def messages() -> list[dict[str, object]]:
    return [
        said(1, "user", "Add VAT to every price", via="terminal"),
        said(2, "assistant", "I will read the price list first.", tool_calls=[{"id": "c1", "name": "Read", "arguments": {"path": "menu.py"}}]),
        said(3, "tool", tool_results=[{"id": "c1", "content": "def price(item):\n    return item.cost", "is_error": False}]),
        said(4, "system", notice={"level": "warning", "text": "The weekly limit is nearly used"}, run_id=None),
        said(5, "user", "Round to cents, please"),
        said(6, "assistant", "", tool_calls=[{"id": "c2", "name": "Edit", "arguments": {"path": "menu.py"}}]),
    ]


def set_state(state: str) -> None:
    OPEN["approval"] = state == "online"
    MIRROR["state"] = REMOTE["mirror"] = state
    REMOTE["connected"] = state == "online"
    ROW["controlling"] = ["remote"] if state == "online" else []
    ROW["status"] = "waiting" if state == "online" else "idle"


def stub(route) -> None:  # type: ignore[no-untyped-def]
    request = route.request
    rel = request.url.split("?", 1)[0]
    rel = rel[rel.index("/api/"):]

    def answer(body: object) -> None:
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    if rel == f"/api/sessions/{SM}" and request.method == "GET":
        detail = shots.detail(SM)
        self_ = {"session_id": SM, "title": "", "kind": "self", "name": ""}
        detail.update({
            "kind": "remote", "controlling": ROW["controlling"], "remote": REMOTE, "mirror": MIRROR, "model": "Model One", "effective_model": "Model One", "fallback": None,
            "status": ROW["status"], "run_id": "r1", "messages": messages(), "workspace": CWD, "env": "remote", "branch": None, "repository": None,
            "context": {"tokens": 42_000, "window": 200_000, "messages": 6},
            "waiting": [{"id": f"policy:{SM}:{KEY}", "type": "policy", "key": KEY, "owner": self_, "asker": self_, "tool": "Edit", "text": "menu.py", "at": shots.ago(minutes=1), "diff": PATCH}] if OPEN["approval"] else [],
            "open_approvals": [KEY] if OPEN["approval"] else [],
        })
        return answer(detail)
    if rel == f"/api/sessions/{SM}/mirror/models":
        return answer({"models": [{"id": "one", "label": "Model One", "efforts": ["low", "high"], "default": "low"}, {"id": "two", "label": "Model Two", "efforts": [], "default": ""}], "model": "one", "effort": "high"})
    if rel.startswith(f"/api/sessions/{SM}/policy/similar/"):
        return answer({"similar": None, "server": None, "project": None})
    if rel.startswith(f"/api/sessions/{SM}/") and request.method == "POST":
        POSTED.append((rel.rsplit(f"{SM}/", 1)[1], json.loads(request.post_data or "{}")))
        if rel.endswith("/policy/refuse"):
            OPEN["approval"] = False
            ROW["status"] = "running"
        return answer({"run_id": "r1", "receipt": {"status": "queued"}} if rel.endswith("/messages") else {"ok": True})
    return shots.stub(route)


def main() -> int:
    failures = 0

    def check(ok: bool, what: str) -> None:
        nonlocal failures
        print(("ok   " if ok else "FAIL ") + what)
        if not ok:
            failures += 1

    def shot(page, name: str) -> None:  # type: ignore[no-untyped-def]
        if SHOTS:
            Path(SHOTS).mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))

    def fits(page) -> bool:  # type: ignore[no-untyped-def]
        return bool(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=shots.CHROMIUM)
        for lang in ("en", "ru"):
            words = WORDS[lang]
            for phone in (False, True):
                where = f"{lang} {'phone' if phone else 'desktop'}"
                set_state("online")
                POSTED.clear()
                context = browser.new_context(**({"viewport": {"width": 390, "height": 844}, "device_scale_factor": 2, "is_mobile": True, "has_touch": True} if phone else {"viewport": {"width": 1440, "height": 900}}), color_scheme="dark")
                page = context.new_page()
                page.route("**/api/**", stub)
                page.goto(f"{BASE}/agents/{SM}?token=t&scheme=dark&lang={lang}")
                card = page.locator(".approval-card")
                expect(card).to_be_visible(timeout=15000)

                if not phone:
                    head = page.locator(".chat-head .mirror-head")
                    said = head.get_by_role("status").get_attribute("aria-label")
                    check(head.get_attribute("data-mirror-state") == "online" and said == words["online"], f"{where}: the header says it is live in the terminal ({said!r})")
                    # The turn at work has its own words on the same line; beside them these were once cut to single letters.
                    name = head.locator(".remote-device")
                    check(name.inner_text() == "laptop" and name.evaluate("e => e.scrollWidth <= e.clientWidth"), f"{where}: and names the computer uncut beside the running turn")
                marks = page.locator("[data-from-terminal]")
                check(marks.count() == 1 and words["from"] in marks.first.inner_text(), f"{where}: only the message typed there is marked as the terminal's")
                notice = page.locator(".mirror-notice")
                check(notice.count() == 1 and notice.get_attribute("data-level") == "warning", f"{where}: the terminal's notice is in the conversation")

                # The change is read in the card, whole and inside the window.
                box = card.locator(".approval-diff").bounding_box()
                check(box is not None and box["height"] > 40 and box["x"] >= 0 and box["x"] + box["width"] <= page.viewport_size["width"] and card.locator(".diff-add").count() == 1, f"{where}: the card shows the change it asks about ({box})")
                check(fits(page), f"{where}: the card fits the window")
                shot(page, f"mirror-approval-{'phone' if phone else 'desktop'}-{lang}")
                deny = card.locator("[data-action=deny]")
                check(words["deny"] in deny.inner_text() and words["tell"] not in deny.inner_text(), f"{where}: a refusal without words is a plain one")
                card.locator(".approval-feedback").fill("keep whole numbers")
                check(words["tell"] in deny.inner_text(), f"{where}: with words it says it tells them")
                deny.click()
                expect(card).to_have_count(0, timeout=5000)
                check(("policy/refuse", {"key": KEY, "feedback": "keep whole numbers"}) in POSTED, f"{where}: the refusal carries the words ({POSTED})")

                tasks = page.locator(".mirror-tasks")
                expect(tasks).to_be_visible(timeout=5000)
                field = page.locator(".composer .composer-field").first
                above, below = tasks.bounding_box(), field.bounding_box()
                check(above is not None and below is not None and above["y"] + above["height"] <= below["y"] and "1/3" in tasks.inner_text(), f"{where}: the tasks stand over the field")
                check(page.locator(".composer-access").count() == 0, f"{where}: the host's permissions are not offered for a session they do not govern")

                # The models are that terminal's.
                page.locator(".model-select").first.click()
                rows = page.locator("[data-model]")
                expect(rows).to_have_count(2, timeout=5000)
                rows.nth(1).click()
                page.wait_for_timeout(200)
                check(("model", {"model": "two", "effort": ""}) in POSTED, f"{where}: a model picked is asked of the terminal ({[path for path, _ in POSTED]})")

                # A line that starts with a slash is the terminal's command, so it is sent as it was typed.
                field.fill("/compact keep the prices")
                field.press("Control+Enter") if phone else field.press("Enter")
                page.wait_for_timeout(300)
                if phone and not any(path == "messages" for path, _ in POSTED):
                    page.locator(".composer .roundbtn.primary").click()
                    page.wait_for_timeout(300)
                sent = [body for path, body in POSTED if path == "messages"]
                check(len(sent) == 1 and sent[0]["text"] == "/compact keep the prices", f"{where}: a slash command goes to the terminal as typed ({sent})")
                field.fill("")

                # Nothing in the menu asks the host to work in the session.
                if phone:
                    page.locator(".ph-chat-top button, .ph-topbar button, header button").last.click()
                else:
                    page.locator(".head-actions .iconbtn").last.click()
                page.wait_for_timeout(300)
                menu = page.locator("[role=menu], [role=dialog]").last.inner_text()
                check(words["delete"] in menu and not [w for w in words["banned"] if w in menu], f"{where}: the menu offers only what the copy here can do ({menu!r})")
                page.keyboard.press("Escape")

                set_state("offline")
                page.reload()
                away = page.locator("[data-mirror-away=offline]")
                expect(away).to_be_visible(timeout=15000)
                check(RESUME in away.inner_text(), f"{where}: the terminal closed, the command that brings it back is there")
                check(page.locator(".composer-field").count() == 0, f"{where}: and no field to type into nobody")
                check(page.locator(".turn").count() >= 2, f"{where}: the transcript stays")
                space = away.bounding_box()
                check(space is not None and space["y"] + space["height"] <= page.viewport_size["height"] + 1 and fits(page), f"{where}: the line is inside the window ({space})")
                shot(page, f"mirror-offline-{'phone' if phone else 'desktop'}-{lang}")
                if not phone:
                    row = page.locator(f"nav.sidebar [data-session='{SM}']").first.get_attribute("title") or ""
                    check(words["offline"] in row, f"{where}: the row says the terminal is closed ({row!r})")
                context.close()
        browser.close()
    return failures


if __name__ == "__main__":
    expect_app(BASE)
    sys.exit(main())
