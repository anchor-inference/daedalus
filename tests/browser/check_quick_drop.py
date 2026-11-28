"""The desktop's Quick Drop, the Quick window's other mode, against a stubbed API.

The shell opens /app/quick in a small frameless window and binds window.daedalus.quick there; the
shortcut that opened it says which mode to show. The bridge is faked here, recording what the page
asks of the shell, and the API is the stub of the Atlas contract. What is checked:

- the window opened for a drop shows the drop box and not the chat box, the caret is in the field
  at once, and the page told the shell how tall to be;
- Enter drops: one multipart request to POST /api/atlas/drops with the words, marked as coming from
  the desktop, then a confirmation, then the window hides by itself and the box is empty; the page
  never waits for the Archivist (the stub answers queued);
- Shift+Enter is a new line and sends nothing; Esc hides the window and keeps the draft, which is
  there again, caret after its last word, when the shortcut opens the window once more;
- a picture pasted into the field is attached and goes with the drop as a file; a file dropped on
  the window is too;
- the area button asks the shell for a rectangle and attaches the cut, and Esc over its overlay
  attaches nothing and says nothing;
- the clipboard button puts the clipboard's text in the field at the caret and attaches its picture,
  says when it is empty, and says when the picture is too large while keeping the text;
- a host that does not answer leaves the words and the pictures where they were, says so, does not
  close the window, and the same drop goes through once the host is back; a refused session says to
  sign in and offers the main window;
- the two boxes keep their own drafts when the window turns from one into the other;
- Settings → Desktop app lists Quick Drop's key and the command for a Wayland desktop;
- in Russian and English, dark and light.

    cd miniapp && npm run build
    mkdir -p /tmp/app-root && ln -s "$PWD/dist" /tmp/app-root/app
    python3 tests/browser/serve_app.py 8163 /tmp/app-root &
    APP_URL=http://127.0.0.1:8163/app python3 tests/browser/check_quick_drop.py

Exit 0 when every step holds.
"""
from __future__ import annotations

import email
import os
import sys
from email.policy import default as default_policy
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from api_stub import DEFAULT_APP, expect_app  # noqa: E402
from check_quick_chat import BRIDGE as CHAT_BRIDGE  # noqa: E402
from check_quick_chat import PNG, calls  # noqa: E402
from check_quick_chat import Api as ChatApi
from screenshots import respond, stub  # noqa: E402

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
SHOTS = Path(os.environ.get("SHOTS", "/tmp/quick-drop-shots"))

# Quick Chat's faked shell, with what Quick Drop asks of it added: the mode the shortcut opened the
# window in, and the clipboard the shell reads. Every other answer is Quick Chat's.
BRIDGE = CHAT_BRIDGE + """
window.__mode = 'drop';
window.__clipboard = { ok: true, text: 'from the clipboard', picture: null };
window.daedalus.quick.mode = async () => window.__mode;
window.daedalus.quick.clipboard = async () => { window.__calls.push(['clipboard']); return window.__clipboard; };
"""


class Api(ChatApi):
    """Quick Chat's stub, with the drops posted to Atlas recorded and a host that can go away."""

    def __init__(self) -> None:
        super().__init__()
        self.drops: list[dict] = []
        self.down = False
        self.refuse = False

    def __call__(self, route) -> None:  # type: ignore[no-untyped-def]
        request = route.request
        rel = request.url.split("?", 1)[0]
        if rel.endswith("/api/atlas/drops") and request.method == "POST":
            if self.down:
                return route.abort("connectionrefused")
            if self.refuse:
                return respond(route, {"detail": "Not signed in"}, status=401)
            self.drops.append(multipart(request.headers.get("content-type", ""), request.post_data_buffer or b""))
            return stub(route)
        return super().__call__(route)


def multipart(content_type: str, raw: bytes) -> dict:
    """The fields and files of one multipart body, as the host reads them."""
    message = email.message_from_bytes(b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + raw, policy=default_policy)
    fields: dict[str, str] = {}
    files: list[tuple[str, str, int]] = []
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        payload = part.get_payload(decode=True) or b""
        if part.get_filename():
            files.append((part.get_filename(), part.get_content_type(), len(payload)))
        else:
            fields[name] = payload.decode("utf-8")
    return {"fields": fields, "files": files}


