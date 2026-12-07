"""The side chats (the prompt coach and the side question) where they stand, in a real browser.

The unit tests pin the server (a side question's or a coach's files and pictures reach its model, the
chat's folder is left alone) and the arithmetic of the frame (sidechat/layout.test.ts). What only a
browser shows is the frame itself: that a side chat opens in the lower half of the right panel, opening
the panel when it was closed; that the divider between them moves and is remembered; that the chat takes
the panel's whole height and gives it back; that it detaches into a window which moves by its head and
grows and shrinks by its edges and corners, stays inside the screen, is remembered, docks back, and
closes on Escape; that both chats open at once are two tabs of one frame; that each is a conversation
from the first moment whose composer takes files from the picker, a drop and a paste and sends them to
that chat's own session; and that a phone draws the same chat as a bottom sheet that grows to the full
height and has no window. In English and Russian, at 1440×900 and 390×844.

    cd miniapp && npm run build
    mkdir -p /tmp/app-root && ln -sfn "$PWD/miniapp/dist" /tmp/app-root/app
    python3 tests/browser/serve_app.py 8163 /tmp/app-root &
    APP_URL=http://127.0.0.1:8163/app python3 tests/browser/check_side_chats.py

``SHOTS=<dir>`` also writes screenshots there, at 1920×1080 and 390×844 in both schemes as well. Exit
status is the number of failed checks.
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from api_stub import DEFAULT_APP, Unhandled, expect_app, folders, fulfil_shared, wait_until  # noqa: E402

UNHANDLED = Unhandled()
BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
SHOTS = os.environ.get("SHOTS", "")
CHAT = "chat-1"
# A second chat of the operator's, beside the first in the split view.
OTHER = "chat-2"
SIDE = "btw-1"
COACH = "coach-1"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAHklEQVR4nGP4z8BAEmIY1TCqYVTDqIZRDaMaBkEDAGgbH+F3ngLvAAAAAElFTkSuQmCC")
WORDS = {
    "en": {"coach": "Improve prompt", "btw": "Quick question", "coach_title": "Prompt coach", "full": "Full height of the panel", "half": "Lower half of the panel",
           "detach": "Detach into a window", "dock": "Dock in the panel", "empty": "Ask about this chat", "typed": "what is on this picture?",
           "answer": "A **red square**, and the note says the oven is at 220."},
    "ru": {"coach": "Улучшить промпт", "btw": "Вопрос по ходу", "coach_title": "Улучшение промпта", "full": "На всю высоту панели", "half": "В нижнюю половину панели",
           "detach": "Открепить в окно", "dock": "Закрепить в панели", "empty": "Спросите об этом чате", "typed": "что на этой картинке?",
           "answer": "**Красный квадрат**, а в заметке сказано, что духовка на 220."},
}
PRESETS = {"opus": {"provider": "claude", "model": "claude-opus-5", "label": "Claude Opus 5", "thinking": True, "reasoning_effort": "high", "images": True, "context_window": 200000, "max_output_tokens": 32000}}


def message(seq: int, role: str, text: str, **over: object) -> dict:
    return {"role": role, "summary": False, "internal": False, "origin": "operator" if role == "user" else "", "seq": seq, "compaction": None, "headline": "", "text": text, "thinking": "", "tool_calls": [], "tool_results": [], "created_at": f"2026-12-08T12:00:{seq % 60:02d}+00:00", "model": "", "provider": "", "fallback": None, **over}


def form_parts(raw: bytes) -> tuple[str, list[str]]:
    """The words and the file names of a multipart upload."""
    text = raw.decode("utf-8", errors="replace")
    names = re.findall(r'name="files"; filename="([^"]+)"', text)
    found = re.search(r'name="text"\r\n\r\n(.*?)\r\n--', text, re.S)
    return (found.group(1) if found else ""), names


class Host:
    """What the invented host holds, and what the app asked of it."""

    def __init__(self, lang: str) -> None:
        self.lang = lang
        self.posted: list[tuple[str, str, object]] = []
        self.uploads: list[tuple[str, str, list[str]]] = []
        self.said: dict[str, list[dict]] = {SIDE: [], COACH: []}

    def detail(self, sid: str) -> dict:
        ru = self.lang == "ru"
        if sid == OTHER:
            return {**self.detail(CHAT), "id": OTHER, "title": "Courier rates", "status": "idle", "run_id": None}
        if sid == CHAT:
            messages = [message(1, "user", "Сделай меню с ценами" if ru else "Make the menu show prices"), message(2, "assistant", "Работаю над этим." if ru else "Working on it.")]
        elif sid == COACH:
            messages = [message(1, "user", "Помоги мне написать промпт." if ru else "Help me write a prompt."), message(2, "assistant", "Для чего этот промпт?" if ru else "What is the prompt for?"), *self.said[COACH]]
        else:
            messages = list(self.said[SIDE])
        return {
            "id": sid, "title": {CHAT: "Bakery site", SIDE: "Side question · Bakery", COACH: "Prompt coach · Bakery"}[sid], "status": "running" if sid == CHAT else "idle", "error": "",
            "run_id": "run-1" if sid == CHAT else None, "workspace": "/workspace/bakery", "workspace_name": "bakery", "workspace_own": False, "workspace_sessions": [], "pending": None,
            "model": "Claude Opus 5", "provider": "claude", "project": {"id": "p", "name": "Bakery", "folders": folders("/workspace/bakery"), "settings": {"snapshots": True}},
            "folders": [], "configured_model": "claude-opus-5", "effective_model": "claude-opus-5", "fallback": None, "thinking": True, "reasoning_effort": "high",
            "yagni": False, "brief": "", "tools_off": [], "loop": None, "services": [], "subagents": [], "usage": {},
            "context": {"tokens": 4000, "window": 200000, "messages": len(messages), "summaries": 0, "operator_turns": 1},
            "prompt_coach_of": CHAT if sid == COACH else None, "btw_of": CHAT if sid == SIDE else None, "messages": messages,
        }

    def upload(self, sid: str, raw: bytes) -> dict:
        text, names = form_parts(raw)
        self.uploads.append((sid, text, names))
        seq = len(self.said[sid]) + 10
        files = [{"name": name, "mime": "image/png" if name.endswith(".png") else "text/plain", "size": len(PNG) if name.endswith(".png") else 18, "file": name} for name in names]
        self.said[sid] += [message(seq, "user", text, attachments=files), message(seq + 1, "assistant", WORDS[self.lang]["answer"])]
        return {"run_id": "run-side", "files": names, "receipt": {"status": "consumed", "run_id": "run-side"}}


HOST = Host("en")


def stub(route) -> None:  # type: ignore[no-untyped-def]
    req = route.request
    path = req.url.split("?", 1)[0]
    rel = path[path.index("/api/"):]
    if rel.endswith("/stream"):
        return route.fulfill(status=200, content_type="text/event-stream", body="event: hello\ndata: {}\n\n")
    body: object
    if req.method != "GET":
        if req.headers.get("content-type", "").startswith("multipart/form-data") and rel in (f"/api/sessions/{SIDE}/upload", f"/api/sessions/{COACH}/upload"):
            body = HOST.upload(rel.split("/")[3], req.post_data_buffer or b"")
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
        data = json.loads(req.post_data) if req.post_data else None
        HOST.posted.append((req.method, rel, data))
        if rel == f"/api/sessions/{CHAT}/btw" and req.method == "POST":
            body = {"btw": {"session_id": SIDE, "parent_id": CHAT, "created": True}}
        elif rel == f"/api/sessions/{CHAT}/btw":
            body = {"deleted": 1}
        elif rel == f"/api/sessions/{CHAT}/coach":
            body = {"coach": {"session_id": COACH, "parent_id": CHAT, "finished": False, "result": None, "created": True}}
        else:
            body = {}
        return route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    if rel.endswith("/attachments/download"):
        return route.fulfill(status=200, content_type="image/png", body=PNG)
    if rel == "/api/auth/me":
        body = {"user_id": 1, "via": "token"}
    elif rel == f"/api/sessions/{CHAT}/coach":
        body = {"coach": {"session_id": COACH, "parent_id": CHAT, "finished": False, "result": None}}
    elif rel in (f"/api/sessions/{CHAT}", f"/api/sessions/{SIDE}", f"/api/sessions/{COACH}", f"/api/sessions/{OTHER}"):
        body = HOST.detail(rel.rsplit("/", 1)[1])
    elif any(rel.startswith(f"/api/sessions/{sid}/") for sid in (CHAT, SIDE, COACH, OTHER)):
        body = []
    elif rel == "/api/settings":
        body = {"model": {"preset": "opus"}, "presets": PRESETS}
    elif rel == "/api/sessions":
        body = {"sessions": [], "projects": []}
    elif rel.startswith("/api/usage/provider/"):
        body = {"provider": "claude", "today": {"calls": 1}, "subscription": None, "balance": None}
    elif fulfil_shared(route):
        return
    else:
        UNHANDLED.record(rel)
        body = []
    route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


def box(page: Page, selector: str) -> dict | None:
    found = page.locator(selector)
    return found.first.bounding_box() if found.count() else None


def inside(rect: dict | None, viewport: dict) -> bool:
    return bool(rect) and rect["x"] >= 0 and rect["y"] >= 0 and rect["x"] + rect["width"] <= viewport["width"] + 0.5 and rect["y"] + rect["height"] <= viewport["height"] + 0.5


def drag(page: Page, selector: str, dx: float, dy: float) -> None:
    """Presses in the middle of ``selector`` and moves by ``dx, dy``."""
    rect = box(page, selector)
    assert rect, selector
    x, y = rect["x"] + rect["width"] / 2, rect["y"] + rect["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    for step in range(1, 6):
        page.mouse.move(x + dx * step / 5, y + dy * step / 5)
    page.mouse.up()
    page.wait_for_timeout(120)


def focused_on(page: Page, control: str) -> bool:
    """Whether the keyboard is on the frame's ``control``, given the frame it moved into a moment to draw."""
    try:
        page.wait_for_function(f"() => document.activeElement?.dataset?.side === '{control}'", timeout=2000)
    except Exception:  # noqa: BLE001 - the answer
        return False
    return True


