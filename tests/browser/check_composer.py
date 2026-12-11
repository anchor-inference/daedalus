"""Drive the composer in a real browser and refuse what does not behave.

The composer's one circle has a unit test for what it means (miniapp/src/composer.test.ts); this is
the part that only exists once it is drawn against a host: a message goes out and the primary is
Send; while a run is on an empty pill is Stop and a written one is queued for after the turn with no
choice asked, appearing as a card above the pill whose Steer hands it to the run now and whose ×
withdraws it, with Stop still beside the circle; a tool call the policy refused is a card in the pill's
place whose Allow once (Enter, or y) spends the key, whose middle answer allows similar calls in the
project where the host keeps such a rule and in the chat where it does not, and the agent's ask for the
operator's Chrome is the same card naming that Chrome with the consent summary; the agent's question is a card whose answer the circle sends
as Reply; the model list opens from inside the pill and a pick reaches the host; and while another
model stands in the selector says so and offers the way back.

The host is a stub in this file with the state a real one would hold — the session's status, the
queue, what was posted — so every step can be read back as the request the app made.

    cd miniapp && npm run build
    mkdir -p /tmp/app-root/app && cp -r dist/* /tmp/app-root/app/
    python3 tests/browser/serve_app.py 8163 /tmp/app-root &
    APP_URL=http://127.0.0.1:8163/app python3 tests/browser/check_composer.py

Exit 0 when every step holds.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from api_stub import (  # noqa: E402
    DEFAULT_APP,
    GATES,
    Unhandled,
    expect_app,
    field_text,
    folders,
    fulfil_shared,
)
from event_feed import EventFeed  # noqa: E402

UNHANDLED = Unhandled()
BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
SESSION = "sess-1"
CONFIGURED = "claude-opus-5"
STANDBY = "deepseek-flash"

PRESETS = {
    "local.model": {"provider": "local", "model": "local-model", "label": "Local model", "thinking": False, "reasoning_effort": "", "images": True, "context_window": 128000, "max_output_tokens": 16384},
    "opus": {"provider": "claude", "model": CONFIGURED, "label": "Claude Opus 5", "thinking": True, "reasoning_effort": "high", "images": True, "context_window": 200000, "max_output_tokens": 32000},
    "flash": {"provider": "deepseek", "model": STANDBY, "label": "DeepSeek Flash", "thinking": False, "reasoning_effort": "", "images": False, "context_window": 128000, "max_output_tokens": 16384},
}


# A one-pixel PNG, for a screenshot pasted into the composer.
PIXEL = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
)


def message(seq: int, role: str, text: str, **over: object) -> dict:
    return {"role": role, "summary": False, "internal": False, "origin": "operator" if role == "user" else "", "seq": seq, "compaction": None, "headline": "", "text": text, "thinking": "", "tool_calls": [], "tool_results": [], "created_at": f"2026-09-18T12:00:{seq % 60:02d}+00:00", "model": "", "provider": "", "fallback": None, **over}


class Host:
    """What the invented host holds, and what the app asked of it."""

    def __init__(self) -> None:
        self.status = "idle"
        self.error = ""
        self.queue: list[dict] = []
        self.posted: list[tuple[str, str, dict | None]] = []
        self.pending: dict | None = None
        self.fallback: dict | None = None
        self.thinking = True
        self.effort = "high"
        # What each level is sent as, per preset, as the host's settings say it; empty names no mapping.
        self.effort_levels: dict[str, dict[str, str]] = {}
        self.messages = [message(101, "user", "Check the run and tell me what the log says."), message(102, "assistant", "One slow query on the events table; the plan is below.")]
        self.steer_route = True
        self.n = 0
        self.yagni = False
        self.bypass = False
        # How many times the app has read the session: a re-read is what once wiped a picked answer.
        self.reads = 0
        # The request "Allow similar" has a family for, and the other open ones that family answers.
        self.similar_key = ""
        self.covered: list[str] = []
        self.server_key = ""
        # The request a project-wide rule may answer, and whether the host then refuses it anyway.
        self.project_key = ""
        self.project_refuses = False
        # The keys of the requests the host still holds open; the app offers a refusal only while its
        # key is here, as the real host's detail says.
        self.open: list[str] = []

    def detail(self) -> dict:
        return {
            "id": SESSION, "title": "A session", "status": self.status, "error": self.error, "run_id": "r1" if self.status == "running" else None, "workspace": "/workspace",
            "workspace_name": "ws", "workspace_own": True, "workspace_sessions": [], "pending": self.pending, "model": "Claude Opus 5", "provider": "claude",
            "project": {"id": "p", "name": "Project", "folders": folders("/workspace"), "settings": {"snapshots": True}},
            "configured_model": CONFIGURED, "effective_model": STANDBY if self.fallback else CONFIGURED, "fallback": self.fallback,
            "thinking": self.thinking, "reasoning_effort": self.effort, "yagni": self.yagni, "bypass": self.bypass, "brief": "",
            "tools_off": [], "loop": None, "services": [], "subagents": [], "usage": {}, "context": {"tokens": 42000, "window": 200000, "messages": 38, "summaries": 1, "operator_turns": 6},
            "messages": self.messages, "open_approvals": list(self.open),
        }

    def answered(self, *keys: str) -> None:
        self.open = [k for k in self.open if k not in keys]

    def refuse(self, key: str) -> None:
        self.open.append(key)
        self.messages = self.messages + [
            message(103, "assistant", "", tool_calls=[{"id": "c_rm", "name": "Exec", "arguments": {"command": "rm -rf build"}}]),
            message(104, "tool", "", tool_results=[{"id": "c_rm", "content": f"refused by policy: destructive command.\nApproval key: {key}", "is_error": True}]),
        ]

    def ask_chrome(self, key: str) -> None:
        """The agent's ask to work in the operator's Chrome, waiting on their card."""
        self.open.append(key)
        self.messages = self.messages + [
            message(103, "assistant", "", tool_calls=[{"id": "c_chrome", "name": "BrowserAskOperatorChrome", "arguments": {"reason": "open anchorinference signed in as you"}}]),
            message(104, "tool", "", tool_results=[{"id": "c_chrome", "content": f"Waiting for the operator: asked to work in their Chrome «Work». Approval key: {key}. End your turn now.", "is_error": True}]),
        ]


HOST = Host()


def upload(route) -> None:  # type: ignore[no-untyped-def]
    """``POST /upload``, a message with files. The body is multipart and binary, so it is read as
    bytes, and only for what the card needs: the message's id and the files' names, which is what
    the host's card quotes back."""
    req = route.request
    rel = f"/api/sessions/{SESSION}/upload"
    raw = req.post_data_buffer.decode("utf-8", "replace") if req.post_data_buffer else ""
    ident = re.search(r'name="client_message_id"\r\n\r\n([^\r]*)', raw)
    names = re.findall(r'name="files"; filename="([^"]*)"', raw)
    item_id = ident.group(1) if ident else "q_upload"
    HOST.posted.append((req.method, rel, {"client_message_id": item_id, "files": names}))
    if HOST.status == "running":
        HOST.queue.append({"id": item_id, "kind": "follow_up", "text": "", "files": names, "queued_at": "2026-09-18T12:01:00+00:00"})
    receipt = {"status": "queued" if HOST.status == "running" else "consumed"}
    route.fulfill(status=200, content_type="application/json", body=json.dumps({"run_id": "r2", "files": names, "receipt": receipt}))