def open_page(browser, api: Api, *, lang: str = "en", scheme: str = "dark", mode: str = "drop"):  # type: ignore[no-untyped-def]
    ctx = browser.new_context(viewport={"width": 680, "height": 420}, color_scheme=scheme)
    ctx.add_init_script(BRIDGE + f"\nwindow.__mode = '{mode}';")
    page = ctx.new_page()
    page.route("**/api/**", api)
    page.goto(f"{BASE}/quick?lang={lang}&scheme={scheme}")
    return ctx, page


def shown(page, mode: str) -> None:  # type: ignore[no-untyped-def]
    page.evaluate(f"window.__shown({{ mode: '{mode}' }})")


def run() -> int:
    expect_app(BASE)
    SHOTS.mkdir(parents=True, exist_ok=True)
    api = Api()
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        ctx, page = open_page(browser, api)
        drop = page.locator(".quick-drop")
        field = page.locator(".quick-drop-field")

        # Opened by the drop's shortcut: the drop box is in front, the chat box is not drawn, the caret is in the field.
        expect(drop).to_be_visible()
        expect(page.locator(".quick:not(.quick-drop)")).to_be_hidden()
        expect(field).to_be_focused()
        expect(page.locator(".quick-drop-title")).to_contain_text("Drop into Atlas")
        expect(field).to_have_attribute("placeholder", "A thought, a link, anything worth keeping")
        assert calls(page, "resize"), "the page never told the window its height"
        height = calls(page, "resize")[-1][1]
        assert 90 <= height <= 260, f"the empty drop box asks for a window {height} px tall"
        page.screenshot(path=str(SHOTS / "drop-empty-en-dark.png"))

        # Shift+Enter is a new line; nothing is sent. Enter drops; the confirmation shows; the window then hides by itself.
        field.press_sequentially("call the dentist")
        field.press("Shift+Enter")
        field.press_sequentially("before Friday")
        assert not api.drops, "Shift+Enter sent the drop"
        expect(field).to_have_value("call the dentist\nbefore Friday")
        page.screenshot(path=str(SHOTS / "drop-text-en-dark.png"))
        hides = len(calls(page, "hide"))
        field.press("Enter")
        expect(page.locator(".quick-drop .quick-status")).to_contain_text("Dropped into Atlas")
        page.screenshot(path=str(SHOTS / "drop-sent-en-dark.png"))
        assert len(api.drops) == 1, api.drops
        sent = api.drops[0]
        # A browser's multipart encoding turns every line end into CRLF; the host reads it back as it likes.
        assert sent["fields"]["text"].replace("\r\n", "\n") == "call the dentist\nbefore Friday", sent
        assert sent["fields"]["source"] == "desk", sent
        assert sent["fields"]["client_id"].startswith("desk-"), sent
        assert not sent["files"], sent
        assert len(calls(page, "hide")) == hides, "the window hid before the confirmation was read"
        page.wait_for_function("window.__calls.filter((c) => c[0] === 'hide').length > " + str(hides), timeout=3000)
        expect(field).to_have_value("")

        # Esc hides the window and keeps what was typed; opened again, the caret is after the last word.
        field.press_sequentially("half a thought")
        hides = len(calls(page, "hide"))
        page.keyboard.press("Escape")
        assert len(calls(page, "hide")) == hides + 1, "Esc did not hide the window"
        assert len(api.drops) == 1, "Esc dropped the draft"
        expect(field).to_have_value("half a thought")
        page.evaluate("document.activeElement.blur()")
        shown(page, "drop")
        expect(field).to_be_focused()
        assert page.evaluate("(() => { const f = document.querySelector('.quick-drop-field'); return [f.selectionStart, f.selectionEnd, f.value.length]; })()") == [14, 14, 14]
        field.press_sequentially(" and a half")

        # A picture pasted into the field is attached, not typed; it goes with the words as a file.
        page.evaluate(
            """(png) => {
              const bytes = Uint8Array.from(atob(png), (c) => c.charCodeAt(0));
              const data = new DataTransfer();
              data.items.add(new File([bytes], 'pasted.png', { type: 'image/png' }));
              document.querySelector('.quick-drop-field').dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true }));
            }""",
            PNG,
        )
        chip = page.locator(".quick-drop .quick-chip.image")
        expect(chip).to_have_count(1)
        expect(chip).to_contain_text("pasted.png")
        expect(field).to_have_value("half a thought and a half")
        page.screenshot(path=str(SHOTS / "drop-picture-en-dark.png"))
        # The area button: the shell's cut is attached; Esc over the overlay is a changed mind and says nothing.
        page.get_by_role("button", name="Appshot of an area — drag a rectangle on the screen").click()
        expect(chip).to_have_count(2)
        assert calls(page, "region"), "the area button never asked the shell"
        page.evaluate("window.__region = { ok: false, error: 'dismissed', detail: '' }")
        page.get_by_role("button", name="Appshot of an area — drag a rectangle on the screen").click()
        page.wait_for_timeout(200)
        assert len(calls(page, "region")) == 2
        expect(chip).to_have_count(2)
        expect(page.locator(".quick-drop .quick-status.bad")).to_have_count(0)
        expect(field).to_be_focused()
        page.evaluate("window.__region = { ok: false, error: 'permission', detail: '' }")
        page.get_by_role("button", name="Appshot of an area — drag a rectangle on the screen").click()
        expect(page.locator(".quick-drop .quick-status.bad")).to_contain_text("macOS has not allowed Daedalus to record the screen")
        expect(page.get_by_role("button", name="Open System Settings")).to_be_visible()
        page.evaluate("window.__region = null")

        # The host does not answer: nothing is lost, the failure is said, the window stays; once it is back the same drop goes.
        api.down = True
        field.press("Enter")
        expect(page.locator(".quick-drop .quick-status.bad")).to_contain_text("Daedalus is not answering. Nothing was dropped; what you wrote is still here.")
        # The screen-recording button belonged to the area's refusal, not to this one.
        expect(page.get_by_role("button", name="Open System Settings")).to_have_count(0)
        page.screenshot(path=str(SHOTS / "drop-failed-en-dark.png"))
        expect(field).to_have_value("half a thought and a half")
        expect(chip).to_have_count(2)
        assert len(api.drops) == 1, "a drop the host never received was counted"
        hides = len(calls(page, "hide"))
        page.wait_for_timeout(1300)
        assert len(calls(page, "hide")) == hides, "a failed drop closed the window"
        api.down = False
        field.press("Enter")
        expect(page.locator(".quick-drop .quick-status")).to_contain_text("Dropped into Atlas")
        assert len(api.drops) == 2, api.drops
        again = api.drops[1]
        assert again["fields"]["text"] == "half a thought and a half", again
        assert [f[:2] for f in again["files"]] == [("pasted.png", "image/png"), ("appshot-region.png", "image/png")], again["files"]
        page.wait_for_function("window.__calls.filter((c) => c[0] === 'hide').length > " + str(hides), timeout=3000)
        expect(chip).to_have_count(0)

        # The clipboard: its text at the caret, its picture attached; empty and too large are said.
        field.fill("buy")
        page.get_by_role("button", name="Take what is on the clipboard", exact=False).click()
        expect(field).to_have_value("buy from the clipboard")
        assert calls(page, "clipboard"), "the clipboard button never asked the shell"
        page.evaluate(
            "(png) => { window.__clipboard = { ok: true, text: '', picture: { ok: true, name: 'clipboard-1.png', type: 'image/png', bytes: Uint8Array.from(atob(png), (c) => c.charCodeAt(0)), width: 160, height: 100 } }; }",
            PNG,
        )
        page.get_by_role("button", name="Take what is on the clipboard", exact=False).click()
        expect(chip).to_have_count(1)
        expect(chip).to_contain_text("clipboard-1.png")
        expect(field).to_have_value("buy from the clipboard")
        page.evaluate("window.__clipboard = { ok: false, error: 'empty', detail: '' }")
        page.get_by_role("button", name="Take what is on the clipboard", exact=False).click()
        expect(page.locator(".quick-drop .quick-status.bad")).to_contain_text("The clipboard is empty.")
        page.evaluate("window.__clipboard = { ok: true, text: 'kept', picture: { ok: false, error: 'large', detail: '' } }")
        page.get_by_role("button", name="Take what is on the clipboard", exact=False).click()
        expect(page.locator(".quick-drop .quick-status.bad")).to_contain_text("too large to send")
        expect(field).to_have_value("buy from the clipboard kept")
        chip.get_by_role("button", name="Remove").click()
        expect(chip).to_have_count(0)
        # Only a picture can go on its own: the button is dead until there is something to drop.
        field.fill("")
        expect(page.locator(".quick-drop .quick-send")).to_be_disabled()

        # A refused session: the line says to sign in, the main window is offered, the draft stays.
        field.fill("still here")
        api.refuse = True
        field.press("Enter")
        expect(page.locator(".quick-drop .quick-status.bad")).to_contain_text("Sign in to Daedalus in its main window first.")
        page.get_by_role("button", name="Open Daedalus").click()
        assert calls(page, "open")[-1] == ["open", "/app/"], calls(page, "open")
        expect(field).to_have_value("still here")
        api.refuse = False

        # Two boxes in one window: each keeps its own draft while the other is in front.
        shown(page, "chat")
        expect(page.locator(".quick:not(.quick-drop)")).to_be_visible()
        expect(drop).to_be_hidden()
        chat = page.locator(".quick-field").first
        expect(chat).to_be_focused()
        chat.press_sequentially("a question for the agent")
        shown(page, "drop")
        expect(drop).to_be_visible()
        expect(page.locator(".quick:not(.quick-drop)")).to_be_hidden()
        expect(field).to_be_focused()
        expect(field).to_have_value("still here")
        shown(page, "chat")
        expect(chat).to_contain_text("a question for the agent")
        expect(chat).to_be_focused()
        # Esc in the box that is in front hides the window once, whichever box is behind.
        hides = len(calls(page, "hide"))
        page.keyboard.press("Escape")
        assert len(calls(page, "hide")) == hides + 1, calls(page, "hide")
        shown(page, "drop")
        ctx.close()

        # The window opened as Quick Chat's is Quick Chat, with no drop box until Quick Drop is asked for.
        ctx, page = open_page(browser, api, mode="chat")
        expect(page.locator(".quick-target")).to_contain_text("New chat")
        expect(page.locator(".quick-drop")).to_have_count(0)
        ctx.close()

        # A file let go of on the window is attached, as in the main composer.
        ctx, page = open_page(browser, api)
        page.evaluate(
            """() => {
              const data = new DataTransfer();
              data.items.add(new File(['%PDF-1.4'], 'notes.pdf', { type: 'application/pdf' }));
              document.querySelector('.quick-drop').dispatchEvent(new DragEvent('drop', { dataTransfer: data, bubbles: true, cancelable: true }));
            }"""
        )
        expect(page.locator(".quick-drop .quick-chip")).to_contain_text("notes.pdf")
        ctx.close()

        # Russian and English, dark and light.
        for lang, hint, placeholder in (
            ("ru", "Enter — бросить · Shift+Enter — новая строка · Esc — скрыть", "Мысль, ссылка, всё, что стоит сохранить"),
            ("en", "Enter drops · Shift+Enter new line · Esc hides", "A thought, a link, anything worth keeping"),
        ):
            for scheme in ("dark", "light"):
                ctx, page = open_page(browser, api, lang=lang, scheme=scheme)
                expect(page.locator(".quick-drop .quick-hint")).to_have_text(hint)
                expect(page.locator(".quick-drop-field")).to_have_attribute("placeholder", placeholder)
                expect(page.locator(".quick-drop-field")).to_be_focused()
                page.locator(".quick-drop-field").fill("мысль" if lang == "ru" else "a thought")
                page.locator(".quick-drop").screenshot(path=str(SHOTS / f"drop-{lang}-{scheme}.png"))
                overflow = page.evaluate("(() => { const r = document.querySelector('.quick-drop'); return r.scrollWidth - r.clientWidth; })()")
                assert overflow <= 0, f"{lang} {scheme}: the box is {overflow} px wider than its window"
                ctx.close()

        # The main window's settings list Quick Drop's key and, for a Wayland desktop, its command.
        ctx = browser.new_context(viewport={"width": 1180, "height": 820})
        ctx.add_init_script(BRIDGE)
        main = ctx.new_page()
        main.route("**/api/**", api)
        main.goto(f"{BASE}/settings/desktop?lang=en")
        panel = main.locator(".settings-desktop")
        expect(panel).to_contain_text("Quick Drop into Atlas")
        expect(panel.locator("[data-setting='desktop.quickDrop']")).to_contain_text("Alt+Shift+D")
        expect(panel).to_contain_text("daedalus --quick-drop")
        main.screenshot(path=str(SHOTS / "settings-desktop-drop.png"))
        ctx.close()
        browser.close()
    print("quick drop: Enter drops with source desk and the window closes after its confirmation; Shift+Enter, Esc and the kept draft; paste, file, area and clipboard; unreachable host and refused session keep the draft; both boxes keep their drafts; settings row; ru/en dark/light")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