def grab_head(page: Page, dx: float, dy: float) -> None:
    """Moves the window by its head, pressed where nothing else answers a press: on its title, or past
    the tabs when both chats are open."""
    x, y = page.evaluate(
        """() => {
            const head = document.querySelector('.side-window .side-chat-head');
            const title = head.querySelector('.side-chat-title');
            const r = title ? title.getBoundingClientRect() : head.querySelector('[role=tab]:last-child').getBoundingClientRect();
            return title ? [r.x + Math.min(r.width / 2, 40), r.y + r.height / 2] : [r.right + 12, r.y + r.height / 2];
        }"""
    )
    page.mouse.move(x, y)
    page.mouse.down()
    for step in range(1, 6):
        page.mouse.move(x + dx * step / 5, y + dy * step / 5)
    page.mouse.up()
    page.wait_for_timeout(120)


def open_helper(page: Page, phone: bool, action: str) -> None:
    """The chat's own "+" menu, and its helper row: the coach or the side question."""
    page.locator(".chat-main > .composer .plus, .composer .plus").first.click()
    page.locator(f".menu.attach-menu [data-action='{action}']").click()
    page.wait_for_timeout(250 if phone else 150)


def files(page: Page, root: str, kind: str, names: list[str]) -> None:
    """Attaches through the composer's own file picker of the side chat ``kind``."""
    page.locator(f"{root} [data-side-chat={kind}] .composer input[type=file]").first.set_input_files([
        {"name": name, "mimeType": "image/png" if name.endswith(".png") else "text/plain", "buffer": PNG if name.endswith(".png") else b"the oven is at 220"} for name in names
    ])


