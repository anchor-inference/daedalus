"""What the operator deletes for good leaves no word behind and stays out by every way in; what he archives inside
a live period takes itself out of that period's text.

The marker tests plant one unique word in a page (or a source) and in every place its text is copied to by the
writers of the store, delete for good, then read every text column of every table, the database file itself and
every file of the vault for the word: nothing. The ways in: a hand drop of the same bytes is his fresh decision and
is filed with a note; a lookup, an import, a helper, the assistant and the vault's watcher are kept out and counted.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from daedalus.atlas import removal
from daedalus.atlas.markdown import reconcile_vault
from daedalus.atlas.model import EpisodeItem
from daedalus.atlas.review import current, gather_week
from daedalus.config import Settings
from daedalus.extensions.atlas import AtlasService
from daedalus.stores import database as database_module
from daedalus.stores.atlas import AtlasRemoved, AtlasStore
from daedalus.stores.database import AFTERMATH_KEY, Database
from tests.support.atlas_life_fake import ScriptedAsk
from tests.unit.test_atlas_batch import build, imported, messages
from tests.unit.test_atlas_removal import episodes, every_wake

MARK = "Zorvexilant"
"""A word no Russian or English text has: if it is anywhere after the delete, the delete left it there."""


@pytest.fixture
async def store(db: Database, settings: Settings) -> AtlasStore:
    async def publish(_event: str, _payload: dict[str, Any]) -> None:
        return None

    return AtlasStore(db, settings.atlas_dir, publish=publish, index_interval=0.0)


@pytest.fixture
async def service(store: AtlasStore, db: Database) -> AsyncIterator[AtlasService]:
    found = build(store, ScriptedAsk(db))
    tasks: list[asyncio.Task[Any]] = []
    found.in_background = lambda work, name: tasks.append(asyncio.ensure_future(work))  # type: ignore[method-assign]
    found.tasks = tasks  # type: ignore[attr-defined]
    await found.start()
    try:
        yield found
    finally:
        await found.stop()


async def hits(db: Database, vault: Path, word: str = MARK) -> list[str]:
    """Every place ``word`` is still found, any case: each text column of each table, the database file's own bytes
    after a checkpoint (the free pages and the search index's segments included), and every file in the vault."""
    found = []
    needle = word.casefold()
    for table in [str(r["name"]) for r in await db.fetchall("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]:
        columns = [str(c["name"]) for c in await db.fetchall(f"PRAGMA table_info('{table}')")]
        for row in await db.fetchall(f'SELECT * FROM "{table}"'):
            for column in columns:
                value = row[column]
                if isinstance(value, bytes):
                    value = value.decode("utf-8", errors="ignore")
                if isinstance(value, str) and (needle in value.casefold() or needle in json.dumps(value).casefold()):
                    found.append(f"{table}.{column}")
    await db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    for path in [db.path, Path(f"{db.path}-wal")]:
        if path.exists() and needle.encode() in path.read_bytes().lower():
            found.append(f"file {path.name}")
    for path in vault.rglob("*"):
        if path.is_file() and needle.encode() in path.read_bytes().lower():
            found.append(f"vault {path.relative_to(vault)}")
    return sorted(set(found))


async def plant_page(service: AtlasService, store: AtlasStore) -> dict[str, Any]:
    """A message, the page made from it, the day it was sealed into and the week over that day, and the page's words
    copied the ways the writers copy them: another page's history and link, the journal, a suggestion, a hygiene
    finding, a cluster's name, a link's reason, the brief in kv, a notification, and ``log.md``."""
    day = datetime(2026, 10, 7, 10, tzinfo=UTC)
    text = f"Встретились у реки с {MARK} и договорились про лодку"
    raw = await store.register_raw(text.encode(), "tg", "tg:777:501", "text/plain", "message.txt", extracted_text=text, status="done")
    other_text = "Купить лампу в коридор и проверить счётчик воды до пятницы"
    other = await store.register_raw(other_text.encode(), "tg", "tg:777:502", "text/plain", "message.txt", extracted_text=other_text, status="done")
    for r in (raw, other):
        await store.db.execute("UPDATE atlas_raw_items SET occurred_at = ? WHERE id = ?", (day.isoformat(), r.id))
    page = await store.create_node(title=f"Лодка {MARK}", kind="thought", body_md=f"{text}.\n\nЛодку зовут {MARK}-2.", raw_refs=[raw.id],
                                   actor="agent", reason="filed")
    keeper = await store.create_node(title="Хозяйство", kind="thought", body_md=f"Что купить.\n\nСм. [[{page['slug']}]].", raw_refs=[other.id],
                                     actor="agent", reason="filed")
    await store.patch_node(keeper["slug"], body_md=f"Что купить.\n\nЕщё про {MARK}: лодка у реки.", reason="quoted", actor="agent")
    await store.patch_node(keeper["slug"], body_md=f"Что купить.\n\nСм. [[{page['slug']}]].", reason="unquoted", actor="agent")
    await store.link_nodes(keeper["slug"], page["slug"], "related_topic", f"оба про {MARK}", 0.9)
    week_day = await store.seal_episode(title=f"День лодки {MARK}", level="day", period_from="2026-10-07", period_to="2026-10-07",
                                        summary_md=f"Договорились с {MARK}. Купил лампу.", actor="agent",
                                        items=[EpisodeItem(raw_id=raw.id, quote=f"у реки с {MARK}"), EpisodeItem(raw_id=other.id, quote="Купить лампу")])
    await store.seal_episode(title="Неделя", level="week", period_from="2026-10-05", period_to="2026-10-11", parent_slug=None, actor="agent",
                             summary_md=f"Неделя: лодка {MARK} и лампа.", items=[EpisodeItem(raw_id=raw.id), EpisodeItem(raw_id=other.id)])
    await store.journal_add({"actor": "agent", "action": "filed", "summary": f"Записал «Лодка {MARK}» и «Хозяйство»", "slugs": [page["slug"], keeper["slug"]]})
    await store.db.execute(
        "INSERT INTO atlas_nudges(id, kind, subject_key, title, body, pages_json, action_json, created_at) VALUES ('n1', 'thread', 's1', ?, ?, ?, '{}', ?)",
        (f"Лодка {MARK} ждёт", "", json.dumps([{"slug": keeper["slug"], "title": f"про {MARK}"}]), datetime.now(UTC).isoformat()))
    await store.create_lint_issue(kind="orphan", primary_slug=keeper["slug"], payload={"why": f"рядом с {MARK}"})
    await store.upsert_cluster(name=f"Лодки и {MARK}", summary="")
    await store.db.kv_set("atlas.brief", {"items": [{"text": f"Сегодня: лодка {MARK}"}]})
    await store.db.execute(
        "INSERT INTO notifications(at, updated_at, kind, category, title, body, source) VALUES (?, ?, 'atlas_brief', 'assistant', ?, ?, 'atlas')",
        (datetime.now(UTC).isoformat(), datetime.now(UTC).isoformat(), "Бриф", f"лодка {MARK}"))
    return {"page": page["slug"], "keeper": keeper["slug"], "raw": raw.id, "other": other.id, "day": week_day["slug"]}


async def test_a_page_deleted_for_good_leaves_no_word_of_it_anywhere(service: AtlasService, store: AtlasStore, db: Database) -> None:
    planted = await plant_page(service, store)
    assert await hits(db, store.vault_dir), "the marker is planted"
    proposed = await removal.propose(service, removal.Wanted(slugs=[planted["page"]], sources=True), reason="убрать лодку", suggested="delete",
                                     proposed_by="operator")
    await removal.answer(service, proposed["id"], "delete")
    left = await hits(db, store.vault_dir)
    assert left == [], f"a deleted page's words are left behind: {left}"
    keeper = await store.get_node(planted["keeper"], include_sensitive=True)
    assert keeper is not None and "Что купить." in keeper["body_md"], "the page that linked it keeps its own words"
    assert (store.vault_dir / "wiki").exists()


async def test_a_source_deleted_for_good_leaves_no_word_of_it_anywhere(service: AtlasService, store: AtlasStore, db: Database) -> None:
    message = f"Пароль от гаража {MARK}, не забыть"
    raw = await store.register_raw(message.encode(), "tg", "tg:777:601", "text/plain", "message.txt", extracted_text=message, status="done")
    clip_text = f"# Статья\n\nПро {MARK} и лодки."
    clip = await store.register_raw(clip_text.encode(), "web", "https://example.org/boats", "text/markdown", "clip.md", extracted_text=clip_text, status="done")
    picture = await store.register_raw(b"\x89PNG fake picture bytes", "drop", "drop:abc", "image/png", "photo.png",
                                       ocr_json={"text": f"на табличке: {MARK}"}, extracted_text=f"на табличке: {MARK}", status="done")
    kept_text = "Купить лампу в коридор и проверить счётчик воды до пятницы"
    kept = await store.register_raw(kept_text.encode(), "tg", "tg:777:602", "text/plain", "message.txt", extracted_text=kept_text, status="done")
    await store.create_node(title="Гараж", kind="thought", body_md=message, raw_refs=[raw.id, picture.id], actor="agent", reason="filed")
    await store.seal_episode(title="День", level="day", period_from="2026-10-08", period_to="2026-10-08", actor="agent",
                             summary_md=f"Записал пароль {MARK}. Купил лампу.",
                             items=[EpisodeItem(raw_id=raw.id, quote=f"гаража {MARK}"), EpisodeItem(raw_id=kept.id, quote="Купить лампу")])
    proposed = await removal.propose(service, removal.Wanted(raws=[raw.id, clip.id, picture.id]), reason="убрать", suggested="delete", proposed_by="operator")
    await removal.answer(service, proposed["id"], "delete")
    assert await hits(db, store.vault_dir) == []
    assert await store.get_raw_item(kept.id, include_sensitive=True) is not None


async def test_what_was_deleted_for_good_stays_out_of_every_background_way_in(service: AtlasService, store: AtlasStore, db: Database) -> None:
    url = "https://example.org/stream-42"
    text = "Запись стрима, ссылка выше"
    clip = await store.register_raw(text.encode(), "web", url, "text/markdown", "clip.md", extracted_text=text, status="done")
    proposed = await removal.propose(service, removal.Wanted(raws=[clip.id]), reason="убрать", suggested="delete", proposed_by="operator")
    await removal.answer(service, proposed["id"], "delete")
    for way, source_kind, ref in (("lookup", "web", url), ("import", "tg", "tg:777:9"), ("helper", "file", "helper:box:/out.md"),
                                  ("assistant", "web", url)):
        with pytest.raises(AtlasRemoved):
            await store.register_raw(text.encode(), source_kind, ref, "text/markdown", "source.md", extracted_text=text, way=way)
    with pytest.raises(AtlasRemoved):
        await store.register_raw(b"another copy of the page", "web", url, "text/markdown", "source.md", way="lookup")
    assert await store.kept_out() == {"lookup": 2, "import": 1, "helper": 1, "assistant": 1}
    page = await store.get_raw_item(clip.id, include_sensitive=True)
    assert page is None


async def test_his_own_drop_of_what_he_deleted_is_filed_with_a_quiet_note(service: AtlasService, store: AtlasStore) -> None:
    text = "Заметка, которую я удалил, а потом передумал"
    raw = await store.register_raw(text.encode(), "drop", "app", "text/plain", "note.txt", ocr_json={"form": "text"}, extracted_text=text)
    proposed = await removal.propose(service, removal.Wanted(raws=[raw.id]), reason="убрать", suggested="delete", proposed_by="operator")
    await removal.answer(service, proposed["id"], "delete")
    assert await store.db.fetchone("SELECT 1 FROM atlas_tombstones WHERE kind = 'sha256'") is not None
    drop_id = await service.submit_drop(text=text)
    drop = await store.get_drop(drop_id)
    assert drop is not None and drop["trace"][0]["revived"][:10] == datetime.now(UTC).date().isoformat()
    assert await store.db.fetchone("SELECT 1 FROM atlas_tombstones WHERE kind = 'sha256'") is None, "his drop lifted the tombstone"
    from daedalus.extensions.api_atlas import drop_view

    view = await drop_view(service, drop)
    assert view["revived"][:10] == datetime.now(UTC).date().isoformat()
    # A second drop of the same is an ordinary duplicate now: no note.
    again = await store.register_raw(text.encode(), "drop", "app", "text/plain", "note.txt", removed="lift", way="drop")
    assert again.deduplicated and not again.revived


async def test_a_deleted_or_merged_away_page_whose_file_comes_back_is_not_filed(service: AtlasService, store: AtlasStore) -> None:
    gone = await store.create_node(title="Старая заметка", kind="thought", body_md="Её удалили", actor="operator", reason="typed")
    one = await store.create_node(title="Лампа", kind="thought", body_md="Купить лампу", actor="agent", reason="filed")
    two = await store.create_node(title="Лампа в коридор", kind="thought", body_md="Купить лампу в коридор", actor="agent", reason="filed")
    copies = {slug: (store.vault_dir / "wiki" / f"{slug}.md").read_bytes() for slug in (gone["slug"], two["slug"])}
    await store.merge_nodes(two["slug"], one["slug"], "одно и то же", actor="agent")
    proposed = await removal.propose(service, removal.Wanted(slugs=[gone["slug"]]), reason="убрать", suggested="delete", proposed_by="operator")
    await removal.answer(service, proposed["id"], "delete")
    for slug, data in copies.items():
        (store.vault_dir / "wiki" / f"{slug}.md").write_bytes(data)
    await reconcile_vault(store)
    assert await store.get_node(gone["slug"], include_sensitive=True) is None, "a sync restoring the file brought a deleted page back"
    assert await store.get_node(two["slug"], include_sensitive=True) is None, "the merged-away duplicate came back"
    assert (await store.kept_out())["watcher"] == 2


async def test_an_expired_removal_stays_as_its_quiet_line_for_a_week(service: AtlasService, store: AtlasStore) -> None:
    page = await store.create_node(title="Ссылка", kind="link", body_md="https://example.org", actor="agent", reason="filed")
    proposed = await removal.propose(service, removal.Wanted(slugs=[page["slug"]]), reason="убрать", session_id="s1")
    assert proposed["expires_at"] > datetime.now(UTC).isoformat()
    assert [r["status"] for r in await removal.pending(store, "s1")] == ["pending"]
    await store.db.execute("UPDATE atlas_removals SET expires_at = ? WHERE id = ?", ((datetime.now(UTC) - timedelta(days=1)).isoformat(), proposed["id"]))
    assert [r["status"] for r in await removal.pending(store, "s1")] == ["expired"], "an expired card says so instead of vanishing"
    await store.db.execute("UPDATE atlas_removals SET expires_at = ? WHERE id = ?", ((datetime.now(UTC) - timedelta(days=8)).isoformat(), proposed["id"]))
    assert await removal.pending(store, "s1") == []
    assert await store.get_node(page["slug"], include_sensitive=True) is not None


async def test_the_sources_list_filters_searches_and_counts(service: AtlasService, store: AtlasStore) -> None:
    for n in range(5):
        text = f"Сообщение номер {n}"
        raw = await store.register_raw(text.encode(), "tg", f"tg:777:{700 + n}", "text/plain", "message.txt", extracted_text=text, status="done")
        if n == 0:
            await store.create_node(title="Про сообщение", kind="thought", body_md=text, raw_refs=[raw.id], actor="agent", reason="filed")
    await store.register_raw(b"\x89PNG picture", "drop", "app", "image/png", "photo.png", status="failed")
    found = await removal.sources_page(store)
    assert found["total"] == 6 and found["groups"] == {"message": 5, "image": 1}
    assert {i["state"] for i in found["items"]} == {"read", "unread"}
    cited = [i for i in found["items"] if i["pages"]]
    assert len(cited) == 1 and cited[0]["pages"][0]["title"] == "Про сообщение" and cited[0]["origin"] == {"kind": "telegram", "where": "777"}
    assert (await removal.sources_page(store, group="image"))["total"] == 1
    assert (await removal.sources_page(store, state="unread"))["items"][0]["name"].endswith("photo.png")
    assert (await removal.sources_page(store, text="номер 3"))["total"] == 1
    assert (await removal.sources_page(store, text="Про сообщение"))["total"] == 1, "found by the title of the page citing it"
    assert len((await removal.sources_page(store, offset=4, limit=10))["items"]) == 2


@pytest.fixture
async def lived(store: AtlasStore, db: Database) -> AsyncIterator[tuple[AtlasService, ScriptedAsk]]:
    ask = ScriptedAsk(db)
    service = build(store, ask)
    tasks: list[asyncio.Task[Any]] = []
    service.in_background = lambda work, name: tasks.append(asyncio.ensure_future(work))  # type: ignore[method-assign]
    service.tasks = tasks  # type: ignore[attr-defined]
    await imported(service, store, messages())
    await service.start()
    try:
        await asyncio.wait_for(service.drain(), 60)
        await every_wake(service, ("night",))
        yield service, ask
    finally:
        await service.stop()


async def test_a_day_archived_inside_a_live_week_makes_the_week_tell_it_no_more(lived: tuple[AtlasService, ScriptedAsk], store: AtlasStore) -> None:
    service, _ = lived
    before = await episodes(store)
    all_days = await store.episodes(period_from="2026-01-01", period_to="2027-01-01", level="day", include_sensitive=True)
    week = next(w for w in before if w["level"] == "week" and len([c for c in all_days if c["parent_slug"] == w["slug"]]) >= 2)
    days = [c for c in all_days if c["parent_slug"] == week["slug"]]
    removed = days[0]
    removed_raws = {i["raw_id"] for i in await store.episode_items(removed["slug"], include_sensitive=True)}
    told = [i["quote"] for i in await store.episode_items(week["slug"], include_sensitive=True) if i["raw_id"] in removed_raws and i["quote"]]
    body = (await store.get_node(week["slug"], include_sensitive=True))["body_md"]  # type: ignore[index]
    assert told and all(q in body for q in told), "the week quotes the day before"
    await store.reshape_node(removed["slug"], "archive", actor="agent", reason="the operator asked to remove this day")
    await every_wake(service, ("night",))
    after = await store.get_node(week["slug"], include_sensitive=True)
    assert after is not None and not after["archived_at"], "the week stays: its other days are his"
    assert not any(q in after["body_md"] for q in told), "the week still tells the removed day"
    held = {i["raw_id"] for i in await store.episode_items(week["slug"], include_sensitive=True)}
    assert held and not held & removed_raws
    assert await store.episodes_to_rewrite() == []
    others = [d for d in days[1:]]
    for day in others:
        assert (await store.get_node(day["slug"], include_sensitive=True))["parent_slug"] == week["slug"]  # type: ignore[index]


async def test_an_archived_week_keeps_its_days_and_leaves_the_roll_ups_above_it(lived: tuple[AtlasService, ScriptedAsk], store: AtlasStore) -> None:
    service, _ = lived
    week = next(e for e in await episodes(store) if e["level"] == "week")
    days = [c["slug"] for c in await store.episodes(period_from="2026-01-01", period_to="2027-01-01", level="day", include_sensitive=True)
            if c["parent_slug"] == week["slug"]]
    sealed = {i["raw_id"] for i in await store.episode_items(week["slug"], include_sensitive=True)}
    await store.reshape_node(week["slug"], "archive", actor="agent", reason="the operator asked to remove this week")
    await every_wake(service, ("night",))
    for day in days:
        node = await store.get_node(day, include_sensitive=True)
        assert node is not None and not node["archived_at"], "the days under a removed week are his and stay"
    above = await store.db.fetchall(
        f"""SELECT i.raw_id FROM atlas_episode_items i JOIN atlas_nodes n ON n.slug = i.episode_slug
            WHERE n.archived_at IS NULL AND n.deleted_at IS NULL AND i.level IN ('week', 'month', 'quarter')
              AND i.raw_id IN ({', '.join('?' for _ in sealed)})""", list(sealed))
    assert above == [], "a month or a quarter still rolls up what the week held"


async def test_the_weekly_review_lists_the_kinds_he_keeps_turning_away(store: AtlasStore, db: Database) -> None:
    now = datetime.now(UTC)
    for n, (kind, status) in enumerate([("synthesis", "never"), ("synthesis", "never"), ("synthesis", "never"), ("date", "never"), ("person", "done")]):
        await db.execute(
            "INSERT INTO atlas_nudges(id, kind, subject_key, status, decided_at, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (f"n{n}", kind, f"s{n}", status, (now - timedelta(days=2)).isoformat(), (now - timedelta(days=3)).isoformat()))
    review = await gather_week(db, now=now)
    assert review["dismissed"] == [{"kind": "synthesis", "n": 3}]
    assert current(review, now=now, muted=frozenset({"kind:synthesis"}))["dismissed"] == []  # type: ignore[index]


async def test_the_night_written_again_over_removed_messages_is_archived_once(service: AtlasService, store: AtlasStore, db: Database) -> None:
    """The migration's selection and the service's archive of it, over the shape the live night left: two days and a
    week the operator archived, a day and a week the night wrote again over the same messages, an older day of his
    the night moved under the new week, and a day written in that window over a message nobody removed."""
    raws = []
    for n in range(6):
        text = f"Сообщение {n} про дачу и забор"
        raw = await store.register_raw(text.encode(), "tg", f"tg:777:{800 + n}", "text/plain", "message.txt", extracted_text=text, status="done")
        raws.append(raw.id)
    old_day = await store.seal_episode(title="Старый день", level="day", period_from="2026-11-02", period_to="2026-11-02", summary_md="Было.",
                                       items=[EpisodeItem(raw_id=raws[0])], actor="agent")
    old_week = await store.seal_episode(title="Старая неделя", level="week", period_from="2026-11-02", period_to="2026-11-08", summary_md="Было.",
                                        items=[EpisodeItem(raw_id=r) for r in raws[:3]], actor="agent")
    removed_day = await store.seal_episode(title="Убранный день", level="day", period_from="2026-11-03", period_to="2026-11-03", summary_md="Было.",
                                           items=[EpisodeItem(raw_id=r) for r in raws[1:3]], actor="agent")
    for slug in (removed_day["slug"], old_week["slug"]):
        await store.reshape_node(slug, "archive", actor="agent", reason="он попросил убрать")
    run = "r" * 24
    await db.execute("INSERT INTO atlas_runs(id, wake, job, started_at, status) VALUES (?, 'night', 'rollup', '2026-11-30T15:18:05+00:00', 'done')", (run,))
    again_day = await store.seal_episode(title="День снова", level="day", period_from="2026-11-03", period_to="2026-11-03", summary_md="Снова.",
                                         items=[EpisodeItem(raw_id=r) for r in raws[1:3]], actor="agent", run_id=run)
    again_week = await store.seal_episode(title="Неделя снова", level="week", period_from="2026-11-02", period_to="2026-11-08", summary_md="Снова.",
                                          items=[EpisodeItem(raw_id=r) for r in raws[:3]], actor="agent", run_id=run)
    honest = await store.seal_episode(title="Честный день", level="day", period_from="2026-11-05", period_to="2026-11-05", summary_md="Новое.",
                                      items=[EpisodeItem(raw_id=r) for r in raws[3:]], actor="agent", run_id=run)
    for slug in (again_day["slug"], again_week["slug"]):
        await store.reshape_node(slug, "move", actor="agent", reason="part of the week", run_id=run, parent=again_week["slug"]) if slug != again_week["slug"] else None
    await store.reshape_node(old_day["slug"], "move", actor="agent", reason="part of the week", run_id=run, parent=again_week["slug"])
    for slug in (again_day["slug"], again_week["slug"], honest["slug"]):
        await db.execute("UPDATE atlas_nodes SET created_at = '2026-11-30T15:19:00+00:00' WHERE slug = ?", (slug,))
    async with db.transaction() as conn:
        await database_module._atlas_kept_out(conn)
    found = await store.kv_get(AFTERMATH_KEY)
    assert found == {"weeks": [again_week["slug"]], "days": [again_day["slug"]], "unmove": [old_day["slug"]]}, found
    async with db.transaction() as conn:
        await database_module._atlas_kept_out(conn)
    assert await store.kv_get(AFTERMATH_KEY) == found, "a second run changes nothing"
    done = await service.settle_aftermath()
    assert done == {"archived": 2, "unmoved": 1}
    for slug in (again_day["slug"], again_week["slug"]):
        node = await store.get_node(slug, include_sensitive=True)
        assert node is not None and node["archived_at"], slug
    kept = await store.get_node(old_day["slug"], include_sensitive=True)
    assert kept is not None and not kept["archived_at"] and kept["parent_slug"] is None
    assert not (await store.get_node(honest["slug"], include_sensitive=True))["archived_at"]  # type: ignore[index]
    assert await store.kv_get(AFTERMATH_KEY) is None
    assert await service.settle_aftermath() == {"archived": 0, "unmoved": 0}
    with sqlite3.connect(db.path) as plain:
        assert plain.execute("PRAGMA foreign_key_check").fetchall() == []