def stub(route) -> None:  # type: ignore[no-untyped-def]
    req = route.request
    url = req.url
    path = url.split("?", 1)[0]
    rel = path[path.index("/api/"):]
    body: object
    if rel.endswith("/stream"):
        return route.fulfill(status=200, content_type="text/event-stream", body="event: hello\ndata: {}\n\n")
    if req.method != "GET":
        if rel == f"/api/sessions/{SESSION}/upload":
            return upload(route)
        data = json.loads(req.post_data) if req.post_data else None
        HOST.posted.append((req.method, rel, data))
        if rel == f"/api/sessions/{SESSION}/messages":
            if HOST.status == "running":
                # The host keys a queued message by the client's id, which is what the card's
                # buttons quote back.
                HOST.n += 1
                kind = "steer" if (data or {}).get("steer") else "follow_up"
                item_id = str((data or {}).get("client_message_id") or f"q_{HOST.n:04d}")
                HOST.queue.append({"id": item_id, "kind": kind, "text": str((data or {}).get("text", "")), "queued_at": "2026-09-18T12:01:00+00:00"})
            receipt = {"status": "queued" if HOST.status == "running" else "consumed"}
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"run_id": "r2", "receipt": receipt}))
        if rel.startswith(f"/api/sessions/{SESSION}/steer/") and req.method == "POST":
            sid = rel.rsplit("/", 1)[1]
            waiting = [q for q in HOST.queue if q["id"] == sid and q["kind"] == "follow_up"]
            if not waiting:
                return route.fulfill(status=409, content_type="application/json", body=json.dumps({"detail": "that message has already reached the agent"}))
            waiting[0]["kind"] = "steer"
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"steered": True}))
        if rel.startswith(f"/api/sessions/{SESSION}/steer/"):
            sid = rel.rsplit("/", 1)[1]
            gone = [q for q in HOST.queue if q["id"] == sid]
            HOST.queue = [q for q in HOST.queue if q["id"] != sid]
            if not gone:
                return route.fulfill(status=409, content_type="application/json", body=json.dumps({"detail": "that message has already reached the agent"}))
            # The host answers a withdrawal with the words whole, which the card's Edit puts back in the field.
            # The name is not `message`: assigned anywhere in this handler, that name became local to all
            # of it and the retry branch below called a dict that was never bound, so every retry and
            # revert raised UnboundLocalError inside the route and the page was left waiting.
            withdrawn = {"id": sid, "text": gone[0]["text"], "files": gone[0].get("files", [])}
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"deleted": True, "message": withdrawn}))
        if rel == f"/api/sessions/{SESSION}/policy/grant-similar":
            key = str((data or {}).get("key") or "")
            resolved = [key, *HOST.covered] if key == HOST.similar_key else []
            HOST.answered(*resolved)
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"key": key, "similar": {"label": "rm*"}, "resolved": resolved, "approves": [], "standing": []}))
        if rel == f"/api/sessions/{SESSION}/policy/grant-project":
            key = str((data or {}).get("key") or "")
            if HOST.project_refuses:
                return route.fulfill(status=400, content_type="application/json", body=json.dumps({"detail": "the question 'git.force_push' is always asked again in each chat; allow it once, or for this chat"}))
            resolved = [key, *HOST.covered] if key == HOST.project_key else []
            HOST.answered(*resolved)
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"key": key, "rule": {"id": "r1", "label": "rm*"}, "resolved": resolved, "approves": [], "rules": []}))
        if rel == f"/api/sessions/{SESSION}/policy/grant-server":
            key = str((data or {}).get("key") or "")
            HOST.answered(key)
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"key": key, "server": "mobile-mcp", "resolved": [key], "approves": [], "standing": []}))
        if rel in (f"/api/sessions/{SESSION}/policy/grant", f"/api/sessions/{SESSION}/policy/refuse"):
            HOST.answered(str((data or {}).get("key") or ""))
            return route.fulfill(status=200, content_type="application/json", body="{}")
        if rel == f"/api/sessions/{SESSION}/stop":
            HOST.status = "idle"
            return route.fulfill(status=200, content_type="application/json", body="{}")
        if rel == f"/api/sessions/{SESSION}/answer":
            HOST.pending = None
            HOST.status = "running"
            return route.fulfill(status=200, content_type="application/json", body="{}")
        if rel == f"/api/sessions/{SESSION}/model":
            if isinstance(data, dict) and "thinking" in data:
                HOST.thinking = bool(data["thinking"])
            if isinstance(data, dict) and data.get("reasoning_effort"):
                HOST.effort = str(data["reasoning_effort"])
                HOST.thinking = bool(data.get("thinking", True))
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"model": "DeepSeek Flash", "thinking": HOST.thinking, "reasoning_effort": HOST.effort}))
        if rel == f"/api/sessions/{SESSION}/bypass":
            HOST.bypass = bool((data or {}).get("on"))
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"bypass": HOST.bypass, "keeps": ["host.own_containers"]}))
        if rel == f"/api/sessions/{SESSION}/yagni":
            HOST.yagni = bool((data or {}).get("on"))
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"yagni": HOST.yagni}))
        if rel in (f"/api/sessions/{SESSION}/retry", f"/api/sessions/{SESSION}/revert"):
            seq = int(data["seq"])
            through = max(m["seq"] for m in HOST.messages)
            before = len(HOST.messages)
            HOST.messages = [m for m in HOST.messages if m["seq"] < seq]
            dropped = before - len(HOST.messages)
            if rel.endswith("/retry"):
                HOST.messages.append(message(through + 1, "assistant", "Replacement answer"))
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"seq": seq, "through": through, "dropped": dropped, "workspace_restored": False, "untouched": []}))
        return route.fulfill(status=200, content_type="application/json", body="{}")
    if rel == "/api/auth/me":
        body = {"user_id": 1, "via": "token"}
    elif rel == f"/api/sessions/{SESSION}/steer":
        if not HOST.steer_route:
            return route.fulfill(status=404, content_type="application/json", body=json.dumps({"detail": "Not Found"}))
        body = HOST.queue
    elif rel == f"/api/sessions/{SESSION}":
        HOST.reads += 1
        body = HOST.detail()
    elif rel.startswith(f"/api/sessions/{SESSION}/policy/similar/"):
        key = rel.rsplit("/", 1)[1]
        body = {"similar": {"tool": "Exec", "rule": "shell.rm_workspace", "kind": "prefix", "value": "rm", "hosts": [], "label": "rm*"} if key == HOST.similar_key else None,
                "server": {"name": "mobile-mcp", "hours": [1, 2, 6, 12, 0], "default_hours": 6} if key == HOST.server_key else None,
                "project": {"available": True, "project": {"id": "p", "name": "Project"}} if key == HOST.project_key else {"available": False, "reason": "no family"}}
    elif rel.startswith(f"/api/sessions/{SESSION}/"):
        body = []
    elif rel == "/api/settings":
        body = {"model": {"preset": "opus"}, "presets": PRESETS, "effort_levels": HOST.effort_levels}
    elif rel == "/api/sessions":
        body = {"sessions": [], "projects": []}
    elif rel.startswith("/api/usage/provider/"):
        body = {"provider": "claude", "today": {"calls": 4}, "subscription": None, "balance": None}
    elif fulfil_shared(route):
        return
    else:
        UNHANDLED.record(rel)
        body = []
    route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


def open_page(context, phone: bool = False, lang: str = "en", native: bool = True) -> Page:  # type: ignore[no-untyped-def]
    """``native=False`` is a host without native mode, for the checks that count the picker's providers."""
    page = context.new_page()
    page.route("**/api/**", stub)
    if not native:
        page.route("**/api/native/status", lambda route: route.fulfill(status=404, content_type="application/json", body="{}"))
    page.goto(f"{BASE}/agents/{SESSION}?token=t&scheme=dark&lang={lang}")
    # A request waiting on the operator takes the pill's place, circle and all.
    page.wait_for_selector(".composer .roundbtn.primary, .composer .approval-card", timeout=15000)
    page.wait_for_timeout(400)
    return page


def primary(page: Page) -> str:
    return page.locator(".composer .roundbtn.primary").get_attribute("data-action") or ""


def field(page: Page):  # type: ignore[no-untyped-def]
    return page.locator(".composer .composer-field")


def posts(kind: str, method: str | None = None) -> list[tuple[str, str, dict | None]]:
    return [p for p in HOST.posted if p[1].endswith(kind) and (method is None or p[0] == method)]


def reached(page: Page, kind: str, before: int, what: str, problems: list[str], method: str | None = None) -> bool:
    """Wait until the request a press makes has reached the host, rather than for a fixed time.

    The host here is shared state the check changes between steps (the session's status, its
    question). A request the app sent after a fixed wait ran out — a loaded machine is enough — was
    answered in the next step instead, and flipped that step's state under it: a stop that arrived
    after the check had set the session running again made it idle, and the reloaded page waited
    fifteen seconds for a Stop that could not come. Every press whose request changes that state is
    followed by this, so the next step starts from the state it set. Ten seconds is a missing
    request, and says so, instead of a stall somewhere later."""
    deadline = time.monotonic() + 10
    while len(posts(kind, method)) <= before:
        if time.monotonic() > deadline:
            problems.append(f"{what}: the request never reached the host")
            return False
        page.wait_for_timeout(50)
    return True


