"""Where a session starts in a folder of one's own, and a column that scrolls as one list.

    cd miniapp && npm run build
    python3 tests/browser/check_nav_projects.py

The operator could not tell how to start a session in a given folder: the start screen's project
picker listed only the projects there were, and the way to make one was a bare + at the far end of
the sidebar. The picker now ends with "New project…", a search that finds nothing offers to make that
project, and the project made (or the one that already has the chosen folder) is where the chat
starts. The dialog offers the host as a place of its own rather than a switch inside "Existing
folder" that opened on the container.

The sidebar held New chat, every pinned destination and More fixed above the list, half of a phone's
drawer. Now only the head, New chat and More stay; the destinations lead the list and scroll with it,
on a desktop and in the phone's drawer.
"""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Page, expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from api_stub import DEFAULT_APP, Unhandled, expect_app, folders  # noqa: E402
from check_new_project import Harness  # noqa: E402
from folder_stub import HOST_HOME, FolderStub  # noqa: E402

BASE = os.environ.get("APP_URL", DEFAULT_APP)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/local/bin/chromium")

WORDS = {
    "en": {"new": "New project…", "create": "Create project «Thesis»", "host": "Folder on the host", "container": "Folder in the container",
           "make": "Create project", "use": "Start the chat in that project", "side": "New project"},
    "ru": {"new": "Новый проект…", "create": "Создать проект «Thesis»", "host": "Папка на хосте", "container": "Папка в контейнере",
           "make": "Создать проект", "use": "Начать чат в этом проекте", "side": "Новый проект"},
}

FAILURES: list[str] = []


def chats(count: int = 40) -> dict[str, object]:
    """A listing long enough that the column scrolls: chats of their own, each in its own scratch
    project, an hour apart."""
    now = datetime.now(UTC)
    rows, scratch = [], []
    for n in range(count):
        at = (now - timedelta(hours=n + 1)).isoformat()
        project = f"e{n:04d}scratch"
        rows.append({"id": f"c{n:04d}a1b2c3d4", "title": f"Chat {n + 1}", "project_id": project, "project": project, "model": "Local model",
                     "status": "idle", "created_at": at, "last_message_at": at, "run_id": None})
        scratch.append({"id": project, "name": f"Chat {n + 1}", "created_at": at, "settings": {"snapshots": False, "ephemeral": True},
                        "folders": folders(f"/srv/workspaces/{project}"), "total": 1, "members": 1, "active": 0, "loops": 0, "last_message_at": at})
    return {"sessions": rows, "projects": scratch}


class Column(Harness):
    """The new-project harness with a chat list that overflows the column."""

    def route(self, route) -> None:  # type: ignore[no-untyped-def]
        if urlsplit(route.request.url).path == "/api/sessions" and route.request.method == "GET":
            return self.answer(route, chats())
        return super().route(route)


def check(ok: bool, what: str) -> None:
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        FAILURES.append(what)


def scrolls_as_one(page: Page, side: str, label: str) -> None:
    """After the list is scrolled to its end New chat and More are where they were, and the pinned
    destinations have left with the list."""
    body = page.locator(f"{side} .sidebar-body")
    expect(page.locator(f"{side} .sb-places [data-nav='terminals']")).to_be_visible(timeout=15000)
    expect(page.locator(f"{side} [data-session]").first).to_be_visible(timeout=15000)
    page.wait_for_timeout(300)
    new_before = page.locator(f"{side} [data-nav='new']").bounding_box()
    more_before = page.locator(f"{side} [data-nav='menu']").bounding_box()
    top = body.bounding_box()
    destination = page.locator(f"{side} [data-nav='terminals']").bounding_box()
    check(bool(destination and top and destination["y"] >= top["y"]), f"{label}: the destinations are the first rows of the scrolling list")
    overflow = body.evaluate("el => el.scrollHeight - el.clientHeight")
    check(overflow > 150, f"{label}: the list overflows the column ({overflow} px)")
    body.evaluate("el => el.scrollTo(0, el.scrollHeight)")
    page.wait_for_timeout(300)
    new_after = page.locator(f"{side} [data-nav='new']").bounding_box()
    more_after = page.locator(f"{side} [data-nav='menu']").bounding_box()
    check(new_before == new_after and more_before == more_after and bool(more_after and more_after["y"] >= 0),
          f"{label}: New chat and More stay put ({new_before} → {new_after}, {more_before} → {more_after})")
    destination = page.locator(f"{side} [data-nav='terminals']").bounding_box()
    top = body.bounding_box()
    check(bool(destination and top and destination["y"] + destination["height"] <= top["y"]), f"{label}: Terminals scrolled away with the list ({destination}, list from {top})")