def drop_and_paste(page: Page, root: str, kind: str) -> None:
    """A text file dropped on the side chat's composer, and a picture pasted into its field."""
    field = f"{root} [data-side-chat={kind}] .composer .composer-field"
    page.locator(field).evaluate(
        """(el, png) => {
            const bytes = Uint8Array.from(atob(png), (c) => c.charCodeAt(0));
            const dropped = new DataTransfer();
            dropped.items.add(new File(['the oven is at 220'], 'dropped.txt', { type: 'text/plain' }));
            for (const type of ['dragenter', 'dragover', 'drop']) el.dispatchEvent(new DragEvent(type, { dataTransfer: dropped, bubbles: true, cancelable: true }));
            const pasted = new DataTransfer();
            pasted.items.add(new File([bytes], 'pasted.png', { type: 'image/png' }));
            el.focus();
            el.dispatchEvent(new ClipboardEvent('paste', { clipboardData: pasted, bubbles: true, cancelable: true }));
        }""",
        base64.b64encode(PNG).decode(),
    )


def send(page: Page, root: str, kind: str, text: str) -> None:
    field = page.locator(f"{root} [data-side-chat={kind}] .composer .composer-field").first
    field.click()
    field.fill(text)
    page.locator(f"{root} [data-side-chat={kind}] .composer .roundbtn.primary").first.click()