def desktop(browser) -> list[str]:  # type: ignore[no-untyped-def]
    problems: list[str] = []
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
    context.add_init_script("try { localStorage.setItem('daedalus.session.panel', '0'); } catch (e) {}")
    page = open_page(context)
    # Nothing left over from an earlier run: the draft this check writes is the one it reads back.
    page.evaluate("() => localStorage.removeItem('daedalus.draft.sess-1')")

    # Idle: the circle is Send, disabled until there is something to send.
    print("idle primary:", primary(page), "disabled:", page.locator(".composer .roundbtn.primary").is_disabled())
    if primary(page) != "send" or not page.locator(".composer .roundbtn.primary").is_disabled():
        problems.append("at rest the circle is not a disabled Send")
    box = page.locator(".composer-box").bounding_box()
    print("card at rest:", box)
    if not box:
        problems.append("the composer card is missing")
    field(page).fill("a")
    page.wait_for_timeout(100)
    typed_box = page.locator(".composer-box").bounding_box()
    if box and typed_box and abs(box["y"] - typed_box["y"]) > 1:
        problems.append("typing the first character moved the idle composer")
    field(page).fill("")
    if not page.locator(".composer .model-select").count() or "Opus" not in page.locator(".composer .model-select").inner_text():
        problems.append("the model selector is not in the pill")
    if not page.locator(".composer .ctx-ring").count():
        problems.append("the context in use is not in the pill")
    ring = page.locator(".composer .ctx-ring").get_attribute("title") or ""
    if "21%" not in ring or "38" not in ring:
        problems.append(f"the context's tooltip does not carry the numbers ({ring!r})")
    # The context is its number: an unlabelled partial circle at rest read as a spinner.
    if page.locator(".composer .ctx-ring").inner_text().strip() != "21%":
        problems.append("the context in use does not say its percentage")
    if page.locator(".composer .ctx-ring svg").count():
        problems.append("the context still draws a ring beside its number")
    if page.locator(".composer .effort-select").count():
        problems.append("effort must share the model selector, not a separate composer button")
    if "high" not in page.locator(".composer .model-effort").inner_text().lower():
        problems.append("the current effort is not on the chip")

    page.locator(".composer .plus").click()
    page.wait_for_selector(".menu.attach-menu", timeout=5000)
    plus_menu = page.locator(".menu.attach-menu").bounding_box()
    plus_btn = page.locator(".composer .plus").bounding_box()
    print("plus menu:", plus_menu)
    if not plus_menu or plus_menu["width"] > 360:
        problems.append(f"the plus menu is stretched ({plus_menu})")
    if plus_menu and plus_btn and plus_menu["y"] + plus_menu["height"] > plus_btn["y"] + 4:
        problems.append("the plus menu did not open upward")
    page.keyboard.press("Escape")
    page.wait_for_timeout(200)

    # Typing: Shift+Enter is a new line, Enter sends, the draft is remembered while it is being written.
    field(page).click()
    field(page).type("first line")
    page.keyboard.press("Shift+Enter")
    field(page).type("second line")
    if field_text(field(page)) != "first line\nsecond line":
        problems.append(f"Shift+Enter did not insert a line ({field_text(field(page))!r})")
    if primary(page) != "send" or page.locator(".composer .roundbtn.primary").is_disabled():
        problems.append("with a draft the circle is not an enabled Send")
    two = page.locator(".composer-box").bounding_box()
    if not two or two["height"] <= box["height"]:
        problems.append("the pill did not grow with a second line")
    # The draft is stored after a pause in typing; wait for it rather than for a guess at the pause.
    try:
        page.wait_for_function("() => localStorage.getItem('daedalus.draft.sess-1') === 'first line\\nsecond line'", timeout=10000)
    except Exception:  # noqa: BLE001 - read back and reported below
        pass
    stored = page.evaluate("() => localStorage.getItem('daedalus.draft.sess-1')")
    if stored != "first line\nsecond line":
        problems.append(f"the draft was not remembered ({stored!r})")
    page.reload()
    page.wait_for_selector(".composer .composer-field", timeout=15000)
    page.wait_for_timeout(300)
    if field_text(field(page)) != "first line\nsecond line":
        problems.append(f"the draft did not come back after a reload ({field_text(field(page))!r})")
    field(page).click()
    page.keyboard.press("Enter")
    reached(page, "/messages", 0, "Enter", problems)
    page.wait_for_function("() => document.querySelector('.composer .composer-field')?.textContent === ''")
    sent = posts("/messages")
    print("sent:", sent)
    first_id = sent[0][2].get("client_message_id") if len(sent) == 1 else None
    if len(sent) != 1 or sent[0][2].get("text") != "first line\nsecond line" or not first_id or len(first_id) > 64:
        problems.append(f"Enter did not send the draft as a message ({sent})")
    if field_text(field(page)) != "":
        problems.append("the field was not cleared after sending")
    if page.evaluate("() => localStorage.getItem('daedalus.draft.sess-1')"):
        problems.append("the stored draft was not cleared after sending")

    # A run is on: an empty pill is Stop; a written one is queued for after the turn, with no choice
    # asked, and becomes a card whose Steer hands it to the run now and whose × takes it back.
    idle_box = page.locator(".composer-box").bounding_box()
    HOST.status = "running"
    page.reload()
    page.wait_for_selector(".composer .roundbtn.primary[data-action='stop']", timeout=15000)
    print("running primary:", primary(page))
    running_box = page.locator(".composer-box").bounding_box()
    if idle_box and running_box and abs(idle_box["height"] - running_box["height"]) > 1:
        problems.append("changing Send to Stop resized the composer")
    field(page).click()
    field(page).type("also look at the log")
    if primary(page) != "queue":
        problems.append(f"a draft during a run is {primary(page)!r}, not queue")
    page.wait_for_timeout(100)
    queue_box = page.locator(".composer-box").bounding_box()
    if running_box and queue_box and abs(running_box["y"] - queue_box["y"]) > 1:
        problems.append("typing during a run moved the composer")
    if page.locator(".composer-foot").count():
        problems.append("a dynamic footer still changes the composer's height")
    circle = page.locator(".composer .roundbtn.primary")
    hint = circle.get_attribute("title") or ""
    if circle.is_disabled() or "Queue after this turn" not in hint:
        problems.append(f"a running draft is not ready to queue ({hint!r}, disabled={circle.is_disabled()})")
    if page.locator("[aria-label='Message actions'], [role='menuitem']").count():
        problems.append("a delivery menu is still offered beside the circle")
    stop_aside = page.locator(".composer .stop-aside")
    if stop_aside.count() != 1 or not stop_aside.is_visible() or stop_aside.get_attribute("aria-label") != "Stop the run":
        problems.append("with a draft written during a run, Stop is no longer within reach")
    page.keyboard.press("Enter")
    reached(page, "/messages", 1, "Enter during a run", problems)
    page.wait_for_selector(".composer .steer", timeout=5000)
    queued = posts("/messages")[-1]
    print("queued:", queued)
    queued_id = queued[2].get("client_message_id")
    if queued[2].get("text") != "also look at the log" or queued[2].get("follow_up") is not True or queued[2].get("steer") or queued[2].get("expected_running") is not True or not queued_id or queued_id == first_id:
        problems.append(f"Enter during a run did not queue a follow-up ({queued})")
    card = page.locator(".composer .steer")
    if card.count() != 1 or "also look at the log" not in card.inner_text() or card.get_attribute("data-kind") != "follow_up":
        problems.append("the queued message is not a follow-up card above the pill")
    if page.locator(".msg.user", has_text="also look at the log").count():
        problems.append("the queued message is drawn twice: as its card and as a bubble in the conversation")
    if primary(page) != "stop":
        problems.append(f"after queuing, the circle is {primary(page)!r}, not stop")
    steer_now = card.locator(".steer-now")
    if steer_now.count() != 1 or steer_now.inner_text().strip() != "Steer":
        problems.append("the queued card offers no Steer")
    steer_now.click()
    reached(page, f"/steer/{queued_id}", 0, "the card's Steer", problems, method="POST")
    page.wait_for_selector(".composer .steer[data-kind='steer']", timeout=5000)
    if card.locator(".steer-now").count() or "will be read on the next step" not in card.inner_text():
        problems.append(f"a steered card does not say it is read at the next step ({card.inner_text()!r})")
    card.locator(".steer-x").click()
    reached(page, f"/steer/{queued_id}", 0, "the card's ×", problems, method="DELETE")
    page.wait_for_timeout(100)
    if page.locator(".composer .steer").count():
        problems.append("the card stayed after its × was pressed")
    # Queued, steered, withdrawn before the next step: the words never reached the agent, so nothing
    # in the conversation may say they were sent. The bubble drawn while sending used to come back
    # here, waiting for a transcript row a withdrawn message never gets.
    page.wait_for_timeout(300)
    if page.locator(".msg.user", has_text="also look at the log").count():
        problems.append("a message withdrawn after Steer is still drawn in the conversation as sent")

    # Edit takes a waiting message back into the field: the card goes, the words are the draft again,
    # and nothing is left in the conversation.
    field(page).fill("rename the column first")
    before_edit = len(posts("/messages"))
    page.keyboard.press("Enter")
    reached(page, "/messages", before_edit, "queuing the message to edit", problems)
    page.wait_for_selector(".composer .steer", timeout=5000)
    edited_id = posts("/messages")[-1][2].get("client_message_id")
    edit = page.locator(".composer .steer .steer-edit")
    if edit.count() != 1:
        problems.append("a waiting card offers no Edit")
    else:
        edit.click()
        reached(page, f"/steer/{edited_id}", 0, "the card's Edit", problems, method="DELETE")
        try:
            page.wait_for_function("() => document.querySelector('.composer .composer-field')?.textContent === 'rename the column first'", timeout=3000)
        except Exception:  # noqa: BLE001
            problems.append(f"Edit did not put the words back in the field ({field_text(field(page))!r})")
        if page.locator(".composer .steer").count():
            problems.append("the card stayed after Edit")
        page.wait_for_timeout(300)
        if page.locator(".msg.user", has_text="rename the column first").count():
            problems.append("a message taken back to edit is still drawn in the conversation as sent")
        field(page).fill("")

    # A screenshot pasted from the Windows clipboard during a run, with no words: it waits as a card
    # of its own that names the file, and can still be steered.
    pasted = "{8928C48B-9635-4A10-B7D6-0123456789AB}.png"
    page.locator(".composer input[type=file][multiple]").first.set_input_files({"name": pasted, "mimeType": "image/png", "buffer": PIXEL})
    page.wait_for_selector(".composer .attachment", timeout=5000)
    page.locator(".composer .roundbtn.primary").click()
    reached(page, "/upload", 0, "sending a pasted screenshot during a run", problems, method="POST")
    try:
        page.wait_for_selector(".composer .steer .steer-files", timeout=5000)
        shot = page.locator(".composer .steer", has=page.locator(".steer-files"))
        if pasted not in shot.inner_text() or shot.locator(".steer-now").count() != 1:
            problems.append(f"the queued screenshot's card does not name the file or offer Steer ({shot.inner_text()!r})")
        shot.locator(".steer-x").click()
        page.wait_for_timeout(150)
    except Exception:  # noqa: BLE001
        cards = page.locator(".composer .steer").all_inner_texts()
        problems.append(f"a screenshot sent during a run has no card saying it carries a file (cards: {cards}, queue: {HOST.queue})")

    field(page).fill("after this run")
    before_queue = len(posts("/messages"))
    page.locator(".composer .roundbtn.primary").click()
    reached(page, "/messages", before_queue, "the circle during a run", problems)
    page.wait_for_function("() => document.querySelector('.composer .composer-field')?.textContent === ''")
    queued = posts("/messages")[-1][2]
    if queued.get("follow_up") is not True or queued.get("steer") is True:
        problems.append(f"the circle during a run did not queue a follow-up ({queued})")

    # Ctrl+Shift+S stops the run, after the confirm.
    field(page).click()
    page.keyboard.press("Control+Shift+S")
    page.wait_for_selector(".dialog", timeout=5000)
    page.locator(".dialog .btn.danger").click()
    reached(page, "/stop", 0, "the stop shortcut", problems)
    HOST.status = "idle"

    # A host without the route: no cards, no complaints.
    HOST.steer_route = False
    HOST.status = "running"
    page.reload()
    page.wait_for_selector(".composer .roundbtn.primary[data-action='stop']", timeout=15000)
    page.wait_for_timeout(400)
    if page.locator(".composer .steer").count():
        problems.append("a host without the steer route still draws cards")
    HOST.steer_route = True
    HOST.status = "idle"

    # A refused tool call: the dock offers it once; Allow once spends the key.
    HOST.refuse("0123456789ab")
    page.reload()
    page.wait_for_selector(".composer .approval-card", timeout=15000)
    dock = page.locator(".composer .approval-card")
    print("approval dock:", dock.inner_text().replace("\n", " | "))
    if "Exec" not in dock.inner_text() or "rm -rf build" not in dock.inner_text():
        problems.append("the dock does not name the refused call")
    before = len(posts("/policy/grant"))
    page.keyboard.press("y")
    reached(page, "/policy/grant", before, "Allow once", problems)
    page.wait_for_timeout(100)
    granted = posts("/policy/grant")
    print("granted:", granted)
    if not granted or granted[-1][2] != {"key": "0123456789ab"}:
        problems.append(f"the approval did not spend the key ({granted})")
    if page.locator(".composer .approval-card").count():
        problems.append("the dock stayed after the key was spent")
    # The refusal is still in the transcript, and an answered request must not come back from it:
    # this is what kept an approval allowed days before on the screen of every reload.
    page.reload()
    page.wait_for_selector(".composer .roundbtn.primary", timeout=15000)
    page.wait_for_timeout(400)
    if page.locator(".composer .approval-card").count():
        problems.append("a reload brought back the dock of a request already allowed")

    # A refusal the host no longer holds open — answered on another device or in Telegram, or closed
    # because a later run started — is not offered either.
    HOST.messages = HOST.messages[:2]
    HOST.refuse("0badc0ffee00")
    HOST.answered("0badc0ffee00")
    page.reload()
    page.wait_for_selector(".composer .roundbtn.primary", timeout=15000)
    page.wait_for_timeout(400)
    if page.locator(".composer .approval-card").count():
        problems.append("the dock offers a refusal the host says is no longer open")

    # A request the host has no family for offers Allow once only.
    HOST.messages = HOST.messages[:2]
    HOST.refuse("fedcba987654")
    page.reload()
    page.wait_for_selector(".composer .approval-card", timeout=15000)
    page.wait_for_timeout(400)
    if page.locator(".composer .approval-card [data-action='allow-similar']").count():
        problems.append("the dock offers Allow similar for a request with no family")

    # A request with a family: the button says what "similar" means, and pressing it grants the
    # family and answers the open requests it covers, so the dock does not come back for them.
    HOST.messages = HOST.messages[:2]
    HOST.similar_key = "0a1b2c3d4e5f"
    HOST.covered = ["5f4e3d2c1b0a"]
    HOST.refuse("5f4e3d2c1b0a")
    HOST.messages = HOST.messages + [
        message(105, "assistant", "", tool_calls=[{"id": "c_rm2", "name": "Exec", "arguments": {"command": "rm -rf dist"}}]),
        message(106, "tool", "", tool_results=[{"id": "c_rm2", "content": "refused by policy: destructive command.\nApproval key: 0a1b2c3d4e5f", "is_error": True}]),
    ]
    HOST.open.append("0a1b2c3d4e5f")
    page.reload()
    page.wait_for_selector(".composer .approval-card [data-action='allow-similar']", timeout=15000)
    similar = page.locator(".composer .approval-card [data-action='allow-similar']")
    print("allow similar:", similar.inner_text())
    # The project's rule is not offered for this request (the host says so), so the chat's grant is,
    # and it says so; what "similar" covers is in its title.
    if similar.inner_text().strip() != "Allow similar in this chat" or similar.get_attribute("data-scope") != "chat":
        problems.append(f"the similar button does not say where it allows ({similar.inner_text()!r})")
    if "rm*" not in (similar.get_attribute("title") or ""):
        problems.append(f"the similar button does not say what it covers ({similar.get_attribute('title')!r})")
    before = len(posts("/policy/grant-similar"))
    similar.click()
    reached(page, "/policy/grant-similar", before, "Allow similar", problems)
    page.wait_for_timeout(200)
    asked = posts("/policy/grant-similar")
    if not asked or asked[-1][2] != {"key": "0a1b2c3d4e5f"}:
        problems.append(f"Allow similar did not reach the host with the key ({asked})")
    if page.locator(".composer .approval-card").count():
        problems.append("the dock came back for a request the similar grant answered")
    HOST.similar_key = ""
    HOST.covered = []

    # A request the project may answer for good: the middle button says "in this project" and makes
    # the project's rule; where the host then refuses the project scope, the chat's grant is made instead.
    for refuses in (False, True):
        HOST.messages = HOST.messages[:2]
        HOST.similar_key = HOST.project_key = "9a8b7c6d5e4f"
        HOST.project_refuses = refuses
        HOST.refuse("9a8b7c6d5e4f")
        page.reload()
        page.wait_for_selector(".composer .approval-card [data-action='allow-similar'][data-scope='project']", timeout=15000)
        widen = page.locator(".composer .approval-card [data-action='allow-similar']")
        if widen.inner_text().strip() != "Allow similar in this project":
            problems.append(f"the project button reads {widen.inner_text()!r}")
        before_project, before_chat = len(posts("/policy/grant-project")), len(posts("/policy/grant-similar"))
        widen.click()
        reached(page, "/policy/grant-project", before_project, "Allow similar in this project", problems)
        if posts("/policy/grant-project")[-1][2] != {"key": "9a8b7c6d5e4f"}:
            problems.append(f"the project grant did not carry the key ({posts('/policy/grant-project')[-1:]})")
        if refuses:
            reached(page, "/policy/grant-similar", before_chat, "the chat's grant after the project refused", problems)
            page.wait_for_selector(".toast", timeout=5000)
            if "this chat only" not in page.locator(".toast").last.inner_text():
                problems.append(f"the fallback to the chat's grant is not said ({page.locator('.toast').last.inner_text()!r})")
        elif len(posts("/policy/grant-similar")) != before_chat:
            problems.append("a project grant also made the chat's grant")
        page.wait_for_timeout(300)
        if page.locator(".composer .approval-card").count():
            problems.append(f"the card stayed after the project's answer (refused: {refuses})")
    HOST.similar_key = HOST.project_key = ""
    HOST.project_refuses = False

    # The card's own keys: Enter allows once, Escape refuses and gives the field back the keyboard.
    for key, kind in (("Enter", "/policy/grant"), ("Escape", "/policy/refuse")):
        HOST.messages = HOST.messages[:2]
        HOST.refuse("e5c0e5c0e5c0")
        page.reload()
        page.wait_for_selector(".composer .approval-card", timeout=15000)
        if page.locator(".composer .composer-box").is_visible():
            problems.append("the field is still drawn under the approval card")
        page.evaluate("document.activeElement?.blur()")
        before = len(posts(kind, "POST"))
        page.keyboard.press(key)
        reached(page, kind, before, f"{key} on the card", problems, "POST")
        if posts(kind, "POST")[-1][2] != {"key": "e5c0e5c0e5c0"}:
            problems.append(f"{key} did not answer the card's key ({posts(kind, 'POST')[-1:]})")
        page.wait_for_timeout(200)
        if key == "Escape" and not page.locator(".composer .composer-field").evaluate("el => el === document.activeElement"):
            problems.append("refusing did not give the field back the keyboard")

    # An MCP server's tool asking: "Allow all from <server>" with six hours chosen, and a span changed
    # before the press is the span that reaches the host.
    HOST.messages = HOST.messages[:2]
    HOST.server_key = "3c3c3c3c3c3c"
    HOST.messages = HOST.messages + [
        message(107, "assistant", "", tool_calls=[{"id": "c_tap", "name": "Mcp_MobileMcp_mobile_click_on_screen_at_coordinates", "arguments": {"x": 10, "y": 20}}]),
        message(108, "tool", "", tool_results=[{"id": "c_tap", "content": "needs the operator's approval: an MCP tool that may change or reach the outside world.\nApproval key: 3c3c3c3c3c3c", "is_error": True}]),
    ]
    HOST.open.append("3c3c3c3c3c3c")
    page.reload()
    page.wait_for_selector(".composer .approval-card [data-action='allow-server']", timeout=15000)
    grant = page.locator(".composer .approval-card [data-action='allow-server']")
    print("allow all:", grant.inner_text())
    if "Allow all from mobile-mcp" not in grant.inner_text():
        problems.append(f"the server button does not name the server ({grant.inner_text()!r})")
    if grant.locator(".dropdown-btn").get_attribute("data-value") != "6":
        problems.append("six hours is not the span chosen at first")
    grant.locator(".dropdown-btn").click()
    page.locator("[role='option'][data-value='2']").click()
    before = len(posts("/policy/grant-server"))
    grant.locator("button").first.click()
    reached(page, "/policy/grant-server", before, "Allow all from the server", problems)
    asked = posts("/policy/grant-server")
    if not asked or asked[-1][2] != {"key": "3c3c3c3c3c3c", "hours": 2}:
        problems.append(f"Allow all did not reach the host with the key and the span ({asked})")
    page.wait_for_timeout(200)
    if page.locator(".composer .approval-card").count():
        problems.append("the dock came back for a request the server grant answered")
    HOST.server_key = ""

    # Refusing tells the host as well, so the request is closed wherever else it is shown.
    HOST.messages = HOST.messages[:2]
    HOST.refuse("abcdef012345")
    page.reload()
    page.wait_for_selector(".composer .approval-card", timeout=15000)
    before = len(posts("/policy/refuse"))
    page.keyboard.press("n")
    reached(page, "/policy/refuse", before, "refusing", problems)
    page.wait_for_timeout(100)
    refused = posts("/policy/refuse")
    print("refused:", refused)
    if not refused or refused[-1][2] != {"key": "abcdef012345"}:
        problems.append(f"refusing did not reach the host ({refused})")
    if page.locator(".composer .approval-card").count():
        problems.append("the dock stayed after the call was refused")

    # The agent's ask for the operator's Chrome: a card that names that Chrome, the reason and the
    # consent summary, whose yes is the switch (the host's grant of the key) and offers no "similar".
    HOST.messages = HOST.messages[:2]
    HOST.ask_chrome("c0ffee123456")
    page.reload()
    page.wait_for_selector(".composer .approval-card[data-kind='chrome']", timeout=15000)
    page.wait_for_timeout(300)
    dock = page.locator(".composer .approval-card")
    said = dock.inner_text()
    print("chrome ask:", said.replace("\n", " | "))
    for words in ("The agent asks to work in your Chrome «Work»", "open anchorinference signed in as you", "signed in as you, in a tab group of its own", "Use my Chrome", "Keep the agent's browser"):
        if words not in said:
            problems.append(f"the Chrome ask card does not say {words!r}")
    if dock.locator("[data-action='allow-similar']").count():
        problems.append("the Chrome ask card offers Allow similar")
    before = len(posts("/policy/grant"))
    dock.get_by_role("button", name="Use my Chrome").click()
    reached(page, "/policy/grant", before, "Use my Chrome", problems)
    page.wait_for_timeout(100)
    if posts("/policy/grant")[-1][2] != {"key": "c0ffee123456"}:
        problems.append(f"the Chrome ask's yes did not reach the host with its key ({posts('/policy/grant')[-1:]})")
    if page.locator(".composer .approval-card").count():
        problems.append("the Chrome ask card stayed after the yes")
    # Its own context: the language the address names is remembered, and the steps after this one
    # read English words.
    # The yes above closed the request, and a closed one is offered nowhere; the agent asks again.
    HOST.open.append("c0ffee123456")
    ru_context = page.context.browser.new_context(viewport={"width": 1280, "height": 900})
    ru = open_page(ru_context, lang="ru")
    ru.wait_for_selector(".composer .approval-card[data-kind='chrome']", timeout=15000)
    said = ru.locator(".composer .approval-card").inner_text()
    print("chrome ask (ru):", said.replace("\n", " | "))
    for words in ("Агент просит поработать в вашем Chrome «Work»", "Использовать мой Chrome", "Оставить браузер агента", "под вашими входами"):
        if words not in said:
            problems.append(f"the Russian Chrome ask card does not say {words!r}")
    ru_context.close()

    # The agent's question: a card with the options; the circle reads Reply and sends the answer.
    HOST.messages = HOST.messages[:2]
    HOST.status = "waiting"
    HOST.pending = {"questions": [{"question": "Keep it to the usual 8?", "header": "Length", "options": [{"label": "Top 8", "description": "the usual"}, {"label": "All 14"}], "allow_custom": True}]}
    page.reload()
    page.wait_for_selector(".composer .ask", timeout=15000)
    print("waiting primary:", primary(page))
    if primary(page) != "reply":
        problems.append(f"with a question open the circle is {primary(page)!r}, not reply")
    if page.locator(".composer .ask .ask-opt:not(.other) input[type='radio']").count() != 2:
        problems.append("the question's options are not radio rows in the card")
    page.locator(".composer .ask .ask-opt", has_text="Top 8").click()
    # The session is read again while the operator is still answering — its stream ends and is
    # re-opened, the safety-net poll runs — and each read brings the same question as a new object.
    # The pick must survive that read; it once did not, and Reply then sent nothing. Wait for one.
    reads = HOST.reads
    deadline = time.monotonic() + 30
    while HOST.reads == reads and time.monotonic() < deadline:
        page.wait_for_timeout(100)
    if HOST.reads == reads:
        problems.append("the session was not read again while the question was open")
    page.wait_for_timeout(300)
    if page.locator(".composer .ask .ask-opt.on", has_text="Top 8").count() != 1:
        problems.append("reading the session again dropped the answer the operator had picked")
    before = len(posts("/answer"))
    page.locator(".composer .roundbtn.primary").click()
    reached(page, "/answer", before, "Reply", problems)
    answered = posts("/answer")
    print("answered:", answered)
    if not answered or answered[-1][2] != {"answers": [{"question": "Keep it to the usual 8?", "selected": ["Top 8"], "custom": None}]}:
        problems.append(f"Reply did not send the chosen answer ({answered})")
    HOST.status = "idle"

    # A skill is offered in the slash palette by name; picking it asks the agent to use it in words.
    field(page).fill("/web")
    page.wait_for_selector(".palette .palette-skill", timeout=5000)
    page.locator(".palette .palette-skill").first.click()
    if not field_text(field(page)).startswith(("Use the web-design-reviewer skill", "Используй навык web-design-reviewer")):
        problems.append(f"picking a skill did not name it in the draft ({field_text(field(page))!r})")
    field(page).fill("")

    # The model picker: opens from the pill on its tabs, the model in use marked inside its provider, a
    # pick reaches the host.
    page.reload()
    page.wait_for_selector(".composer .model-select", timeout=15000)
    page.locator(".composer .model-select").click()
    page.wait_for_selector(".model-picker [role=option]", timeout=5000)
    # Three from the key proxy and the gateways, and the three vendors' own clients the stub reports installed.
    tabs = page.locator(".model-picker [role=tab][data-provider]")
    if tabs.count() != 6:
        problems.append(f"the picker has {tabs.count()} provider tabs, not 6")
    page.locator('.model-picker [role=tab][data-provider="claude"]').click()
    if not page.locator(".model-picker [role=option][aria-selected='true']", has_text="Claude Opus 5").count():
        problems.append("the current model is not marked within its provider")
    if page.locator(".model-picker [role=option]", has_text="DeepSeek Flash").count():
        problems.append("another provider's model leaked into this tab")
    page.locator('.model-picker [role=tab][data-provider="local"]').click()
    local = page.locator(".model-picker [role=option]", has_text="Local model")
    if "128,000" not in (local.get_attribute("title") or "") or "128k" not in local.inner_text():
        problems.append("the local preset lost its discovered context window")
    before = len(posts("/model"))
    local.click()
    reached(page, "/model", before, "the local preset", problems)
    if posts("/model")[-1][2] != {"preset": "local.model"}:
        problems.append("the local model was not chosen as a preset")
    # A model picked over a draft is the operator's own choice: the send stays, and nothing asks
    # them to confirm it (it once hid the circle behind "Use current target").
    field(page).fill("a draft written before the pick")
    page.locator(".composer .model-select").click()
    page.wait_for_selector(".model-picker [role=option]")
    before = len(posts("/model"))
    page.locator('.model-picker [role=tab][data-provider="deepseek"]').click()
    page.locator(".model-picker [role=option]", has_text="DeepSeek Flash").click()
    reached(page, "/model", before, "the model pick", problems)
    page.wait_for_timeout(100)
    send = page.locator(".composer .roundbtn.primary")
    if not send.is_visible() or not send.is_enabled():
        problems.append("a model pick over a draft hid or disabled the send button")
    if page.locator(".composer [role=status]", has_text="folder").count():
        problems.append("a model pick over a draft raised the moved-chat notice")
    field(page).fill("")
    picked = posts("/model")
    print("picked:", picked)
    if not picked or picked[-1][2] != {"preset": "flash"}:
        problems.append(f"the pick did not reach the host ({picked})")
    if page.locator(".model-picker").count():
        problems.append("the list stayed open after a pick")
    field(page).click()
    page.keyboard.press("Control+M")
    page.wait_for_selector(".model-picker [role=option]", timeout=5000)
    page.keyboard.press("Escape")
    page.wait_for_timeout(200)
    if page.locator(".model-picker").count():
        problems.append("Escape did not close the model list")

    # The reasoning is a row of the same box, inside the window.
    page.locator(".composer .model-select").click()
    page.wait_for_selector(".model-picker .model-effort-seg", timeout=5000)
    effort_row = page.locator(".model-picker .model-effort-seg").bounding_box()
    if not effort_row or effort_row["x"] < 8 or effort_row["x"] + effort_row["width"] > page.viewport_size["width"] - 7:
        problems.append("the reasoning row is outside the window")
    before = len(posts("/model"))
    page.locator(".model-picker .model-effort-seg [role=radio]", has_text="Max").click()
    reached(page, "/model", before, "the effort pick", problems)
    efforted = [p for p in posts("/model") if isinstance(p[2], dict) and p[2].get("reasoning_effort")]
    print("effort:", efforted[-1] if efforted else None)
    if not efforted or efforted[-1][2] != {"thinking": True, "reasoning_effort": "max"}:
        problems.append(f"the effort pick did not reach the host ({efforted})")
    page.keyboard.press("Escape")
    page.wait_for_timeout(200)

    # The fallback state: the button is amber and names both models; the list offers the way back.
    HOST.fallback = {"from": CONFIGURED, "to": STANDBY, "reason": "rate_limit"}
    page.reload()
    page.wait_for_selector(".composer .model-select.attn", timeout=15000)
    label = page.locator(".composer .model-select").inner_text()
    print("fallback label:", label)
    if "flash" not in label or "opus" not in label:
        problems.append(f"the selector does not say which model stands in for which ({label!r})")
    page.locator(".composer .model-select").click()
    page.wait_for_selector(".model-picker .model-row.restore", timeout=5000)
    before = len(posts("/model"))
    page.locator(".model-picker .model-row.restore").click()
    reached(page, "/model", before, "the way back", problems)
    restored = posts("/model")[-1]
    print("restored:", restored)
    if restored[2] != {"preset": "opus"}:
        problems.append(f"the way back did not pick the configured preset ({restored})")
    HOST.fallback = None
    context.close()
    return problems


