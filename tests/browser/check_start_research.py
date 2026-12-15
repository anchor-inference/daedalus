"""A new research chat begins only on confirmation, without an ordinary first turn."""

import os
from urllib.parse import urlsplit

from api_stub import DEFAULT_APP
from playwright.sync_api import expect, sync_playwright
from screenshots import S2, SETTINGS, stub


def check(page, lang):
    calls = []
    runs = []
    presets = {"lead": {"provider": "example", "model": "lead", "label": "Leader"},
               "reader": {"provider": "example", "model": "worker", "label": "Reader"}}

    def route(request):
        req = request.request
        path = urlsplit(req.url).path
        path = path[path.index("/api/"):]
        if path == "/api/settings":
            return request.fulfill(json={**SETTINGS, "model": {"preset": "lead", "chain": []}, "presets": presets,
                                         "providers_available": ["example"], "subagents": {"models": {"mode": "all"}}})
        if req.method == "POST" and path.startswith("/api/sessions"):
            calls.append((path, req.post_data_json))
            if path == "/api/sessions":
                return request.fulfill(json={"id": S2})
            if path.endswith("/research"):
                runs.append(dict(id="trial", status="running", stage="planning", topic=req.post_data_json["question"],
                                 preset="lead", tasks=[], findings=[], gaps=[], sources={}, limits={"seconds": 3600},
                                 used=dict(seconds=1, calls=0, tokens=0, searches=0, usd=0)))
                return request.fulfill(json={"id": "trial"})
        if path.endswith("/research"):
            return request.fulfill(json={"runs": runs, "presets": {}})
        return stub(request)

    page.route("**/api/**", route)
    page.goto(f"{os.environ.get('APP_URL', DEFAULT_APP)}/agents?token=t&lang={lang}")
    start = page.locator(".start-composer")
    field = start.locator(".composer-field")
    field.fill("/res")
    expect(start.locator(".palette-item")).to_be_visible()
    if lang == "ru":
        start.locator('[data-action="send"]').click()
    else:
        start.locator(".palette-item").click()
    dialog = page.locator(".research-dialog")
    expect(dialog.locator("textarea")).to_have_value("")
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(field).to_contain_text("/res")
    field.fill("Public libraries")
    start.locator("button.plus").click()
    page.locator('[data-action="research"]').click()
    expect(dialog.locator("textarea")).to_have_value("Public libraries")
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    field.fill("/research Public libraries")
    start.locator('[data-action="send"]').click()
    expect(dialog.locator("textarea")).to_have_value("Public libraries")
    expect(dialog.locator(".btn.primary")).to_be_disabled()
    dialog.locator(".research-choice [role=combobox]").first.click()
    page.get_by_role("option", name="Reader").click()
    dialog.locator("input[type=checkbox]").check()
    assert calls == []
    dialog.locator(".btn.primary").click()
    expect(dialog.locator("[role=status]").first).to_be_visible()
    assert [path for path, _ in calls] == ["/api/sessions", f"/api/sessions/{S2}/research"], calls
    assert calls[0][1]["preset"] == "lead" and calls[0][1]["title"] == "Public libraries"
    assert calls[1][1] == dict(action="start", consent=True, question="Public libraries", profile="deep",
                               worker_preset="reader", reviewer_preset="lead")


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM", "/usr/local/bin/chromium"))
        for language, width in (("en", 1440), ("ru", 390)):
            tab = browser.new_page(viewport={"width": width, "height": 844}, is_mobile=width < 500, has_touch=width < 500)
            check(tab, language)
            tab.close()
        browser.close()
