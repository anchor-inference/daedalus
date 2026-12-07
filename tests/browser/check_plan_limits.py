"""The MiniMax and Kimi plans' windows, on the Usage screen and in Settings → Subscription accounts.

What is checked:

- the Usage screen gives each plan a card under its product name with a bar per window (MiniMax 5 hours and
  weekly, Kimi 5 hours, weekly and monthly), each with what is left and when it resets;
- a plan with no key under any account has no card at all, while a login that is missing still says so;
- Settings lists each plan's account with its windows;
- in English and in Russian, on a desktop and on a phone, and nothing reaches past a phone's screen.

    APP_URL=http://127.0.0.1:8163/app python3 tests/browser/check_plan_limits.py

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
from api_stub import DEFAULT_APP, expect_app  # noqa: E402
from screenshots import UNHANDLED, stub, usage_data  # noqa: E402

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
WORDS = {
    "en": {"left": "% left", "resets": "resets", "notloggedin": "not logged in on the host"},
    "ru": {"left": "% осталось", "resets": "обновится", "notloggedin": "на этой машине вход не выполнен"},
}
USAGE = re.compile(r"/api/usage\?")
PLANS = {"minimax_plan": ("MiniMax Token Plan", ["66% left", "88% left"]), "kimi_coding": ("Kimi Code", ["70% left", "80% left", "60% left"])}
OUTSIDE = """(selector) => {
  const vw = document.documentElement.clientWidth;
  const out = [];
  for (const el of document.querySelectorAll(selector + ' *')) {
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) continue;
    let clipped = false;
    for (let p = el.parentElement; p; p = p.parentElement) { if (getComputedStyle(p).overflowX !== 'visible') { clipped = true; break; } }
    if (!clipped && (r.left < -0.5 || r.right > vw + 0.5)) out.push((el.className || el.tagName) + ' ' + Math.round(r.left) + '..' + Math.round(r.right));
  }
  return out.slice(0, 5);
}"""


def without_keys(route) -> None:  # type: ignore[no-untyped-def]
    """``/api/usage`` as an installation answers it with neither plan's key, and Codex not signed in."""
    data = usage_data()
    data["subscriptions"]["minimax_plan"] = {"provider": "minimax_plan", "logged_in": False}
    data["subscriptions"]["kimi_coding"] = {"provider": "kimi_coding", "logged_in": False}
    data["subscriptions"]["codex"] = {"provider": "codex", "logged_in": False}
    route.fulfill(status=200, content_type="application/json", body=json.dumps(data))


def run(browser, lang: str, width: int) -> list[str]:  # type: ignore[no-untyped-def]
    words, problems = WORDS[lang], []
    phone = width < 600
    context = browser.new_context(viewport={"width": width, "height": 900}, is_mobile=phone, has_touch=phone)
    page = context.new_page()
    page.set_default_timeout(8000)
    page.route("**/api/**", stub)

    page.goto(f"{BASE}/usage?token=t&lang={lang}")
    for upstream, (title, left) in PLANS.items():
        card = page.locator(f'[data-subscription="{upstream}"]')
        expect(card.locator(".pg-row-title")).to_have_text(title)
        lines = card.locator(".quota-line")
        expect(lines).to_have_count(len(left))
        for i, share in enumerate(left):
            expect(lines.nth(i).locator("b.num")).to_have_text(share.replace("% left", words["left"]))
            expect(lines.nth(i)).to_contain_text(words["resets"])
        if card.locator(".usage-error").count():
            problems.append(f"{lang} {width}: {upstream} shows an error over readable windows")
    problems += [f"{lang} {width}: Usage past the screen: {o}" for o in page.evaluate(OUTSIDE, ".usage-cards")]

    page.route(USAGE, without_keys)
    page.goto(f"{BASE}/usage?token=t&lang={lang}")
    expect(page.locator('[data-subscription="codex"]')).to_contain_text(words["notloggedin"])
    for upstream in PLANS:
        if page.locator(f'[data-subscription="{upstream}"]').count():
            problems.append(f"{lang} {width}: {upstream} without a key still has a card")
    page.unroute(USAGE, without_keys)

    page.goto(f"{BASE}/settings/accounts?token=t&lang={lang}")
    card = page.locator('[data-setting="accounts"]')
    card.scroll_into_view_if_needed()
    unit = "%" if lang == "en" else " %"
    for upstream, names in (("minimax_plan", [("5h", 34), ("weekly", 12)]), ("kimi_coding", [("5h", 30), ("weekly", 20), ("monthly", 40)])):
        windows = card.locator(f'[data-account-upstream="{upstream}"] [data-account-usage] .account-window')
        expect(windows).to_have_count(len(names))
        for i, (name, used) in enumerate(names):
            expect(windows.nth(i)).to_contain_text(f"{name}: {used}{unit}")
    problems += [f"{lang} {width}: Settings past the screen: {o}" for o in page.evaluate(OUTSIDE, '[data-setting="accounts"]')]
    context.close()
    return problems


def main() -> int:
    expect_app(BASE)
    problems: list[str] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=CHROMIUM)
        for lang in ("en", "ru"):
            for width in (1440, 390):
                problems += run(browser, lang, width)
        browser.close()
    for problem in problems:
        print("FAIL", problem)
    if not problems:
        print("the MiniMax and Kimi plans show their windows on the Usage screen and in Settings")
    return max(1 if problems else 0, UNHANDLED.report())


if __name__ == "__main__":
    sys.exit(main())