def phone(browser) -> list[str]:  # type: ignore[no-untyped-def]
    """The phone's composer: the desktop's card at the bottom of the screen, its field over one row of
    44 px targets — +, the access shield and the model chip at the left, the context, the mic and the
    40 px circle (Send, greyed while the field is empty; never Voice mode) at the right — the same at
    rest and once the field has the reader; the model and the access as sheets, the + as a sheet."""
    problems: list[str] = []
    HOST.status = "idle"
    context = browser.new_context(viewport={"width": 390, "height": 844}, color_scheme="dark", is_mobile=True, has_touch=True)
    page = open_page(context, phone=True)
    card = page.locator(".composer-box").bounding_box()
    row = page.locator(".composer-row").bounding_box()
    if not card or card["x"] < 0 or card["x"] + card["width"] > 391:
        problems.append(f"phone: the card is outside the viewport ({card})")
    elif 844 - (card["y"] + card["height"]) > 24:
        problems.append(f"phone: the composer is not at the bottom ({card})")
    if not row or round(row["height"]) != 44:
        problems.append(f"phone: the controls are not one 44 px row ({row})")
    # Voice mode is a beta with a chat of its own; an ordinary chat offers dictation and nothing more.
    if page.locator('.composer [data-action="voice"], .composer .roundbtn.voice').count():
        problems.append("phone: an ordinary chat's composer still offers Voice mode")
    circle = page.locator('.composer .roundbtn[data-action="send"]')
    box = circle.bounding_box() if circle.count() else None
    if not box or (round(box["width"]), round(box["height"])) != (40, 40):
        problems.append(f"phone: the empty field's circle is not the 40 px Send ({box})")
    elif not circle.is_disabled():
        problems.append("phone: the empty field's Send is live with nothing to send")
    chip = page.locator(".composer .model-select").bounding_box()
    shield = page.locator(".composer .composer-access").bounding_box()
    if not chip or not shield or chip["x"] < shield["x"] + shield["width"] - 1 or chip["x"] > shield["x"] + shield["width"] + 8:
        problems.append(f"phone: the model chip does not stand beside the access shield ({chip}, {shield})")
    if page.locator(".composer .effort-select").count():
        problems.append("phone: effort still occupies a separate composer control")
    fs = page.evaluate("() => getComputedStyle(document.querySelector('.composer .composer-field')).fontSize")
    if fs != "16px":
        problems.append(f"phone: the field is {fs}, which Safari would zoom into")
    field(page).click()
    page.wait_for_timeout(200)
    focused = page.locator(".composer-box").bounding_box()
    if card and focused and round(focused["height"]) != round(card["height"]):
        problems.append(f"phone: the card changes height when the field takes the reader ({card} → {focused})")
    page.locator(".composer .model-select").click()
    page.wait_for_selector(".sheet .model-picker [role=option]", timeout=5000)
    before = len(posts("/model"))
    # Effort is one row of choices in the same box, here a sheet.
    page.locator(".sheet .model-effort-seg button[role='radio']").nth(1).click()
    reached(page, "/model", before, "phone: the effort choice", problems)
    if HOST.effort != "low":
        problems.append("phone: the named effort choice did not reach the host")
    page.keyboard.press("Escape")
    page.wait_for_timeout(200)
    if page.locator(".sheet .model-picker").count():
        problems.append("phone: the model sheet did not close on Escape")
    field(page).fill("Wire the order form to the sheet")
    if page.locator('.composer .roundbtn[data-action="send"]').count() != 1:
        problems.append("phone: a typed draft does not turn the circle into Send")
    # The mic stays beside Send with a typed draft (and with an attachment), inside the screen.
    mic = page.locator(".composer .composer-tools > .mic")
    if mic.count():
        box = mic.bounding_box()
        width = page.evaluate("innerWidth")
        if not mic.is_visible() or not box or box["x"] < 0 or box["x"] + box["width"] > width:
            problems.append(f"phone: the mic is not beside a typed draft on the screen ({box})")
    page.locator(".composer .iconbtn.plus").click()
    page.wait_for_selector(".sheet .menu.attach-menu", timeout=5000)
    for action in ("photo", "photos", "files"):
        if not page.locator(f".sheet .attach-menu [data-action='{action}']").count():
            problems.append(f"phone: the + sheet has no {action} row")
    page.keyboard.press("Escape")
    page.wait_for_timeout(200)
    page.locator(".composer .composer-access").click()
    page.wait_for_selector(".sheet .access-menu .yagni-row", timeout=5000)
    page.keyboard.press("Escape")
    page.wait_for_timeout(200)
    field(page).fill("")
    context.close()
    return problems


