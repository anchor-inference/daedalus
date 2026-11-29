"""The desktop's Quick Chat page, its appshot, its settings and the tray's status, against a stubbed API.

The shell opens /app/quick in a small frameless window and binds window.daedalus.quick there; the main
window's app gets window.daedalus.desk. Both bridges are faked here, recording what the page asks of
the shell, and the API answers what the companion's contract says. What is checked:

- dictation is offered where the host can transcribe;
- a new chat is the default target, companion or not; chosen, the companion takes the words at
  POST /api/companion/message, the confirmation line names it, and "Open" asks the shell to show
  its conversation;
- `$` picks a skill and the message asks for it in words; `@` attaches a conversation, and a message
  to the last chat goes to its own messages route as a follow-up, with the context listed by id;
- the appshot button asks the shell for a picture, which is previewed and uploaded through the
  companion's session; a window can be chosen from thumbnails; the area button attaches the cut the
  shell returns, and an Esc over its overlay ("dismissed") attaches nothing and says nothing;
- the voice shortcut's request starts dictation, the next one stops it and the words land in the
  field; a host without speech recognition is said to be one;
- Esc closes an open list first and hides the window only then;
- with GET /api/companion answering 404 the companion is no target at all;
- the Computer chip unfolds the scope picker with a picture per window; Enter without a choice says
  what is missing; with one monitor and an hour chosen it creates a chat of kind 'computer', grants
  that monitor to it for 60 minutes, sends the words and asks the shell to show the chat, the window
  growing in steps as the picker unfolds;
- signed out, the page says so and offers the main window; the words follow ?lang=ru;
- the field is the main composer's: a fenced block typed in it is drawn as a code card with a copy
  button, Enter inside the code is its next line rather than Send, and the message carries the fences
  as typed; in English and Russian, dark and light;
- Settings → Desktop app is listed only in the desktop window, records a shortcut from the physical
  key and shows the Wayland note; the app in the main window reports what runs to the tray, does the
  tray's Pause, and moves to the conversation Quick Chat's "open" names.

    cd miniapp && npm run build
    mkdir -p /tmp/app-root && ln -s "$PWD/dist" /tmp/app-root/app
    python3 tests/browser/serve_app.py 8163 /tmp/app-root &
    APP_URL=http://127.0.0.1:8163/app python3 tests/browser/check_quick_chat.py

Exit 0 when every step holds.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import screenshots  # noqa: E402
from api_stub import COMPANION, DEFAULT_APP, ComputerStub, expect_app  # noqa: E402
from screenshots import INBOX_SUMMARY, respond, stub  # noqa: E402

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
SHOTS = Path(os.environ.get("SHOTS", "/tmp/quick-chat-shots"))

PNG = "iVBORw0KGgoAAAANSUhEUgAAAKAAAABkCAIAAACO1KzYAAAA4UlEQVR42u3dsQmAMBBAUSMuYB8wkGUcw9Ecw2WEbOAKbhBtBDnea9Pd59KFpJyXgbhGIxAYgREYgREYgRFYYKKY+sfzsZvR/13rZoNd0QiMwAiMwAiMwAgsMAIjMAIjMAIjsMAIjMAIzPeS56M2GIERGIERGIERWGCieHhdWEo1o/daO20wAiMwAiOwwAiMwAiMwAiMwAIjMAIjMAIjMAILjMAIjMAIjMAIjMACIzACIzACIzACC4zACIzACIzACCywEQiMwAiMwAiMwAgsMFH4u9AGIzACIzACIzACC0wYN66lB8/TbcQGAAAAAElFTkSuQmCC"

# What the shell's preload binds in Quick Chat's window and the main one, recording every request.
BRIDGE = """
window.__calls = [];
// The real preload lets any number of listeners hear quick:shown (the window, Quick Chat, Quick Drop).
window.__listeners = [];
window.__shown = (detail) => window.__listeners.slice().forEach((cb) => cb(detail));
window.__action = null;
window.__navigate = null;
const png = Uint8Array.from(atob('__PNG__'), (c) => c.charCodeAt(0));
const shot = (name) => ({ ok: true, name, type: 'image/png', bytes: png, width: 160, height: 100 });
window.__desk = { settings: { quickChat: 'Alt+Space', appshot: 'Alt+Shift+Space', region: 'Alt+Shift+S', voice: 'Alt+Shift+V', quickDrop: 'Alt+Shift+D', background: null } };
window.__region = null;
window.__voice = false;
window.daedalus = {
  window: true,
  shell: true,
  quick: {
    hide: () => window.__calls.push(['hide']),
    resize: (h) => window.__calls.push(['resize', h]),
    open: (path) => window.__calls.push(['open', path]),
    pending: async () => [],
    windows: async () => { window.__calls.push(['windows']); return { ok: true, windows: [{ id: 'window:7:0', name: 'Editor', thumbnail: 'data:image/png;base64,__PNG__' }] }; },
    capture: async (id) => { window.__calls.push(['capture', id || '']); return shot(id ? 'appshot-window.png' : 'appshot-screen.png'); },
    region: async () => { window.__calls.push(['region']); return window.__region || shot('appshot-region.png'); },
    voice: async () => { const asked = window.__voice; window.__voice = false; return asked; },
    onShown: (cb) => { window.__listeners.push(cb); return () => { window.__listeners = window.__listeners.filter((x) => x !== cb); }; },
  },
  desk: {
    settings: async () => info({}),
    setSettings: async (patch) => { window.__calls.push(['setSettings', patch]); Object.assign(window.__desk.settings, patch); return info({}); },
    status: (status) => window.__calls.push(['status', status]),
    openScreenSettings: () => window.__calls.push(['screenSettings']),
    onAction: (cb) => { window.__action = cb; return () => {}; },
    onNavigate: (cb) => { window.__navigate = cb; return () => {}; },
  },
};
function info(errors) {
  return { settings: { ...window.__desk.settings }, defaults: { quickChat: 'Alt+Space', appshot: 'Alt+Shift+Space', region: 'Alt+Shift+S', voice: 'Alt+Shift+V', quickDrop: 'Alt+Shift+D', background: null },
    report: { quickChat: { accelerator: window.__desk.settings.quickChat, ok: true, reason: '' }, appshot: { accelerator: window.__desk.settings.appshot, ok: false, reason: 'taken' } },
    errors, platform: 'linux', wayland: true, tray: { ready: true, note: '' }, background: window.__desk.settings.background !== false, screen: 'granted' };
}
""".replace("__PNG__", PNG)

SESSIONS = {
    "sessions": [
        {"id": "s-deploy", "title": "Deploy the site", "status": "running", "created_at": "2026-10-13T08:00:00Z", "last_message_at": "2026-10-13T09:00:00Z", "run_id": "r1", "project_id": "p1", "project": "Website"},
        {"id": "s-old", "title": "Older chat", "status": "idle", "created_at": "2026-10-10T08:00:00Z", "last_message_at": "2026-10-10T09:00:00Z", "run_id": None, "project_id": "p1", "project": "Website"},
    ],
    "projects": [],
}


class Api:
    """The stub, with the routes Quick Chat writes to recorded."""

    def __init__(self) -> None:
        self.posts: list[tuple[str, str, object]] = []
        self.no_companion = False
        self.no_asr = False
        self.transcribed = 0
        self.desk = ComputerStub()

    def __call__(self, route) -> None:  # type: ignore[no-untyped-def]
        request = route.request
        path = request.url.split("?", 1)[0]
        rel = path[path.index("/api/"):]
        if self.desk.fulfil(route):
            return
        if rel == "/api/sessions" and request.method == "GET":
            return respond(route, SESSIONS)
        if rel == "/api/asr" and self.no_asr:
            return respond(route, {"configured": False, "reason": "not set up", "provider": "", "model": "", "max_seconds": 120, "autosend": False})
        if rel == "/api/asr":
            # Speech recognition is set up, so the box offers dictation through the host.
            return respond(route, {"configured": True, "reason": "", "provider": "local", "model": "small", "max_seconds": 120, "autosend": False})
        if rel == "/api/transcribe" and request.method == "POST":
            # Dictation in Quick Chat has no session yet, so it is heard by the host's own route.
            self.transcribed += 1
            return respond(route, {"transcript": "hello from the stub", "text": "hello from the stub", "autosend": False})
        if rel == "/api/companion" and request.method == "GET" and self.no_companion:
            return respond(route, {"detail": "Not Found"}, status=404)
        if request.method in ("POST", "PATCH") and (rel.startswith("/api/companion") or rel.startswith("/api/sessions")):
            content_type = request.headers.get("content-type", "")
            # An upload is multipart with a PNG in it: read as bytes, and kept as text only to look in.
            raw = request.post_data_buffer or b""
            body: object = json.loads(raw) if "json" in content_type and raw else raw.decode("utf-8", "replace")
            self.posts.append((request.method, rel, body))
            if rel == "/api/sessions":
                return respond(route, {"id": "s-new"})
            if rel.endswith("/messages") or rel.endswith("/upload"):
                return respond(route, {"run_id": "r9", "receipt": {"status": "queued"}})
        return stub(route)

    def last(self, rel: str):  # type: ignore[no-untyped-def]
        for method, path, body in reversed(self.posts):
            if path == rel:
                return method, body
        raise AssertionError(f"nothing was sent to {rel}; sent: {[p for _, p, _ in self.posts]}")


def calls(page, name: str) -> list:  # type: ignore[no-untyped-def]
    return [c for c in page.evaluate("window.__calls") if c[0] == name]


def code_card(browser, api: Api) -> None:  # type: ignore[no-untyped-def]
    """A fenced block in Quick Chat: the same card the main composer draws, copy and Enter included."""
    for lang in ("en", "ru"):
        for scheme in ("dark", "light"):
            where = f"quick code card {lang} {scheme}"
            ctx = browser.new_context(viewport={"width": 680, "height": 520}, color_scheme=scheme)
            ctx.grant_permissions(["clipboard-read", "clipboard-write"])
            ctx.add_init_script(BRIDGE)
            page = ctx.new_page()
            page.route("**/api/**", api)
            page.goto(f"{BASE}/quick?lang={lang}&scheme={scheme}")
            field = page.locator(".quick-field")
            expect(field).to_be_focused()
            page.keyboard.type("Why does this fail?")
            page.keyboard.press("Shift+Enter")
            page.keyboard.type("```python")
            page.keyboard.press("Enter")
            page.keyboard.type("def add(a, b):")
            page.keyboard.press("Enter")
            posted = len(api.posts)
            page.keyboard.type("return a - b")
            card = field.locator(".cf-card[data-lang='python']")
            expect(card).to_be_visible()
            assert len(api.posts) == posted, f"{where}: Enter inside the code sent the message: {api.posts[posted:]}"
            assert card.locator(".tk-k").count() >= 1, f"{where}: the code is not coloured"
            card.locator("button[data-copy]").click()
            copied = page.evaluate("() => navigator.clipboard.readText()")
            assert copied == "def add(a, b):\nreturn a - b", f"{where}: copy takes the code alone ({copied!r})"
            page.wait_for_timeout(300)
            page.locator(".quick").screenshot(path=str(SHOTS / f"quick-code-{lang}-{scheme}.png"))
            # Out of the code, below the card, Enter sends what was typed, fences and all.
            for _ in range(3):
                page.keyboard.press("ArrowDown")
            page.keyboard.press("Enter")
            expect(page.locator(".quick-status")).to_contain_text("Sent" if lang == "en" else "Отправлено")
            _, sent = api.last("/api/sessions/s-new/messages")
            assert sent["text"] == "Why does this fail?\n```python\ndef add(a, b):\nreturn a - b\n```", f"{where}: {sent['text']!r}"
            expect(field.locator(".cf-card")).to_have_count(0)
            ctx.close()


def run() -> int:
    expect_app(BASE)
    SHOTS.mkdir(parents=True, exist_ok=True)
    api = Api()
    with sync_playwright() as p:
        # A fake microphone, allowed without asking: the voice shortcut's dictation records from it.
        browser = p.chromium.launch(executable_path=CHROMIUM, args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required"])
        ctx = browser.new_context(viewport={"width": 680, "height": 420})
        ctx.add_init_script(BRIDGE)
        page = ctx.new_page()
        page.route("**/api/**", api)
        page.goto(f"{BASE}/quick?lang=en")
        target = page.locator(".quick-target")
        expect(target).to_contain_text("New chat")
        field = page.locator(".quick-field")
        expect(field).to_be_focused()
        assert calls(page, "resize"), "the page never told the window its height"
        expect(page.locator(".quick-actions .mic")).to_be_visible()

        # Words to the companion, once chosen on the chip.
        target.click()
        page.get_by_role("option", name="Companion").click()
        expect(target).to_contain_text("Daedalus")
        field.fill("hello there")
        field.press("Enter")
        expect(page.locator(".quick-status")).to_contain_text("Sent to Daedalus.")
        _, body = api.last("/api/companion/message")
        assert body == {"text": "hello there", "source": "quick_chat"}, body
        page.screenshot(path=str(SHOTS / "quick-sent.png"))
        page.locator(".quick-status").get_by_role("button", name="Open").click()
        assert calls(page, "open")[-1] == ["open", f"/app/agents/{COMPANION.profile['session_id']}"], calls(page, "open")

        # A skill by $.
        field.press_sequentially("$web")
        listbox = page.get_by_role("listbox", name="Skills")
        expect(listbox).to_contain_text("web-design-reviewer")
        field.press("Enter")
        expect(page.locator(".quick-chip.skill")).to_contain_text("web-design-reviewer")
        field.press_sequentially("check the page")
        field.press("Enter")
        expect(page.locator(".quick-status")).to_contain_text("Sent to Daedalus.")
        _, body = api.last("/api/companion/message")
        assert body["text"] == "Use the web-design-reviewer skill: check the page", body

        # A conversation by @, sent to the last chat.
        target.click()
        page.get_by_role("option", name="Last chat").click()
        expect(target).to_contain_text("Deploy the site")
        field.press_sequentially("@Older")
        mention = page.get_by_role("listbox", name="Add context")
        expect(mention).to_contain_text("Older chat")
        page.screenshot(path=str(SHOTS / "quick-mention.png"))
        field.press("Enter")
        expect(page.locator(".quick-chip.session")).to_contain_text("Older chat")
        field.press_sequentially("compare with this")
        field.press("Enter")
        expect(page.locator(".quick-status")).to_contain_text("Sent to Deploy the site.")
        _, body = api.last("/api/sessions/s-deploy/messages")
        assert body["follow_up"] is True and body["client_message_id"], body
        assert body["text"].startswith("compare with this\n\nContext:\n- the conversation “Older chat” (session s-old)"), body

        # Esc closes the list before it hides the window.
        field.press_sequentially(" @Dep")
        expect(page.get_by_role("listbox", name="Add context")).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.get_by_role("listbox", name="Add context")).to_have_count(0)
        assert not calls(page, "hide"), "Esc hid the window while a list was open"
        field.fill("")

        # The appshot: a picture of the screen, previewed, sent through the companion's session.
        target.click()
        page.get_by_role("option", name="Companion").click()
        page.get_by_role("button", name="Appshot of the screen under the pointer").click()
        chip = page.locator(".quick-chip.image")
        expect(chip).to_contain_text("appshot-screen.png")
        assert calls(page, "capture")[-1] == ["capture", ""]
        chip.locator(".quick-thumb").click()
        expect(page.locator(".quick-preview img")).to_be_visible()
        page.screenshot(path=str(SHOTS / "quick-appshot.png"))
        page.keyboard.press("Escape")
        expect(page.locator(".quick-preview")).to_have_count(0)
        assert not calls(page, "hide"), "Esc hid the window while the preview was open"
        # A window chosen from thumbnails.
        page.get_by_role("button", name="Appshot of a window").click()
        page.get_by_role("option", name="Editor").click()
        assert calls(page, "capture")[-1] == ["capture", "window:7:0"], calls(page, "capture")
        expect(chip).to_have_count(2)
        field.fill("what is wrong here?")
        field.press("Enter")
        expect(page.locator(".quick-status")).to_contain_text("Sent to Daedalus.")
        _, body = api.last(f"/api/sessions/{COMPANION.profile['session_id']}/upload")
        assert "what is wrong here?" in str(body) and "appshot-screen.png" in str(body) and "appshot-window.png" in str(body), str(body)[:300]
        expect(chip).to_have_count(0)

        # An area of the screen: the shell's cut is attached; Esc over the overlay attaches nothing.
        page.get_by_role("button", name="Appshot of an area — drag a rectangle on the screen").click()
        expect(chip).to_contain_text("appshot-region.png")
        assert calls(page, "region"), "the area button never asked the shell"
        page.evaluate("window.__region = { ok: false, error: 'dismissed', detail: '' }")
        page.get_by_role("button", name="Appshot of an area — drag a rectangle on the screen").click()
        page.wait_for_timeout(200)
        assert len(calls(page, "region")) == 2
        expect(chip).to_have_count(1)
        expect(page.locator(".quick-status.bad")).to_have_count(0)
        page.screenshot(path=str(SHOTS / "quick-region.png"))
        chip.get_by_role("button", name="Remove").click()
        expect(chip).to_have_count(0)

        # The voice shortcut: Quick Chat opens listening, the same press again stops it, and the
        # words the host heard land in the field rather than being sent.
        field.fill("")
        posted = len(api.posts)
        page.evaluate("window.__voice = true; window.__shown({ voice: true })")
        expect(page.locator(".voicebar[data-phase=recording]")).to_be_visible()
        page.screenshot(path=str(SHOTS / "quick-voice.png"))
        page.wait_for_timeout(600)
        page.evaluate("window.__voice = true; window.__shown({ voice: true })")
        expect(page.locator(".quick-field")).to_have_text(re.compile("hello from the stub"))
        assert len(api.posts) == posted, f"dictation sent the words by itself: {api.posts[posted:]}"
        assert api.transcribed == 1, api.transcribed
        # A host that cannot transcribe says so instead of ignoring the press.
        api.no_asr = True
        page.reload()
        expect(page.locator(".quick-field")).to_be_visible()
        expect(page.locator(".quick-actions .mic")).to_have_count(0)
        page.evaluate("window.__voice = true; window.__shown({ voice: true })")
        expect(page.locator(".quick-status.bad")).to_contain_text("Speech recognition is not set up")
        api.no_asr = False
        page.reload()
        field = page.locator(".quick-field")
        expect(field).to_be_visible()

        # Esc with nothing open hides the window.
        page.keyboard.press("Escape")
        assert calls(page, "hide"), "Esc did not hide the window"

        # Without the companion it is no target.
        api.no_companion = True
        page.reload()
        expect(page.locator(".quick-target")).to_contain_text("New chat")
        page.locator(".quick-target").click()
        expect(page.get_by_role("option", name="Companion")).to_have_count(0)
        expect(page.get_by_role("option", name="Last chat")).to_be_visible()
        page.get_by_role("option", name="New chat").click()
        page.locator(".quick-field").fill("start something")
        page.locator(".quick-field").press("Enter")
        expect(page.locator(".quick-status")).to_contain_text("Sent to New chat.")
        method, created = api.last("/api/sessions")
        assert method == "POST" and created["title"] == "start something" and created["autotitle"] is True, created
        api.last("/api/sessions/s-new/messages")
        api.no_companion = False

        # Computer mode: the picker unfolds, a monitor and an hour are chosen, and Enter makes a
        # computer chat, grants it that monitor, sends the words and shows the chat.
        page.set_viewport_size({"width": 680, "height": 640})
        page.reload()
        field = page.locator(".quick-field")
        mode = page.locator(".quick-mode")
        expect(mode).to_contain_text("Computer")
        before = len(calls(page, "resize"))
        mode.click()
        expect(mode).to_have_attribute("aria-pressed", "true")
        expect(page.locator(".quick-computer.open .cu-picker.compact")).to_be_visible()
        expect(target).to_contain_text("New computer chat")
        expect(field).to_have_attribute("placeholder", "What should the agent do on the screen?")
        page.wait_for_function("document.querySelectorAll('.quick .cu-card .cu-thumb.ready img').length >= 3", timeout=6000)
        page.wait_for_timeout(400)
        heights = [c[1] for c in calls(page, "resize")[before:]]
        assert len(set(heights)) >= 3 and max(heights) > heights[0], f"the window did not grow in steps with the picker: {heights}"
        page.locator(".quick").screenshot(path=str(SHOTS / "quick-computer.png"))
        field.fill("turn off do not disturb")
        expect(page.locator(".quick-send")).to_be_disabled()
        field.press("Enter")
        expect(page.locator(".quick-status.bad")).to_contain_text("Choose what the agent may control")
        page.locator(".quick .cu-tabs button[data-tab=display]").click()
        page.locator(".quick button.cu-map-tile[data-display='2']").click()
        page.locator(".quick .cu-pill", has_text="1 h").click()
        page.wait_for_timeout(500)
        page.locator(".quick").screenshot(path=str(SHOTS / "quick-computer-display.png"))
        posted = len(api.posts)
        field.press("Enter")
        expect(page.locator(".quick-status")).to_contain_text("Sent to New computer chat.")
        method, created = api.last("/api/sessions")
        assert method == "POST" and created == {"autotitle": True, "title": "turn off do not disturb", "kind": "computer"}, created
        grants = [body for action, body in api.desk.posts if action == "grant"]
        assert grants == [{"session_id": "s-new", "scope": {"kind": "display", "display": "2"}, "minutes": 60}], grants
        _, sent = api.last("/api/sessions/s-new/messages")
        assert sent["text"] == "turn off do not disturb" and sent["follow_up"] is True, sent
        assert [p for _, p, _ in api.posts[posted:]] == ["/api/sessions", "/api/sessions/s-new/messages"], api.posts[posted:]
        assert calls(page, "open")[-1] == ["open", "/app/agents/s-new"], calls(page, "open")
        expect(mode).to_have_attribute("aria-pressed", "false")
        expect(page.locator(".quick-computer")).to_have_count(0)
        page.set_viewport_size({"width": 680, "height": 420})

        # Russian, and signed out.
        page.goto(f"{BASE}/quick?lang=ru")
        expect(page.locator(".quick-field")).to_have_attribute("placeholder", "Спросите что угодно — @ добавит контекст, $ выберет навык")
        expect(page.locator(".quick-target")).to_contain_text("Новый чат")
        page.screenshot(path=str(SHOTS / "quick-ru.png"))
        page.set_viewport_size({"width": 680, "height": 640})
        page.locator(".quick-mode").click()
        page.wait_for_function("document.querySelectorAll('.quick .cu-card .cu-thumb.ready img').length >= 3", timeout=6000)
        page.wait_for_timeout(400)
        page.locator(".quick").screenshot(path=str(SHOTS / "quick-computer-ru.png"))
        page.set_viewport_size({"width": 680, "height": 420})
        stub.signedout = True  # type: ignore[attr-defined]
        try:
            page.goto(f"{BASE}/quick?lang=en")
            expect(page.locator(".quick-signedout")).to_contain_text("Sign in to Daedalus in its main window first.")
            page.get_by_role("button", name="Open Daedalus").click()
            assert calls(page, "open")[-1] == ["open", "/app/"]
        finally:
            stub.signedout = False  # type: ignore[attr-defined]

        # The main window: settings, the tray's status, its Pause and Quick Chat's "open".
        main = ctx.new_page()
        main.set_viewport_size({"width": 1180, "height": 820})
        main.route("**/api/**", api)
        main.goto(f"{BASE}/settings?lang=en")
        expect(main.locator(".settings-index")).to_contain_text("Desktop app")
        main.goto(f"{BASE}/settings/desktop?lang=en")
        panel = main.locator(".settings-desktop")
        expect(panel).to_contain_text("Alt+Space")
        expect(panel).to_contain_text("Another program holds this shortcut")
        expect(panel).to_contain_text("daedalus --quick-chat")
        expect(panel).to_contain_text("daedalus --voice")
        expect(panel).to_contain_text("Appshot of an area")
        expect(panel).to_contain_text("Alt+Shift+V")
        main.screenshot(path=str(SHOTS / "settings-desktop.png"))
        panel.get_by_role("button", name="Change").first.click()
        expect(panel.locator("kbd.recording")).to_be_visible()
        main.keyboard.press("Control+Shift+KeyK")
        expect(panel).to_contain_text("Ctrl+Shift+K")
        assert calls(main, "setSettings")[-1] == ["setSettings", {"quickChat": "Ctrl+Shift+K"}], calls(main, "setSettings")
        statuses = calls(main, "status")
        # One conversation running in the list above; what waits is the Inbox's "needs you".
        assert statuses and statuses[-1][1] == {"running": 1, "waiting": INBOX_SUMMARY["needs_you"], "companion": {"paused": False}}, statuses
        main.evaluate("window.__action('pause-companion')")
        main.wait_for_timeout(300)
        assert api.last("/api/companion") == ("PATCH", {"paused": True})
        # A conversation the stub can draw, so the move lands on a screen rather than an error.
        known = screenshots.SESSIONS[0]["id"]
        main.evaluate(f"window.__navigate('/app/agents/{known}')")
        main.wait_for_url(f"**/app/agents/{known}*")

        code_card(browser, api)

        # A plain browser lists no desktop section.
        plain = browser.new_context(viewport={"width": 1180, "height": 820})
        other = plain.new_page()
        other.route("**/api/**", api)
        other.goto(f"{BASE}/settings?lang=en")
        expect(other.locator(".settings-index")).to_contain_text("Appearance")
        expect(other.locator(".settings-index")).not_to_contain_text("Desktop app")
        plain.close()
        browser.close()
    print("quick chat: sends to a new chat by default, the companion and the last chat; computer mode grants and sends; $ and @; appshot, area and dictation; Esc; settings; tray status")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
