"""Native mode in the app: the vendors' own clients, the route each vendor takes, and a native chat.

What is checked, in English and in Russian, on a desktop and a phone:

- Settings → Subscription accounts opens with a block per vendor (Claude Code, Codex, Antigravity): the
  client's version, whether it is signed in, and the command that signs it in where it is not;
- choosing the direct route for Claude asks first, in words that say the account can be banned; a
  "no" sends nothing, a "yes" sends the route with the risk acknowledged, and the switch then reads direct;
- Antigravity's block has no route switch at all, only why it is native only;
- the model picker lists each native client's models under a provider of its own, placed before the key
  proxy's route to the same vendor, and marks rows native or direct;
- a native chat's header says which client it runs in; regenerate, fork and revert stay in place
  greyed out with the reason, and a press on one sends nothing; a step the client ran is badged;
- nothing in the settings block reaches past a phone's screen.

    APP_URL=http://127.0.0.1:8163/app python3 tests/browser/check_native_mode.py

With ``SHOTS=<folder>`` it also saves each scene in both colour schemes there. Exit 0 when every step holds.
"""

from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from api_stub import DEFAULT_APP, NATIVE_STATUS, expect_app, native_mode_answer  # noqa: E402
from screenshots import S1, UNHANDLED, detail, stub  # noqa: E402
from waiting import until  # noqa: E402

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
SHOTS = Path(os.environ["SHOTS"]) if os.environ.get("SHOTS") else None
WORDS = {
    "en": {"installed": "Installed · 2.1.3", "signed_in": "Signed in", "signed_out": "Not signed in", "ban": "can suspend or ban the account",
           "agy_only": "Antigravity runs natively only", "head": "native · Claude Code", "off": "history lives in Claude Code"},
    "ru": {"installed": "Установлен · 2.1.3", "signed_in": "Вход выполнен", "signed_out": "Вход не выполнен", "ban": "приостановить или заблокировать аккаунт",
           "agy_only": "Antigravity работает только нативно", "head": "нативно · Claude Code", "off": "история хранится в Claude Code"},
}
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


class Native:
    """The host's native routes for one page: the status, and the route switch that changes it."""

    def __init__(self) -> None:
        self.status = copy.deepcopy(NATIVE_STATUS)
        self.sent: list[dict] = []

    def route(self, route) -> None:  # type: ignore[no-untyped-def]
        request = route.request
        if request.method == "GET" and request.url.split("?", 1)[0].endswith("/api/native/status"):
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(self.status))
        if request.method == "PUT" and request.url.split("?", 1)[0].endswith("/api/native/mode"):
            body = json.loads(request.post_data or "{}")
            self.sent.append(body)
            status, answer = native_mode_answer(body)
            if status == 200:
                self.status["vendors"][body["vendor"]]["mode"] = body["mode"]  # type: ignore[index]
            return route.fulfill(status=status, content_type="application/json", body=json.dumps(answer))
        return stub(route)


def native_chat(route) -> None:  # type: ignore[no-untyped-def]
    """The bakery chat, run in Claude Code: its provider is the native one and its Exec was Claude Code's own."""
    if route.request.method != "GET":
        return stub(route)
    view = detail(S1)
    view["provider"] = "native-claude"
    view["model"] = "native-claude.opus"
    for message in view["messages"]:
        for call in message.get("tool_calls") or []:
            if call["id"] == "toolu_5":
                call["origin"] = "cli"
    route.fulfill(status=200, content_type="application/json", body=json.dumps(view))


def shoot(page, name: str, lang: str, phone: bool) -> None:  # type: ignore[no-untyped-def]
    if SHOTS is None:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    for scheme in ("dark", "light"):
        # The app's own way to a scheme: the stored choice and the event it repaints on.
        page.evaluate(f"() => {{ localStorage.setItem('daedalus.scheme', '{scheme}'); window.dispatchEvent(new Event('daedalus-appearance')); }}")
        page.wait_for_timeout(250)
        page.screenshot(path=str(SHOTS / f"{name}-{'phone' if phone else 'desktop'}-{lang}-{scheme}.png"))