def failure_bar(browser) -> list[str]:  # type: ignore[no-untyped-def]
    # A phone draws the failed run as a note with Retry in the conversation's column (.ph-runerror).
    problems: list[str] = []
    HOST.status = "failed"
    HOST.error = "HTTP 400: failed to parse grammar"
    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    context.add_init_script(r"""(() => {
      const original = window.fetch;
      window.fetch = (url, options) => {
        if (String(url).includes('/stream')) {
          return Promise.resolve(new Response(new ReadableStream({start(controller) {
            window.emitRunEvent = (event, payload) => controller.enqueue(new TextEncoder().encode(
              'event: ' + event + '\n' + 'data: ' + JSON.stringify(payload) + '\n\n'));
          }}), {headers: {'Content-Type': 'text/event-stream'}}));
        }
        return original(url, options);
      };
    })();""")
    page = open_page(context, phone=True)
    page.wait_for_selector(".ph-runerror")
    if HOST.error not in page.locator(".ph-runerror").inner_text():
        problems.append("the session response's provider error was not drawn")
    bounds = page.locator(".ph-runerror").bounding_box()
    composer = page.locator(".composer").bounding_box()
    if not bounds or not composer or bounds["y"] + bounds["height"] > composer["y"] + 1:
        problems.append("the failure bar is not above the redesigned composer")
    page.evaluate("window.emitRunEvent('error', {message: 'provider refused again'})")
    page.wait_for_function("document.querySelector('.ph-runerror')?.textContent.includes('provider refused again')")
    HOST.status = "running"
    HOST.error = ""
    page.evaluate("window.emitRunEvent('message_start', {})")
    page.wait_for_selector(".ph-runerror", state="detached")
    page.wait_for_selector(".composer .roundbtn.primary[data-action='stop']")
    HOST.status = "idle"
    context.close()
    return problems


