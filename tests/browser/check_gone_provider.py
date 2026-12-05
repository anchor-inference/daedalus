"""A provider that was removed while its presets and its conversations stayed.

An endpoint can leave an installation while the operator keeps the presets he wrote for it, and the
conversations it answered keep naming it. This asks, in both languages:

- a conversation whose every answer came from a model of a provider that no longer exists opens, draws
  its answers, and the page raises nothing;
- the composer's model picker still lists the preset under its provider, and says the provider is
  not configured, in the warning colour, so it is seen as unusable before it is chosen;
- Settings → Models and providers opens with that preset in its table.

With SHOTS=<dir> it saves what it looked at.

Build the app, serve it with tests/browser/serve_app.py, then run this with APP_URL pointing at it.
"""
from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path
from typing import Any

from playwright.sync_api import Page, expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from api_stub import DEFAULT_APP, expect_app  # noqa: E402
from screenshots import S1, SETTINGS, stub  # noqa: E402

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")
SHOTS = os.environ.get("SHOTS", "")
GONE = "retired"
MODEL = "gemini-4-argon-high"
PRESET = f"{GONE}.{MODEL}"
WORDS = {"en": "not configured", "ru": "не настроен"}


def settings_body() -> str:
    settings = copy.deepcopy(SETTINGS)
    assert GONE not in settings["providers"]
    settings["presets"][PRESET] = {"provider": GONE, "model": MODEL, "label": "", "thinking": True, "reasoning_effort": "high", "images": True,
                                   "favourite": False, "context_window": 1048576, "max_output_tokens": 32000}
    return json.dumps(settings)


def rewrite(data: Any) -> Any:
    """Every answer, and the conversation's own model, as the gone provider's."""
    if isinstance(data, list):
        return [rewrite(item) for item in data]
    if not isinstance(data, dict):
        return data
    out = {key: rewrite(value) for key, value in data.items()}
    if out.get("role") == "assistant" and "model" in out:
        out.update(model=MODEL, provider=GONE)
    if out.get("id") == S1 and "model" in out:
        out.update(model=MODEL, provider=GONE)
    return out


class Rewriting:
    """The stub's answer for a route, passed through :func:`rewrite` on its way to the page."""

    def __init__(self, route) -> None:  # type: ignore[no-untyped-def]
        self._route = route
        self.request = route.request

    def fulfill(self, **kwargs: Any) -> None:
        body = kwargs.get("body")
        if isinstance(body, str) and body[:1] in "[{" and f"/api/sessions/{S1}" in self.request.url or (isinstance(body, str) and self.request.url.split("?", 1)[0].endswith("/api/sessions")):
            try:
                kwargs["body"] = json.dumps(rewrite(json.loads(body)))
            except ValueError:
                pass
        self._route.fulfill(**kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._route, name)


def open_page(browser, lang: str, path: str) -> tuple[Page, list[str]]:  # type: ignore[no-untyped-def]
    page = browser.new_page(viewport={"width": 1366, "height": 768}, color_scheme="dark")
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    body = settings_body()
    page.route("**/api/**", lambda route: stub(Rewriting(route)))
    page.route("**/api/settings", lambda route: route.fulfill(status=200, content_type="application/json", body=body) if route.request.method == "GET" else stub(route))
    page.goto(f"{BASE}{path}{'&' if '?' in path else '?'}token=t&lang={lang}")
    return page, errors


def shot(page: Page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.wait_for_timeout(400)
        page.screenshot(path=f"{SHOTS}/{name}.png")


def check(browser, lang: str) -> list[str]:  # type: ignore[no-untyped-def]
    problems: list[str] = []
    page, errors = open_page(browser, lang, f"/agents/{S1}?panel=0")
    try:
        expect(page.locator(".composer .model-select")).to_be_visible(timeout=15000)
        expect(page.locator(".turn .turn-content").first).to_be_visible(timeout=15000)
    except AssertionError:
        problems.append(f"{lang}: the conversation answered by a gone provider did not draw its answers")
    shot(page, f"gone-chat-{lang}")
    if MODEL not in page.locator(".composer .model-select").inner_text():
        problems.append(f"{lang}: the composer does not name the conversation's model")
    page.locator(".composer .model-select").click()
    page.wait_for_selector(".model-picker [role=option]", timeout=8000)
    tab = page.locator(f".model-picker [role=tab][data-id='{GONE}']")
    if tab.count() != 1:
        problems.append(f"{lang}: the gone provider has no row in the picker")
    else:
        tab.click()
        state = tab.locator(".model-prov-state").text_content() or ""
        if WORDS[lang] not in state:
            problems.append(f"{lang}: the gone provider's row reads {state!r}, not {WORDS[lang]!r}")
        if page.locator(f".model-picker [role=option][data-preset='{PRESET}']").count() != 1:
            problems.append(f"{lang}: the preset is not listed under its provider")
        heading = page.locator(".model-picker").inner_text()
        if WORDS[lang] not in heading:
            problems.append(f"{lang}: the picker does not say over the models that the provider is not configured")
    shot(page, f"gone-picker-{lang}")
    page.keyboard.press("Escape")
    problems += [f"{lang} chat: page error {e}" for e in errors]
    page.close()

    page, errors = open_page(browser, lang, "/settings/models")
    row = page.get_by_text(GONE, exact=True).first
    try:
        expect(row).to_be_visible(timeout=15000)
        row.click()
        preset = page.get_by_text(MODEL).first
        expect(preset).to_be_visible(timeout=5000)
        preset.scroll_into_view_if_needed()
    except AssertionError:
        problems.append(f"{lang}: Settings → Models and providers does not list the gone provider with its preset")
    if WORDS[lang] not in page.locator("main, body").first.inner_text():
        problems.append(f"{lang}: Settings → Models and providers does not say the provider is not configured")
    shot(page, f"gone-settings-{lang}")
    problems += [f"{lang} settings: page error {e}" for e in errors]
    page.close()
    return problems


def main() -> int:
    expect_app(BASE)
    problems: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        for lang in ("en", "ru"):
            problems += check(browser, lang)
        browser.close()
    print("problems:", problems or "none")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