def settings(browser, lang: str, width: int) -> list[str]:  # type: ignore[no-untyped-def]
    words, problems, phone = WORDS[lang], [], width < 600
    native = Native()
    context = browser.new_context(viewport={"width": width, "height": 900}, is_mobile=phone, has_touch=phone)
    page = context.new_page()
    page.set_default_timeout(8000)
    page.route("**/api/**", native.route)
    page.goto(f"{BASE}/settings/accounts?token=t&lang={lang}")
    block = page.locator('[data-setting="accounts.native"]')
    expect(block).to_be_visible()
    expect(block.locator("[data-native-vendor]")).to_have_count(3)
    claude = block.locator('[data-native-vendor="claude"]')
    expect(claude.locator('[data-native-row="client"]')).to_contain_text(words["installed"])
    expect(claude.locator('[data-native-row="login"]')).to_contain_text(words["signed_in"])
    codex = block.locator('[data-native-vendor="codex"]')
    expect(codex.locator('[data-native-row="login"]')).to_contain_text(words["signed_out"])
    expect(codex.locator('[data-native-login="codex"]')).to_contain_text("codex login")
    agy = block.locator('[data-native-vendor="agy"]')
    expect(agy.locator('[data-native-row="route"]')).to_contain_text(words["agy_only"])
    expect(agy.locator('[data-native-login="agy"]')).to_contain_text("agy acp --login")
    if agy.locator("[role=radiogroup]").count():
        problems.append(f"{lang} {width}: Antigravity offers a route switch")
    if phone and (outside := page.evaluate(OUTSIDE, '[data-setting="accounts.native"]')):
        problems.append(f"{lang} {width}: the native block reaches past the screen: {outside}")
    block.scroll_into_view_if_needed()
    shoot(page, "native-settings", lang, phone)

    direct = claude.locator("[role=radio][data-value=direct]")
    direct.click()
    dialog = page.locator(".sheet-backdrop.confirm .dialog")
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text(words["ban"])
    shoot(page, "native-direct-warning", lang, phone)
    dialog.locator("button").first.click()
    expect(dialog).to_have_count(0)
    if native.sent:
        problems.append(f"{lang} {width}: declining the warning still sent {native.sent}")
    direct.click()
    expect(dialog).to_be_visible()
    dialog.locator("button").last.click()
    until(page, lambda: bool(native.sent))
    if native.sent != [{"vendor": "claude", "mode": "direct", "acknowledge_risk": True}]:
        problems.append(f"{lang} {width}: the direct route sent {native.sent}")
    expect(direct).to_have_attribute("aria-checked", "true")
    context.close()
    return problems


def chat(browser, lang: str, width: int) -> list[str]:  # type: ignore[no-untyped-def]
    words, problems, phone = WORDS[lang], [], width < 600
    native = Native()
    posted: list[str] = []
    context = browser.new_context(viewport={"width": width, "height": 900}, is_mobile=phone, has_touch=phone)
    page = context.new_page()
    page.set_default_timeout(10000)
    page.on("request", lambda request: posted.append(request.url) if request.method == "POST" and request.url.split("?", 1)[0].endswith(("/retry", "/revert", "/fork")) else None)
    page.route("**/api/**", native.route)
    page.route(f"**/api/sessions/{S1}", native_chat)
    page.route(f"**/api/sessions/{S1}?*", native_chat)
    page.goto(f"{BASE}/agents/{S1}?token=t&lang={lang}")
    page.wait_for_selector(".chat-scroll .timeline", timeout=15000)
    mark = page.locator("[data-native=claude]").first
    expect(mark).to_be_visible()
    expect(mark).to_have_text(words["head"])

    # The answer's row: regenerate and fork stay in place, greyed out, with the reason as their title.
    off = page.locator(".msg-actions [data-off]")
    expect(off.first).to_be_attached()
    titles = [off.nth(i).get_attribute("title") or "" for i in range(off.count())]
    if not titles or not all(words["off"] in title for title in titles):
        problems.append(f"{lang} {width}: the history actions do not say why they are off: {titles}")
    off.first.dispatch_event("click")
    page.wait_for_timeout(300)
    if posted:
        problems.append(f"{lang} {width}: a greyed-out history action still sent {posted}")
    # The steps live folded under the turn's "worked for" line; open each turn's to reach Exec.
    heads = page.locator('.timeline .thinking-head[aria-expanded="false"]')
    for index in range(heads.count()):
        heads.nth(index).click()
    if page.locator('.act-cli[data-origin="cli"]').count() < 1:
        problems.append(f"{lang} {width}: the step Claude Code ran itself carries no badge")
    shoot(page, "native-chat", lang, phone)

    # The host names this chat's model by its preset id; the chip names it as the picker does.
    expect(page.locator(".composer .model-select .model-label").first).to_have_text("Claude Opus")
    page.locator(".composer .model-select").first.click()
    page.wait_for_selector(".model-picker [role=option]", timeout=5000)
    tabs = page.locator(".model-prov[data-provider]").evaluate_all("(els) => els.map((el) => el.dataset.provider)")
    for vendor in ("native-claude", "native-codex", "native-agy"):
        if vendor not in tabs:
            problems.append(f"{lang} {width}: the picker has no {vendor} provider: {tabs}")
    if "native-claude" in tabs and "claude" in tabs and tabs.index("native-claude") > tabs.index("claude"):
        problems.append(f"{lang} {width}: Claude Code's native models come after the key proxy's: {tabs}")
    page.locator('.model-prov[data-provider="native-claude"]').click()
    expect(page.locator('[data-preset="native-claude.opus"] .model-row-route[data-route="native"]')).to_be_visible()
    shoot(page, "native-picker", lang, phone)
    page.locator('.model-prov[data-provider="claude"]').click()
    expect(page.locator('[data-preset="claude-opus-5"] .model-row-route[data-route="direct"]')).to_be_visible()
    context.close()
    return problems


def main() -> int:
    expect_app(BASE)
    problems: list[str] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=CHROMIUM)
        for lang in ("en", "ru"):
            for width in (1440, 390):
                for scene in (settings, chat):
                    try:
                        problems += scene(browser, lang, width)
                    except AssertionError as exc:
                        problems.append(f"{lang} {width} {scene.__name__}: {str(exc).splitlines()[0]}")
        browser.close()
    for problem in problems:
        print("FAIL", problem)
    if not problems:
        print("native mode: the clients, the routes, the warning, agy native only, the picker and a native chat hold")
    return max(1 if problems else 0, UNHANDLED.report())


if __name__ == "__main__":
    sys.exit(main())