def layout(browser) -> list[str]:  # type: ignore[no-untyped-def]
    """Measure both rows, wrapping placeholders, growth and the visible keyboard viewport."""
    problems: list[str] = []
    original_asr = GATES["/api/asr"]
    GATES["/api/asr"] = {**original_asr, "configured": True}
    HOST.pending = None
    HOST.messages = [message(101, "user", "Check the run."), message(102, "assistant", "A line of the conversation.\n\n" * 40 + "The last message stays readable.")]
    for width in (390, 768, 1440):
        for language in ("en", "ru"):
            context = browser.new_context(viewport={"width": width, "height": 844}, is_mobile=width < 1024, has_touch=width < 1024, reduced_motion="reduce")
            context.add_init_script("localStorage.setItem('daedalus.session.panel', '0')")
            page = context.new_page()
            page.route("**/api/**", stub)
            for state in ("idle", "running", "waiting"):
                HOST.status = state
                page.goto(f"{BASE}/agents/{SESSION}?token=t&scheme=dark&lang={language}")
                page.wait_for_selector(".composer .composer-field")
                page.wait_for_timeout(150)
                measure = page.evaluate("""() => {
                  const one = s => document.querySelector(s);
                  const rect = el => { const r = el.getBoundingClientRect(); return {x:r.x, y:r.y, w:r.width, h:r.height, bottom:r.bottom, right:r.right}; };
                  const field = one('.composer .composer-field'), cs = getComputedStyle(field);
                  const row = one('.composer-row');
                  const controls = [...row.querySelectorAll('button')].filter(el => el.getBoundingClientRect().width > 0);
                  return {field:rect(field), card:rect(one('.composer-box')), row:rect(row),
                    line:parseFloat(cs.lineHeight), padding:parseFloat(cs.paddingTop)+parseFloat(cs.paddingBottom),
                    scroll:field.scrollHeight, client:field.clientHeight,
                    controls:controls.map(rect), scrollBox:rect(one('.chat-scroll')),
                    tab:one('.tabbar')?.getBoundingClientRect().height ? rect(one('.tabbar')) : null};
                }""")
                print("layout", width, language, state, json.dumps(measure))
                f, row, card = measure["field"], measure["row"], measure["card"]
                prefix = f"{width}/{language}/{state}"
                if width < 1024 and f["h"] > measure["line"] * 2 + measure["padding"] + 1:
                    problems.append(f"{prefix}: an empty field reserves more than two lines")
                if measure["scroll"] > measure["client"] + 1:
                    problems.append(f"{prefix}: placeholder is clipped")
                # The row of controls is pulled 8 px out to the left, so the + button's glyph and the
                # field's words share one edge, on a phone's card as on a desktop's. Both end at the
                # card's padding on the right.
                pulled = 8
                if f["bottom"] > row["y"] or abs(f["right"] - row["right"]) > 1 or abs(f["x"] - row["x"] - pulled) > 1:
                    problems.append(f"{prefix}: text does not own a full row")
                if any(abs(c["y"] + c["h"] / 2 - row["y"] - row["h"] / 2) > 1 or c["right"] > row["right"] + 1 for c in measure["controls"]):
                    problems.append(f"{prefix}: controls wrap or overflow")
                if measure["scrollBox"]["bottom"] > card["y"] + 1 or (measure["tab"] and card["bottom"] > measure["tab"]["y"]):
                    problems.append(f"{prefix}: composer overlaps messages or navigation")
                if card["x"] < 0 or card["right"] > width:
                    problems.append(f"{prefix}: card overflows")
            field(page).fill("\n".join(["A full line of text"] * 5))
            grown = field(page).bounding_box()
            if not grown or grown["height"] <= f["h"]:
                problems.append(f"{width}/{language}: field does not grow")
            field(page).fill("\n".join(["A full line of text"] * 12))
            overflow = field(page).evaluate("el => ({h:el.clientHeight, scroll:el.scrollHeight, line:parseFloat(getComputedStyle(el).lineHeight)})")
            if overflow["scroll"] <= overflow["h"] or overflow["h"] > overflow["line"] * 8 + measure["padding"] + 1:
                problems.append(f"{width}/{language}: long draft does not scroll at eight lines")
            field(page).fill("")
            scroll = page.locator(".chat-scroll")
            scroll.hover()
            page.mouse.wheel(0, -10000)
            page.wait_for_selector(".composer-jump-anchor .jump-down")
            jump = page.locator(".jump-down").bounding_box()
            card = page.locator(".composer-box").bounding_box()
            if not jump or not card or jump["y"] + jump["height"] > card["y"]:
                problems.append(f"{width}/{language}: newest-message shortcut covers the field")
            page.locator(".jump-down").click()
            page.wait_for_function("""() => {
              const el = document.querySelector('.chat-scroll');
              return el.scrollHeight - el.scrollTop - el.clientHeight < 2;
            }""")
            last = page.locator(".answer").last.bounding_box()
            viewport = scroll.bounding_box()
            if not last or not viewport or last["y"] + last["height"] > viewport["y"] + viewport["height"] + 1:
                problems.append(f"{width}/{language}: the last message cannot be scrolled above the card")
            page.evaluate("""() => {
              const pasted = new DataTransfer();
              pasted.items.add(new File(['pasted'], 'paste.txt', {type:'text/plain'}));
              document.querySelector('.composer .composer-field').dispatchEvent(new ClipboardEvent('paste', {clipboardData:pasted, bubbles:true, cancelable:true}));
              const dropped = new DataTransfer();
              dropped.items.add(new File(['dropped'], 'drop.txt', {type:'text/plain'}));
              document.querySelector('.composer .composer-field').dispatchEvent(new DragEvent('drop', {dataTransfer:dropped, bubbles:true, cancelable:true}));
            }""")
            page.wait_for_selector(".attachment")
            if page.locator(".attachment").count() != 2:
                problems.append(f"{width}/{language}: paste or file drop lost an attachment")
            for _ in range(page.locator(".attachment-x").count()):
                page.locator(".attachment-x").first.click()
            if width == 390:
                field(page).focus()
                page.set_viewport_size({"width": width, "height": 480})
                page.wait_for_timeout(200)
                visible = page.locator(".composer-row").bounding_box()
                tab = page.locator(".tabbar").bounding_box() if page.locator(".tabbar").count() else None
                if not visible or visible["y"] < 0 or visible["y"] + visible["height"] > min(480, tab["y"] if tab else 480):
                    problems.append(f"{language}: keyboard viewport hides controls")
                print("keyboard", language, visible)
            context.close()
    GATES["/api/asr"] = original_asr
    HOST.status = "idle"
    return problems


