"""A new research chat begins only on confirmation, without an ordinary first turn."""

import json
import os
from urllib.parse import urlsplit

from api_stub import DEFAULT_APP
from playwright.sync_api import expect, sync_playwright
from screenshots import S2, SETTINGS, png, stub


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
        if path == "/api/transcribe":
            assert b"RIFF" in req.post_data_buffer
            return request.fulfill(json={"transcript": "spoken sample"})
        if req.method == "POST" and path.startswith("/api/sessions"):
            if path.endswith("/research/upload"):
                data = req.post_data_buffer
                assert b'filename="photo.png"' in data and b"image/png" in data
                assert b"spoken sample" in data and b"RIFF" not in data
                body = json.loads(data.split(b'name="command"\r\n\r\n')[1].split(b"\r\n")[0])
            else:
                body = req.post_data_json
            calls.append((path, body))
            if path == "/api/sessions":
                return request.fulfill(json={"id": S2})
            if path.endswith("/research/upload"):
                runs.append(dict(id="trial", status="running", stage="planning", topic=body["question"],
                                 preset="lead", tasks=[], findings=[], gaps=[], source_count=0, limits={"seconds": 3600},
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
    bar = start.locator(".research-bar")
    expect(bar).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)
    bar.locator(".research-heading button").click()
    expect(bar).to_have_count(0)
    field.fill("Public libraries")
    start.locator("button.plus").click()
    page.locator('[data-action="research"]').click()
    expect(field).to_contain_text("Public libraries")
    bar.locator(".research-heading button").click()
    expect(bar).to_have_count(0)
    field.fill("/research Public libraries")
    start.locator('[data-action="send"]').click()
    expect(field).to_contain_text("Public libraries")
    expect(start.locator('[data-action="send"]')).to_be_disabled()
    bar.locator(".model-select").first.click()
    page.locator('.model-row[data-preset="reader"]').click()
    bar.locator("input[type=checkbox]").check()
    start.locator("button.plus").click()
    with page.expect_file_chooser() as chooser:
        page.locator(".attach-menu [data-action=files]").click()
    chooser.value.set_files([{"name": "photo.png", "mimeType": "image/png", "buffer": png(40, 40)},
                             {"name": "note.wav", "mimeType": "audio/wav", "buffer": b"RIFF"}])
    expect(start.locator(".attachment.image img")).to_be_visible()
    expect(bar.locator("input[type=checkbox]")).not_to_be_checked()
    bar.locator("input[type=checkbox]").check()
    assert calls == []
    assert bar.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    start.locator('[data-action="send"]').click()
    expect(page.locator(".timeline .research header")).to_be_visible()
    assert [path for path, _ in calls] == ["/api/sessions", f"/api/sessions/{S2}/research/upload"], calls
    assert calls[0][1]["preset"] == "lead" and calls[0][1]["title"] == "Public libraries"
    assert calls[1][1] == dict(action="start", consent=True, question="Public libraries", profile="deep",
                               worker_preset="reader", reviewer_preset="", leader_effort="", worker_effort="", reviewer_effort="")


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM", "/usr/local/bin/chromium"))
        for language, width in (("en", 1440), ("ru", 390)):
            tab = browser.new_page(viewport={"width": width, "height": 844}, is_mobile=width < 500, has_touch=width < 500)
            check(tab, language)
            tab.close()
        browser.close()
