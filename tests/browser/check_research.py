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
            route.fulfill(json={"presets": {"standard": limits}, "runs": runs})

    page.route("**/api/**", stub)
    page.route("**/research**", respond)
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