def toggles(browser) -> list[str]:  # type: ignore[no-untyped-def]
    """The access chip: it says the access ("With checks", "Full access" in the attention colour) and
    then what else is on; its menu holds the switches, which reach the host and keep the menu open;
    the chip shows what the host says after a reload; on a narrow phone it stays in the row mid-run."""
    problems: list[str] = []
    HOST.pending = None
    HOST.status = "idle"
    HOST.yagni = False
    HOST.messages = [message(101, "user", "Tidy the parser.", yagni="on"), message(102, "assistant", "Done, in three lines.")]
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
    context.add_init_script("try { localStorage.setItem('daedalus.session.panel', '0'); } catch (e) {}")
    page = open_page(context)
    chip = page.locator(".composer .composer-access")
    if chip.locator(".access-word").inner_text().strip() != "With checks":
        problems.append(f"the access chip reads {chip.inner_text()!r}, not With checks")
    marker = page.locator(".msg.user .msg-yagni")
    if marker.count() != 1 or "YAGNI on" not in marker.inner_text():
        problems.append("the message that told the agent carries no YAGNI mark")
    # The keyboard: the chip opens with Enter onto its first switch, the arrows walk them, Enter flips.
    chip.focus()
    page.keyboard.press("Enter")
    page.wait_for_selector(".menu.access-menu")
    names = page.locator(".access-menu [data-toggle] .menu-row-t").all_inner_texts()
    # Full access and YAGNI are the switches offered, and the
    # agent's language is the row under them.
    if names != ["Full access", "YAGNI"]:
        problems.append(f"the access menu lists {names}")
    if not page.locator(".access-menu [data-action='language']").count():
        problems.append("the access menu has no row for the agent's language")
    focused = page.evaluate("document.activeElement?.className || ''")
    if "bypass-row" not in focused:
        problems.append(f"the menu opens with the focus on {focused!r}, not its first switch")
    page.keyboard.press("ArrowDown")
    before = len(posts("/yagni"))
    page.keyboard.press("Enter")
    reached(page, "/yagni", before, "the YAGNI switch", problems)
    if not posts("/yagni") or posts("/yagni")[-1][2] != {"on": True}:
        problems.append(f"the switch posted {posts('/yagni')[-1:]}")
    if page.locator(".menu.access-menu").count() != 1:
        problems.append("the switch closed the menu")
    page.keyboard.press("Escape")
    page.wait_for_selector(".menu.access-menu", state="detached")
    page.reload()
    page.wait_for_selector(".composer .composer-access")
    page.wait_for_timeout(300)
    if page.locator(".composer .composer-access").get_attribute("data-yagni") is None:
        problems.append("after a reload the chip does not show YAGNI on")
    if "YAGNI" not in page.locator(".composer .composer-access").inner_text():
        problems.append(f"with YAGNI on the chip reads {page.locator('.composer .composer-access').inner_text()!r}")
    # Full access: one click and no confirmation, a line under it naming what stays refused, and once the
    # host has it the chip says so in the attention colour and the header carries the BYPASS mark.
    if page.locator(".chat-title-line .bypass-mark").count():
        problems.append("the header shows BYPASS before the switch is on")
    page.locator(".composer .composer-access").click()
    page.wait_for_selector(".access-menu .bypass-row")
    hint = page.locator(".access-menu .bypass-row .menu-row-sub").inner_text()
    if "containers" not in hint or "sealed ports" not in hint:
        problems.append(f"the bypass switch does not say what still holds: {hint!r}")
    before = len(posts("/bypass"))
    page.locator(".access-menu .bypass-row").click()
    reached(page, "/bypass", before, "the bypass switch", problems)
    if not posts("/bypass") or posts("/bypass")[-1][2] != {"on": True}:
        problems.append(f"the bypass switch posted {posts('/bypass')[-1:]}")
    if page.locator(".dialog, .confirm-dialog, [role='alertdialog']").count():
        problems.append("the bypass switch asked for a confirmation")
    page.keyboard.press("Escape")
    page.wait_for_selector(".menu.access-menu", state="detached")
    page.reload()
    page.wait_for_selector(".chat-title-line .bypass-mark", timeout=5000)
    if page.locator(".chat-title-line .bypass-mark").inner_text().strip() != "BYPASS":
        problems.append(f"the header's bypass mark reads {page.locator('.chat-title-line .bypass-mark').inner_text()!r}")
    access = page.locator(".composer .composer-access")
    if "bypass" not in (access.get_attribute("class") or "").split() or access.locator(".access-word").inner_text().strip() != "Full access":
        problems.append("after a reload the chip does not say Full access")
    colour = access.evaluate("el => getComputedStyle(el).color")
    attention = page.evaluate("() => { const p = document.createElement('i'); p.style.color = 'var(--attention)'; document.body.append(p); const c = getComputedStyle(p).color; p.remove(); return c; }")
    if colour != attention:
        problems.append(f"Full access is not in the attention colour ({colour} against {attention})")
    access.click()
    page.wait_for_selector(".access-menu .bypass-row")
    if page.locator(".access-menu .bypass-row").get_attribute("aria-checked") != "true":
        problems.append("the bypass switch does not read on after a reload")
    page.locator(".access-menu .bypass-row").click()
    page.keyboard.press("Escape")
    page.reload()
    page.wait_for_selector(".composer .composer-access")
    page.wait_for_timeout(300)
    if page.locator(".chat-title-line .bypass-mark").count():
        problems.append("the header keeps BYPASS once it is off")
    context.close()
    # A narrow phone mid-run: the model chip gives way, the access chip (its shield) stays inside the
    # row of the toolbar the composer opens onto under the finger.
    HOST.status = "running"
    for width in (360, 390):
        context = browser.new_context(viewport={"width": width, "height": 780}, is_mobile=True, has_touch=True, color_scheme="dark")
        context.add_init_script("try { localStorage.setItem('daedalus.session.panel', '0'); } catch (e) {}")
        page = open_page(context, phone=True)
        box = page.locator(".composer .composer-access").bounding_box()
        row = page.locator(".composer-row").bounding_box()
        print("phone access chip", width, box, row)
        if not box or not row or box["width"] < 24 or box["x"] + box["width"] > row["x"] + row["width"] + 1:
            problems.append(f"{width}: the access chip is missing or leaves the row while running")
        page.locator(".composer .composer-access").click()
        page.wait_for_selector(".sheet .access-menu .yagni-row")
        if page.locator(".sheet .access-menu .yagni-row").get_attribute("aria-checked") != "true":
            problems.append(f"{width}: the phone's sheet does not show YAGNI on")
        page.keyboard.press("Escape")
        page.wait_for_selector(".sheet .access-menu", state="detached")
        context.close()
    HOST.status = "idle"
    HOST.yagni = False
    HOST.bypass = False
    return problems


