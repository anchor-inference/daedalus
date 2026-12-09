"""The desktop application's update, from the sidebar's button to "Install and restart", with no command.

Updating the desktop application used to take terminal commands. Now a new release lights a blue
button in the foot of the desktop sidebar, beside Settings; it opens a dialog that downloads
the release, shows how far it got, and then installs it and lets the window close. Settings → About
shows the application's version and checks for a release on demand. The launcher still reports the
command it would have run, and the app must not draw it anywhere: the check looks for it in the whole
document, attributes included. The same card switches the update channel: Beta offers main's newer
commit, lists what it brings and hands the update to the launcher.

On a 390 px phone there is no sidebar, so no button. And one thing beside the update: on the empty start
screen a toast stack sits in the bottom-right corner, not lifted to the middle of the window by the
start page's composer standing there.

    cd miniapp && npm run build
    APP_URL=http://127.0.0.1:<port>/app CHROMIUM=... python3 tests/browser/check_desktop_update.py

With ``SHOTS=<directory>`` it also leaves pictures of the sidebar's foot and of the dialog ready to install, in
English and in Russian.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Page, expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from api_stub import LAUNCHER_COMMAND, LauncherStub, expect_app  # noqa: E402
from screenshots import BASE, CHROMIUM, INBOX, UNHANDLED, notify_frames, stub  # noqa: E402

SHOTS = os.environ.get("SHOTS", "")
WORDS = {
    "en": {"offer": "Update to 0.15.2", "current": "Installed now: 0.15.1", "notes": "What's new", "download": "Download", "install": "Install and restart",
           "closing": "Closing…", "mb": "/ 222 MB", "check": "Check"},
    "ru": {"offer": "Обновить до 0.15.2", "current": "Сейчас установлена 0.15.1", "notes": "Что нового", "download": "Скачать", "install": "Установить и перезапустить",
           "closing": "Закрываемся…", "mb": "/ 222 МБ", "check": "Проверить"},
}


def serve(page: Page, launcher: LauncherStub, *, empty: bool = False) -> None:
    def handle(route) -> None:  # type: ignore[no-untyped-def]
        request = route.request
        path = urlsplit(request.url).path
        rel = path[path.index("/api/"):] if "/api/" in path else ""
        posted = json.loads(request.post_data) if request.method == "POST" and request.post_data else None
        answered = launcher.answer(request.method, rel, posted)
        if answered is not None:
            status, body = answered
            return route.fulfill(status=status, content_type="application/json", body=json.dumps(body))
        if empty and rel == "/api/sessions":
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"sessions": [], "projects": []}))
        return stub(route)

    page.route("**/api/**", handle)


def go(page: Page, path: str, lang: str) -> None:
    page.goto(f"{BASE}{path}?token=t&lang={lang}")


def no_command(page: Page, where: str, problems: list[str]) -> None:
    if LAUNCHER_COMMAND in page.evaluate("document.documentElement.outerHTML"):
        problems.append(f"{where}: the launcher's command is on the page")


def startup_check(browser, problems: list[str]) -> None:  # type: ignore[no-untyped-def]
    """A fresh desktop launch asks for a release before the launcher's delayed check completes."""
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    launcher = LauncherStub()
    original_view = launcher.view

    def view() -> dict[str, object]:
        state = original_view()
        if "check" not in launcher.posts:
            state["checked_at"] = ""
        return state

    launcher.view = view  # type: ignore[method-assign]
    serve(page, launcher)
    go(page, "/agents", "en")
    for _ in range(50):
        if "check" in launcher.posts:
            break
        page.wait_for_timeout(100)
    if "check" not in launcher.posts:
        problems.append("a fresh desktop launch did not check for a newer release")
    context.close()


def shoot(page: Page, name: str, clip: dict | None = None) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"), clip=clip)  # type: ignore[arg-type]