def run(browser, lang: str, phone: bool, scheme: str, problems: list[str], *, wide: bool = False) -> None:  # type: ignore[no-untyped-def]
    global HOST
    HOST = Host(lang)
    words = WORDS[lang]
    viewport = {"width": 390, "height": 844} if phone else ({"width": 1920, "height": 1080} if wide else {"width": 1440, "height": 900})
    where = f"{lang} {viewport['width']}px {scheme}"
    say = lambda text: problems.append(f"{where}: {text}")  # noqa: E731
    shot = lambda name: page.screenshot(path=f"{SHOTS}/side-{'phone' if phone else viewport['width']}-{lang}-{scheme}-{name}.png") if SHOTS else None  # noqa: E731
    context = browser.new_context(viewport=viewport, color_scheme=scheme, is_mobile=phone, has_touch=phone, device_scale_factor=2 if phone else 1)
    context.add_init_script("try { if (!sessionStorage.getItem('side-check')) { sessionStorage.setItem('side-check', '1'); for (const k of ['daedalus.sidechat.split', 'daedalus.sidechat.window']) localStorage.removeItem(k); localStorage.setItem('daedalus.session.panel', '0'); } } catch (e) {}")
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/api/**", stub)
    page.goto(f"{BASE}/agents/{CHAT}?token=t&scheme={scheme}&lang={lang}")
    page.wait_for_selector(".composer .roundbtn.primary", timeout=15000)
    if phone:
        run_phone(page, words, viewport, say, shot)
    else:
        run_desktop(page, words, viewport, say, shot, wide)
    if errors:
        say(f"page errors: {errors[:3]}")
    context.close()


def run_desktop(page: Page, words: dict, viewport: dict, say, shot, wide: bool) -> None:  # type: ignore[no-untyped-def]
    docked = ".panel .panel-lower .side-chat-docked"
    if page.locator(".panel").count():
        say("the panel is open before anything asked for it; the check cannot tell who opened it")

    # The coach opens docked in the lower half, opening the closed panel.
    open_helper(page, False, "coach")
    try:
        page.wait_for_selector(f"{docked} [data-side-chat=coach] .composer .composer-field", timeout=10000)
    except Exception:  # noqa: BLE001 - reported
        say("Improve prompt did not open the coach docked in the right panel")
        return
    panel, lower = box(page, ".panel"), box(page, ".panel-lower")
    if not panel or not lower or abs(lower["height"] - panel["height"] / 2) > 12 or abs(lower["y"] + lower["height"] - (panel["y"] + panel["height"])) > 2:
        say(f"the coach is not in the panel's lower half (panel {panel}, lower {lower})")
    if not page.locator(".panel .panel-tabs").is_visible() or not page.locator(".panel .panel-body").is_visible():
        say("the panel's own tabs and page are not above the docked chat")
    title = page.locator(f"{docked} .side-chat-title").inner_text().strip()
    if title != words["coach_title"]:
        say(f"the docked frame is titled {title!r}, not {words['coach_title']!r}")
    page.wait_for_timeout(300)
    shot("coach-docked")

    # The coach's composer takes files and sends them to the coach's own session.
    files(page, docked, "coach", ["mockup.png", "brief.txt"])
    try:
        page.wait_for_function(f"() => document.querySelectorAll('{docked} [data-side-chat=coach] .composer .attachments .attachment').length === 2", timeout=5000)
    except Exception:  # noqa: BLE001 - reported
        say("the coach's composer did not take the two files from its picker")
    send(page, docked, "coach", "match this")
    if not wait_until(page, lambda: any(sid == COACH for sid, _, _ in HOST.uploads)):
        say("the coach's message with files was not sent to the coach's session")
    elif HOST.uploads[-1] != (COACH, "match this", ["mockup.png", "brief.txt"]):
        say(f"the coach's upload carried the wrong words or files: {HOST.uploads[-1]}")

    # The side question joins as a second tab, a conversation at once: no field to fill before it.
    open_helper(page, False, "btw")
    try:
        page.wait_for_selector(f"{docked} [data-side-chat=btw] .btw-empty", timeout=10000)
        page.wait_for_selector(f"{docked} [data-side-chat=btw] .composer .composer-field", timeout=10000)
    except Exception:  # noqa: BLE001 - reported
        say("the side question did not open as an empty conversation with a composer")
        return
    if page.locator(f"{docked} .btw-ask").count():
        say("the side question still opens on a form before its conversation")
    asked = [data for method, rel, data in HOST.posted if rel == f"/api/sessions/{CHAT}/btw" and method == "POST"]
    if asked != [{"question": "", "fresh": False}]:
        say(f"opening the side question asked something ({asked})")
    tabs = page.locator(f"{docked} [role=tab]")
    if tabs.count() != 2 or tabs.nth(1).get_attribute("aria-selected") != "true":
        say(f"both chats open are not two tabs with the side question on top ({tabs.count()})")
    if words["empty"] not in page.locator(f"{docked} [data-side-chat=btw] .btw-empty").inner_text():
        say("the empty side question does not say what it is for")
    if page.evaluate("() => document.activeElement?.closest('[data-side-chat=btw]') === null"):
        say("the side question's composer does not take the keyboard when it opens")
    drop_and_paste(page, docked, "btw")
    try:
        page.wait_for_function(f"() => document.querySelectorAll('{docked} [data-side-chat=btw] .composer .attachments .attachment').length === 2", timeout=5000)
    except Exception:  # noqa: BLE001 - reported
        say(f"the side question's composer did not take a dropped and a pasted file ({page.locator(f'{docked} [data-side-chat=btw] .composer .attachments .attachment').count()})")
    send(page, docked, "btw", words["typed"])
    if not wait_until(page, lambda: any(sid == SIDE for sid, _, _ in HOST.uploads)):
        say("the side question's message with files was not sent to its session")
    elif HOST.uploads[-1] != (SIDE, words["typed"], ["dropped.txt", "pasted.png"]):
        say(f"the side question's upload carried the wrong words or files: {HOST.uploads[-1]}")
    try:
        page.wait_for_selector(f"{docked} [data-side-chat=btw] .chat .msg-wrap", timeout=8000)
    except Exception:  # noqa: BLE001 - reported
        say("the side question's conversation does not show the message it sent")
    page.wait_for_timeout(500)
    shot("btw-docked")
    if [rel for method, rel, data in HOST.posted if words["typed"] in json.dumps(data or {}, ensure_ascii=False)]:
        say("the side question's words also went to the chat")

    # The divider moves the split and is remembered; it never lets a part vanish.
    before = box(page, ".panel-lower")
    drag(page, ".panel-split", 0, -150)
    after = box(page, ".panel-lower")
    if not before or not after or not 130 <= after["height"] - before["height"] <= 170:
        say(f"dragging the divider up did not give the chat that much more room ({before} → {after})")
    stored = page.evaluate("() => localStorage.getItem('daedalus.sidechat.split')")
    if not stored or abs(float(stored) - after["height"] / box(page, ".panel")["height"]) > 0.02:
        say(f"the divider's place is not remembered ({stored})")
    drag(page, ".panel-split", 0, 2000)
    least = box(page, ".panel-lower")
    if not least or least["height"] < 150:
        say(f"the divider let the docked chat shrink away ({least})")
    page.locator(".panel-split").dblclick()
    page.wait_for_timeout(150)

    # The panel's whole height, and back.
    page.locator(f"{docked} [data-side=height]").click()
    page.wait_for_timeout(200)
    full, panel = box(page, ".panel .side-chat-docked.full"), box(page, ".panel")
    if not full or not panel or abs(full["y"] - panel["y"]) > 2 or abs(full["height"] - panel["height"]) > 2:
        say(f"Full height does not give the chat the panel's height ({full}, {panel})")
    if page.locator(".panel .panel-tabs").is_visible():
        say("at full height the panel's tabs still show over the chat")
    if page.locator(".panel .side-chat-docked [data-side=height]").get_attribute("aria-label") != words["half"]:
        say("at full height the control does not offer the lower half back")
    if not focused_on(page, "height"):
        say("the keyboard did not stay on the height control")
    shot("full")
    page.locator(".panel .side-chat-docked [data-side=height]").click()
    page.wait_for_timeout(200)
    if page.locator(".panel.lower-full").count() or not page.locator(".panel .panel-tabs").is_visible():
        say("Lower half did not give the panel its tabs back")

    # Detached: a window over the chat, moved, resized, kept on the screen and remembered.
    sent_before = len(HOST.uploads)
    page.locator(f"{docked} [data-side=place]").click()
    try:
        page.wait_for_selector(".side-window [data-side-chat=btw] .chat .msg-wrap", timeout=5000)
    except Exception:  # noqa: BLE001 - reported
        say("Detach did not carry the conversation into a window")
        return
    if page.locator(".panel .side-chat-docked").count() or page.locator(".panel.has-lower").count():
        say("the detached chat left its part of the panel behind")
    page.wait_for_timeout(400)  # the window rises into place; measured during it, it stands lower
    window = box(page, ".side-window")
    if not inside(window, viewport):
        say(f"the window is not inside the screen ({window})")
    if page.locator(".side-window").get_attribute("aria-label") != words["btw"]:
        say("the window is not named for the chat it shows")
    if page.locator(".side-window [data-side=place]").get_attribute("aria-label") != words["dock"]:
        say("the window offers no way back into the panel")
    if len(HOST.uploads) != sent_before or page.locator(".side-window [data-side-chat=btw] .msg-wrap").count() < 1:
        say("moving the chat lost or repeated its conversation")
    shot("window")
    grab_head(page, -300, -120)
    moved = box(page, ".side-window")
    if not moved or not window or abs(moved["x"] - (window["x"] - 300)) > 3 or abs(moved["y"] - (window["y"] - 120)) > 3:
        say(f"dragging the head did not move the window ({window} → {moved})")
    drag(page, ".side-resize.se", 120, 80)
    grown = box(page, ".side-window")
    if not grown or not moved or abs(grown["width"] - moved["width"] - 120) > 3 or abs(grown["height"] - moved["height"] - 80) > 3 or abs(grown["x"] - moved["x"]) > 1:
        say(f"the corner did not resize the window from its far side ({moved} → {grown})")
    drag(page, ".side-resize.w", -100, 0)
    wider = box(page, ".side-window")
    if not wider or not grown or abs(wider["width"] - grown["width"] - 100) > 3 or abs((wider["x"] + wider["width"]) - (grown["x"] + grown["width"])) > 2:
        say(f"the left edge did not widen the window to the left ({grown} → {wider})")
    drag(page, ".side-resize.n", 0, -5000)
    grab_head(page, 5000, 5000)
    if not inside(box(page, ".side-window"), viewport):
        say(f"the window was pushed off the screen ({box(page, '.side-window')})")
    drag(page, ".side-resize.se", -5000, -5000)
    least = box(page, ".side-window")
    if not least or least["width"] < 319 or least["height"] < 279:
        say(f"the window shrank below a usable size ({least})")
    remembered = json.loads(page.evaluate("() => localStorage.getItem('daedalus.sidechat.window') || 'null'") or "null")
    if not remembered or abs(remembered["width"] - least["width"]) > 1 or abs(remembered["x"] - least["x"]) > 1:
        say(f"the window's place and size are not remembered ({remembered} vs {least})")
    drag(page, ".side-resize.nw", -200, -200)
    shot("window-moved")

    # Escape closes the window's chat (ending the side question), and the coach stays in the window.
    page.locator(".side-window [data-side-chat=btw] .composer .composer-field").click()
    before = len(HOST.posted)
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    if not any(method == "DELETE" and rel == f"/api/sessions/{CHAT}/btw" for method, rel, _ in HOST.posted[before:]):
        say("Escape did not close the side question in the window")
    if page.locator(".side-window [data-side-chat=coach]").count() != 1 or page.locator(".side-window [role=tab]").count():
        say("closing one chat of the window did not leave the other, alone, in it")
    if f"/agents/{CHAT}" not in page.url:
        say(f"the same Escape also left the chat ({page.url})")

    # Re-docked: back in the panel's lower part, at the remembered place of the window next time.
    page.locator(".side-window [data-side=place]").click()
    try:
        page.wait_for_selector(f"{docked} [data-side-chat=coach] .composer .composer-field", timeout=5000)
    except Exception:  # noqa: BLE001 - reported
        say("Dock did not bring the chat back into the panel")
    if page.locator(".side-window").count():
        say("the window stayed after docking")
    if not focused_on(page, "place"):
        say("the keyboard did not follow the dock control into the panel")
    page.keyboard.press("Escape")
    page.wait_for_timeout(200)
    if not page.locator(docked).count():
        say("Escape on the docked chat's own control closed it or the panel")
    shot("redocked")
    page.locator(f"{docked} [data-side=close]").click()
    page.wait_for_timeout(250)
    if page.locator(".side-chat-docked, .side-window").count() or page.locator(".panel.has-lower").count():
        say("closing the last side chat did not give the panel back its whole height")
    if not any(method == "DELETE" and rel == f"/api/sessions/{CHAT}/btw" for method, rel, _ in HOST.posted):
        say("the side question was never ended on the host")


def run_phone(page: Page, words: dict, viewport: dict, say, shot) -> None:  # type: ignore[no-untyped-def]
    sheet = ".sheet.side-chat-sheet"
    open_helper(page, True, "btw")
    try:
        page.wait_for_selector(f"{sheet} [data-side-chat=btw] .composer .composer-field", timeout=10000)
    except Exception:  # noqa: BLE001 - reported
        say("the side question did not open as a sheet with its conversation")
        return
    page.wait_for_timeout(400)
    rect = box(page, sheet)
    if not rect or abs(rect["y"] + rect["height"] - viewport["height"]) > 2 or not 0.5 * viewport["height"] <= rect["height"] <= 0.75 * viewport["height"]:
        say(f"the docked chat is not a bottom sheet over the lower part of the screen ({rect})")
    if page.locator(f"{sheet} [data-side=place]").count():
        say("a phone offers to detach the chat into a window")
    if words["empty"] not in page.locator(f"{sheet} .btw-empty").inner_text():
        say("the phone's side question does not open on its empty conversation")
    shot("sheet")
    files(page, sheet, "btw", ["photo.png"])
    try:
        page.wait_for_function(f"() => document.querySelectorAll('{sheet} [data-side-chat=btw] .composer .attachments .attachment').length === 1", timeout=5000)
    except Exception:  # noqa: BLE001 - reported
        say("the phone's side question did not take a picture")
    send(page, sheet, "btw", words["typed"])
    if not wait_until(page, lambda: HOST.uploads[-1:] == [(SIDE, words["typed"], ["photo.png"])]):
        say(f"the phone's side question did not send its picture ({HOST.uploads})")
    page.locator(f"{sheet} [data-side=height]").click()
    page.wait_for_timeout(400)
    tall = box(page, f"{sheet}.tall")
    if not tall or tall["height"] < 0.85 * viewport["height"]:
        say(f"the full height on a phone is not a tall sheet ({tall})")
    try:
        page.wait_for_selector(f"{sheet} [data-side-chat=btw] .chat .msg-wrap", timeout=8000)
    except Exception:  # noqa: BLE001 - reported
        say("the phone's sheet does not show the message it sent")
    page.wait_for_timeout(400)
    shot("sheet-tall")
    off = page.evaluate("() => document.documentElement.scrollWidth > window.innerWidth + 1")
    if off:
        say("the page scrolls sideways with the sheet open")
    page.locator(f"{sheet} .sheet-head > button[aria-label]").last.click()
    page.wait_for_timeout(400)
    if page.locator(sheet).count():
        say("Close does not close the phone's sheet")
    if not any(method == "DELETE" and rel == f"/api/sessions/{CHAT}/btw" for method, rel, _ in HOST.posted):
        say("closing the phone's sheet did not end the side question on the host")


def run_grid(browser, problems: list[str]) -> None:  # type: ignore[no-untyped-def]
    """A side chat in a pane of the split view. The one panel column is the focused pane's, so a docked
    side chat is in it while its pane has the focus; when another pane takes the focus the chat waits,
    alive and out of sight, and comes back with what was typed in it when its pane is focused again. A
    detached window stays on the screen whichever pane has the focus."""
    global HOST
    HOST = Host("en")
    say = lambda text: problems.append(f"split view: {text}")  # noqa: E731
    context = browser.new_context(viewport={"width": 1600, "height": 900}, color_scheme="dark")
    grid = {"columns": [{"panes": [CHAT], "width": 0.5, "split": 0.5}, {"panes": [OTHER], "width": 0.5, "split": 0.5}], "focus": CHAT, "zoom": None}
    context.add_init_script(f"try {{ sessionStorage.setItem('daedalus.split', {json.dumps(json.dumps(grid))}); for (const k of ['daedalus.sidechat.split', 'daedalus.sidechat.window']) localStorage.removeItem(k); localStorage.setItem('daedalus.session.panel', '0'); }} catch (e) {{}}")
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/api/**", stub)
    page.goto(f"{BASE}/agents/{CHAT}?token=t&scheme=dark&lang=en")
    page.wait_for_selector(f".split-cell[data-pane='{CHAT}'] .composer .roundbtn.primary", timeout=15000)
    mine = f".split-cell[data-pane='{CHAT}']"
    docked = ".split-panel .panel .panel-lower .side-chat-docked"
    page.locator(f"{mine} .composer .plus").first.click()
    page.locator(".menu.attach-menu [data-action='coach']").click()
    try:
        page.wait_for_selector(f"{docked} [data-side-chat=coach] .composer .composer-field", timeout=10000)
    except Exception:  # noqa: BLE001 - reported
        say("the coach did not open docked in the grid's panel")
        context.close()
        return
    page.locator(f"{docked} [data-side-chat=coach] .composer .composer-field").first.fill("keep this draft")
    page.locator(f".split-cell[data-pane='{OTHER}'] .chat-scroll").click(position={"x": 30, "y": 30})
    page.wait_for_timeout(500)
    print("focus on the other pane:", page.url, "docked", page.locator(".side-chat-docked").count())
    if f"/agents/{OTHER}" not in page.url or page.locator(".side-chat-docked").count():
        say("the first pane's docked coach stayed in the panel after the other pane took the focus")
    page.locator(f"{mine} .chat-scroll").click(position={"x": 30, "y": 30})
    try:
        page.wait_for_selector(f"{docked} [data-side-chat=coach] .composer .composer-field", timeout=5000)
        kept = page.locator(f"{docked} [data-side-chat=coach] .composer .composer-field").first.inner_text().strip()
    except Exception:  # noqa: BLE001 - reported
        kept = None
    print("focus back:", page.url, "draft", repr(kept))
    if kept != "keep this draft":
        say(f"the coach did not come back with its pane's focus and its draft ({kept!r})")
    # Detached, it is a window over the page, whichever pane has the focus.
    page.locator(f"{docked} [data-side=place]").click()
    page.wait_for_selector(".side-window", timeout=5000)
    page.locator(f".split-cell[data-pane='{OTHER}'] .chat-scroll").click(position={"x": 30, "y": 30})
    page.wait_for_timeout(500)
    if not page.locator(".side-window").count():
        say("the detached coach closed when another pane took the focus")
    if errors:
        say(f"page errors: {errors[:3]}")
    context.close()


def main() -> int:
    expect_app(BASE)
    problems: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM if Path(CHROMIUM).exists() else None)
        for lang in ("en", "ru"):
            for phone in (False, True):
                run(browser, lang, phone, "dark", problems)
        run_grid(browser, problems)
        if SHOTS:
            for lang in ("en", "ru"):
                run(browser, lang, False, "light", problems, wide=True)
                run(browser, lang, True, "light", problems)
            run(browser, "ru", False, "dark", problems, wide=True)
        browser.close()
    for problem in problems:
        print("FAIL", problem)
    if not problems:
        print("side chats: all checks passed")
    return len(problems) + UNHANDLED.report()


if __name__ == "__main__":
    raise SystemExit(main())
