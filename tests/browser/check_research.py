"""Research is opt-in, even after an earlier run. Reports remain downloadable on a phone."""

import os

from api_stub import DEFAULT_APP
from playwright.sync_api import expect, sync_playwright
from screenshots import S2, stub


def check(page, lang):
    limits = dict(seconds=900, calls=30, searches=12, tokens=120000, usd=None, parallel=3, depth=3)
    runs = []

    def respond(route):
        if route.request.method == "POST":
            body = route.request.post_data_json
            assert body["consent"] and body["action"] == "start"
            runs.append(dict(id="example", topic=body["question"], preset="example", limits=limits,
                             used=dict(seconds=5, tokens=300, calls=4, searches=1, usd=0),
                             status="completed", reason="coverage", stage="finished", tasks=[], gaps=[], findings=[], sources={}))
            route.fulfill(json={"id": "example"})
        elif route.request.url.endswith("/example"):
            route.fulfill(json={"report.md": "Result [C1]"})
        else:
            route.fulfill(json={"presets": {"standard": limits, "deep": dict(limits, seconds=3600),
                                            "exhaustive": dict(limits, seconds=14400)},
                                "models": ["example", "reader"], "leader": "example", "runs": runs})

    page.route("**/api/**", stub)
    page.route("**/research**", respond)
    page.goto(f"{os.environ.get('APP_URL', DEFAULT_APP)}/agents/{S2}?token=t&lang={lang}")
    page.locator(".composer button.plus").first.click()
    page.locator('[data-action="research"]').click()
    bar = page.locator(".composer .research-bar")
    expect(bar.get_by_role("combobox")).to_have_count(3)
    expect(bar).to_contain_text("60")
    assert bar.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    bar.locator(".research-heading button").click()
    expect(bar).to_have_count(0)
    editor = page.locator(".composer [contenteditable]").first
    editor.fill("/research Public libraries")
    page.locator(".composer .roundbtn.primary").first.click()
    expect(editor).to_contain_text("Public libraries")
    bar.get_by_role("combobox").first.click()
    page.get_by_role("option", name="reader").click()
    expect(bar).to_contain_text("reader")
    assert not runs
    bar.locator("input[type=checkbox]").check()
    page.locator(".composer .roundbtn.primary").first.click()
    expect(page.locator(".composer .research > summary")).to_be_visible()
    assert len(runs) == 1 and runs[0]["topic"] == "Public libraries"
    runs.clear()
    page.goto(f"{os.environ.get('APP_URL', DEFAULT_APP)}/agents/{S2}?token=t&lang={lang}&panel=subagents")
    panel = page.locator(".research")
    panel.locator("summary").first.click()
    panel.locator("textarea").fill("Public libraries")
    start = panel.get_by_text("Начать исследование" if lang == "ru" else "Start research", exact=True)
    expect(start).to_be_disabled()
    panel.locator("input[type=checkbox]").check()
    start.click()
    panel.get_by_text("Отчёт и файлы" if lang == "ru" else "Report and downloads", exact=True).click()
    expect(panel.locator("pre")).to_contain_text("Result [C1]")
    expect(panel.locator("input[type=checkbox]")).not_to_be_checked()
    with page.expect_download() as event:
        panel.get_by_text("report.md", exact=True).click()
    assert event.value.suggested_filename == "report.md"
    assert panel.evaluate("e => e.scrollWidth <= e.clientWidth + 1")


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM", "/usr/local/bin/chromium"))
        for lang, width in (("ru", 390), ("en", 1440)):
            page = browser.new_page(viewport={"width": width, "height": 844}, is_mobile=width < 500, has_touch=width < 500)
            check(page, lang)
            page.close()
        browser.close()