def desktop(browser, lang: str, problems: list[str]) -> None:  # type: ignore[no-untyped-def]
    words = WORDS[lang]
    launcher = LauncherStub()
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
    page = context.new_page()
    serve(page, launcher)
    go(page, "/agents", lang)
    foot = page.locator("nav.sidebar .sidebar-foot")
    button = foot.locator("[data-nav='update']")
    expect(button).to_be_visible(timeout=20000)
    if button.get_attribute("aria-label") != words["offer"]:
        problems.append(f"{lang}: the sidebar's update button is named {button.get_attribute('aria-label')!r}")
    # In the foot, just before Settings.
    order = foot.locator("[data-nav]").evaluate_all("els => els.map(e => e.dataset.nav)")
    if order != ["account", "update", "settings"]:
        problems.append(f"{lang}: the sidebar's foot is {order}, not the account, the update and Settings")
    up, gear = button.bounding_box(), foot.locator("[data-nav='settings']").bounding_box()
    if not up or not gear or up["x"] + up["width"] > gear["x"] or abs(up["y"] - gear["y"]) > 1:
        problems.append(f"{lang}: the update button is not beside Settings: {up} / {gear}")
    button.hover()
    expect(page.locator(".tooltip").filter(has_text=words["offer"])).to_be_visible()
    if up:
        shoot(page, f"update-sidebar-{lang}", {"x": 0, "y": max(0, up["y"] - 120), "width": 360, "height": 260})
    no_command(page, f"{lang} sidebar", problems)

    # The dialog: the offer, then the download with its progress, then the install.
    button.click()
    sheet = page.locator(".update-sheet")
    expect(sheet).to_be_visible()
    expect(sheet.locator(".sheet-head h3")).to_have_text("Daedalus 0.15.2")
    expect(sheet.locator(".update-current")).to_have_text(words["current"])
    notes = sheet.locator(".update-notes")
    expect(notes).to_have_text(words["notes"])
    if notes.get_attribute("href") != "https://example.invalid/releases/tag/desktop-v0.15.2" or notes.get_attribute("target") != "_blank":
        problems.append(f"{lang}: What's new does not open the release page outside the app")
    no_command(page, f"{lang} offer", problems)
    sheet.locator("[data-update-action='download']").click()
    expect(sheet.locator("[data-update-bytes]")).to_contain_text(words["mb"])
    shoot(page, f"update-downloading-{lang}")
    if launcher.posts[-1:] != ["download"]:
        problems.append(f"{lang}: Download posted {launcher.posts}")
    install = sheet.locator("[data-update-action='install']")
    expect(install).to_have_text(words["install"], timeout=10000)
    no_command(page, f"{lang} ready", problems)
    box = sheet.bounding_box()
    if box:
        shoot(page, f"update-ready-{lang}", {"x": max(0, box["x"] - 16), "y": max(0, box["y"] - 16), "width": box["width"] + 32, "height": box["height"] + 32})
    install.click()
    expect(sheet.locator(".update-closing")).to_have_text(words["closing"])
    if launcher.posts[-1:] != ["install"]:
        problems.append(f"{lang}: Install posted {launcher.posts}")
    page.keyboard.press("Escape")

    # Settings → About: the version, and a check on demand.
    go(page, "/settings/about", lang)
    card = page.locator("[data-desktop-app]")
    expect(card.locator("[data-app-version]")).to_have_text("0.15.1", timeout=20000)
    check = card.locator("[data-update-check]")
    expect(check).to_have_text(words["check"])
    before = len(launcher.posts)
    check.click()
    page.wait_for_timeout(300)
    if launcher.posts[before:] != ["check"]:
        problems.append(f"{lang}: Check posted {launcher.posts[before:]}")
    expect(card.locator("[data-update-open]")).to_be_visible()
    shoot(page, f"update-about-{lang}")
    no_command(page, f"{lang} settings", problems)
    context.close()


