"""The wiki: a deep link opens a page with its tree, a wikilink previews on hover and goes to its page,
a missing one offers to create it, the page is edited in place and the history undoes the edit, a
property changes from its field, the schema is edited and saved, a page is deleted after a question,
and a phone draws the tree as a list and the page as a detail."""
from __future__ import annotations

import os

from api_stub import ATLAS, DEFAULT_APP, expect_app
from playwright.sync_api import sync_playwright
from screenshots import UNHANDLED, stub

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")


def main() -> int:
    expect_app(BASE)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROMIUM, headless=True, args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": 1600, "height": 960}, color_scheme="dark")
        page = context.new_page()
        page.route("**/api/**", stub)
        page.goto(f"{BASE}/atlas/memory/pages/llm-wiki-pattern?token=t&lang=ru")
        page.wait_for_selector(".atlas-article[data-slug='llm-wiki-pattern']")
        # The tree holds the whole wiki, windowed: its groups count every page, the page draws a screenful.
        assert sum(int(x) for x in page.locator(".atlas-tree-head .num").all_inner_texts()) == 300, "the tree holds the whole wiki"
        assert 10 < page.locator(".atlas-tree-row[data-slug]").count() < 250, "the tree is windowed"
        assert page.locator(".atlas-tree-row.on[data-slug='llm-wiki-pattern']").count() == 1
        # A long title wraps to two lines in the tree rather than being cut to its first words.
        assert page.locator(".atlas-tree-row[data-slug] .atlas-tree-t").first.evaluate("e => getComputedStyle(e).webkitLineClamp") == "2"
        # The filter narrows the tree; grouping by kind regroups it.
        page.locator(".atlas-tree-filter").fill("токио")
        page.wait_for_timeout(200)
        assert 0 < page.locator(".atlas-tree-row[data-slug]").count() < 40
        page.locator(".atlas-tree-filter").fill("")
        page.locator(".atlas-tree-tools .segmented button").nth(1).click()
        page.wait_for_selector(".atlas-tree-group[data-group='thought']")
        # A wikilink previews on hover and goes to its page on a click.
        link = page.locator(".atlas-md a[href='/app/atlas/memory/pages/graphify']").first
        link.focus()
        page.wait_for_selector(".atlas-preview")
        page.locator(".atlas-tree-filter").focus()
        page.wait_for_selector(".atlas-preview", state="detached")
        link.hover()
        page.wait_for_selector(".atlas-preview")
        assert "Graphify" in page.locator(".atlas-preview").inner_text()
        link.click()
        page.wait_for_selector(".atlas-article[data-slug='graphify']")
        page.go_back()
        page.wait_for_selector(".atlas-article[data-slug='llm-wiki-pattern']")
        missing = page.locator(".atlas-md a[href*='?create=']").first
        assert "dashed" in missing.evaluate("e => getComputedStyle(e).textDecorationStyle")
        # Edited in place: the version moves on, and Undo from the history brings the text back.
        version = ATLAS.nodes["llm-wiki-pattern"]["version"]
        page.locator("[data-action='page-edit']").click()
        page.locator(".atlas-editor").fill("## Новый текст\n\nПереписано вручную.")
        page.locator("[data-action='page-save']").click()
        page.wait_for_function("() => document.querySelector('.atlas-md')?.textContent.includes('Переписано вручную')")
        assert ATLAS.nodes["llm-wiki-pattern"]["version"] == version + 1
        page.locator(".atlas-side-tabs button").nth(2).click()
        page.wait_for_selector(".atlas-rev")
        page.locator(".atlas-rev-toggle").first.click()
        page.wait_for_selector(".atlas-diff .dl-add")
        page.locator(".atlas-rev [data-action='rev-undo']").first.click()
        page.wait_for_function("() => !document.querySelector('.atlas-md')?.textContent.includes('Переписано вручную')")
        # A property changes from its field.
        page.locator(".atlas-field").nth(2).locator(".dropdown-btn").click()
        page.locator(".dropdown-list .dropdown-item[data-value='sensitive']").click()
        page.wait_for_selector(".atlas-sens.sens-sensitive")
        assert ATLAS.nodes["llm-wiki-pattern"]["sensitivity"] == "sensitive"
        # The schema is the operator's file: edited and saved; the index and the log are read-only.
        page.locator("[data-file='schema.md']").first.click()
        page.wait_for_selector(".atlas-file-page[data-file='schema.md']")
        page.locator("[data-action='schema-edit']").click()
        page.locator(".atlas-editor").fill("# Схема\n\n- Новое правило")
        page.locator("[data-action='schema-save']").click()
        page.wait_for_function("() => document.querySelector('.atlas-file-page .atlas-md')?.textContent.includes('Новое правило')")
        page.locator("[data-file='log.md']").first.click()
        page.wait_for_selector(".atlas-file-page[data-file='log.md']")
        assert page.locator("[data-action='schema-edit']").count() == 0
        # A link to a page that does not exist offers to make it.
        page.goto(f"{BASE}/atlas/memory/pages?create=%D0%9D%D0%BE%D0%B2%D0%B0%D1%8F&token=t&lang=ru")
        page.locator("[data-action='page-create']").click()
        page.wait_for_selector(".atlas-article[data-slug^='new-']")
        # Deleted after a question.
        page.locator(".atlas-delete").click()
        page.locator(".dialog .btn.danger, [role=alertdialog] .btn.danger").first.click()
        page.wait_for_function("() => location.pathname === '/app/atlas/memory/pages' && !location.search.includes('create')")
        context.close()

        phone = browser.new_context(viewport={"width": 390, "height": 844}, color_scheme="dark", is_mobile=True, has_touch=True)
        page = phone.new_page()
        page.route("**/api/**", stub)
        page.goto(f"{BASE}/atlas/memory/pages?token=t&lang=ru")
        page.wait_for_selector(".atlas-tree-row[data-slug]")
        assert page.locator(".atlas-article").count() == 0
        # A long tree is windowed on a phone too: the page is found by the filter, as a reader would.
        page.locator(".atlas-tree-filter").fill("Токио весной")
        page.locator(".atlas-tree-row[data-slug='tokyo-trip-2027']").click()
        page.wait_for_selector(".atlas-article[data-slug='tokyo-trip-2027']")
        assert page.locator(".atlas-tree").count() == 0, "on a phone the page is a detail of the tree"
        assert page.evaluate("document.querySelector('.main').scrollWidth") <= 390
        # On touch a wikilink's first tap opens its preview and the second follows it.
        link = page.locator(".atlas-md a[href^='/app/atlas/memory/pages/']").first
        if link.count():
            target = link.get_attribute("href")
            link.tap()
            page.wait_for_selector(".atlas-preview")
            assert page.url.split("?")[0].endswith("/atlas/memory/pages/tokyo-trip-2027")
            link.tap()
            page.wait_for_function(f"() => location.pathname === '{target}'")
            page.go_back()
            page.wait_for_selector(".atlas-article[data-slug='tokyo-trip-2027']")
        page.locator(".pagehead [aria-label]").first.click()
        page.wait_for_selector(".atlas-tree")
        phone.close()
        browser.close()
    print("Wiki: deep link, tree filter and grouping, wikilink preview and click, edit and undo, a property, the schema, create from a missing link, delete, and the phone's list and detail")
    return UNHANDLED.report()


if __name__ == "__main__":
    raise SystemExit(main())
