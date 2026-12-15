"""The chat recovers research on reload and the composer only prepares a request."""

import os

from api_stub import DEFAULT_APP
from playwright.sync_api import expect, sync_playwright
from screenshots import S2, SETTINGS, stub


def check(page, lang):
    limits = dict(seconds=900, calls=30, usd=None, parallel=3, depth=3)
    runs = []

    def respond(route):
        if route.request.method == "POST":
            body = route.request.post_data_json
            assert body["consent"] and body["action"] == "start"
            assert body["worker_effort"] == "medium" and body["worker_preset"] == "reader"
            runs.append(dict(id="example", topic=body["question"], preset="example", limits=limits,
                             used=dict(seconds=5, tokens=300, calls=4, searches=1, usd=0),
                             status="running", reason="", stage="collecting", tasks=[dict(status="running", question="Public libraries")], source_count=0))
            route.fulfill(json={"id": "example"})
        else:
            route.fulfill(json={"presets": {"standard": limits, "deep": dict(limits, seconds=3600),
                                            "exhaustive": dict(limits, seconds=14400)},
                                "models": ["example", "reader"], "leader": "example", "runs": runs})

    page.route("**/api/**", stub)
    presets = {key: dict(provider="example", model=key, label=key) for key in ("reader", "example", "blocked")}
    page.route("**/api/settings", lambda route: route.fulfill(json={**SETTINGS, "presets": presets}))
    page.route("**/research**", respond)
    page.goto(f"{os.environ.get('APP_URL', DEFAULT_APP)}/agents/{S2}?token=t&lang={lang}")
    page.locator(".composer button.plus").first.click()
    page.locator('[data-action="research"]').click()
    bar = page.locator(".composer .research-bar")
    expect(bar.get_by_role("combobox")).to_have_count(1)
    expect(bar).to_contain_text("60")
    assert bar.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    bar.locator(".research-heading button").click()
    expect(bar).to_have_count(0)
    editor = page.locator(".composer [contenteditable]").first
    editor.fill("/research Public libraries")
    page.locator(".composer .roundbtn.primary").first.click()
    expect(editor).to_contain_text("Public libraries")
    bar.locator(".model-select").first.click()
    page.locator(".model-picker .model-effort-seg [role=radio]").nth(2).click()
    expect(page.locator('.model-row[data-preset="blocked"]')).to_have_count(0)
    page.locator('.model-row[data-preset="reader"]').click()
    expect(bar).to_contain_text("reader")
    assert not runs
    bar.locator("input[type=checkbox]").check()
    page.locator(".composer .roundbtn.primary").first.click()
    expect(page.locator(".timeline .research header")).to_be_visible()
    assert len(runs) == 1 and runs[0]["topic"] == "Public libraries"
    page.goto(f"{os.environ.get('APP_URL', DEFAULT_APP)}/agents/{S2}?token=t&lang={lang}&panel=subagents")
    panel = page.locator(".timeline .research")
    expect(panel).to_be_visible()
    expect(page.locator(".composer .research, .subagents .research, .chat-empty")).to_have_count(0)
    page.goto(f"{os.environ.get('APP_URL', DEFAULT_APP)}/agents/{S2}?token=t&lang={lang}")
    expect(panel.get_by_role("progressbar")).to_have_attribute("aria-valuenow", "0")
    expect(panel.locator("textarea, input, details")).to_have_count(0)
    expect(panel.get_by_role("button")).to_have_count(2)
    assert panel.evaluate("e => e.scrollWidth <= e.clientWidth + 1")


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM", "/usr/local/bin/chromium"))
        for lang, width in (("ru", 390), ("en", 1440)):
            page = browser.new_page(viewport={"width": width, "height": 844}, is_mobile=width < 500, has_touch=width < 500)
            check(page, lang)
            page.close()
        browser.close()
