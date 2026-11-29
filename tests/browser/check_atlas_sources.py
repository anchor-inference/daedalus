"""Sources: a Telegram sign-in by phone with a wrong code and then the cloud password, a log out, a
sign-in by QR that turns into the password step once scanned, the chats where Saved Messages is on and
a private chat is ticked, an import that meets Telegram's flood wait and is paused and resumed, and the
other sources as cards with a way to the calendar's own connections."""
from __future__ import annotations

import os
from datetime import date, datetime, timedelta

from api_stub import ATLAS, DEFAULT_APP, expect_app
from atlas_stub import range_messages
from playwright.sync_api import sync_playwright
from screenshots import UNHANDLED, stub

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
TODAY = "(() => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`; })()"
"""The browser's own today, as the import form's quick choices count it."""


def main() -> int:
    expect_app(BASE)
    tg = ATLAS.telegram
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM, headless=True, args=["--no-sandbox"])
        # ``TZ_UI`` puts the browser in another zone than this machine (``Pacific/Kiritimati`` is UTC+14, a day
        # apart from UTC most of the day) and ``CLOCK_UI`` starts its clock at another moment, so the range's count
        # is proven not to depend on today's date or on where the check runs.
        zone = os.environ.get("TZ_UI") or None
        context = browser.new_context(viewport={"width": 1920, "height": 1080}, color_scheme="dark", timezone_id=zone)
        if os.environ.get("CLOCK_UI"):
            context.clock.install(time=datetime.fromisoformat(os.environ["CLOCK_UI"]))
        page = context.new_page()
        if os.environ.get("CLOCK_UI"):
            # Time flows from the moment it was set to, so the import's polling and its flood countdown still run.
            page.clock.resume()
        page.route("**/api/**", stub)
        page.goto(f"{BASE}/atlas/sources/telegram?token=t&lang=ru")
        page.wait_for_selector(".atlas-tg-signin[data-step='choose']")
        # By phone: a number that is not one, a wrong code, then the cloud password (wrong, then right).
        page.locator(".atlas-tg-signin [role='radio']").nth(1).click()
        page.locator(".atlas-tg-signin input[type='tel']").fill("+7 999 1234")
        page.locator("[data-action='tg-send']").click()
        page.wait_for_selector(".atlas-tg-error[data-error='phone_invalid']")
        page.locator(".atlas-tg-signin input[type='tel']").fill("+7 999 123-45-34")
        page.locator("[data-action='tg-send']").click()
        page.wait_for_selector(".atlas-tg-signin[data-step='code']")
        page.locator(".atlas-tg-code").fill("11111")
        page.locator("[data-action='tg-verify']").click()
        page.wait_for_selector(".atlas-tg-error[data-error='code_invalid']")
        page.locator(".atlas-tg-code").fill(tg.CODE)
        page.locator("[data-action='tg-verify']").click()
        page.wait_for_selector(".atlas-tg-signin[data-step='password']")
        assert page.locator(".atlas-tg-stepper li.on").inner_text().startswith("3")
        page.locator(".atlas-tg-signin input[type='password']").fill("wrong")
        page.locator("[data-action='tg-password']").click()
        page.wait_for_selector(".atlas-tg-error[data-error='password_invalid']")
        page.locator(".atlas-tg-signin input[type='password']").fill(tg.PASSWORD)
        page.locator("[data-action='tg-password']").click()
        page.wait_for_selector(".atlas-tg-account")
        assert "+7•••••••34" in page.locator(".atlas-tg-account").inner_text()
        # Log out asks first.
        page.locator("[data-action='tg-logout']").click()
        page.locator("[role='alertdialog'] .btn.danger, .confirm .btn.danger").last.click()
        page.wait_for_selector(".atlas-tg-signin[data-step='choose']")
        assert not tg.logged_in
        # By QR: the picture, then the password step once the phone has scanned it.
        page.locator("[data-action='tg-qr']").click()
        page.wait_for_selector(".atlas-tg-qrbox img")
        page.wait_for_selector(".atlas-tg-signin[data-step='password']", timeout=10000)
        page.locator(".atlas-tg-signin input[type='password']").fill(tg.PASSWORD)
        page.locator("[data-action='tg-password']").click()
        page.wait_for_selector(".atlas-tg-account")
        # Chats: reading only, Saved Messages on, a private chat off until ticked.
        page.wait_for_selector(".atlas-tg-chat[data-chat='saved'].on")
        assert page.locator(".atlas-tg-chat[data-chat='1000001'].on").count() == 0
        page.locator(".atlas-tg-chat[data-chat='1000001'] [role='switch']").click()
        page.wait_for_selector(".atlas-tg-chat[data-chat='1000001'].on")
        assert "1000001" in tg.policy["allowlist"]
        # The importer: a flood wait counted down, a pause, a resume.
        # Before it starts: the model that will compile it and what that costs, and a confirmation when the
        # estimate is over the threshold (4,200 messages at $0.0011 is about $4.62, over $0.50).
        estimate = page.locator(".atlas-tg-estimate")
        estimate.wait_for()
        assert "DeepSeek V4 Flash" in estimate.inner_text() and "4200" in estimate.inner_text().replace(" ", "").replace("\u00a0", ""), estimate.inner_text()
        assert "DeepSeek V4 Flash" in page.locator(".atlas-compile [data-link='compile-model']").first.inner_text()
        # The line follows the Since field: three days back is the messages of those days, said with the range in
        # words, never the whole chat (an import of three days once announced "12 of ~4657").
        # The stub counts from the day the browser calls today, as the host counts from the date the page sends:
        # counted on this machine's UTC day it said 4, not 6, past local midnight east of UTC.
        tg.today = date.fromisoformat(page.evaluate(TODAY))
        page.locator(".atlas-tg-quick [data-since='3d']").click()
        since = page.locator("input[type='date']").first.input_value()
        assert since == (tg.today - timedelta(days=2)).isoformat(), (since, tg.today)
        wanted = range_messages(date.fromisoformat(since), tg.today)
        assert wanted == 6, wanted
        page.wait_for_function(f"() => (document.querySelector('.atlas-tg-estimate')?.textContent || '').includes(' {wanted} ')", timeout=10000)
        line = estimate.inner_text()
        assert "4200" not in line.replace(" ", "").replace("\u00a0", "") and ("по сегодня" in line or "to today" in line), line
        assert page.locator("input[type='date']").first.input_value(), "the quick choice fills the date field"
        page.locator(".atlas-tg-quick [data-since='all']").click()
        page.wait_for_function("() => (document.querySelector('.atlas-tg-estimate')?.textContent || '').replace(/\\s/g, '').includes('4200')", timeout=10000)
        # Earlier imports say the dates they covered.
        assert any(ch.isdigit() for ch in page.locator(".atlas-tg-past-m").first.inner_text().split("·")[-2]), page.locator(".atlas-tg-past-m").first.inner_text()
        if os.environ.get("CLOCK_UI"):
            # The running import's flood countdown is timed by the stub on this machine's real clock, which a moved
            # browser clock cannot share: with ``CLOCK_UI`` the check covers the form, whose dates are the browser's.
            print("check_atlas_sources (form at a moved clock): ok")
            return 0
        page.locator("[data-action='tg-import']").click()
        dialog = page.locator(".confirm .dialog")
        dialog.wait_for()
        assert "DeepSeek V4 Flash" in dialog.inner_text() and "$4.62" in dialog.inner_text(), dialog.inner_text()
        dialog.locator(".btn.primary").click()
        page.wait_for_selector(".atlas-tg-job[data-status='running']")
        page.wait_for_selector(".atlas-tg-flood", timeout=15000)
        left = int(page.locator(".atlas-tg-flood").get_attribute("data-flood"))
        assert 0 < left <= 12, left
        page.locator("[data-action='tg-pause']").click()
        page.wait_for_selector(".atlas-tg-job[data-status='paused']")
        page.locator("[data-action='tg-resume']").click()
        page.wait_for_selector(".atlas-tg-job[data-status='running']")
        assert page.locator(".atlas-tg-past li").count() >= 2
        # A day of an import tried as a batch: what would be filed and what the one call cost, nothing written.
        page.locator("[data-action='tg-try-day']").first.click()
        page.locator("[data-action='tg-dry-run']").first.click()
        page.wait_for_selector(".atlas-dry-result [data-action-kind='create']")
        # What the dry run opened: the article read, the profile behind a sign-in said to be so.
        page.wait_for_selector(".atlas-dry-looked [data-status='read']")
        assert page.locator(".atlas-dry-looked [data-status='login']").count() == 1
        assert any(w[1].endswith("/dry-run") for w in ATLAS.writes)
        # The other sources, on the Vault tab, and the calendar's connections reached rather than redrawn.
        page.locator(".atlas-place-tabs [data-tab='vault']").click()
        page.wait_for_selector(".atlas-src-card[data-source='vault'] .atlas-src-path")
        assert page.locator(".atlas-src-card[data-source='vault'] .atlas-src-path").inner_text().strip()
        page.locator("[data-action='reindex']").click()
        page.wait_for_timeout(200)
        href = page.locator("[data-action='calendar']").get_attribute("href")
        assert href and "connections" in href
        context.close()
        context = browser.new_context(viewport={"width": 390, "height": 844}, color_scheme="dark", is_mobile=True, has_touch=True)
        page = context.new_page()
        page.route("**/api/**", stub)
        page.goto(f"{BASE}/atlas/sources/telegram?token=t&lang=ru")
        page.wait_for_selector(".atlas-tg-account")
        assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
        for selector in (".atlas-src-card", ".atlas-tg-chatlist"):
            box = page.locator(selector).first.bounding_box()
            assert box and box["x"] >= 8 and box["x"] + box["width"] <= 390 - 8, (selector, box)
        context.close()
        browser.close()
    assert ATLAS.reindexed >= 1
    print("Sources: phone sign-in with a wrong code and a cloud password, log out, QR sign-in, read-only chats ticked, an import through a flood wait paused and resumed, other sources")
    return UNHANDLED.report()


if __name__ == "__main__":
    raise SystemExit(main())