def second_device(browser) -> list[str]:  # type: ignore[no-untyped-def]
    """The dock goes away when the request is answered somewhere else, without a reload: the host's
    ``permission.resolved`` reaches this window on the app's event stream."""
    problems: list[str] = []
    feed = EventFeed()
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
    try:
        HOST.status = "idle"
        HOST.messages = HOST.messages[:2]
        HOST.refuse("5ec0d0de1ce0")
        page = context.new_page()
        page.route("**/api/**", stub)
        page.route("**/api/events**", feed.route)
        page.goto(f"{BASE}/agents/{SESSION}?token=t&scheme=dark&lang=en")
        page.wait_for_selector(".composer .approval-card", timeout=15000)
        deadline = time.monotonic() + 10
        while not feed.connected() and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        HOST.answered("5ec0d0de1ce0")
        feed.send("permission.resolved", {"request_id": "5ec0d0de1ce0", "request_ref": f"policy:{SESSION}:5ec0d0de1ce0", "decision": "allow", "via": "telegram"}, session=SESSION)
        try:
            page.wait_for_selector(".composer .approval-card", state="detached", timeout=5000)
        except Exception:  # noqa: BLE001 — said as a problem, not raised
            problems.append("the dock stayed after another device answered the request")
    finally:
        context.close()
        feed.close()
        HOST.messages = HOST.messages[:2]
    return problems


def run() -> int:
    problems: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        problems += desktop(browser)
        problems += second_device(browser)
        problems += phone(browser)
        problems += failure_bar(browser)
        problems += layout(browser)
        problems += toggles(browser)
        browser.close()
    print("problems:", problems or "none")
    return 1 if problems else 0


if __name__ == "__main__":
    expect_app(BASE)
    failed = run()
    sys.exit(failed or UNHANDLED.report())