def channel(browser, lang: str, problems: list[str]) -> None:  # type: ignore[no-untyped-def]
    """Settings → About's update channel: Stable by default, Beta on a press with main's newer commit
    offered at once, what it brings in the dialog, and the update handed to the launcher."""
    words = CHANNEL_WORDS[lang]
    launcher = LauncherStub()
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
    page = context.new_page()
    serve(page, launcher)
    go(page, "/settings/about", lang)
    card = page.locator("[data-desktop-app]")
    stable = card.locator("[role='radio'][data-value='stable']")
    expect(stable).to_have_attribute("aria-checked", "true", timeout=20000)
    if card.locator("[data-code-status]").count():
        problems.append(f"{lang}: Stable shows the agent code's row")
    card.locator("[role='radio'][data-value='beta']").click()
    expect(card.locator("[data-code-status]")).to_contain_text("main @ 3f2a1bc", timeout=10000)
    if launcher.posts[-1:] != ["channel"] or launcher.channel != "beta":
        problems.append(f"{lang}: Beta posted {launcher.posts}, channel {launcher.channel}")
    expect(card.locator("[data-update-channel='beta']")).to_contain_text(words["launcher"])
    # The switch itself says Beta: the row's words alone changed once while the segment stayed on Stable.
    expect(card.locator("[role='radio'][data-value='beta']")).to_have_attribute("aria-checked", "true")
    expect(stable).to_have_attribute("aria-checked", "false")
    shoot(page, f"update-channel-{lang}")
    card.locator("[data-code-open]").click()
    sheet = page.locator(".update-sheet")
    expect(sheet.locator("[data-code-commits] li")).to_have_count(2)
    sheet.locator("[data-code-action='update']").click()
    expect(card.locator("[data-code-status]")).to_contain_text(words["updating"], timeout=10000)
    if launcher.posts[-1:] != ["update-code"]:
        problems.append(f"{lang}: Update posted {launcher.posts}")
    context.close()


CHANNEL_WORDS = {
    "en": {"launcher": "still update only with a release", "updating": "Updating"},
    "ru": {"launcher": "только с выпуском", "updating": "Обновляемся"},
}


def phone(browser, problems: list[str]) -> None:  # type: ignore[no-untyped-def]
    context = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, color_scheme="dark", is_mobile=True, has_touch=True)
    page = context.new_page()
    serve(page, LauncherStub())
    go(page, "/agents", "en")
    page.wait_for_selector(".ph-top .ph-menu", timeout=20000)
    page.wait_for_timeout(500)
    if page.locator(".sb-update:visible").count():
        problems.append("the phone draws the sidebar's update button")
    context.close()


def toast_corner(browser, problems: list[str]) -> None:  # type: ignore[no-untyped-def]
    """A toast on the empty start screen sits in the corner, not over the composer's middle of the page."""
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
    page = context.new_page()
    serve(page, LauncherStub(), empty=True)
    finished = next(e for e in INBOX if e["id"] == 31)
    stub.events = notify_frames(finished)  # type: ignore[attr-defined]
    try:
        go(page, "/agents", "en")
        page.wait_for_selector(".notice-toasts .notice-toast", timeout=20000)
        page.wait_for_timeout(400)
        stack = page.locator(".notice-toasts").bounding_box()
        print("start screen, stack:", stack)
        if not stack or 900 - (stack["y"] + stack["height"]) > 40 or stack["x"] + stack["width"] < 1440 - 40:
            problems.append(f"the toast stack on the start screen is not in the bottom-right corner: {stack}")
    finally:
        stub.events = ""  # type: ignore[attr-defined]
        context.close()


def run() -> int:
    problems: list[str] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=CHROMIUM)
        startup_check(browser, problems)
        for lang in ("en", "ru"):
            desktop(browser, lang, problems)
            channel(browser, lang, problems)
        phone(browser, problems)
        toast_corner(browser, problems)
        browser.close()
    print("problems:", problems or "none")
    return 1 if problems else 0


if __name__ == "__main__":
    expect_app(BASE)
    failed = run()
    sys.exit(failed or UNHANDLED.report())
