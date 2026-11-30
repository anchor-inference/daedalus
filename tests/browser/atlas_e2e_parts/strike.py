"""Striking a mention on a real host: asked to remove one mention, the assistant lists the lines that hold it and
proposes ONE strike over every page, drawn as one card under its answer with each page's line before and after;
nothing changes before the press; the press rewrites the lines and archives no page; the day's episode lets go of
the message, and every wake of the background life leaves it out; the journal's one entry undoes it all.

    CHROMIUM=... ONLY=strike .venv/bin/python tests/browser/check_atlas_e2e.py
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from playwright.sync_api import Browser, expect

from daedalus.atlas.model import EpisodeItem
from tests.browser.atlas_e2e_parts.base import Host, ok, open_app, shot
from tests.browser.atlas_e2e_parts.removal import DESKTOP, PHONE, every_wake

MENTION = "twitch.tv/strike-mark"


def plant(host: Host) -> dict[str, Any]:
    """Three pages that mention one stream among other things, and a day episode quoting the message it came in."""
    async def make(app: Any) -> dict[str, Any]:
        store = app.extensions["atlas"].store
        day = (datetime.now(UTC) - timedelta(days=12)).replace(hour=9, minute=0, second=0, microsecond=0)
        text = f"Смотрел стрим https://{MENTION} вечером STRIKE-mark"
        raw = await store.register_raw(text.encode(), "tg", "tg:777:9500", "text/plain", "message.txt", extracted_text=text, status="done")
        other = await store.register_raw("Купил лампу STRIKE-mark".encode(), "tg", "tg:777:9501", "text/plain", "message.txt",
                                         extracted_text="Купил лампу STRIKE-mark", status="done")
        for n, r in enumerate((raw, other)):
            await store.db.execute("UPDATE atlas_raw_items SET occurred_at = ? WHERE id = ?", ((day + timedelta(minutes=n)).isoformat(), r.id))
        pages = []
        for n, title in enumerate(("Вечера STRIKE-mark", "Что смотрю STRIKE-mark", "Ноябрь STRIKE-mark")):
            body = f"Первая строка о другом.\n- стрим: https://{MENTION}\nПоследняя строка про лампу {n}."
            pages.append((await store.create_node(title=title, kind="topic", body_md=body, actor="agent", reason="filed"))["slug"])
        episode = await store.seal_episode(title="День STRIKE-mark", level="day", period_from=day.date().isoformat(), period_to=day.date().isoformat(),
                                           summary_md=f"Вечером стрим https://{MENTION}, днём лампа.", items=[EpisodeItem(raw_id=raw.id, quote=text),
                                                                                                             EpisodeItem(raw_id=other.id)], actor="agent")
        return {"pages": [*pages, episode["slug"]], "raw": raw.id, "episode": episode["slug"]}

    return host.call(make)


def holding(host: Host, slugs: list[str]) -> list[str]:
    marks = ",".join("?" for _ in slugs)
    rows = host.call(lambda app: app.db.fetchall(
        f"SELECT slug FROM atlas_nodes WHERE slug IN ({marks}) AND body_md LIKE ? AND archived_at IS NULL", [*slugs, f"%{MENTION}%"]))
    return [str(r["slug"]) for r in rows]


def run(host: Host, browser: Browser, word: Callable[[str, str], str]) -> None:
    planted = plant(host)
    pages, episode = planted["pages"], planted["episode"]
    chat = ok(host.api.post("/api/atlas/chat"))["session_id"]
    host.model.archivist[:] = [
        {"tool": "WikiStrike", "args": {"what": word("the stream link", "ссылка на стрим"), "match": MENTION}},
        {"tool": "WikiStrike", "args": {"what": word("the stream link", "ссылка на стрим"), "match": MENTION, "drop_lines": True}},
        {"text": word("One card below: the link out of four pages; the pages stay.", "Ниже одна карточка: ссылка уйдёт из четырёх страниц, сами страницы останутся.")},
    ]
    errors: list[str] = []
    # Typed on the desktop, where Enter sends; the phone then shows the same card from the database.
    pressing: Any = None
    for viewport, name in ((DESKTOP, "desktop"), (PHONE, "phone")):
        context = browser.new_context(**viewport)
        page = context.new_page()
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        open_app(page, host, "/atlas")
        if name == "desktop":
            field = page.locator(".atlas-today .composer-field")
            field.fill(word("Remove the mention of that stream everywhere", "Убери упоминание этого стрима отовсюду"))
            field.press("Enter")
        card = page.locator(".atlas-today [data-strike][data-state='pending']")
        try:
            expect(card).to_have_count(1, timeout=40000)
        except AssertionError:
            results = host.call(lambda app: app.db.fetchall("SELECT name, ok FROM tool_calls ORDER BY seq DESC LIMIT 4"))
            raise AssertionError(f"no strike card; script left {len(host.model.archivist)}; calls {[dict(r) for r in results]}; "
                                 f"the conversation reads: {page.locator('.atlas-today-talk').inner_text()[-400:]!r}") from None
        expect(card.locator("[data-part='strike-head']")).to_contain_text(word("4 pages", "4 страниц"))
        card.locator("[data-action='strike-list']").click()
        expect(card.locator(".atlas-strike-before").first).to_contain_text(MENTION)
        card.scroll_into_view_if_needed()
        shot(page, f"strike-card-{name}")
        if name == "phone":
            context.close()
        else:
            pressing = (context, page, card)
    context, page, card = pressing
    assert sorted(holding(host, pages)) == sorted(pages), "nothing is struck before the press"
    assert len(ok(host.api.get("/api/atlas/removals", params={"session": chat}))["strikes"]) == 1, "one strike for every page"
    card.locator("[data-action='strike-do']").click()
    expect(page.locator(".atlas-today [data-strike][data-state='done']")).to_be_visible(timeout=15000)
    left = holding(host, pages)
    if left:
        result = host.call(lambda app: app.db.fetchall("SELECT result_json FROM atlas_strikes"))
        revisions = host.call(lambda app: app.db.fetchall(
            f"SELECT node_slug, version, actor, reason FROM atlas_revisions WHERE node_slug IN ({','.join('?' for _ in left)}) ORDER BY created_at", left))
        raise AssertionError(f"the link is still on {left}: {[dict(r) for r in result]} {[dict(r) for r in revisions]}")
    archived = host.call(lambda app: app.db.fetchall(
        f"SELECT slug FROM atlas_nodes WHERE archived_at IS NOT NULL AND slug IN ({','.join('?' for _ in pages)})", pages))
    assert archived == [], "no page was archived to strike a line"
    sealed = host.call(lambda app: app.db.fetchall("SELECT raw_id FROM atlas_episode_items WHERE episode_slug = ?", (episode,)))
    assert [str(r["raw_id"]) for r in sealed] != [] and planted["raw"] not in {str(r["raw_id"]) for r in sealed}, "the day let go of the message only"
    shot(page, "strike-done-desktop")
    context.close()

    every_wake(host)
    back = host.call(lambda app: app.db.fetchall("SELECT 1 FROM atlas_episode_items WHERE raw_id = ?", (planted["raw"],)))
    assert back == [], "the night sealed the struck message again"
    assert holding(host, pages) == []

    entry = next(e for e in ok(host.api.get("/api/atlas/journal"))["entries"] if e["action"] == "struck")
    assert entry["can_undo"], entry
    ok(host.api.post(f"/api/atlas/journal/{entry['id']}/undo"))
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and sorted(holding(host, pages)) != sorted(pages):
        time.sleep(0.2)
    assert sorted(holding(host, pages)) == sorted(pages), "one undo puts the link back on every page"
    assert not errors, errors[:3]


__all__ = ["run"]
