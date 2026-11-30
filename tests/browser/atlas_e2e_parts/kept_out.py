"""What was removed stays out, on a real host and in a real browser.

- A source deleted for good comes back two ways: a lookup brings it (kept out, counted), and the operator drops it
  himself (filed, with the quiet note "you deleted this on … — it is back" on the drop's card).
- Sources → All lists every source, searches and filters them, says how many times something deleted was kept
  out, and sends a picked set to the same removal card; at a phone's width too.
- The card says until when it waits; one that expired unanswered leaves its quiet line under the conversation.
- A card pending when the host stops is there after the next host starts, and its press works then
  (:func:`before_restart` and :func:`after_restart`, which ``check_atlas_e2e`` calls around its restart).

    CHROMIUM=... ONLY=kept_out .venv/bin/python tests/browser/check_atlas_e2e.py
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from playwright.sync_api import Browser, Page, expect

from daedalus.atlas import removal
from daedalus.stores.atlas import AtlasRemoved
from tests.browser.atlas_e2e_parts.base import Host, ok, open_app, shot

PHONE = {"viewport": {"width": 390, "height": 844}, "color_scheme": "dark", "is_mobile": True, "has_touch": True}
DESKTOP = {"viewport": {"width": 1920, "height": 1080}, "color_scheme": "dark"}
NOTE = "Список покупок на дачу MARK-kept: доски, гвозди, краска"


def _plant(host: Host, n: int, mark: str) -> dict[str, list[str]]:
    """``n`` messages of an import and a page made from each, as an import of Saved Messages leaves them."""
    async def make(app: Any) -> dict[str, list[str]]:
        store = app.extensions["atlas"].store
        pages, raws = [], []
        for i in range(n):
            text = f"Сообщение {i} {mark}: ссылка на запись стрима номер {i}"
            raw = await store.register_raw(text.encode(), "tg", f"tg:778:{9300 + i}", "text/plain", "message.txt", extracted_text=text, status="done")
            raws.append(raw.id)
            node = await store.create_node(title=f"Стрим {i} {mark}", kind="link", body_md=text, raw_refs=[raw.id], actor="agent", reason="filed")
            pages.append(node["slug"])
        return {"pages": pages, "raws": raws}

    return host.call(make)


def _answer(host: Host, made: dict[str, Any], action: str) -> dict[str, Any]:
    return ok(host.api.post(f"/api/atlas/removals/{made['id']}/answer", json={"action": action}))


def _live(host: Host, slugs: list[str]) -> list[str]:
    marks = ",".join("?" for _ in slugs)
    rows = host.call(lambda app: app.db.fetchall(f"SELECT slug FROM atlas_nodes WHERE deleted_at IS NULL AND archived_at IS NULL AND slug IN ({marks})", slugs))
    return [str(r["slug"]) for r in rows]


def _revived(host: Host, browser: Browser, word: Callable[[str, str], str]) -> None:
    async def keep(app: Any) -> str:
        store = app.extensions["atlas"].store
        raw = await store.register_raw(NOTE.encode(), "drop", "app", "text/plain", "note.txt", ocr_json={"form": "text"}, extracted_text=NOTE)
        return raw.id

    raw = host.call(keep)
    made = ok(host.api.post("/api/atlas/removals", json={"raws": [raw], "sources": True, "reason": "-", "suggested": "delete"}), 201)
    _answer(host, made, "delete")

    async def lookup(app: Any) -> str:
        try:
            await app.extensions["atlas"].store.register_raw(NOTE.encode(), "web", "https://example.org/list", "text/markdown", "source.md", way="lookup")
        except AtlasRemoved:
            return "kept out"
        return "filed"

    assert host.call(lookup) == "kept out", "a lookup brought back what he deleted"
    drop = ok(host.api.post("/api/atlas/drops", files={"text": (None, NOTE)}), 201)["drop"]["id"]
    context = browser.new_context(**DESKTOP)
    page = context.new_page()
    open_app(page, host, f"/atlas/drop/{drop}")
    card = page.locator(f".atlas-drop[data-drop='{drop}']")
    expect(card.locator("[data-part='drop-revived']")).to_contain_text(word("You deleted this on", "Это вы удаляли"), timeout=30000)
    shot(page, "kept-out-revived")
    context.close()


def _list(host: Host, browser: Browser, word: Callable[[str, str], str], planted: dict[str, list[str]]) -> None:
    errors: list[str] = []
    for options, name in ((PHONE, "phone"), (DESKTOP, "desktop")):
        context = browser.new_context(**options)
        page = context.new_page()
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        open_app(page, host, "/atlas/sources/all")
        rows = page.locator(".atlas-srclist-row")
        expect(rows.first).to_be_visible(timeout=20000)
        expect(page.locator("[data-part='sources-kept-out']")).to_be_visible()
        page.locator("[data-part='sources-search']").fill("MARK-list")
        expect(rows).to_have_count(len(planted["raws"]), timeout=10000)
        expect(rows.first.locator(".atlas-srclist-pages")).to_contain_text("MARK-list")
        width = page.evaluate("document.documentElement.scrollWidth")
        assert width <= options["viewport"]["width"], f"Sources → All is wider than the {name} screen: {width}"  # type: ignore[index]
        shot(page, f"kept-out-sources-{name}")
        if name == "desktop":
            page.locator("[data-action='sources-pick']").click()
            for raw in planted["raws"][:2]:
                page.locator(f".atlas-srclist-row[data-raw='{raw}'] input").click()
            expect(page.locator("[data-part='pick-bar']")).to_contain_text(word("2 selected", "Выбрано 2"))
            page.locator("[data-action='sources-remove']").click()
            sheet = page.locator(".atlas-removal-sheet [data-removal]")
            expect(sheet.locator("[data-part='removal-head']")).to_contain_text(word("2 pages", "2 страницы"), timeout=15000)
            expect(sheet.locator("[data-part='removal-expires']")).to_be_visible()
            shot(page, "kept-out-sources-sheet")
            sheet.locator("[data-action='removal-archive']").click()
            expect(page.locator(".atlas-removal-sheet")).to_have_count(0, timeout=15000)
            assert sorted(_live(host, planted["pages"])) == sorted(planted["pages"][2:]), "the two picked sources' pages are not archived"
        assert not errors, errors[:3]
        context.close()


def _expired(host: Host, browser: Browser, word: Callable[[str, str], str]) -> None:
    chat = ok(host.api.post("/api/atlas/chat"))["session_id"]
    planted = _plant(host, 1, "MARK-expired")
    made = host.call(lambda app: removal.propose(app.extensions["atlas"], removal.Wanted(slugs=planted["pages"]), reason="Старое предложение",
                                                 session_id=chat))
    host.call(lambda app: app.db.execute("UPDATE atlas_removals SET expires_at = ? WHERE id = ?",
                                         ((datetime.now(UTC) - timedelta(hours=1)).isoformat(), made["id"])))
    context = browser.new_context(**PHONE)
    page = context.new_page()
    open_app(page, host, "/atlas")
    line = page.locator(f".atlas-today [data-removal='{made['id']}'][data-state='expired']")
    expect(line).to_contain_text(word("The proposal expired", "Предложение истекло"), timeout=30000)
    assert _live(host, planted["pages"]) == planted["pages"], "an expired proposal removed something"
    shot(page, "kept-out-expired")
    context.close()
    # Out of the conversation's way for the parts after this one: a week on, the line is gone too.
    host.call(lambda app: app.db.execute("UPDATE atlas_removals SET expires_at = ? WHERE id = ?",
                                         ((datetime.now(UTC) - timedelta(days=8)).isoformat(), made["id"])))


def run(host: Host, browser: Browser, word: Callable[[str, str], str]) -> None:
    _revived(host, browser, word)
    planted = _plant(host, 3, "MARK-list")
    _list(host, browser, word, planted)
    _expired(host, browser, word)


def before_restart(host: Host) -> dict[str, Any]:
    """A card proposed in the assistant's conversation and left unanswered when the host stops."""
    chat = ok(host.api.post("/api/atlas/chat"))["session_id"]
    planted = _plant(host, 2, "MARK-restart-card")
    made = host.call(lambda app: removal.propose(app.extensions["atlas"], removal.Wanted(slugs=planted["pages"]), reason="Убрать стримы",
                                                 session_id=chat))
    return {"chat": chat, "removal": made["id"], "pages": planted["pages"]}


def after_restart(host: Host, browser: Browser, state: dict[str, Any], word: Callable[[str, str], str]) -> None:
    """The same card under the conversation on the next host, saying until when it waits, and its press works."""
    context = browser.new_context(**DESKTOP)
    page: Page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    open_app(page, host, "/atlas")
    card = page.locator(f".atlas-today [data-removal='{state['removal']}'][data-state='pending']")
    expect(card).to_be_visible(timeout=30000)
    expect(card.locator("[data-part='removal-expires']")).to_contain_text(word("until", "до"))
    card.scroll_into_view_if_needed()
    shot(page, "kept-out-after-restart")
    card.locator("[data-action='removal-archive']").click()
    expect(page.locator(f".atlas-today [data-removal='{state['removal']}'][data-state='archive']")).to_be_visible(timeout=15000)
    deadline = time.monotonic() + 10
    while _live(host, state["pages"]) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert _live(host, state["pages"]) == [], "the press after the restart archived nothing"
    assert not errors, errors[:3]
    context.close()


__all__ = ["after_restart", "before_restart", "run"]
