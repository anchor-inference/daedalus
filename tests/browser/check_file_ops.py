"""The Files tab as a file manager: rename in place, delete and undo, a new file, a row dragged onto a
folder and onto the composer, the glanced tab, the open files scrolled by the wheel, a folder's view,
and a file of an unknown kind read as text by its bytes."""
from __future__ import annotations

import json
import os
import re
import sys
from urllib.parse import urlsplit

from api_stub import DEFAULT_APP, FILE_TEXT, expect_app
from playwright.sync_api import expect, sync_playwright
from screenshots import S1, UNHANDLED, stub

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")


def run() -> int:
    FILE_TEXT["src/api.proto"] = 'syntax = "proto3";\n\nmessage Session { string id = 1; }\n'
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM)
        context = browser.new_context(viewport={"width": 2560, "height": 1400})
        # A panel wide enough for the tree and the open files side by side.
        context.add_init_script("try { localStorage.setItem('daedalus.width.panel', '1300'); } catch (e) {}")
        page = context.new_page()
        writes: list[tuple[str, dict]] = []

        def route(r):  # type: ignore[no-untyped-def]
            url = urlsplit(r.request.url)
            if r.request.method == "POST" and "/files/" in url.path:
                writes.append((url.path.rsplit("/", 1)[-1], json.loads(r.request.post_data or "{}")))
            return stub(r)

        page.route("**/api/**", route)
        page.goto(f"{BASE}/agents/{S1}?token=t&lang=en&panel=files")
        tree = page.locator(".explorer-tree")
        row = lambda path: tree.locator(f'[data-path="{path}"]:not([data-line])')  # noqa: E731
        row("src").click()
        expect(row("src/main.py")).to_be_visible()

        # One click glances: the tab is in italics and the next glance takes its place.
        row("src/main.py").click()
        tabs = page.locator(".panel-filetabs .file-tab")
        expect(tabs).to_have_count(1)
        expect(tabs.first).to_have_class(re.compile(r"\bglance\b"))
        row("src/helper.ts").click()
        expect(tabs).to_have_count(1)
        expect(tabs.first).to_contain_text("helper.ts")
        row("src/helper.ts").dblclick()
        expect(tabs.first).not_to_have_class(re.compile(r"\bglance\b"))
        row("src/main.py").click()
        expect(tabs).to_have_count(2)

        # A file whose kind is not known by its name reads as text when its bytes are text.
        row("src/api.proto").dblclick()
        expect(page.locator(".source-view")).to_contain_text("proto3")
        expect(page.locator(".preview-none")).to_have_count(0)

        # F2 renames in the row, the name before its extension chosen; a taken name is said under it.
        row("src/main.py").click()
        page.keyboard.press("F2")
        field = tree.locator("input.explorer-name")
        expect(field).to_be_focused()
        assert field.evaluate("e => [e.selectionStart, e.selectionEnd]") == [0, 4]
        page.keyboard.type("helper")
        expect(field).to_have_value("helper.py")
        page.keyboard.press("Control+a")
        page.keyboard.type("helper.ts")
        expect(tree.locator(".explorer-name-error")).to_be_visible()
        page.keyboard.press("Enter")
        expect(field).to_be_visible()
        page.keyboard.press("Control+a")
        page.keyboard.type("app.py")
        page.keyboard.press("Enter")
        expect(row("src/app.py")).to_be_visible()
        assert ("rename", {"from": "src/main.py", "to": "src/app.py"}) in writes, writes
        # The open tab followed the file to its new name.
        expect(tabs.filter(has_text="app.py")).to_have_count(1)

        # Delete goes to the trash, and the toast's Undo brings it back.
        row("src/app.py").click()
        page.keyboard.press("Delete")
        expect(row("src/app.py")).to_have_count(0)
        assert any(op == "delete" and body.get("paths") == ["src/app.py"] for op, body in writes), writes
        page.locator(".toast").get_by_role("button", name=re.compile("undo", re.I)).click()
        expect(row("src/app.py")).to_be_visible()
        assert any(op == "restore" for op, _ in writes), writes

        # A new file from the right click on a folder: named in place, made, and opened to keep.
        row("src").click(button="right")
        page.get_by_role("menuitem", name="New file").click()
        page.keyboard.type("notes.txt")
        page.keyboard.press("Enter")
        expect(row("src/notes.txt")).to_be_visible()
        assert ("create", {"path": "src/notes.txt"}) in writes, writes

        # A row dragged onto another folder moves there.
        row("data").click()
        expect(row("data/menu.json")).to_be_visible()
        row("src/notes.txt").drag_to(row("data"))
        expect(row("data/notes.txt")).to_be_visible()
        assert any(op == "rename" and body.get("to") == "data/notes.txt" for op, body in writes), writes

        # Dragged onto the composer, a file is an @-mention in the message.
        row("data/menu.json").drag_to(page.locator(".composer .composer-row").first)
        expect(page.locator(".composer [contenteditable]").first).to_contain_text("@data/menu.json")

        # A double click on a folder opens it as a file manager's window does; its rows open files.
        row("data").dblclick()
        view = page.locator(".folder-view")
        expect(view).to_be_visible()
        expect(view.locator('.fv-row[data-path="data/sample.csv"]')).to_be_visible()
        assert "path=data%2F" in page.url or "path=data/" in page.url, page.url
        view.locator('.fv-row[data-path="data/sample.csv"]').dblclick()
        expect(page.locator(".panel-filetabs .file-tab.on")).to_contain_text("sample.csv")

        # Many open files: the strip scrolls sideways with a plain wheel.
        for path in ["src/helper.ts", "data/sample.json", "data/sample.tsv", "data/menu.json", "change.diff", "change.patch", "site/index.html", "site/next.html"]:
            page.evaluate("p => { const u = new URL(location.href); u.searchParams.set('panel', 'preview'); u.searchParams.set('path', p); history.pushState(null, '', u); dispatchEvent(new PopStateEvent('popstate')); }", path)
        strip = page.locator(".panel-filetabs")
        page.wait_for_function("() => { const s = document.querySelector('.panel-filetabs'); return s && s.scrollWidth > s.clientWidth + 20; }")
        strip.evaluate("e => { e.scrollLeft = 0; }")
        strip.hover()
        page.mouse.wheel(0, 300)
        page.wait_for_function("() => document.querySelector('.panel-filetabs').scrollLeft > 0")
        print(f"glance, sniffed text, rename with its check, delete and undo, new file, drag to a folder and to the composer, folder view, wheel: passed ({len(writes)} writes)")
        context.close()
        browser.close()
    return UNHANDLED.report()


if __name__ == "__main__":
    expect_app(BASE)
    sys.exit(run())
