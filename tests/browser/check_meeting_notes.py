"""A long recording in the composer becomes its words in the field and, when asked, a meeting note saved
into the chat's Notes; and Settings → Transcripts turns tidying on with its model. In a real browser.

The microphone is Chromium's own fake device, so MediaRecorder and the WAV conversion are the browser's
real ones; a minute of recording is the page's clock run forward, not a minute waited. The host is the
shared stub, whose job moves a step at each poll. What is asserted:

- past a minute the bar offers Meeting notes, and pressing it marks the recording for notes;
- the recording goes up as a 16 kHz WAV, its progress is shown, and its tidied words land in the field,
  with the original one press away;
- the note opens in a window, can be edited, and is saved into the chat's notes with its title;
- a long recording without notes, followed across a reload, still lands its words and offers notes after;
- cancelling a recording under way tells the host and leaves nothing behind;
- on a phone the window fits the screen;
- Settings → Transcripts saves tidying on, and its model.

    cd miniapp && npm run build
    python3 tests/browser/serve_app.py 8142 /tmp/app-root &
    APP_URL=http://127.0.0.1:8142/app python3 tests/browser/check_meeting_notes.py

SHOTS=<dir> writes the pictures: the settings, the window and the saved note, in English and Russian.
Exit status is the number of checks that failed.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import screenshots as shots  # noqa: E402
from api_stub import DEFAULT_APP, MEETINGS, NOTES, expect_app, field_text, fulfil_shared  # noqa: E402
from waiting import until  # noqa: E402

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
SHOTS = os.environ.get("SHOTS", "")
SESSION = shots.S6
SAVED: list[dict] = []


def stub(route) -> None:  # type: ignore[no-untyped-def]
    request = route.request
    path = request.url.split("?", 1)[0]
    rel = path[path.index("/api/"):]
    if rel == "/api/asr":
        return shots.respond(route, {"configured": True, "reason": "", "provider": "", "model": "", "max_seconds": 600, "autosend": False, "transcriber": "gigaam-ru", "fallback": ""})
    if f"/api/sessions/{SESSION}/meeting" in rel and fulfil_shared(route):
        return None
    if rel.endswith("/api/settings/validate"):
        return shots.respond(route, {"valid": True, "stale": False, "problems": []})
    if rel == "/api/settings":
        if request.method == "PUT":
            SAVED.append(json.loads(request.post_data or "{}"))
        settings = {**shots.SETTINGS, "revision": "r1"}
        if SAVED:
            settings = {**settings, "asr": {**settings["asr"], **SAVED[-1].get("asr", {})}}
        return shots.respond(route, settings)
    return shots.stub(route)


def new_context(browser, **options):  # type: ignore[no-untyped-def]
    context = browser.new_context(color_scheme=options.pop("scheme", "dark"), **options)
    context.grant_permissions(["microphone"], origin=BASE.split("/app")[0])
    context.add_init_script("try { localStorage.setItem('daedalus.session.panel', '0'); } catch (e) {}")
    return context


def open_session(context, lang: str = "en", scheme: str = "dark") -> Page:  # type: ignore[no-untyped-def]
    page = context.new_page()
    page.clock.install()
    page.route("**/api/**", stub)
    page.goto(f"{BASE}/agents/{SESSION}?token=t&scheme={scheme}&lang={lang}")
    page.wait_for_selector(".composer .mic", timeout=15000)
    return page


def field(page: Page):  # type: ignore[no-untyped-def]
    return page.locator(".composer .composer-field")


def record_long(page: Page, *, notes: bool) -> None:
    """A recording that runs past the minute: a second of the fake device, the clock run on past sixty."""
    page.locator(".composer .mic").click()
    page.wait_for_selector(".voicebar[data-phase=recording]", timeout=5000)
    page.wait_for_timeout(1200)
    page.clock.fast_forward("01:05")
    meeting = page.locator(".voicebar-meeting")
    meeting.wait_for(timeout=5000)
    if notes:
        meeting.click()
    page.wait_for_timeout(300)


def run(browser) -> list[str]:  # type: ignore[no-untyped-def]
    problems: list[str] = []

    def check(ok: bool, what: str) -> None:
        print(("ok   " if ok else "FAIL ") + what)
        if not ok:
            problems.append(what)

    # Past a minute, marked for notes: words in the field, then the note's window, then Notes.
    MEETINGS.reset()
    NOTES.reset()
    context = new_context(browser, viewport={"width": 1920, "height": 1080})
    page = open_session(context)
    field(page).fill("Before the call:")
    record_long(page, notes=True)
    button = page.locator(".voicebar-meeting")
    check(button.get_attribute("aria-pressed") == "true", "pressed, Meeting notes marks the recording for notes")
    page.locator(".voicebar-stop").click()
    card = page.locator(".meeting-card.meeting-progress")
    card.wait_for(timeout=10000)
    check(card.is_visible(), "the recording's progress is shown above the field")
    until(page, lambda: bool(MEETINGS.uploads))
    form = MEETINGS.uploads[0] if MEETINGS.uploads else b""
    check(b"RIFF" in form and b"audio/wav" in form and b'name="notes"\r\n\r\ntrue' in form, "it went up as a WAV, with its notes asked for")
    check(b"\x80>\x00\x00" in form[:2000], "at 16 kHz")
    page.wait_for_function("() => document.querySelector('.composer .composer-field').textContent.includes('Anna writes the changelog')", timeout=15000)
    value = field_text(field(page))
    check(value.startswith("Before the call:\n\n") and "So we move the release to Friday." in value, f"the tidied words land after the typed text ({value[:80]!r})")
    versions = page.locator(".voice-versions")
    check(versions.is_visible() and "DeepSeek Flash" in versions.inner_text(), "the field says the words were tidied, and by what")
    versions.locator("[data-action=swap]").click()
    check("so uh we move the release" in field_text(field(page)), "one press gives back the words as they were heard")
    versions.locator("[data-action=swap]").click()
    check("So we move the release to Friday." in field_text(field(page)), "and another the tidied ones")

    sheet = page.locator(".meeting-sheet")
    sheet.wait_for(timeout=15000)
    check(sheet.locator(".meeting-sheet-title").input_value() == "Weekly standup", "the note opens in a window, titled")
    headings = sheet.locator(".meeting-sheet-preview :is(h1, h2, h3, h4)").all_inner_texts()
    check(["Summary", "Decisions", "Action items", "Open questions"] == [h.strip() for h in headings], f"with its sections drawn ({headings})")
    check(sheet.locator(".meeting-sheet-preview details summary").inner_text().strip() == "Transcript", "and the transcript folded away at the end")
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/meeting-notes-window-en.png")
    sheet.locator("[role=radio]:has-text('Write'), button:has-text('Write')").first.click()
    body = sheet.locator(".meeting-sheet-body")
    check(body.is_visible() and "## Action items" in body.input_value(), "Edit shows the Markdown")
    body.fill(body.input_value().replace("The release moves to Friday", "The release moves to Friday, agreed by all"))
    sheet.locator(".meeting-sheet-title").fill("Standup, Monday")
    sheet.locator("[data-action=save]").click()
    until(page, lambda: any(w[1].endswith("/note") for w in MEETINGS.writes))
    saved = [w for w in MEETINGS.writes if w[1].endswith("/note")]
    note = saved[0][2] if saved else {}
    check(bool(saved) and note.get("title") == "Standup, Monday" and "agreed by all" in note.get("body", "") and note.get("body", "").startswith("# Standup, Monday"), f"Save sends the edited note ({str(note)[:120]})")
    page.wait_for_timeout(300)
    check(not sheet.is_visible() and not page.locator(".meeting-card").is_visible(), "saved, the window and the card are gone")
    listing = NOTES.listing(SESSION)
    titles = [n["title"] for n in listing["chat"]["notes"]]
    check(titles == ["Standup, Monday"], f"the note is in the chat's notes ({titles})")
    context.close()

    # The note in the Notes panel, as it was saved.
    for lang in ("en", "ru"):
        context = new_context(browser, viewport={"width": 1920, "height": 1080})
        page = context.new_page()
        page.route("**/api/**", stub)
        page.goto(f"{BASE}/agents/{SESSION}?token=t&scheme=dark&lang={lang}&panel=notes")
        page.wait_for_selector(".notes-panel .note-card", timeout=15000)
        if SHOTS:
            page.screenshot(path=f"{SHOTS}/meeting-notes-list-{lang}.png")
        page.locator(".notes-panel .note-card .note-open").first.click()
        page.wait_for_timeout(800)
        check("agreed by all" in page.locator(".notes-panel").inner_text(), f"{lang}: the saved note reads as it was edited")
        if SHOTS:
            page.screenshot(path=f"{SHOTS}/meeting-notes-saved-{lang}.png")
        context.close()

    # Without notes, across a reload: the words still land, and the notes are offered after.
    MEETINGS.reset()
    context = new_context(browser, viewport={"width": 1440, "height": 900})
    page = open_session(context)
    record_long(page, notes=False)
    page.locator(".voicebar-stop").click()
    page.locator(".meeting-card.meeting-progress").wait_for(timeout=10000)
    until(page, lambda: bool(MEETINGS.jobs))
    check(b'name="notes"\r\n\r\nfalse' in (MEETINGS.uploads[0] if MEETINGS.uploads else b""), "unmarked, the recording asks for no notes")
    page.reload()
    page.wait_for_selector(".composer .mic", timeout=15000)
    page.wait_for_function("() => document.querySelector('.composer .composer-field').textContent.includes('Anna writes the changelog')", timeout=20000)
    check(True, "after a reload the job is followed and its words land")
    offer = page.locator(".meeting-offer-notes")
    offer.wait_for(timeout=10000)
    check("min recorded" in offer.inner_text(), f"a long recording offers notes once its words are in ({offer.inner_text()!r})")
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/meeting-notes-offer-en.png")
    offer.locator("[data-action=notes]").click()
    page.locator(".meeting-sheet").wait_for(timeout=15000)
    check(any(w[1].endswith("/notes") for w in MEETINGS.writes), "Make notes asks the host for them")
    page.locator(".meeting-sheet .sheet-head [aria-label='Close']").click()
    ready = page.locator(".meeting-card.meeting-ready")
    ready.wait_for(timeout=5000)
    check(ready.is_visible(), "closed unsaved, the note waits above the field to be opened again")
    ready.locator("[data-action=open]").click()
    check(page.locator(".meeting-sheet").is_visible(), "and opens again")
    context.close()

    # Cancel while it is heard: the host is told, nothing stays.
    MEETINGS.reset()
    context = new_context(browser, viewport={"width": 1440, "height": 900})
    page = open_session(context)
    record_long(page, notes=False)
    page.locator(".voicebar-stop").click()
    progress = page.locator(".meeting-card.meeting-progress")
    progress.wait_for(timeout=10000)
    until(page, lambda: bool(MEETINGS.jobs))
    progress.locator(".iconbtn").click()
    until(page, lambda: any(w[0] == "DELETE" for w in MEETINGS.writes))
    check(any(w[0] == "DELETE" for w in MEETINGS.writes), "cancel tells the host")
    page.wait_for_timeout(2000)
    check(not page.locator(".meeting-card").is_visible() and "Anna" not in field_text(field(page)), "and nothing lands or stays")
    page.reload()
    page.wait_for_selector(".composer .mic", timeout=15000)
    page.wait_for_timeout(800)
    check(not page.locator(".meeting-card").is_visible(), "not even after a reload")
    context.close()

    # The window on a phone, and in Russian, light and dark.
    for lang, scheme, options, name in (
        ("ru", "dark", {"viewport": {"width": 1920, "height": 1080}}, "meeting-notes-window-ru"),
        ("en", "light", {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True}, "meeting-notes-window-phone-en"),
        ("ru", "light", {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True}, "meeting-notes-window-phone-ru"),
    ):
        MEETINGS.reset()
        context = new_context(browser, scheme=scheme, **options)
        page = open_session(context, lang, scheme)
        page.locator(".composer input[type=file]").first.set_input_files(files=[{"name": "standup.m4a", "mimeType": "audio/mp4", "buffer": b"\0" * 2048}])
        page.locator(".meeting-offer .btn.primary").click()
        sheet = page.locator(".meeting-sheet")
        sheet.wait_for(timeout=15000)
        width = options["viewport"]["width"]  # type: ignore[index]
        box = sheet.bounding_box() or {"x": -1, "width": 0}
        check(0 <= box["x"] and box["x"] + box["width"] <= width + 1, f"{name}: the window fits the screen ({box})")
        check(page.evaluate("document.documentElement.scrollWidth") <= width, f"{name}: nothing scrolls sideways")
        if SHOTS:
            page.screenshot(path=f"{SHOTS}/{name}.png")
        context.close()

    # Settings → Transcripts: tidying on, and its model.
    for lang, scheme in (("en", "dark"), ("ru", "light"), ("en", "light"), ("ru", "dark")):
        SAVED.clear()
        context = new_context(browser, viewport={"width": 1920, "height": 1080}, scheme=scheme)
        page = context.new_page()
        page.route("**/api/**", stub)
        page.goto(f"{BASE}/settings/transcripts?token=t&scheme={scheme}&lang={lang}")
        switch = page.locator("[data-setting='asr.cleanup'] [role=switch]")
        switch.wait_for(timeout=15000)
        check(switch.get_attribute("aria-checked") == "false", f"{lang}: tidying is off by default")
        check(page.locator("[data-setting='assist.meeting_preset']").is_visible(), f"{lang}: the meeting notes model has its row")
        switch.click()
        until(page, lambda: bool(SAVED))
        check(bool(SAVED) and SAVED[-1]["asr"].get("cleanup") is True and SAVED[-1]["asr"].get("api_key") == "", f"{lang}: turning it on saves [asr].cleanup and never the key")
        model = page.locator("[data-setting='asr.cleanup_preset']")
        model.wait_for(timeout=5000)
        check(model.locator("#cleanup-effort").is_visible(), f"{lang}: the tidying model has its effort beside it")
        if SHOTS:
            page.screenshot(path=f"{SHOTS}/settings-transcripts-{lang}-{scheme}.png")
        context.close()
    context = new_context(browser, viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    page = context.new_page()
    page.route("**/api/**", stub)
    page.goto(f"{BASE}/settings/transcripts?token=t&scheme=dark&lang=ru")
    page.locator("[data-setting='asr.cleanup']").wait_for(timeout=15000)
    check(page.evaluate("document.documentElement.scrollWidth") <= 390, "phone: Settings → Transcripts does not scroll sideways")
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/settings-transcripts-phone-ru.png")
    context.close()
    return problems


def main() -> int:
    expect_app(BASE)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM, args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required"])
        try:
            problems = run(browser)
        finally:
            browser.close()
    failed = len(problems) + shots.UNHANDLED.report()
    print(f"\n{'all meeting-notes checks hold' if not failed else f'{failed} meeting-notes checks failed'}")
    return failed


if __name__ == "__main__":
    sys.exit(main())
