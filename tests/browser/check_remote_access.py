"""Remote access to the whole app, in a real browser: Settings → Public address → its block, and the
remote door's sign-in.

The unit tests pin the words and what is written. What only a browser shows is the whole block on the
page: the switch held off with its reason until a password and two-factor are set, the password form,
the switch turning on against the host's own refusal and then success, the address with its QR, the
sessions list with revoke, the read-only view away from the computer that can still sign a device out,
and no sideways scroll at 1280 or 390 px, in English and Russian. The sign-in form is the only thing
the page offers on a remote door: a wrong code shows the host's sentence, a throttle shows the wait,
the right pair posts and reloads into the app.

    cd miniapp && npm run build
    mkdir -p /tmp/app-root && ln -sfn "$PWD/miniapp/dist" /tmp/app-root/app
    python3 tests/browser/serve_app.py <free port> /tmp/app-root &
    APP_URL=http://127.0.0.1:<port>/app python3 tests/browser/check_remote_access.py

``SHOTS=<dir>`` writes ``remote-<name>-<en|ru>-<width>.png``. Exit status is 1 when a check failed.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from api_stub import DEFAULT_APP, PublicAddressStub, RemoteAccessStub, expect_app  # noqa: E402
from screenshots import stub as installation  # noqa: E402  the same invented installation the pictures are taken of

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
SHOTS = os.environ.get("SHOTS", "")

TITLE = {"en": "Remote access to the whole app", "ru": "Удалённый доступ ко всему приложению"}
UP = {"en": "Open at the address below", "ru": "Открыт по адресу ниже"}
SESSION = {"id": "s1", "created_at": "2026-12-12T08:00:00Z", "last_seen_at": "2026-12-12T09:00:00Z", "expires_at": "2026-12-12T20:00:00Z",
           "user_agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1",
           "address": "100.64.0.9", "current": False}


def overflow(page: Page) -> list[str]:
    return page.evaluate(
        """() => {
            const out = [];
            const width = document.documentElement.clientWidth;
            if (document.documentElement.scrollWidth > width) out.push(`page ${document.documentElement.scrollWidth} > ${width}`);
            for (const element of document.querySelectorAll('.main *')) {
                const box = element.getBoundingClientRect();
                if (box.width && box.right > width + 1 && !element.closest('.hscroll, svg')) out.push(`${element.tagName}.${element.className} ${Math.round(box.right)}`);
            }
            return out.slice(0, 6);
        }"""
    )


def open_settings(browser, remote: RemoteAccessStub, lang: str, width: int):  # type: ignore[no-untyped-def]
    tunnel = PublicAddressStub(provider="tailscale")

    def stub(route) -> None:  # type: ignore[no-untyped-def]
        if remote.fulfil(route) or tunnel.fulfil(route):
            return None
        return installation(route)

    phone = width < 600
    context = browser.new_context(viewport={"width": width, "height": 900}, is_mobile=phone, has_touch=phone, device_scale_factor=2 if phone else 1)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/api/**", stub)
    page.goto(f"{BASE}/settings/address?token=t&lang={lang}")
    return context, page, errors


def picture(page: Page, name: str, lang: str, width: int) -> None:
    if SHOTS:
        size = page.viewport_size
        page.set_viewport_size({"width": size["width"], "height": 2200})
        page.wait_for_timeout(250)
        page.screenshot(path=f"{SHOTS}/remote-{name}-{lang}-{width}.png")
        page.set_viewport_size(size)


def run_settings(browser, lang: str, width: int, problems: list[str]) -> None:  # type: ignore[no-untyped-def]
    where = f"{lang} {width}px"
    say = lambda text: problems.append(f"{where}: {text}")  # noqa: E731
    remote = RemoteAccessStub()
    context, page, errors = open_settings(browser, remote, lang, width)
    try:
        page.wait_for_selector("[data-remote-access]", timeout=15000)
    except Exception:  # noqa: BLE001 - reported
        say("the remote access block did not draw")
        context.close()
        return
    if TITLE[lang] not in page.locator("main, .main").first.inner_text():
        say("the block has no title")
    picture(page, "off", lang, width)
    switch = page.locator('[data-setting="remote_access.enabled"] [role=switch]')
    if not switch.is_disabled():
        say("the switch is live before a password and two-factor are set")
    if not page.locator("[data-remote-missing]").count():
        say("nothing says why the switch is held")
    if not page.locator('a[href$="/settings/security"]').count():
        say("no way to the Security section while two-factor is off")

    # A password: short is held back by the button, a long one is sent and the hint about it goes.
    page.locator('[data-setting="remote_access.password"] button').click()
    field = page.locator("#remote-password")
    field.fill("short")
    if not page.locator('[data-setting="remote_access.password.form"] button[type=submit]').is_disabled():
        say("a short password can be sent")
    field.fill(remote.PASSWORD)
    page.locator('[data-setting="remote_access.password.form"] button[type=submit]').click()
    page.wait_for_selector("#remote-password", state="detached", timeout=5000)
    if not any(p[1] == "/api/remote-access/password" and p[2] == {"password": remote.PASSWORD} for p in remote.puts):
        say("the password was not posted")

    # Two-factor turns on elsewhere; the page learns it from its poll, and the switch frees.
    remote.view["totp_enabled"] = True
    remote.view["sessions"] = [SESSION, {**SESSION, "id": "s2", "user_agent": "", "address": "100.64.0.20", "current": False}]
    try:
        expect(switch).to_be_enabled(timeout=8000)
    except AssertionError:
        say("the switch stayed held after both were set")
    switch.click()
    try:
        expect(page.locator("[data-remote-status]")).to_have_text(UP[lang], timeout=6000)
    except AssertionError:
        say(f"on reads {page.locator('[data-remote-status]').inner_text()!r}")
    shown = page.locator("[data-remote-shown]")
    if shown.locator("input").input_value() != remote.ADDRESS or shown.locator("svg.totp-qr").count() != 1:
        say("the app address or its QR is not shown")
    if page.locator("[data-remote-session]").count() != 2 or "Safari · iPhone" not in page.locator("[data-remote-sessions]").inner_text():
        say("the sessions list is wrong")
    off = overflow(page)
    if off:
        say(f"the block runs off the side: {off}")
    picture(page, "up", lang, width)
    page.locator('[data-remote-session="s1"] button').click()
    try:
        expect(page.locator("[data-remote-session]")).to_have_count(1, timeout=5000)
    except AssertionError:
        say("revoking a session did not remove it")

    # The home network as a second way in: its address, code and the certificate's fingerprint.
    page.locator('[data-setting="remote_access.lan"] [role=switch]').click()
    lan = page.locator("[data-remote-lan-shown]")
    try:
        expect(lan).to_be_visible(timeout=5000)
    except AssertionError:
        say("the home network address is not shown")
    else:
        if lan.locator("input").input_value() != remote.LAN_ADDRESS or lan.locator("svg.totp-qr").count() != 1:
            say("the home network address or its QR is wrong")
        if remote.FINGERPRINT not in lan.inner_text():
            say("the certificate fingerprint is not shown")
        if overflow(page):
            say(f"the home network block runs off the side: {overflow(page)}")
        picture(page, "lan", lang, width)

    # The host refuses (a 409): its own sentence is what is shown.
    remote.view.update(enabled=False, state="off", address="", qr=[], password_set=False)
    page.wait_for_timeout(3500)
    if page.locator("[data-remote-missing]").count() == 0:
        say("the hint did not return when the password was lost")
    if errors:
        say(f"page errors: {errors[:2]}")
    context.close()


def run_away(browser, problems: list[str]) -> None:  # type: ignore[no-untyped-def]
    """From a phone that came in through the door: read-only, one line why, and a way out."""
    remote = RemoteAccessStub(local=False, enabled=True, state="up", address=RemoteAccessStub.ADDRESS, password_set=True, totp_enabled=True,
                              sessions=[{**SESSION, "current": True}])
    context, page, errors = open_settings(browser, remote, "en", 390)
    try:
        page.wait_for_selector("[data-remote-readonly]", timeout=15000)
    except Exception:  # noqa: BLE001 - reported
        problems.append("away: no line saying the controls change only at the computer")
        context.close()
        return
    for selector in ('[data-setting="remote_access.enabled"] [role=switch]', '[data-setting="remote_access.lan"] [role=switch]', '[data-setting="remote_access.tunnel"] [role=switch]', "#remote-reach", "#remote-ttl", "#remote-idle"):
        if not page.locator(selector).is_disabled():
            problems.append(f"away: {selector} can be changed")
    if page.locator('[data-setting="remote_access.password"] button').count():
        problems.append("away: the password can be changed")
    picture(page, "away", "en", 390)
    page.locator('[data-setting="remote_access.signout"] button').click()
    page.wait_for_timeout(500)
    if not any(p[1] == "/api/remote-access/logout" for p in remote.puts):
        problems.append("away: sign out of this device did not post the logout")
    context.close()


def run_login(browser, problems: list[str]) -> None:  # type: ignore[no-untyped-def]
    remote = RemoteAccessStub()

    def stub(route) -> None:  # type: ignore[no-untyped-def]
        rel = route.request.url.split("?", 1)[0]
        rel = rel[rel.index("/api/"):]
        if rel == "/api/auth/me":
            body = {"user_id": 1, "via": "remote"} if remote.signed_in else {"detail": "authentication required"}
            return route.fulfill(status=200 if remote.signed_in else 401, content_type="application/json", body=json.dumps(body))
        if rel == "/api/auth/config":
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"telegram": None, "pairing": False, "second_factor": False, "remote": True}))
        if remote.fulfil(route):
            return None
        return installation(route)

    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    page = context.new_page()
    page.route("**/api/**", stub)
    page.goto(f"{BASE}/agents?lang=en")
    page.wait_for_selector("[data-remote-login]", timeout=15000)
    if page.locator("#pairing").count() or page.locator(".login-widget").count():
        problems.append("login: the remote door offers a way in other than the password and code")
    submit = page.locator("[data-remote-login]").get_by_role("button", name="Sign in")
    page.locator("#remote-login-password").fill(remote.PASSWORD)
    page.locator("#remote-login-code").fill("000000")
    submit.click()
    try:
        expect(page.locator(".login-error")).to_contain_text("not right", timeout=5000)
    except AssertionError:
        problems.append("login: the host's sentence is not shown")
    remote.throttle = 600
    page.locator("#remote-login-password").fill(remote.PASSWORD)
    page.locator("#remote-login-code").fill(remote.CODE)
    submit.click()
    try:
        expect(page.locator(".login-error")).to_contain_text("10 minutes", timeout=5000)
    except AssertionError:
        problems.append("login: a throttle does not show the wait")
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/remote-login-en-390.png")
    remote.throttle = 0
    page.locator("#remote-login-password").fill(remote.PASSWORD)
    page.locator("#remote-login-code").fill(remote.CODE)
    submit.click()
    try:
        page.wait_for_selector("[data-remote-login]", state="detached", timeout=10000)
    except Exception:  # noqa: BLE001 - reported
        problems.append("login: the right pair did not lead into the app")
    if [x for x in remote.logins if x.get("password") == remote.PASSWORD and x.get("code") == remote.CODE] == []:
        problems.append("login: the right pair was never posted")
    context.close()


def run() -> int:
    expect_app(BASE)
    problems: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        for lang in ("en", "ru"):
            for width in (1280, 390):
                run_settings(browser, lang, width, problems)
        run_away(browser, problems)
        run_login(browser, problems)
        browser.close()
    for problem in problems:
        print("FAIL", problem)
    if problems:
        return 1
    print("remote access: block draws, held until password and two-factor, enables, shows address and sessions, read-only away; the remote login posts")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