def desktop(playwright, lang: str) -> None:  # type: ignore[no-untyped-def]
    words = WORDS[lang]
    browser = playwright.chromium.launch(executable_path=CHROMIUM)
    page = browser.new_page(viewport={"width": 1440, "height": 640})
    unhandled = Unhandled()
    h = Column(page, FolderStub(host="up"), unhandled)
    h.projects.append({"id": "p-cafe", "name": "Cafe landing", "entity_revision": 1, "created_at": "2026-10-09T00:00:00Z",
                       "folders": folders("/srv/projects/landing-cafe"), "settings": {"snapshots": False}, "system": "", "sessions": []})
    page.goto(f"{BASE}/agents?token=t&lang={lang}")
    page.wait_for_selector(".app")
    scrolls_as_one(page, "nav.sidebar", f"{lang} desktop")
    made = page.locator(".sb-sec-projects [data-action='new-project']")
    made.scroll_into_view_if_needed()
    check(made.is_visible() and made.inner_text().strip() == words["side"], f"{lang} desktop: the Projects label says New project")

    # The picker's last row, with a search that finds nothing: the dialog opens on the typed name.
    chip = page.locator(".composer-project")
    chip.click()
    menu = page.locator(".project-menu")
    row = menu.locator("[data-action='new-project']")
    expect(row).to_contain_text(words["new"])
    menu.locator(".project-pick-search input").fill("Thesis")
    expect(row).to_contain_text(words["create"])
    row.click()
    sheet = page.locator(".sheet.np-sheet")
    expect(page.locator("#project-name")).to_have_value("Thesis")
    sheet.locator(".np-card[data-place='host']").click()
    expect(sheet.locator(".fb-crumb").first).to_have_text("~")
    # A favourite says its name: the favicon's 14 px ".fav" square once clipped it to its flag.
    width = sheet.locator(".fb-place.fb-fav", has_text="Documents").evaluate("el => el.querySelector('.truncate').getBoundingClientRect().width")
    check(width > 40, f"{lang} desktop: the host's favourite shows its name ({width} px)")
    sheet.locator(".fb-row", has_text="projects").dblclick()
    sheet.locator(".fb-row", has_text="thesis-latex").click()
    sheet.get_by_role("button", name=words["make"]).click()
    expect(sheet).to_have_count(0)
    check(h.posted[-1].get("folders") == [{"path": f"{HOST_HOME}/projects/thesis-latex", "env": "host"}], f"{lang} desktop: the project is made in the host folder ({h.posted[-1]})")
    expect(chip).to_have_attribute("data-project", "p2", timeout=10000)
    expect(chip).to_contain_text("Thesis")

    # A folder another project has: the chat starts in that project, and no second one is made.
    posted = len(h.posted)
    chip.click()
    menu.locator("[data-action='new-project']").click()
    sheet.locator(".np-card[data-place='container']").click()
    sheet.locator(".fb-place.fb-fav", has_text="projects").click()
    sheet.locator(".fb-row", has_text="landing-cafe").click()
    sheet.get_by_role("button", name=words["use"]).click()
    expect(sheet).to_have_count(0)
    expect(chip).to_have_attribute("data-project", "p-cafe", timeout=10000)
    check(len(h.posted) == posted, f"{lang} desktop: choosing an owned folder made no project")
    browser.close()
    check(unhandled.report() == 0, f"{lang} desktop: every route answered")


def phone(playwright, lang: str) -> None:  # type: ignore[no-untyped-def]
    words = WORDS[lang]
    browser = playwright.chromium.launch(executable_path=CHROMIUM)
    context = browser.new_context(viewport={"width": 390, "height": 700}, is_mobile=True, has_touch=True)
    page = context.new_page()
    unhandled = Unhandled()
    h = Column(page, FolderStub(host="up"), unhandled)
    page.goto(f"{BASE}/agents?token=t&lang={lang}")
    page.wait_for_selector(".app")
    page.locator(".ph-menu").first.tap()
    scrolls_as_one(page, ".ph-drawer-root.open", f"{lang} phone drawer")
    page.keyboard.press("Escape")
    expect(page.locator(".ph-drawer-root.open")).to_have_count(0)

    where = page.locator(".ph-where")
    where.tap()
    row = page.locator(".sheet [data-action='new-project']")
    expect(row).to_contain_text(words["new"])
    row.tap()
    sheet = page.locator(".sheet.np-sheet")
    page.locator("#project-name").fill("Pocket")
    create = sheet.get_by_role("button", name=words["make"])
    create.scroll_into_view_if_needed()
    create.tap()
    expect(sheet).to_have_count(0)
    check(h.posted[-1].get("folder_name") == "pocket", f"{lang} phone: a new folder named after the project ({h.posted[-1]})")
    expect(where).to_contain_text("Pocket", timeout=10000)
    check(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), f"{lang} phone: nothing overflows")
    context.close()
    browser.close()
    check(unhandled.report() == 0, f"{lang} phone: every route answered")


if __name__ == "__main__":
    expect_app(BASE)
    with sync_playwright() as pw:
        for language in ("en", "ru"):
            desktop(pw, language)
            phone(pw, language)
    if FAILURES:
        print(f"{len(FAILURES)} failed")
        sys.exit(1)
    print("all passed")
